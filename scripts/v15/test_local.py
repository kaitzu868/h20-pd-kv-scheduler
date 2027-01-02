"""Self-contained offline contracts. No model, CUDA, or live engine required."""

import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import design as d

# isort: split
import audit
import evidence as e
import instrument
import kv15_hook as hook
import lab
import metrics15 as m
import safety


class Contracts(unittest.TestCase):
    def test_layouts(self):
        for layout in {k for group in d.SUITES.values() for k in group}:
            cards = []
            for i, role in enumerate(d.h20.LAYOUTS[layout]):
                env, cmd = d.config(layout, i)
                cards += env["CUDA_VISIBLE_DEVICES"].split(",")
                self.assertEqual(
                    cmd[cmd.index("--served-model-name") + 1], "qwen32-fp8"
                )
                self.assertEqual("--kv-transfer-config" in cmd, role != "M")
                self.assertIn("0.90", cmd)
                self.assertNotIn("--kv-cache-memory-bytes", cmd)
                self.assertNotIn("--disable-custom-all-reduce", cmd)
            self.assertEqual(cards, list("0123"))

    def test_alternate(self):
        env, cmd = d.config("tp2-pd", 1, cache="blhnc", nccl=True)
        self.assertEqual(env["VLLM_KV_CACHE_LAYOUT"], "BLHNC")
        self.assertNotIn("H20_WHOLE_ROW_GQA", env)
        self.assertIn("--disable-custom-all-reduce", cmd)
        env_row, _ = d.config("tp2-pd", 1, cache="blhnc_row")
        self.assertEqual(env_row["VLLM_KV_CACHE_LAYOUT"], "BLHNC")
        self.assertEqual(env_row["H20_WHOLE_ROW_GQA"], "1")
        self.assertNotIn("VLLM_KV_CACHE_LAYOUT", d.config("2p2d", 1)[0])
        for suite in ("sweep", "tp"):
            for kw in ({"profile": True}, {"hook": True}, {"cache": "blhnc"}):
                with self.assertRaises(ValueError):
                    d.build(suite, **kw)
            self.assertEqual(d.build(suite, cache="blhnc_row")["cache"], "blhnc_row")

    def test_trace(self):
        for shape, (p, o, _) in d.SHAPES.items():
            t = d.trace(shape, 4, 5, 202)
            self.assertEqual(t, d.trace(shape, 4, 5, 202))
            self.assertTrue(
                all(r["prompt"] == p and r["output"] == o for r in t["requests"])
            )
        a = d.trace("mixed", 5, 10, 101)
        self.assertEqual(sum(r["kind"] == "long" for r in a["requests"]), 10)
        self.assertNotEqual(a["requests"], d.trace("mixed", 5, 10, 202)["requests"])
        with self.assertRaises(ValueError):
            d.trace("input", 32, 200, 42)

    def test_grids(self):
        for suite, count in (("sweep", 36), ("tp", 18), ("probe", 12)):
            points = d.build(suite)["groups"]
            self.assertEqual(sum(map(len, points.values())), count)
            for jobs in points.values():
                for j in jobs:
                    d.trace(j["shape"], j["rate"], j["seconds"], j["seed"])
        runs = d.build("tp", confirm={"mixed": [2]})["groups"]["tp2-pd"]
        self.assertEqual([r["seed"] for r in runs], d.SEEDS)
        with self.assertRaises(ValueError):
            d.build("tp", confirm={"mixed": [1, 1]})

    def test_brackets(self):
        for scores, state in (
            ([0.99, 0.95], "lower_bound"),
            ([0.94], "below_floor"),
            ([1, 0.92], "bracket"),
            ([0.5, 1], "nonmonotone"),
            ([], "invalid"),
        ):
            self.assertEqual(
                d.crossing(
                    [
                        {"valid": True, "rate": i + 1, "fraction": x}
                        for i, x in enumerate(scores)
                    ]
                )["state"],
                state,
            )

    def test_early_stop(self):
        history = [{"valid": True, "fraction": 0.9, "shape": "mixed"}] * 2
        self.assertTrue(lab.skip(history, {"shape": "mixed", "tag": "point"}))
        self.assertFalse(lab.skip(history, {"shape": "input", "tag": "point"}))
        self.assertFalse(lab.skip(history, {"shape": "mixed", "tag": "confirm"}))

    def test_pin(self):
        for key in instrument.PINS:
            with self.assertRaises(ValueError):
                instrument.patch(key, b"pass")
        self.assertIsNone(instrument.Hooks().find_spec("os", None))

    def test_runs(self):
        self.assertEqual(
            hook.runs([1, 2, 5, 6], [10, 11, 12, 20]),
            [[1, 10, 2], [5, 12, 1], [6, 20, 1]],
        )
        with self.assertRaises(ValueError):
            hook.runs([1], [])

    def test_overlap(self):
        self.assertEqual(e.ns([(0, 6), (3, 5), (6, 10), (11, 14)]), 13)
        self.assertEqual(
            e.segment([(0, 5, 0, 2), (3, 10, 1, 2), (12, 30, 0, 1)])["gap_ns"], 2
        )
        with self.assertRaises(ValueError):
            e.ns([(3, 0)])

    def test_rank_counter(self):
        pre = {
            k: 0
            for k in [
                *audit.GAUGES,
                audit.FAIL,
                audit.BYTES,
                audit.EXPIRED,
                audit.LATE,
                audit.PREEMPT,
                "process_start_time_seconds",
            ]
        }
        post = dict(pre)
        post[audit.BYTES] = 2**31

        def check(last):
            return m.counters(
                "PD",
                [pre, pre],
                [pre, last],
                {"a": {"prompt": 8192}},
                [{"id": "a", "status": "ok", "p": 0, "d": 0}],
                2,
            )

        self.assertEqual(check(post)[1]["observed"], 2**31)
        for key, val in (
            (audit.BYTES, 2**30),
            (audit.FAIL, 1),
            (audit.PREEMPT, -1),
            (audit.GAUGES[0], 1),
            ("process_start_time_seconds", 2),
        ):
            with self.assertRaises(ValueError):
                check(dict(post, **{key: val}))

    def test_identifiers(self):
        for bad in ("../run", "/root", ".", "x y", "a" * 49):
            with self.assertRaises(ValueError):
                d.check_id(bad)


class Files(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "case"
        self.root.mkdir()

    def test_hook(self):
        root = self.root
        (root / "hooks").mkdir()
        with patch.dict(os.environ, H20_TRACE_DIR=str(root / "hooks")):
            hook.submitted(
                5,
                "cmpl-abc",
                "other",
                0,
                0,
                [[1, 3]],
                [[4, 5]],
                [1, 3],
                [4, 5],
                1,
                2,
                3,
                4,
            )
            hook.completed(5, NS(descCount=2, totalBytes=10), hook.clock())
            hook.completed(5, NS(), hook.clock())
        rows = e.reduce_hooks(root / "hooks")
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["source_runs"], rows[0]["target_runs"]), (1, 2))
        f = root / "2p2d-000"
        (f / "result").mkdir(parents=True)
        d.save(f / "start.json", {"perf_ns": 0})
        d.save(f / "stop.json", {"perf_ns": 6})
        d.save(f / "point.json", {"offered": 1, "expected_bytes": 10, "tag": "clean"})
        (f / "result/requests.jsonl").write_text('{"request_id":"abc","id":"r1"}\n')
        self.assertEqual(e.match_hooks(root, rows, "2p2d")[0]["client_id"], "r1")
        with self.assertRaises(ValueError):
            e.match_hooks(root, rows * 2, "2p2d")

    def test_timeline(self):
        path = self.root / "trace.sqlite"
        db = sqlite3.connect(path)
        db.executescript("""
        CREATE TABLE ENUM_CUDA_MEMCPY_OPER(id,name);
        INSERT INTO ENUM_CUDA_MEMCPY_OPER VALUES(7,'CUDA_MEMCPY_KIND_PTOP');
        CREATE TABLE StringIds(id,value);
        INSERT INTO StringIds VALUES(1,'ncclAllReduce'),(2,'gemm');
        CREATE TABLE NVTX_EVENTS(start,end,text);
        INSERT INTO NVTX_EVENTS VALUES(1,100,'H20_15');
        CREATE TABLE CUPTI_ACTIVITY_KIND_KERNEL(globalPid,start,end,shortName);
        INSERT INTO CUPTI_ACTIVITY_KIND_KERNEL VALUES(16777216,12,20,1),(33554432,11,24,2);
        CREATE TABLE CUPTI_ACTIVITY_KIND_MEMCPY(globalPid,start,end,streamId,bytes,copyKind);
        INSERT INTO CUPTI_ACTIVITY_KIND_MEMCPY VALUES(16777216,10,16,1,64,7),
        (16777216,106,116,1,68,7),(33554432,10,16,1,64,1);
        """)
        db.close()
        res = e.timeline(path)
        self.assertEqual([r["overlap_ns"] for r in res], [4, 0])
        self.assertEqual(res[0]["segments"][0]["copies"], 1)
        with self.assertRaises(ValueError):
            e.timeline(path, "invalid")

    def test_receipt(self):
        root = self.root
        path = root / "attempts" / "a"
        path.mkdir(parents=True)
        (root / "receipts").mkdir()
        d.save(path / "point.json", {"valid": True})
        safety.seal(root, "t", path, "abc")
        self.assertEqual(safety.verified(root, "t", "abc"), path.resolve())
        self.assertIsNone(safety.verified(root, "t", "changed"))
        d.save(path / "point.json", {})
        self.assertIsNone(safety.verified(root, "t", "abc"))
        safety.archive(root)
        with zipfile.ZipFile(root.with_suffix(".zip")) as z:
            self.assertIsNone(z.testzip())

    def test_guard(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            safety.guarded(
                [sys.executable, "-c", "import time;time.sleep(10)"],
                self.root / "time.log",
                time.monotonic() + 0.25,
            )
        with self.assertRaises(RuntimeError):
            safety.guarded(
                [sys.executable, "-c", "raise SystemExit(7)"],
                self.root / "bad.log",
                time.monotonic() + 5,
            )
        with self.assertRaises(TimeoutError):
            safety.guarded([], self.root / "zero.log", 0)

    def test_lock(self):
        with (
            patch.object(safety, "OUT", self.root),
            safety.lock(),
            self.assertRaises(BlockingIOError),
            safety.lock(),
        ):
            pass

    def test_unpaired(self):
        row = {
            "shape": "input",
            "seed": 42,
            "rate": 2,
            "tag": "point",
            "layout": "mixed",
            "trace": "a",
        }
        with self.assertRaises(ValueError):
            m.report(self.root, [row, dict(row, trace="b")], {})

    def test_insufficient_confirmation(self):
        row = {
            "shape": "input",
            "seed": 42,
            "rate": 2,
            "tag": "confirm",
            "layout": "mixed",
            "trace": "a",
            "valid": True,
        }
        with self.assertRaises(ValueError):
            m.report(self.root, [row], {})


if __name__ == "__main__":
    unittest.main()

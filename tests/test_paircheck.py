"""Offline tests. Real network tests bind only the local loopback interface."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess as sp
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import httpx

import audit
import campaign
import h20
import manage
import pair_prep
import pair_probe

ROOT = campaign.BASE
REF = ROOT/"reference"
if not REF.exists():
    REF = ROOT/"实验记录/P1实测/p1c64/smoke"


def metrics(moved=0, expired=0, used=0):
    return {audit.GAUGES[0]: 0, audit.GAUGES[1]: 0, audit.GAUGES[2]: used,
            audit.BYTES: moved, audit.FAIL: 0, audit.EXPIRED: expired, audit.LATE: 0}


class AcceptanceTests(unittest.TestCase):
    def test_pinned_reference(self):
        plan = campaign.recipe("paircheck", ["smoke"], 1, 4096, "/dummy", str(REF.resolve()))
        self.assertEqual((plan["gpus"], len(plan["tasks"])), (2, 1))
        for seq, batch in [(128,4096), (64,8192)]:
            with self.assertRaises(ValueError):
                pair_prep.check_reference(REF, seq, batch)
        with self.assertRaises(ValueError):
            campaign.recipe("paircheck", ["smoke"], 1, 4096, "/dummy")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"copy"
            shutil.copytree(REF, path)
            (path/"requests.jsonl").write_text("corrupt")
            with self.assertRaisesRegex(ValueError, "mismatch"):
                pair_prep.check_reference(path, 64, 4096)

    def test_plan(self):
        for i, role in enumerate(("kv_producer", "kv_consumer")):
            env, cmd = h20.worker("pair", i, "/fake")
            pair_prep.configure(env, cmd)
            self.assertEqual(env["CUDA_VISIBLE_DEVICES"], str(i))
            self.assertEqual(env["VLLM_DISABLED_KERNELS"], pair_prep.DISABLED)
            self.assertEqual(env["VLLM_NIXL_SIDE_CHANNEL_PORT"], str(5600+i))
            self.assertEqual(cmd[cmd.index("--port")+1], str(8000+i))
            cfg = json.loads(cmd[cmd.index("--kv-transfer-config")+1])
            self.assertEqual(cfg["kv_role"], role)
            self.assertEqual(cfg["kv_load_failure_policy"], "fail")
            self.assertEqual(cfg["kv_connector_extra_config"]["kv_lease_duration"], pair_prep.LEASE)

    def test_clone_incomplete_or_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            args = p, {"weight": (4, hashlib.sha256(b"abcd").hexdigest())}, p/"checked.json"
            for content in [None, b"ab"]:
                if content:
                    (p/"weight").write_bytes(content)
                with self.assertRaisesRegex(ValueError, "clone incomplete"):
                    pair_prep.check_files(*args)
            (p/"weight").write_bytes(b"abcd")
            pair_prep.check_files(*args)
            with patch("pair_prep.sha", side_effect=AssertionError("wasteful rehash")):
                pair_prep.check_files(*args)
            (p/"weight").write_bytes(b"abcd"[::-1])
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                pair_prep.check_files(*args)

    def test_reset_before_load(self):
        with patch("pair_prep.capture", side_effect=["0,H20\n1,H20", "GPU Recovery Action : Reset\n"]):
            with self.assertRaisesRegex(ValueError, "Reset"):
                pair_prep.device_info(Path("."))

    def test_expiry_and_recovery(self):
        start = [metrics(), metrics(128)]
        self.assertFalse(pair_probe.check_delta(start, [metrics(0,1),metrics(128)], "orphan_prefill"))
        self.assertTrue(pair_probe.check_delta(start, start, "orphan_prefill"))
        self.assertTrue(pair_probe.check_delta(start, [metrics(), metrics(256,used=.1)], "cancel_decode"))
        self.assertTrue(pair_probe.check_delta(start, start, "recovery"))
        for end in ([metrics(0,1), metrics(256)], [metrics(),metrics(64)],
                    [metrics(),dict(metrics(256), **{audit.FAIL:1})], [metrics(),{}]):
            with self.assertRaises((KeyError, ValueError)):
                pair_probe.check_delta(start, end, "cancel_decode")

    def test_no_false_abort_when_stream_already_finished(self):
        def reply(req):
            if req.url.port == 8000:
                return httpx.Response(200, json=dict(kv_transfer_params={
                    "do_remote_prefill":True, "remote_block_ids":[[1]]}))
            payload = {"choices":[{"token_ids": list(range(256))}]}
            return httpx.Response(200, text="data: "+json.dumps(payload)+"\n\ndata: [DONE]\n\n")
        with httpx.Client(transport=httpx.MockTransport(reply)) as client:
            with self.assertRaisesRegex(ValueError, "before cancellation"):
                pair_probe.inject(client, "cancel_decode", "unit")

    def test_persistent_usage_stops_and_preserves_evidence(self):
        count = [0]
        def reply(req):
            count[0] += 1
            data = metrics(64 if count[0] > 2 else 0, used=.01 if count[0] > 2 else 0)
            return httpx.Response(200, text="".join(f"{k} {v}\n" for k, v in data.items()))
        with tempfile.TemporaryDirectory() as tmp, patch("pair_probe.inject", return_value={}):
            path = Path(tmp)/"fault"
            with self.assertRaises(TimeoutError):
                pair_probe.run(path, httpx.MockTransport(reply), interval=0, max_wait=0)
            self.assertTrue((path/"cancel_decode/failure-1.prom").exists())
            self.assertFalse((path/"passed.json").exists())


def mock_worker(port):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from workload import tokens
    prompts = {tuple(tokens(row)):row["id"] for row in campaign.load(Path("traces/smoke.json"))["requests"]}
    answer = {r["id"]:r["tokens"] for r in map(json.loads, Path("reference/requests.jsonl").read_text().splitlines())}
    class Fake(BaseHTTPRequestHandler):
        moved = expired = 0
        def respond(self, data):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(data.encode())
        def do_GET(self):
            self.respond("".join(f"{key} {value}\n" for key,value in metrics(Fake.moved,Fake.expired).items()))
        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            message = data["kv_transfer_params"]
            assert self.headers["X-Request-Id"] == message["transfer_id"]
            if port == 8000:
                assert message["do_remote_decode"] and data["max_tokens"] == 1
                if self.headers["X-Request-Id"].startswith("p2-"):
                    Fake.probes = getattr(Fake, "probes", 0) + 1
                    Fake.expired = int(Fake.probes >= 2)
                self.respond(json.dumps(dict(kv_transfer_params=dict(do_remote_prefill=True,
                    remote_block_ids=[[19]],remote_engine_id="test"))))
            else:
                assert data["stream"] and message["remote_block_ids"] == [[19]]
                Fake.moved += 1024
                seq = answer.get(prompts.get(tuple(data["prompt"])), list(range(data["max_tokens"])))
                self.send_response(200)
                self.end_headers()
                for i in range(0,len(seq),8):
                    packet = json.dumps(dict(choices=[dict(token_ids=seq[i:i+8])]))
                    try:
                        self.wfile.write(("data: "+packet+"\n\n").encode())
                        if self.headers["X-Request-Id"].startswith("p2-"):
                            time.sleep(.01)
                    except (BrokenPipeError, ConnectionResetError):
                        return
                self.wfile.write(b"data: [DONE]\n\n")
    print("GPU KV cache size: 210,432 tokens", flush=True)
    ThreadingHTTPServer(("127.0.0.1",port),Fake).serve_forever()


@unittest.skipUnless(sys.platform == "linux", "Linux manager")
class ManagedPair(unittest.TestCase):
    def test_full_paircheck(self):
        for port in (8000,8001,5600,5601):
            with socket.socket() as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    s.bind(("127.0.0.1",port))
                except OSError:
                    self.skipTest("busy loopback port")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            for name in [*campaign.SOURCES,"pair_prep.py","pair_probe.py","pair_manifest.json",
                         "activate-h20.sh","pair.sh"]:
                shutil.copyfile(ROOT/name,path/name)
            shutil.copyfile(__file__, path/"test_paircheck.py")
            shutil.copytree(REF, path/"reference")
            (path/"traces").mkdir()
            shutil.copyfile(ROOT/"traces/smoke.json",path/"traces/smoke.json")
            (path/".client/bin").mkdir(parents=True)
            exe = path/".client/bin/python"
            exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
            exe.chmod(0o700)
            h = path/"h20.py"
            h.write_text(h.read_text().split('if __name__ == "__main__":')[0] + '''
def cli_help():
    return "mock"
def worker(layout, i, *args):
    return {}, [sys.executable, "test_paircheck.py", "--mock-worker", str(8000+i),
                "--kv-transfer-config", "{}"]
''')
            p = path/"pair_prep.py"
            p.write_text(p.read_text().replace("def main():", """def device_info(folder): pass
def prepare(model): pass
def link_snapshot(folder, label): pass
def main():"""))
            def run(*args):
                return sp.check_output([sys.executable, *args], cwd=path, env={**os.environ,"HOME":tmp},
                                       timeout=12, text=True)
            run("manage.py","start","probe","paircheck","--reference",str(path/"reference"),
                "--limit-sec","55")
            root = path/"runs/probe"
            a = root/"attempts"/campaign.read(root/"current").strip()
            until = time.monotonic() + 60
            while time.monotonic() < until:
                state = campaign.load(a/"status.json")
                if (state["state"] not in ("STARTING","RUNNING") and
                        manage.proc_start(state["guard_pid"]) != state["guard_birth"]):
                    break
                time.sleep(.2)
            logs = [campaign.read(p)[-850:] for p in sorted((a/"pair").glob("worker-*.log"))]
            self.assertEqual(state["state"],"DONE",campaign.read(a/"runner.log")[-1400:]+"".join(logs))
            self.assertEqual(state["power"],"dry-run")
            trial = a/"pair_smoke_shortest_01"
            self.assertEqual(campaign.load(trial/"compare.json")["mismatches"],0)
            self.assertEqual(campaign.load(trial/"recovery/passed.json")["verified"],list(pair_probe.CASES))
            self.assertTrue(campaign.load(trial/"audit.json")["counter_checks_passed"])
            self.assertIn("review_required",campaign.load(trial/"transport.json"))
            self.assertNotEqual(manage.proc_start(state["guard_pid"]), state["guard_birth"])
            self.assertIn("Already complete",run("manage.py","resume","probe","--limit-sec","60"))
            self.assertIn("DONE",run("pair_prep.py","archive","--run","probe"))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--mock-worker":
        mock_worker(int(sys.argv[2]))
    else:
        unittest.main()

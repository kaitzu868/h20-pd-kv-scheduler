"""CPU checks for admission, instrumentation and the staged campaign."""
import asyncio
import argparse
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import httpx
import campaign
import funnel
import h20
import report
import replay
from workload import make_trace
from pd_router import Router, AdmissionQueue


def row(key, long=False, at=0):
    return dict(id=key, prompt=8192 if long else 512, output=128 if long else 256,
                kind="long" if long else "short", at_ms=at, seed=1)


class DeviceProbeTests(unittest.TestCase):
    def test_compute_per_device(self):
        torch = Mock()
        torch.ones.return_value.float.return_value.sum.return_value.item.return_value = 256
        h20.probe_cuda(torch, 2)
        torch.ones.assert_called_once_with((16, 16), dtype=torch.bfloat16, device="cuda:2")

    def test_visible_but_unusable(self):
        torch = Mock()
        torch.ones.side_effect = RuntimeError("CUDA error 999")
        with patch.object(h20.subprocess, "check_output", return_value=" GPU Recovery Action : Reset\n"), \
                patch("builtins.print") as output:
            with self.assertRaisesRegex(ValueError, "cuda:0.*999"):
                h20.probe_cuda(torch, 0)
            output.assert_any_call("GPU Recovery Action : Reset", flush=True)

    def test_bad_result_and_unavailable_smi(self):
        torch = Mock()
        torch.ones.return_value.float.return_value.sum.return_value.item.return_value = 0
        with patch.object(h20.subprocess, "check_output", side_effect=OSError("unavailable")):
            with self.assertRaisesRegex(ValueError, "incorrect CUDA reduction"):
                h20.probe_cuda(torch, 1)


class BackfillTests(unittest.TestCase):
    def setUp(self):
        self.r = Router(1, [640, 600], 16)
        self.busy = [self.r.reserve(str(i), 8192, 128, 0, 5000) for i in range(2)]
        self.q = AdmissionQueue(self.r, True)
        self.head = row("head", True)
        self.q.add(self.head, 0, 3000)
        self.assertIsNone(self.q.attempt(self.head, 0, 4000, {}))

    def test_local_aging_and_head_priority(self):
        small = row("short")
        self.q.add(small, 501, 3000)
        result = {}
        t = self.q.attempt(small, 501, 4000, result)
        self.assertEqual((result["excluded_d"], t.decode), (0, 1))
        self.assertEqual(self.r.used, (520, 568))
        more = row("more")
        self.q.add(more, 510, 3000)
        self.assertIsNone(self.q.attempt(more, 511, 4000, {}))
        self.r.confirm_released(self.busy[0])
        self.assertIsNone(self.q.attempt(more, 521, 4000, {}))
        self.assertEqual(self.q.attempt(self.head, 522, 4000, {}).decode, 0)
        self.assertEqual(self.q.blocked_ms, 522)
        self.assertIsNotNone(self.q.attempt(more, 523, 4000, {}))

    def test_bypass_cap_and_timeout_remove_protection(self):
        for i in range(5):
            s = row(str(i+10))
            self.q.add(s, i, 3000)
            rec = {}
            t = self.q.attempt(s, i, 4000, rec)
            self.assertEqual(rec["excluded_d"], 0 if i == 4 else None)
            self.r.confirm_released(t)
        result = {}
        self.q.remove("head", 3000, result)
        self.assertEqual((result["bypasses"], result["protected_d"]), (5, 0))
        self.assertFalse(self.q)

    def test_window_and_quarantine(self):
        for i in range(8):
            self.q.add(row(str(10+i), True), 10, 3000)
        s = row("s")
        self.q.add(s, 20, 3000)
        self.assertIsNone(self.q.attempt(s, 600, 4000, {}))
        self.r.disconnect(0)
        self.q.remove("10", 601, {})
        self.assertIsNone(self.q.attempt(s, 602, 4000, {}))
        self.assertEqual(self.q.items["head"].target, 1)

    def test_real_queue_fifo_vs_c2(self):
        async def transfer(client, router, ticket, req, prompt, params, result, clock):
            router.prefill_done(ticket)
            await asyncio.sleep(.22 if req["id"] == "busy" else .005)
            result.update(ttft_ms=clock()-req["at_ms"], tpot_ms=1, merged=True, itl_ms=[])
        with tempfile.TemporaryDirectory() as tmp, patch.object(replay, "transfer", transfer):
            for enabled in (False, True):
                trace = dict(requests=[row("busy", True), row("head", True, 20),
                                       row("small", False, 40)], window_ms=1000)
                params = dict(prefills=["p"], decoders=["d"], capacities=[600], block_size=16,
                              timeout_ms=3000, queue_ms=2000, queue_limit=64, policy="kv",
                              admission=True, backfill=enabled, slo=dict(short=[1000,80], long=[4000,80]))
                out = Path(tmp)/str(enabled)
                rep = asyncio.run(replay.run(trace, params, out, httpx.MockTransport(None)))
                self.assertTrue(rep["complete"])
                self.assertEqual(rep["queue"]["backfills"], int(enabled))
                records = {v["id"]: v for v in map(json.loads, (out/"requests.jsonl").read_text().splitlines())}
                self.assertEqual(records["small"]["dispatch_ms"] < records["busy"]["end_ms"], enabled)
                self.assertEqual(rep["unresolved_blocks"], (0,))



def plan(stage, *opts):
    parser = argparse.ArgumentParser()
    funnel.options(parser)
    cfg = funnel.arguments(parser.parse_args(["--base-rps", "2", *opts]))
    return campaign.recipe(stage, [], 1, 4096, "/model", config=cfg)


class FunnelTests(unittest.TestCase):
    def test_mixed_only_calibration(self):
        p = campaign.recipe("calibrate", ["short","long","mixed"],1,4096,"/model")
        self.assertEqual(p["gpus"],4)
        self.assertEqual([(t["layout"],t["variant"]) for t in p["tasks"]],[("mixed","shortest")]*3)

    def test_matrix(self):
        coarse = plan("coarse")
        self.assertEqual(len(coarse["tasks"]), 44)
        self.assertEqual(funnel.preview(coarse)["estimated_seconds_plus_30_each"], 3960)
        for args, expected in [(("--winner", "2p2d"), 30),
                               (("--winner", "1p3d", "--c2"), 36),
                               (("--winner", "3p1d", "--multi", "2p2d"), 42),
                               (("--winner", "3p1d", "--multi", "1p3d", "--c2"), 54)]:
            p = plan("fine", *args)
            self.assertEqual(len({t["id"] for t in p["tasks"]}), expected)
            self.assertEqual({s["seed"] for s in p["specs"].values()}, {101,202,303})
            self.assertEqual(sum(s["burst"] for s in p["specs"].values()), 3)
            self.assertEqual(p, plan("fine", *args))
        with self.assertRaises(ValueError):
            plan("fine", "--winner", "3p1d")
        with self.assertRaises(ValueError):
            plan("coarse", "--c2")

    def test_capacity_and_resumption(self):
        for size in (0,16,24):
            for i in range(4):
                _, cmd = h20.worker("2p2d", i, "/model", seqs=128, kv_gib=size)
                self.assertEqual(cmd[cmd.index("--max-num-seqs")+1], "128")
                if i >= 2 and size:
                    self.assertIn(str(size*2**30), cmd)
                    self.assertNotIn("--gpu-memory-utilization", cmd)
                else:
                    self.assertIn("0.90", cmd)
                    self.assertNotIn("--kv-cache-memory-bytes", cmd)
        self.assertNotEqual(campaign.fingerprint(plan("coarse")),
                            campaign.fingerprint(plan("coarse","--kv-gib","24")))
        p = plan("fine", "--winner","2p2d","--long-prompt","15360")
        self.assertEqual(max(r["prompt"] for r in make_trace(**next(iter(
            p["specs"].values())))["requests"]), 15360)

    def test_selection(self):
        rows = [dict(layout=k, goodput=i, short_slo_fraction=.95, long_slo_fraction=.8,
                     trace="steady100_seed42", variant="shortest")
                for i,k in enumerate(("1p3d","2p2d","3p1d","mixed"))]
        self.assertEqual(report.shortlist(rows), "--winner 3p1d --multi 2p2d --critical-pct 100")
        with self.assertRaises(ValueError):
            report.shortlist(rows[1:])

    def test_c2_flags(self):
        with patch.object(campaign.sp, "run") as invoke, patch("builtins.print"):
            campaign.run_client("python","a","b","backfill",[])
            self.assertEqual(invoke.call_args.args[0][-4:],["--policy","kv","--admission","--backfill"])


class SamplingTests(unittest.TestCase):
    def simulate(self, handler, *, realistic=False):
        async def infer(req):
            self.assertEqual(req.method, "POST")
            await asyncio.sleep(3.6 if realistic else .42)
            return httpx.Response(200, text='data: {"choices":[{"token_ids":[1,2]}]}\n\ndata: [DONE]\n\n')
        params = dict(prefills=[], decoders=["http://localhost:8000"], capacities=[90],
                      kv_tokens=[1600], block_size=16, model="m", timeout_ms=3000, queue_ms=2000,
                      queue_limit=64, policy="kv", admission=True, slo={"short":[1000,80]},
                      sample_ms=60, sample_timeout_ms=35)
        if realistic:
            # Test with the real 500/300 ms cadence. On a 0.5 CPU instance a
            # 35 ms deadline can expire during scheduling, even for valid replies.
            params.update(sample_ms=500, sample_timeout_ms=300, timeout_ms=8000)
        trace = dict(requests=[dict(row("a"),output=2)],window_ms=4000 if realistic else 1000)
        with tempfile.TemporaryDirectory() as temp:
            result = Path(temp)/"record"
            rep = asyncio.run(replay.run(trace,params,result,httpx.MockTransport(infer),
                                         httpx.MockTransport(handler)))
            self.assertTrue(rep["complete"])
            self.assertEqual(rep["metrics"]["all"]["states"], {"ok":1})
            f = result/"samples.jsonl"
            return rep["sampling"], [json.loads(line) for line in f.read_text().splitlines()] if f.exists() else []

    def test_faults_dont_halt_and_gap_uses_raw_blocks(self):
        calls = []
        async def metrics(req):
            calls.append(req.url.path)
            n = len(calls)
            if n == 1:
                await asyncio.sleep(1)
            if n == 2:
                return httpx.Response(500)
            if n == 3:
                return httpx.Response(200, text="vllm:kv_cache_usage_perc NaN")
            return httpx.Response(200, text="vllm:num_requests_running 1\nvllm:num_requests_waiting 0\n"
                'vllm:kv_cache_usage_perc{engine="0"} 0.30\n'
                f"vllm:num_preemptions_total {0 if n >= 6 else n}\n")
        stats, rows = self.simulate(metrics, realistic=True)
        self.assertTrue(all(p == "/metrics" for p in calls))
        self.assertEqual(stats["errors"], 3)
        self.assertEqual(rows[0]["error"], "TimeoutError")
        self.assertEqual(rows[3]["reserved_blocks"], 33)
        self.assertAlmostEqual(rows[3]["gap_pp"], 3)
        self.assertEqual(rows[4]["preemptions_since_valid"], 1)
        self.assertTrue(rows[5]["counter_reset"])

    def test_unwritable_metrics_does_not_abort(self):
        with patch("sampling.append",side_effect=OSError("disk")):
            stats, _ = self.simulate(lambda req: httpx.Response(500))
        self.assertIn("OSError", stats["failure"])

    def test_all_metrics_down(self):
        stats, rows = self.simulate(lambda req: httpx.Response(503))
        self.assertGreaterEqual(len(rows), 2)
        self.assertEqual(stats["errors"],len(rows))
        self.assertEqual(stats["workers"]["M0"]["valid"],0)


class CampaignDryRun(unittest.TestCase):
    def test_full_matrix_receipts_and_repair(self):
        """Exercise control flow and receipt validation with synthetic outputs only."""
        def fake_worker(plan, layout, folder, workers):
            return [layout]

        def meters(layout, folder):
            folder.mkdir()
            for i, role in enumerate(h20.LAYOUTS[layout]):
                value = 3 if folder.name == "after" else 1
                (folder/f"worker-{i}.prom").write_text(f"vllm:num_preemptions_total {value}\n")

        def fixture(client, trace, result, variant, args):
            result.mkdir()
            trace = campaign.load(campaign.BASE / trace)
            requests = trace["requests"]
            rows = [dict(id=r["id"], status="ok") for r in requests]
            (result/"requests.jsonl").write_text("".join(json.dumps(r)+"\n" for r in rows))
            policy, admission = campaign.POLICIES[variant]
            data = dict(offered=len(rows), goodput_rps=1, states=dict(ok=len(rows)), slo_fraction=.9)
            campaign.write(result/"summary.json", dict(mode="http",complete=True,unresolved_blocks=[0],
                 metrics=dict(all=data,short=data,long=data),queue={},sampling=dict(workers={},errors=0,skipped_ticks=0)))
            campaign.write(result/"params.json", dict(policy=policy,admission=admission,backfill=variant=="backfill"))
            campaign.write(result/"run.json", {"end_utc":"test"})
            campaign.write(result/"trace.json", trace)

        with tempfile.TemporaryDirectory() as tmp, patch.dict(campaign.os.environ), patch.object(
                campaign.sp,"run"), patch.object(campaign,"launch",fake_worker), patch.object(
                campaign,"snapshot",meters), patch.object(campaign,"run_client",side_effect=fixture) as client, patch("builtins.print"):
            for stage,args,total in [("coarse",[],44),("fine",["--winner","2p2d","--c2","--kv-gib","16"],36)]:
                root = Path(tmp)/stage
                (root/"receipts").mkdir(parents=True)
                (root/"attempts"/"a").mkdir(parents=True)
                p = plan(stage,*args,"--base-rps","0.2")
                campaign.write(root/"plan.json",p)
                campaign.execute(root, "a")
                rows = list(report.records(root))
                self.assertEqual(len(rows), total)
                self.assertEqual(rows[0]["M_preemptions"],8)
                client.reset_mock()
                campaign.execute(root,"unused")
                client.assert_not_called()
                path = root/"attempts"/"a"/p["tasks"][-1]["id"]/"result"/"trace.json"
                path.write_text("{}")
                with self.assertRaises(ValueError):
                    list(report.records(root))
                (root/"attempts"/"b").mkdir()
                campaign.execute(root,"b")
                self.assertEqual(client.call_count,2)  # one warmup, one invalid receipt
                self.assertEqual(len(list(report.records(root))),total)

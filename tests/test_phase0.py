import asyncio
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import unittest

import httpx
from audit import audit
from bench import compare
from h20 import LAYOUTS, model_check, worker
from pd_router import Router
from replay import run
from simulate import simulate
from workload import make_trace, summarize, tokens, validate


class RouterTests(unittest.TestCase):
    def test_capacity_and_deadline(self):
        r = Router(1, [2], 16)
        t = r.reserve("a", 16, 1, 0, 10)
        self.assertEqual(t.blocks, 2)
        self.assertIsNone(r.reserve("b", 8, 8, 1, 10))
        with self.assertRaises(TimeoutError):
            r.reserve("b", 8, 8, 10, 10)
        with self.assertRaises(ValueError):
            r.reserve("b", 32, 1, 0, 10)
        with self.assertRaises(ValueError):
            r.reserve("a", 1, 1, 1, 10)

    def test_late_after_id_reuse(self):
        r = Router(1, [16], 16)
        old = r.reserve("id", 20, 1, 0, 10)
        self.assertTrue(r.prefill_done(old))
        self.assertFalse(r.prefill_done(old))
        self.assertTrue(r.confirm_released(old))
        new = r.reserve("id", 30, 3, 5, 20)
        self.assertFalse(r.confirm_released(old))
        self.assertFalse(r.cancel(old))
        self.assertEqual(r.used, (3,))
        self.assertTrue(r.confirm_released(new))
        self.assertTrue(r.idle)

    def test_cancel_and_timeout(self):
        r = Router(1, [5], 16)
        a, b = [r.reserve(x, 15, 1, 0, 10) for x in "ab"]
        self.assertTrue(r.cancel(a))
        self.assertFalse(r.prefill_done(a))
        self.assertEqual(r.expire(10), [b])
        self.assertEqual(r.expire(11), [])
        self.assertEqual(r.used, (2,))
        for t in [a, b]:
            self.assertTrue(r.confirm_released(t))
            self.assertFalse(r.confirm_released(t))
        self.assertTrue(r.idle)

    def test_restart(self):
        r = Router(1, [10, 10], 16)
        a = r.reserve("a", 16, 1, 0, 10)
        self.assertEqual(r.disconnect(0), [a])
        with self.assertRaises(RuntimeError):
            r.restore(0)
        self.assertEqual(r.reserve("b", 16, 1, 0, 10).decode, 1)
        r.confirm_released(a)
        r.restore(0)
        self.assertEqual(r.reserve("c", 16, 1, 0, 10).decode, 0)

    def test_routing(self):
        for policy, expected in [("shortest", 0), ("round_robin", 0), ("kv", 1)]:
            r = Router(2, [10, 10], 16, policy, admission=False)
            jobs = [r.reserve(str(i), length, 1, 0, 100)
                    for i, length in enumerate([143, 15, 31])]
            self.assertEqual([t.decode for t in jobs], [0, 1, expected])
            self.assertEqual([t.prefill for t in jobs], [0, 1, 1])

    def test_stress_and_drain(self):
        stats, events = simulate(make_trace(rate=100))
        self.assertEqual(stats["requests"], 8000)
        self.assertEqual(stats["remaining_blocks"], (0, 0))
        self.assertEqual(set(stats["states"]), {"ok", "timeout", "restart", "cancel", "queue_timeout"})
        self.assertTrue(any(e["event"] == "ignored" for e in events))
        self.assertTrue(all(0 <= u <= 600 for e in events for u in e["used"]))

    def test_clean(self):
        trace = make_trace()
        self.assertEqual(simulate(trace, faults=False)[0]["states"], {"ok": 160})


class AccountingTests(unittest.TestCase):
    def test_open_loop(self):
        trace = make_trace()
        self.assertEqual(trace, make_trace())
        rows = trace["requests"]
        self.assertEqual([sum(i * 20000 <= r["at_ms"] < (i + 1) * 20000 for r in rows)
                          for i in range(3)], [40, 80, 40])
        self.assertEqual(sum(r["kind"] == "long" for r in rows), 32)
        self.assertEqual(len(tokens(rows[0])), rows[0]["prompt"])
        self.assertEqual(tokens(rows[0]), tokens(rows[0]))
        self.assertEqual(len(make_trace(1, .5, burst=False)["requests"]), 1)
        rows[1]["id"] = rows[0]["id"]
        with self.assertRaises(ValueError):
            validate(trace)

    def test_goodput(self):
        trace = make_trace(2, 2, mix="short", burst=False)
        rows = [dict(id=r["id"], kind="short", late_ms=0, status=status,
                     ttft_ms=ttft, tpot_ms=5, merged=False, itl_ms=[3, 7])
                for r, status, ttft in zip(trace["requests"], ["ok", "ok", "timeout", "rejected"],
                                           [20, 21, 0, 0])]
        out = summarize(trace, rows, {"short": [20, 5]})["all"]
        self.assertEqual((out["slo_fraction"], out["goodput_rps"], out["p99_itl_ms"]), (.25, .5, 7))
        with self.assertRaises(ValueError):
            summarize(trace, rows[:-1], {})


class PlatformTests(unittest.TestCase):
    def test_nixl_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            before, after = [Path(tmp) / p for p in ("before", "after")]
            for folder in [before, after]:
                folder.mkdir()
                for i in range(2):
                    metrics = dict(nixl_num_failed_transfers_total=0, nixl_num_kv_expired_reqs=0,
                                   num_requests_running=0, num_requests_waiting=0, kv_cache_usage_perc=0,
                                   nixl_bytes_transferred_sum=1024 if folder == after and i else 0)
                    (folder / f"worker-{i}.prom").write_text(
                        "".join(f'vllm:{k}{{model_name="a b"}} {v}\n' for k,v in metrics.items()))
            self.assertTrue(audit(before, after)["counter_checks_passed"])
            self.assertFalse(audit(before, before)["counter_checks_passed"])
            with (after / "worker-1.prom").open("a") as f:
                f.write("vllm:nixl_num_failed_transfers_total 1\n")
            self.assertFalse(audit(before, after)["counter_checks_passed"])

    def test_layouts(self):
        for layout, roles in LAYOUTS.items():
            gpus, ports = [], []
            for i, role in enumerate(roles):
                env, cmd = worker(layout, i, Path("/data/model"))
                self.assertEqual(cmd[2], "/data/model")
                self.assertEqual(env["HF_HUB_OFFLINE"], "1")
                gpus.extend(env["CUDA_VISIBLE_DEVICES"].split(","))
                ports.append(cmd[cmd.index("--port") + 1])
                if role != "M":
                    ports.append(env["VLLM_NIXL_SIDE_CHANNEL_PORT"])
                    self.assertEqual(json.loads(cmd[-1])["kv_role"],
                                     "kv_producer" if role == "P" else "kv_consumer")
            self.assertEqual(len(ports), len(set(ports)))
            self.assertEqual(gpus, [str(i) for i in range({"single": 1, "pair": 2}.get(layout, 4))])

    def test_model_headers(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            config = dict(model_type="qwen3", num_hidden_layers=64, num_key_value_heads=8,
                          head_dim=128, quantization_config=dict(quant_method="fp8"))
            (folder / "config.json").write_text(json.dumps(config))
            (folder / "tokenizer.json").write_text("{}")
            index = dict(weight_map={"test": "shard"}, metadata={"total_size": 4})
            (folder / "model.safetensors.index.json").write_text(json.dumps(index))
            header = json.dumps(dict(test=dict(dtype="BF16", shape=[2], data_offsets=[0, 4]))).encode()
            shard = folder / "shard"
            shard.write_bytes(len(header).to_bytes(8, "little") + header + b"1234")
            self.assertEqual(model_check(folder, False)["payload_bytes"], 4)
            for bad in (dict(weight_map={"other":"shard"},metadata={"total_size":4}),
                        dict(weight_map={"test":"shard"},metadata={"total_size":5})):
                (folder / "model.safetensors.index.json").write_text(json.dumps(bad))
                with self.assertRaises(ValueError):
                    model_check(folder,False)
            (folder / "model.safetensors.index.json").write_text(json.dumps(index))
            with self.assertRaises(ValueError):
                model_check(folder, True)
            shard.write_bytes(shard.read_bytes()[:-1])
            with self.assertRaises(ValueError):
                model_check(folder, False)


def parameters():
    return dict(prefills=[], decoders=["http://127.0.0.1:8000"], capacities=[10],
                block_size=16, model="mock", timeout_ms=4000, queue_ms=1000, queue_limit=10,
                policy="kv", admission=True, slo=dict(short=[2000, 100]))


def tiny():
    trace = make_trace(1, 1, mix="short", burst=False)
    trace["requests"][0].update(prompt=6, output=3)
    return trace


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append(data)
        if not data["stream"]:
            metadata = dict(do_remote_prefill=True, remote_block_ids=[[5]], remote_engine_id="e")
            payload = json.dumps(dict(kv_transfer_params=metadata)).encode()
        else:
            lines = [json.dumps(dict(choices=[dict(token_ids=[i])])) for i in (13, 24, 35)]
            payload = "".join(f"data: {line}\r\n\r\n" for line in lines + ["[DONE]"]).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream" if data["stream"] else "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        for i in range(0, len(payload), 7):
            self.wfile.write(payload[i:i+7])


class HTTPTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.params = parameters()

    def test_real_loopback_and_accuracy(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        server.calls = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}"
        self.params["decoders"] = [url]
        for label in ("baseline", "pd"):
            if label == "pd":
                self.params["prefills"] = [url]
            stats = asyncio.run(run(tiny(), self.params, self.out / label))
            self.assertTrue(stats["complete"])
        mixed, pre, dec = server.calls
        self.assertEqual(pre["max_tokens"], 1)
        self.assertEqual(mixed["prompt"], pre["prompt"])
        self.assertEqual(pre["prompt"], dec["prompt"])
        self.assertEqual(dec["kv_transfer_params"]["remote_block_ids"], [[5]])
        self.assertEqual(compare(self.out / "baseline", self.out / "pd")["mismatches"], 0)
        path = self.out / "pd" / "requests.jsonl"
        record = json.loads(path.read_text())
        self.assertTrue(record["request_id"])
        self.assertEqual(record["planned_ms"], 0)
        manifest = json.loads((self.out / "pd" / "run.json").read_text())
        self.assertIn("end_utc", manifest)
        self.assertEqual(manifest["trace_sha256"], json.loads(
            (self.out / "baseline" / "run.json").read_text())["trace_sha256"])
        self.assertEqual((self.out / "pd" / "source" / "pd_router.py").read_bytes(),
                         (Path(__file__).resolve().parents[1] / "pd_router.py").read_bytes())
        record["tokens"][1] = 12
        path.write_text(json.dumps(record))
        self.assertEqual(compare(self.out / "baseline", self.out / "pd")["first"]["offset"], 1)

    def invoke(self, handler, trace=None):
        return asyncio.run(run(trace or tiny(), self.params, self.out / "mock",
                               transport=httpx.MockTransport(handler)))

    def test_missing_metadata(self):
        self.params["prefills"] = ["http://127.0.0.1:8001"]
        result = self.invoke(lambda req: httpx.Response(200, json={}))
        self.assertFalse(result["complete"])
        self.assertEqual(result["unresolved_blocks"], (1,))

    def test_incomplete_stream(self):
        result = self.invoke(lambda req: httpx.Response(200, text='data: {"choices":[{"token_ids":[1]}]}\n'))
        self.assertEqual(result["metrics"]["all"]["states"], {"error": 1})

    def test_timeout_fail_closed(self):
        async def slow(req):
            await asyncio.sleep(2)
            return httpx.Response(200)
        self.params["timeout_ms"] = 100
        trace = tiny()
        trace["requests"].append(dict(trace["requests"][0], id="next", at_ms=900))
        result = self.invoke(slow, trace)
        self.assertEqual(result["metrics"]["all"]["states"], {"timeout": 1, "halted": 1})
        self.assertEqual(result["unresolved_blocks"], (1,))

    def test_merged_tokens(self):
        sse = 'data: {"choices":[{"token_ids":[1,2]}]}\n\ndata: {"choices":[{"token_ids":[3]}]}\n\ndata: [DONE]\n\n'
        result = self.invoke(lambda req: httpx.Response(200, text=sse))
        self.assertEqual(result["metrics"]["all"]["merged_streams"], 1)
        self.assertIsNone(result["metrics"]["all"]["p99_itl_ms"])

    def test_fifo_backpressure(self):
        async def serve(req):
            await asyncio.sleep(.01)
            return httpx.Response(200, text='data: {"choices":[{"token_ids":[1,2,3]}]}\n\ndata: [DONE]\n\n')
        trace = tiny()
        trace["requests"] = [dict(trace["requests"][0], id=str(i)) for i in range(6)]
        self.params.update(capacities=[1], queue_limit=2)
        result = self.invoke(serve, trace)
        self.assertEqual(result["metrics"]["all"]["states"], {"ok": 3, "rejected": 3})
        self.assertEqual(result["unresolved_blocks"], (0,))


if __name__ == "__main__":
    unittest.main()

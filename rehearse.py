"""CPU-only, deterministic 1P2D queue fixture. All HTTP replies and counters are synthetic."""
import argparse
import asyncio
import json
from pathlib import Path
import httpx
import replay


async def simulate_case(out, backfill):
    rows = [dict(id=key, seed=i, at_ms=at, kind="long" if long else "short",
                 prompt=8192 if long else 512, output=128 if long else 256)
            for i, (key, at, long) in enumerate([("busy0",0,1), ("busy1",30,1),
                                                ("head",80,1), ("small",700,0)])]
    params = dict(model="synthetic", prefills=["http://p"], decoders=["http://d0","http://d1"],
                  capacities=[640,600], kv_tokens=[712*16,667*16], block_size=16, timeout_ms=5000,
                  queue_limit=256, queue_ms=3000, policy="kv", admission=True, backfill=backfill,
                  scan=8, bypass_limit=4, aging_ms=500, sample_ms=500, sample_timeout_ms=300,
                  slo=dict(short=[1000,80],long=[4000,80]))
    calls = {}
    long_calls = set()

    async def inference(req):
        body = json.loads(req.content)
        if not body["stream"]:
            return httpx.Response(200,json=dict(kv_transfer_params=dict(
                do_remote_prefill=True,remote_engine_id="mock",remote_block_ids=[[3]])))
        assert "kv_transfer_params" in body
        if body["max_tokens"]==128 and req.url.host not in long_calls:
            long_calls.add(req.url.host)
            await asyncio.sleep(1.3 if req.url.host=="d0" else 1.65)
        else:
            await asyncio.sleep(.02)
        payload = json.dumps(dict(choices=[dict(token_ids=[1]*body["max_tokens"])]))
        return httpx.Response(200,text="data: "+payload+"\n\ndata: [DONE]\n\n")

    async def metrics(req):
        host = req.url.host
        calls[host] = calls.get(host,0)+1
        tick = calls[host]
        if host=="p" and tick==2:
            await asyncio.sleep(1)
        return httpx.Response(200,text="vllm:num_requests_running 1\nvllm:num_requests_waiting 0\n"
            f"vllm:kv_cache_usage_perc {0.8 if tick==2 else 0.2}\n"
            f"vllm:num_preemptions_total {int(tick>=3)}\n")

    summary = await replay.run(dict(requests=rows,window_ms=2000), params,out,
                               httpx.MockTransport(inference), httpx.MockTransport(metrics))
    records = {r["id"]:r for r in map(json.loads,(out/"requests.jsonl").read_text().splitlines())}
    small, head = records["small"], records["head"]
    assert summary["complete"] and summary["mode"]=="mock" and not any(summary["unresolved_blocks"])
    assert summary["metrics"]["all"]["states"]=={"ok":4}
    assert summary["sampling"]["workers"]["P0"]["errors"]==1
    assert summary["sampling"]["workers"]["D0"]["peak_kv"]==.8
    assert (small["dispatch_ms"] < head["dispatch_ms"]) == backfill
    if backfill:
        assert small["excluded_d"]==0 and small["d"]==1 and head["d"]==0
    return dict(mock=True, protected_d=head["protected_d"], small_d=small["d"], head_d=head["d"],
                small_wait_ms=round(small["queue_wait_ms"],2), sampling_errors=summary["sampling"]["errors"],
                **summary["queue"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out",type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=False)
    cases = {key:asyncio.run(simulate_case(args.out/key, key=="C2")) for key in ("C1","C2")}
    result = json.dumps(cases,indent=2)
    (args.out/"mock.json").write_text(result,encoding="utf8")
    print(result)

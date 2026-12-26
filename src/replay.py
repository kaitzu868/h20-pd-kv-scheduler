"""Open-loop dispatch to local vLLM /v1/completions, TP=1 or TP=2 replicas."""
import asyncio
from datetime import datetime, timezone
import hashlib
import json
import platform
import time
import uuid
from pathlib import Path

import httpx
from pd_router import Router, AdmissionQueue
from sampling import Sampler
from workload import summarize, tokens, validate


class ProtocolError(Exception):
    pass


async def receive(response, expected, clock):
    stamps, ids = [], []
    merged = done = False
    async for line in response.aiter_lines():
        if not line or line.startswith(":"):
            continue
        if not line.startswith("data:"):
            raise ProtocolError("expected SSE data")
        data = line[5:].strip()
        if data == "[DONE]":
            done = True
            break
        chunk = json.loads(data)
        if chunk.get("error"):
            raise ProtocolError(str(chunk["error"])[:200])
        for choice in chunk.get("choices", []):
            delta = choice.get("token_ids") or []
            if choice.get("finish_reason") in ("error", "abort"):
                raise ProtocolError("generation interrupted")
            if delta:
                merged |= len(delta) > 1
                ids.extend(delta)
                stamps.append(clock())
    if not done or len(ids) != expected:
        raise ProtocolError(f"stream ended with {len(ids)}/{expected} token IDs, DONE={done}")
    return dict(tokens=ids, first_ms=stamps[0], last_ms=stamps[-1], merged=merged,
                itl_ms=[] if merged else [b - a for a, b in zip(stamps, stamps[1:])])


async def transfer(client, router, t, row, prompt, params, result, clock):
    body = dict(model=params["model"], prompt=prompt, temperature=0, ignore_eos=True,
                max_tokens=row["output"], stream=True, return_token_ids=True,
                add_special_tokens=False)
    result["request_id"] = str(uuid.uuid4())
    headers = {"X-Request-Id": result["request_id"]}
    path = "/v1/completions"
    if params["prefills"]:
        # Pull-mode NIXL: the P response is control data only. D emits the full output.
        kv = dict(do_remote_decode=True, do_remote_prefill=False, remote_engine_id=None,
                  remote_block_ids=None, remote_host=None, remote_port=None,
                  transfer_id=headers["X-Request-Id"])
        pbody = dict(body, max_tokens=1, stream=False, kv_transfer_params=kv)
        response = await client.post(params["prefills"][t.prefill] + path,
                                     json=pbody, headers=headers)
        response.raise_for_status()
        meta = response.json().get("kv_transfer_params")
        if not isinstance(meta, dict) or not meta.get("remote_block_ids") or not meta.get("do_remote_prefill"):
            raise ProtocolError("P did not return pull-mode KV metadata")
        body["kv_transfer_params"] = dict(meta, transfer_id=kv["transfer_id"])
        result["prefill_end_ms"] = clock()
    router.prefill_done(t)
    async with client.stream("POST", params["decoders"][t.decode] + path,
                             json=body, headers=headers) as response:
        response.raise_for_status()
        obs = await receive(response, row["output"], clock)
    obs["ttft_ms"] = obs["first_ms"] - row["at_ms"]
    obs["tpot_ms"] = (obs["last_ms"] - obs["first_ms"]) / max(1, row["output"] - 1)
    result.update(obs)


async def run(trace, params, directory, transport=None, metrics_transport=None):
    validate(trace)
    if len(params["capacities"]) != len(params["decoders"]):
        raise ValueError("need one block budget per D or mixed replica")
    if min(params["timeout_ms"], params["queue_ms"], params["queue_limit"]) <= 0:
        raise ValueError("timeouts and queue limit must be positive")
    router = Router(max(1, len(params["prefills"])), params["capacities"],
                    params["block_size"], params["policy"], params["admission"])
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=False)

    def dump(name, obj):
        (directory / name).write_text(json.dumps(obj, indent=2), encoding="utf8")

    dump("params.json", params)
    dump("trace.json", trace)
    # Keep the exact client revision, even when there is no Git history.
    source = directory / "source"
    source.mkdir()
    for filename in ("bench.py", "pd_router.py", "replay.py", "workload.py", "simulate.py",
                     "sampling.py", "audit.py"):
        (source / filename).write_bytes(Path(__file__).with_name(filename).read_bytes())
    manifest = dict(mode="mock" if transport else "http", python=platform.python_version(),
                    httpx=httpx.__version__, trace_sha256=hashlib.sha256(
                        (directory / "trace.json").read_bytes()).hexdigest(),
                    created_utc=datetime.now(timezone.utc).isoformat())
    dump("run.json", manifest)
    # Materialize before starting the timer. Keep traces bounded on small clients.
    prompts = {row["id"]: tokens(row) for row in trace["requests"]}
    waiting = AdmissionQueue(router, params.get("backfill", False), params.get("scan", 8),
                             params.get("bypass_limit", 4), params.get("aging_ms", 500),
                             global_protect=params.get("global_protect", False))
    results = []
    changed = asyncio.Event()
    halt = asyncio.Event()
    stopped = False

    def notify():
        nonlocal changed
        previous, changed = changed, asyncio.Event()
        previous.set()

    def clock():
        return (time.perf_counter() - start) * 1000

    async def request(row):
        nonlocal stopped
        rid = row["id"]
        target = row["at_ms"]
        if target > clock() and not halt.is_set():
            try:
                await asyncio.wait_for(halt.wait(), max(0, target - clock()) / 1000)
            except asyncio.TimeoutError:
                pass
        result = dict(id=rid, kind=row["kind"], planned_ms=target,
                      late_ms=max(0, clock() - target))
        deadline = target + params["timeout_ms"]
        queue_until = min(target + params["queue_ms"], deadline)
        t = None
        try:
            if stopped:
                result["status"] = "halted"
                return
            if len(waiting) >= params["queue_limit"]:
                result["status"] = "rejected"
                return
            waiting.add(row, clock(), queue_until)
            while not stopped:
                now = clock()
                if now >= queue_until:
                    result["status"] = "queue_timeout"
                    return
                t = waiting.attempt(row, now, deadline, result)
                if t:
                    notify()
                    break
                try:
                    await asyncio.wait_for(changed.wait(), (queue_until - now) / 1000)
                except asyncio.TimeoutError:
                    result["status"] = "queue_timeout"
                    return
            if not t:
                result["status"] = "halted"
                return
            result.update(dispatch_ms=clock(), p=t.prefill if params["prefills"] else None,
                          d=t.decode, blocks=t.blocks, used_at_dispatch=router.used)
            await asyncio.wait_for(transfer(client, router, t, row, prompts[rid],
                                            params, result, clock),
                                   max(0, deadline - clock()) / 1000)
            router.confirm_released(t)
            result["status"] = "ok"
        except (asyncio.TimeoutError, httpx.HTTPError, ValueError, ProtocolError) as exc:
            # An HTTP timeout isn't proof that P and D have released blocks. Stop
            # new admissions and persist the unresolved budget for reconciliation.
            if t:
                router.cancel(t)
            stopped = True
            halt.set()
            result.update(status="timeout" if isinstance(exc, asyncio.TimeoutError) else "error",
                          error=repr(exc)[:300])
        finally:
            waiting.remove(rid, clock(), result)
            notify()
            result.update(end_ms=clock(), remaining=router.used)
            results.append(result)
            log.write(json.dumps(result) + "\n")
            log.flush()

    sampler = Sampler(directory / "samples.jsonl", params, metrics_transport)
    async with httpx.AsyncClient(timeout=None, trust_env=False, transport=transport,
                                 limits=httpx.Limits(max_connections=None,
                                                     max_keepalive_connections=128)) as client:
        with (directory / "requests.jsonl").open("x", encoding="utf8") as log:
            manifest["start_utc"] = datetime.now(timezone.utc).isoformat()
            start = time.perf_counter()
            tasks = [asyncio.create_task(request(r)) for r in trace["requests"]]
            monitor = asyncio.create_task(sampler.run(clock, lambda: (router.used, len(waiting))))
            try:
                await asyncio.gather(*tasks)
            finally:
                sampler.done.set()
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                await monitor
            manifest["end_utc"] = datetime.now(timezone.utc).isoformat()
    dump("run.json", manifest)
    summary = dict(mode="mock" if transport else "http", complete=not stopped and router.idle,
                   sampling=sampler.stats,
                   queue=dict(hol_ms=waiting.blocked_ms, backfills=waiting.backfills,
                              protections=waiting.protections),
                   unresolved_blocks=router.used, metrics=summarize(trace, results, params["slo"]))
    dump("summary.json", summary)
    return summary

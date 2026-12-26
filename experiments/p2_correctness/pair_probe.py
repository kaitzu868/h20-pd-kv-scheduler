"""Loopback-only failure injection after the managed pair's normal transfer."""
import json
import sys
import time
import uuid
from pathlib import Path

import httpx

from audit import BYTES, FAIL, EXPIRED, LATE, GAUGES, parse
from pair_prep import LEASE
from workload import tokens

URL = ["http://127.0.0.1:8000", "http://127.0.0.1:8001"]
CASES = ("cancel_decode", "orphan_prefill", "recovery")


def check_delta(first, last, case):
    """Return pending conditions. Never accept an unexplained drop/reset."""
    pending = []
    for i, (a, b) in enumerate(zip(first, last, strict=True)):
        for key in GAUGES:
            if b[key] < 0 or a[key] != 0:
                raise ValueError("invalid or non-idle baseline " + key)
            if b[key] != 0:
                pending.append(f"worker {i} {key}")
        for key in ("process_start_time_seconds", FAIL, EXPIRED, LATE, BYTES):
            if key not in a and key not in b and key not in ([EXPIRED] if not i else [BYTES, FAIL]):
                continue
            if key not in a or key not in b:
                raise ValueError("missing counter " + key)
            delta = b[key] - a[key]
            if delta < 0:
                raise ValueError("counter reset " + key)
            if key == BYTES:
                if i == 1 and case != "orphan_prefill" and delta == 0:
                    pending.append("no D transfer")
                if i == 1 and case == "orphan_prefill" and delta:
                    raise ValueError("unexpected D read")
            elif key == EXPIRED and case == "orphan_prefill" and i == 0:
                if delta == 0:
                    pending.append("no P lease expiration")
                elif delta != 1:
                    raise ValueError("unexpected expiration count")
            elif delta:
                raise ValueError(f"worker {i} unexpected {key} delta {delta}")
    return pending


def inject(client, case, request_id):
    row = dict(seed=31908, prompt=512, output=256 if case == "cancel_decode" else 16)
    headers = {"X-Request-Id": request_id}
    body = dict(model="qwen32-fp8", prompt=tokens(row), temperature=0, ignore_eos=True,
                return_token_ids=True, add_special_tokens=False)
    kv = dict(do_remote_decode=True, do_remote_prefill=False, remote_engine_id=None,
              remote_block_ids=None, remote_host=None, remote_port=None, transfer_id=request_id)
    p = client.post(URL[0]+"/v1/completions", headers=headers,
                    json=dict(body, max_tokens=1, stream=False, kv_transfer_params=kv))
    p.raise_for_status()
    meta = p.json().get("kv_transfer_params")
    if not isinstance(meta, dict) or not meta.get("do_remote_prefill") or not meta.get("remote_block_ids"):
        raise ValueError("P did not return a usable block table")
    if case == "orphan_prefill":
        return dict(sent_to_d=False)
    request = dict(body, max_tokens=row["output"], stream=True,
                   kv_transfer_params=dict(meta, transfer_id=request_id))
    seen = 0
    with client.stream("POST", URL[1]+"/v1/completions", headers=headers, json=request) as d:
        d.raise_for_status()
        for line in d.iter_lines():
            if not line or line.startswith(":"):
                continue
            if not line.startswith("data:"):
                raise ValueError("invalid SSE")
            payload = line[5:].strip()
            if payload == "[DONE]":
                if case != "recovery" or seen != row["output"]:
                    raise ValueError("D finished before cancellation or missing tokens")
                return dict(sent_to_d=True, completed=seen)
            chunk = json.loads(payload)
            if chunk.get("error"):
                raise ValueError("D error during probe")
            for choice in chunk.get("choices", []):
                if choice.get("finish_reason") in ("abort", "error"):
                    raise ValueError("unexpected abort")
                seen += len(choice.get("token_ids") or [])
                if case == "cancel_decode" and seen >= 8:
                    if seen >= row["output"] or choice.get("finish_reason"):
                        raise ValueError("stream finished before cancellation")
                    return dict(sent_to_d=True, client_closed_at_token=seen)
    raise ValueError("missing DONE")


def run(out, transport=None, interval=.5, max_wait=LEASE+25):
    out.mkdir(parents=True, exist_ok=False)
    start = time.monotonic()
    def log(**data):
        with (out/"events.jsonl").open("a", encoding="utf8") as f:
            print(json.dumps(dict(elapsed_s=round(time.monotonic()-start, 3), **data)), file=f)

    with httpx.Client(trust_env=False, timeout=30, transport=transport) as requests, \
            httpx.Client(trust_env=False, timeout=2, transport=transport) as metrics:
        def snapshot(label):
            results = []
            for i in range(2):
                resp = metrics.get(URL[i]+"/metrics")
                resp.raise_for_status()
                (dest/f"{label}-{i}.prom").write_bytes(resp.content)
                results.append(parse(resp.text))
            return results
        for case in CASES:
            dest = out / case
            dest.mkdir()
            request_id = "p2-" + uuid.uuid4().hex
            log(case=case, event="start", request_id=request_id, seed=31908, prompt=512,
                max_tokens=256 if case == "cancel_decode" else 1 if case == "orphan_prefill" else 16)
            try:
                first = snapshot("before")
                for values in first:
                    if any(values[k] != 0 for k in GAUGES):
                        raise ValueError("non-idle probe baseline")
                response = inject(requests, case, request_id)
                log(case=case, event="injected", **response)
                deadline = time.monotonic() + max_wait
                stable = 0
                while True:
                    try:
                        last = snapshot("after")
                    except httpx.HTTPError as exc:
                        stable = 0
                        log(case=case, event="scrape_failed", error=str(exc)[:150])
                    else:
                        pending = check_delta(first, last, case)
                        log(case=case, event="sample", metrics=last, pending=pending)
                        stable = 0 if pending else stable + 1
                        if stable == 2:
                            break
                    if time.monotonic() >= deadline:
                        raise TimeoutError("no confirmed recovery for " + case)
                    time.sleep(interval)
                log(case=case, event="verified")
            except Exception as exc:
                log(case=case, event="failed", error=str(exc)[:250])
                try:
                    snapshot("failure")
                except Exception as diagnostic:
                    log(case=case, event="snapshot_failed", error=str(diagnostic)[:150])
                raise
    (out/"passed.json").write_text(json.dumps(dict(verified=CASES)), encoding="utf8")


if __name__ == "__main__":
    run(Path(sys.argv[1]))

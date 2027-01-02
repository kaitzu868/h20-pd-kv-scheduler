"""Audit trial results and reject missing, stale or unpaired evidence."""

import json
from statistics import median

from design import SLO, crossing, csv_rows, h20, read, save, sha, workload

# isort: split
import audit


def counters(roles, before, after, requests, results, tp):
    expected = [0] * len(roles)
    for r in results:
        if r["status"] == "ok" and "P" in roles:
            d = roles.count("P") + r["d"]
            if roles[d] != "D" or roles[r["p"]] != "P":
                raise ValueError("invalid route")
            expected[d] += requests[r["id"]]["prompt"] * 262144
    out = []
    for i, role in enumerate(roles):
        pre, post = before[i], after[i]
        start = "process_start_time_seconds"
        if start not in pre or pre[start] != post.get(start):
            raise ValueError("process changed")
        if any(m.get(k) != 0 for m in (pre, post) for k in audit.GAUGES):
            raise ValueError("not drained")
        preempt = post[audit.PREEMPT] - pre[audit.PREEMPT]
        if preempt < 0:
            raise ValueError("counter reset")
        if role != "M":
            for k in (audit.EXPIRED, audit.LATE, audit.FAIL):
                if pre[k] != post[k]:
                    raise ValueError("transfer failure: " + k)
        delta = post[audit.BYTES] - pre[audit.BYTES] if role == "D" else 0
        if delta != expected[i]:
            raise ValueError(
                f"worker {i} NIXL {delta} != expected {expected[i]} (TP={tp}, check rank aggregation)"
            )
        out.append(
            {
                "instance": i,
                "role": role,
                "expected": expected[i],
                "observed": delta,
                "preemptions": preempt,
            }
        )
    return out


def reduce_trial(path, layout, job, mock=False):
    folder = path / "result"
    t = read(path / "trace.json")
    if t != read(folder / "trace.json"):
        raise ValueError("replay changed trace")
    rq = {r["id"]: r for r in t["requests"]}
    done = [json.loads(l) for l in (folder / "requests.jsonl").read_text().splitlines()]
    summary = read(folder / "summary.json")
    if (
        len(done) != len(rq)
        or set(rq) != {r["id"] for r in done}
        or not summary["complete"]
    ):
        raise ValueError("incomplete run")
    for r in done:
        row = rq[r["id"]]
        if r["kind"] != row["kind"] or r["planned_ms"] != row["at_ms"]:
            raise ValueError("arrival differs")
        if r["status"] != "ok" or len(r["tokens"]) != row["output"]:
            raise ValueError("incomplete generation")
        if abs(r["first_ms"] - r["planned_ms"] - r["ttft_ms"]) > 1e-4:
            raise ValueError("TTFT mismatch")
    stat = workload.summarize(t, done, SLO)
    if stat != summary["metrics"]:
        raise ValueError("SLO mismatch")
    roles = h20.LAYOUTS[layout]
    before, after = (
        [
            audit.parse((path / phase / f"worker-{i}.prom").read_text())
            for i in range(len(roles))
        ]
        for phase in ("before", "after")
    )
    delta = counters(
        roles, before, after, rq, done, 2 if layout.startswith("tp2") else 1
    )
    save(path / "audit.json", delta)
    m = stat["all"]
    samples = summary["sampling"]
    workers = samples["workers"]
    seconds = t["window_ms"] / 1000
    # In overload, draining after the offered window inflates generated tokens/s.
    wall = max(seconds, max(r["end_ms"] for r in done) / 1000)
    in_window = sum(1 for r in done if r["end_ms"] <= 1000 * seconds)
    valid = (
        not samples.get("failure")
        and len(workers) == len(roles)
        and all(
            v["valid"]
            >= max(
                1, int(min(seconds, max(r["end_ms"] for r in done) / 1000) * 2 * 0.90)
            )
            and not v.get("counter_reset")
            for v in workers.values()
        )
        and (mock or m["p99_late_ms"] <= 50)
    )
    return dict(
        **job,
        layout=layout,
        mode="simulation" if mock else "measured",
        trace=sha(path / "trace.json"),
        offered=len(done),
        passed=m["slo_pass"],
        goodput=m["goodput_rps"],
        fraction=m["slo_fraction"],
        completed_in_window=in_window,
        generated_tps_with_drain=sum(r["output"] for r in rq.values()) / wall,
        drain_s=wall - seconds,
        send_delay_p99=m["p99_late_ms"],
        ttft_p99_ms=m["p99_ttft_ms"],
        tpot_p99_ms=m["p99_tpot_ms"],
        short_ttft_p99=stat.get("short", {}).get("p99_ttft_ms"),
        long_ttft_p99=stat.get("long", {}).get("p99_ttft_ms"),
        peak_kv=max((v.get("peak_kv", 0) for v in workers.values()), default=None),
        preemptions=sum(x["preemptions"] for x in delta),
        valid=valid,
        sample_errors=samples["errors"],
        expected_bytes=sum(x["expected"] for x in delta),
    )


def report(root, rows, meta):
    by_key = {}
    groups = {}
    for r in rows:
        key = r["shape"], r["seed"], r["rate"], r["tag"]
        if by_key.setdefault(key, r["trace"]) != r["trace"]:
            raise ValueError("different input at matched point")
        if r["tag"] == "point":
            groups.setdefault(r["layout"] + "-" + r["shape"], []).append(r)
    csv_rows(root / "points.csv", rows)
    brackets = {k: crossing(v) for k, v in groups.items()}
    save(
        root / "report.json",
        dict(
            **meta,
            points=len(rows),
            valid=sum(r["valid"] for r in rows),
            pass_rate_threshold=0.95,
            brackets=brackets,
        ),
    )
    finals = {}
    for r in rows:
        if r["tag"] == "confirm" and r["valid"]:
            finals.setdefault((r["layout"], r["shape"], r["rate"]), []).append(r)
    summary = []
    for (layout, shape, rate), items in finals.items():
        if len(items) != 3 or len({r["seed"] for r in items}) != 3:
            raise ValueError("need three independent confirmations")
        summary.append(
            dict(
                layout=layout,
                shape=shape,
                rate=rate,
                mode=items[0]["mode"],
                worst_pass=min(x["fraction"] for x in items),
                **{
                    k: median(r[k] for r in items)
                    for k in ("goodput", "ttft_p99_ms", "tpot_p99_ms")
                },
            )
        )
    csv_rows(root / "confirmed.csv", summary)

"""Reproducible token-ID workloads and client-side SLO accounting."""
from collections import Counter
from math import ceil, isfinite
import random


def make_trace(seconds=60, rate=2, seed=42, mix="mixed", burst=True, long_prompt=8192):
    if not (seconds > 0 and rate > 0 and isfinite(seconds * rate)):
        raise ValueError("positive, finite duration and RPS required")
    if mix not in ("short", "long", "mixed"):
        raise ValueError("unknown mix")
    rng = random.Random(seed)
    rows = []
    # Middle third of the measurement window runs at twice the offered load.
    duration = seconds * (4 / 3 if burst else 1)
    for i in range(ceil(duration * rate)):
        at = i / rate
        if burst and at >= seconds / 3:
            at = (at + seconds / 3) / 2 if at < seconds else at - seconds / 3
        if round(at * 1000, 6) >= seconds * 1000:
            break
        if i % 5 == 0:
            group = ["short"] * 4 + ["long"]
            rng.shuffle(group)
        kind = group.pop() if mix == "mixed" else mix
        prompt, output = (512, 256) if kind == "short" else (long_prompt, 128)
        rows.append(dict(id=f"r{i:06d}", at_ms=round(at * 1000, 6),
                         kind=kind, prompt=prompt, output=output,
                         seed=rng.getrandbits(32)))
    return dict(window_ms=seconds * 1000, seed=seed, rate=rate, mix=mix,
                burst=burst, requests=rows)


def tokens(row):
    rng = random.Random(row["seed"])
    return [rng.randrange(1000, 30000) for _ in range(row["prompt"])]


def validate(trace):
    ids = set()
    last = 0
    for r in trace["requests"]:
        if (r["id"] in ids or not r["id"] or r["kind"] not in ("short", "long")
                or not last <= r["at_ms"] < trace["window_ms"]
                or not all(isinstance(r[k], int) for k in ("prompt", "output", "seed"))
                or min(r["prompt"], r["output"]) < 1 or r["prompt"] + r["output"] > 16384):
            raise ValueError(f"bad trace row {r}")
        ids.add(r["id"])
        last = r["at_ms"]
    if not ids:
        raise ValueError("empty trace")


def p99(values):
    values = sorted(values)
    return round(values[ceil(.99 * len(values)) - 1], 4) if values else None


def summarize(trace, results, slo):
    """SLO thresholds in ms, fixed before replay. Missing or duplicate rows invalidate a run."""
    if Counter(r["id"] for r in results) != Counter(r["id"] for r in trace["requests"]):
        raise ValueError("incomplete or duplicate outcomes")
    report = {}
    for kind in ("all", "short", "long"):
        rows = [r for r in results if kind == "all" or r["kind"] == kind]
        if not rows:
            continue
        ok = [r for r in rows if r["status"] == "ok"]
        good = sum(r["ttft_ms"] <= slo[r["kind"]][0] and
                   r["tpot_ms"] <= slo[r["kind"]][1] for r in ok)
        report[kind] = {
            "offered": len(rows), "states": dict(Counter(r["status"] for r in rows)),
            "slo_pass": good, "slo_fraction": good / len(rows),
            "goodput_rps": good * 1000 / trace["window_ms"],
            "p99_ttft_ms": p99(r["ttft_ms"] for r in ok),
            "p99_tpot_ms": p99(r["tpot_ms"] for r in ok),
            "p99_late_ms": p99(r["late_ms"] for r in rows),
            "p99_queue_ms": p99(r["queue_wait_ms"] for r in rows if "queue_wait_ms" in r),
            "backfills": sum("backfill_for" in r for r in rows),
            "queue_timeout_fraction": sum(r["status"] == "queue_timeout" for r in rows) / len(rows),
            "merged_streams": sum(r["merged"] for r in ok),
            "p99_itl_ms": (None if any(r["merged"] for r in ok) else
                           p99(dt for r in ok for dt in r["itl_ms"])),
        }
    return report

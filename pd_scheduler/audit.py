"""Conservative single-host, 1P1D NIXL counter comparison for the pair smoke run."""
import argparse
import json
import math
from pathlib import Path
import re
import sys

BYTES = "vllm:nixl_bytes_transferred_sum"
PREEMPT = "vllm:num_preemptions"
FAIL = "vllm:nixl_num_failed_transfers"
EXPIRED = "vllm:nixl_num_kv_expired_reqs"
LATE = "vllm:nixl_num_notifications_after_expiry"
GAUGES = ["vllm:num_requests_running", "vllm:num_requests_waiting", "vllm:kv_cache_usage_perc"]


def parse(text):
    metrics = {}
    for line in text.splitlines():
        m = re.match(r"^([\w:]+)(?:\{.*\})?\s+([^\s]+)", line)
        if not m:
            continue
        name, value = m.groups()
        name = name.removesuffix("_total")
        if name in [BYTES, FAIL, EXPIRED, LATE, PREEMPT, *GAUGES, "process_start_time_seconds"]:
            val = float(value)
            if not math.isfinite(val):
                raise ValueError("invalid metric " + name)
            metrics[name] = metrics.get(name, 0) + val
    return metrics


def audit(before, after):
    issues, changes = [], {}
    for i, role in enumerate(["P", "D"]):
        first, last = [parse((Path(p) / f"worker-{i}.prom").read_text(encoding="utf8"))
                       for p in (before, after)]
        delta = {}
        if first.get("process_start_time_seconds") != last.get("process_start_time_seconds"):
            issues.append(f"{role} process changed")
        for name in (BYTES, FAIL, EXPIRED, LATE):
            if name in first and name in last:
                value = last[name] - first[name]
                delta[name] = value
                if value < 0 or (name != BYTES and value > 0):
                    issues.append(f"{role} {name} delta {value}")
            elif (role == "D" and name in (FAIL, BYTES)) or (role == "P" and name == EXPIRED):
                issues.append(f"{role} missing counter {name}")
        for name in GAUGES:
            if name not in last or name not in first:
                issues.append(f"{role} missing gauge {name}")
            elif name == GAUGES[-1]:
                if last[name] > first[name] + 1e-5:
                    issues.append(f"{role} KV usage above starting level")
            elif first[name] != 0 or last[name] != 0:
                issues.append(f"{role} worker busy at snapshot")
        if role == "D" and delta.get(BYTES, 0) <= 0:
            issues.append("no increase in D transfer bytes")
        changes[role] = delta
    return dict(counter_checks_passed=not issues, changes=changes, review=issues,
                note="Counters alone do not establish NVLink transport or token equivalence.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before")
    parser.add_argument("after")
    args = parser.parse_args()
    report = audit(args.before, args.after)
    print(json.dumps(report, indent=2))
    sys.exit(int(not report["counter_checks_passed"]))

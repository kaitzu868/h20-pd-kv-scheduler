"""Offline quota sensitivity only. Freeze each P3 dispatch-to-release duration."""
import csv
import heapq
import json
from pathlib import Path
import zipfile

from campaign import digest
from pd_router import AdmissionQueue, Router
from workload import make_trace

P3_SHA = "40d81900499e5b52d9f72643caeb5cfda34af9e712968ebc74ee76e3bb519fa9"


def replay(trace, duration, cap, backfill):
    router = Router(3, [cap], 16)
    q = AdmissionQueue(router, backfill)
    by_id = {r["id"]: r for r in trace["requests"]}
    events = [(r["at_ms"], 2, r["id"]) for r in trace["requests"]]
    heapq.heapify(events)
    tickets, outcomes = {}, {}
    peak = 0
    while events:
        now, event, rid = heapq.heappop(events)
        if event == 0:
            router.confirm_released(tickets.pop(rid))
        elif event == 1:
            if rid in q.items:
                q.remove(rid, now, outcomes[rid])
                outcomes[rid]["timeout"] = True
        else:
            outcomes[rid] = {}
            q.add(by_id[rid], now, now+3000)
            heapq.heappush(events, (now+3000, 1, rid))
        while q.items:
            for key in list(q.items)[:q.scan+1]:
                ticket = q.attempt(by_id[key], now, now+180000, outcomes[key])
                if ticket:
                    tickets[key] = ticket
                    peak = max(peak, router.used[0])
                    heapq.heappush(events, (now+duration[key], 0, key))
                    break
            else:
                break
    if not router.idle or q.items or len(outcomes) != len(by_id):
        raise ValueError("unresolved replay")
    return dict(peak_blocks=peak, hol_ms=round(q.blocked_ms), backfills=q.backfills,
                protections=q.protections, timeouts=sum("timeout" in v for v in outcomes.values()))


def estimate(path):
    if digest(path) != P3_SHA:
        raise ValueError("unexpected P3 evidence")
    with zipfile.ZipFile(path) as z:
        for seed in [101, 202, 303]:
            suffix = f"/3p1d_burst80_seed{seed}_shortest_01/result/"
            name, = [n for n in z.namelist() if n.endswith(suffix+"requests.jsonl")]
            rows = list(map(json.loads, z.read(name).splitlines()))
            trace = make_trace(seconds=120, rate=1.6, seed=seed)
            if json.loads(z.read(name.replace("requests.jsonl","trace.json"))) != trace:
                raise ValueError("trace changed")
            duration = {r["id"]: r["end_ms"]-r["dispatch_ms"] for r in rows if r["status"]=="ok"}
            peak = max(r["used_at_dispatch"][0] for r in rows)
            for gib in (24, 16, 14, 13, 12, 11, 10, 8):
                cap = gib*256*90//100
                for bf in (False, True):
                    yield dict(seed=seed, p3_peak_blocks=peak, gib=gib, budget=cap,
                               policy="C2" if bf else "C1", **replay(trace,duration,cap,bf))


if __name__ == "__main__":
    path = Path("out/evidence-p3main-20261224T143954Z-414446e3.zip")
    rows = list(estimate(path))
    with Path("out/P4-sensitivity.csv").open("w", newline="", encoding="utf8") as f:
        writer = csv.DictWriter(f,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

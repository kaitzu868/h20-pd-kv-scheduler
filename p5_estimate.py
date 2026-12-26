"""Offline only. Freeze 2P2D P3 shortest dispatch-to-release durations.
Not an engine simulator. No GPU, serving, kernel preemption or throughput inference.
Run from project root with python p5_estimate.py.
"""
import csv
import heapq
import json
from pathlib import Path
import zipfile

from audit import GAUGES
import p4_estimate as p
from p3 import require
from pd_router import Router, AdmissionQueue

QUOTAS = (7, 8, 8.125, 8.25, 8.375, 8.5, 8.625, 8.75, 8.875, 9, 10, 11, 12, 14, 16)
RELEASE, TIMEOUT, ARRIVAL = range(3)


def replay(trace, dur, gib, kind):
    cap = int(gib*256*.9)
    router = Router(2, [cap, cap], 16, policy="kv")
    q = AdmissionQueue(router, kind!="fifo", global_protect=kind=="global")
    req = {a["id"]:a for a in trace["requests"]}
    events = [(a["at_ms"],ARRIVAL,a["id"]) for a in req.values()]
    heapq.heapify(events)
    out = {k:{} for k in req}
    active = {}
    while events:
        now,event,k = heapq.heappop(events)
        if event==RELEASE:
            router.confirm_released(active.pop(k))
        elif event==TIMEOUT:
            if k in q.items:
                q.remove(k,now,out[k])
                out[k]["timeout"] = True
            else:
                continue  # A dispatched request no longer has a queue deadline.
        else:
            q.add(req[k],now,now+3000)
            heapq.heappush(events,(now+3000,TIMEOUT,k))
        while q.items:
            for key in list(q.items)[:1+q.scan]:
                ticket = q.attempt(req[key],now,now+180000,out[key])
                if ticket:
                    require(out[key].get("excluded_d")!=ticket.decode,"protected D used")
                    active[key] = ticket
                    heapq.heappush(events,(now+dur[key],RELEASE,key))
                    break
            else:
                break
    require(router.idle and not q.items,"not drained")
    return (q.protections, q.backfills, sum(o.get("excluded_d") is not None for o in out.values()),
            sum(o.get("timeout",False) for o in out.values()),
            sum(o["queue_wait_ms"]>500 for k,o in out.items() if req[k]["kind"]=="long"))


if __name__=="__main__":
    path = next(path for path in Path("out").glob("evidence-p3main-*.zip") if p.digest(path)==p.P3_SHA)
    out = []
    with zipfile.ZipFile(path) as z:
        for seed in (101,202,303):
            key=f'/2p2d_burst80_seed{seed}_shortest_01/result/'
            name,=[n for n in z.namelist() if n.endswith(key+'requests.jsonl')]
            rows=list(map(json.loads,z.read(name).splitlines()))
            trace=json.loads(z.read(name.replace('requests.jsonl','trace.json')))
            require(trace==p.make_trace(seconds=120,rate=1.6,seed=seed,burst=True),"changed trace")
            dur={r['id']:r['end_ms']-r['dispatch_ms'] for r in rows if r['status']=='ok'}
            require(len(dur)==256,"missing service times")
            samples=list(map(json.loads,z.read(name.replace('requests.jsonl','samples.jsonl')).splitlines()))
            print('seed',seed,'D peaks GiB',[round(max(x[GAUGES[-1]]*x['physical_blocks']/256 for x in samples if x['worker']==d),3) for d in ('D0','D1')])
            for gib in QUOTAS:
                for kind in ['fifo','global','local']:
                    protects,bfs,other,timeouts,long_wait=replay(trace,dur,gib,kind)
                    out.append(dict(seed=seed,quota_per_d_gib=gib,policy=kind,
                          protections=protects,backfills=bfs,backfills_on_other_d_while_protected=other,
                          queue_timeouts=timeouts,long_wait_over_500ms=long_wait))
    with Path('out/P5-sensitivity.csv').open('w',newline='',encoding='utf8') as f:
        w=csv.DictWriter(f,fieldnames=list(out[0]))
        w.writeheader()
        w.writerows(out)
    print('simulations',len(out))

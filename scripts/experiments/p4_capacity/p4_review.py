"""Recalculate P4 metrics, routing events and hardware counters from a verified archive."""
import argparse
import csv
import json
from pathlib import Path
import re
import statistics
import tempfile
import zipfile

import audit
import campaign as c
import p4
from p3 import require
from p3_transport import counters


def csv_file(path, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as out:
        writer = csv.DictWriter(out,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def review_task(base, row):
    trace = c.load(base/"result/trace.json")
    req = {r["id"]:r for r in trace["requests"]}
    data = {r["id"]:r for r in map(json.loads,c.read(base/"result/requests.jsonl").splitlines())}
    samples = list(map(json.loads,c.read(base/"result/samples.jsonl").splitlines()))
    good = 0
    total = 0
    items = []
    for key, r in req.items():
        q = data[key]
        ok = q["status"]=="ok"
        short = r["kind"]=="short"
        limit = 1000 if short else 4000
        passed = False
        if ok:
            require(q["d"]==0 and 0<=q["p"]<=2 and q["blocks"]==(48 if short else 520),key)
            require(len(q["tokens"])==r["output"],"token count")
            require(q["ttft_ms"]==q["first_ms"]-r["at_ms"] and
                    q["tpot_ms"]==(q["last_ms"]-q["first_ms"])/(r["output"]-1),key)
            total += 262144*r["prompt"]
            passed = q["ttft_ms"]<=limit and q["tpot_ms"]<=80
            good += int(passed)
        if "backfill_for" in q:
            head = data[q["backfill_for"]]
            require(short and head["kind"]=="long" and row["policy"]=="C2", "invalid bypass")
            require(q["dispatch_ms"]<=head.get("dispatch_ms",head["end_ms"]), "head already served")
        items.append(dict(seed=row["seed"],policy=row["policy"],id=key,kind=r["kind"],
                          status=q["status"],passed=int(passed),at_ms=r["at_ms"],
                          queue_ms=q.get("queue_wait_ms"),ttft_ms=q.get("ttft_ms"),tpot_ms=q.get("tpot_ms"),
                          dispatch_ms=q.get("dispatch_ms"),end_ms=q["end_ms"],hol_ms=q.get("hol_ms"),
                          backfill_for=q.get("backfill_for"),protected=q.get("protected_d") is not None,
                          used_blocks=q["used_at_dispatch"][0] if ok else None))
    require(good==row["passed"] and len(items)==row["offered"],"count")
    require(sum(bool(v["backfill_for"]) for v in items)==row["backfills"],"bypass count")
    require(sum(v["protected"] for v in items)==row["protections"],"guard count")
    require(abs(sum(v["hol_ms"] or 0 for v in items)-row["hol_ms"])<1e-4,"head waiting")
    for i in range(4):
        a,b=[audit.parse(c.read(base/part/f"worker-{i}.prom")) for part in ("before","after")]
        require(all(a[k]==b[k]==0 for k in audit.GAUGES),"missing idle snapshot")
        for k in ("process_start_time_seconds",audit.LATE,audit.EXPIRED,audit.FAIL):
            require(a[k]==b[k],"counter "+k)
        if i==3:
            require(b[audit.BYTES]-a[audit.BYTES]==total,"NIXL bytes")
            require(b[audit.PREEMPT]-a[audit.PREEMPT]==row["d_preempt"],"preemptions")
    before,after=[counters((base/f"nvlink-{side}.txt").read_bytes()) for side in ("before","after")]
    valid=len(before)==144 and before.keys()==after.keys() and all(after[k]>=v for k,v in before.items())
    rx=sum(after[k]-v for k,v in before.items() if k[0]==3 and k[2]=="Rx") if valid else None
    log=c.read(base.parent/"3p1d/worker-3.log")
    ipc=bool(re.search(r"remote memory read by ucp_get.*into cuda.*from cuda[\s\S]{0,900}zero-copy\s*\| cuda_ipc/cuda",log))
    series=[dict(seed=row["seed"],policy=row["policy"],ms=v["at_ms"],queue=v["queue"],
                 reserved=v["reserved_blocks"],kv=v[audit.GAUGES[-1]]) for v in samples
                 if v["worker"]=="D0" and "error" not in v]
    require(max((s["kv"] for s in series),default=None)==row["d_peak"],"sample peak")
    row.update(nixl_gib=total/2**30,nvlink_gap_kib=rx-total/1024 if valid else None,cuda_ipc=ipc,
               sampled=len(series),max_blocks=max(v["used_blocks"] or 0 for v in items),
               drain_ms=max(0,max(v["end_ms"] for v in items)-trace["window_ms"]),
               merged=sum(r.get("merged",False) for r in data.values()),
               sample_errors=sum("error" in r for r in samples),
               skipped=c.load(base/"result/summary.json")["sampling"]["skipped_ticks"])
    return items,series


def evaluate(source,out):
    out.mkdir(parents=True,exist_ok=True)
    checksum = c.digest(source)
    require(checksum==c.read(source.with_suffix(".sha256")).split()[0],"checksum")
    with tempfile.TemporaryDirectory() as temp, zipfile.ZipFile(source) as z:
        require(z.testzip() is None,"archive CRC")
        z.extractall(temp)
        root=Path(temp)/"runs/p4kv14"
        plan=c.load(root/"plan.json")
        for name,digest in plan["files"].items():
            require(name in p4.FILES and c.digest(Path(temp)/name)==digest, "source "+name)
        expected=c.recipe("p4",[],1,4096,plan["model"])
        # Compare against the verified source set shipped with this historical run.
        require(set(expected["files"]) == set(plan["files"]), "source manifest changed")
        expected["files"] = plan["files"]
        require(plan==expected,"plan changed")
        require(c.accepted(root,plan["tasks"][0],c.fingerprint(plan)), "receipts")
        folder=root/"attempts"/c.read(root/"current").strip()
        status=c.load(folder/"status.json")
        require(status["state"]=="DONE","not done")
        sub=p4.stage_plan(plan)
        pilot=root/"stages/pilot"
        summary,rows=p4.evaluate(pilot,sub)
        requests,series=[],[]
        for task,row in zip(sub["tasks"][:len(rows)],rows,strict=True):
            base=pilot/"attempts"/row["attempt"]/task["id"]
            detail,history=review_task(base,row)
            requests.extend(detail)
            series.extend(history)
        summary.update(sha256=checksum,elapsed_s=status["elapsed_s"])
        csv_file(out/"trials.csv",rows)
        csv_file(out/"requests.csv",requests)
        if series:
            csv_file(out/"samples.csv",series)
        if summary["paired_C2_minus_C1"]:
            csv_file(out/"paired.csv",summary["paired_C2_minus_C1"])
        c.write(out/"summary.json",summary)
        print(summary["selection"],summary["quality_review"],"requests",len(requests),
              "returned",sum(r["returned"] for r in rows),"passed",sum(r["passed"] for r in rows))
        print("paired",summary.get("median_paired_delta"))
        return summary,rows,requests,series


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("source",type=Path)
    cli.add_argument("out",type=Path)
    args=cli.parse_args()
    evaluate(args.source,args.out)

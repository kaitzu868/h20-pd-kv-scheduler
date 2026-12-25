"""Recalculate a completed P3 run from a local raw archive. No GPU or network needed."""
import csv
import hashlib
import json
from pathlib import Path
import re
import sys
import zipfile
from statistics import median

import p3_review
import p3_stats
import p3_transport
import p3_view


def need(ok, message):
    if not ok:
        raise ValueError(message)


def digest(f):
    with f.open("rb") as stream:
        h=hashlib.sha256()
        for block in iter(lambda:stream.read(1024*1024), b""):
            h.update(block)
    return h.hexdigest()


def process(source, dest):
    chk=source.with_suffix(".sha256")
    need(digest(source)==chk.read_text(encoding="utf8").split()[0],"raw archive SHA-256")
    p3_review.review(source,dest)
    report=json.loads((dest/"verified.json").read_text(encoding="utf8"))
    need(not report["simulation"] and report["state"]=="DONE","expected completed hardware run")
    need(all(s["planned"]==s["passed"] for s in report["stages"].values()),"stage totals")
    p3_stats.aggregate(dest)
    p3_transport.verify(source,dest)
    p3_view.build(dest,dest/"H20.html")
    stats=json.loads((dest/"aggregate.json").read_text(encoding="utf8"))
    with (dest/"trials.csv").open(encoding="utf-8-sig") as f:
        trials=list(csv.DictReader(f))
    with (dest/"transport.csv").open(encoding="utf-8-sig") as f:
        trans=list(csv.DictReader(f))
    need(len(trials)==len(trans)==report["trials"],"rows missing")
    fine=[r for r in trials if r["stage"]=="fine"]
    need(len(fine)==54 and len({r["attempt"] for r in fine})==1,"unexpected fine setup")
    need(len(report["paired"])==18,"incomplete paired comparisons")
    comparisons=[]
    for condition,flag in [("steady","False"),("burst","True")]:
        def select(layout,policy):
            return sorted([r for r in fine if r["layout"]==layout and r["policy"]==policy and r["burst"]==flag],
                          key=lambda r:int(r["seed"]))
        base=select("mixed","shortest")
        for row in report["paired"]:
            if row["burst"]!=(flag=="True"): continue
            layout,policy=row["layout"],row["policy"]
            run=select(layout,policy)
            need([x["seed"] for x in run]==["101","202","303"],"seeds")
            need([x["trace"] for x in run]==[x["trace"] for x in base],"input mismatch")
            values=[float(x["goodput"]) for x in run]
            baselines=[float(x["goodput"]) for x in base]
            results=dict(scenario=condition,layout=layout,policy=policy)
            for label,r,b in zip(("101","202","303"),run,base,strict=True):
                results["pass_"+label]=int(r["passed"])
                results["delta_pass_"+label]=int(r["passed"])-int(b["passed"])
            results.update(goodput_median=median(values),ratio_of_medians_pct=(median(values)/median(baselines)-1)*100,
                           median_paired_gain_rps=median(x-y for x,y in zip(values,baselines)),
                           short_p99_tpot_median_ms=median(float(x["short_p99_tpot_ms"]) for x in run),
                           short_p99_ttft_median_ms=median(float(x["short_p99_ttft_ms"]) for x in run),
                           long_p99_ttft_median_ms=median(float(x["long_p99_ttft_ms"]) for x in run))
            comparisons.append(results)
    with (dest/"paired.csv").open("w",newline="",encoding="utf-8-sig") as f:
        writer=csv.DictWriter(f,fieldnames=comparisons[0])
        writer.writeheader()
        writer.writerows(comparisons)
    with zipfile.ZipFile(source) as z:
        root=report["run"]
        plan=json.loads(z.read(root+"stages/fine/plan.json"))
        shots={}
        for task in plan["tasks"]:
            if task["variant"]!="shortest":continue
            stage=root+"stages/fine/"
            receipt=json.loads(z.read(stage+"receipts/"+task["id"]+".json"))
            path=stage+"attempts/"+receipt["attempt"]+"/"+task["id"]+"/result/"
            key=task["layout"]+("_burst" if "burst" in task["trace"] else "_steady")
            ctr=shots.setdefault(key,dict(total=0,ttft_miss=0,tpot_miss=0,p_duration_over_threshold=0,short=0,long=0))
            for line in z.read(path+"requests.jsonl").splitlines():
                r=json.loads(line)
                if r["status"]!="ok": continue
                slo=1000 if r["kind"]=="short" else 4000
                ctr["total"]+=1
                ctr["ttft_miss"]+=int(r["ttft_ms"]>slo)
                ctr["tpot_miss"]+=int(r["tpot_ms"]>80)
                ctr["p_duration_over_threshold"]+=int("prefill_end_ms" in r and r["prefill_end_ms"]-r["dispatch_ms"]>slo)
                ctr[r["kind"]]+=int(r["ttft_ms"]>slo or r["tpot_ms"]>80)
        launch=[]
        for name in z.namelist():
            if re.fullmatch(root+r"attempts/[^/]+/status.json",name):
                state=json.loads(z.read(name))
                launch.append({k:state.get(k) for k in ("attempt","state","started","updated","elapsed_s")})
    overview=dict(attempt_snapshots=launch,sha256=digest(source),shortest=shots,
                  fine_info={k:v for k,v in stats["overall_fine"].items() if k not in ("by_seed",)},
                  pd_trials=sum(t["layout"]!="mixed" for t in trans),
                  missing_counters=sum(t["nvlink_counters_ok"]!="True" for t in trans),
                  ipc=sum(t["cuda_ipc"]=="True" for t in trans),
                  max_d_gap_kib=max(float(t["max_d_abs_gap_kib"] or 0) for t in trans),
                  bytes=sum(int(t["bytes"]) for t in trans))
    (dest/"overview.json").write_text(json.dumps(overview,indent=2),encoding="utf8")
    print("Raw and derived data verified",dest)


if __name__=="__main__":
    process(Path(sys.argv[1]),Path(sys.argv[2]))

"""Aggregate only receipt-verified CSV rows for each P3 condition."""
import csv
import itertools
import json
import sys
from pathlib import Path
from statistics import median


def stats(data):
    def sum_int(key):
        return sum(int(r[key]) for r in data)
    def maximum(key, scale=1):
        values=[scale*float(r[key]) for r in data if r[key]]
        return round(max(values),4) if values else None
    def med(key):
        values=[float(r[key]) for r in data if r[key]]
        return round(median(values),4) if values else None
    return dict(n=len(data),offered=sum_int('offered'),ok=sum_int('ok'),passed=sum_int('passed'),
                by_seed=[int(r["passed"]) for r in data],goodput=med('goodput'),
                short_slo=med("short_slo_fraction"),long_slo=med("long_slo_fraction"),
                median_ttft=med("all_ttft_median_ms"),ttft99=med("all_ttft_p99_ms"),
                short_ttft99=med("short_p99_ttft_ms"),long_ttft99=med("long_p99_ttft_ms"),
                short_tpot99=med("short_p99_tpot_ms"),long_tpot99=med("long_p99_tpot_ms"),
                tpot_miss=sum_int('all_tpot_miss'),ttft_miss=sum_int('all_ttft_miss'),
                p_median=med("all_dispatch_to_p_median_ms"),after_p=med("all_p_to_first_median_ms"),
                preemptions=sum(int(r[k]) for r in data for k in ("P_preemptions","D_preemptions","M_preemptions") if r[k]),
                hol_ms=maximum("hol_ms"),backfills=sum_int("backfills"),protect=sum_int("protections"),
                peak_d=maximum("D_peak",100),peak_m=maximum("M_peak",100),peak_p=maximum("P_peak",100),
                gap_d=maximum("D_gap_pp"),peak_late99=maximum("late99_ms"),merged=sum_int("merged"),
                errors=sum_int("sample_errors"),skipped=sum_int("skipped"),
                size_gib=sum_int("transferred_bytes")/2**30)


def aggregate(folder):
    verified=json.loads((folder/"verified.json").read_text(encoding="utf8"))
    with (folder/"trials.csv").open(encoding="utf-8-sig") as stream:
        records=list(csv.DictReader(stream))
    if verified["simulation"] or len(records)!=verified["trials"]:
        raise ValueError("expected receipt-verified hardware trials")
    fine=[r for r in records if r["stage"]=="fine"]
    if len({r["attempt"] for r in fine})>1:
        raise ValueError("review hardware changes across fine repeats")
    result=dict(all=stats(records),overall_fine=stats(fine),fine={},coarse={})
    for layout in ("mixed","1p3d","2p2d","3p1d"):
        coarse=[r for r in records if r["stage"]=="coarse" and r["layout"]==layout
                and r["policy"]=="shortest"]
        result["coarse"][layout]={r["base_rate"]:stats([r]) for r in coarse}
    for flavor,flag in (("steady","False"),("burst","True")):
        groups={}
        for layout,policy in itertools.product(("mixed","3p1d","2p2d"),
                           ("shortest","route","admit","both","backfill")):
            rows=sorted((r for r in fine if r["burst"]==flag and r["layout"]==layout and
                         r["policy"]==policy),key=lambda r:int(r["seed"]))
            if [r["seed"] for r in rows]==["101","202","303"]:
                groups[layout+"_"+policy]=stats(rows)
        result["fine"][flavor]=groups
    dest=folder/"aggregate.json"
    dest.write_text(json.dumps(result,indent=2),encoding="utf8")
    for flavor,groups in result["fine"].items():
        for label,d in groups.items():
            print(flavor,label,d["by_seed"],d["goodput"],d["ttft99"],d["short_tpot99"],d["peak_d"])
    print("review",dest)


if __name__=="__main__":
    aggregate(Path(sys.argv[1]))

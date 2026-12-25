"""Offline P3 evidence reader. No execution of archived Python or shell files."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
from statistics import median
import zipfile

from audit import BYTES, EXPIRED, FAIL, GAUGES, LATE, PREEMPT, parse
from campaign import fingerprint
from h20 import LAYOUTS
from workload import p99, summarize


def require(condition, name):
    if not condition:
        raise ValueError(name)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def verify_trial(z, stage, plan, task, traces):
    def get(name):
        return json.loads(z.read(name))
    tid = task["id"]
    receipt = get(stage + "receipts/" + tid + ".json")
    require(receipt["fingerprint"] == fingerprint(plan), tid+" plan")
    folder = stage + "attempts/" + receipt["attempt"] + "/" + tid + "/"
    for name, expected in receipt["artifacts"].items():
        require(sha(z.read(folder+name)) == expected, tid+"/"+name)
    result = folder+"result/"
    spec = plan["specs"][task["trace"]]
    trace = get(result+"trace.json")
    signature = sha(z.read(result+"trace.json"))
    require(traces.setdefault((stage,task["trace"]),signature) == signature, tid+" different trace")
    params = get(result+"params.json")
    rows = [json.loads(line) for line in z.read(result+"requests.jsonl").splitlines()]
    offered = {r["id"]:r for r in trace["requests"]}
    require(len(rows) == len(offered) == len({r["id"] for r in rows}), tid+" IDs")
    summary = get(result+"summary.json")
    require(summary["complete"] and not any(summary["unresolved_blocks"]), tid+" incomplete")
    require(params["slo"] == {"short":[1000,80],"long":[4000,80]},tid+" SLO changed")
    metrics = summarize(trace,rows,params["slo"])
    require(metrics == summary["metrics"], tid+" metrics")
    roles = LAYOUTS[task["layout"]]
    expected_bytes = [0]*len(roles)
    for row in rows:
        req = offered[row["id"]]
        require(row["kind"] == req["kind"] and row["status"] in ("ok","queue_timeout","rejected"),tid)
        if row["status"] != "ok":
            continue
        require(len(row["tokens"]) == req["output"],tid+" token count")
        require(abs(row["ttft_ms"]-(row["first_ms"]-req["at_ms"]))<1e-6,tid+" TTFT")
        if "P" in roles:
            expected_bytes[roles.count("P")+row["d"]] += req["prompt"]*262144
    rep = get(folder+"audit.json")
    require(not rep["issues"] and sum(expected_bytes) == rep["total_bytes"], tid+" audit")
    preempt = dict.fromkeys("MPD", None)
    for i,role in enumerate(roles):
        pre,post = [parse(z.read(folder+f"{side}/worker-{i}.prom").decode()) for side in ("before","after")]
        require(all(pre[k] == post[k] == 0 for k in GAUGES),tid+" idle")
        require(pre["process_start_time_seconds"] == post["process_start_time_seconds"],tid+" restart")
        if role == "D":
            require(post[BYTES]-pre[BYTES] == expected_bytes[i],tid+" D bytes")
        if role != "M":
            require(all(pre[k] == post[k] for k in (EXPIRED,FAIL,LATE)),tid+" transport")
        if PREEMPT in post and PREEMPT in pre:
            require(post[PREEMPT] >= pre[PREEMPT],tid+" preemption counter")
            preempt[role] = (preempt[role] or 0)+int(post[PREEMPT]-pre[PREEMPT])
    data = metrics["all"]
    samples = summary["sampling"]
    entry = dict(stage=plan["preset"],layout=task["layout"],policy=task["variant"],
                 trace=task["trace"],seed=spec["seed"],burst=spec["burst"],base_rate=spec["rate"],
                 offered=data["offered"],ok=data["states"].get("ok",0),passed=data["slo_pass"],
                 goodput=data["goodput_rps"],late99_ms=data["p99_late_ms"],**summary["queue"],
                 transferred_bytes=sum(expected_bytes),sample_errors=samples["errors"],
                 skipped=samples["skipped_ticks"],sampling_failure=samples.get("failure"),
                 merged=data["merged_streams"],attempt=receipt["attempt"])
    for kind in ("short","long"):
        for field in ("offered","slo_fraction","p99_ttft_ms","p99_tpot_ms","p99_queue_ms","queue_timeout_fraction"):
            entry[kind+"_"+field] = metrics[kind][field]
    for kind in ("all","short","long"):
        ok = [r for r in rows if r["status"]=="ok" and (kind=="all" or r["kind"]==kind)]
        entry[kind+"_ttft_miss"] = sum(r["ttft_ms"] > params["slo"][r["kind"]][0] for r in ok)
        entry[kind+"_tpot_miss"] = sum(r["tpot_ms"] > params["slo"][r["kind"]][1] for r in ok)
        for label,begin,end in (("dispatch_to_p","dispatch_ms","prefill_end_ms"),
                                ("p_to_first","prefill_end_ms","first_ms"),
                                ("ttft","planned_ms","first_ms")):
            vals=[r[end]-r[begin] for r in ok if begin in r and end in r]
            entry[kind+"_"+label+"_median_ms"] = round(median(vals),3) if vals else None
            entry[kind+"_"+label+"_p99_ms"] = p99(vals)
    entry["drain_ms"] = max(0,max(r["end_ms"] for r in rows)-trace["window_ms"])
    entry["requests_by_route"] = json.dumps(rep["requests_by_route"],sort_keys=True)
    for role in "MPD":
        workers = [w for key,w in samples["workers"].items() if key.startswith(role)]
        entry[role+"_preemptions"] = preempt[role]
        entry[role+"_peak"] = max((w["peak_kv"] for w in workers if w["valid"]),default=None)
        entry[role+"_gap_pp"] = max((w["mean_abs_gap_pp"] for w in workers if "mean_abs_gap_pp" in w),default=None)
    return entry


def review(file, dest):
    with zipfile.ZipFile(file) as z:
        names = set(z.namelist())
        require(len(names)==len(z.namelist()) and z.testzip() is None,"bad zip")
        roots = [n[:-9] for n in names if n.startswith("runs/") and n.endswith("/plan.json") and n.count("/")==2]
        require(len(roots)==1,"expected one run")
        root = roots[0]
        parent = json.loads(z.read(root+"plan.json"))
        require(parent["preset"]=="p3","expected P3")
        attempt = z.read(root+"current").decode().strip()
        status = json.loads(z.read(root+"attempts/"+attempt+"/status.json"))
        simulation = any(n.endswith("/SIMULATION") for n in names)
        for key,digest in parent["files"].items():
            require(sha(z.read(key)) == digest,key)
        trials, stages, traces = [], {}, {}
        for parent_task in parent["tasks"]:
            phase = parent_task["id"]
            stage = root+"stages/"+phase+"/"
            if stage+"plan.json" not in names:
                continue
            plan = json.loads(z.read(stage+"plan.json"))
            require(plan["suite_hash"]==fingerprint(parent),phase+" parent")
            complete = []
            for task in plan["tasks"]:
                if stage+"receipts/"+task["id"]+".json" in names:
                    complete.append(verify_trial(z,stage,plan,task,traces))
            trials.extend(complete)
            stages[phase] = dict(passed=len(complete),planned=len(plan["tasks"]),config=plan["config"])
            receipt_name = root+"receipts/"+phase+".json"
            if status["state"]=="DONE":
                require(receipt_name in names and len(complete)==len(plan["tasks"]),phase+" missing trials")
            if receipt_name in names:
                receipt = json.loads(z.read(receipt_name))
                require(receipt["fingerprint"]==fingerprint(parent),phase+" receipt")
                directory = root+"attempts/"+receipt["attempt"]+"/"+phase+"/"
                for key,digest in receipt["artifacts"].items():
                    require(sha(z.read(directory+key))==digest,phase+"/"+key)
                rep = json.loads(z.read(directory+"result/summary.json"))
                require(rep["plan_hash"]==fingerprint(plan),phase+" hash")
                require(rep["receipts"]=={t["id"]:sha(z.read(stage+"receipts/"+t["id"]+".json"))
                        for t in plan["tasks"]},phase+" receipt list")
                stages[phase].update(selection=rep["selection"],quality_review=rep["quality_review"])
        if status["state"]=="DONE":
            require(len(stages)==len(parent["tasks"]),"missing stage")
    paired = []
    fine = [r for r in trials if r["stage"]=="fine"]
    baseline = {(r["burst"],r["seed"]):r["goodput"] for r in fine if r["layout"]=="mixed"}
    for layout,policy,burst in sorted({(r["layout"],r["policy"],r["burst"]) for r in fine}):
        rows = sorted((r for r in fine if (r["layout"],r["policy"],r["burst"])==(layout,policy,burst)),
                      key=lambda r:r["seed"])
        if [r["seed"] for r in rows]!=[101,202,303] or any((burst,r["seed"]) not in baseline for r in rows):
            continue
        vals = [r["goodput"] for r in rows]
        delta = [r["goodput"]-baseline[burst,r["seed"]] for r in rows]
        paired.append(dict(layout=layout,policy=policy,burst=burst,goodput=vals,median=median(vals),
                           delta_vs_mixed=delta,median_delta=median(delta)))
    result = dict(simulation=simulation,run=root,attempt=attempt,state=status["state"],stages=stages,
                  trials=len(trials),offered=sum(r["offered"] for r in trials),ok=sum(r["ok"] for r in trials),
                  paired=paired)
    dest.mkdir(exist_ok=True,parents=True)
    (dest/"verified.json").write_text(json.dumps(result,indent=2),encoding="utf8")
    if trials:
        with (dest/"trials.csv").open("w",newline="",encoding="utf-8-sig") as stream:
            writer = csv.DictWriter(stream,fieldnames=list(trials[0]))
            writer.writeheader()
            writer.writerows(trials)
    print({k:v for k,v in result.items() if k not in ("stages","paired")})


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("file",type=Path)
    parser.add_argument("dest",type=Path)
    args=parser.parse_args()
    review(args.file,args.dest)

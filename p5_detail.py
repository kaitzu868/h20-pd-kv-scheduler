"""Export P5 request timings, paired SLO transitions and D samples after p5_review."""
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import sys
import zipfile

from audit import GAUGES
import campaign as c
from p3 import require
import p5


def write_csv(path, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def export(source, folder):
    require(c.digest(source) == c.read(source.with_suffix(".sha256")).split()[0], "archive SHA")
    verified = c.load(folder/"summary.json")
    require(verified["selection"]["outcome"] in ("MEASURED", "REVIEW"), "no formal trials")
    requests, samples, transitions = [], [], []
    by_policy = {}
    with zipfile.ZipFile(source) as z:
        root, = [name[:-len("plan.json")] for name in z.namelist()
                 if name.startswith("runs/") and name.endswith("/plan.json") and name.count("/")==2]
        require(not any(n.endswith("/SIMULATION") for n in z.namelist()), "simulation excluded")
        sub = p5.stage_plan(json.loads(z.read(root+"plan.json")))
        require(verified["plan_hash"] == c.fingerprint(sub), "wrong verified output")
        stage = root+"stages/locality/"
        for t in sub["tasks"]:
            name = t["id"]
            receipt = z.read(stage+"receipts/"+name+".json")
            require(hashlib.sha256(receipt).hexdigest()==verified["receipts"][name], "receipt changed")
            r = json.loads(receipt)
            prefix = stage+"attempts/"+r["attempt"]+"/"+name+"/result/"
            def raw(file):
                data = z.read(prefix+file)
                require(hashlib.sha256(data).hexdigest()==r["artifacts"]["result/"+file],file)
                return data
            seed = sub["specs"][t["trace"]]["seed"]
            policy = p5.LABEL[t["variant"]]
            trial = dict(seed=seed, policy=policy, probe=t["probe"])
            trace = json.loads(raw("trace.json"))
            offered = {x["id"]:x for x in trace["requests"]}
            passed = Counter()
            for row in map(json.loads, raw("requests.jsonl").splitlines()):
                rid, kind = row["id"], row["kind"]
                x = offered[rid]
                ok = row["status"]=="ok"
                if ok:
                    require(row["ttft_ms"]==row["first_ms"]-x["at_ms"] and
                            row["tpot_ms"]==(row["last_ms"]-row["first_ms"])/(x["output"]-1),
                            "timing mismatch")
                good = ok and row["ttft_ms"] <= (1000 if kind=="short" else 4000) and row["tpot_ms"]<=80
                passed[kind] += int(good)
                record = dict(**trial, id=rid, kind=kind, passed=int(good),
                              **{k:row.get(k) for k in ("status","planned_ms","late_ms","queue_wait_ms",
                              "dispatch_ms","first_ms","end_ms","ttft_ms","tpot_ms","p","d","blocks",
                              "protected_d","global_hold","backfill_for","excluded_d")})
                requests.append(record)
                by_policy[seed,policy,rid] = record
            metrics = json.loads(raw("summary.json"))["metrics"]
            require(all(passed[k]==metrics[k]["slo_pass"] for k in ("short","long")), "SLO mismatch")
            for row in map(json.loads,raw("samples.jsonl").splitlines()):
                if row["worker"] not in ("D0","D1"):
                    continue
                samples.append(dict(**trial,worker=row["worker"],ms=row["at_ms"],queue=row["queue"],
                                    reserved=row["reserved_blocks"],physical=row["physical_blocks"],
                                    kv=row.get(GAUGES[2]),gap_pp=row.get("gap_pp"),
                                    preemptions=row.get("preemptions_since_valid"),error=row.get("error")))
    for seed in p5.SEEDS:
        for kind in ("short","long"):
            cases = Counter()
            for b in requests:
                if b["seed"]!=seed or b["policy"]!="C2-L" or b["kind"]!=kind:
                    continue
                a = by_policy[seed,"C2-G",b["id"]]
                require(a["kind"]==kind and a["planned_ms"]==b["planned_ms"], "unpaired request")
                cases[a["passed"],b["passed"]] += 1
            transitions.append(dict(seed=seed,kind=kind,both_pass=cases[1,1],both_miss=cases[0,0],
                                    global_only=cases[1,0],local_only=cases[0,1],net=cases[0,1]-cases[1,0]))
    for name, rows in (("requests",requests),("samples",samples),("transitions",transitions)):
        write_csv(folder/(name+".csv"),rows)
    print("Rows including probes",len(requests),len(samples),"paired formal requests",
          sum(sum(r[k] for k in ("both_pass","both_miss","global_only","local_only")) for r in transitions))


if __name__=="__main__":
    export(Path(sys.argv[1]),Path(sys.argv[2]))

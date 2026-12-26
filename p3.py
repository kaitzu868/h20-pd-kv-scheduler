"""Four-card, offline-first funnel. The existing Linux supervisor owns the whole run."""
import argparse
from collections import defaultdict
import csv
import io
import json
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess as sp
import sys
import time
import zipfile

import audit
import campaign as c
import funnel
import h20
import pair_prep
import report
from workload import make_trace, validate

BASE = c.BASE
RATES = (.5, 1, 1.5, 2, 2.5, 3, 4, 5, 6)
STAGES = ("calibrate", "coarse", "fine")
EXTRA = ("p3.py", "p3.sh", "pair_prep.py", "pair_manifest.json", "activate-h20.sh",
         "requirements.txt", "traces/smoke.json")


def require(test, message):
    if not test:
        raise ValueError(message)


def suite(traces, repeat, batch, model, reference, config):
    require(not traces and not reference and repeat == 1, "P3 owns its traces and seeds")
    require(config["c2"] and config["critical_pct"] == 100, "use --c2 and 100% critical load")
    require(config["seqs"] in (64, 128, 256) and batch in (2048, 4096, 8192), "bad settings")
    if config["base_rps"] is None:
        require(not config["winner"] and not config["multi"] and not config["kv_gib"],
                "quota requires a measured base and selected layout")
        stages = STAGES
    else:
        funnel.design("fine", config)
        stages = ("fine",)
    return dict(preset="p3", traces=[], repeat=1, batch=batch, model=model, reference=None,
                config=config, gpus=4, specs={}, rates=list(RATES),
                files={p:c.digest(BASE/p) for p in (*c.SOURCES, *EXTRA)},
                tasks=[dict(id=s, suite=True) for s in stages])


def configure(env, cmd):
    # Pin the P1 performance profile, never silently inherit the P2 correctness variant.
    env.update(VLLM_DISABLED_KERNELS=pair_prep.DISABLED, VLLM_BATCH_INVARIANT="0")
    if "--kv-transfer-config" in cmd:
        pair_prep.configure(env, cmd)


def topology(text):
    rows = [s.split() for s in text.splitlines() if re.match(r"^\s*GPU\d+\s+", s)
            and "X" in s.split()[1:5]]
    require(len(rows)==4 and len({r[0] for r in rows})==4, "need four topology rows")
    for i, row in enumerate(rows):
        cells = row[1:5]
        require(len(cells)==4 and cells[i]=="X" and all(re.fullmatch(r"NV[1-9]\d*", v)
                for j,v in enumerate(cells) if i!=j), "incomplete NVLink mesh: "+str(cells))


def preflight(folder, plan):
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", VLLM_NO_USAGE_STATS="1")
    pair_prep.device_info(folder, 4)
    topology(c.read(folder/"topology.txt"))
    require(shutil.disk_usage(folder).free >= 4*2**30, "reserve 4 GiB for logs")
    sp.run([str(BASE/".client/bin/python"), "-c", "import httpx, replay"], check=True)
    pair_prep.prepare(Path(plan["model"]))
    from importlib.metadata import distributions
    c.write(folder/"versions.txt", "\n".join(sorted(f"{d.name}=={d.version}" for d in distributions())))
    layout = "3p1d" if plan["preset"]=="p4" else "2p2d"
    sp.run([sys.executable, "-u", "h20.py", "check", layout, "--model", plan["model"],
            "--batch", str(plan["batch"]), "--seqs", str(plan["config"]["seqs"]),
            "--kv-gib", str(plan["config"]["kv_gib"])], check=True, timeout=240)


def probe_routes(layout, group, client, args):
    """One isolated pull for every edge before starting an expensive PD block."""
    roles = h20.LAYOUTS[layout]
    if "P" not in roles:
        return
    dest = group/"edge-check"
    dest.mkdir()
    c.snapshot(layout,dest/"before")
    tokens = args[args.index("--kv-tokens")+1:args.index("--prefills")]
    rows, prompts = [], []
    for i in range(roles.count("P")):
        for j in range(roles.count("D")):
            target = roles.count("P")+j
            key = f"{i}-to-{target}"
            probe = dict(id=key,kind="short",prompt=512,output=8,seed=31000+10*i+j,at_ms=0)
            trace = dest/(key+".json")
            c.write(trace,dict(window_ms=1000,requests=[probe]))
            opts = ["--prefills",str(8000+i),"--decoders",str(8000+target),
                    "--kv-tokens",tokens[j],"--timeout-ms","30000"]
            c.run_client(client,str(trace),dest/key,"shortest",opts)
            row = json.loads(c.read(dest/key/"requests.jsonl"))
            require(row["status"]=="ok" and len(row["tokens"])==8, "edge probe failed "+key)
            rows.append(dict(row,p=i,d=j))
            prompts.append(probe)
    c.snapshot(layout,dest/"after")
    rep = audit_counters(layout,dest,rows,prompts)
    require(len(rep["requests_by_route"])==len(rows),"missing edge")


def audit_trial(layout, dest):
    rows = [json.loads(s) for s in c.read(dest/"result/requests.jsonl").splitlines()]
    return audit_counters(layout,dest,rows,c.load(dest/"result/trace.json")["requests"])


def audit_counters(layout, dest, rows, requests):
    roles = h20.LAYOUTS[layout]
    prompts = {r["id"]:r["prompt"] for r in requests}
    expected = [0]*4
    paths = defaultdict(int)
    for row in rows:
        if row["status"] != "ok":
            continue
        gpu = roles.count("P")+row["d"]
        if "D" in roles:
            require(roles[gpu]=="D" and roles[row["p"]]=="P", "bad route")
            expected[gpu] += prompts[row["id"]]*262144
            paths[f'{row["p"]}->{gpu}'] += 1
    details, issues = [], []
    for i, role in enumerate(roles):
        pre, post = [audit.parse(c.read(dest/phase/f"worker-{i}.prom")) for phase in ("before","after")]
        def verify(ok, field):
            if not ok:
                issues.append(f"GPU{i} {field}")
        start = "process_start_time_seconds"
        verify(start in pre and pre.get(start)==post.get(start), "restarted/missing start time")
        for key in audit.GAUGES:
            verify(pre.get(key)==post.get(key)==0, key)
        delta = {}
        for key in (audit.PREEMPT, audit.BYTES, audit.EXPIRED, audit.LATE, audit.FAIL):
            if key in post and key in pre:
                delta[key] = post[key]-pre[key]
            if role != "M" and key in (audit.EXPIRED,audit.LATE,audit.FAIL):
                verify(delta.get(key)==0, key)
        if role=="D":
            verify(delta.get(audit.BYTES)==expected[i], "NIXL bytes != successful prompt bytes")
        if audit.PREEMPT in delta:
            verify(delta[audit.PREEMPT]>=0, "preemption counter reset")
        details.append(dict(gpu=i, role=role, expected_bytes=expected[i], delta=delta))
    if "D" in roles:
        if not sum(expected):
            issues.append("no successful transfer")
    rep = dict(workers=details, issues=issues, requests_by_route=dict(paths), total_bytes=sum(expected))
    c.write(dest/"audit.json", rep)
    require(not issues, "P3 audit: "+str(issues))
    return rep


def calibration(plan):
    cfg = dict(plan["config"], c2=False, long_prompt=8192)
    sub = c.recipe("calibrate", ["smoke"], 1, plan["batch"], plan["model"], config=cfg)
    sub["specs"], sub["tasks"], sub["traces"] = {}, [], []
    for i, rate in enumerate(plan["rates"]):
        key = f"cal{i:02d}"
        spec = dict(seconds=40, rate=rate, burst=False, seed=731, long_prompt=plan["config"]["long_prompt"])
        validate(make_trace(**spec))
        sub["specs"][key] = spec
        sub["tasks"].append(dict(layout="mixed", trace=key, id="mixed_"+key, variant="shortest", repeat=1))
    return sub


def queue_health(path, window):
    # Compare middle and final thirds of offered traffic. Exclude drain samples.
    values = defaultdict(lambda:[[], []])
    for line in c.read(path).splitlines():
        v = json.loads(line)
        if "error" in v or not window/3 <= v["at_ms"] < window:
            continue
        values[v["worker"]][int(v["at_ms"]>=2*window/3)].append(v[audit.GAUGES[1]])
    require(set(values)=={"M0","M1","M2","M3"} and all(min(map(len,v))>=3 for v in values.values()),
            "insufficient per-worker calibration samples")
    return {k:[statistics.mean(a), statistics.mean(b)] for k,(a,b) in values.items()}


def choose_base(rows):
    ordered = sorted(rows, key=lambda r:r["rps"])
    eligible = [r["rps"] for r in ordered if min(r["short_slo_fraction"],r["long_slo_fraction"])>=.95
                and all(b<=a for a,b in r["queues"].values())]
    require(eligible, "no stable mixed rate: review SLO and lower the calibration grid")
    require(max(eligible)<ordered[-1]["rps"], "upper bound still passes: expand calibration grid")
    return max(eligible)


def choose_layout(rows):
    args = report.shortlist(rows, 100).split()
    return dict(winner=args[1], multi=args[3] if "--multi" in args else None)


def stage_plan(plan, stage, selection):
    if plan["preset"] == "p5":
        from p5 import stage_plan as locality_plan
        return locality_plan(plan)
    if plan["preset"] == "p4":
        from p4 import stage_plan as limited_plan
        return limited_plan(plan)
    if stage=="calibrate":
        sub = calibration(plan)
    else:
        cfg = dict(plan["config"], **selection)
        cfg["c2"] = stage=="fine"
        sub = c.recipe(stage, [], 1, plan["batch"], plan["model"], config=cfg)
        # Rotate policy order while retaining identical offered requests within each block.
        blocks = defaultdict(list)
        for t in sub["tasks"]:
            blocks[(t["layout"],t["trace"])].append(t)
        sub["tasks"] = []
        for i,group in enumerate(blocks.values()):
            j = i % len(group)
            sub["tasks"] += group[j:]+group[:j]
    sub.update(p3_stage=stage, suite_hash=c.fingerprint(plan))
    return sub


def files_for(root, sub):
    return {t["id"]:c.digest(root/"receipts"/(t["id"]+".json")) for t in sub["tasks"]}


def verified_stage(root, stage, summary):
    folder = root/"stages"/stage
    sub = c.load(folder/"plan.json")
    fp = c.fingerprint(sub)
    if stage == "locality":
        from p5 import verify
        return verify(folder, sub, summary)
    if stage == "pilot":
        from p4 import verify
        return verify(folder, sub, summary)
    return (summary["plan_hash"]==fp and summary["receipts"]==files_for(folder, sub)
            and all(c.accepted(folder,t,fp) for t in sub["tasks"]))


def summarize(root, sub, dest):
    if sub.get("p3_stage") == "locality":
        from p5 import summarize as locality_summary
        return locality_summary(root,sub,dest)
    if sub.get("p3_stage") == "pilot":
        from p4 import summarize as limited_summary
        return limited_summary(root,sub,dest)
    rows = list(report.records(root))
    for row,task in zip(rows,sub["tasks"],strict=True):
        receipt = c.load(root/"receipts"/(task["id"]+".json"))
        folder = root/"attempts"/receipt["attempt"]/task["id"]
        data = c.load(folder/"result/summary.json")
        row["nixl_bytes"] = c.load(folder/"audit.json")["total_bytes"]
        row["p99_late_ms"] = data["metrics"]["all"]["p99_late_ms"]
        row["states"] = data["metrics"]["all"]["states"]
        row["seed"] = sub["specs"][task["trace"]]["seed"]
        row["min_samples"] = min((w["valid"] for w in data["sampling"]["workers"].values()), default=0)
        if sub["preset"]=="calibrate":
            row["queues"] = queue_health(folder/"result/samples.jsonl",sub["specs"][task["trace"]]["seconds"]*1000)
    buf = io.StringIO()
    writer = csv.DictWriter(buf,fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    c.write(dest/"trials.csv",buf.getvalue())
    selection = {}
    if sub["preset"]=="calibrate":
        selection["base_rps"] = choose_base(rows)
    elif sub["preset"]=="coarse":
        selection.update(choose_layout(rows))
    else:
        groups = defaultdict(list)
        for row in rows:
            groups[(row["layout"],row["variant"],row["burst"])].append(row)
        result = []
        for (layout,variant,burst), group in groups.items():
            require(sorted(r["seed"] for r in group)==[101,202,303], "incomplete seed set")
            values = [r["goodput"] for r in group]
            result.append(dict(layout=layout,variant=variant,burst=burst,goodput=values,
                median=statistics.median(values),low=min(values),high=max(values),
                short_slo=[r["short_slo_fraction"] for r in group],
                long_slo=[r["long_slo_fraction"] for r in group]))
        c.write(dest/"confirmed.json",result)
    return dict(plan_hash=c.fingerprint(sub),receipts=files_for(root,sub),selection=selection,
                groups=len(rows),quality_review=[r["trace"]+"/"+r["layout"]+"/"+r["variant"] for r in rows
                if r["sampling_failure"] or r["sampling_errors"] or r["counter_reset"] or
                r["skipped_ticks"] or not r["min_samples"] or r["missing_preemptions"]])


def execute_suite(root, attempt, plan):
    started = time.monotonic()
    parent = root/"attempts"/attempt
    c.write(parent/"live.json",dict(stage="preflight",task="",activity="",time=c.utc()))
    preflight(parent,plan)
    fp = c.fingerprint(plan)
    selection = {}
    for task in plan["tasks"]:
        stage = task["id"]
        folder = root/"stages"/stage
        sub = stage_plan(plan,stage,selection)
        if (folder/"plan.json").exists():
            require(sub==c.load(folder/"plan.json"), "changed upstream decision: new run ID required")
        else:
            (folder/"receipts").mkdir(parents=True,exist_ok=True)
            c.write(folder/"plan.json",sub)
        if c.accepted(root,task,fp):
            prior = c.load(root/"receipts"/(stage+".json"))["attempt"]
            summary = c.load(root/"attempts"/prior/stage/"result/summary.json")
        else:
            (folder/"attempts"/attempt).mkdir(parents=True)
            c.write(folder/"current",attempt)
            c.execute(folder,attempt,parent)
            dest = parent/stage/"result"
            dest.mkdir(parents=True)
            summary = summarize(folder,sub,dest)
            c.write(dest/"summary.json",summary)
            require(all(c.digest(BASE/k)==v for k,v in plan["files"].items()),"source changed")
            c.write(root/"receipts"/(stage+".json"),dict(attempt=attempt, fingerprint=fp,
                    finished=c.utc(),artifacts=c.artifacts(dest.parent)))
        selection.update(summary["selection"])
        c.write(parent/"selection.json",selection)
        print(stage,summary["groups"],selection,flush=True)
    if plan["preset"] == "p5":
        from p5_profile import maybe_capture
        maybe_capture(parent, sub, selection, started)
    c.write(parent/"live.json",dict(stage="finished",task="",activity="",time=c.utc()))


def archive(root, attempt):
    folder = root/"attempts"/attempt
    status = c.load(folder/"status.json")
    require(status["state"] not in ("RUNNING","STARTING"), "still running")
    plan = c.load(root/"plan.json")
    require(plan["preset"] in ("p3","p4","p5"),"not a P3/P4/P5 run")
    if status["state"]=="DONE":
        require(all(c.accepted(root,t,c.fingerprint(plan)) for t in plan["tasks"]), "invalid final receipt")
    dest = BASE/f"evidence-{root.name}-{attempt}.zip"
    tmp = dest.with_suffix(".tmp")
    with zipfile.ZipFile(tmp,"w",zipfile.ZIP_DEFLATED,compresslevel=2) as z:
        for name in plan["files"]:
            z.write(BASE/name,name)
        for p in sorted(root.rglob("*")):
            if p.is_file() and not p.is_symlink() and not p.name.endswith(".tmp"):
                z.write(p,p.relative_to(BASE))
    with zipfile.ZipFile(tmp) as z:
        require(z.testzip() is None,"bad archive")
    tmp.replace(dest)
    c.write(dest.with_suffix(".sha256"), c.digest(dest)+"  "+dest.name+"\n")
    print(status["state"],dest.name,flush=True)


def preview():
    cfg = dict(base_rps=2,seqs=64,kv_gib=0,critical_pct=100,winner=None,multi=None,c2=False,long_prompt=8192)
    for winner in (None,"1p3d","2p2d","3p1d"):
        trial = dict(cfg,winner=winner,multi="2p2d" if winner=="3p1d" else None,c2=bool(winner))
        p = c.recipe("fine" if winner else "coarse",[],1,4096,"/model",config=trial)
        print(winner or "coarse",len(p["tasks"]), "groups",funnel.preview(p)["trace_seconds"],"trace seconds")
    print("Calibration grid", RATES, "40s each. Preview uses example 2 RPS only.")


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action",choices=["plan","prepare","archive","verify"])
    parser.add_argument("run",nargs="?")
    args = parser.parse_args()
    if args.action=="plan":
        preview()
    elif args.action=="prepare":
        pair_prep.prepare(Path(os.environ["MODEL"]))
    else:
        require(re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,79}",args.run or ""),"invalid run")
        root = BASE/"runs"/args.run
        if args.action=="archive":
            from manage import lock
            with lock():
                archive(root,c.read(root/"current").strip())
        else:
            plan = c.load(root/"plan.json")
            require(plan["preset"] in ("p3","p4","p5"),"expected p3/p4/p5")
            require(all(c.accepted(root,t,c.fingerprint(plan)) for t in plan["tasks"]), "incomplete P3")
            print("P3 receipts verified",root.name)

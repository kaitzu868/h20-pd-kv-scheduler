"""Preregistered 3P1D constrained KV experiment. No GPU needed for plan or review."""
import csv
import io
import json
from pathlib import Path
import statistics

import audit
import campaign as c
import p3
from p3 import require
from workload import make_trace, summarize as metrics, validate

SEEDS = (404, 505, 606, 707)
PROBE = 911
FILES = (*c.SOURCES, *p3.EXTRA, "p4.py", "p4.sh")
TOKENS = 14 * 4096
CONFIG = dict(seqs=64, kv_gib=14, base_rps=None, winner=None, multi=None,
              critical_pct=100, long_prompt=8192, c2=False)


def suite(traces, repeat, batch, model, reference, config):
    require(not traces and repeat == 1 and batch == 4096 and reference is None
            and config in (CONFIG, dict(CONFIG, kv_gib=0)), "P4 uses a fixed 14 GiB design")
    return dict(preset="p4", traces=[], repeat=1, batch=batch, model=model, reference=None,
                config=CONFIG.copy(), gpus=4, specs={}, files={p:c.digest(c.BASE/p) for p in FILES},
                tasks=[dict(id="pilot", suite=True)])


def stage_plan(plan):
    tasks, specs = [], {}
    for i, seed in enumerate((PROBE, *SEEDS)):
        key = f"burst_{seed}"
        spec = dict(seconds=90 if not i else 120, rate=1.6, seed=seed, burst=True, long_prompt=8192)
        validate(make_trace(**spec))
        specs[key] = spec
        variants = ["both","backfill"]
        if i % 2:
            variants.reverse()
        for variant in variants:
            tasks.append(dict(layout="3p1d", trace=key, variant=variant, probe=i==0,
                              id=f"3p1d_{key}_{variant}", repeat=1))
    return dict(plan, preset="limited", p3_stage="pilot", tasks=tasks, specs=specs,
                suite_hash=c.fingerprint(plan))


def check_capacity(args):
    actual = list(map(int,args[args.index("--kv-tokens")+1:args.index("--prefills")]))
    require(actual == [TOKENS], f"check D KV quota, got {actual}, expected {[TOKENS]}")


def trial(root, sub, task):
    name = task["id"]
    require(c.accepted(root,task,c.fingerprint(sub)), "invalid receipt "+name)
    attempt = c.load(root/"receipts"/(name+".json"))["attempt"]
    dest = root/"attempts"/attempt/name
    d = dest/"result"
    spec = sub["specs"][task["trace"]]
    trace = make_trace(**spec)
    c.check_run(task,d,trace)
    params = c.load(d/"params.json")
    require(params["kv_tokens"] == [TOKENS] and params["capacities"] == [3225]
            and params["block_size"] == 16 and params["reserve_pct"] == 10
            and params["queue_ms"] == 3000 and params["aging_ms"] == 500
            and params["scan"] == 8 and params["bypass_limit"] == 4
            and params["slo"] == {"short":[1000,80],"long":[4000,80]}, "wrong P4 params")
    rows = list(map(json.loads,c.read(d/"requests.jsonl").splitlines()))
    expected = {r["id"]:r for r in trace["requests"]}
    require(all(r["kind"]==expected[r["id"]]["kind"] and r["planned_ms"]==expected[r["id"]]["at_ms"]
                and (r["status"]!="ok" or (len(r["tokens"])==expected[r["id"]]["output"]
                     and r["used_at_dispatch"][0]<=3225)) for r in rows), "bad P4 request")
    data = c.load(d/"summary.json")
    m = metrics(trace,rows,params["slo"])
    require(m==data["metrics"] and m["all"]["backfills"]==data["queue"]["backfills"],
            "P4 summary mismatch")
    sampling = data["sampling"]
    workers = sampling["workers"]
    flags = []
    if (sampling.get("failure") or sampling["errors"] or sampling["skipped_ticks"]
            or set(workers)!={"P0","P1","P2","D0"}
            or any(w["valid"]<trace["window_ms"]/500*.90 or w.get("counter_reset")
                   or w.get("missing_preemptions") for w in workers.values())):
        flags.append("sampling")
    if m["all"]["p99_late_ms"] > 50:
        flags.append("client_late")
    detail = c.load(dest/"audit.json")
    require(not detail["issues"] and detail["total_bytes"] == sum(
        expected[r["id"]]["prompt"]*262144 for r in rows if r["status"]=="ok"),"NIXL mismatch")
    preempt = detail["workers"][3]["delta"].get(audit.PREEMPT)
    if preempt is None:
        flags.append("no_preemption_counter")
    all_stats = m["all"]
    result = dict(seed=spec["seed"], policy="C2" if task["variant"]=="backfill" else "C1",
                  probe=task["probe"], attempt=attempt, offered=len(rows),
                  returned=all_stats["states"].get("ok",0), passed=all_stats["slo_pass"],
                  goodput=all_stats["goodput_rps"], **data["queue"],
                  d_peak=workers.get("D0",{}).get("peak_kv"), d_preempt=preempt,
                  flags=flags, trace_sha=c.digest(d/"trace.json"))
    for kind in ("short","long"):
        for key in ("offered","slo_pass","slo_fraction","p99_queue_ms","p99_ttft_ms",
                    "p99_tpot_ms","queue_timeout_fraction","backfills"):
            result[kind+"_"+key] = m[kind][key]
        result[kind+"_max_wait_ms"] = max(r.get("queue_wait_ms",0) for r in rows if r["kind"]==kind)
    return result


def decide(a, b):
    require(a["policy"]=="C1" and b["policy"]=="C2" and a["trace_sha"]==b["trace_sha"],
            "unpaired probes")
    reasons = []
    if a["attempt"]!=b["attempt"] or a["flags"] or b["flags"]:
        reasons.append("probe_quality")
    if a["hol_ms"] < 500:
        reasons.append("insufficient_fifo_blocking")
    if b["backfills"] < 2:
        reasons.append("insufficient_backfills")
    if min(r["returned"]/r["offered"] for r in (a,b)) < .95:
        reasons.append("excessive_loss")
    return dict(proceed=not reasons, reasons=reasons, fifo_hol_ms=a["hol_ms"], backfills=b["backfills"])


def gate(root, sub):
    return decide(*(trial(root,sub,t) for t in sub["tasks"][:2]))


def evaluate(root, sub):
    decision = gate(root,sub)
    tasks = sub["tasks"] if decision["proceed"] else sub["tasks"][:2]
    rows = [trial(root,sub,t) for t in tasks]
    pairs = []
    for seed in SEEDS if decision["proceed"] else ():
        a,b = sorted((r for r in rows if r["seed"]==seed),key=lambda r:r["policy"])
        require(a["trace_sha"]==b["trace_sha"], "unpaired trial")
        pairs.append(dict(seed=seed, **{k:b[k]-a[k] for k in (
            "goodput","passed","short_slo_fraction","long_slo_fraction","short_p99_queue_ms",
            "long_max_wait_ms","long_queue_timeout_fraction","short_queue_timeout_fraction")}))
    flags = [f'{r["seed"]}/{r["policy"]}/{f}' for r in rows for f in r["flags"]]
    if len({r["attempt"] for r in rows})!=1:
        flags.append("cross_attempt")
    if pairs and not any(r["backfills"] for r in rows if not r["probe"]):
        flags.append("no_confirmed_backfills")
    outcome = "PROBE_ONLY" if not pairs else ("REVIEW" if flags else "MEASURED")
    summary = dict(plan_hash=c.fingerprint(sub), receipts=p3.files_for(root,dict(tasks=tasks)),
                   groups=len(rows), selection=dict(outcome=outcome), decision=decision,
                   quality_review=flags, paired_C2_minus_C1=pairs)
    if pairs and not flags:
        summary["median_paired_delta"] = {k:statistics.median(p[k] for p in pairs)
                                          for k in pairs[0] if k!="seed"}
    return summary, rows


def summarize(root,sub,dest):
    summary,rows = evaluate(root,sub)
    buf = io.StringIO()
    writer = csv.DictWriter(buf,fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    c.write(dest/"trials.csv",buf.getvalue())
    return summary


def verify(root,sub,summary):
    return sub==stage_plan(c.load(root.parent.parent/"plan.json")) and evaluate(root,sub)[0]==summary


if __name__=="__main__":
    import sys
    if len(sys.argv)==1:
        sub = stage_plan(c.recipe("p4",[],1,4096,"/model"))
        for t in sub["tasks"]:
            spec = sub["specs"][t["trace"]]
            print(t["id"],spec["seconds"],"s",len(make_trace(**spec)["requests"]),"requests")
    else:
        root = Path(sys.argv[1])
        plan = c.load(root/"plan.json")
        require(plan["preset"]=="p4" and c.accepted(root,plan["tasks"][0],c.fingerprint(plan)),
                "invalid P4 results")
        summary, rows = evaluate(root/"stages/pilot",stage_plan(plan))
        print(json.dumps(summary,indent=2))

"""Preregistered 2P2D constrained KV experiment. No GPU needed for plan or review."""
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

SEEDS = (1101, 1202, 1303, 1404)
PROBE = 1009
FILES = (*c.SOURCES, *p3.EXTRA, "p5.py", "p5.sh", "p5_profile.py")
LABEL = {"shortest":"B0", "route":"C0", "both":"C1", "global_backfill":"C2-G", "backfill":"C2-L"}
CONFIG = dict(seqs=64, kv_gib=8.5, base_rps=None, winner=None, multi=None,
              critical_pct=100, long_prompt=8192, c2=False)


def suite(traces, repeat, batch, model, reference, config):
    require(not traces and repeat == 1 and batch == 4096 and reference is None
            and config == dict(CONFIG, kv_gib=config["kv_gib"])
            and config["kv_gib"] in (0, 8, 8.5), "P5 fixed design only")
    return dict(preset="p5", traces=[], repeat=1, batch=batch, model=model, reference=None,
                config=dict(CONFIG, kv_gib=config["kv_gib"] or 8.5), gpus=4, specs={},
                files={p:c.digest(c.BASE/p) for p in FILES}, tasks=[dict(id="locality", suite=True)])


def stage_plan(plan):
    tasks, specs = [], {}
    for i, seed in enumerate((PROBE, *SEEDS)):
        key = f"burst_{seed}"
        spec = dict(seconds=120, rate=1.6, seed=seed, burst=True, long_prompt=8192)
        validate(make_trace(**spec))
        specs[key] = spec
        variants = list(LABEL)[-2:] if not i else list(LABEL)
        if i > 2:
            variants = variants[3:] + variants[:3]
        if i % 2:
            variants.reverse()
        for variant in variants:
            tasks.append(dict(layout="2p2d", trace=key, variant=variant, probe=i==0,
                              id=f"2p2d_{key}_{variant}", repeat=1))
    return dict(plan, preset="limited", p3_stage="locality", tasks=tasks, specs=specs,
                suite_hash=c.fingerprint(plan))


def quotas(plan):
    tokens = int(plan["config"]["kv_gib"] * 4096)
    return [tokens]*2, [tokens*90//1600]*2


def check_capacity(args, plan):
    actual = list(map(int,args[args.index("--kv-tokens")+1:args.index("--prefills")]))
    require(actual == quotas(plan)[0], f"unexpected D KV quota {actual}")


def locality(rows, policy):
    by_id = {r["id"]:r for r in rows}
    events = []
    for r in rows:
        if r.get("backfill_for") is not None:
            h = by_id[r["backfill_for"]]
            require(policy in ("C2-G","C2-L") and r["kind"]=="short" and h["kind"]=="long"
                    and r["dispatch_ms"]<=h.get("dispatch_ms",h.get("end_ms",float("inf"))),
                    "invalid bypass order")
        if r.get("global_hold"):
            require(policy == "C2-G", "unexpected global protection")
        if r.get("protected_d") is not None:
            require(policy == "C2-L", "unexpected local protection")
        protected = r.get("excluded_d")
        if protected is None:
            continue
        head = by_id[r["backfill_for"]]
        require(policy == "C2-L" and protected in (0,1) and head.get("protected_d")==protected
                and r["d"]==1-protected and r["status"]=="ok"
                and r["kind"]=="short" and head["kind"]=="long", "bad local backfill")
        events.append(dict(head=head["id"], head_status=head["status"], head_wait_ms=head["queue_wait_ms"],
                           request=r["id"], protected_d=protected, actual_d=r["d"],
                           dispatch_ms=r["dispatch_ms"]))
    return events


def trial(root, sub, task, log=None):
    name = task["id"]
    require(c.accepted(root,task,c.fingerprint(sub)), "invalid receipt "+name)
    attempt = c.load(root/"receipts"/(name+".json"))["attempt"]
    dest = root/"attempts"/attempt/name
    d = dest/"result"
    spec = sub["specs"][task["trace"]]
    trace = make_trace(**spec)
    c.check_run(task,d,trace)
    params = c.load(d/"params.json")
    tokens, caps = quotas(sub)
    require(params["sample_ms"]==500 and params["sample_timeout_ms"]==300, "sampling config")
    require(params["kv_tokens"] == tokens and params["capacities"] == caps
            and params["block_size"] == 16 and params["reserve_pct"] == 10
            and params["queue_ms"] == 3000 and params["aging_ms"] == 500
            and params["scan"] == 8 and params["bypass_limit"] == 4
            and params["slo"] == {"short":[1000,80],"long":[4000,80]}, "wrong P5 params")
    rows = list(map(json.loads,c.read(d/"requests.jsonl").splitlines()))
    expected = {r["id"]:r for r in trace["requests"]}
    require(all(r["kind"]==expected[r["id"]]["kind"] and r["planned_ms"]==expected[r["id"]]["at_ms"]
                and (r["status"]!="ok" or (len(r["tokens"])==expected[r["id"]]["output"]
                     and (not params["admission"] or max(r["used_at_dispatch"])<=caps[0]))) for r in rows), "bad P5 request")
    data = c.load(d/"summary.json")
    m = metrics(trace,rows,params["slo"])
    require(m==data["metrics"] and m["all"]["backfills"]==data["queue"]["backfills"],
            "P5 summary mismatch")
    sampling = data["sampling"]
    workers = sampling["workers"]
    flags = []
    if (sampling.get("failure") or sampling["errors"] or sampling["skipped_ticks"]
            or set(workers)!={"P0","P1","D0","D1"}
            or any(w["valid"]<trace["window_ms"]/500*.90 or w.get("counter_reset")
                   or w.get("missing_preemptions") for w in workers.values())):
        flags.append("sampling")
    if m["all"]["p99_late_ms"] > 50:
        flags.append("client_late")
    detail = c.load(dest/"audit.json")
    require(not detail["issues"] and detail["total_bytes"] == sum(
        expected[r["id"]]["prompt"]*262144 for r in rows if r["status"]=="ok"),"NIXL mismatch")
    preempt = [w["delta"].get(audit.PREEMPT) for w in detail["workers"][2:]]
    if len(preempt)!=2 or None in preempt:
        flags.append("no_preemption_counter")
    all_stats = m["all"]
    policy = LABEL[task["variant"]]
    events = locality(rows, policy)
    if log is not None:
        log.extend(dict(seed=spec["seed"], probe=task["probe"], **e) for e in events)
    require(sum(bool(r.get("global_hold") or r.get("protected_d") is not None) for r in rows)
            == data["queue"]["protections"], "protection count mismatch")
    result = dict(seed=spec["seed"], policy=policy, other_d=len(events),
                  protected_heads_serving_other_d=len({e["head"] for e in events}),
                  probe=task["probe"], attempt=attempt, offered=len(rows),
                  returned=all_stats["states"].get("ok",0), passed=all_stats["slo_pass"],
                  goodput=all_stats["goodput_rps"], **data["queue"],
                  transfer_bytes=detail["total_bytes"],
                  flags=flags, trace_sha=c.digest(d/"trace.json"))
    for i in range(2):
        w = workers.get(f"D{i}",{})
        result.update({f"d{i}_peak":w.get("peak_kv"), f"d{i}_preempt":preempt[i],
                       f"d{i}_mean_abs_gap_pp":w.get("mean_abs_gap_pp")})
    for kind in ("short","long"):
        for key in ("offered","slo_pass","slo_fraction","p99_queue_ms","p99_ttft_ms",
                    "p99_tpot_ms","queue_timeout_fraction","backfills"):
            result[kind+"_"+key] = m[kind][key]
        result[kind+"_max_wait_ms"] = max(r.get("queue_wait_ms",0) for r in rows if r["kind"]==kind)
    return result


def decide(g, l):
    require((g["policy"],l["policy"])==("C2-G","C2-L") and g["trace_sha"]==l["trace_sha"],
            "unpaired probes")
    reasons = []
    if g["attempt"]!=l["attempt"] or g["flags"] or l["flags"]:
        reasons.append("probe_quality")
    if not g["protections"] or not l["other_d"]:
        reasons.append("no_protection_contrast")
    if min(r["returned"]/r["offered"] for r in (g,l)) < .95:
        reasons.append("excessive_loss")
    return dict(proceed=not reasons, reasons=reasons, global_holds=g["protections"], other_d=l["other_d"])


def gate(root, sub):
    return decide(*(trial(root,sub,t) for t in sub["tasks"][:2]))


def evaluate(root, sub):
    decision = gate(root,sub)
    tasks = sub["tasks"] if decision["proceed"] else sub["tasks"][:2]
    events = []
    rows = [trial(root,sub,t,events) for t in tasks]
    flags = [f'{r["seed"]}/{r["policy"]}/{f}' for r in rows for f in r["flags"]]
    if len({r["attempt"] for r in rows})!=1:
        flags.append("cross_attempt")
    pairs = []
    for seed in SEEDS if decision["proceed"] else ():
        group = {r["policy"]:r for r in rows if r["seed"]==seed}
        require(set(group)==set(LABEL.values()) and len({r["trace_sha"] for r in group.values()})==1,
                "unpaired confirmation")
        for a,b in (("B0","C0"), ("C0","C1"), ("C1","C2-G"), ("C2-G","C2-L"), ("C1","C2-L")):
            pairs.append(dict(seed=seed, baseline=a, treatment=b, **{k:group[b][k]-group[a][k] for k in (
                "goodput","passed","short_slo_fraction","long_slo_fraction","short_p99_queue_ms",
                "long_p99_queue_ms","long_max_wait_ms","long_queue_timeout_fraction",
                "short_queue_timeout_fraction")}))
    if pairs and not any(r["protections"] for r in rows if not r["probe"] and r["policy"]=="C2-G"):
        flags.append("no_confirmed_global_hold")
    if pairs and not any(not e["probe"] for e in events):
        flags.append("no_confirmed_local_bypass")
    outcome = "PROBE_ONLY" if not pairs else ("REVIEW" if flags else "MEASURED")
    summary = dict(plan_hash=c.fingerprint(sub), receipts=p3.files_for(root,dict(tasks=tasks)),
                   groups=len(rows), selection=dict(outcome=outcome), decision=decision,
                   quality_review=flags, paired=pairs, formal_other_d=sum(not e["probe"] for e in events))
    if pairs and not flags:
        primary = [p for p in pairs if p["baseline"]=="C2-G"]
        summary["median_local_minus_global"] = {k:statistics.median(p[k] for p in primary)
                                                for k in list(primary[0])[3:]}
    return summary, rows, events


def summarize(root,sub,dest):
    summary,rows,events = evaluate(root,sub)
    for name, data in [("trials", rows),("paired",summary["paired"]),("other_d",events)]:
        if data:
            buf = io.StringIO()
            writer = csv.DictWriter(buf,fieldnames=list(data[0]))
            writer.writeheader()
            writer.writerows(data)
            c.write(dest/(name+".csv"),buf.getvalue())
    return summary


def verify(root,sub,summary):
    return sub==stage_plan(c.load(root.parent.parent/"plan.json")) and evaluate(root,sub)[0]==summary


if __name__=="__main__":
    import sys
    if len(sys.argv)==1:
        sub = stage_plan(c.recipe("p5",[],1,4096,"/model"))
        for t in sub["tasks"]:
            spec = sub["specs"][t["trace"]]
            print(t["id"],spec["seconds"],"s",len(make_trace(**spec)["requests"]),"requests")
    else:
        root = Path(sys.argv[1])
        plan = c.load(root/"plan.json")
        require(plan["preset"]=="p5" and c.accepted(root,plan["tasks"][0],c.fingerprint(plan)),
                "invalid P5 results")
        print(json.dumps(evaluate(root/"stages/locality",stage_plan(plan))[0],indent=2))

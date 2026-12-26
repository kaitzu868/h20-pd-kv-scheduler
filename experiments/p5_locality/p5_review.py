"""Local evidence verification. Never execute archived scripts or mix in CPU rehearsal data."""
import csv
import json
from pathlib import Path
import re
import sys
import tempfile
import zipfile

import audit
import campaign as c
import p5
from p3 import require
from p3_transport import counters


def inspect_trial(dest):
    trace = c.load(dest/"result/trace.json")
    req = {r["id"]:r for r in trace["requests"]}
    rows = list(map(json.loads,c.read(dest/"result/requests.jsonl").splitlines()))
    samples = list(map(json.loads,c.read(dest/"result/samples.jsonl").splitlines()))
    before,after = [counters((dest/f"nvlink-{side}.txt").read_bytes()) for side in ("before","after")]
    valid = len(before)==144 and before.keys()==after.keys() and all(after[k]>=v for k,v in before.items())
    detail = c.load(dest/"audit.json")
    result = []
    for i in range(2):
        gpu = 2+i
        ids = [r["id"] for r in rows if r["status"]=="ok" and r["d"]==i]
        total = sum(req[rid]["prompt"]*262144 for rid in ids)
        pre,post = [audit.parse(c.read(dest/part/f"worker-{gpu}.prom")) for part in ("before","after")]
        require(all(pre[k]==post[k]==0 for k in audit.GAUGES), "D not drained")
        require(total==post[audit.BYTES]-pre[audit.BYTES]==detail["workers"][gpu]["expected_bytes"],
                "D byte mismatch")
        preempt = None
        if audit.PREEMPT in pre and audit.PREEMPT in post:
            preempt = post[audit.PREEMPT]-pre[audit.PREEMPT]
            require(preempt>=0, "D preemption reset")
        rx = sum(after[k]-v for k,v in before.items() if k[0]==gpu and k[2]=="Rx") if valid else None
        log = c.read(dest.parent/"2p2d"/f"worker-{gpu}.log")
        ipc = bool(re.search(r"remote memory read by ucp_get.*into cuda.*from cuda[\s\S]{0,900}zero-copy\s*\| cuda_ipc/cuda",log))
        series = [s for s in samples if s["worker"]==f"D{i}" and "error" not in s]
        result.append(dict(gpu=gpu,requests=len(ids),nixl_bytes=total,rx_kib=rx,
                           rx_minus_nixl_kib=rx-total/1024 if valid else None,ucx_ipc_logged=ipc,
                           preemptions=preempt,peak_kv=max((s[audit.GAUGES[2]] for s in series),default=None),
                           peak_reserved=max((s["reserved_blocks"] for s in series),default=None)))
    return result


def review(source,out):
    require(c.digest(source)==c.read(source.with_suffix(".sha256")).split()[0], "archive SHA")
    with zipfile.ZipFile(source) as z, tempfile.TemporaryDirectory() as tmp:
        require(z.testzip() is None, "archive CRC")
        require(not any(n.endswith("/SIMULATION") for n in z.namelist()),"simulation excluded")
        z.extractall(tmp)
        root, = (Path(tmp)/"runs").iterdir()
        plan = c.load(root/"plan.json")
        require(plan["preset"]=="p5" and set(plan["files"])==set(p5.FILES),"not P5")
        for name, digest in plan["files"].items():
            require(c.digest(Path(tmp)/name)==digest, "archived source "+name)
        design = c.recipe("p5",[],1,4096,plan["model"],config=plan["config"])
        require(dict(design,files=plan["files"])==plan, "changed design")
        require(c.accepted(root,plan["tasks"][0],c.fingerprint(plan)), "invalid receipts")
        sub = p5.stage_plan(plan)
        stage = root/"stages/locality"
        summary, rows, _ = p5.evaluate(stage,sub)
        transport = []
        for task, r in zip(sub["tasks"][:len(rows)],rows,strict=True):
            dest = stage/"attempts"/r["attempt"]/task["id"]
            for i, d in enumerate(inspect_trial(dest)):
                require(d["preemptions"]==r[f"d{i}_preempt"] and d["peak_kv"]==r[f"d{i}_peak"],
                        "counter/sample mismatch")
                transport.append(dict(seed=r["seed"],probe=r["probe"],policy=r["policy"],**d))
        out.mkdir(parents=True,exist_ok=False)
        with (out/"transport.csv").open("w",newline="",encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f,fieldnames=list(transport[0]))
            writer.writeheader()
            writer.writerows(transport)
        require(p5.summarize(stage,sub,out)==summary, "unstable summary")
        c.write(out/"summary.json",summary)
        print(summary["selection"],"groups",len(rows),"formal other-D bypasses",summary["formal_other_d"])
        print("Transport evidence requires review for",sum(d["rx_kib"] is None or
              not d["ucx_ipc_logged"] for d in transport),"decoder records. Inspect signed gaps in transport.csv.")


if __name__=="__main__":
    review(Path(sys.argv[1]),Path(sys.argv[2]))

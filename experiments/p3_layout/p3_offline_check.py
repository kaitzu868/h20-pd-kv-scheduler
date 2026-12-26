"""Check full-size candidate traces and re-read historical P2 counters locally."""
import hashlib
import json
import tempfile
import zipfile
from pathlib import Path
import campaign as c
import p3
from workload import make_trace, validate

cfg = dict(seqs=64, kv_gib=0, base_rps=None, winner=None, multi=None,
           critical_pct=100, long_prompt=8192, c2=True)
parent = c.recipe("p3", [], 1, 4096, "/model", config=cfg)
out = dict(label="offline shape checks only",historical_p2={},calibration=[],cases=[])
for spec in p3.calibration(parent)["specs"].values():
    tr=make_trace(**spec)
    validate(tr)
    out["calibration"].append({"rate":spec["rate"],"requests":len(tr["requests"])})
for base in p3.RATES[:-1]:
    coarse=p3.stage_plan(parent,"coarse",dict(base_rps=base))
    for winner in ("1p3d","2p2d","3p1d"):
        sel=dict(base_rps=base, winner=winner, multi="2p2d" if winner=="3p1d" else None)
        fine=p3.stage_plan(parent,"fine",sel)
        normal={key:make_trace(**spec) for key,spec in fine["specs"].items()}
        for quota in (16,24):
            plan=c.recipe("p3",[],1,4096,"/model",config=dict(cfg,kv_gib=quota,**sel))
            limited=p3.stage_plan(plan,"fine",{})
            assert fine["specs"]==limited["specs"] and fine["tasks"]==limited["tasks"]
        count=0
        for stage in (coarse,fine):
            assert len(set(t["id"] for t in stage["tasks"]))==len(stage["tasks"])
            for task in stage["tasks"]:
                tr=make_trace(**stage["specs"][task["trace"]])
                validate(tr)
                if stage==fine: assert tr==normal[task["trace"]]
                assert {r["kind"] for r in tr["requests"]}=={"short","long"}
                assert all(r["prompt"]%16==0 and (r["prompt"]+r["output"])<=65536*.9 for r in tr["requests"])
                count+=len(tr["requests"])
        out["cases"].append(dict(base=base,winner=winner,groups=len(coarse["tasks"])+len(fine["tasks"]),requests=count))
for file in sorted(Path("out").glob("evidence-p*Z-*.zip")):
    if not file.name.startswith(("evidence-pairbi-","evidence-p2-")): continue
    with zipfile.ZipFile(file) as z,tempfile.TemporaryDirectory() as tmp:
        prefix=next(n.removesuffix("audit.json") for n in z.namelist() if n.endswith("/pair_smoke_shortest_01/audit.json"))
        d=Path(tmp)
        for name in ("before/worker-0.prom","before/worker-1.prom","after/worker-0.prom","after/worker-1.prom",
                     "result/trace.json","result/requests.jsonl"):
            (d/name).parent.mkdir(exist_ok=True)
            (d/name).write_bytes(z.read(prefix+name))
        result=p3.audit_trial("pair",d)
        assert result["total_bytes"]==2684354560
        out["historical_p2"][file.name]=result["total_bytes"]
assert len(out["historical_p2"])==2
out["package_sha256"]=c.digest(Path("out/H20-P3-ready.zip"))
print(json.dumps(out,indent=2))

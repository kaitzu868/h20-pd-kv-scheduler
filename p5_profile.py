"""Optional, separate nsys pass after P5 measurements."""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess as sp
import sys
import time

import campaign as c


def capability():
    exe = shutil.which("nsys")
    if not exe:
        return {"ready": False, "reason":"nsys missing"}
    try:
        def read(*args):
            return sp.check_output([exe,*args], stderr=sp.STDOUT, timeout=8, text=True)
        version = read("--version").strip()
        help_text = read("profile","--help")
        missing = [k for k in ("--trace","--capture-range","--capture-range-end",
                                "--nvtx-capture","--cpuctxsw","--sample") if k not in help_text]
        return dict(ready=not missing, missing=missing, version=version, exe=exe)
    except (OSError, sp.SubprocessError) as e:
        return dict(ready=False,reason=str(e))


def counts(path):
    db = sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)
    try:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return {name:db.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0] if name in tables else 0
                for name in ("CUPTI_ACTIVITY_KIND_KERNEL","CUPTI_ACTIVITY_KIND_MEMCPY","NVTX_EVENTS")}
    finally:
        db.close()


def maybe_capture(parent, sub, selection, started):
    dest = parent/"profile"
    dest.mkdir()
    def finish(state, **details):
        c.write(dest/"status.json",dict(state=state,**details))
        print("P5-C",state,details,flush=True)
    if os.getenv("P5_PROFILE")!="1" or selection["outcome"]!="MEASURED":
        return finish("SKIPPED",reason="not requested or no clean confirmation")
    c.write(parent/"live.json",dict(stage="profile",task="P5-C",activity="profile/*.log",time=c.utc()))
    try:
        info = capability()
        c.write(dest/"capability.json",info)
        limit = c.load(parent/"launch.json")["limit_s"]
        if not info["ready"] or limit-(time.monotonic()-started)<510 or shutil.disk_usage(dest).free<8*2**30:
            return finish("SKIPPED",reason="requires nsys, 510s remaining and 8 GiB free")
        c.write(dest/"plan.json",sub)
        cmd = [info["exe"],"profile","--trace=cuda,nvtx","--sample=none","--cpuctxsw=none",
               "--capture-range=nvtx","--nvtx-capture=P5_WINDOW","--capture-range-end=stop",
               "--output="+str(dest/"window"),sys.executable,"p5_profile.py","child",str(dest)]
        c.write(dest/"command.json",cmd)
        with (dest/"nsys.log").open("xb") as out:
            sp.run(cmd,check=True,timeout=402,stdout=out,stderr=sp.STDOUT,
                   env={**os.environ,"NSYS_NVTX_PROFILER_REGISTER_ONLY":"0"})
            report = dest/"window.nsys-rep"
            if not report.stat().st_size or not (dest/"verified.json").exists():
                return finish("REVIEW",reason="missing capture or audit")
            db = dest/"window.sqlite"
            sp.run([info["exe"],"export","--type=sqlite","--output="+str(db),str(report)],
                   timeout=48,check=True,stdout=out,stderr=sp.STDOUT)
        stats = counts(db)
        finish("CAPTURED" if stats["CUPTI_ACTIVITY_KIND_KERNEL"] and stats["NVTX_EVENTS"]
               else "REVIEW",counts=stats,sha256=c.digest(report))
    except Exception as e:
        finish("REVIEW",reason=repr(e))


def child(dest):
    import p3
    import p5
    import pair_prep
    from torch.cuda import nvtx
    plan = c.load(dest/"plan.json")
    client = str(c.BASE/".client/bin/python")
    workers = []
    try:
        args = c.launch(plan,"2p2d",dest,workers)
        p5.check_capacity(args,plan)
        c.run_client(client,"traces/smoke.json",dest/"warm","shortest",args)
        c.check_run(dict(layout="2p2d",trace="smoke",variant="shortest"),
                    dest/"warm",c.load(c.BASE/"traces/smoke.json"))
        trace = p5.make_trace(seconds=6,rate=1,seed=1515,burst=False)
        c.write(dest/"input.json",trace)
        c.snapshot("2p2d",dest/"before")
        pair_prep.link_snapshot(dest,"before")
        nvtx.range_push("P5_WINDOW")
        try:
            c.run_client(client,str(dest/"input.json"),dest/"result","backfill",args)
        finally:
            nvtx.range_pop()
        pair_prep.link_snapshot(dest,"after")
        c.snapshot("2p2d",dest/"after")
        c.check_run(dict(layout="2p2d",trace="smoke",variant="backfill"),dest/"result",trace)
        p3.audit_trial("2p2d",dest)
        c.write(dest/"verified.json",dict(requests=len(trace["requests"])))
    finally:
        c.stop_workers(workers)


if __name__=="__main__":
    if sys.argv[1:]==["check"]:
        print(json.dumps(capability()))
    elif len(sys.argv)==3 and sys.argv[1]=="child":
        child(Path(sys.argv[2]))
    else:
        sys.exit("expected check or child DIR")

"""Linux local-only integration test. A temporary copy replaces the vLLM servers."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

import campaign as c
import manage
import p3_rehearse
import p4


def run_case(dest, case):
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        for name in (*p4.FILES, "p3_rehearse.py"):
            (base/name).parent.mkdir(exist_ok=True,parents=True)
            shutil.copyfile(c.BASE/name,base/name)
        p3_rehearse.patch_tree(base)
        if case != "stop":
            # Six running long requests leave room for two short ones, not the next long one.
            path = base/"workload.py"
            with path.open("a") as out:
                out.write("""
def make_trace(**spec):
    rows = _original_trace(**spec)["requests"][:10]
    for i,r in enumerate(rows):
        r.update(at_ms=0 if not i else 350+i*40, prompt=(8224 if spec["seed"]==404 else 8192) if i<7 else 512,
                 output=128 if i<7 else 256, kind="long" if i<7 else "short")
    return dict(window_ms=1500,requests=rows)
""")
            path = base/"p3_rehearse.py"
            path.write_text(path.read_text().replace("Mock.moved+=len(body", """if body["max_tokens"]==128: time.sleep(1.25)
                    if not (Path("corrupt").exists() and len(body["prompt"])==8224):
                        Mock.moved+=len(body"""))
        root = base/"runs/mock"
        def run(*args):
            return subprocess.check_output([sys.executable,*args],cwd=base,
                env={**os.environ,"HOME":tmp,"PYTHONDONTWRITEBYTECODE":"1"},timeout=25,text=True)
        def launch(action):
            print(case,run("manage.py",action,"mock",*(["p4"] if action=="start" else []),
                     "--limit-sec","150","--idle-sec","30"),flush=True)
            folder = manage.session(root)
            until = time.monotonic()+170
            while time.monotonic()<until:
                status = c.load(folder/"status.json")
                if manage.proc_start(status["guard_pid"])!=status["guard_birth"]:
                    break
                time.sleep(.2)
            else:
                run("manage.py","stop","mock")
                raise TimeoutError()
            assert status["power"]=="dry-run"
            print(case,status["state"],status["elapsed_s"],flush=True)
            if status["state"]=="DONE":
                print(c.load(folder/"pilot/result/summary.json")["decision"],flush=True)
                if c.load(folder/"pilot/result/summary.json")["quality_review"]:
                    print(c.read(folder/"pilot/result/trials.csv")[:1400],flush=True)
            if status["state"]!="DONE":
                print(c.read(folder/"runner.log")[-2400:],c.read(folder/"guard.log")[-500:])
            return status["state"]
        if case=="recover":
            (base/"corrupt").touch()
            assert launch("start")=="FAILED"
            assert "NIXL bytes" in c.read(manage.session(root)/"runner.log")
            saved = {p:c.digest(p) for p in (root/"stages/pilot/receipts").glob("*.json")}
            assert len(saved)==2
            (base/"corrupt").unlink()
            assert launch("resume")=="DONE"
            assert all(c.digest(p)==v for p,v in saved.items())
        else:
            assert launch("start")=="DONE"
        result = json.loads(run("p4.py","runs/mock"))
        print(case,result["decision"],result["selection"],result["quality_review"],flush=True)
        assert result["groups"]==(2 if case=="stop" else 10)
        assert result["selection"]["outcome"]==dict(stop="PROBE_ONLY",full="MEASURED",recover="REVIEW")[case]
        assert "Already complete" in run("manage.py","resume","mock","--limit-sec","30")
        archive = base/f"evidence-mock-{manage.session(root).name}.zip"
        assert c.digest(archive)==archive.with_suffix(".sha256").read_text().split()[0]
        with zipfile.ZipFile(archive) as z:
            assert z.testzip() is None and "p4.py" in z.namelist()
            assert any(n.endswith("trials.csv") for n in z.namelist())
        c.write(dest/(case+".json"),dict(simulation=True,case=case,summary=result,
                mock_archive_sha=c.digest(archive)))
        shutil.copyfile(archive,dest/(case+"-simulation-only.zip"))
        receipt = next((root/"stages/pilot/receipts").glob("*.json"))
        receipt.write_text("{}")
        plan = c.load(root/"plan.json")
        assert not c.accepted(root,plan["tasks"][0],c.fingerprint(plan))


if __name__=="__main__":
    out = Path(sys.argv[1])
    out.mkdir(parents=True,exist_ok=True)
    for case in sys.argv[2:] or ("stop","full","recover"):
        run_case(out,case)
    print("Local simulation only. P4 PASS")

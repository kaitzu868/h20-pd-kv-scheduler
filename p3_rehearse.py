"""Linux only. Isolated, time-compressed HTTP rehearsal. No CUDA or cloud commands."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import tempfile
import zipfile
import audit
import campaign as c
import manage
import p3


def worker():
    argv=sys.argv
    port=int(argv[argv.index("--port")+1])
    kv=json.loads(argv[argv.index("--kv-transfer-config")+1]) if "--kv-transfer-config" in argv else {}
    role=kv.get("kv_role","mixed")
    assert os.environ["VLLM_BATCH_INVARIANT"]=="0"
    assert int(os.environ["CUDA_VISIBLE_DEVICES"])==port-8000
    if kv:
        assert int(os.environ["VLLM_NIXL_SIDE_CHANNEL_PORT"])==port-2400
        assert kv["kv_load_failure_policy"]=="fail"
    limit=int(argv[argv.index("--kv-cache-memory-bytes")+1])//262144 if "--kv-cache-memory-bytes" in argv else 210432
    print(f"GPU KV cache size: {limit} tokens",flush=True)
    class Mock(BaseHTTPRequestHandler):
        moved=0
        def log_message(self,*a): pass
        def send(self,data,kind="text/plain"):
            enc=data.encode()
            self.send_response(200)
            self.send_header("Content-Type",kind)
            self.send_header("Content-Length",str(len(enc)))
            self.end_headers()
            self.wfile.write(enc)
        def do_GET(self):
            if self.path=="/health":
                return self.send("ok")
            assert self.path=="/metrics"
            d=dict.fromkeys([*audit.GAUGES,audit.PREEMPT,audit.LATE,audit.FAIL,audit.EXPIRED],0)
            d["process_start_time_seconds"]=123
            d[audit.BYTES]=Mock.moved
            self.send("".join(f"{k} {v}\n" for k,v in d.items()))
        def do_POST(self):
            body=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            kv=body.get("kv_transfer_params")
            if role=="kv_producer":
                assert not body["stream"] and kv["do_remote_decode"]
                kv.update(do_remote_decode=False,do_remote_prefill=True,remote_port=port,
                          remote_block_ids=[[2]],remote_engine_id=f"mock{port}")
                return self.send(json.dumps(dict(kv_transfer_params=kv)),"application/json")
            if role=="kv_consumer":
                assert kv["do_remote_prefill"] and kv["remote_port"]<port
                assert kv["transfer_id"]==self.headers["X-Request-Id"]
                if not (Path("corrupt").is_file() and port==8001 and body["max_tokens"]==4):
                    Mock.moved+=len(body["prompt"])*262144
            else:
                assert not kv
            assert body["stream"]
            out=json.dumps({"choices":[{"token_ids":list(range(body["max_tokens"]))}]})
            self.send("data: "+out+"\n\ndata: [DONE]\n\n","text/event-stream")
    ThreadingHTTPServer.request_queue_size=64
    ThreadingHTTPServer(("127.0.0.1",port),Mock).serve_forever()


def patch_tree(base):
    # All changes live in a private temporary copy. Real deployment has no mock switches.
    def append(name,src):
        with (base/name).open("a") as f: f.write("\n"+src+"\n")
    append("p3.py",'''
def preflight(folder,plan):
    print("SIMULATION no GPU", flush=True)
    (folder/"SIMULATION").touch()
def queue_health(path,window):
    # Synthetic rising queues on the upper calibration points only.
    return {"M0":[0, int(any(k in str(path) for k in ("mixed_cal06","mixed_cal07","mixed_cal08")))]}
''')
    append("h20.py",'''
_original=worker
def worker(layout,i,model,help_text,batch,seqs,kv_gib):
    env,cmd=_original(layout,i,model,None,batch,seqs,kv_gib)
    return env,[sys.executable,"p3_rehearse.py","--mock-worker",*cmd[2:]]
def cli_help(): return ""
''')
    append("pair_prep.py",'''
def link_snapshot(folder,label):
    (folder/f"nvlink-{label}.txt").write_text("local simulation")
''')
    append("workload.py",'''
_original_trace=make_trace
def make_trace(*args,**kwargs):
    trace=_original_trace(*args,**kwargs)
    trace["requests"]=trace["requests"][:10]
    trace["window_ms"]=200
    for i,row in enumerate(trace["requests"]):
        row.update(at_ms=i*13.,prompt=16 if row["kind"]=="short" else 32,output=4)
    return trace
''')
    path=base/"campaign.py"
    path.write_text(path.read_text().replace("time.sleep(2)","time.sleep(.04)"))
    trace=c.load(base/"traces/smoke.json")
    for i,row in enumerate(trace["requests"]):
        row.update(at_ms=i*15.,prompt=16,output=4)
    c.write(base/"traces/smoke.json",trace)
    wrapper=base/".client/bin/python"
    wrapper.parent.mkdir(parents=True)
    wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    wrapper.chmod(0o700)


def rehearse(dest,quota=False):
    dest.mkdir(parents=True,exist_ok=False)
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp)
        for name in (*c.SOURCES,*p3.EXTRA,"p3_rehearse.py"):
            (base/name).parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(c.BASE/name,base/name)
        patch_tree(base)
        root=base/"runs/mock"
        def run(*args):
            return subprocess.check_output([sys.executable,*args],cwd=base,env={**os.environ,
                "HOME":tmp,"PYTHONDONTWRITEBYTECODE":"1"},timeout=20,text=True)
        def wait():
            a=manage.session(root)
            until=time.monotonic()+240
            while time.monotonic()<until:
                status=c.load(a/"status.json")
                if manage.proc_start(status["guard_pid"])!=status["guard_birth"]:
                    break
                time.sleep(.25)
            else:
                run("manage.py","stop","mock")
                raise TimeoutError()
            assert status["power"]=="dry-run"
            print(status["state"],status["done"],status["elapsed_s"],flush=True)
            return status["state"]
        args=["manage.py","start","mock","p3","--c2","--limit-sec","220","--idle-sec","40"]
        if quota:
            args+=["--kv-gib","16","--base-rps","3","--winner","3p1d","--multi","2p2d"]
        try:
            if not quota: (base/"corrupt").touch()
            print(run(*args),flush=True)
            if not quota:
                assert wait()=="FAILED"
                first=manage.session(root)
                assert "NIXL bytes" in c.read(first/"runner.log")
                saved={str(p):c.digest(p) for p in (root/"stages").glob("*/receipts/*.json")}
                assert len(saved)>=13
                print("Injected D byte loss detected; valid receipts",len(saved),flush=True)
                (base/"corrupt").unlink()
                print(run("manage.py","resume","mock","--limit-sec","220","--idle-sec","40"))
            assert wait()=="DONE"
            if not quota:
                assert all(c.digest(Path(k))==v for k,v in saved.items())
            print(run("p3.py","verify","mock"),flush=True)
            assert "Already complete" in run("manage.py","resume","mock","--limit-sec","30")
            final=manage.session(root)
            archive=base/f"evidence-mock-{final.name}.zip"
            with zipfile.ZipFile(archive) as z:
                assert z.testzip() is None
                assert any(n.endswith("confirmed.json") for n in z.namelist())
            assert c.digest(archive)==archive.with_suffix(".sha256").read_text().split()[0]
            results={}
            for stage in (root/"stages").iterdir():
                sub=c.load(stage/"plan.json")
                receipts=list((stage/"receipts").glob("*.json"))
                results[stage.name]=len(receipts)
                assert len(receipts)==len(sub["tasks"])
            assert results==({"fine":54} if quota else {"calibrate":9,"coarse":44,"fine":36})
            print("SIMULATION PASS",results,"archive CRC/SHA-256 pass",flush=True)
            c.write(dest/"simulation.json",dict(mode="CPU simulation",groups=results,
                    recovery=not quota,archive_sha256=c.digest(archive)))
            shutil.copyfile(archive,dest/"simulation-only.zip")
        finally:
            if root.exists():
                for p in root.rglob("*.log"):
                    path=dest/p.relative_to(root)
                    path.parent.mkdir(parents=True,exist_ok=True)
                    shutil.copyfile(p,path)
                for p in root.rglob("runner.log"):
                    if "Traceback" in c.read(p): print(c.read(p)[-650:])


if __name__=="__main__":
    if "--mock-worker" in sys.argv:
        worker()
    else:
        parser=argparse.ArgumentParser()
        parser.add_argument("dest",type=Path)
        parser.add_argument("--quota",action="store_true")
        a=parser.parse_args()
        rehearse(a.dest,a.quota)

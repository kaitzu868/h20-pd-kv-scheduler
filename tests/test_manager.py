"""Local only. Power actions are always mocked, Linux subprocess cases use CPU fixtures."""
import errno
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess as sp
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import campaign
import manage


class SafetyTests(unittest.TestCase):
    def test_autodl_no_shebang(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(manage, "armed",return_value=True), \
                patch.object(os,"sync",create=True), patch.object(manage.sp,"run") as cmd:
            cmd.side_effect=[OSError(errno.ENOEXEC,"format"),None]
            self.assertEqual(manage.poweroff(Path(tmp),"dummy",{}),"requested")
            self.assertEqual(cmd.call_count,2)
            cmd.assert_called_with(["/bin/bash","/usr/bin/shutdown","-h","now"],check=True,timeout=20)

    def test_no_fallback_after_disarm_or_other_errors(self):
        for error in (errno.EACCES,errno.ENOEXEC):
            with tempfile.TemporaryDirectory() as tmp, patch.object(manage,"armed",return_value=True), \
                    patch.object(os,"sync",create=True), patch.object(manage.sp,"run") as cmd:
                def failed(*args,**kwargs):
                    if error==errno.ENOEXEC:
                        (Path(tmp)/"DISARM").touch()
                    raise OSError(error,"unavailable")
                cmd.side_effect=failed
                if error==errno.ENOEXEC:
                    self.assertEqual(manage.poweroff(Path(tmp),"dummy",{}),"cancelled")
                else:
                    with self.assertRaises(PermissionError):
                        manage.poweroff(Path(tmp),"dummy",{})
                self.assertEqual(cmd.call_count,1)

    def test_default_never_calls_shutdown(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(manage.sp, "run") as call:
            path = Path(tmp)
            self.assertEqual(manage.poweroff(path, None, {"gpus": 4}), "disabled")
            with self.assertRaises(ValueError):
                manage.armed("bogus", {"gpus": 0})
            call.assert_not_called()

    def test_one_shot_and_disarm(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(manage, "armed", return_value=True), \
                patch.object(manage.sp, "run") as cmd, patch.object(os, "sync", create=True):
            path = Path(tmp)
            (path / "DISARM").touch()
            self.assertEqual(manage.poweroff(path, "dummy", {}), "cancelled")
            cmd.assert_not_called()
            (path / "DISARM").unlink()
            self.assertEqual(manage.poweroff(path, "dummy", {}), "requested")
            with self.assertRaises(FileExistsError):
                manage.poweroff(path, "dummy", {})
            cmd.assert_called_once_with(["/usr/bin/shutdown", "-h", "now"], check=True, timeout=20)

    def test_plan_and_log_parser(self):
        plan = campaign.recipe("four", ["mixed"], 3, 4096, "/model")
        self.assertEqual(len(plan["tasks"]), 33)
        self.assertEqual(len({t["id"] for t in plan["tasks"]}), 33)
        self.assertEqual(campaign.capacity("GPU KV cache size: 131,072 tokens"), 131072)
        with self.assertRaises(ValueError):
            campaign.capacity("KV unknown")
        with self.assertRaises(ValueError):
            campaign.recipe("four", ["../out/x"], 1, 4096, "/model")


@unittest.skipUnless(sys.platform == "linux", "requires Linux process groups")
class BackgroundTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        for file in campaign.SOURCES:
            shutil.copyfile(campaign.BASE / file, self.base / file)
        shutil.copytree(campaign.BASE / "traces", self.base / "traces")
        self.root = self.base / "runs" / "trial"
        # Work in an isolated copy. Allow first trial to finish, pause the second.
        p = self.base / "bench.py"
        p.write_text(p.read_text().replace('stats, events = simulate(',
            'if not a.clean and Path("hold").exists():\n'
            '            __import__("time").sleep(30)\n'
            '        stats, events = simulate('))
        self.hold = self.base / "hold"
        self.hold.touch()
        self.addCleanup(self.cleanup)

    def command(self, *args, ok=True):
        cmd = [sys.executable, "manage.py", *args]
        run = sp.run(cmd, cwd=self.base, capture_output=True, text=True, timeout=15,
                     env={**os.environ, "HOME": str(self.base)})
        self.assertEqual(run.returncode == 0, ok, f"exit={run.returncode} {run.stderr}{run.stdout}")
        return run.stdout

    def status(self):
        return campaign.load(manage.session(self.root) / "status.json")

    def wait(self, predicate, timeout=12):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            s = self.status()
            if predicate(s):
                return s
            time.sleep(.06)
        self.fail((s, campaign.read(manage.session(self.root) / "guard.log")))

    def ended(self, label):
        return self.wait(lambda s: s["state"] == label and
                         manage.proc_start(s["guard_pid"]) != s["guard_birth"])

    def cleanup(self):
        if (self.root / "current").exists():
            folder = manage.session(self.root)
            (folder / "DISARM").touch()
            (folder / "STOP").touch()
            if (folder / "status.json").exists():
                self.wait(lambda s: manage.proc_start(s["guard_pid"]) != s["guard_birth"])

    def start(self, sec=30, idle=15):
        self.command("start", "trial", "offline", "--limit-sec", str(sec), "--idle-sec", str(idle))

    def during(self):
        return self.wait(lambda s: len(s["done"]) == 1 and s["task"].endswith("faults_01"))

    def test_detach_lock_stop_resume_and_corruption(self):
        self.start()
        s = self.during()
        self.command("start", "collision", "offline", "--limit-sec", "20", ok=False)
        self.assertFalse((self.base / "runs/collision").exists())
        self.command("stop", "trial")
        self.ended("STOPPED")
        self.hold.unlink()
        self.command("resume", "trial", "--limit-sec", "20")
        self.ended("DONE")
        first = self.root / "attempts" / s["attempt"] / s["done"][0]
        self.assertTrue(first.exists())
        self.assertFalse((manage.session(self.root) / s["done"][0]).exists())
        self.assertIn("Already complete", self.command("resume", "trial", "--limit-sec", "20"))
        (first / "result/events.jsonl").write_text("corrupted")
        self.command("resume", "trial", "--limit-sec", "20")
        self.ended("DONE")
        self.assertTrue((manage.session(self.root) / s["done"][0]).exists())
        self.assertEqual((first / "result/events.jsonl").read_text(), "corrupted")
        (self.base / "pd_router.py").write_text("# modified")
        self.command("resume", "trial", "--limit-sec", "20", ok=False)

    def test_crash_guard(self):
        self.start()
        s = self.during()
        self.assertEqual(manage.proc_start(s["runner_pid"]), s["runner_birth"])
        os.kill(s["runner_pid"], signal.SIGKILL)
        data = self.ended("FAILED")
        self.assertEqual(data["returncode"], -signal.SIGKILL)
        self.assertEqual(data["power"], "dry-run")

    def test_deadline(self):
        self.start(2)
        s = self.ended("TIMEOUT")
        self.assertEqual(len(s["done"]), 1)
        self.assertIsNone(manage.proc_start(s["runner_pid"]))

    def test_idle_guard(self):
        self.start(25, 2)
        self.command("disarm", "trial")
        s = self.ended("STALLED")
        self.assertEqual(s["power"], "cancelled")

    def test_mock_pair_lifecycle(self):
        # Temporary, loopback-only replicas. Do not touch real GPUs or occupy user ports.
        for port in (8000, 8001):
            try:
                with socket.socket() as sock:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    sock.bind(("127.0.0.1", port))
                    sock.listen()
            except OSError:
                self.skipTest("ports already in use")
        (self.base / ".client/bin").mkdir(parents=True)
        wrapper = self.base / ".client/bin/python"
        wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
        wrapper.chmod(0o700)
        (self.base / "mock.py").write_text(r'''
import sys,json
from http.server import BaseHTTPRequestHandler, HTTPServer
class Mock(BaseHTTPRequestHandler):
    moved=0
    def do_GET(self):
        counters=dict(nixl_bytes_transferred_sum=Mock.moved,nixl_num_failed_transfers=0,
                      nixl_num_kv_expired_reqs=0,num_requests_waiting=0,
                      num_requests_running=0,kv_cache_usage_perc=0)
        self.reply("".join(f"vllm:{k} {v}\n" for k,v in counters.items()))
    def reply(self, msg):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(msg.encode())
    def do_POST(self):
        data=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if not data["stream"]:
            self.reply(json.dumps(dict(kv_transfer_params=dict(do_remote_prefill=True,
                remote_engine_id="fake",remote_block_ids=[[3]]))))
        else:
            assert data["kv_transfer_params"]["remote_block_ids"]==[[3]]
            Mock.moved+=1024
            self.reply('data: {"choices":[{"token_ids":[1,2,3]}]}\n\ndata: [DONE]\n\n')
print("GPU KV cache size: 32,768 tokens", flush=True)
HTTPServer(("127.0.0.1",int(sys.argv[1])),Mock).serve_forever()
''')
        h = self.base / "h20.py"
        h.write_text(h.read_text().split('if __name__ == "__main__":')[0] + '''
def cli_help():
    return "mock"
def worker(layout,i,*args):
    return {}, [sys.executable,"mock.py",str(8000+i)]
''')
        smoke = dict(window_ms=1000, requests=[
            dict(id="mock", kind="short", prompt=6, output=3, seed=42, at_ms=0)])
        (self.base / "traces/smoke.json").write_text(json.dumps(smoke))
        self.command("start", "trial", "pair", "--limit-sec", "45")
        s = self.wait(lambda x: x["state"] in ("FAILED", "DONE") and
                      manage.proc_start(x["guard_pid"]) != x["guard_birth"], 40)
        folder = manage.session(self.root)
        self.assertEqual(s["state"], "DONE", campaign.read(folder / "runner.log"))
        self.assertTrue(campaign.load(folder / s["done"][0] / "audit.json")["counter_checks_passed"])
        for port in (8000, 8001):
            with socket.socket() as sock:
                self.assertNotEqual(sock.connect_ex(("127.0.0.1", port)), 0)


if __name__ == "__main__":
    unittest.main()

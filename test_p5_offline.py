"""Additional local checks for profile orchestration, no CUDA or nsys required."""
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import campaign as c
import p5_profile as pc


class ProfileFlow(unittest.TestCase):
    def test_budget_export_and_missing_capture(self):
        for case in ("budget","space","timeout","empty","captured"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                dest = root/"profile"
                c.write(root/"launch.json",dict(limit_s=500 if case=="budget" else 1200))

                def simulate(cmd, **kw):
                    if cmd[1]=="profile":
                        self.assertIn("--capture-range=nvtx",cmd)
                        self.assertIn("--nvtx-capture=P5_WINDOW",cmd)
                        self.assertEqual(kw["env"]["NSYS_NVTX_PROFILER_REGISTER_ONLY"],"0")
                        if case=="timeout":
                            raise subprocess.TimeoutExpired(cmd,kw["timeout"])
                        (dest/"window.nsys-rep").write_bytes(b"mock only")
                        c.write(dest/"verified.json",dict(requests=6))
                    else:
                        self.assertEqual(cmd[1],"export")
                        db = sqlite3.connect(dest/"window.sqlite")
                        try:
                            for name in ("CUPTI_ACTIVITY_KIND_KERNEL","NVTX_EVENTS"):
                                db.execute(f"CREATE TABLE {name}(i INTEGER)")
                                if case=="captured":
                                    db.execute(f"INSERT INTO {name} VALUES(1)")
                            db.commit()
                        finally:
                            db.close()

                disk = SimpleNamespace(free=(7 if case=="space" else 10)*2**30)
                with patch.dict(os.environ,P5_PROFILE="1"), \
                        patch.object(pc,"capability",return_value=dict(ready=True,exe="nsys")), \
                        patch.object(pc.shutil,"disk_usage",return_value=disk), \
                        patch.object(pc.sp,"run",side_effect=simulate) as run:
                    pc.maybe_capture(root,{},dict(outcome="MEASURED"),time.monotonic())
                state = c.load(dest/"status.json")["state"]
                if case in ("space","budget"):
                    run.assert_not_called()
                    self.assertEqual(state,"SKIPPED")
                else:
                    self.assertEqual(state,"CAPTURED" if case=="captured" else "REVIEW")
                self.assertFalse((root/"locality").exists())

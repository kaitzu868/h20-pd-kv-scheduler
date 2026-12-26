import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

import campaign as c
import h20
import p5
import p5_profile as pc
from pd_router import AdmissionQueue, Router


class Locality(unittest.TestCase):
    def test_design(self):
        plan = c.recipe("p5",[],1,4096,"/model")
        self.assertEqual(plan,c.recipe("p5",[],1,4096,"/model",config=plan["config"]))
        sub = p5.stage_plan(plan)
        tasks = sub["tasks"]
        self.assertEqual(len(tasks),22)
        self.assertEqual(sum(t["probe"] for t in tasks),2)
        self.assertEqual(sum(len(p5.make_trace(**sub["specs"][t["trace"]])["requests"])
                             for t in tasks),5632)
        for seed in p5.SEEDS:
            variants = [t["variant"] for t in tasks if t["trace"]==f"burst_{seed}"]
            self.assertCountEqual(variants,p5.LABEL)
        self.assertEqual(p5.quotas(plan),([34816]*2,[1958]*2))
        p5.check_capacity(["--kv-tokens","34816","34816","--prefills"],plan)
        with self.assertRaises(ValueError):
            p5.check_capacity(["--kv-tokens","34816","32768","--prefills"],plan)
        for i in range(4):
            _,cmd = h20.worker("2p2d",i,"/model",kv_gib=8.5)
            self.assertEqual("--kv-cache-memory-bytes" in cmd,i>=2)
            if i>=2:
                self.assertEqual(cmd[cmd.index("--kv-cache-memory-bytes")+1],"9126805504")
        self.assertEqual(p5.quotas(dict(config=dict(kv_gib=8))),([32768]*2,[1843]*2))

    def test_protected_d_zero_and_global_control(self):
        for global_hold in (True,False):
            r = Router(2,[600,600],16)
            q = AdmissionQueue(r,True,global_protect=global_hold)
            active = [r.reserve(str(i),8192,128,0,4000) for i in range(2)]
            head = dict(id="h",prompt=8192,output=128,kind="long",status="ok")
            small = dict(id="s",prompt=512,output=256,kind="short",status="ok")
            q.add(head,0,3000)
            self.assertIsNone(q.attempt(head,0,3000,head))
            q.add(small,501,3501)
            bypass = q.attempt(small,501,3501,small)
            if global_hold:
                self.assertIsNone(bypass)
                self.assertIsNone(q.attempt(small,510,3501,small))
            else:
                self.assertEqual((small["excluded_d"],bypass.decode),(0,1))
                small.update(d=bypass.decode,dispatch_ms=501)
            self.assertEqual(q.protections,1)
            r.confirm_released(active[0])
            first = q.attempt(head,600,3000,head)
            self.assertEqual(first.decode,0)
            if global_hold:
                self.assertTrue(head["global_hold"])
                bypass = q.attempt(small,601,3501,small)
            else:
                self.assertEqual(len(p5.locality([head,small],"C2-L")),1)
                with self.assertRaises(ValueError):
                    p5.locality([head,dict(small,d=0)],"C2-L")
            for ticket in (active[1],first,bypass):
                self.assertTrue(r.confirm_released(ticket))
            self.assertTrue(r.idle)
        with self.assertRaises(ValueError):
            AdmissionQueue(r,global_protect=True)

    def test_probe_gate_does_not_select_on_gain(self):
        g = dict(policy="C2-G",protections=1,trace_sha="a",flags=[],attempt="1",
                 returned=95,offered=100,goodput=5)
        l = dict(g,policy="C2-L",goodput=1,other_d=1)
        self.assertTrue(p5.decide(g,l)["proceed"])
        for change in (dict(other_d=0),dict(attempt="2"),dict(returned=94),dict(flags=["sampling"])):
            self.assertFalse(p5.decide(g,dict(l,**change))["proceed"])
        self.assertFalse(p5.decide(dict(g,protections=0),l)["proceed"])
        with self.assertRaises(ValueError):
            p5.decide(g,dict(l,trace_sha="b"))

    def test_profile_skips(self):
        for mode,quality,budget in (("0","MEASURED",900),("1","PROBE_ONLY",900),
                                    ("1","MEASURED",100),("1","MEASURED",900)):
            with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,P5_PROFILE=mode), \
                    patch.object(pc.shutil,"which",return_value=None), patch.object(pc.sp,"run") as run:
                root = Path(tmp)
                c.write(root/"launch.json",dict(limit_s=budget))
                pc.maybe_capture(root,{},dict(outcome=quality),time.monotonic())
                self.assertEqual(c.load(root/"profile/status.json")["state"],"SKIPPED")
                run.assert_not_called()

    def test_profile_sqlite(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"window.sqlite"
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE CUPTI_ACTIVITY_KIND_KERNEL(id INTEGER)")
            db.execute("INSERT INTO CUPTI_ACTIVITY_KIND_KERNEL VALUES(1)")
            db.commit()
            db.close()
            stats = pc.counts(path)
            self.assertEqual(stats["CUPTI_ACTIVITY_KIND_KERNEL"],1)
            self.assertEqual(stats["CUPTI_ACTIVITY_KIND_MEMCPY"],0)

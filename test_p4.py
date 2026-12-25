import unittest

import campaign as c
import h20
import p4
import p4_estimate
from workload import make_trace


class Limited(unittest.TestCase):
    def test_plan(self):
        plan = c.recipe("p4",[],1,4096,"/model")
        sub = p4.stage_plan(plan)
        self.assertEqual(plan,c.recipe("p4",[],1,4096,"/model",config=plan["config"]))
        self.assertEqual(len(sub["tasks"]),10)
        self.assertEqual(sum(t["probe"] for t in sub["tasks"]),2)
        self.assertEqual([t["variant"] for t in sub["tasks"][2::2]],["backfill","both"]*2)
        self.assertTrue(all(t["layout"]=="3p1d" for t in sub["tasks"]))
        self.assertEqual(sum(len(make_trace(**sub["specs"][t["trace"]])["requests"])
                             for t in sub["tasks"]),2432)
        for a,b in zip(sub["tasks"][::2],sub["tasks"][1::2]):
            self.assertEqual(a["trace"],b["trace"])
            self.assertEqual({a["variant"],b["variant"]},{"both","backfill"})
        with self.assertRaises(ValueError):
            c.recipe("p4",[],1,4096,"/model",config=dict(p4.CONFIG,kv_gib=16))

    def test_capacity(self):
        for i in range(4):
            _,cmd = h20.worker("3p1d",i,"/model",kv_gib=14)
            self.assertEqual("--kv-cache-memory-bytes" in cmd,i==3)
            self.assertEqual("--gpu-memory-utilization" in cmd,i!=3)
            if i==3:
                self.assertEqual(int(cmd[cmd.index("--kv-cache-memory-bytes")+1]),14*2**30)
        p4.check_capacity(["--kv-tokens","57344","--prefills"])
        for cap in ("214736","65536","0"):
            with self.assertRaises(ValueError):
                p4.check_capacity(["--kv-tokens",cap,"--prefills"])

    def test_gate(self):
        a = dict(policy="C1",trace_sha="fixed",flags=[],returned=95,offered=100,
                 attempt="same",hol_ms=500,backfills=0)
        b = dict(a,policy="C2",backfills=2)
        self.assertTrue(p4.decide(a,b)["proceed"])
        self.assertFalse(p4.decide(dict(a,hol_ms=499),b)["proceed"])
        for change in (dict(backfills=1),dict(flags=["sampling"]),dict(returned=94),
                       dict(attempt="new")):
            self.assertFalse(p4.decide(a,dict(b,**change))["proceed"])
        with self.assertRaises(ValueError):
            p4.decide(a,dict(b,trace_sha="different"))

    def test_sensitivity(self):
        rows = [dict(id=str(i),at_ms=100*i,prompt=8192 if i<2 else 512,
                     output=128 if i<2 else 256) for i in range(4)]
        duration = {str(i):900 for i in range(4)}
        a,b = [p4_estimate.replay(dict(requests=rows),duration,620,bf) for bf in (False,True)]
        self.assertEqual((a["backfills"],b["backfills"]),(0,2))
        self.assertEqual(a["hol_ms"],800)
        self.assertLessEqual(b["peak_blocks"],620)
        self.assertEqual(b["timeouts"],0)

"""P3 decision, audit, hardware-gate and receipt tests. No GPU or external requests."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import audit
import campaign as c
import h20
import p3
from pd_router import Router

CFG = dict(seqs=64,kv_gib=0,base_rps=None,winner=None,multi=None,critical_pct=100,
           long_prompt=8192,c2=True)


class FourCard(unittest.TestCase):
    def test_layout_configuration(self):
        for layout in ("mixed","1p3d","2p2d","3p1d"):
            for i,role in enumerate(h20.LAYOUTS[layout]):
                env,cmd=h20.worker(layout,i,"/model",kv_gib=16)
                p3.configure(env,cmd)
                self.assertEqual(env["VLLM_BATCH_INVARIANT"],"0")
                self.assertEqual(env["CUDA_VISIBLE_DEVICES"],str(i))
                self.assertEqual("--kv-cache-memory-bytes" in cmd,role!="P")
                if role!="M":
                    self.assertEqual(env["VLLM_NIXL_SIDE_CHANNEL_PORT"],str(5600+i))
                    kv=json.loads(cmd[cmd.index("--kv-transfer-config")+1])
                    self.assertEqual(kv["kv_connector_extra_config"]["kv_lease_duration"],30)

    def test_funnel_plans(self):
        plan=c.recipe("p3",[],1,4096,"/model",config=CFG)
        self.assertEqual(len(p3.calibration(plan)["tasks"]),9)
        self.assertEqual(len(p3.stage_plan(plan,"coarse",dict(base_rps=.5))["tasks"]),44)
        for winner in ("1p3d","2p2d","3p1d"):
            sel=dict(base_rps=3,winner=winner,multi="2p2d" if winner=="3p1d" else None)
            sub=p3.stage_plan(plan,"fine",sel)
            self.assertEqual(len(sub["tasks"]),54 if winner=="3p1d" else 36)
            self.assertEqual({s["seed"] for s in sub["specs"].values()},{101,202,303})
            quota=c.recipe("p3",[],1,4096,"/model",config=dict(CFG,kv_gib=16,**sel))
            self.assertEqual([r["id"] for r in quota["tasks"]],["fine"])
        with self.assertRaises(ValueError):
            c.recipe("p3",[],1,4096,"/model",config=dict(CFG,kv_gib=16))

    def test_topology(self):
        good="\n".join("GPU%d "%i+" ".join("X" if i==j else "NV18" for j in range(4)) for i in range(4))
        p3.topology("GPU0 GPU1 GPU2 GPU3\n"+good)
        for v in (good.replace("NV18","SYS",1),good.splitlines()[0],""):
            with self.assertRaises(ValueError):
                p3.topology(v)

    def test_idle_p_rotation(self):
        r=Router(3,[100],16)
        for i in range(12):
            t=r.reserve(str(i),16,16,0,10)
            self.assertEqual(t.prefill,i%3)
            r.confirm_released(t)
        self.assertTrue(r.idle)

    def test_queue_window_and_missing_worker(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"samples"
            rows=[dict(worker=f"M{i}",at_ms=ms,**{audit.GAUGES[1]:int(ms>=20)})
                  for i in range(4) for ms in range(0,35,2)]
            c.write(path,"\n".join(map(json.dumps,rows)))
            self.assertEqual(p3.queue_health(path,30)["M3"],[0,1])
            c.write(path,"\n".join(map(json.dumps,[r for r in rows if r["worker"]!="M3"])))
            with self.assertRaises(ValueError):
                p3.queue_health(path,30)

    def test_bracket(self):
        row=dict(rps=1,short_slo_fraction=.95,long_slo_fraction=1,queues={"M0":[0,0]})
        bad=dict(row,rps=2,short_slo_fraction=.94)
        self.assertEqual(p3.choose_base([row,bad]),1)
        with self.assertRaises(ValueError):
            p3.choose_base([row])
        with self.assertRaises(ValueError):
            p3.choose_base([bad])
        self.assertEqual(p3.choose_base([row,dict(row,rps=2,queues={"M0":[0,1]})]),1)

    def test_preflight_fail_fast(self):
        with tempfile.TemporaryDirectory() as tmp, patch("pair_prep.capture",return_value="0,H20\n1,H20"):
            with self.assertRaisesRegex(ValueError,"4 visible"):
                p3.preflight(Path(tmp),{})

    def test_audit_per_decoder(self):
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp)
            for phase in ("before","after","result"):
                (d/phase).mkdir()
            rows=[dict(id=str(i),p=i,d=i,status="ok",prompt=512) for i in range(2)]
            c.write(d/"result/requests.jsonl","\n".join(map(json.dumps,rows)))
            c.write(d/"result/trace.json",dict(requests=rows))
            def save(i,phase,**values):
                metrics=dict.fromkeys([*audit.GAUGES,audit.BYTES,audit.FAIL,audit.EXPIRED,
                                       audit.LATE,audit.PREEMPT],0)
                metrics["process_start_time_seconds"]=1
                metrics.update(values)
                c.write(d/phase/f"worker-{i}.prom","".join(f"{k} {v}\n" for k,v in metrics.items()))
            n=512*262144
            for i in range(4):
                save(i,"before")
                save(i,"after",**{audit.BYTES:n if i>=2 else 0})
            self.assertEqual(p3.audit_trial("2p2d",d)["total_bytes"],2*n)
            save(2,"after",**{audit.BYTES:2*n})
            save(3,"after")
            with self.assertRaisesRegex(ValueError,"NIXL bytes"):
                p3.audit_trial("2p2d",d)
            for key in (audit.FAIL,audit.LATE,audit.EXPIRED,audit.GAUGES[2],"process_start_time_seconds"):
                save(2,"after",**{audit.BYTES:n})
                save(3,"after",**{audit.BYTES:n,key:2})
                with self.assertRaises(ValueError):
                    p3.audit_trial("2p2d",d)


if __name__=="__main__":
    unittest.main()

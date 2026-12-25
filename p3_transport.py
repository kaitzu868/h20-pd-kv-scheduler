"""Cross-check NVLink deltas, UCX protocols and per-decoder NIXL bytes in a P3 zip."""
import csv
import json
import re
import sys
import zipfile
from pathlib import Path
from collections import Counter

from h20 import LAYOUTS
from audit import BYTES


def counters(data):
    result = {}
    device = None
    for line in data.decode(errors="replace").splitlines():
        header=re.match(r"GPU (\d+):",line)
        if header:
            device=int(header[1])
        metric=re.search(r"Link (\d+): Data (Tx|Rx): (\d+) KiB",line)
        if metric and device is not None:
            result[device,int(metric[1]),metric[2]]=int(metric[3])
    return result


def verify(source,folder):
    records=[]
    with zipfile.ZipFile(source) as z:
        names=set(z.namelist())
        def read(name):
            return json.loads(z.read(name))
        root="runs/p3main/"
        seen={}
        for stage in ("calibrate","coarse","fine"):
            base=root+"stages/"+stage+"/"
            if base+"plan.json" not in names: continue
            for t in read(base+"plan.json")["tasks"]:
                receipt=base+"receipts/"+t["id"]+".json"
                if receipt not in names: continue
                attempt=read(receipt)["attempt"]
                home=base+"attempts/"+attempt+"/"
                layout=t["layout"]
                roles=LAYOUTS[layout]
                folder_name=home+t["id"]+"/"
                audit=read(folder_name+"audit.json")
                pre,post=[counters(z.read(folder_name+"nvlink-"+side+".txt")) for side in ("before","after")]
                valid=(len(pre)==4*18*2 and pre.keys()==post.keys() and all(post[k]>=v for k,v in pre.items()))
                delta=Counter()
                if valid:
                    for (gpu,link,way),v in pre.items():
                        delta[gpu,way]+=post[gpu,link,way]-v
                mode=[]
                recv_gaps=[]
                for gpu,role in enumerate(roles):
                    if role!="D": continue
                    path=home+layout+f"/worker-{gpu}.log"
                    if path not in seen:
                        log=z.read(path).decode(errors="replace")
                        seen[path]=bool(re.search(r"remote memory read by ucp_get.*into cuda.*from cuda[\s\S]{0,900}zero-copy\s*\| cuda_ipc/cuda",log))
                    mode.append(seen[path])
                    n=audit["workers"][gpu]["delta"][BYTES]
                    if valid: recv_gaps.append(abs(delta[gpu,"Rx"]-n/1024))
                def total(way,kind):
                    return sum(delta[i,way] for i,r in enumerate(roles) if r in kind) if valid else None
                records.append(dict(stage=stage,attempt=attempt,task=t["id"],layout=layout,
                                    bytes=audit["total_bytes"],nvlink_counters_ok=valid,
                                    p_tx_kib=total("Tx","P"),d_rx_kib=total("Rx","D"),
                                    reverse_kib=total("Tx","D"),mixed_tx_kib=total("Tx","M"),
                                    max_d_abs_gap_kib=max(recv_gaps,default=None),
                                    cuda_ipc=all(mode) if mode else None))
    pd=[r for r in records if r["layout"]!="mixed"]
    if not pd: raise ValueError("no PD receipts")
    with (folder/"transport.csv").open("w",encoding="utf-8-sig",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=records[0])
        writer.writeheader()
        writer.writerows(records)
    for kind,items in (("all",records),("PD",pd),("fine PD",[r for r in pd if r["stage"]=="fine"])):
        print(kind,len(items),"valid counters",sum(r["nvlink_counters_ok"] for r in items),
              "IPC",sum(bool(r["cuda_ipc"]) for r in items),"NIXL GiB",sum(r["bytes"] for r in items)/2**30,
              "max gap KiB",max((r["max_d_abs_gap_kib"] or 0 for r in items),default=None),
              "P Tx KiB",sum(r["p_tx_kib"] or 0 for r in items),"D Rx KiB",sum(r["d_rx_kib"] or 0 for r in items))


if __name__=="__main__":
    verify(Path(sys.argv[1]),Path(sys.argv[2]))

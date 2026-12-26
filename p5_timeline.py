"""Render GPU intervals from a verified P5 archive. Needs matplotlib and a CJK font."""
from pathlib import Path
import csv
import hashlib
import json
import re
import sqlite3
import sys
import tempfile
import zipfile

import matplotlib as mpl
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter

from p3 import require


def export(source, dest):
    with source.open("rb") as f:
        sha = hashlib.file_digest(f,"sha256").hexdigest()
    require(sha==source.with_suffix(".sha256").read_text().split()[0],"archive digest mismatch")
    with zipfile.ZipFile(source) as z, tempfile.TemporaryDirectory() as temp:
        key, = [n for n in z.namelist() if n.endswith("/profile/status.json")]
        base = key.rsplit("/",1)[0]+"/"
        read = lambda name: z.read(base+name)
        status = json.loads(read("status.json"))
        require(status["state"]=="CAPTURED" and hashlib.sha256(read("window.nsys-rep")).hexdigest()==status["sha256"],"capture")
        pids = []
        for i in range(4):
            pid, = set(map(int,re.findall(rb"EngineCore pid=(\d+)",read(f"worker-{i}.log"))))
            pids.append(pid)
        audit = json.loads(read("audit.json"))
        require(not audit["issues"],"transfer audit")
        dbpath = Path(temp)/"trace.sqlite"
        dbpath.write_bytes(read("window.sqlite"))
        db = sqlite3.connect(dbpath.as_uri()+"?mode=ro",uri=True)
        try:
            begin, end = db.execute("SELECT start,end FROM NVTX_EVENTS WHERE text='P5_WINDOW'").fetchone()
            devices = dict(db.execute("SELECT pid,gpuId FROM TARGET_INFO_CUDA_DEVICE"))
            require(len(set(devices[p] for p in pids))==4,"four processes on distinct GPUs required")
            code, = db.execute("SELECT * FROM ENUM_CUDA_MEMCPY_OPER WHERE name='CUDA_MEMCPY_KIND_PTOP'").fetchone()[:1]
            ks, transfers = [], []
            for i,pid in enumerate(pids):
                def events(table,extra):
                    return list(db.execute("SELECT start,end"+extra+" FROM CUPTI_ACTIVITY_KIND_"+table+
                                           " WHERE ((globalPid>>24)&16777215)=? ORDER BY start",(pid,)))
                ks.append(events("KERNEL",""))
                copies = [(s,e,b) for s,e,k,b in events("MEMCPY",",copyKind,bytes") if k==code]
                require(sum(b for _,_,b in copies)==audit["workers"][i]["expected_bytes"],"P2P byte mismatch")
                transfers.append(copies)
        finally:
            db.close()
    dest.mkdir(parents=True,exist_ok=True)
    with (dest/"nsys.csv").open("w",newline="",encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["role","kernels","peer_copies","peer_bytes","nixl_expected_bytes"])
        for i,role in enumerate(["P0","P1","D0","D1"]):
            w.writerow([role,len(ks[i]),len(transfers[i]),sum(x[2] for x in transfers[i]),audit["workers"][i]["expected_bytes"]])
    # A gap separates bursts for annotation only. Plot each original interval, with no artificial widening.
    bursts = []
    for i in (2,3):
        for a,b,n in transfers[i]:
            if not bursts or bursts[-1][0]!=i or a-bursts[-1][2]>10_000_000:
                bursts.append([i,a,b,0])
            bursts[-1][2]=max(b,bursts[-1][2])
            bursts[-1][3]+=n
    peak = max(bursts,key=lambda b:b[-1])
    i,lo,hi,nbytes = peak
    print("P2P bursts (milliseconds from NVTX start, MiB)",[(i,(a-begin)/1e6,(b-begin)/1e6,n/2**20) for i,a,b,n in bursts])
    mpl.rcParams.update({"font.family":"sans-serif","font.sans-serif":["Microsoft YaHei","Noto Sans CJK SC","DejaVu Sans"],
                         "axes.unicode_minus":False,"font.size":10})
    ink,muted,green,blue,orange="#102945","#49657A","#058372","#245AB9","#CC550B"
    fig=plt.figure(figsize=(13.5,7.65),facecolor="white")
    fig.text(.052,.936,"四卡推理中的 KV 传输与计算",weight="bold",fontsize=20,color=ink)
    fig.text(.052,.89,"4 × H20    /    2P2D    /    Qwen3-32B-FP8    /    Nsight Systems 独立采集，6 条请求",fontsize=11,color=muted)
    def panel(pos,items,unit,left,right,scale):
        ax=fig.add_axes(pos)
        ax.set_xlim(left,right);ax.set_ylim(-.6,len(items)-.32)
        ax.set_yticks(range(len(items)),[x[0] for x in items[::-1]])
        ax.tick_params(axis="both",length=0,pad=9,labelcolor=muted)
        ax.spines[:].set_visible(False)
        ax.grid(axis="x",color="#e2e9ef",linewidth=.7);ax.set_axisbelow(True)
        for y,(_,data,col) in enumerate(items[::-1]):
            ax.axhspan(y-.33,y+.33,color="#f2f6f9",zorder=-2)
            bars=[((a-begin)/scale,(b-a)/scale) for a,b,*_ in data if (b-begin)/scale>=left and (a-begin)/scale<=right]
            ax.broken_barh(bars,(y-.26,.52),facecolors=col,linewidths=0)
        ax.xaxis.set_major_formatter(FuncFormatter(lambda x,pos:f"{x:g} {unit}"))
        return ax
    tracks=[("P0  计算",ks[0],green),("P1  计算",ks[1],green),("D0  P2P",transfers[2],orange),
            ("D0  计算",ks[2],blue),("D1  P2P",transfers[3],orange),("D1  计算",ks[3],blue)]
    main=panel([.139,.503,.817,.327],tracks,"s",0,(end-begin)/1e9,1e9)
    main.set_xticks(range(0,12,1))
    for idx,a,b,n in bursts:
        x=(a-begin)/1e9
        main.annotate(f"{n//2**20:,} MiB",(x,3 if idx==2 else 1),xytext=(6,0),textcoords="offset points",va="center",color=orange,fontsize=9)
    fig.text(.052,.38,f"最大一段传输   /   D{i-2} 接收 {nbytes/2**30:.0f} GiB，首末事件跨度 {(hi-lo)/1e6:.2f} ms",color=ink,fontsize=13,weight="bold")
    zoom=panel([.139,.167,.817,.177],tracks[2:4]+[tracks[5]],"ms",(lo-begin)/1e6-8,(hi-begin)/1e6+8,1e6)
    fig.text(.052,.047,"横轴从 P5_WINDOW 开始计时。短事件在全景图中可能不可见。单段跨度含事件间隙，不代表有效带宽或通信隐藏率。",fontsize=10,color=muted)
    fig.savefig(dest/"nsys.png",dpi=185)
    plt.close(fig)


if __name__=="__main__":
    export(Path(sys.argv[1]),Path(sys.argv[2]))

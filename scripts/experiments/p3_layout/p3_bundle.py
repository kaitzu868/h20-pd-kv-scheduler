"""Build a shareable local P3 folder from a specific verified archive and report."""
import re
import subprocess as sp
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED, ZIP_STORED

from p3_finish import digest, need


def bundle(raw, results, report, target):
    paths={}
    for name in ["p3_review","p3_stats","p3_transport","p3_finish","p3_view","campaign",
                 "h20","funnel","workload","bench","audit","simulate","pd_router"]:
        paths[name+".py"]=Path(name+".py")
    for name in ("verified.json","aggregate.json","overview.json","paired.csv","trials.csv","transport.csv","H20.html"):
        paths["P3实测/"+name]=results/name
    paths[report.name]=report
    paths["out/"+raw.name]=raw
    paths["out/"+raw.with_suffix(".sha256").name]=raw.with_suffix(".sha256")
    with ZipFile(raw) as r:
        for name in r.namelist():
            need(not re.search(rb'(?i)(?:BEGIN [A-Z ]*PRIVATE KEY|(?:HF_TOKEN|SSH_PASSWORD|OPENAI_API_KEY|AUTODL_TOKEN)=[^\s]{8,})',
                               r.read(name)),name)
    hashes={key:digest(f) for key,f in paths.items()}
    tmp=target.with_suffix(".partial")
    with ZipFile(tmp,"w",ZIP_DEFLATED) as z:
        for key,f in paths.items():
            z.write(f,key,compress_type=ZIP_STORED if f==raw else ZIP_DEFLATED)
        z.writestr("SHA256SUMS","".join(f"{v}  {k}\n" for k,v in hashes.items()))
        z.writestr("README.md",f"""# 四张 H20 实测复核

先读 [{report.stem}]({report.name})，浏览器打开 [交互图表](P3实测/H20.html)。逐组结果、按种子配对的对照和传输审计见 P3实测 目录。out 中的原始归档含主机标识和运行日志，只供本地复核，公开分享前请脱敏。

解压后进入根目录，使用 Python 3.10 或以上运行以下命令。只用标准库，不需要 GPU 或网络。

```sh
python -X utf8 p3_finish.py out/{raw.name} replayed
```

replayed 中的 CSV、JSON 和 HTML 应与 P3实测 中的数据一致。Windows 和 Linux 的换行符可能不同。管理器时间戳为 UTC，实验报告按北京时间记录。
""")
    with ZipFile(tmp) as z, tempfile.TemporaryDirectory() as t:
        need(z.testzip() is None,"bundle CRC")
        z.extractall(t)
        for key,val in hashes.items():
            need(digest(Path(t)/key)==val,key)
        sp.run([sys.executable,"-E","-X","utf8","p3_finish.py",
                "out/"+raw.name,"replayed"],cwd=t,check=True,stdout=sp.DEVNULL)
        for p in (Path(t)/"P3实测").iterdir():
            need(p.read_bytes()==(Path(t)/"replayed"/p.name).read_bytes(),p.name)
    tmp.replace(target)
    target.with_suffix(".sha256").write_bytes((digest(target)+"  "+target.name+"\n").encode())
    print(target,target.stat().st_size,digest(target))


if __name__=="__main__":
    bundle(*map(Path,sys.argv[1:]))

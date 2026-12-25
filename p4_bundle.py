"""Local evidence kit, including byte-for-byte independent replay of P4 offline outputs."""
from pathlib import Path
import hashlib
import re
import subprocess
import sys
import tempfile
import zipfile
import campaign as c
import p4
from p3 import require


def build(source):
    target=Path("out/P4-H20-results.zip")
    results=Path("实验记录/P4实测")
    outputs=["summary.json","trials.csv","requests.csv","samples.csv","paired.csv","H20.html"]
    files=[*p4.FILES,"p3_transport.py","p4_review.py","p4_view.py","p4_view.html",
           "p4_estimate.py","受限KV开机与验收.md","实验记录/P4受限KV实测.md",
           "out/P4-sensitivity.csv","out/p4_end_guard.py"]
    paths={name:Path(name) for name in files}
    for name in outputs:
        paths[(results/name).as_posix()]=results/name
    for p in [source,source.with_suffix(".sha256")]:
        paths["out/"+p.name]=p
    with zipfile.ZipFile(source) as archive:
        original = {name:archive.read(name) for name in p4.FILES}
        for name in archive.namelist():
            require(not re.search(rb"(?i)(?:BEGIN [A-Z ]*PRIVATE KEY|(?:HF_TOKEN|SSH_PASSWORD|OPENAI_API_KEY|AUTODL_TOKEN)=[^\s]{8,})",archive.read(name)),name)
    hashes={name:c.digest(p) for name,p in paths.items()}
    hashes.update({name:hashlib.sha256(raw).hexdigest() for name,raw in original.items()})
    tmp=target.with_suffix(".partial")
    with zipfile.ZipFile(tmp,"w",zipfile.ZIP_DEFLATED) as z:
        for name,p in paths.items():
            if name in original:
                z.writestr(name,original[name])
            else:
                z.write(p,name,compress_type=zipfile.ZIP_STORED if p==source else zipfile.ZIP_DEFLATED)
        z.writestr("SHA256SUMS","".join(f"{v}  {k}\n" for k,v in hashes.items()))
        z.writestr("复核说明.md",f"""# P4 受限 KV 的独立复核

先看 [实测报告](实验记录/P4受限KV实测.md) 或打开 [图表](实验记录/P4实测/H20.html)。在解压目录用 Python 3.12 或更高版本执行以下命令，不需要显卡或网络。不要启动 GPU 脚本。

```sh
python -X utf8 p4_review.py out/{source.name} replayed
python -X utf8 p4_view.py replayed
```

核对 replayed 下的 6 份输出和 实验记录/P4实测/ 目录。原始日志含主机与设备标识，外发前请脱敏。选档 CSV 使用旧 P3 轨迹，重新生成它需另备 P3 原始归档。
""")
    with tempfile.TemporaryDirectory() as d, zipfile.ZipFile(tmp) as z:
        require(z.testzip() is None,"CRC")
        z.extractall(d)
        for name,h in hashes.items():
            require(c.digest(Path(d)/name)==h,name)
        for cmd in (["p4_review.py","out/"+source.name,"replayed"],["p4_view.py","replayed"]):
            subprocess.run([sys.executable,"-E","-X","utf8",*cmd],cwd=d,check=True)
        for name in outputs:
            require((Path(d)/"replayed"/name).read_bytes()==(results/name).read_bytes(),name)
    tmp.replace(target)
    target.with_suffix(".sha256").write_bytes((c.digest(target)+"  "+target.name+"\n").encode())
    print("Verified",len(outputs),"offline outputs",target.stat().st_size,c.digest(target))


if __name__=="__main__":
    build(Path(sys.argv[1]))

"""Assemble the P3 kit from an explicit list. Do not include instance files."""
import zipfile
import json
from pathlib import Path
import campaign as c
import p3


def build(limited=False, target_name=None, locality=False):
    base=c.BASE
    out=base/"out"
    out.mkdir(exist_ok=True)
    ref=base/"实验记录/P1实测/p1c64/smoke"
    if not ref.exists():
        ref=base/"reference"
    manifest=c.load(base/"pair_manifest.json")
    paths=[*c.SOURCES,*p3.EXTRA,"pair_probe.py","pair.sh","tests/test_phase0.py","tests/__init__.py", "tests/test_manager.py",
           "tests/test_paircheck.py","tests/test_upgrade.py","tests/test_p3.py","p3_rehearse.py","rehearse.py",
           "p3_pack.py","p3_validate.sh","四卡开机与验收.md","traces/short.json",
           "traces/long.json","traces/mixed.json"]
    if limited:
        paths += ["p4.py","p4.sh","p4_estimate.py","p4_rehearse.py","tests/test_p4.py",
                  "p4_validate.sh","受限KV开机与验收.md"]
    if locality:
        paths += ["p5.py","p5.sh","p5_profile.py","tests/test_p5.py","p5_rehearse.py",
                  "p5_validate.sh","P5开卡与验收.md"]
    wheels=sorted((base/"wheels").glob("*-none-any.whl"))
    if not wheels:
        wheels=sorted((out/"wheels").glob("*-none-any.whl"))
    if not wheels:
        raise ValueError("missing offline wheels")
    files={n:base/n for n in paths}
    for wheel in wheels:
        files["wheels/"+wheel.name]=wheel
    for n,digest in manifest["reference"].items():
        if c.digest(ref/n)!=digest:
            raise ValueError("changed P1 test fixture "+n)
        files["reference/"+n]=ref/n
    target=out/(target_name or ("H20-P4-ready.zip" if limited else "H20-P3-ready.zip"))
    tmp=target.with_suffix(".tmp")
    with zipfile.ZipFile(tmp,"w",zipfile.ZIP_DEFLATED) as z:
        for name,path in sorted(files.items()):
            z.write(path,name)
        z.writestr("SHA256SUMS","".join(f"{c.digest(path)}  {name}\n" for name,path in sorted(files.items())))
    with zipfile.ZipFile(tmp) as z:
        if z.testzip() is not None:
            raise ValueError("zip failed")
    tmp.replace(target)
    # GNU sha256sum treats a Windows CR in the file name as a literal character.
    target.with_suffix(".sha256").write_bytes(f"{c.digest(target)}  {target.name}\n".encode("ascii"))
    print(target.name,target.stat().st_size,c.digest(target))


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("--p4",action="store_true")
    parser.add_argument("--p5",action="store_true")
    args=parser.parse_args()
    if args.p5:
        build(True,"H20-P5-ready.zip",True)
    else:
        build(args.p4,"H20-P4-ready-v2.zip" if args.p4 else None)

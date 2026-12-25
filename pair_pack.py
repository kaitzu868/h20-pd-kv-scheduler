"""Build the two-GPU handoff using only approved project files and P1 receipts."""
from pathlib import Path
import json
import zipfile
from campaign import BASE, SOURCES, recipe
from pair_prep import sha


def build():
    ref = BASE/"实验记录/P1实测/p1c64/smoke"
    if not ref.exists():
        ref = BASE/"reference"
    recipe("paircheck", ["smoke"], 1, 4096, "/model", str(ref))
    files = [*SOURCES, "activate-h20.sh", "pair.sh", "pair_prep.py", "pair_probe.py", "pair_pack.py",
             "pair_manifest.json", "requirements.txt", "rehearse.py", "test_manager.py",
             "test_phase0.py", "test_upgrade.py", "test_paircheck.py"]
    if (BASE/"双卡开机与验收.md").exists():
        files.append("双卡开机与验收.md")
    wheels = sorted((BASE/"wheels").glob("*-none-any.whl"))
    if not wheels:
        raise ValueError("missing offline wheels")
    files += [p.relative_to(BASE).as_posix() for p in wheels]
    files += ["traces/" + s + ".json" for s in ("smoke","mixed","long","short")]
    out = BASE/"out"
    out.mkdir(exist_ok=True)
    dest = out/"H20-P2-ready.zip"
    with zipfile.ZipFile(dest.with_suffix(".tmp"), "w", zipfile.ZIP_DEFLATED) as z:
        for name in files:
            z.write(BASE/name, name)
        for name in json.loads((BASE/"pair_manifest.json").read_text())["reference"]:
            z.write(ref/name, "reference/" + name)
    dest.with_suffix(".tmp").replace(dest)
    print(dest.name, dest.stat().st_size, sha(dest))


if __name__ == "__main__":
    build()

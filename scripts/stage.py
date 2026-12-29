"""Create a standalone, flat working tree for the original H20 runners."""
import argparse
import hashlib
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def data_files():
    """Validate the baseline exports before they become experiment inputs."""
    for line in (ROOT / "docs/benchmarks/SHA256SUMS").read_text(encoding="utf8").splitlines():
        expected, name = line.split("  ", 1)
        source = (ROOT / name).resolve()
        if not source.is_relative_to(ROOT) or not name.startswith(("docs/benchmarks/", "scripts/traces/")):
            raise ValueError(f"Unexpected data path: {name}")
        if hashlib.sha256(source.read_bytes()).hexdigest() != expected:
            raise ValueError(f"Baseline checksum mismatch: {name}")
        yield name


def stage(target, *, wheels=False, minimal=False):
    """Keep manifests, subprocess names and source fingerprints stable. Never merge runs."""
    target = Path(target).resolve()
    files = json.loads((ROOT / "scripts/layout.json").read_text(encoding="utf8"))
    if minimal:
        files = {key: value for key, value in files.items()
                 if not key.startswith(("tests/", "output/", "实验记录/")) and not key.endswith(".md")}
    files["requirements.txt"] = "requirements.txt"
    exports = {
        "p1_calibration": "P1实测", "p3_layout": "P3实测",
        "p4_capacity": "P4实测", "p5_locality": "P5实测",
    }
    for name in data_files():
        if name.startswith("scripts/traces/"):
            files[name.removeprefix("scripts/")] = name
        elif not minimal or name.startswith("docs/benchmarks/p1_calibration/p1c64/smoke/"):
            phase, tail = name.removeprefix("docs/benchmarks/").split("/", 1)
            if phase in exports:
                files[f"实验记录/{exports[phase]}/{tail}"] = name
    if wheels:
        deps = sorted((ROOT / "wheels").glob("*-none-any.whl"))
        if not deps:
            raise FileNotFoundError("Download the offline dependencies to wheels/ first")
        files.update({f"wheels/{p.name}": f"wheels/{p.name}" for p in deps})
    if target.exists():
        raise FileExistsError(f"Choose a new directory. Refusing to overwrite {target}")
    for dest, name in files.items():
        source = (ROOT / name).resolve()
        if not source.is_relative_to(ROOT) or not source.is_file():
            raise ValueError(f"Missing or external input: {name}")
        if not (target / dest).resolve().is_relative_to(target):
            raise ValueError(f"Invalid destination: {dest}")
    target.mkdir(parents=True)
    for dest, name in files.items():
        output = target / dest
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, output)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path, help="New directory, for example build/lab")
    parser.add_argument("--wheels", action="store_true", help="Include wheels for offline packaging")
    args = parser.parse_args()
    print(stage(args.target, wheels=args.wheels))

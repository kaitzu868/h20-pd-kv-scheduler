"""Build a local-only Linux handoff and verify it without system site packages."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

from h20 import LAYOUTS
from simulate import simulate
from workload import make_trace, validate


def save(folder, name, data):
    (folder / name).write_text(json.dumps(data, indent=2), encoding="utf8")


def main():
    os.chdir(Path(__file__).resolve().parent)
    out = Path("out")
    out.mkdir(exist_ok=True)
    traces = Path("traces")
    traces.mkdir(exist_ok=True)
    for name, settings in {
        "smoke": dict(seconds=5, rate=1, burst=False),
        "mixed": dict(seconds=60, rate=2),
        "short": dict(seconds=16, rate=2, mix="short", burst=False),
        "long": dict(seconds=32, rate=.5, mix="long", burst=False),
    }.items():
        trace = make_trace(**settings)
        validate(trace)
        save(traces, name + ".json", trace)
    report = {}
    for name, rate, faults in [("clean", 2, False), ("faults", 2, True), ("stress", 100, True)]:
        stats, events = simulate(make_trace(rate=rate), faults=faults)
        report[name] = stats
        with (out / (name + ".jsonl")).open("w", encoding="utf8") as f:
            for event in events:
                print(json.dumps(event), file=f)
    save(out, "simulation.json", report)
    packed = out / "H20-phase0-v2.zip"
    wheels = out / "wheels"
    if not wheels.exists():
        wheels = Path("wheels")
    dependencies = sorted(wheels.glob("*-none-any.whl"))
    if not dependencies:
        raise SystemExit("Missing local offline wheelhouse")
    files = ["manage.py", "campaign.py", "tests/__init__.py", "tests/test_manager.py", "运行与恢复.md", "activate-h20.sh",
             "sampling.py", "funnel.py", "report.py", "rehearse.py", "tests/test_upgrade.py",
             "pd_router.py", "replay.py", "workload.py", "simulate.py", "audit.py",
             "bench.py", "h20.py", "tests/test_phase0.py", "prepare.py", "requirements.txt",
             "四卡推理项目建议.md", "H20单卡验收.md"]
    files += [name for name in ("README.md", "README.en.md", "docs/reproduce.md") if Path(name).is_file()]
    if Path("实验记录/README.md").exists():
        files.append("实验记录/README.md")
    files += [str(p) for p in (Path("实验记录/八种布局与并行策略.md"),
                               Path("output/pdf/四卡H20推理系统技术方案-v2.pdf"),
                               Path("output/documents/四卡H20推理系统技术方案-v2.docx"))
              if p.is_file()]
    with zipfile.ZipFile(out / "pending.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for file in files:
            z.write(file)
        for name in ["smoke", "mixed", "short", "long"]:
            z.write(traces / (name + ".json"))
        for name in ["p1mix1", "p1mix2", "p1mix4", "p1mix6", "p1fan96", "p1fan128"]:
            path = traces / (name + ".json")
            validate(json.loads(path.read_text(encoding="utf8")))
            z.write(path)
        z.write(out / "simulation.json", "simulation.json")
        for p in dependencies:
            z.write(p, "wheels/" + p.name)
    with tempfile.TemporaryDirectory() as tmp:
        with zipfile.ZipFile(out / "pending.zip") as z:
            z.extractall(tmp)
        with (out / "verification.txt").open("w", encoding="utf8") as log:
            def check(*args):
                print("python", *args, file=log, flush=True)
                subprocess.run([sys.executable, *args], cwd=tmp, check=True, timeout=90,
                               env={**os.environ, "PYTHONPATH": str(Path(tmp) / "deps"),
                                    "PYTHONUTF8": "1", "PIP_DISABLE_PIP_VERSION_CHECK": "1"},
                               stdout=log, stderr=subprocess.STDOUT)
            check("-m", "pip", "install", "--no-index", "--find-links", "wheels",
                  "--target", "deps", "--ignore-installed", "-r", "requirements.txt")
            check("-S", "-m", "unittest", "-v")
            check("-S", "rehearse.py", "mock-1p2d")
            check("-S", "funnel.py", "coarse", "--base-rps", "2")
            check("-S", "funnel.py", "fine", "--base-rps", "2", "--winner", "2p2d", "--c2")
            check("-S", "funnel.py", "fine", "--base-rps", "2", "--winner", "3p1d",
                  "--multi", "1p3d", "--c2", "--kv-gib", "16")
            check("-S", "bench.py", "simulate", "traces/mixed.json", "trial")
            for layout in LAYOUTS:
                check("-S", "h20.py", "plan", layout)
    (out / "pending.zip").replace(packed)
    print("Offline package passed:", packed, packed.stat().st_size, "bytes")


if __name__ == "__main__":
    main()

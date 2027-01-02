"""Versioned workload contract. All variants share one checkpoint and SLO policy."""

import csv
import hashlib
import json
import math
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CORE = ROOT / "pd_scheduler"
PAIR = ROOT / "scripts/experiments/p2_correctness"
sys.path[:0] = [str(CORE), str(CORE / "runtime"), str(PAIR)]
import h20
import pair_prep
import workload

MODEL = Path(os.environ.get("MODEL", "/root/autodl-tmp/models/Qwen3-32B-FP8")).resolve()
SUITES = {
    "probe": ["2p2d", "tp2-pd", "tp2-mixed"],
    "sweep": ["mixed", "3p1d", "1p3d"],
    "tp": ["3p1d", "tp2-mixed", "tp2-pd"],
}
SHAPES = {"input": (8192, 128, "long"), "output": (512, 2048, "short")}
SLO = {"short": [1000, 80], "long": [4000, 80]}
SEEDS = [101, 202, 303]
RATES = {
    "input": [0.25, 0.5, 1, 2, 4, 8],
    "output": [0.5, 1, 2, 4, 8, 16],
    "mixed": [1.6, 2.4, 3.2, 4.8, 6.4, 9.6],
}


def read(p):
    return json.loads(Path(p).read_text(encoding="utf8"))


def save(p, value):
    p = Path(p)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(
        json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n",
        encoding="utf8",
    )
    tmp.replace(p)


def sha(path):
    return pair_prep.sha(Path(path))


def fingerprint(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def check_id(name):
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,47}", name):
        raise ValueError("invalid run id")
    return name


def config(layout, i, help_text=None, cache="default", nccl=False):
    env, cmd = h20.worker(layout, i, MODEL, help_text, batch=4096, seqs=64, kv_gib=0)
    cmd[cmd.index("--served-model-name") + 1] = "qwen32-fp8"
    env.update(
        VLLM_DISABLED_KERNELS=pair_prep.DISABLED,
        VLLM_BATCH_INVARIANT="0",
        NCCL_DEBUG="INFO",
        NCCL_DEBUG_SUBSYS="INIT,GRAPH",
        VLLM_LOGGING_LEVEL="INFO",
    )
    if "--kv-transfer-config" in cmd:
        pair_prep.configure(env, cmd)
    if cache in ("blhnc", "blhnc_row"):
        env["VLLM_KV_CACHE_LAYOUT"] = "BLHNC"
        if cache == "blhnc_row":
            env["H20_WHOLE_ROW_GQA"] = "1"
    elif cache != "default":
        raise ValueError(cache)
    if nccl and layout.startswith("tp2"):
        if help_text is not None and "--disable-custom-all-reduce" not in help_text:
            raise ValueError("missing forced NCCL switch")
        cmd.append("--disable-custom-all-reduce")
    return env, cmd


def trace(shape, rate, seconds, seed):
    if not (0 < rate <= 32 and 0 < seconds <= 240 and rate * seconds <= 2000):
        raise ValueError("unbounded trace")
    t = workload.make_trace(seconds, rate, seed, burst=False)
    if shape in SHAPES:
        for row in t["requests"]:
            row["prompt"], row["output"], row["kind"] = SHAPES[shape]
        t["mix"] = shape
    elif shape != "mixed":
        raise ValueError(shape)
    workload.validate(t)
    return t


def job(shape, rate, seconds, seed=42, tag="point"):
    return {"tag": tag, "shape": shape, "rate": rate, "seconds": seconds, "seed": seed}


def build(suite, cache="default", profile=False, hook=False, confirm=None):
    if cache not in ("default", "blhnc", "blhnc_row"):
        raise ValueError(cache)
    if (profile or hook or cache == "blhnc") and suite != "probe":
        raise ValueError("capture/overlay/diagnostic blhnc layout only in isolated probes")
    groups = {}
    for layout in SUITES[suite]:
        if suite == "probe":
            # Same 8K target before and after churn. Do not assume this causes fragmentation.
            points = [
                job("input", 0.5, 4, 1515, "clean"),
                job("mixed", 2, 20, 1516, "churn"),
                job("input", 0.5, 4, 1515, "reused"),
                job("mixed", 2, 12, 1517, "concurrent"),
            ]
        else:
            shapes = ["input", "output"] if suite == "sweep" else ["mixed"]
            points = []
            for shape in shapes:
                if confirm is not None:
                    rates = confirm[shape]
                    if (
                        not isinstance(rates, list)
                        or not 1 <= len(rates) <= 3
                        or len(set(rates)) != len(rates)
                    ):
                        raise ValueError("one to three confirmation rates per shape")
                    for r in rates:
                        if (
                            type(r) not in (int, float)
                            or not math.isfinite(r)
                            or not 0 < r <= 16
                        ):
                            raise ValueError("bad rate")
                        points.extend(job(shape, r, 120, s, "confirm") for s in SEEDS)
                else:
                    points.extend(job(shape, r, 60) for r in RATES[shape])
        groups[layout] = points
    return {
        "suite": suite,
        "cache": cache,
        "profile": profile,
        "hook": hook,
        "groups": groups,
        "model": str(MODEL),
        "slo": SLO,
        "precision": "fp8",
        "seqs": 64,
        "batch": 4096,
    }


def crossing(points):
    """Only bracket a pass-rate crossing. Never label a highest sampled pass as the ceiling."""
    clean = sorted((r["rate"], r["fraction"]) for r in points if r["valid"])
    for i, (rate, score) in enumerate(clean):
        if score < 0.95:
            if any(v >= 0.95 for _, v in clean[i + 1 :]):
                return {"state": "nonmonotone"}
            if not i:
                return {"state": "below_floor", "fail": rate}
            return {"state": "bracket", "passed": clean[i - 1][0], "fail": rate}
    return (
        {"state": "lower_bound", "passed": clean[-1][0]}
        if clean
        else {"state": "invalid"}
    )


def csv_rows(path, records):
    if records:
        with path.open("w", encoding="utf8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(records[0]))
            writer.writeheader()
            writer.writerows(records)

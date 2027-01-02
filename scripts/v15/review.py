"""Offline charts and deterministic greedy-token checks on extracted v1.5 bundles."""

import argparse
import csv
from collections import defaultdict
from pathlib import Path
from statistics import median

from design import fingerprint, read, save

# isort: split
from bench import compare


def load(root):
    if read(root / "status.json")["status"] != "complete":
        raise ValueError("incomplete batch")
    plan = read(root / "plan.json")
    report = read(root / "report.json")
    if report["signature"] != fingerprint(plan):
        raise ValueError("batch mismatch")
    with (root / "points.csv").open(encoding="utf8") as f:
        rows = list(csv.DictReader(f))
    if len(rows) != report["points"] or any(r["valid"] != "True" for r in rows):
        raise ValueError("invalid points")
    return plan, rows


def diff(a, b, layout):
    plans = [load(x)[0] for x in (a, b)]
    if any(p["suite"] != "probe" for p in plans) or any(
        plans[0][k] != plans[1][k]
        for k in (
            "code",
            "model",
            "slo",
            "precision",
            "seqs",
            "batch",
            "nccl",
            "hook",
            "profile",
        )
    ):
        raise ValueError("need matched diagnostic pairs")
    if plans[0]["groups"][layout] != plans[1]["groups"][layout]:
        raise ValueError("unmatched jobs")
    dirs = [x / read(x / "receipts" / (layout + ".json"))["path"] for x in (a, b)]
    stats = []
    for i, j in enumerate(plans[0]["groups"][layout]):
        sub = f"{layout}-{i:03d}"
        left, right = [x / sub for x in dirs]
        accuracy = compare(left / "result", right / "result")
        timings = [read(x / "point.json") for x in (left, right)]
        stats.append(
            {
                "stage": j["tag"],
                "tokens_check": accuracy,
                "ttft_p99_ms": [t["ttft_p99_ms"] for t in timings],
                "kv_bytes": [t["expected_bytes"] for t in timings],
            }
        )
    return {
        "layout": layout,
        "cache": [p["cache"] for p in plans],
        "diagnostic_only": True,
        "points": stats,
    }


def chart(root, out):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plan, rows = load(root)
    if plan["suite"] == "probe":
        raise ValueError("probe results are diagnostic only")
    shapes = sorted({r["shape"] for r in rows})
    fig, axes = plt.subplots(
        len(shapes), 3, squeeze=False, figsize=(14, 3.7 * len(shapes) + 1)
    )
    for line, shape in zip(axes, shapes):
        for ax, (metric, label) in zip(
            line,
            [
                ("goodput", "Goodput (req/s)"),
                ("fraction", "SLO pass rate"),
                ("ttft_p99_ms", "P99 time to first token (ms)"),
            ],
        ):
            for i, layout in enumerate(plan["groups"]):
                groups = defaultdict(list)
                for r in rows:
                    if r["shape"] == shape and r["layout"] == layout:
                        groups[float(r["rate"])].append(float(r[metric]))
                xs = sorted(groups)
                ys = [median(groups[x]) for x in xs]
                color = (
                    "#244f85",
                    "#007e74",
                    "#cb572d",
                    "#875488",
                    "#3491be",
                    "#596363",
                )[i]
                ax.plot(xs, ys, "o-", color=color, label=layout)
                ax.vlines(
                    xs,
                    [min(groups[x]) for x in xs],
                    [max(groups[x]) for x in xs],
                    color=color,
                )
            if metric == "fraction":
                ax.axhline(0.95, linestyle=":", color="gray")
                ax.set_ylim(-0.02, 1.05)
            ax.set_title(shape + "  |  " + label, loc="left", fontsize=11)
            ax.set_xlabel("Offered requests/s")
            ax.grid(alpha=0.2)
            ax.spines[["top", "right"]].set_visible(False)
    fig.suptitle(
        "SIMULATION ONLY   /   NO GPU DATA"
        if plan["mock"]
        else "Qwen3-32B-FP8   |   Four H20 GPUs   |   " + plan["suite"],
        fontweight="bold",
    )
    fig.legend(
        *axes[0, 0].get_legend_handles_labels(),
        loc="lower center",
        ncol=6,
        frameon=False,
    )
    fig.tight_layout(rect=[0, 0.06, 1, 0.98])
    fig.savefig(out, dpi=160)
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--other", type=Path)
    parser.add_argument("--layout", default="2p2d")
    a = parser.parse_args()
    if a.other:
        result = diff(a.root, a.other, a.layout)
        save(a.output, result)
        if any(r["tokens_check"]["mismatches"] for r in result["points"]):
            raise SystemExit("token differences require review")
    else:
        chart(a.root, a.output)

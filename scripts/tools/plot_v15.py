"""Generate bilingual v1.5 figures from docs/benchmarks/v15_optimization CSVs."""

import argparse
import csv
from collections import defaultdict
from pathlib import Path

import matplotlib as mpl

mpl.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "docs/benchmarks/v15_optimization"
OUT = ROOT / "docs/charts"

NAVY, GRAY, GRID = "#1c376e", "#50637e", "#dce4ee"
BLUE, GREEN, AMBER, RED, PURPLE = "#2e6eb3", "#139773", "#dc7900", "#bd392c", "#7c4d99"

LANG = "zh"


def tr(en: str, zh: str) -> str:
    return zh if LANG == "zh" else en


def load_csv(name: str) -> list[dict]:
    with (DATA / name).open(encoding="utf8", newline="") as f:
        return list(csv.DictReader(f))


def setup_style() -> None:
    fonts = ["Microsoft YaHei", "SimHei", "DejaVu Sans"] if LANG == "zh" else ["DejaVu Sans"]
    mpl.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": fonts,
            "axes.unicode_minus": False,
            "font.size": 11.5,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.edgecolor": "#96a8bd",
            "axes.labelcolor": NAVY,
            "axes.labelweight": "bold",
            "axes.labelpad": 8,
            "xtick.color": "#203349",
            "ytick.color": "#203349",
            "axes.axisbelow": True,
            "legend.frameon": False,
            "text.color": NAVY,
            "axes.titleweight": "bold",
        }
    )


def new_pair(left: str, right: str, subtitle: str):
    fig, axes = plt.subplots(1, 2, figsize=(14.4, 6.0))
    fig.subplots_adjust(left=0.072, right=0.982, top=0.76, bottom=0.185, wspace=0.25)
    for ax, title in zip(axes, (left, right)):
        ax.set_title(title, fontsize=14, pad=42, color=NAVY)
        ax.tick_params(length=0, pad=7)
    fig.text(0.5, 0.032, subtitle, fontsize=10.8, ha="center", color=GRAY)
    return fig, axes[0], axes[1]


def save_fig(fig, stem: str) -> None:
    suffix = ".en.png" if LANG == "en" else ".png"
    fig.savefig(OUT / (stem + suffix), dpi=200, facecolor="white")
    plt.close(fig)


def plot_whole_row_gqa() -> None:
    descs = [r for r in load_csv("descriptors.csv") if int(r["bytes"]) >= 1024**3]
    timelines = load_csv("timelines.csv")

    # Panel A: Max synchronous post_ms on 8K (2 GiB) requests across clean, reused, churn
    stages = ["clean", "reused", "churn"]
    stage_labels = [
        tr("Clean\n(before churn)", "clean\n(扰动前)"),
        tr("Reused\n(after 20s churn)", "reused\n(扰动后同请求)"),
        tr("Churn\n(mixed load)", "churn\n(高碎片混跑)"),
    ]
    runs = [
        ("base01", tr("Default LBHNC", "默认 LBHNC"), BLUE),
        ("pack01", tr("Unpatched BLHNC", "原版 BLHNC"), RED),
        ("row02", tr("Patched blhnc_row", "补丁 blhnc_row"), GREEN),
    ]

    fig, a, b = new_pair(
        tr("A.  Sync post_xfer blocking on 2P2D (8K, 2 GiB)", "A.  2P2D 同步提交 post 阻塞耗时（8K，2 GiB）"),
        tr("B.  Nsight GPU P2P transfer span (un-instrumented)", "B.  无插桩 Nsight GPU 跨卡拷贝总跨度"),
        tr(
            "4x H20 NV18 · Qwen3-32B-FP8 · vLLM 0.35.0 + NIXL 1.6.0. Labels show max post time (ms) and max NIXL descriptors.",
            "4×H20 NV18 · Qwen3-32B-FP8 · vLLM 0.35.0 + NIXL 1.6.0。标注为最大同步 post 耗时及 NIXL 描述符数。",
        ),
    )

    x = np.arange(len(stages))
    w = 0.25
    for idx, (run_id, label, color) in enumerate(runs):
        vals = []
        dmax = []
        for st in stages:
            sub = [r for r in descs if r["run_id"] == run_id and r["stage"] == st]
            vals.append(max(float(r["post_ms"]) for r in sub))
            dmax.append(max(int(r["reported_descs"]) for r in sub))
        bars = a.bar(x + (idx - 1) * w, vals, width=w * 0.9, color=color, label=label)
        for bar, v, dm in zip(bars, vals, dmax):
            txt = f"{v:.1f}ms\n({dm:,})" if v >= 10 else f"{v:.2f}ms\n({dm:,})"
            a.text(
                bar.get_x() + bar.get_width() / 2,
                v * 1.18,
                txt,
                ha="center",
                va="bottom",
                fontsize=8.3,
                color=color,
                weight="bold",
            )
    a.set_yscale("log")
    a.set_ylim(0.04, 1800)
    a.set_xticks(x)
    a.set_xticklabels(stage_labels)
    a.set_ylabel(tr("Max post_xfer latency (ms, log)", "最大同步 post 耗时（ms，对数轴）"))
    a.grid(axis="y", linestyle="--", color=GRID, linewidth=0.9)
    a.legend(loc="upper center", bbox_to_anchor=(0.5, 1.13), ncol=3, fontsize=9.8)

    # Panel B: Un-instrumented Nsight max segment elapsed_ms before vs after
    cases = [
        ("2p2d", "clean", "time01", "rowtime01", tr("2P2D\nclean", "2P2D\nclean")),
        ("2p2d", "reused", "time01", "rowtime01", tr("2P2D\nreused", "2P2D\nreused")),
        ("tp2-pd", "clean", "tpdiag01", "rowtime01", tr("TP2-PD\nclean", "TP2-PD\nclean")),
        ("tp2-pd", "reused", "tpdiag01", "rowtime01", tr("TP2-PD\nreused", "TP2-PD\nreused")),
        ("tp2-pd", "churn", "tpdiag01", "rowtime01", tr("TP2-PD\nchurn", "TP2-PD\nchurn")),
    ]

    def max_elapsed(run_id: str, layout: str, stage: str) -> float:
        sub = [
            float(r["max_seg_elapsed_ms"])
            for r in timelines
            if r["run_id"] == run_id and r["layout"] == layout and r["stage"] == stage and float(r["peer_ms"]) > 0
        ]
        return max(sub)

    xb = np.arange(len(cases))
    wb = 0.34
    before = [max_elapsed(r_old, lay, st) for lay, st, r_old, _, _ in cases]
    after = [max_elapsed(r_new, lay, st) for lay, st, _, r_new, _ in cases]
    b1 = b.bar(xb - wb / 2, before, width=wb * 0.9, color=BLUE, label=tr("Default LBHNC (before)", "优化前（默认 LBHNC）"))
    b2 = b.bar(xb + wb / 2, after, width=wb * 0.9, color=GREEN, label=tr("Patched blhnc_row (after)", "优化后（补丁 blhnc_row）"))
    for bar, v in zip(b1, before):
        b.text(bar.get_x() + bar.get_width() / 2, v + 5, f"{v:.1f}", ha="center", va="bottom", fontsize=8.8, color=BLUE, weight="bold")
    for bar, v, vo in zip(b2, after, before):
        spd = vo / v
        lbl = f"{v:.1f}\n({spd:.0f}x)" if spd >= 5 else f"{v:.1f}"
        b.text(bar.get_x() + bar.get_width() / 2, v + 5, lbl, ha="center", va="bottom", fontsize=8.8, color=GREEN, weight="bold")
    b.set_ylim(0, 385)
    b.set_xticks(xb)
    b.set_xticklabels([c[4] for c in cases])
    b.set_ylabel(tr("Worst-rank 8K transfer span (ms)", "最慢卡 8K 传输段总跨度（ms）"))
    b.grid(axis="y", linestyle="--", color=GRID, linewidth=0.9)
    b.legend(loc="upper center", bbox_to_anchor=(0.5, 1.13), ncol=2, fontsize=9.8)

    save_fig(fig, "v15_whole_row_gqa")


def plot_tp2_comparison() -> None:
    rows = load_csv("tp_sweep.csv")
    series = [
        ("mix01", "3p1d", tr("3P1D (TP1)", "3P1D（TP1）"), GREEN, "o-"),
        ("mix01", "tp2-mixed", tr("2×TP2 Colocated", "2×TP2 混布"), BLUE, "s-"),
        ("mix01", "tp2-pd", tr("1P1D TP2 (default)", "1P1D TP2（默认）"), AMBER, "^--"),
        ("mixrow01", "tp2-pd", tr("1P1D TP2 (blhnc_row)", "1P1D TP2（补丁）"), RED, "D-"),
    ]

    fig, a, b = new_pair(
        tr("A.  Mixed-workload Goodput (60s sweep)", "A.  长短混合流量达标吞吐（60 秒扫点）"),
        tr("B.  Long TTFT P99 & TPOT P99 at 1.6 / 2.4 req/s", "B.  1.6 与 2.4 req/s 下的 8K 首字与逐 token 延迟"),
        tr(
            "4x H20 · Qwen3-32B-FP8 · 4 short (512→256) : 1 long (8192→128), normal 0.90 VRAM. Dashed gray line = offered rate.",
            "4×H20 · Qwen3-32B-FP8 · 4 短（512→256）比 1 长（8,192→128），正常显存 0.90。灰虚线为发流速率参考。",
        ),
    )

    a.plot([1.4, 4.8], [1.4, 4.8], linestyle=":", color="#9aa8ba", linewidth=1.2)
    for run_id, lay, label, color, fmt in series:
        sub = sorted(
            [r for r in rows if r["run_id"] == run_id and r["layout"] == lay],
            key=lambda r: float(r["rate"]),
        )
        xs = [float(r["rate"]) for r in sub]
        ys = [float(r["goodput"]) for r in sub]
        a.plot(xs, ys, fmt, color=color, linewidth=2.2, markersize=6.5, label=label)
        for x0, y0, r in zip(xs, ys, sub):
            if (lay == "3p1d" and x0 in (3.2, 4.8)) or (lay == "tp2-mixed" and x0 in (2.4, 3.2)):
                dy = -16 if (lay == "tp2-mixed" and x0 == 2.4) else (-15 if (lay == "tp2-mixed" and x0 == 3.2) else 9)
                a.annotate(
                    f"{y0:.2f}",
                    (x0, y0),
                    textcoords="offset points",
                    xytext=(0, dy),
                    ha="center",
                    fontsize=8.8,
                    color=color,
                    weight="bold",
                )
    a.set_xlim(1.3, 6.8)
    a.set_ylim(0, 3.75)
    a.set_xlabel(tr("Offered arrival rate (req/s)", "计划到达率（req/s）"))
    a.set_ylabel(tr("Goodput (req/s)", "达标吞吐 Goodput（req/s）"))
    a.grid(True, linestyle="--", color=GRID, linewidth=0.9)
    a.legend(loc="upper right", fontsize=9.3)

    # Panel B: grouped bars of Long TTFT P99 at 1.6 and 2.4 req/s + TPOT annotations
    rates_b = [1.6, 2.4]
    xb = np.arange(len(rates_b))
    w = 0.19
    for idx, (run_id, lay, label, color, _) in enumerate(series):
        ttfts = []
        tpots = []
        for rt in rates_b:
            r = next(
                x for x in rows if x["run_id"] == run_id and x["layout"] == lay and abs(float(x["rate"]) - rt) < 1e-6
            )
            ttfts.append(float(r["long_ttft_p99"]))
            tpots.append(float(r["tpot_p99_ms"]))
        bars = b.bar(xb + (idx - 1.5) * w, ttfts, width=w * 0.9, color=color, label=label)
        for bar, tf, tp in zip(bars, ttfts, tpots):
            b.text(
                bar.get_x() + bar.get_width() / 2,
                tf + 45,
                f"{tf:.0f}\n({tp:.1f}ms)",
                ha="center",
                va="bottom",
                fontsize=7.9,
                color=color,
                weight="bold",
            )
    b.set_ylim(0, 3550)
    b.set_xticks(xb)
    b.set_xticklabels(["1.6 req/s", "2.4 req/s"])
    b.set_ylabel(tr("Long-request TTFT P99 (ms)", "8K 长请求 TTFT P99（ms）"))
    b.set_xlabel(tr("Offered rate (parentheses = TPOT P99)", "到达率（括号内为 TPOT P99）"))
    b.grid(axis="y", linestyle="--", color=GRID, linewidth=0.9)
    b.legend(loc="upper center", bbox_to_anchor=(0.5, 1.155), ncol=2, fontsize=9.0)

    save_fig(fig, "v15_tp2_comparison")


def plot_saturation_sweep() -> None:
    rows = load_csv("saturation_sweep.csv")
    layouts = [
        ("mixed", tr("4×TP1 Colocated", "四副本混布"), BLUE, "o-"),
        ("3p1d", "3P1D", GREEN, "s-"),
        ("1p3d", "1P3D", AMBER, "^-"),
    ]

    fig, a, b = new_pair(
        tr("A.  Prefill-heavy (8,192 → 128) Goodput", "A.  偏预填充负载（8,192 → 128）饱和曲线"),
        tr("B.  Decode-heavy (512 → 2,048) Goodput", "B.  偏解码负载（512 → 2,048）饱和曲线"),
        tr(
            "4x H20 · Qwen3-32B-FP8 · Normal 0.90 VRAM, max_num_seqs=64/worker. Mirror inversion across prefill- vs decode-heavy loads.",
            "4×H20 · Qwen3-32B-FP8 · 正常显存 0.90，单卡最大并发 64。偏预填充与偏解码呈现清晰镜像反转。",
        ),
    )

    for ax, shape, xlim, ylim in (
        (a, "input", (0.15, 2.15), (-0.05, 1.25)),
        (b, "output", (0.35, 4.25), (0, 4.65)),
    ):
        for lay, label, color, fmt in layouts:
            sub = sorted(
                [r for r in rows if r["layout"] == lay and r["shape"] == shape],
                key=lambda r: float(r["rate"]),
            )
            xs = [float(r["rate"]) for r in sub]
            ys = [float(r["goodput"]) for r in sub]
            ax.plot(xs, ys, fmt, color=color, linewidth=2.3, markersize=6.8, label=label)
        ax.set_xlim(*xlim)
        ax.set_ylim(*ylim)
        ax.set_xlabel(tr("Offered arrival rate (req/s)", "计划到达率（req/s）"))
        ax.set_ylabel(tr("Goodput (req/s)", "达标吞吐 Goodput（req/s）"))
        ax.grid(True, linestyle="--", color=GRID, linewidth=0.9)
        ax.legend(loc="upper left", fontsize=9.8)

    # Key annotations on Panel A
    a.annotate(
        tr("mixed @1.5: TPOT 478 ms\nKV 89.4% (97.7% @2.0)", "混布 1.5 档：TPOT 478 ms\nKV 89.4%（2.0 档 97.7%）"),
        xy=(1.5, 0.133),
        xytext=(0.56, 0.34),
        arrowprops={"arrowstyle": "->", "color": BLUE, "lw": 1.2},
        fontsize=8.6,
        color=BLUE,
        weight="bold",
        bbox={"boxstyle": "round,pad=0.3", "facecolor": "white", "edgecolor": BLUE, "lw": 1.0},
    )
    a.annotate(
        tr("3P1D @1.5: P compute wall\n(D TPOT 34.8 ms, KV 23%)", "3P1D 1.5 档：纯撞 P 算力墙\n（D TPOT 34.8 ms，KV 23%）"),
        xy=(1.5, 0.15),
        xytext=(1.25, 0.88),
        arrowprops={"arrowstyle": "->", "color": GREEN, "lw": 1.2},
        fontsize=8.6,
        color=GREEN,
        weight="bold",
        bbox={"boxstyle": "round,pad=0.3", "facecolor": "white", "edgecolor": GREEN, "lw": 1.0},
    )

    # Key annotations on Panel B
    b.annotate(
        tr("3P1D cap: 64 seqs = 1.07 req/s\n(1 D card, KV 70.5%)", "3P1D 天花板：64 并发 = 1.07 req/s\n（单 D 卡，KV 70.5%）"),
        xy=(2.0, 1.067),
        xytext=(2.15, 0.46),
        arrowprops={"arrowstyle": "->", "color": GREEN, "lw": 1.2},
        fontsize=8.6,
        color=GREEN,
        weight="bold",
        bbox={"boxstyle": "round,pad=0.3", "facecolor": "white", "edgecolor": GREEN, "lw": 1.0},
    )
    b.annotate(
        tr("1P3D cap: 192 seqs (64×3)\n= 3.20 req/s", "1P3D 天花板：192 并发（64×3）\n= 3.20 req/s"),
        xy=(4.0, 3.20),
        xytext=(2.32, 2.08),
        arrowprops={"arrowstyle": "->", "color": AMBER, "lw": 1.2},
        fontsize=8.6,
        color=AMBER,
        weight="bold",
        bbox={"boxstyle": "round,pad=0.3", "facecolor": "white", "edgecolor": AMBER, "lw": 1.0},
    )
    b.annotate(
        tr("mixed @4.0: 240/240 (100%)\nTPOT 36.9 ms, KV 44.9%", "混布 4.0 档：240/240（100%）\nTPOT 36.9 ms，KV 44.9%"),
        xy=(4.0, 4.0),
        xytext=(1.75, 4.08),
        arrowprops={"arrowstyle": "->", "color": BLUE, "lw": 1.2},
        fontsize=8.6,
        color=BLUE,
        weight="bold",
        bbox={"boxstyle": "round,pad=0.3", "facecolor": "white", "edgecolor": BLUE, "lw": 1.0},
    )

    save_fig(fig, "v15_saturation_sweep")


def main() -> None:
    global LANG
    parser = argparse.ArgumentParser()
    parser.add_argument("--lang", choices=["zh", "en", "both"], default="both")
    args = parser.parse_args()
    langs = ["zh", "en"] if args.lang == "both" else [args.lang]
    for lang in langs:
        LANG = lang
        setup_style()
        plot_whole_row_gqa()
        plot_tp2_comparison()
        plot_saturation_sweep()
    print("Generated v1.5 charts for:", langs)


if __name__ == "__main__":
    main()

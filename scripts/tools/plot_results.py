"""Rebuild the three bilingual comparisons from the published measurements."""

import argparse
import json
from statistics import median

import matplotlib as mpl

mpl.use("Agg")
import matplotlib.pyplot as plt
from check_results import ROOT, rows
from matplotlib.ticker import StrMethodFormatter

OUT = ROOT / "docs/charts"
DATA = ROOT / "docs/benchmarks"
NAVY, GRAY, GRID = "#1c376e", "#50637e", "#dce4ee"
BLUE, GREEN, AMBER, RED = "#2e6eb3", "#139773", "#dc7900", "#bd392c"
mpl.rcParams.update(
    {
        "font.family": "DejaVu Sans",
        "font.size": 12,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.edgecolor": "#96a8bd",
        "axes.labelcolor": NAVY,
        "axes.labelweight": "bold",
        "axes.labelpad": 9,
        "xtick.color": "#203349",
        "ytick.color": "#203349",
        "axes.axisbelow": True,
        "legend.frameon": False,
        "text.color": NAVY,
        "axes.titleweight": "bold",
    }
)


def tr(en, zh):
    return zh if LANG == "zh" else en


def page(left, right, subtitle):
    fig, axes = plt.subplots(1, 2, figsize=(14, 5.9))
    fig.subplots_adjust(left=0.072, right=0.982, top=0.773, bottom=0.195, wspace=0.245)
    for a, title in zip(axes, [left, right]):
        a.set_title(title, fontsize=15, pad=45, color=NAVY)
        a.tick_params(length=0, pad=7)
    fig.text(0.5, 0.034, subtitle, fontsize=11.5, ha="center", color=GRAY)
    return fig, *axes


def save(fig, name):
    fig.savefig(OUT / (name + (".en" if LANG == "en" else "") + ".png"), dpi=200, facecolor="white")
    plt.close(fig)


def grid(a, axis):
    a.grid(axis=axis, linestyle="--", color=GRID, linewidth=0.9)


def note(a, x, y, label, c):
    a.text(
        x,
        y,
        label,
        ha="center",
        va="center",
        fontsize=11.6,
        weight="bold",
        color=c,
        bbox={"boxstyle": "round,pad=.36", "facecolor": "white", "edgecolor": c, "lw": 1.25},
    )


def layouts():
    r = [t for t in rows(3) if t["policy"] == "shortest"]
    fine = {(t["layout"], t["burst"] == "True", t["seed"]): t for t in r if t["stage"] == "fine"}
    coarse = {(t["layout"], float(t["base_rate"])): t for t in r if t["stage"] == "coarse"}
    seeds = sorted({k[2] for k in fine})
    rates = sorted({k[1] for k in coarse})
    assert len(seeds) == 3 and len(fine) == 18 and len(coarse) == 16
    assert {t["seed"] for t in coarse.values()} == {"42"}
    miss = json.loads((DATA / "p3_layout" / "overview.json").read_text(encoding="utf-8-sig"))["shortest"][
        "2p2d_burst"
    ]
    assert miss["ttft_miss"] == sum(int(fine["2p2d", True, s]["all_ttft_miss"]) for s in seeds)
    fig, a, b = page(
        tr("A.  Goodput across four layouts", "A.  四种布局的达标吞吐"),
        tr("B.  Short TTFT P99 by workload", "B.  稳态与突发下的短请求 TTFT P99"),
        tr(
            "4 × H20  ·  Qwen3-32B-FP8      |      A   Screening, 60 s per point, seed 42      |      B   Median of 3 paired runs, 120 s each",
            "4 × H20  ·  Qwen3-32B-FP8      |      A   初筛，每点 60 秒，种子 42      |      B   精测，每组 120 秒，3 个配对种子取中位数",
        ),
    )
    grid(a, "both")
    a.set(
        xlim=(0.93, 2.69),
        ylim=(-0.09, 2.62),
        xticks=rates,
        xlabel=tr("Offered load (requests/s)", "请求到达率（请求/秒）"),
        ylabel=tr("Goodput (requests/s)", "达标吞吐（请求/秒）"),
    )
    a.set_yticks([0, 0.5, 1, 1.5, 2, 2.5])
    grid(b, "y")
    b.set(
        ylim=(0, 3800),
        xlim=(-0.54, 1.54),
        xticks=[0, 1],
        xticklabels=[tr("Steady", "稳态"), tr("Burst", "突发")],
        xlabel=tr("Workload", "负载类型"),
        ylabel=tr("Short TTFT P99 (ms)", "短请求 TTFT P99 (ms)"),
    )
    b.yaxis.set_major_formatter(StrMethodFormatter("{x:,.0f}"))
    b.axhline(1000, color=RED, ls="--", lw=1.65, zorder=0.8)
    for j, (k, c, m) in enumerate(
        [("mixed", BLUE, "o"), ("3p1d", GREEN, "s"), ("2p2d", AMBER, "^"), ("1p3d", RED, "D")]
    ):
        name = tr("Mixed", "四副本混布") if j == 0 else k.upper()
        v = [float(coarse[k, x]["goodput"]) for x in rates]
        a.plot(
            rates,
            v,
            color=c,
            marker=m,
            lw=2.5,
            ms=8,
            label=name,
            markeredgecolor="white",
            markeredgewidth=0.75,
        )
        a.text(2.45, v[-1], f"{v[-1]:.2f}", color=c, weight="bold", va="center", fontsize=11.4)
        if j == 3:
            continue
        vals = [
            median(float(fine[k, burst, s]["short_p99_ttft_ms"]) for s in seeds) for burst in [False, True]
        ]
        bars = b.bar([i + (j - 1) * 0.239 for i in [0, 1]], vals, width=0.211, color=c, label=name)
        for bar, v in zip(bars, vals):
            b.text(
                bar.get_x() + bar.get_width() / 2,
                v + 54,
                f"{v:,.0f}",
                ha="center",
                va="bottom",
                weight="bold",
                fontsize=11.5,
                color=c,
                bbox={"fc": "white", "ec": "none", "pad": 0.45},
            )
    for ax, n in [(a, 4), (b, 3)]:
        ax.legend(
            loc="lower center",
            bbox_to_anchor=(0.5, 1.01),
            ncol=n,
            borderaxespad=0,
            columnspacing=1.4,
            handlelength=1.6,
            handletextpad=0.5,
        )
    t = coarse["1p3d", 2.0]
    a.annotate(
        tr(
            f"1P3D at 2 req/s\n{t['passed']} of {t['offered']} met both SLOs",
            f"1P3D 每秒到达 2 条\n仅 {t['passed']} / {t['offered']} 条达标",
        ),
        xy=(2, float(t["goodput"])),
        xytext=(1.89, 0.79),
        color=RED,
        ha="center",
        fontweight="bold",
        fontsize=11.8,
        arrowprops={"arrowstyle": "->", "color": RED, "lw": 1.6, "shrinkB": 7},
    )
    b.text(0.49, 1080, tr("1 s SLO", "1 秒门槛"), color=RED, ha="center", weight="bold", fontsize=11)
    note(
        b,
        0.174,
        3120,
        tr(
            f"2P2D burst · all requests\n{miss['p_duration_over_threshold']} of {miss['ttft_miss']} TTFT misses\nalready late at prefill return",
            f"2P2D 突发 · 含长短请求\n{miss['ttft_miss']} 条首字超时中有 {miss['p_duration_over_threshold']} 条\n在预填充返回时已超时",
        ),
        RED,
    )
    save(fig, "p3_layout_comparison")


def protection():
    r = {(t["policy"], t["seed"]): t for t in rows(5) if t["probe"] == "False"}
    seeds = sorted({k[1] for k in r})
    assert len(seeds) == 4
    for s in seeds:
        assert len({r[k, s]["trace_sha"] for k in ("C2-G", "C2-L", "B0")}) == 1

    def values(k, col):
        return [float(r[k, s][col]) for s in seeds]

    def delta(col):
        return [l - g for g, l in zip(values("C2-G", col), values("C2-L", col))]

    def total(k):
        return int(sum(values(k, "passed")))

    tt = "short_p99_ttft_ms"
    change = delta(tt)
    gain = delta("passed")
    assert all(d < 0 for d in change)
    fig, a, b = page(
        tr("A.  Short TTFT P99 fell for all four seeds", "A.  四个种子的短请求 TTFT P99 均下降"),
        tr("B.  SLO gains varied by seed", "B.  达标请求增量因种子而异"),
        tr(
            f"2P2D  ·  8.5 GiB per decode GPU      |      Total SLO passes out of {int(sum(values('C2-L', 'offered'))):,}      Global {total('C2-G')}   ·   Local {total('C2-L')}   ·   No admission control {total('B0')}",
            f"2P2D  ·  每张 D 配额 8.5 GiB      |      每种策略 1,024 条请求      全局保护达标 {total('C2-G')} 条   ·   单卡保护 {total('C2-L')} 条   ·   无准入基线 {total('B0')} 条",
        ),
    )
    for ax in (a, b):
        grid(ax, "x")
        ax.set(ylim=(3.55, -0.6), yticks=range(4), yticklabels=seeds, ylabel=tr("Seed", "种子"))
    a.set(
        xlim=(2670, 4480),
        xticks=[2800, 3200, 3600, 4000, 4400],
        xlabel=tr("Short TTFT P99 (ms)", "短请求 TTFT P99 (ms)"),
    )
    a.xaxis.set_major_formatter(StrMethodFormatter("{x:,.0f}"))
    for i, (g, l) in enumerate(zip(values("C2-G", tt), values("C2-L", tt))):
        a.plot([l, g], [i, i], color="#a2b5cd", lw=3.5, zorder=1)
        a.text(l - 48, i, f"{l:,.0f}", ha="right", va="center", weight="bold", color=GREEN, fontsize=11.5)
        a.text(g + 48, i, f"{g:,.0f}", ha="left", va="center", weight="bold", color=BLUE, fontsize=11.5)
    a.scatter(
        values("C2-G", tt),
        range(4),
        s=112,
        color=BLUE,
        label=tr("Global (C2-G)", "全局保护 (C2-G)"),
        zorder=3,
    )
    a.scatter(
        values("C2-L", tt),
        range(4),
        s=104,
        color=GREEN,
        marker="s",
        label=tr("Local (C2-L)", "单卡保护 (C2-L)"),
        zorder=3,
    )
    a.legend(loc="lower center", bbox_to_anchor=(0.5, 1.01), ncol=2, borderaxespad=0, handletextpad=0.35)
    a.text(
        4400,
        2.5,
        tr(f"Paired median\n−{abs(median(change)):.0f} ms", f"配对差中位数\n−{abs(median(change)):.0f} ms"),
        color=GREEN,
        ha="right",
        va="center",
        weight="bold",
        fontsize=12.5,
    )
    b.set(
        xlim=(-4, 21),
        xticks=[0, 5, 10, 15, 20],
        xlabel=tr("Net change in SLO passes (all requests)", "达标请求净变化（含长短请求）"),
    )
    b.text(
        0.5,
        1.047,
        tr("Local minus global  ·  256 requests per seed", "单卡保护减去全局保护  ·  每个种子 256 条请求"),
        transform=b.transAxes,
        ha="center",
        color=GRAY,
    )
    b.axvline(0, color=NAVY, lw=1)
    for i, d in enumerate(gain):
        c = GREEN if d > 0 else RED if d < 0 else GRAY
        b.barh(i, d, height=0.49, color=c)
        if not d:
            b.plot(0, i, "o", color=GRAY, markersize=6)
        b.text(
            d + (0.52 if d >= 0 else -0.52),
            i,
            f"{d:+.0f}".replace("-", "−") if d else "0",
            ha="left" if d >= 0 else "right",
            va="center",
            weight="bold",
            color=c,
            fontsize=13,
        )
    note(
        b,
        12.4,
        1.57,
        tr(
            f"Seed {seeds[0]} accounted for\n{gain[0]:.0f} of {sum(gain):.0f} net extra passes",
            f"净增 {sum(gain):.0f} 条达标请求\n其中 {gain[0]:.0f} 条来自种子 {seeds[0]}",
        ),
        NAVY,
    )
    save(fig, "p5_locality_comparison")


def capacity():
    trials = {(t["policy"], t["seed"]): t for t in rows(4) if t["probe"] == "False"}
    seeds = sorted({s for _, s in trials})
    assert len(seeds) == 4
    for s in seeds:
        assert trials["C1", s]["trace_sha"] == trials["C2", s]["trace_sha"]

    def delta(key, scale=1):
        return [(float(trials["C2", s][key]) - float(trials["C1", s][key])) * scale for s in seeds]

    gain = delta("short_slo_fraction", 100)
    queue = delta("short_p99_queue_ms")
    fig, a, b = page(
        tr("A.  Short-request SLO and queue deltas", "A.  回填对短请求达标率和排队的影响"),
        tr("B.  Reserved vs. occupied KV blocks", "B.  路由预留与实际 KV 占用"),
        tr(
            "3P1D  ·  14 GiB on D      |      A   C2 minus FIFO, 256 requests per run      |      B   C2, seed 707, sampled every 500 ms",
            "3P1D  ·  D 端 14 GiB      |      A   回填加老化保护减去 FIFO，每组 256 条      |      B   种子 707，C2 策略，每 500 ms 采样",
        ),
    )
    a.set(
        xticks=range(4),
        xticklabels=seeds,
        ylim=(-1.35, 11),
        xlim=(-0.55, 3.55),
        xlabel=tr("Seed", "种子"),
        ylabel=tr("Short SLO pass rate change (pp)", "短请求达标率变化（百分点）"),
    )
    grid(a, "y")
    a.axhline(0, color=NAVY, lw=1)
    a.bar(range(4), gain, width=0.57, color=GREEN)
    for i, (d, q) in enumerate(zip(gain, queue)):
        a.text(
            i,
            d + 0.28,
            f"{d:+.2f} pp" if d else "0 pp",
            ha="center",
            color=GREEN if d else GRAY,
            weight="bold",
        )
        a.text(
            i,
            -0.91,
            f"{q:+.0f} ms".replace("-", "−"),
            ha="center",
            color=BLUE if q < 0 else RED,
            weight="bold",
            fontsize=11.5,
        )
    a.text(
        0.5,
        1.046,
        tr("Below zero: change in short queue P99 (ms)", "零线下方标注短请求排队 P99 变化量"),
        transform=a.transAxes,
        ha="center",
        color=GRAY,
    )
    note(
        a,
        1,
        9.05,
        tr(f"Paired median   +{median(gain):.2f} pp", f"配对差中位数   +{median(gain):.2f} 个百分点"),
        GREEN,
    )
    samples = [t for t in rows(4, "samples") if t["seed"] == "707" and t["policy"] == "C2"]
    assert len(samples) == int(trials["C2", "707"]["sampled"])
    time = [float(t["ms"]) / 1000 for t in samples]
    # P4 engine capacity: 57,344 tokens at 16 tokens/block, 10% safety margin.
    blocks = 57344 // 16
    cap = int(blocks * 0.9) / blocks * 100
    actual = [100 * float(t["kv"]) for t in samples]
    reserved = [100 * float(t["reserved"]) / blocks for t in samples]
    assert abs(max(actual) / 100 - float(trials["C2", "707"]["d_peak"])) < 1e-6
    b.set(
        xlim=(0, 127),
        ylim=(0, 105),
        xlabel=tr("Time from start (s)", "从发流开始计时 (s)"),
        ylabel=tr("Share of D capacity (%)", "占 D 端总 KV 块数比例 (%)"),
    )
    grid(b, "both")
    b.axvspan(40, 80, color="#fff1da", zorder=-1)
    b.text(60, 95, tr("Burst", "突发"), ha="center", color="#b06000", weight="bold")
    b.axhline(cap, color=RED, ls="--", lw=1.5)
    b.plot(time, reserved, color=BLUE, lw=1.55, label=tr("Router reservation", "路由软预留"))
    b.plot(time, actual, color=GREEN, lw=1.55, label=tr("Engine usage", "引擎实际占用"))
    b.legend(loc="lower center", bbox_to_anchor=(0.5, 1.01), ncol=2, borderaxespad=0)
    b.text(2, 93, tr("Soft cap 90%", "软上限 90%"), color=RED, fontsize=11.6, weight="bold")
    peak = actual.index(max(actual))
    b.annotate(
        tr(f"Peak usage\n{actual[peak]:.2f}%", f"实际峰值\n{actual[peak]:.2f}%"),
        xy=(time[peak], actual[peak]),
        xytext=(103, 69),
        ha="center",
        color=GREEN,
        weight="bold",
        arrowprops={"arrowstyle": "->", "color": GREEN, "lw": 1.6},
    )
    save(fig, "p4_constrained_kv")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lang", choices=("zh", "en", "both"), default="both")
    args = parser.parse_args()
    for LANG in ["zh", "en"] if args.lang == "both" else [args.lang]:
        if LANG == "zh":
            from matplotlib.font_manager import fontManager

            names = {f.name for f in fontManager.ttflist}
            font = next(
                (
                    f
                    for f in ["Microsoft YaHei", "Noto Sans CJK SC", "Source Han Sans SC", "PingFang SC"]
                    if f in names
                ),
                None,
            )
            if not font:
                parser.error("Install Noto Sans CJK SC or run with --lang en.")
            mpl.rcParams["font.family"] = ["DejaVu Sans", font]
        else:
            mpl.rcParams["font.family"] = "DejaVu Sans"
        layouts()
        capacity()
        protection()

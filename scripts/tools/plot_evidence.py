"""Render the README figures from public request and GPU event tables."""

import argparse
import matplotlib as mpl

mpl.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
import numpy as np

from check_results import ROOT, burst_events, profile_events, rows


def render(en, batches, tracks, cp, go, kernel):
    path = ROOT / "docs/charts"
    a, b = cp[0][0], cp[-1][1]
    x0, x1 = kernel
    lanes = {
        sid: [item[:3] for item in tracks["D0", "copy"] if item[3] == sid] for sid in range(1388, 1392)
    }
    gs = {2: tracks["D0", "graph"], 3: tracks["D1", "graph"]}
    ks = {2: tracks["D0", "kernel"]}
    font = next(
        (
            f
            for f in ("Microsoft YaHei", "Noto Sans CJK SC", "Source Han Sans SC", "PingFang SC")
            if f in mpl.font_manager.get_font_names()
        ),
        None,
    )
    if not en and not font:
        raise SystemExit("Install a CJK font or use --lang en")
    mpl.rcParams.update(
        {"font.family": ["DejaVu Sans"] + ([font] if font else []), "axes.unicode_minus": False}
    )
    ink = "#192e49"
    mut = "#47617b"
    blue = "#376995"
    green = "#148982"
    orange = "#df592c"
    violet = "#7357aa"

    def tr(c, e):
        return e if en else c

    def tx(x, y, t, size=12, color=ink, w="normal", ha="left"):
        fig.text(x, y, t, fontsize=size, color=color, weight=w, ha=ha, va="center")

    def save(name):
        fig.savefig(path / (name + (".en" if en else "") + ".png"), dpi=185)
        plt.close(fig)

    fig = plt.figure(figsize=(14, 8.35), facecolor="white")
    tx(
        0.038,
        0.946,
        tr(
            "2P2D 的 225 条未达标请求中，215 条在 P 返回前已超过首字时限",
            "2P2D: 215 of 225 misses exceeded the TTFT limit before P returned",
        ),
        18.3,
        ink,
        "bold",
    )
    tx(
        0.038,
        0.885,
        tr(
            "Qwen3-32B-FP8   ·   四卡 H20   ·   每种布局 3 次配对回放，共 768 条请求   ·   阴影为中间 40 秒双倍突发",
            "Qwen3-32B-FP8   ·   Four H20 GPUs   ·   768 requests per layout across three paired runs   ·   Shaded region marks the burst",
        ),
        11.8,
        mut,
    )
    colors = [green, blue, orange]
    keys = ["ok", "miss", "P"]
    leg = [
        tr("两项达标", "Both SLOs met"),
        tr("其他未达标", "Other miss"),
        tr("仅派发至 P 返回已超首字时限", "Dispatch to P return alone exceeds TTFT limit"),
    ]
    fig.legend(
        handles=[Line2D([], [], ls="", marker="o", ms=9, color=c, label=t) for t, c in zip(leg, colors)],
        loc="center",
        bbox_to_anchor=(0.5, 0.816),
        ncol=3,
        frameon=False,
        fontsize=12,
        labelcolor=ink,
    )
    for k, layout in enumerate(["mixed", "2p2d", "3p1d"]):
        data = batches[layout]
        assert len(data) == 768
        passed = sum(x[2] == "ok" for x in data)
        assert passed == [714, 543, 764][k]
        ax = fig.add_axes([0.158, 0.579 - k * 0.211, 0.795, 0.181])
        ax.set_ylim(-0.05, 4.02)
        ax.set_xlim(0, 120)
        ax.axvspan(40, 80, color="#f0f4fa", zorder=-1)
        ax.spines[:].set_visible(False)
        ax.set_yticks([0, 1, 2, 3, 4], ["0", "1×", "2×", "3×", "4×"])
        ax.set_xticks(np.arange(0, 121, 20))
        ax.grid(axis="x", lw=0.7, color="#dae3eb")
        ax.tick_params(axis="both", labelsize=10.5, colors=mut, length=0, pad=6, labelbottom=k == 2)
        ax.axhline(1, ls="--", color=ink, lw=1.1, zorder=1)
        for j, key in enumerate(keys):
            sub = [(x, y) for x, y, c, *_ in data if c == key]
            if not sub:
                continue
            ax.scatter(
                *zip(*sub),
                s=14 if j == 0 else 23,
                alpha=0.54 if j == 0 else 0.9,
                c=colors[j],
                lw=0,
                zorder=2 + j,
            )
        tx(0.038, 0.693 - k * 0.211, [tr("四副本混布", "Colocated"), "2P2D", "3P1D"][k], 14, ink, "bold")
        tx(0.038, 0.643 - k * 0.211, tr(f"{768 - passed} 条未达标", f"{768 - passed} misses"), 11.8, mut)
    tx(0.55, 0.093, tr("计划到达时刻（秒）", "Scheduled arrival (s)"), 11.5, mut, ha="center")
    tx(
        0.038,
        0.043,
        tr(
            "纵轴为 TTFT 与首字时限之比，短请求时限 1 秒，长请求 4 秒。混布有 1 条仅 TPOT 超标。来源为 P3 逐请求日志。",
            "Y axis is TTFT divided by its limit (1 s short, 4 s long). One colocated request missed TPOT only. Source: P3 replay logs.",
        ),
        11.1,
        mut,
    )
    save("p3_burst")
    fig = plt.figure(figsize=(14, 9.45), facecolor="white")

    def tx(x, y, t, size=12, color=ink, w="normal", ha="left"):
        fig.text(x, y, t, fontsize=size, color=color, weight=w, ha=ha, va="center")

    tx(
        0.036,
        0.953,
        tr(
            "四卡 H20  |  2 GiB 跨卡复制横跨两次 CUDA Graph 执行",
            "Four H20 GPUs  |  A 2 GiB transfer spans two CUDA Graph executions",
        ),
        20,
        ink,
        "bold",
    )
    tx(
        0.037,
        0.907,
        tr(
            "Nsight Systems  •  2P2D  •  Qwen3-32B-FP8  •  独立回放 6 条请求，选取 D0 最大 P2P 传输段",
            "Nsight Systems  •  2P2D  •  Qwen3-32B-FP8  •  Largest D0 P2P transfer in a separate six-request capture",
        ),
        12,
        mut,
    )
    tx(0.038, 0.837, tr("A    两张解码卡的执行时间线", "A    Decode GPU timelines"), 14, ink, "bold")
    tx(
        0.966,
        0.837,
        tr("零点为该段首次复制开始时刻", "Time zero is the start of the first copy in this segment"),
        11,
        mut,
        ha="right",
    )

    def chart(by, ht, limits, ticks, items):
        ax = fig.add_axes([0.178, by, 0.785, ht])
        ax.set_xlim(*limits)
        ax.set_ylim(-0.45, len(items) - 0.53)
        ax.set_xticks(ticks)
        ax.xaxis.set_major_formatter(FuncFormatter(lambda v, i: f"{v:g} ms"))
        ax.set_yticks(range(len(items)), [x[0] for x in items[::-1]])
        ax.tick_params(colors=mut, length=0, pad=8, labelsize=11.7)
        ax.spines[:].set_visible(False)
        for tick in ticks:
            ax.axvline(tick, ls=(0, (3, 3)), color="#d2dde7", lw=0.9, zorder=1)
        for y, (name, arr, c) in enumerate(items[::-1]):
            ax.axhspan(y - 0.33, y + 0.33, color="#eef3f7", zorder=0)
            intervals = [
                ((i - a) / 1e6, (j - i) / 1e6)
                for i, j, *_ in arr
                if (i - a) / 1e6 < limits[1] and (j - a) / 1e6 > limits[0]
            ]
            ax.broken_barh(
                intervals, (y - 0.31, 0.62), facecolors=c, linewidths=0, antialiaseds=True, zorder=3
            )
        return ax

    def g(i):
        return ("D" + str(i - 2) + "   CUDA Graph", gs[i], blue if i == 2 else green)

    def m():
        return ("D0   P2P", cp, orange)

    top = chart(0.589, 0.206, (-5, 45), np.arange(-5, 46, 5), [g(3), g(2), m()])
    for ix, (s, e) in enumerate(go):
        top.text(
            ((s + e) / 2 - a) / 1e6,
            1,
            tr("执行", "Run") + f" {ix + 1}    {(e - s) / 1e6:.2f} ms",
            va="center",
            ha="center",
            color="white",
            fontsize=12,
            weight="bold",
        )
    for x in (0, (b - a) / 1e6):
        top.vlines(x, -0.40, 0.42, color=orange, lw=1.6)
    left, right = 17.9, 19.4
    top.axvspan(left, right, ymax=0.66, edgecolor=ink, facecolor="none", lw=1.7, zorder=5)
    tx(
        0.178,
        0.51,
        tr(
            "5,376 次 P2P 复制，首末事件跨度 40.10 ms，实际复制区间合计 19.96 ms。",
            "5,376 P2P copies span 40.10 ms. Their active intervals total 19.96 ms.",
        ),
        12,
        orange,
        "bold",
    )
    tx(
        0.038,
        0.45,
        tr(
            "B    放大 D0 两次 Graph 执行之间的 547 µs",
            "B    The 547 µs gap between D0 graph executions",
        ),
        14,
        ink,
        "bold",
    )
    tx(
        0.966,
        0.45,
        tr("同一时钟，放大区间 17.9 至 19.4 ms", "Same clock, zoomed to 17.9–19.4 ms"),
        11,
        mut,
        ha="right",
    )
    bot = chart(
        0.115,
        0.301,
        (left, right),
        np.linspace(left, right, 6),
        [g(2), (tr("D0   独立内核", "D0   Kernels"), ks[2], violet)]
        + [(f"P2P   {sid}", arr, orange) for sid, arr in lanes.items()],
    )
    bot.text(
        ((x0 + x1) / 2 - a) / 1e6,
        4,
        "477 µs",
        color="white",
        ha="center",
        va="center",
        fontsize=12,
        weight="bold",
    )
    for x in [go[0][1], go[1][0]]:
        bot.axvline((x - a) / 1e6, color=ink, zorder=5, ls="--", lw=1.1)
    bot.text(
        18.13,
        5,
        tr("执行 1", "Run 1"),
        color="white",
        ha="center",
        va="center",
        fontsize=12,
        weight="bold",
    )
    bot.text(
        19.16,
        5,
        tr("执行 2", "Run 2"),
        color="white",
        ha="center",
        va="center",
        fontsize=12,
        weight="bold",
    )
    bot.text(
        ((go[0][1] + go[1][0]) / 2 - a) / 1e6,
        5,
        "547 µs",
        color=ink,
        ha="center",
        va="center",
        fontsize=12,
        weight="bold",
    )
    tx(
        0.036,
        0.042,
        tr(
            "1388 至 1391 为 D0 的复制流编号。Graph 区间重叠只表示时间上的并发，不能推算端到端通信隐藏率。",
            "1388–1391 are D0 copy stream IDs. Overlapping intervals alone do not measure end-to-end latency savings.",
        ),
        11,
        mut,
    )
    save("p5_graph_p2p")
    fig = plt.figure(figsize=(14, 6.8), facecolor="white")
    tx(
        0.04,
        0.94,
        tr(
            "64 KiB 小复制只占 16.2% 的字节，却占 76.0% 的复制时长",
            "64 KiB copies account for 16.2% of bytes and 76.0% of copy time",
        ),
        20,
        ink,
        "bold",
    )
    tx(
        0.04,
        0.874,
        tr(
            "四卡 H20    ·    Nsight Systems    ·    2P2D 独立采集    ·    D0 最大连续传输段，2 GiB，5,376 次 P2P 复制",
            "Four H20 GPUs    ·    Nsight Systems    ·    2P2D capture    ·    Largest D0 burst, 2 GiB across 5,376 P2P copies",
        ),
        12,
        mut,
    )
    ax = fig.add_axes([0.175, 0.354, 0.66, 0.404])
    ax.set_xlim(0, 100)
    ax.set_ylim(-0.49, 2.49)
    ax.axis("off")
    sizes = sorted(set(n for s, e, n in cp))
    assert sizes == [65536, 28114944]
    vals = []
    for k in sizes:
        events = [(e - s) for s, e, n in cp if n == k]
        vals.append([len(events), len(events) * k / 2**20, sum(events) / 1e6])
    for idx, (title, unit) in enumerate(
        [
            (tr("复制次数", "Copies"), ""),
            (tr("传输字节", "Data volume"), " MiB"),
            (tr("复制时长", "Copy time"), " ms"),
        ]
    ):
        left, right = vals[0][idx], vals[1][idx]
        cut = 100 * left / (left + right)
        y = 2 - idx
        ax.barh(y, cut, 0.59, color=blue)
        ax.barh(y, 100 - cut, 0.59, left=cut, color=orange)
        ax.text(-3, y, title, ha="right", va="center", fontsize=14, color=ink, weight="bold")
        for pos, value, percent in [(cut / 2, left, cut), (cut + (100 - cut) / 2, right, 100 - cut)]:
            if percent > 12:
                ax.text(
                    pos,
                    y,
                    f"{percent:.1f}%",
                    ha="center",
                    va="center",
                    fontsize=14,
                    color="white",
                    weight="bold",
                )
            else:
                ax.text(
                    102,
                    y,
                    f"{percent:.1f}%",
                    ha="left",
                    va="center",
                    fontsize=14,
                    color=orange,
                    weight="bold",
                )
        if idx == 0:
            ax.text(
                50,
                y - 0.41,
                "5,312  +  64  =  5,376",
                ha="center",
                va="center",
                fontsize=11.6,
                color=mut,
            )
        if idx == 1:
            ax.text(
                50,
                y - 0.41,
                "332 MiB  +  1,716 MiB  =  2,048 MiB",
                ha="center",
                va="center",
                fontsize=11.6,
                color=mut,
            )
        if idx == 2:
            ax.text(
                50,
                y - 0.41,
                "15.170 ms  +  4.785 ms  =  19.955 ms",
                ha="center",
                va="center",
                fontsize=11.6,
                color=mut,
            )
    fig.legend(
        handles=[
            Patch(
                color=blue, label=tr("64 KiB   ·   每次中位耗时 2.62 µs", "64 KiB   ·   2.62 µs median")
            ),
            Patch(
                color=orange,
                label=tr("26.8125 MiB   ·   每次中位耗时 74.56 µs", "26.8125 MiB   ·   74.56 µs median"),
            ),
        ],
        ncol=2,
        loc="center",
        bbox_to_anchor=(0.5, 0.245),
        frameon=False,
        fontsize=13,
        labelcolor=ink,
        columnspacing=3,
    )
    fig.add_artist(
        Line2D([0.04, 0.96], [0.177, 0.177], transform=fig.transFigure, lw=1, color="#d6e1e9")
    )
    tx(
        0.04,
        0.12,
        tr(
            "复制时长按事件起止时间求和，排除了事件之间的空隙。整段首末事件相距 40.10 ms。",
            "Copy time sums individual event durations and excludes gaps. The elapsed span is 40.10 ms.",
        ),
        12,
        ink,
        "bold",
    )
    tx(
        0.04,
        0.058,
        tr(
            "该段的复制事件互不重叠。分布提示可以测试合并小复制，实际收益仍需对照实验。",
            "Copies do not overlap in this segment. Whether batching smaller copies helps requires a controlled experiment.",
        ),
        11.5,
        mut,
    )
    save("p5_copy_size")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lang", choices=["zh", "en", "both"], default="both")
    args = parser.parse_args()
    batches = burst_events(rows(3), rows(3, "burst_requests"))
    profile = profile_events(rows(5, "graph_p2p"))
    for language in ("zh", "en") if args.lang == "both" else [args.lang]:
        render(language == "en", batches, *profile)

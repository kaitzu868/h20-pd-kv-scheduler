"""Recompute the README results from the checked-in CSVs. Python 3.10+, no GPU."""
import argparse
import csv
import json
from math import ceil
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[2]
FIGURE = ROOT / "docs/charts/p5_dispatch.svg"


def rows(phase, name="trials"):
    folders = {3: "p3_layout", 4: "p4_capacity", 5: "p5_locality"}
    path = ROOT / "docs/benchmarks" / folders[phase] / f"{name}.csv"
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def check(label, actual, expected):
    if actual != expected:
        raise ValueError(f"{label}: got {actual}, expected {expected}")
    print(f"{label}: {actual}")


def layout_results(trials):
    for burst, expected in [("False", (6.2, 2254, 279)), ("True", (7.2, 2150, 896))]:
        groups = {}
        for layout in ("mixed", "3p1d", "2p2d"):
            group = [r for r in trials if r["stage"] == "fine" and r["burst"] == burst
                     and r["policy"] == "shortest" and r["layout"] == layout]
            if sorted(r["seed"] for r in group) != ["101", "202", "303"]:
                raise ValueError(f"Unmatched P3 seeds for {layout}")
            groups[layout] = (median(int(r["passed"]) / 120 for r in group),
                              round(median(float(r["short_p99_ttft_ms"]) for r in group)))
        base, split = groups["mixed"], groups["3p1d"]
        check(f"P3 burst={burst}, gain % and short TTFT P99 (ms)",
              (round(100 * (split[0] / base[0] - 1), 1), base[1], split[1]), expected)
        if burst == "True":
            check("P3 2P2D burst gain %", round(100 * (groups["2p2d"][0] / base[0] - 1), 1), -22.8)


def burst_events(trials, events):
    """Reconstruct each SLO outcome from replay timestamps, then compare with the exports."""
    selected = {
        (r["layout"], r["seed"]): r
        for r in trials
        if r["stage"] == "fine" and r["policy"] == "shortest" and r["burst"] == "True"
    }
    groups = {key: {} for key in selected}
    trace = {}
    for r in events:
        layout, seed, rid = r["layout"], r["seed"], r["id"]
        group = groups[layout, seed]
        if rid in group or r["status"] != "ok" or r["kind"] not in ("short", "long"):
            raise ValueError(f"Duplicate or unexpected request: {layout}, {seed}, {rid}")
        planned, dispatch, first, reported, tpot = (
            float(r[k]) for k in ("planned_ms", "dispatch_ms", "first_ms", "ttft_ms", "tpot_ms")
        )
        prefill = None if r["prefill_end_ms"] == "" else float(r["prefill_end_ms"])
        if (prefill is None) != (layout == "mixed"):
            raise ValueError("Missing or unexpected prefill timestamp")
        if not (
            0 <= planned <= dispatch <= first
            and 0 <= tpot < float("inf")
            and abs(first - planned - reported) < 1e-6
        ):
            raise ValueError("Invalid timestamp or TTFT")
        if prefill is not None and not dispatch <= prefill <= first:
            raise ValueError("Prefill timestamp outside request")
        signature = planned, r["kind"]
        if trace.setdefault((seed, rid), signature) != signature:
            raise ValueError("Unmatched burst traces")
        limit = 1000 if r["kind"] == "short" else 4000
        late = first - planned > limit
        p_late = prefill is not None and prefill - dispatch > limit
        outcome = "P" if p_late else "miss" if late or tpot > 80 else "ok"
        group[rid] = (planned / 1000, (first - planned) / limit, outcome, late, tpot > 80)

    if len(groups) != 9 or len(trace) != 768:
        raise ValueError("Expected three matched seeds across three layouts")
    stats = json.loads((ROOT / "docs/benchmarks/p3_layout/overview.json").read_text(encoding="utf8"))
    batches = {}
    for key, group in groups.items():
        passed = sum(v[2] == "ok" for v in group.values())
        if len(group) != 256 or passed != int(selected[key]["passed"]):
            raise ValueError(f"P3 request count or SLO mismatch: {key}")
        batches.setdefault(key[0], []).extend(group.values())
    for layout, batch in batches.items():
        counts = (
            len(batch),
            sum(v[3] for v in batch),
            sum(v[4] for v in batch),
            sum(v[2] == "P" for v in batch),
        )
        summary = stats["shortest"][layout + "_burst"]
        check(
            f"P3 {layout} requests / late TTFT / late TPOT / P alone over limit",
            counts,
            tuple(summary[k] for k in ("total", "ttft_miss", "tpot_miss", "p_duration_over_threshold")),
        )
    split = batches["2p2d"]
    check(
        "P3 2P2D late before leaving P / all misses",
        (sum(v[2] == "P" for v in split), sum(v[2] != "ok" for v in split)),
        (215, 225),
    )
    return batches


def profile_events(events):
    """Validate the independent D0 close-up. No overlap or bandwidth inferred from elapsed time."""
    tracks = {}
    copies = []
    for row in events:
        s, e, stream, size = (int(row[k]) for k in ("start_ns", "end_ns", "stream", "bytes"))
        key = row["role"], row["event"]
        if e <= s or key not in {("D0", "copy"), ("D0", "graph"), ("D1", "graph"), ("D0", "kernel")}:
            raise ValueError("Invalid profile interval")
        tracks.setdefault(key, []).append((s, e, size, stream))
        if key == ("D0", "copy"):
            copies.append((s, e, size))
    lanes = [stream for _, _, _, stream in tracks["D0", "copy"]]
    check("D0 copies by stream", [lanes.count(i) for i in range(1388, 1392)], [1344] * 4)
    # The duration sum is meaningful here because none of the copy events overlap.
    if any(x[1] > y[0] for x, y in zip(copies, copies[1:])):
        raise ValueError("Unsorted or overlapping copies")
    check(
        "D0 copies / bytes / elapsed ns / summed duration ns",
        (
            len(copies),
            sum(v[2] for v in copies),
            copies[-1][1] - copies[0][0],
            sum(e - s for s, e, _ in copies),
        ),
        (5376, 2**31, 40101938, 19955146),
    )
    for size, expected in [(65536, (5312, 15169831, 2624)), (28114944, (64, 4785315, 74560))]:
        durations = [e - s for s, e, n in copies if n == size]
        check(
            f"{size} B: count / sum ns / median ns",
            (len(durations), sum(durations), median(durations)),
            expected,
        )
    graphs = [(s, e) for s, e, *_ in tracks["D0", "graph"] if s < copies[-1][1] and e > copies[0][0]]
    check("D0 graph intervals intersecting burst", graphs, [(-3448418, 18373448), (18920936, 40727315)])
    kernel = max(
        (e - s, s, e) for s, e, *_ in tracks["D0", "kernel"] if graphs[0][1] <= s < e <= graphs[1][0]
    )
    check("Longest kernel in graph gap (ns)", kernel[0], 477184)
    return tracks, copies, graphs, kernel[1:]


def paired_results(phase, trials, before, after):
    groups = {(r["seed"], r["policy"]): r for r in trials if r["probe"] == "False"}
    seeds = sorted({seed for seed, _ in groups})
    check(f"P{phase} paired seed count", len(seeds), 4)
    pairs = [(groups[s, before], groups[s, after]) for s in seeds]
    for a, b in pairs:
        if a["trace_sha"] != b["trace_sha"]:
            raise ValueError("Different traces for paired run")
    def delta(key):
        return median(float(b[key]) - float(a[key]) for a, b in pairs)

    if phase == 4:
        check("P4 median short SLO gain (pp), queue delta (ms)",
              (round(100 * delta("short_slo_fraction"), 2), round(delta("short_p99_queue_ms"))),
              (5.14, -314))
    else:
        check("P5 median short queue / TTFT P99 delta (ms)",
              (round(delta("short_p99_queue_ms")), round(delta("short_p99_ttft_ms"))),
              (-417, -327))
        check("P5 TTFT wins", sum(float(b["short_p99_ttft_ms"]) < float(a["short_p99_ttft_ms"])
                                   for a, b in pairs), 4)
        check("P5 passes B0 / C0 / C1 / C2-G / C2-L",
              [sum(int(groups[s, p]["passed"]) for s in seeds)
               for p in ("B0", "C0", "C1", before, after)], [746, 739, 723, 721, 741])
        check("P5 net passes by seed (sorted)", [int(b["passed"]) - int(a["passed"])
                                                  for a, b in pairs], [18, 0, -1, 3])
        check("P5 median Goodput delta (req/s)", round(delta("goodput"), 4), 0.0125)


def verify_events(trials):
    requests = {(r["seed"], r["policy"], r["id"]): r for r in rows(5, "requests")
                if r["probe"] == "False"}
    check("P5 formal requests", len(requests), 5120)
    for trial in trials:
        if trial["probe"] == "True":
            continue
        group = [r for (s, p, _), r in requests.items()
                 if (s, p) == (trial["seed"], trial["policy"])]
        passed = sum(r["status"] == "ok" and float(r["tpot_ms"]) <= 80 and
                     float(r["ttft_ms"]) <= (1000 if r["kind"] == "short" else 4000)
                     for r in group)
        if len(group) != 256 or passed != int(trial["passed"]):
            raise ValueError("P5 SLO count mismatch")
        for col, metric in [("queue_wait_ms", "short_p99_queue_ms"), ("ttft_ms", "short_p99_ttft_ms")]:
            values = sorted(float(r[col]) for r in group if r["kind"] == "short")
            if round(values[ceil(0.99 * len(values)) - 1], 4) != float(trial[metric]):
                raise ValueError(f"P5 percentile mismatch for {metric}")
    events = [r for r in rows(5, "other_d") if r["probe"] == "False"]
    check("P5 distinct protected heads / backfills",
          (len({(r["seed"], r["head"]) for r in events}), len(events)), (13, 21))
    for event in events:
        head = requests[event["seed"], "C2-L", event["head"]]
        job = requests[event["seed"], "C2-L", event["request"]]
        if not (job["backfill_for"] == head["id"]
                and job["d"] == event["actual_d"] != event["protected_d"]
                and head["protected_d"] == job["excluded_d"] == event["protected_d"]
                and float(job["dispatch_ms"]) < float(head["dispatch_ms"])):
            raise ValueError(f"Conflicting backfill: {event}")
    return requests


def transport(p4, p5):
    t3 = [r for r in rows(3, "transport") if r["layout"] != "mixed"]
    t5 = rows(5, "transport")
    gib = sum(int(r["bytes"]) for r in t3) / 2**30 + sum(float(r["nixl_gib"]) for r in p4)
    gib += sum(int(r["nixl_bytes"]) for r in t5) / 2**30
    gaps = []
    for group, flag, gap in [(t3, "cuda_ipc", "max_d_abs_gap_kib"),
                             (p4, "cuda_ipc", "nvlink_gap_kib"),
                             (t5, "ucx_ipc_logged", "rx_minus_nixl_kib")]:
        if any(r[flag] != "True" for r in group):
            raise ValueError("Missing UCX evidence")
        gaps.extend(abs(float(r[gap])) for r in group)
    check("PD groups / TiB / max D gap KiB", (len(t3 + p4 + p5), round(gib / 1024, 2), max(gaps)),
          (120, 11.77, 6))
    nsys = rows(5, "nsys")
    if any(r["peer_bytes"] != r["nixl_expected_bytes"] for r in nsys):
        raise ValueError("Per-worker P2P byte mismatch")
    check("P5-C P2P GiB", sum(int(r["peer_bytes"]) for r in nsys) / 2**30, 2.625)


def dispatch_figure(requests, english=False):
    """Render one matched queue episode. Marks are dispatch times, not TTFT."""
    def tr(zh, en):
        return en if english else zh

    head = "r000151"
    policies = ["C2-G", "C2-L"]
    start = float(requests["1101", "C2-L", head]["planned_ms"])
    jobs = [head] + sorted(r["id"] for (s, p, _), r in requests.items()
                           if s == "1101" and p == "C2-L" and r["backfill_for"] == head
                           and r["excluded_d"])
    check("Figure request IDs", jobs, [head, "r000153", "r000154", "r000155"])
    lines = ['<svg xmlns="http://www.w3.org/2000/svg" width="1120" height="476" viewBox="0 0 1120 476">',
             tr('<title>同一组请求在全局保护和单卡保护下的路由派发时间</title>',
                '<title>Paired dispatch times under global and local protection</title>'),
             '<rect width="1120" height="476" fill="#ffffff"/>',
             '<g font-family="Segoe UI, Microsoft YaHei, Noto Sans CJK SC, sans-serif" fill="#1c376e">']
    def label(x, y, text, size=17, color="#1c376e", weight=400, anchor="start"):
        lines.append(f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}" '
                     f'font-weight="{weight}" text-anchor="{anchor}">{text}</text>')

    label(560, 41, tr("D1 为长请求留出空间，D0 继续接收短请求",
                      "D1 protects the queue head while D0 accepts short requests"),
          25, weight=700, anchor="middle")
    label(32, 79, tr("种子 1101  ·  从队首计划到达起算，线段表示排队时间。",
                     "Seed 1101  ·  Time from planned head arrival. Lines show queue wait."), 16, "#48617d")
    colors = ["#2e6eb3", "#098563"]
    for i, title in enumerate([tr("全局保护", "Global"), tr("单卡保护", "Local")]):
        x = 756 + 170 * i
        lines.append(f'<circle cx="{x}" cy="73" r="6" fill="{colors[i]}"/>')
        label(x + 13, 79, title, 17, colors[i], 600)
    def pos(ms):
        return round(215 + (float(ms) - start) * 0.36, 2)

    for ms in range(0, 1800, 400):
        x = pos(start + ms)
        lines.append(f'<path d="M{x} 128 V418" stroke="#d3dfea" stroke-dasharray="5 4"/>')
        label(x, 115, f"{ms} ms", 15, "#48617d", anchor="middle")
    label(864, 115, tr("派发到", "Target"), 15, "#48617d", anchor="middle")
    label(1036, 115, "TTFT", 15, "#48617d", anchor="end")
    for j, rid in enumerate(jobs):
        center = 164 + j * 72
        label(32, center + 6, rid, 18, weight=600)
        label(129, center + 6, tr("队首", "Head") if not j else tr("回填", "Backfill"), 16, "#48617d")
        for i, policy in enumerate(policies):
            r = requests["1101", policy, rid]
            end = float(r["dispatch_ms"])
            left, right = pos(end - float(r["queue_wait_ms"])), pos(end)
            y = center - 14 + 28 * i
            color = colors[i]
            lines.append(f'<path d="M{left} {y} H{right}" stroke="{color}" stroke-width="6" stroke-linecap="round" opacity=".55"/>')
            lines.append(f'<circle cx="{right}" cy="{y}" r="7" fill="{color}"/>')
            label(864, y + 6, "D" + r["d"], 17, color, 600, "middle")
            label(1036, y + 6, f'{float(r["ttft_ms"]):,.0f} ms', 17, color, 600, "end")
        lines.append(f'<path d="M32 {center+36} H1088" stroke="#dae4ed"/>')
    label(560, 450, tr("仅展示保护期内的三次回填。短请求首字门槛为 1,000 ms，r000154 虽提前派发，仍未达标。",
                       "Three backfills during protection. Despite earlier dispatch, r000154 missed the 1,000 ms short TTFT limit."),
          17, "#344e69", anchor="middle")
    return "\n".join(lines + ["</g>", "</svg>", ""])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-figure", action="store_true", help="regenerate both dispatch figures")
    args = parser.parse_args()
    p3, p4, p5 = map(rows, (3, 4, 5))
    runs = p3 + p4 + p5
    check("Four-GPU groups / offered / returned",
          (len(runs), sum(int(r["offered"]) for r in runs),
           sum(int(r["ok"] if "ok" in r else r["returned"]) for r in runs)), (139, 27096, 27095))
    layout_results(p3)
    burst_events(p3, rows(3, "burst_requests"))
    profile_events(rows(5, "graph_p2p"))
    paired_results(4, p4, "C1", "C2")
    paired_results(5, p5, "C2-G", "C2-L")
    transport(p4, p5)
    requests = verify_events(p5)
    for path, english in [(FIGURE, False), (FIGURE.with_suffix(".en.svg"), True)]:
        figure = dispatch_figure(requests, english)
        if args.write_figure:
            path.write_text(figure, encoding="utf8", newline="\n")
        if path.read_text(encoding="utf8") != figure:
            raise ValueError(f"{path.name} is out of date. Run with --write-figure.")
    print("OK: checked-in results and both dispatch figures agree")


if __name__ == "__main__":
    main()

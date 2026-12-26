"""Recompute the README results from the checked-in CSVs. Python 3.10+, no GPU."""
import argparse
import csv
import json
from math import ceil
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[1]
FIGURE = ROOT / "assets/p5_dispatch.svg"


def rows(phase, name="trials"):
    path = ROOT / f"实验记录/P{phase}实测/{name}.csv"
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
    stats = json.loads((ROOT / "实验记录/P3实测/overview.json").read_text(encoding="utf8"))
    burst = stats["shortest"]["2p2d_burst"]
    check("P3 late before leaving P / late TTFT",
          (burst["p_duration_over_threshold"], burst["ttft_miss"]), (215, 225))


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


def dispatch_figure(requests):
    """Render one matched queue episode. Marks are dispatch times, not TTFT."""
    head = "r000151"
    policies = ["C2-G", "C2-L"]
    start = float(requests["1101", "C2-L", head]["planned_ms"])
    jobs = [head] + sorted(r["id"] for (s, p, _), r in requests.items()
                           if s == "1101" and p == "C2-L" and r["backfill_for"] == head
                           and r["excluded_d"])
    check("Figure request IDs", jobs, [head, "r000153", "r000154", "r000155"])
    lines = ['<svg xmlns="http://www.w3.org/2000/svg" width="1120" height="476" viewBox="0 0 1120 476">',
             '<title>同一组请求在全局保护和单卡保护下的路由派发时间</title>',
             '<rect width="1120" height="476" rx="16" fill="#f6f9fc"/>',
             '<g font-family="Segoe UI, Microsoft YaHei, Noto Sans CJK SC, sans-serif" fill="#12283f">']
    def label(x, y, text, size=17, color="#12283f", weight=400, anchor="start"):
        lines.append(f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}" '
                     f'font-weight="{weight}" text-anchor="{anchor}">{text}</text>')

    label(32, 42, "D1 为长请求留出空间，D0 继续接收短请求", 26, weight=700)
    label(1088, 41, "P5  /  2P2D  /  SEED 1101", 16, "#48617d", 600, "end")
    label(32, 79, "横轴从队首计划到达起算，线段从入队延伸至派发。", 16, "#48617d")
    colors = ["#af4c21", "#00766c"]
    for i, title in enumerate(["全局保护", "单卡保护"]):
        x = 756 + 170 * i
        lines.append(f'<circle cx="{x}" cy="73" r="6" fill="{colors[i]}"/>')
        label(x + 13, 79, title, 17, colors[i], 600)
    def pos(ms):
        return round(215 + (float(ms) - start) * 0.36, 2)

    for ms in range(0, 1800, 400):
        x = pos(start + ms)
        lines.append(f'<path d="M{x} 128 V418" stroke="#d3dfea"/>')
        label(x, 115, f"{ms} ms", 15, "#48617d", anchor="middle")
    label(864, 115, "派发到", 15, "#48617d", anchor="middle")
    label(1036, 115, "TTFT", 15, "#48617d", anchor="end")
    for j, rid in enumerate(jobs):
        center = 164 + j * 72
        label(32, center + 6, rid, 18, weight=600)
        label(129, center + 6, "队首" if not j else "回填", 16, "#48617d")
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
    label(32, 450, "仅展示保护期内的三次回填。短请求首字门槛为 1,000 ms，r000154 虽提前派发，仍未达标。", 17, "#344e69")
    return "\n".join(lines + ["</g>", "</svg>", ""])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-figure", action="store_true", help="regenerate assets/p5_dispatch.svg")
    args = parser.parse_args()
    p3, p4, p5 = map(rows, (3, 4, 5))
    runs = p3 + p4 + p5
    check("Four-GPU groups / offered / returned",
          (len(runs), sum(int(r["offered"]) for r in runs),
           sum(int(r["ok"] if "ok" in r else r["returned"]) for r in runs)), (139, 27096, 27095))
    layout_results(p3)
    paired_results(4, p4, "C1", "C2")
    paired_results(5, p5, "C2-G", "C2-L")
    transport(p4, p5)
    figure = dispatch_figure(verify_events(p5))
    if args.write_figure:
        FIGURE.write_text(figure, encoding="utf8", newline="\n")
    if FIGURE.read_text(encoding="utf8") != figure:
        raise ValueError("Figure is out of date. Run with --write-figure.")
    print("OK: checked-in results and dispatch figure agree")


if __name__ == "__main__":
    main()

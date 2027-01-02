"""Read-only reduction of one Nsight export or the published P5 peer-copy table."""

import argparse
import csv
import itertools
import json
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

from design import csv_rows, read, save


def union(intervals):
    out = []
    for a, b in sorted(intervals):
        if b <= a:
            raise ValueError("bad event interval")
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def ns(intervals):
    return sum(b - a for a, b in union(intervals))


def segment(events):
    if not events:
        raise ValueError("no copies")
    sizes = Counter()
    streams = defaultdict(list)
    spans = []
    for a, b, s, n in sorted(events):
        sizes[n] += 1
        streams[s].append(n)
        spans.append((a, b))
    span = max(b for a, b in spans) - min(a for a, b in spans)
    pattern = [65536] * 83 + [28114944]
    return {
        "copies": len(spans),
        "bytes": sum(n * c for n, c in sizes.items()),
        "size_counts": dict(sizes),
        "streams": {k: len(v) for k, v in streams.items()},
        "matches_p5": len(streams) == 4
        and all(v == pattern * 16 for v in streams.values()),
        "elapsed_ns": span,
        "active_ns": ns(spans),
        "event_sum_ns": sum(b - a for a, b in spans),
        "gap_ns": span - ns(spans),
    }


def historical(file):
    with Path(file).open(encoding="utf-8-sig") as f:
        events = [
            (int(r["start_ns"]), int(r["end_ns"]), int(r["stream"]), int(r["bytes"]))
            for r in csv.DictReader(f)
            if r["role"] == "D0" and r["event"] == "copy"
        ]
    major = [x for x in segments(events) if x["bytes"] == 2**31]
    if len(major) != 1:
        raise ValueError("expected a single 2 GiB P5 window")
    return major[0]


def segments(events):
    bursts = []
    last = None
    for event in sorted(events):
        if last is None or event[0] - last > 10_000_000:
            bursts.append([])
        bursts[-1].append(event)
        last = max(last or event[1], event[1])
    return [segment(group) for group in bursts]


def timeline(dbfile, label="H20_15"):
    # Match real process IDs, not deviceId: all workers may see logical CUDA device zero.
    db = sqlite3.connect(Path(dbfile).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        (code,) = db.execute(
            "SELECT id FROM ENUM_CUDA_MEMCPY_OPER WHERE name='CUDA_MEMCPY_KIND_PTOP'"
        ).fetchone()
        names = dict(db.execute("SELECT id,value FROM StringIds"))
        copies, comm, compute = defaultdict(list), defaultdict(list), defaultdict(list)
        windows = list(
            db.execute(
                "SELECT start,end FROM NVTX_EVENTS WHERE text=? AND end>start", (label,)
            )
        )
        if len(windows) != 1:
            raise ValueError("need one NVTX range")
        start, end = windows[0]
        for pid, a, b, s, n in db.execute(
            "SELECT (globalPid>>24)&16777215,start,end,streamId,bytes "
            "FROM CUPTI_ACTIVITY_KIND_MEMCPY WHERE copyKind=? AND start>=? AND end<=? ORDER BY start",
            (code, start, end),
        ):
            copies[pid].append((a, b, s, n))
        for pid, a, b, k in db.execute(
            "SELECT (globalPid>>24)&16777215,start,end,shortName "
            "FROM CUPTI_ACTIVITY_KIND_KERNEL WHERE start>=? AND end<=?",
            (start, end),
        ):
            (comm if "nccl" in names.get(k, "").lower() else compute)[pid].append(
                (a, b)
            )
        results = []
        for pid in sorted(set(copies) | set(compute) | set(comm)):
            p2p = [(a, b) for a, b, _, _ in copies[pid]]
            results.append(
                {
                    "pid": pid,
                    "other_kernel_count": len(compute[pid]),
                    "nccl_named_kernels": len(comm[pid]),
                    "nccl_ns": ns(comm[pid]),
                    "peer_ns": ns(p2p),
                    "overlap_ns": ns(comm[pid]) + ns(p2p) - ns(comm[pid] + p2p),
                    "segments": segments(copies[pid]),
                }
            )
        if not results:
            raise ValueError("empty capture")
        return results
    finally:
        db.close()


def discontinuities(groups):
    return sum(
        1 + (sum(y != x + 1 for x, y in itertools.pairwise(g))) for g in groups if g
    )


def reduce_hooks(folder):
    rows = []
    for file in sorted(Path(folder).glob("rank-*.jsonl")):
        for line in file.read_text().splitlines():
            r = json.loads(line)
            times = [
                r[f + "_ns"]
                for f in ("begin", "build", "submit", "sent", "recorded", "done")
            ]
            if (
                times != sorted(times)
                or sum(n for l, s, n in r["spans"]) != r["descriptors"]
            ):
                raise ValueError("invalid trace record")
            rows.append(
                {
                    "process": file.stem,
                    "begin_ns": times[0],
                    "remote_request": r["remote_request"],
                    "request": r["request"],
                    "rank": r["rank"],
                    "peer": r["peer"],
                    "source_runs": discontinuities(r["source"]),
                    "target_runs": discontinuities(r["target"]),
                    "pre": r["descriptors"],
                    "candidate_runs": len(r["spans"]),
                    "reported": r.get("descCount"),
                    "bytes": r.get("totalBytes"),
                    "descriptor_ns": times[1] - times[0],
                    "prepare_ns": times[2] - times[1],
                    "post_ns": times[3] - times[2],
                    "instrument_ns": times[4] - times[3],
                    "to_observed_done_ns": times[5] - times[3],
                }
            )
    if not rows:
        raise ValueError("empty hook trace")
    csv_rows(Path(folder) / "transfers.csv", rows)
    return rows


def match_hooks(dest, rows, layout):
    # Only pair via actual IDs. Per-point attribution also works with rewritten server IDs.
    ranks = 2 if layout.startswith("tp2") else 1
    linked = []
    for path in sorted(dest.glob(layout + "-*")):
        start, stop = [read(path / (x + ".json"))["perf_ns"] for x in ("start", "stop")]
        point = read(path / "point.json")
        requests = [
            json.loads(line)
            for line in (path / "result/requests.jsonl").read_text().splitlines()
        ]
        transfers = [r for r in rows if start <= r["begin_ns"] <= stop]
        for rank in range(ranks):
            part = [r for r in transfers if r["rank"] == rank]
            if (
                len(part) != point["offered"]
                or sum(r["bytes"] for r in part) * ranks != point["expected_bytes"]
            ):
                raise ValueError("rank transfer count or size discrepancy")
        for r in transfers:
            ids = [
                t["id"]
                for t in requests
                if t["request_id"] in r["request"]
                or t["request_id"] in r["remote_request"]
            ]
            linked.append(
                dict(
                    stage=point["tag"], client_id=ids[0] if len(ids) == 1 else None, **r
                )
            )
    if not linked:
        raise ValueError("cannot match probe")
    csv_rows(dest / "hooks" / "matched.csv", linked)
    return linked


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("kind", choices=["sqlite", "history", "hooks"])
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    a = parser.parse_args()
    save(
        a.output,
        {"sqlite": timeline, "history": historical, "hooks": reduce_hooks}[a.kind](
            a.input
        ),
    )

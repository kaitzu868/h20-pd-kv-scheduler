"""Diagnostic only. Keep raw IDs for continuity analysis, never addresses or prompts."""

import itertools
import json
import os
from pathlib import Path
from time import perf_counter_ns as clock

_pending = {}


def emit(record):
    path = Path(os.environ["H20_TRACE_DIR"]) / f"rank-{os.getpid()}.jsonl"
    with path.open("a", encoding="utf8") as out:
        print(json.dumps(record, separators=(",", ":")), file=out)


def runs(local, remote):
    """Candidate spans only. Registration boundaries may prevent NIXL merging."""
    if len(local) != len(remote) or not len(local):
        raise ValueError("invalid descriptor pairing")
    cuts = [0]
    # Use vector operations for the tens of thousands of IDs produced by vLLM.
    if hasattr(local, "dtype"):
        import numpy as np

        brk = (local[1:] != local[:-1] + 1) | (remote[1:] != remote[:-1] + 1)
        cuts.extend((np.flatnonzero(brk) + 1).tolist())
    else:
        cuts.extend(
            i
            for i in range(1, len(local))
            if local[i] != local[i - 1] + 1 or remote[i] != remote[i - 1] + 1
        )
    cuts.append(len(local))
    return [[int(local[i]), int(remote[i]), j - i] for i, j in itertools.pairwise(cuts)]


def submitted(
    handle,
    req,
    remote_req,
    rank,
    peer,
    local,
    remote,
    ld,
    rd,
    begin,
    build,
    submit,
    sent,
):
    try:

        def blocks(ids):
            return [list(map(int, group)) for group in ids]

        if handle in _pending or len(_pending) >= 2048:
            raise RuntimeError("stale transfer handle")
        _pending[handle] = {
            "request": str(req),
            "remote_request": str(remote_req),
            "rank": int(rank),
            "peer": int(peer),
            "begin_ns": begin,
            "build_ns": build,
            "submit_ns": submit,
            "sent_ns": sent,
            "source": blocks(remote),
            "target": blocks(local),
            "descriptors": len(ld),
            "spans": runs(ld, rd),
            "recorded_ns": clock(),
        }
    except Exception as exc:  # noqa: BLE001 - diagnostics must never break a transfer
        print("KV15_TRACE_ERROR", repr(exc), flush=True)


def completed(handle, telemetry, now):
    try:
        row = _pending.pop(handle, None)
        if row is not None:
            row["done_ns"] = now
            for key in ("descCount", "totalBytes", "xferDuration", "postDuration"):
                val = getattr(telemetry, key, None)
                if val is not None:
                    row[key] = int(val)
            emit(row)
    except Exception as exc:  # noqa: BLE001 - diagnostics must never break a transfer
        print("KV15_TRACE_ERROR", repr(exc), flush=True)

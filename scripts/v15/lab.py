"""Offline planning, isolated simulation, and explicitly gated four-H20 measurements."""

import argparse
import contextlib
import os
import shutil
import signal
import sys
import time
import uuid
from pathlib import Path

import evidence
import metrics15
import workers
from design import (
    SUITES,
    build,
    check_id,
    config,
    fingerprint,
    h20,
    job,
    read,
    save,
    trace,
)
from safety import (
    OUT,
    archive,
    device_check,
    guarded,
    lock,
    seal,
    signature,
    validate,
    verified,
)

SCRIPT = str(Path(__file__).resolve())


def make_plan(a):
    if a.cmd == "demo":
        plan = build("probe")
        plan.update(
            suite="demo",
            mock=True,
            groups={
                layout: [
                    job("input", 4, 0.5),
                    job("output", 4, 0.5),
                    job("mixed", 5, 1),
                ]
                for layout in sorted({k for group in SUITES.values() for k in group})
            },
        )
    else:
        if a.nccl and (
            a.suite != "probe"
            or not a.layouts
            or any(not l.startswith("tp2") for l in a.layouts)
        ):
            raise ValueError("force NCCL only in explicit TP2 probes")
        if a.confirm and a.suite == "probe":
            raise ValueError("no confirmations in probes")
        plan = build(
            a.suite, a.cache, a.profile, a.hook, read(a.confirm) if a.confirm else None
        )
        plan["mock"] = False
        if a.layouts:
            if len(set(a.layouts)) != len(a.layouts):
                raise ValueError("duplicate layout")
            plan["groups"] = {k: plan["groups"][k] for k in a.layouts}
        if a.rates:
            if a.suite == "probe" or a.confirm:
                raise ValueError("custom scans only")
            grid = read(a.rates)
            for layout, points in plan["groups"].items():
                shaped = []
                for shape in dict.fromkeys(j["shape"] for j in points):
                    rates = grid.get(shape, [])
                    if (
                        not isinstance(rates, list)
                        or len(rates) > 8
                        or any(
                            type(v) not in (int, float) or not 0 < v <= 32
                            for v in rates
                        )
                        or sorted(set(rates)) != rates
                    ):
                        raise ValueError("grid must increase")
                    shaped.extend(job(shape, r, 60) for r in rates)
                if not shaped:
                    raise ValueError("empty grid")
                plan["groups"][layout] = shaped
        if a.cache != "default" and any(
            "P" not in h20.LAYOUTS[k] for k in plan["groups"]
        ):
            raise ValueError("BLHNC probe requires explicit PD layouts")
    for layout, points in plan["groups"].items():
        for j in points:
            trace(j["shape"], j["rate"], j["seconds"], j["seed"])
        for i in range(len(h20.LAYOUTS[layout])):
            config(layout, i, cache=plan["cache"])
    plan.update(code=signature(), schema=1, nccl=getattr(a, "nccl", False))
    return plan


def skip(history, j):
    scores = [r["fraction"] for r in history if r["shape"] == j["shape"] and r["valid"]]
    return j["tag"] == "point" and len(scores) >= 2 and max(scores[-2:]) < 0.95


def key(layout, i):
    return f"{layout}-{i:03d}"


def previous(root, layout, plan):
    sig = fingerprint(plan)
    if plan["suite"] == "probe":
        folder = verified(root, layout, sig)
        if not folder:
            return {}
        return {
            i: read(folder / key(layout, i) / "point.json")
            for i, _ in enumerate(plan["groups"][layout])
        }
    found = {}
    for i, _ in enumerate(plan["groups"][layout]):
        path = verified(root, key(layout, i), sig)
        if path:
            found[i] = read(path / "point.json")
    return found


def todo(plan, layout, prior):
    history = []
    for i, j in enumerate(plan["groups"][layout]):
        if skip(history, j):
            continue
        if i not in prior:
            return True
        history.append(prior[i])
    return False


@contextlib.contextmanager
def capture(active, label="H20_15"):
    if not active:
        yield
        return
    from torch.cuda import nvtx

    nvtx.range_push(label)
    try:
        yield
    finally:
        nvtx.range_pop()


def child(dest, layout):
    root = dest.parents[1]
    plan = read(root / "plan.json")
    if not plan["mock"] and os.getenv("H20_GPU_OK") != fingerprint(plan):
        raise PermissionError("use run --gpu")
    prior = previous(root, layout, plan)
    history = []
    with workers.workers(plan, layout, dest) as (ports, caps):
        workers.warm(dest, layout, ports, caps, plan["mock"])
        with workers.counters(dest, plan["mock"]), capture(plan["profile"]):
            for i, j in enumerate(plan["groups"][layout]):
                if skip(history, j):
                    continue
                if i in prior:
                    history.append(prior[i])
                    continue
                name = key(layout, i)
                path = dest / name
                path.mkdir()
                print(name, j, flush=True)
                save(
                    root / "progress.json",
                    {"layout": layout, "index": i, "point": j, "start": time.time()},
                )
                save(
                    path / "start.json",
                    {"unix_ns": time.time_ns(), "perf_ns": time.perf_counter_ns()},
                )
                with capture(plan["profile"], "v15_" + j["tag"]):
                    result = workers.run_trial(
                        path, layout, ports, caps, j, plan["mock"]
                    )
                save(
                    path / "stop.json",
                    {"unix_ns": time.time_ns(), "perf_ns": time.perf_counter_ns()},
                )
                history.append(result)
                if plan["suite"] != "probe":
                    seal(root, name, path, fingerprint(plan))
    if plan["mock"]:
        return
    roles = h20.LAYOUTS[layout]
    logs = [
        (dest / f"worker-{i}.log").read_text(errors="replace")
        for i in range(len(roles))
    ]
    if plan["cache"] in ("blhnc", "blhnc_row") and any(
        "Detected kv cache layout BLHNC" not in log for log in logs
    ):
        raise RuntimeError("unverified BLHNC layout")
    if plan["cache"] == "blhnc_row" and any(
        "Enabled whole-row GQA NIXL region" not in log
        for role, log in zip(roles, logs)
        if role != "M"
    ):
        raise RuntimeError("unverified whole-row GQA NIXL region")
    if plan["hook"] and "P" in roles:
        if any("KV15_TRACE_ERROR" in log for log in logs):
            raise RuntimeError("incomplete hook output")
        rows = evidence.reduce_hooks(dest / "hooks")
        evidence.match_hooks(dest, rows, layout)
        rank_count = 2 if layout.startswith("tp2") else 1
        expected = sum(row["offered"] for row in history) + roles.count(
            "P"
        ) * roles.count("D")
        if len({r["process"] for r in rows}) != rank_count * roles.count("D") or any(
            sum(r["rank"] == i for r in rows) != expected for i in range(rank_count)
        ):
            raise RuntimeError("missing or extra per-rank transfers")
        if any(r["bytes"] is None or r["reported"] is None for r in rows):
            raise ValueError("missing descriptor telemetry")


def execute(root, plan, deadline):
    sig = fingerprint(plan)
    pending = [k for k in plan["groups"] if todo(plan, k, previous(root, k, plan))]
    if pending and not plan["mock"]:
        info = validate(workers.client(), prechecked=True)
        save(root / "environment.json", info)
        if info["free_GiB"] < (12 if plan["profile"] else 3):
            raise ValueError("insufficient disk")
        if plan["profile"] and not shutil.which("nsys"):
            raise ValueError("nsys missing")
        os.environ["H20_GPU_OK"] = sig
        pre = root / "attempts" / ("device-" + uuid.uuid4().hex[:10])
        pre.mkdir()
        guarded(
            [sys.executable, SCRIPT, "_device", str(pre)],
            pre / "check.log",
            min(deadline, time.monotonic() + 240),
        )
    rows = []
    for layout in plan["groups"]:
        if layout in pending:
            dest = root / "attempts" / (layout + "-" + uuid.uuid4().hex[:10])
            dest.mkdir()
            print("start", dest, flush=True)
            cmd = [sys.executable, SCRIPT, "_child", str(dest), layout]
            if plan["profile"]:
                cmd = [
                    "nsys",
                    "profile",
                    "--trace=cuda,nvtx",
                    "--sample=none",
                    "--cpuctxsw=none",
                    "--capture-range=nvtx",
                    "--nvtx-capture=H20_15",
                    "--capture-range-end=stop",
                    "--output=" + str(dest / "trace"),
                ] + cmd
            guarded(cmd, dest / "run.log", deadline)
            if plan["profile"]:
                db = dest / "trace.sqlite"
                guarded(
                    [
                        "nsys",
                        "export",
                        "--type=sqlite",
                        "--output=" + str(db),
                        str(dest / "trace.nsys-rep"),
                    ],
                    dest / "export.log",
                    deadline,
                )
                data = evidence.timeline(db)
                save(dest / "timeline.json", data)
                if plan["nccl"] and not any(r["nccl_named_kernels"] for r in data):
                    raise ValueError("NCCL identification failed")
                for j in plan["groups"][layout]:
                    save(
                        dest / (j["tag"] + ".timeline.json"),
                        evidence.timeline(db, "v15_" + j["tag"]),
                    )
                if "P" in h20.LAYOUTS[layout] and not any(r["peer_ns"] for r in data):
                    raise ValueError("missing peer copies")
            if plan["suite"] == "probe":
                seal(root, layout, dest, sig)
        prior = previous(root, layout, plan)
        if todo(plan, layout, prior):
            raise RuntimeError("missing evidence")
        history = []
        for i, j in enumerate(plan["groups"][layout]):
            if not skip(history, j):
                history.append(prior[i])
        rows.extend(history)
    metrics15.report(
        root,
        rows,
        {
            "simulation": plan["mock"],
            "signature": sig,
            "suite": plan["suite"],
            "nccl": plan["nccl"],
            "profile": plan["profile"],
            "hook": plan["hook"],
            "cache": plan["cache"],
        },
    )
    return len(rows), pending


def main():
    if sys.argv[1:2] == ["_child"]:
        return child(Path(sys.argv[2]), sys.argv[3])
    if sys.argv[1:2] == ["_device"]:
        if not os.getenv("H20_GPU_OK"):
            raise PermissionError("use run --gpu")
        return device_check(Path(sys.argv[2]))
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    for mode in ("plan", "run", "demo"):
        p = sub.add_parser(mode)
        if mode != "plan":
            p.add_argument("id", type=check_id)
            p.add_argument(
                "--minutes",
                type=int,
                required=mode == "run",
                default=6,
                choices=range(1, 181),
                metavar="1..180",
            )
        if mode != "demo":
            p.add_argument("--suite", choices=SUITES, required=True)
            p.add_argument("--layouts", nargs="+")
            p.add_argument("--nccl", action="store_true")
            p.add_argument("--hook", action="store_true")
            p.add_argument("--profile", action="store_true")
            p.add_argument(
                "--cache", choices=["default", "blhnc", "blhnc_row"], default="default"
            )
            p.add_argument("--confirm", type=Path)
            p.add_argument("--rates", type=Path)
        if mode == "run":
            p.add_argument("--gpu", required=True, action="store_true")
    a = parser.parse_args()
    if a.cmd == "check":
        with lock():
            return validate(workers.client())
    plan = make_plan(a)
    if a.cmd == "plan":
        for k, v in plan["groups"].items():
            print(k, len(v), "points", sum(j["seconds"] for j in v), "offered seconds")
        return

    def interrupt(*args):
        raise InterruptedError(
            "wall time exceeded"
            if args[0] == signal.SIGALRM
            else "operator stopped run"
        )

    signal.signal(signal.SIGTERM, interrupt)
    with lock():
        root = OUT / a.id
        for d in ("receipts", "attempts"):
            (root / d).mkdir(exist_ok=True, parents=True)
        manifest = root / "plan.json"
        if manifest.exists() and read(manifest) != plan:
            raise ValueError("changed recipe or source, choose a new id")
        save(manifest, plan)
        state = {
            "status": "running",
            "start": time.time(),
            "mock": plan["mock"],
            "minutes": a.minutes,
            "pid": os.getpid(),
        }
        save(root / "status.json", state)
        try:
            signal.signal(signal.SIGALRM, interrupt)
            signal.alarm(a.minutes * 60)
            n, touched = execute(root, plan, time.monotonic() + a.minutes * 60)
            state.update(status="complete", points=n, launched=touched)
        except BaseException as e:
            state.update(status="stopped", error=str(e))
            raise
        finally:
            signal.alarm(0)
            state.update(end=time.time())
            save(root / "status.json", state)
            archive(root)
            print(state, flush=True)


if __name__ == "__main__":
    main()

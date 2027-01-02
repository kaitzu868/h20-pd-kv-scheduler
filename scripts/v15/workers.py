"""Isolated vLLM workers. GPU path is explicit and all clients use loopback."""

import contextlib
import os
import shutil
import socket
import subprocess as sp
import sys
import time
import urllib.request

from design import CORE, HERE, ROOT, config, h20, pair_prep, save, trace

# isort: split
import audit
import campaign
from metrics15 import reduce_trial

LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def stop(procs):
    for p in procs:
        if p.poll() is None:
            p.terminate()
    until = time.monotonic() + 20
    for p in procs:
        try:
            p.wait(timeout=max(0.1, until - time.monotonic()))
        except sp.TimeoutExpired:
            p.kill()
            p.wait(timeout=10)


def launch(cmd, env, log):
    with log.open("xb") as f:
        return sp.Popen(cmd, env=env, stdout=f, stderr=sp.STDOUT)


def fetch(port, path):
    with LOCAL.open(f"http://127.0.0.1:{port}/{path}", timeout=3) as response:
        return response.read()


def inspect_ports(roles):
    for i in range(len(roles)):
        for port in [8000 + i, 5600 + i] if "P" in roles else [8000 + i]:
            with socket.socket() as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind(("127.0.0.1", port))
                s.listen()


@contextlib.contextmanager
def workers(plan, layout, dest):
    roles = h20.LAYOUTS[layout]
    mock = plan["mock"]
    procs, servers, ports = [], [], []
    try:
        if mock:
            import fixture

            for role in roles:
                servers.append(fixture.start(role))
            yield [s.server_port for s in servers], [210432] * len(roles)
            return
        inspect_ports(roles)
        help_text = h20.cli_help()
        if plan["hook"]:
            (dest / "hooks").mkdir()
        for i, role in enumerate(roles):
            settings, cmd = config(layout, i, help_text, plan["cache"], plan["nccl"])
            env = dict(os.environ)
            for k in (
                "VLLM_KV_CACHE_LAYOUT",
                "H20_WHOLE_ROW_GQA",
                "H20_TRACE_DIR",
                "VLLM_NIXL_SIDE_CHANNEL_PORT",
            ):
                env.pop(k, None)
            needs_overlay = (role == "D" and plan["hook"]) or (
                role != "M" and plan["cache"] == "blhnc_row"
            )
            if role == "D" and plan["hook"]:
                settings["H20_TRACE_DIR"] = str(dest / "hooks")
            if needs_overlay:
                env["PYTHONPATH"] = os.pathsep.join(
                    [str(HERE / "overlay"), str(HERE)]
                    + [v for v in [env.get("PYTHONPATH")] if v]
                )
            save(dest / f"launch-{i}.json", {"cmd": cmd, "overrides": settings})
            env.update(settings, PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1")
            procs.append(launch(cmd, env, dest / f"worker-{i}.log"))
            ports.append(8000 + i)
        until = time.monotonic() + 480
        pending = set(ports)
        while pending:
            if any(p.poll() is not None for p in procs) or time.monotonic() > until:
                raise RuntimeError(
                    "engine startup failed or timed out, inspect worker logs"
                )
            for port in list(pending):
                try:
                    fetch(port, "health")
                    pending.remove(port)
                except OSError:
                    pass
            if pending:
                time.sleep(2)
        if plan["cache"] in ("blhnc", "blhnc_row") and any(
            "Detected kv cache layout BLHNC"
            not in (dest / f"worker-{i}.log").read_text(errors="replace")
            for i in range(len(roles))
        ):
            raise ValueError("engine did not confirm BLHNC")
        if plan["cache"] == "blhnc_row" and any(
            "Enabled whole-row GQA NIXL region"
            not in (dest / f"worker-{i}.log").read_text(errors="replace")
            for i, role in enumerate(roles)
            if role != "M"
        ):
            raise ValueError("engine did not confirm whole-row GQA NIXL region")
        caps = [
            campaign.capacity((dest / f"worker-{i}.log").read_text(errors="replace"))
            for i in range(len(roles))
        ]
        save(dest / "capacity.json", caps)
        yield ports, caps
    finally:
        stop(procs)
        for s in servers:
            s.shutdown()
            s.server_close()


def snapshot(path, ports, label, mock):
    place = path / label
    place.mkdir()
    for attempt in range(20):
        raw = [fetch(port, "metrics") for port in ports]
        for i, data in enumerate(raw):
            (place / f"worker-{i}.prom").write_bytes(data)
        if all(
            all(audit.parse(x.decode()).get(k) == 0 for k in audit.GAUGES) for x in raw
        ):
            if not mock:
                pair_prep.link_snapshot(path, label)
            return
        time.sleep(1)
    raise RuntimeError("workers failed to drain")


def links(path, layout):
    sys.path.insert(0, str(ROOT / "scripts/experiments/p3_layout"))
    from p3_transport import counters

    pre, post = [
        counters((path / f"nvlink-{label}.txt").read_bytes())
        for label in ("before", "after")
    ]
    if (
        len(pre) != 144
        or pre.keys() != post.keys()
        or any(post[k] < v for k, v in pre.items())
    ):
        return {"state": "unavailable_or_reset"}
    delta = {
        str(i): {
            way: sum(post[k] - v for k, v in pre.items() if k[0] == i and k[2] == way)
            for way in ("Rx", "Tx")
        }
        for i in range(4)
    }
    return {
        "state": "all_traffic_including_collectives"
        if layout.startswith("tp2")
        else "device_total",
        "KiB": delta,
    }


def client():
    return os.environ.get("H20_CLIENT", sys.executable)


def run_trial(path, layout, ports, caps, j, mock, edge=None):
    t = trace(j["shape"], j["rate"], j["seconds"], j["seed"])
    roles = h20.LAYOUTS[layout]
    p = [i for i, r in enumerate(roles) if r == "P"]
    d = [i for i, r in enumerate(roles) if r != "P"]
    if edge is not None:
        p, d = edge
    save(path / "trace.json", t)
    req_timeout_ms = 300000 if j["shape"] == "output" else 120000
    proc_timeout_s = j["seconds"] + (360 if j["shape"] == "output" else 150)
    cmd = [
        client(),
        str(CORE / "bench.py"),
        "run",
        str(path / "trace.json"),
        str(path / "result"),
        "--model",
        "qwen32-fp8",
        "--policy",
        "shortest",
        "--timeout-ms",
        str(req_timeout_ms),
        "--decoders",
        *[str(ports[i]) for i in d],
        "--kv-tokens",
        *[str(caps[i]) for i in d],
    ]
    if p:
        cmd += ["--prefills", *[str(ports[i]) for i in p]]
    if not mock:
        time.sleep(1)
    if edge is None:
        snapshot(path, ports, "before", mock)
    with (path / "client.log").open("xb") as f:
        sp.run(cmd, stdout=f, stderr=sp.STDOUT, timeout=proc_timeout_s, check=True)
    if edge is not None:
        return
    snapshot(path, ports, "after", mock)
    if not mock:
        save(path / "links.json", links(path, layout))
    result = reduce_trial(path, layout, j, mock)
    save(path / "point.json", result)
    if not result["valid"]:
        raise RuntimeError("sampling coverage or client lateness invalid")
    return result


def warm(dest, layout, ports, caps, mock):
    from design import job

    roles = h20.LAYOUTS[layout]
    # Every edge must transfer a short test request before measurement.
    ps = [[i] for i, r in enumerate(roles) if r == "P"] or [[]]
    ds = [[i] for i, r in enumerate(roles) if r != "P"]
    for p in ps:
        for d in ds:
            path = dest / f"edge-{p[0] if p else 'm'}-{d[0]}"
            path.mkdir()
            run_trial(
                path, layout, ports, caps, job("mixed", 1, 1, 42, "edge"), mock, (p, d)
            )
    snapshot(dest, ports, "ready", mock)


@contextlib.contextmanager
def counters(dest, mock):
    procs = []
    try:
        if not mock:
            fields = "timestamp,index,utilization.gpu,utilization.memory,memory.used,power.draw,clocks.sm"
            procs.append(
                launch(
                    [
                        "nvidia-smi",
                        "--query-gpu=" + fields,
                        "--format=csv,nounits",
                        "-lms",
                        "500",
                    ],
                    os.environ,
                    dest / "gpu.csv",
                )
            )
            if shutil.which("dcgmi") and os.environ.get("H20_DCGM") == "1":
                procs.append(
                    launch(
                        [
                            "dcgmi",
                            "dmon",
                            "-e",
                            "1002,1004,1005,1011,1012",
                            "-d",
                            "500",
                        ],
                        os.environ,
                        dest / "dcgm.log",
                    )
                )
        yield
    finally:
        if procs:
            save(
                dest / "samplers.json",
                [{"program": p.args[0], "exit_before_stop": p.poll()} for p in procs],
            )
        stop(procs)

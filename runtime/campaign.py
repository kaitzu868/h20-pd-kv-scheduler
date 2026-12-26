"""Immutable experiment recipes, validated per-trial receipts and Linux workers."""
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess as sp
import sys
import time
import urllib.request
from datetime import datetime, timezone

import h20
import funnel
from audit import audit, parse, GAUGES
from bench import compare
from workload import make_trace, validate

BASE = Path(__file__).resolve().parent
SOURCES = ("campaign.py", "manage.py", "h20.py", "audit.py", "bench.py",
           "pd_router.py", "replay.py", "simulate.py", "workload.py", "sampling.py", "funnel.py",
           "report.py")
POLICIES = {"shortest": ("shortest", False), "route": ("kv", False),
            "admit": ("shortest", True), "both": ("kv", True), "backfill": ("kv", True),
            "global_backfill": ("kv", True)}
PRESETS = ("offline", "single", "pair", "paircheck", "four", "tp2", "calibrate", "coarse", "fine", "p3", "p4", "p5")


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read(path):
    return path.read_text(encoding="utf8")


def load(path):
    return json.loads(read(path))


def write(path, obj):
    """One writer per file. Readers never see half a JSON document."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with tmp.open("w", encoding="utf8") as f:
        f.write(obj if isinstance(obj, str) else json.dumps(obj, indent=2, ensure_ascii=False))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for data in iter(lambda: f.read(1024 * 1024), b""):
            h.update(data)
    return h.hexdigest()


def recipe(preset, traces, repeat, batch, model, reference=None, config=None):
    if preset not in PRESETS or not 1 <= repeat <= 100:
        raise ValueError("invalid preset or repeat")
    config = config or dict(seqs=64, kv_gib=0, base_rps=None, winner=None, multi=None,
                            critical_pct=100, long_prompt=8192, c2=False)
    if preset == "p5":
        from p5 import suite
        return suite(traces, repeat, batch, model, reference, config)
    if preset == "p4":
        from p4 import suite
        return suite(traces, repeat, batch, model, reference, config)
    if preset == "p3":
        from p3 import suite
        return suite(traces, repeat, batch, model, reference, config)
    specs = {}
    if preset in ("coarse", "fine"):
        if traces or repeat != 1:
            raise ValueError("funnel stages generate their own seeds; omit traces and repeat")
        layout_list, specs = funnel.design(preset, config)
    else:
        if not traces or len(set(traces)) != len(traces):
            raise ValueError("provide distinct trace names")
        if (config["base_rps"] is not None or config["winner"] or config["multi"]
                or config["critical_pct"] != 100 or config["long_prompt"] != 8192
                or (config["c2"] and preset != "four")):
            raise ValueError("invalid funnel options for this preset")
        layout_list = {"offline": ["offline"], "single": ["single"], "pair": ["pair"], "paircheck": ["pair"],
                       "calibrate": ["mixed"],
                       "four": ["mixed", "1p3d", "2p2d", "3p1d"],
                       "tp2": ["tp2-mixed", "tp2-pd"]}[preset]
    files = list(SOURCES)
    if preset == "paircheck":
        if not reference or traces != ["smoke"] or repeat != 1 or config["kv_gib"]:
            raise ValueError("paircheck needs a P1 reference and one smoke trace at normal capacity")
        from pair_prep import check_reference
        check_reference(Path(reference), config["seqs"], batch)
        files += ["pair_probe.py", "pair_prep.py", "pair_manifest.json", "activate-h20.sh",
                  str(Path(reference).resolve() / "reference.json")]
    for name in sorted(set(traces + ["smoke"])):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
            raise ValueError("use a trace name under traces/ without extension")
        path = "traces/" + name + ".json"
        validate(load(BASE / path))
        files.append(path)
    tasks = []
    for layout in layout_list:
        variants = (["clean", "faults"] if preset == "offline" else
                    funnel.variants(layout, config["c2"]) if layout in (*funnel.MULTI, "3p1d") else
                    ["shortest", "admit"] if layout == "tp2-pd" else ["shortest"])
        for iteration in range(1, repeat + 1):
            for name in (specs or traces):
                for variant in variants:
                    label = f"{layout}_{name}_{variant}_{iteration:02d}"
                    tasks.append(dict(id=label, layout=layout, trace=name,
                                      variant=variant, repeat=iteration))
    if reference:
        if preset not in ("pair", "paircheck") or "smoke" not in traces:
            raise ValueError("reference requires pair with smoke")
        ref = Path(reference)
        for f in ("summary.json", "trace.json", "params.json", "requests.jsonl"):
            files.append(str(ref.resolve() / f))
        if load(ref / "trace.json") != load(BASE / "traces/smoke.json"):
            raise ValueError("single reference must use the same smoke trace")
        compare(ref, ref)
    return dict(preset=preset, model=model, batch=batch, repeat=repeat, traces=traces,
                reference=reference, config=config, specs=specs,
                gpus={"offline": 0, "single": 1, "pair": 2, "paircheck": 2}.get(preset, 4),
                files={p: digest(BASE / p) for p in files}, tasks=tasks)


def fingerprint(plan):
    return hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()


def artifacts(path):
    return {p.relative_to(path).as_posix(): digest(p)
            for p in sorted(path.rglob("*")) if p.is_file()}


def check_run(task, path, trace):
    summary = load(path / "summary.json")
    count = len(trace["requests"])
    if task["layout"] == "offline":
        valid = (summary["mode"] == "CPU simulation" and summary["requests"] == count
                 and not any(summary["remaining_blocks"])
                 and sum(summary["states"].values()) == count
                 and len(read(path / "events.jsonl").splitlines()) == summary["events"])
    else:
        ids = set()
        for line in read(path / "requests.jsonl").splitlines():
            row = json.loads(line)
            if row["id"] in ids or row["status"] not in ("ok", "queue_timeout", "rejected"):
                raise ValueError("duplicate or failed request")
            ids.add(row["id"])
        stats = summary["metrics"]["all"]
        valid = (summary["complete"] and summary["mode"] == "http"
                 and not any(summary["unresolved_blocks"]) and stats["offered"] == count
                 and stats["states"].get("ok", 0) > 0
                 and ids == {r["id"] for r in trace["requests"]}
                 and load(path / "trace.json") == trace and load(path / "run.json")["end_utc"]
                 and load(path / "params.json")["policy"] == POLICIES[task["variant"]][0]
                 and load(path / "params.json").get("backfill", False) == (task["variant"] in ("backfill","global_backfill"))
                 and load(path / "params.json").get("global_protect", False) == (task["variant"] == "global_backfill")
                 and load(path / "params.json")["admission"] == POLICIES[task["variant"]][1])
        if task["trace"] == "smoke" and stats["states"] != {"ok": count}:
            valid = False
    if not valid:
        raise ValueError(f"invalid output: {path}")


def accepted(root, task, fp):
    try:
        record = load(root / "receipts" / (task["id"] + ".json"))
        path = root / "attempts" / record["attempt"] / task["id"]
        if (record["fingerprint"] != fp or not record["artifacts"]
                or "result/summary.json" not in record["artifacts"]):
            return False
        if artifacts(path) != record["artifacts"]:
            return False
        if task.get("suite"):
            from p3 import verified_stage
            return verified_stage(root, task["id"], load(path/"result/summary.json"))
        return True
    except (OSError, KeyError, ValueError, TypeError):
        return False


def capacity(text):
    clean = re.sub(r"\x1b\[[0-9;]*m", "", text)
    matches = re.findall(r"GPU KV cache size:\s*([0-9,]+)\s+tokens", clean, re.I)
    if not matches:
        raise ValueError("GPU KV cache size missing in worker log")
    return min(int(x.replace(",", "")) for x in matches)


def stop_workers(workers):
    for child in workers:
        if child.poll() is None:
            child.terminate()
    until = time.monotonic() + 20
    for child in workers:
        try:
            child.wait(timeout=max(.1, until - time.monotonic()))
        except sp.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)


def launch(plan, layout, folder, workers):
    roles = h20.LAYOUTS[layout]
    ports = [8000 + i for i in range(len(roles))]
    side = [5600+i for i in range(len(roles))] if "P" in roles else []
    for port in ports + side:
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(("127.0.0.1", port))
            probe.listen()
    paths = []
    help_text = h20.cli_help()
    for i, role in enumerate(roles):
        file = folder / f"worker-{i}.log"
        paths.append(file)
        env, cmd = h20.worker(layout, i, plan["model"], help_text, plan["batch"],
                              plan["config"]["seqs"], plan["config"]["kv_gib"])
        if plan["preset"] == "paircheck":
            from pair_prep import configure
            configure(env, cmd)
        if plan.get("p3_stage"):
            from p3 import configure
            configure(env, cmd)
        write(folder / f"launch-{i}.json", dict(env=env, argv=cmd))
        with file.open("xb") as f:
            workers.append(sp.Popen(cmd, env={**os.environ, **env, "PYTHONUNBUFFERED": "1"},
                                    stdout=f, stderr=sp.STDOUT))
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    pending = set(ports)
    while pending:
        if any(p.poll() is not None for p in workers):
            raise RuntimeError("worker exited at startup; inspect worker logs")
        for port in list(pending):
            try:
                with opener.open(f"http://127.0.0.1:{port}/health", timeout=2) as response:
                    if response.status == 200:
                        pending.remove(port)
            except OSError:
                pass
        if pending:
            time.sleep(2)
    decoders = [p for p, role in zip(ports, roles) if role != "P"]
    args = ["--decoders", *map(str, decoders), "--kv-tokens",
            *[str(capacity(read(paths[p - 8000]))) for p in decoders]]
    if "P" in roles:
        args += ["--prefills", *[str(p) for p, role in zip(ports, roles) if role == "P"]]
    if layout.startswith("tp2"):
        args += ["--model", "qwen32-bf16"]
    return args


def snapshot(layout, dest):
    # Wait for the previous batch to drain before accepting any snapshot.
    for n in range(12):
        time.sleep(2)
        path = dest.with_name(dest.name + f"-sample-{n}")
        h20.metrics(layout, path)
        gauges = [parse(read(p)) for p in path.glob("*.prom")]
        if gauges and all(m.get(k) == 0 for m in gauges for k in GAUGES[:2]):
            path.rename(dest)
            return
    raise RuntimeError("workers not idle or required gauges unavailable")


def run_client(client, trace, dest, variant, args):
    policy, admission = POLICIES[variant]
    cmd = [client, "bench.py", "run", trace, str(dest), *args, "--policy", policy]
    if admission:
        cmd.append("--admission")
    if variant in ("backfill", "global_backfill"):
        cmd.append("--backfill")
    if variant == "global_backfill":
        cmd.append("--global-protect")
    print("EXEC", *cmd, flush=True)
    sp.run(cmd, check=True)


def execute(root, attempt, parent=None):
    plan = load(root / "plan.json")
    if plan["preset"] in ("p3", "p4", "p5"):
        from p3 import execute_suite
        return execute_suite(root, attempt, plan)
    fp = fingerprint(plan)
    folder = root / "attempts" / attempt
    client = str(BASE / ".client/bin/python")
    live = folder / "live.json"
    paircheck = plan["preset"] == "paircheck"

    def step(stage, task="", activity=""):
        write(live, dict(stage=stage, task=task, time=utc(), activity=activity))
        if parent:
            write(parent/"live.json", dict(stage=root.name + "/" + stage, task=task,
                  time=utc(), activity=activity, substage=root.name))
        print(utc(), stage, task, flush=True)

    remaining = [t for t in plan["tasks"] if not accepted(root, t, fp)]
    if not remaining:
        return
    if plan["specs"]:
        (folder / "traces").mkdir()
        for name, spec in plan["specs"].items():
            write(folder / "traces" / (name + ".json"), make_trace(**spec))
    if plan["gpus"] and not parent:
        step("preflight")
        os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", VLLM_NO_USAGE_STATS="1")
        sp.run([client, "-c", "import httpx"], check=True)
        if paircheck:
            from pair_prep import device_info, link_snapshot, prepare
            device_info(folder)
            prepare(Path(plan["model"]))
        with (folder / "versions.txt").open("w") as f:
            sp.run([sys.executable, "-c",
                    "import importlib.metadata as m; print(*sorted(d.name+'=='+d.version for d in m.distributions()),sep=chr(10))"],
                   stdout=f, check=True)
        check_layout = next((t["layout"] for t in remaining if "P" in h20.LAYOUTS[t["layout"]]),
                            remaining[0]["layout"])
        # Release CUDA contexts and temporary P2P buffers before starting vLLM.
        sp.run([sys.executable, "-u", "h20.py", "check", check_layout,
                "--model", plan["model"], "--batch", str(plan["batch"]),
                "--seqs", str(plan["config"]["seqs"]),
                "--kv-gib", str(plan["config"]["kv_gib"])], check=True)
    for layout in dict.fromkeys(t["layout"] for t in remaining):
        workers = []
        try:
            if plan["gpus"]:
                group = folder / layout
                group.mkdir()
                step("starting", layout, layout + "/worker-*.log")
                args = launch(plan, layout, group, workers)
                if plan.get("p3_stage") == "pilot":
                    from p4 import check_capacity
                    check_capacity(args)
                if plan.get("p3_stage") == "locality":
                    from p5 import check_capacity
                    check_capacity(args, plan)
                if parent:
                    args += ["--timeout-ms", "180000"]
                step("warmup", layout)
                run_client(client, "traces/smoke.json", group / "warm", "shortest", args)
                check_run(dict(layout=layout, trace="smoke", variant="shortest"), group / "warm",
                          load(BASE / "traces/smoke.json"))
                if parent and "P" in h20.LAYOUTS[layout]:
                    from p3 import probe_routes
                    step("edge-check", layout)
                    probe_routes(layout, group, client, args)
            for task in [t for t in remaining if t["layout"] == layout]:
                if plan.get("p3_stage") in ("pilot", "locality") and not task["probe"]:
                    if plan["p3_stage"] == "locality":
                        from p5 import gate
                    else:
                        from p4 import gate
                    decision = gate(root, plan)
                    write(folder/"gate.json",decision)
                    if not decision["proceed"]:
                        print(plan["p3_stage"], "PROBE_ONLY", decision, flush=True)
                        break
                name = task["id"]
                dest = folder / name
                dest.mkdir()
                trace = Path("traces") / (task["trace"] + ".json")
                if plan["specs"]:
                    trace = folder / trace
                trace = str(trace)
                result = dest / "result"
                step("running", name, name + "/result/requests.jsonl")
                if not plan["gpus"]:
                    cmd = [sys.executable, "bench.py", "simulate", trace, str(result)]
                    if task["variant"] == "clean":
                        cmd.append("--clean")
                    sp.run(cmd, check=True)
                else:
                    snapshot(layout, dest / "before")
                    if parent:
                        from pair_prep import link_snapshot
                        link_snapshot(dest, "before")
                    if paircheck:
                        link_snapshot(dest, "before")
                    run_client(client, trace, result, task["variant"], args)
                    if paircheck or parent:
                        link_snapshot(dest, "after")
                    snapshot(layout, dest / "after")
                    if any(p.poll() is not None for p in workers):
                        raise RuntimeError("worker died during measurement")
                    if parent:
                        from p3 import audit_trial
                        audit_trial(layout, dest)
                    if layout in ("pair", "tp2-pd"):
                        rep = audit(dest / "before", dest / "after")
                        write(dest / "audit.json", rep)
                        if paircheck:
                            write(dest / "compare.json", compare(plan["reference"], result))
                            write(dest / "repeat.json", compare(group / "warm", result))
                        if not rep["counter_checks_passed"]:
                            raise RuntimeError("NIXL audit requires review")
                step("validating", name)
                expected = (make_trace(**plan["specs"][task["trace"]]) if plan["specs"]
                            else load(Path(trace)))
                check_run(task, result, expected)
                if plan["reference"] and task["trace"] == "smoke":
                    accuracy = compare(plan["reference"], result)
                    write(dest / "compare.json", accuracy)
                    if paircheck:
                        from pair_prep import transport_report
                        write(dest / "transport.json", transport_report(group))
                        step("recovery", name, name + "/recovery/events.jsonl")
                        sp.run([client, "-u", "pair_probe.py", str(dest / "recovery")],
                               check=True, timeout=240)
                        if (any(p.poll() is not None for p in workers)
                                or not (dest / "recovery/passed.json").is_file()):
                            raise RuntimeError("incomplete pair recovery checks")
                        if load(dest / "repeat.json")["mismatches"]:
                            raise RuntimeError("pair output differs between warmup and replay")
                    if accuracy["mismatches"]:
                        raise RuntimeError("greedy token mismatch; inspect compare.json")
                if any(digest(BASE / f) != expected for f, expected in plan["files"].items()):
                    raise ValueError("inputs changed while running")
                write(root / "receipts" / (name + ".json"),
                      dict(attempt=attempt, fingerprint=fp, finished=utc(), artifacts=artifacts(dest)))
                with (folder / "completed.jsonl").open("a", encoding="utf8") as log:
                    print(json.dumps(dict(task=name, finished=utc())), file=log)
                step("saved", name)
        except Exception:
            if parent and workers:
                from pair_prep import failure_snapshot
                failure_snapshot(group, 4, group)
            if paircheck and workers:
                from pair_prep import failure_snapshot
                failure_snapshot(folder)
            raise
        finally:
            if workers:
                step("draining", layout)
                stop_workers(workers)
    step("finished")

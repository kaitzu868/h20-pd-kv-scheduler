"""Detached Linux experiment supervisor. Never powers off unless armed for this launch."""
import argparse
import errno
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess as sp
import sys
import time
import traceback
import uuid
import funnel

from campaign import (BASE, PRESETS, accepted, execute, fingerprint, load, read,
                      recipe, utc, write)


def lock():
    import fcntl
    file = (Path.home() / ".h20-campaign.lock").open("a")
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        file.close()
        raise RuntimeError("another campaign owns the worker lock")
    return file


def proc_start(pid):
    try:
        fields = read(Path(f"/proc/{pid}/stat")).rsplit(")", 1)[1].split()
        return None if fields[0] == "Z" else fields[19]
    except (OSError, IndexError):
        return None


def armed(host, plan):
    if not host:
        return False
    if (not plan["gpus"] or os.geteuid() != 0 or host != socket.gethostname()
            or not host.startswith("autodl-container-")
            or not BASE.is_relative_to("/root/autodl-tmp")
            or not any(Path("/dev").glob("nvidia[0-9]*"))
            or not Path("/usr/bin/shutdown").is_file()):
        raise ValueError("refusing poweroff: need explicit current AutoDL GPU host, root and data disk")
    return True


def note(root, event, **fields):
    with (root / "history.jsonl").open("a", encoding="utf8") as f:
        f.write(json.dumps({"time": utc(), "event": event, **fields}, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


def session(root):
    name = read(root / "current").strip()
    return root / "attempts" / name


def update(root, folder, data):
    write(folder / "status.json", data)
    lines = [f"# 实验进度 · {root.name}", "",
             f"本次运行 {folder.name}，状态 {data['state']}，更新 {data['updated']}。",
             f"任务进度 {len(data['done'])}/{data['total']}，当前步骤 {data['stage']} {data['task']}。",
             f"本次使用 {data['gpus']} 张 GPU，已运行 {data['elapsed_s']} 秒。", "",
             f"关机保护 {data['power']}，总时限 {data['limit_s']} 秒，"
             f"无进展时限 {data['idle_s']} 秒。", "",
             f"日志目录 attempts/{folder.name}/，历史记录 history.jsonl。", "",
             "## 各组状态", ""]
    done = set(data["done"])
    if data.get("substage"):
        sub = data["substage"]
        lines.append(f"当前阶段 {sub['name']} 已写入 {sub['receipts']}/{sub['total']} 份收据。")
    for t in load(root / "plan.json")["tasks"]:
        label = ("DONE" if t["id"] in done else
                 data["state"] if t["id"] == data["task"] else "PENDING")
        lines.append(f"- {label}  {t['id']}")
    write(root / "progress.md", "\n".join(lines) + "\n")


def kill_group(process):
    # Only the new session created by this supervisor is in scope.
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            break
        until = time.monotonic() + (6 if sig == signal.SIGTERM else 1)
        while time.monotonic() < until:
            process.poll()
            try:
                os.killpg(process.pid, 0)
            except ProcessLookupError:
                break
            time.sleep(.1)
        else:
            continue
        break
    process.wait(timeout=3)


def poweroff(folder, host, plan):
    if (folder / "DISARM").exists():
        return "cancelled"
    if not armed(host, plan):
        return "disabled"
    # Exclusive claim prevents repeated calls even if a helper is invoked again.
    with (folder / "shutdown.requested").open("x") as f:
        print(utc(), host, file=f)
        f.flush()
        os.fsync(f.fileno())
    os.sync()
    if (folder / "DISARM").exists():
        return "cancelled"
    command = ["/usr/bin/shutdown", "-h", "now"]
    try:
        sp.run(command, check=True, timeout=20)
    except OSError as exc:
        # AutoDL also ships an executable shell script without a shebang.
        # Only ENOEXEC means no shutdown program was actually started.
        if exc.errno != errno.ENOEXEC:
            raise
        if (folder / "DISARM").exists() or not armed(host, plan):
            return "cancelled"
        sp.run(["/bin/bash", *command], check=True, timeout=20)
    return "requested"


def supervise(root, name, fd):
    os.fstat(fd)  # inherited instance lock, lives for the entire supervisor session
    folder = root / "attempts" / name
    plan = load(root / "plan.json")
    cfg = load(folder / "launch.json")
    fp = fingerprint(plan)
    host = cfg["host"]
    started = time.monotonic()
    last_progress = started
    previous = None
    child = None
    live = {}
    result = "FAILED"
    valid = set()
    last_write = 0
    signalled = False

    def on_stop(*_):
        nonlocal signalled
        signalled = True

    signal.signal(signal.SIGTERM, on_stop)
    signal.signal(signal.SIGINT, on_stop)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    state = dict(attempt=name, guard_pid=os.getpid(), guard_birth=proc_start(os.getpid()),
                 started=utc(), total=len(plan["tasks"]), limit_s=cfg["limit_s"],
                 idle_s=cfg["idle_s"], power="armed" if host else "dry-run",
                 gpus=plan["gpus"])

    def record(label):
        elapsed = time.monotonic() - started
        state.update(state=label, updated=utc(), elapsed_s=round(elapsed, 1),
                     done=sorted(valid), task=live.get("task", ""), stage=live.get("stage", "init"))
        if (folder / "DISARM").exists():
            state["power"] = "cancelled"
        update(root, folder, state)

    def refresh():
        valid.clear()
        valid.update(t["id"] for t in plan["tasks"] if accepted(root, t, fp))

    try:
        record("STARTING")
        refresh()
        note(root, "start", attempt=name, skipped=sorted(valid), **cfg)
        with (folder / "runner.log").open("xb") as log:
            child = sp.Popen([sys.executable, "-u", str(BASE / "manage.py"), "_work",
                              str(root), name], cwd=BASE, stdin=sp.DEVNULL,
                             stdout=log, stderr=sp.STDOUT, start_new_session=True, pass_fds=(fd,))
        state["runner_pid"] = child.pid
        state["runner_birth"] = proc_start(child.pid)
        record("RUNNING")
        while True:
            now = time.monotonic()
            if (folder / "live.json").exists():
                live = load(folder / "live.json")
            watch = folder
            if live.get("substage") in ("calibrate", "coarse", "fine", "pilot", "locality"):
                watch = root/"stages"/live["substage"]/"attempts"/name
                if (watch.parent.parent/"plan.json").exists():
                    sub = watch.parent.parent
                    state["substage"] = dict(name=live["substage"],
                        receipts=len(list((sub/"receipts").glob("*.json"))),
                        total=len(load(sub/"plan.json")["tasks"]))
            else:
                state.pop("substage",None)
            files = list(watch.glob(live["activity"])) if live.get("activity") else []
            receipts = {p.stem for p in (root / "receipts").glob("*.json")}
            marker = (live, sum(p.stat().st_size for p in files), len(receipts))
            if marker != previous:
                if not previous or previous[0] != live:
                    note(root, "step", attempt=name, **live)
                previous = marker
                last_progress = now
                for t in plan["tasks"]:
                    if t["id"] in receipts - valid and accepted(root, t, fp):
                        valid.add(t["id"])
            if signalled or (folder / "STOP").exists():
                result = "STOPPED"
                break
            if now - started >= cfg["limit_s"]:
                result = "TIMEOUT"
                break
            if now - last_progress >= cfg["idle_s"]:
                result = "STALLED"
                break
            rc = child.poll()
            if rc is not None:
                state["returncode"] = rc
                refresh()
                result = "DONE" if rc == 0 and len(valid) == len(plan["tasks"]) else "FAILED"
                break
            if now - last_write >= 1:
                record("RUNNING")
                last_write = now
            time.sleep(.25)
    except Exception:
        traceback.print_exc()
    finally:
        try:
            if child:
                kill_group(child)
            refresh()
            record(result)
            note(root, "end", attempt=name, result=result, done=sorted(valid),
                 elapsed_s=state["elapsed_s"])
            if plan["preset"] in ("p3", "p4", "p5"):
                try:
                    from p3 import archive
                    archive(root, name)
                except Exception:
                    traceback.print_exc()
                    note(root, "archive_failed", attempt=name)
        finally:
            if host and not (folder / "DISARM").exists():
                # Grace is separate from the measurement limit. Never extend a run silently.
                state["power"] = "countdown"
                try:
                    record(result)
                    note(root, "shutdown_countdown", attempt=name, grace_s=cfg["grace_s"])
                finally:
                    deadline = time.monotonic() + cfg["grace_s"]
                    while time.monotonic() < deadline and not (folder / "DISARM").exists():
                        time.sleep(.25)
                    try:
                        state["power"] = poweroff(folder, host, plan)
                    except Exception:
                        state["power"] = "shutdown_failed"
                        traceback.print_exc()
                    record(result)
                    note(root, "power", attempt=name, action=state["power"])
            else:
                note(root, "power", attempt=name, action=state["power"])
    return int(result != "DONE")


def launch(root, a):
    with lock() as handle:
        if a.action == "start":
            plan = recipe(a.preset, a.traces or ([] if a.preset in ("coarse", "fine", "p3", "p4", "p5") else
                          ["smoke"] if a.preset in ("pair", "paircheck") else
                          ["smoke", "short", "long"] if a.preset == "single" else ["mixed"]),
                          a.repeat, a.batch, str(Path(a.model).resolve()),
                          str(Path(a.reference).resolve()) if a.reference else None, funnel.arguments(a))
        else:
            plan = load(root / "plan.json")
            current = recipe(**{k: plan[k] for k in ("preset", "traces", "repeat", "batch", "model", "reference")},
                             config=plan.get("config"))
            if current != plan:
                raise ValueError("source, traces or plan changed; use a new run ID")
            if all(accepted(root, t, fingerprint(plan)) for t in plan["tasks"]):
                print("Already complete and verified. No launch or power action.")
                return
        armed(a.poweroff_host, plan)
        if plan["preset"] in ("p4", "p5"):
            ceiling = 2400 if plan["preset"] == "p4" else 4050
            spent = sum(load(p)["elapsed_s"] for p in (root/"attempts").glob("*/status.json"))
            if spent + a.limit_sec > ceiling:
                raise ValueError(f"Run limit exceeds {ceiling}s cumulative; recorded {spent:.1f}s so far")
        if a.action == "start":
            root.mkdir(parents=True, exist_ok=False)
            (root / "receipts").mkdir()
            write(root / "plan.json", plan)
        name = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:8]
        folder = root / "attempts" / name
        folder.mkdir(parents=True)
        cfg = dict(host=a.poweroff_host, limit_s=a.limit_sec, idle_s=a.idle_sec,
                   grace_s=a.grace_sec)
        write(folder / "launch.json", cfg)
        write(root / "current", name)
        with (folder / "guard.log").open("xb") as log:
            guard = sp.Popen([sys.executable, "-u", str(BASE / "manage.py"), "_guard",
                              str(root), name, str(handle.fileno())], cwd=BASE,
                             pass_fds=(handle.fileno(),), stdin=sp.DEVNULL,
                             stdout=log, stderr=sp.STDOUT, start_new_session=True)
        for _ in range(100):
            if (folder / "status.json").exists():
                print("Launched", name, "guard PID", guard.pid, "power", a.poweroff_host or "dry-run")
                return
            if guard.poll() is not None:
                break
            time.sleep(.05)
        raise RuntimeError(f"guard startup unconfirmed (exit {guard.poll()}); inspect {folder}/guard.log before retrying")


def cli():
    p = argparse.ArgumentParser(description=__doc__)
    subs = p.add_subparsers(dest="action", required=True)
    for action in ("start", "resume", "status", "stop", "disarm"):
        s = subs.add_parser(action)
        s.add_argument("name")
        if action == "start":
            s.add_argument("preset", choices=PRESETS)
            funnel.options(s)
            s.add_argument("--traces", nargs="+")
            s.add_argument("--repeat", type=int, default=1)
            s.add_argument("--batch", choices=[2048, 4096, 8192], type=int, default=4096)
            s.add_argument("--model", default="/root/autodl-tmp/models/Qwen3-32B-FP8")
            s.add_argument("--reference", help="single-card smoke result directory for pair comparison")
        if action in ("start", "resume"):
            s.add_argument("--limit-sec", type=int, required=True)
            s.add_argument("--idle-sec", type=int, default=900)
            s.add_argument("--grace-sec", type=int, default=60)
            s.add_argument("--poweroff-host", help="explicitly arm poweroff on any exit for this host only")
    a = p.parse_args()
    if not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,79}", a.name):
        p.error("invalid run ID")
    root = BASE / "runs" / a.name
    if a.action == "status":
        folder = session(root)
        data = load(folder / "status.json")
        if sys.platform == "linux":
            data["guard_alive"] = bool(data["guard_birth"] and
                                       proc_start(data["guard_pid"]) == data["guard_birth"])
            if not data["guard_alive"] and data["state"] in ("STARTING", "RUNNING"):
                data["state"] = "INTERRUPTED"
                data["warning"] = "Guard missing. Check worker processes and instance state before resume."
        print(json.dumps(data, indent=2))
        return
    if sys.platform != "linux":
        p.error("use Linux or WSL")
    if a.action in ("stop", "disarm"):
        folder = session(root)
        if (folder / "shutdown.requested").exists():
            p.error("shutdown already requested")
        write(folder / a.action.upper(), utc())
        print(a.action, "requested for", folder.name)
        return
    if min(a.limit_sec, a.idle_sec) <= 0 or a.grace_sec < 10:
        p.error("positive timeouts and grace >= 10 seconds required")
    launch(root, a)


if __name__ == "__main__":
    try:
        if len(sys.argv) == 5 and sys.argv[1] == "_guard":
            sys.exit(supervise(Path(sys.argv[2]), sys.argv[3], int(sys.argv[4])))
        if len(sys.argv) == 4 and sys.argv[1] == "_work":
            signal.signal(signal.SIGHUP, signal.SIG_IGN)
            execute(Path(sys.argv[2]), sys.argv[3])
        else:
            cli()
    except (OSError, ValueError, RuntimeError) as exc:
        sys.exit(str(exc))

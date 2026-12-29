"""Offline checks and evidence collection for the two-H20 acceptance run."""
from pathlib import Path
import argparse
import hashlib
import importlib.metadata as md
import json
import os
import re
import subprocess
import urllib.request
import zipfile

BASE = Path(__file__).resolve().parent
DISABLED = "FlashInferFp8DeepGEMMDynamicBlockScaledKernel"
LEASE = 30


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024**2), b""):
            h.update(chunk)
    return h.hexdigest()


def check_reference(ref, seqs, batch):
    info = read(ref / "reference.json")
    if (seqs, batch) != (64, 4096) or (info["seqs"], info["batch"]) != (seqs, batch):
        raise ValueError("need the 64-sequence P1 reference and batch 4096")
    for name, expected in read(BASE / "pair_manifest.json")["reference"].items():
        if sha(ref / name) != expected:
            raise ValueError("P1 reference mismatch: " + name)


def check_files(model, entries, stamp):
    missing = [name for name, (size, _) in entries.items()
               if not (model/name).is_file() or (model/name).stat().st_size != size]
    if missing:
        raise ValueError("clone incomplete or wrong file size: " + ", ".join(missing))
    cached = read(stamp) if stamp.is_file() else {}
    def identity(p, expected):
        st = p.stat()
        return [str(p.resolve()), st.st_dev, st.st_ino, st.st_size, st.st_ctime_ns,
                st.st_mtime_ns, expected]
    for name, (_, expected) in entries.items():
        path = model / name
        key = identity(path, expected)
        if cached.get(name) != key:
            if sha(path) != expected or identity(path, expected) != key:
                raise ValueError("SHA-256 mismatch or file changed: " + name)
            cached[name] = key
            tmp = stamp.with_suffix(".tmp")
            tmp.write_text(json.dumps(cached), encoding="utf8")
            tmp.replace(stamp)
        print("verified", name, flush=True)


def configure(env, cmd):
    env.update(VLLM_DISABLED_KERNELS=DISABLED, UCX_PROTO_INFO="y", UCX_LOG_LEVEL="info")
    i = cmd.index("--kv-transfer-config") + 1
    cfg = json.loads(cmd[i])
    cfg["kv_connector_extra_config"] = {"kv_lease_duration": LEASE}
    cmd[i] = json.dumps(cfg, separators=(",", ":"))


def capture(folder, name, cmd, required=False):
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           text=True, errors="replace", timeout=12)
        data = p.stdout
        ok = not p.returncode
    except (OSError, subprocess.TimeoutExpired) as exc:
        ok, data = False, str(exc)
    (folder / name).write_text(data, encoding="utf8")
    if not ok and required:
        raise ValueError(f"command failed, check {name}")
    return data if ok else ""


def device_info(folder, count=2):
    cards = capture(folder, "devices.txt", ["nvidia-smi", "--query-gpu=index,uuid,name,memory.total,driver_version",
                                            "--format=csv,noheader"], True).strip().splitlines()
    if len(cards) != count or any("H20" not in s for s in cards):
        raise ValueError(f"need exactly {count} visible H20 GPUs: {cards}")
    info = capture(folder, "device-health.txt", ["nvidia-smi", "-q"], True)
    for action in re.findall(r"GPU Recovery Action\s*:\s*([^\n]+)", info):
        if action.strip() not in ("None", "N/A"):
            raise ValueError("check GPU before starting: " + action.strip())
    capture(folder, "topology.txt", ["nvidia-smi", "topo", "-m"], True)
    capture(folder, "links.txt", ["nvidia-smi", "nvlink", "-s"])
    capture(folder, "ucx.txt", ["ucx_info", "-v"])
    print("IMEX channel visible:", Path("/dev/nvidia-caps-imex-channels/channel0").exists())


def link_snapshot(folder, label):
    capture(folder, f"nvlink-{label}.txt", ["nvidia-smi", "nvlink", "-gt", "d"])


def transport_report(group):
    logs = {}
    for file in sorted(group.glob("worker-*.log")):
        lines = file.read_text(encoding="utf8", errors="replace").splitlines()
        lines = [s[:500] for s in lines if re.search(
            r"cuda_ipc|cuda_copy|tcp/|rdma|DeepGemmFp8BlockScaledMMKernel|IMEX|extensible.kv|NixlConnector", s, re.I)]
        logs[file.name] = lines[:20] + lines[20:][-40:]
    return dict(review_required=True, excerpts=logs,
                note="Check KV read protocol, topology and link deltas. TCP may be control traffic.")


def failure_snapshot(folder, count=2, group=None):
    # Preserve each reachable endpoint even when its peer is down.
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for i in range(count):
        try:
            with op.open(f"http://127.0.0.1:{8000+i}/metrics", timeout=2) as resp:
                (folder/f"failure-{i}.prom").write_bytes(resp.read())
        except Exception as exc:
            print("failure metrics", i, str(exc)[:180])
    try:
        (folder/"failure-transport.json").write_text(
            json.dumps(transport_report(group or folder/"pair"), indent=2), encoding="utf8")
    except OSError as exc:
        print("failure log", exc)


def archive(name):
    import campaign
    import manage
    if not re.fullmatch("[A-Za-z0-9_-]+", name):
        raise ValueError("bad run ID")
    root = BASE/"runs"/name
    status = read(manage.session(root)/"status.json")
    if manage.proc_start(status["guard_pid"]) == status["guard_birth"]:
        raise ValueError("wait until the guard has released its lock")
    plan = read(root/"plan.json")
    if plan["preset"] != "paircheck":
        raise ValueError("unexpected plan")
    if status["state"] == "DONE" and not all(campaign.accepted(root, t, campaign.fingerprint(plan))
                                              for t in plan["tasks"]):
        raise ValueError("receipt mismatch")
    target = BASE/f"evidence-{name}-{status['attempt']}.zip"
    paths = {p for p in root.rglob("*") if p.is_file() and not p.is_symlink()}
    for path, digest in plan["files"].items():
        p = (BASE/path).resolve()
        if not p.is_relative_to(BASE) or sha(p) != digest:
            raise ValueError("unexpected archive input: " + path)
        paths.add(p)
    with zipfile.ZipFile(target.with_suffix(".tmp"), "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(paths):
            z.write(p, p.relative_to(BASE))
    target.with_suffix(".tmp").replace(target)
    print(status["state"], target.name, sha(target))


def prepare(model):
    import h20
    check_files(model, read(BASE/"pair_manifest.json")["model"], BASE/".model-verified.json")
    print(h20.model_check(model, False))
    for package, version in [("vllm","0.35.0"), ("nixl","1.6.0"), ("torch","2.14.0")]:
        actual = md.version(package)
        if actual.split("+")[0] != version:
            raise ValueError(f"review {package} version: {actual}")
    from nixl import _api
    if _api.__name__ != "nixl_cu13._api":
        raise ValueError("unexpected NIXL native module " + _api.__name__)
    print("Disk and package checks passed. GPU and transport are still unverified.")


def main():
    import campaign
    cli = argparse.ArgumentParser()
    cli.add_argument("action", choices=["plan", "prepare", "archive"])
    cli.add_argument("--run", default="p2")
    args = cli.parse_args()
    if args.action == "archive":
        import manage
        with manage.lock():
            return archive(args.run)
    model = Path(os.environ.get("MODEL", "/root/autodl-tmp/models/Qwen3-32B-FP8"))
    ref = BASE / "reference"
    plan = campaign.recipe("paircheck", ["smoke"], 1, 4096, str(model), str(ref))
    print("P2", plan["gpus"], "GPUs, reference", read(ref/"reference.json")["attempt"])
    if args.action == "prepare":
        prepare(model)


if __name__ == "__main__":
    main()

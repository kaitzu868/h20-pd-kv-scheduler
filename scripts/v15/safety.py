"""Local file integrity, single-owner lock, and child process group deadline."""

import contextlib
import importlib.metadata as md
import os
import shutil
import signal
import subprocess as sp
import sys
import time
import zipfile

import instrument
from design import (
    CORE,
    HERE,
    MODEL,
    PAIR,
    ROOT,
    fingerprint,
    h20,
    pair_prep,
    read,
    save,
    sha,
)

OUT = ROOT / "out" / "v15"


def files():
    paths = [
        *HERE.rglob("*.py"),
        *CORE.rglob("*.py"),
        PAIR / "pair_prep.py",
        PAIR / "pair_manifest.json",
        ROOT / "scripts/experiments/p3_layout/p3_transport.py",
        ROOT / "scripts/activate-h20.sh",
        ROOT / "requirements.txt",
        *sorted((ROOT / "wheels").glob("*.whl")),
    ]
    return sorted(paths)


def signature():
    return fingerprint({p.relative_to(ROOT).as_posix(): sha(p) for p in files()})


def validate(client, prechecked=False):
    OUT.mkdir(parents=True, exist_ok=True)
    versions = {name: md.version(name) for name in ("vllm", "torch", "nixl")}
    for name, v in (("vllm", "0.35.0"), ("nixl", "1.6.0"), ("torch", "2.14.0")):
        if versions[name].split("+")[0] != v:
            raise ValueError(versions)
    instrument.validate()
    from pathlib import Path

    from verify_patch import verify

    dist = md.distribution("vllm")
    verify(Path(dist.locate_file(instrument.PREFIX.replace(".", "/"))))
    from nixl import _api

    if _api.__name__ != "nixl_cu13._api":
        raise ValueError(_api.__name__)
    sp.run(
        [client, "-c", "import httpx; assert httpx.__version__=='0.28.1'"],
        check=True,
        timeout=20,
    )
    manifest = read(PAIR / "pair_manifest.json")["model"]
    if prechecked:
        prior = read(OUT / "verified.json")
        if (
            prior["source"] != signature()
            or prior["model"] != str(MODEL)
            or prior["versions"] != versions
        ):
            raise ValueError("run offline preflight after environment changes")
        cached = read(OUT / "stamp.json")
        for name, (_, digest) in manifest.items():
            path = MODEL / name
            st = path.stat()
            if cached.get(name) != [
                str(path.resolve()),
                st.st_dev,
                st.st_ino,
                st.st_size,
                st.st_ctime_ns,
                st.st_mtime_ns,
                digest,
            ]:
                raise ValueError("model metadata changed, recheck offline")
    pair_prep.check_files(MODEL, manifest, OUT / "stamp.json")
    print(h20.model_check(MODEL, False))
    info = {
        "versions": versions,
        "source": signature(),
        "model": str(MODEL),
        "python": sys.version,
        "tools": {
            k: shutil.which(k)
            for k in ("vllm", "nsys", "ncu", "dcgmi", "ucx_info", "nvcc")
        },
        "free_GiB": shutil.disk_usage(OUT).free // 2**30,
        "verified_at": time.time(),
    }
    if not info["tools"]["vllm"]:
        raise RuntimeError("activate the engine environment first")
    save(OUT / "verified.json", info)
    print(info)
    return info


def device_check(path):
    pair_prep.device_info(path, 4)
    if (path / "topology.txt").read_text().count("NV18") < 12:
        raise RuntimeError("expected four fully linked GPUs")
    free = sp.check_output(
        ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
        text=True,
        timeout=10,
    )
    if min(map(int, free.splitlines())) < 87040:
        raise RuntimeError("insufficient free VRAM")
    h20.check("2p2d", MODEL)


def hashes(folder):
    return {
        p.relative_to(folder).as_posix(): sha(p)
        for p in sorted(folder.rglob("*"))
        if p.is_file() and p.suffix != ".sqlite"
    }


def seal(root, key, path, sig):
    save(
        root / "receipts" / (key + ".json"),
        {"path": path.relative_to(root).as_posix(), "sig": sig, "hashes": hashes(path)},
    )


def verified(root, key, sig):
    try:
        rec = read(root / "receipts" / (key + ".json"))
        path = (root / rec["path"]).resolve()
        if not path.is_relative_to((root / "attempts").resolve()) or rec["sig"] != sig:
            return None
        if rec["hashes"] and hashes(path) == rec["hashes"]:
            return path
    except (KeyError, OSError, ValueError, TypeError):
        pass
    return None


def archive(root):
    target = root.with_suffix(".zip")
    tmp = target.with_suffix(".part")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
        for f in sorted(root.rglob("*")):
            if f.is_file() and f.suffix not in (".tmp", ".sqlite"):
                z.write(f, f.relative_to(root).as_posix())
    with zipfile.ZipFile(tmp) as z:
        if z.testzip():
            raise RuntimeError("bad bundle")
    tmp.replace(target)
    target.with_suffix(".zip.sha256").write_text(
        sha(target) + "  " + target.name + "\n"
    )


@contextlib.contextmanager
def lock():
    import fcntl

    OUT.mkdir(parents=True, exist_ok=True)
    with (OUT / "owner").open("w") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def guarded(cmd, log, deadline):
    if time.monotonic() >= deadline:
        raise TimeoutError("no time remaining")
    with log.open("xb") as f:
        env = dict(
            os.environ, PYTHONUNBUFFERED="1", NSYS_NVTX_PROFILER_REGISTER_ONLY="0"
        )
        proc = sp.Popen(
            cmd, stdout=f, stderr=sp.STDOUT, start_new_session=True, env=env
        )
        try:
            ret = proc.wait(timeout=max(0, deadline - time.monotonic()))
            if ret:
                raise RuntimeError(f"child exit {ret}, inspect {log}")
        finally:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                until = time.monotonic() + 8
                while time.monotonic() < until:
                    proc.poll()
                    os.killpg(proc.pid, 0)
                    time.sleep(0.2)
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=10)

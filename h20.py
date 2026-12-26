"""Plan locally, then check and launch existing Linux vLLM installations offline."""
import argparse
import hashlib
import math
import importlib.metadata as md
import json
import os
from pathlib import Path
import platform
import shlex
import shutil
import subprocess
import sys
import time
import urllib.request

# ports 8000+i, side channels 5600+i. GPU ids refer to container-visible ordinals.
LAYOUTS = {
    "single": "M", "pair": "PD", "mixed": "MMMM", "1p3d": "PDDD",
    "2p2d": "PPDD", "3p1d": "PPPD", "tp2-mixed": "MM", "tp2-pd": "PD",
}


def worker(layout, index, model, help_text=None, batch=4096, seqs=64, kv_gib=0):
    roles = LAYOUTS[layout]
    if not 0 <= index < len(roles):
        raise ValueError("invalid worker index")
    role = roles[index]
    if seqs not in (64, 128, 256) or kv_gib not in (0, 8, 8.5, 14, 16, 24):
        raise ValueError("unsupported concurrency or KV quota")
    tp = 2 if layout.startswith("tp2") else 1
    env = dict(CUDA_VISIBLE_DEVICES=",".join(str(index * tp + i) for i in range(tp)),
               HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", VLLM_NO_USAGE_STATS="1")
    negative = "--disable-prefix-caching"
    if help_text is not None and negative not in help_text:
        negative = "--no-enable-prefix-caching"
    alias = "qwen32-bf16" if tp == 2 else "qwen32-fp8"
    cmd = ["vllm", "serve", Path(model).as_posix(), "--served-model-name", alias,
           "--host", "127.0.0.1", "--port", str(8000 + index),
           "--tensor-parallel-size", str(tp), "--dtype", "bfloat16",
           "--kv-cache-dtype", "auto", "--block-size", "16",
           "--max-model-len", "16384", "--max-num-batched-tokens", str(batch),
           "--max-num-seqs", str(seqs), "--enable-chunked-prefill", negative]
    # Change capacity only on decode-capable workers. Keep P unchanged.
    cmd += (["--kv-cache-memory-bytes", str(int(kv_gib * 2**30))] if kv_gib and role != "P"
            else ["--gpu-memory-utilization", "0.90"])
    if role != "M":
        env.update(VLLM_NIXL_SIDE_CHANNEL_HOST="127.0.0.1",
                   VLLM_NIXL_SIDE_CHANNEL_PORT=str(5600 + index), UCX_PROTO_INFO="y")
        kv = dict(kv_connector="NixlConnector", kv_load_failure_policy="fail",
                  kv_role="kv_producer" if role == "P" else "kv_consumer")
        cmd += ["--kv-transfer-config", json.dumps(kv, separators=(",", ":"))]
    if help_text is not None:
        missing = [s for s in cmd if s.startswith("--") and s not in help_text]
        if missing:
            raise ValueError(f"vLLM CLI mismatch: {missing}")
    return env, cmd


# This verified Qwen3-32B-FP8 revision overstates metadata.total_size.
# Pin the raw index + sorted length-prefixed headers, not just the byte delta.
# Staging verifies full file hashes separately.
QWEN_FP8_HEADERS = "cd072ff087eca81d2f300729dc505623c19012da59fc8a43b5d89cf52b6717a2"


def model_check(model, bf16):
    model = Path(model)
    config = json.loads((model / "config.json").read_text(encoding="utf8"))
    if (config.get("model_type"), config.get("num_hidden_layers"),
            config.get("num_key_value_heads"), config.get("head_dim")) != ("qwen3", 64, 8, 128):
        raise ValueError("expected Qwen3-32B config")
    quant = (config.get("quantization_config") or {}).get("quant_method")
    if quant != (None if bf16 else "fp8"):
        raise ValueError("layout and checkpoint precision disagree")
    if not (model / "tokenizer.json").is_file():
        raise ValueError("missing tokenizer.json")
    raw = (model / "model.safetensors.index.json").read_bytes()
    signature = hashlib.sha256(raw)
    index = json.loads(raw)
    names = set(index["weight_map"].values())
    total = index["metadata"]["total_size"]
    if not names or total <= 0:
        raise ValueError("empty model index")
    payload = 0
    seen = {}
    for name in sorted(names):
        if Path(name).name != name:
            raise ValueError("unexpected shard path")
        path = model / name
        with path.open("rb") as f:
            prefix = f.read(8)
            header_len = int.from_bytes(prefix, "little")
            if not 1 <= header_len <= 100_000_000:
                raise ValueError(f"invalid safetensors header {path}")
            header = f.read(header_len)
        signature.update(prefix + header)
        tensors = json.loads(header)
        tensors.pop("__metadata__", None)
        end = 0
        for key, t in sorted(tensors.items(), key=lambda item: item[1]["data_offsets"]):
            start, stop = t["data_offsets"]
            unit = {"BF16": 2, "F8_E4M3": 1, "F16": 2, "F32": 4}.get(t.get("dtype"))
            if (key in seen or start != end or stop < start or unit is None
                    or stop-start != math.prod(t["shape"]) * unit):
                raise ValueError(f"inconsistent tensor {key} in {name}")
            end = stop
            seen[key] = name
        if 8 + header_len + end != path.stat().st_size:
            raise ValueError(f"truncated or inconsistent file {path}")
        payload += end
    if seen != index["weight_map"]:
        raise ValueError("tensor-to-shard map differs from index")
    known = (not bf16 and total == 34335541248 and payload == 34322434048
             and signature.hexdigest() == QWEN_FP8_HEADERS)
    if payload != total and not known:
        raise ValueError("weight byte count differs from index")
    return dict(shards=len(names), tensors=len(seen), payload_bytes=payload, quantization=quant,
                index_bytes=total, known_index_discrepancy=known)


def cli_help():
    return subprocess.check_output(["vllm", "serve", "--help=all"], text=True, timeout=90)


def bandwidth(torch, i, j):
    """Single-process sanity check. This does not measure NIXL or prove NVLink usage."""
    size = 64 * 1024 * 1024
    src = torch.full((size,), 37, dtype=torch.uint8, device=f"cuda:{i}")
    dst = torch.empty_like(src, device=f"cuda:{j}")
    for _ in range(3):
        dst.copy_(src, non_blocking=True)
    for gpu in (i, j):
        torch.cuda.synchronize(gpu)
    start = time.perf_counter()
    for _ in range(16):
        dst.copy_(src, non_blocking=True)
    for gpu in (i, j):
        torch.cuda.synchronize(gpu)
    elapsed = time.perf_counter() - start
    if not (dst == 37).all().item():
        raise ValueError("peer copy data mismatch")
    print(f"{i}->{j} {16 * size / elapsed / 1e9:.2f} GB/s (64 MiB copy, wall time)")


def probe_cuda(torch, index):
    """A visible GPU may still fail to create a context or run its first kernel."""
    device = f"cuda:{index}"
    try:
        x = torch.ones((16, 16), dtype=torch.bfloat16, device=device)
        if x.float().sum().item() != 256:
            raise RuntimeError("incorrect CUDA reduction")
    except RuntimeError as exc:
        try:
            info = subprocess.check_output(["nvidia-smi", "-q"], text=True, timeout=10)
            for line in info.splitlines():
                if line.strip().startswith(("GPU UUID", "GPU Recovery Action", "Bus Id")):
                    print(line.strip(), flush=True)
        except (OSError, subprocess.SubprocessError) as diagnostic:
            print("GPU diagnostics unavailable:", diagnostic, flush=True)
        raise ValueError(f"{device} BF16 compute probe failed before vLLM startup: {exc}") from exc
    print(device, "BF16 compute probe passed", flush=True)


def check(layout, model, batch=4096, seqs=64, kv_gib=0):
    if platform.system() != "Linux":
        raise ValueError("run check on the Linux GPU instance; plan works offline")
    import torch
    tp = 2 if layout.startswith("tp2") else 1
    count = tp * len(LAYOUTS[layout])
    if torch.cuda.device_count() < count:
        raise ValueError("too few visible GPUs")
    print("Python", platform.python_version(), "torch", torch.__version__, "CUDA", torch.version.cuda)
    print("vllm", md.version("vllm"), "free GiB", shutil.disk_usage(".").free // 2**30)
    subprocess.run(["nvidia-smi", "topo", "-m"], check=True, timeout=20)
    for i in range(count):
        prop = torch.cuda.get_device_properties(i)
        print(i, prop.name, round(prop.total_memory / 2**30, 2), "GiB", prop.major, prop.minor)
        if "H20" not in prop.name.upper() or prop.total_memory < 85 * 2**30 or prop.major != 9:
            raise ValueError("check GPU type / size against order")
        probe_cuda(torch, i)
        for j in range(count):
            if i != j and not torch.cuda.can_device_access_peer(i, j):
                raise ValueError(f"peer access missing {i}->{j}")
    if "P" in LAYOUTS[layout]:
        import nixl
        print("NIXL", getattr(nixl, "__version__", nixl.__file__))
        from nixl import _api
        print("NIXL native module", _api.__name__)
    help_text = cli_help()
    for i in range(len(LAYOUTS[layout])):
        worker(layout, i, model, help_text, batch, seqs, kv_gib)
    print(model_check(model, tp == 2))
    for i in range(count):
        for j in range(count):
            if i != j:
                bandwidth(torch, i, j)
    print("Basic checks passed. Inspect NVLink topology and verify actual transfer separately.")


def metrics(layout, out):
    out.mkdir(parents=True, exist_ok=False)
    local = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for i in range(len(LAYOUTS[layout])):
        with local.open(f"http://127.0.0.1:{8000+i}/metrics", timeout=5) as response:
            data = response.read()
        (out / f"worker-{i}.prom").write_bytes(data)
        print(i, len(data), "bytes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["plan", "check", "worker", "metrics"])
    parser.add_argument("layout", choices=LAYOUTS)
    parser.add_argument("--model", type=Path, default=Path("/data/model"))
    parser.add_argument("--index", type=int, default=0)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--batch", type=int, choices=[2048, 4096, 8192], default=4096)
    parser.add_argument("--seqs", type=int, choices=[64, 128, 256], default=64)
    parser.add_argument("--kv-gib", type=float, choices=[0, 8, 8.5, 14, 16, 24], default=0)
    a = parser.parse_args()
    if a.action == "plan":
        for i in range(len(LAYOUTS[a.layout])):
            env, cmd = worker(a.layout, i, a.model, batch=a.batch, seqs=a.seqs, kv_gib=a.kv_gib)
            print(shlex.join([f"{k}={v}" for k, v in env.items()] + cmd))
    elif a.action == "metrics":
        if not a.out:
            parser.error("metrics requires --out")
        metrics(a.layout, a.out)
    elif a.action == "check":
        os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", VLLM_NO_USAGE_STATS="1")
        check(a.layout, a.model, a.batch, a.seqs, a.kv_gib)
    else:
        if platform.system() != "Linux":
            parser.error("worker requires Linux")
        model_check(a.model, a.layout.startswith("tp2"))
        env, cmd = worker(a.layout, a.index, a.model.resolve(), cli_help(), a.batch, a.seqs, a.kv_gib)
        os.execvpe(cmd[0], cmd, {**os.environ, **env})


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, ImportError, KeyError, subprocess.SubprocessError) as e:
        sys.exit(f"STOP: {e}")

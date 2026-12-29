# Reproduce the measurements

[English home](../README.en.md) · [中文指南](reproduce.md) · [Profiling](profiling.en.md) · [Data index](benchmarks/README.en.md)

## Recompute the published findings

From the repository root, verify 55 frozen inputs and recompute the measurements. Python 3.10+ and the standard library suffice for the second command.

```bash
sha256sum --check --quiet docs/benchmarks/SHA256SUMS
python scripts/tools/check_results.py
```

The checker covers 139 four-GPU runs, including calibration and probes. It also reconstructs burst misses from [2,304 P3 records](benchmarks/p3_layout/burst_requests.csv) and checks 5,120 formal P5 requests. The independent Nsight capture is excluded from performance totals.

## Tests and figures

Use Python 3.12 on Linux with loopback ports and subprocesses available. These checks never start a GPU service. Figure generation overwrites the corresponding assets. Use `--lang both` with Microsoft YaHei or Noto Sans CJK SC to render both languages.

```bash
python -m pip install -r requirements.txt markdown-it-py==4.0.0
python -m unittest discover -v
python scripts/tools/check_links.py
python -m pip install matplotlib
python scripts/tools/plot_results.py --lang en
python scripts/tools/plot_evidence.py --lang en
```

## GPU environment

The versions below describe the measured setup. The client requirements file installs httpx 0.28.1 only. Prepare the inference environment separately.

| Layer | Measured setup |
|---|---|
| Hardware | Four H20 96 GB GPUs on one host, NV18 on each pair. P3 recorded driver 595.71.05, CUDA runtime 13.0.96 and nvcc 13.0.88. |
| Inference | vLLM 0.35.0, PyTorch 2.14.0+cu130 and NIXL 1.6.0. The [preflight](../scripts/experiments/p2_correctness/pair_prep.py) checks these versions and the nixl_cu13._api module. |
| Model | Qwen3-32B-FP8, one replica per GPU, TP=1, BF16 KV, 16 tokens per block, prefix caching off. Check local files against the [reference manifest](../scripts/experiments/p2_correctness/pair_manifest.json). |
| Capture | Nsight Systems 2025.6.3.541 for the independent P5 trace. The exported tables suffice for the new charts. |

Check `nvidia-smi topo -m` and peer access in both directions on all six pairs. For 2P2D verify each of the four P-to-D paths using UCX CUDA IPC logs, NIXL byte counts and NVLink counters.

The [activation script](../scripts/activate-h20.sh) reads H20_ENV and MODEL. Defaults are /root/h20-env and /root/autodl-tmp/models/Qwen3-32B-FP8. It expects CUDA 13 compiler files under nvidia/cu13 in the environment. Review paths before migration. Some wrappers prefer /root/h20-env/bin/python when present. Keep host power controls disabled on shared or unfamiliar hosts.

## Stage and run

For an archive review use `python scripts/stage.py build/lab` and run legacy commands inside that directory. For offline deployment use a fresh directory and the following sequence instead.

```bash
python -m pip download --only-binary=:all: -r requirements.txt -d wheels
python scripts/stage.py build/offline --wheels
cd build/offline
python pair_pack.py
python p3_pack.py
python p3_pack.py --p4
python p3_pack.py --p5
```

Each kit goes into out/. Unpack each into a new directory on a prepared host. Run the corresponding wrapper with plan, then prepare. Check the device and model configuration before starting. Stage notes cover [single GPU](runbooks/p1.md), [two GPUs](benchmarks/p2_correctness/README.md), [layout selection](runbooks/p3.md), [14 GiB on one decoder](runbooks/p4.md) and [8.5 GiB on each of two decoders](runbooks/p5.md). Resume only in the original working directory with matching sources and receipts. Raw archives, weights and private logs are excluded.

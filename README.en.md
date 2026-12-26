# Disaggregated Prefill and KV-Aware Scheduling on Four H20 GPUs

[简体中文](README.md) · **English**　|　[Architecture](docs/architecture.md) · [Scheduler](docs/scheduler.md) · [Measurements](results/README.md) · [Reproduction](docs/reproduce.md)

How should four GPUs split prefill (P) and decode (D)? This repository implements open-loop SSE replay, KV reservations, bounded backfilling and local protection on vLLM V1 and NIXL. **Under the same bursty workload, 3P1D beat four colocated replicas by 7.2% in median goodput. With 2P2D, goodput fell by 22.8%.**

![Decode initiates a NIXL read. KV moves from prefill to decode over NVLink.](assets/architecture.en.svg)

## Choosing a layout

Each of four H20 96 GB GPUs runs one Qwen3-32B-FP8 replica with TP=1, BF16 KV and prefix caching disabled. Long requests account for roughly 20% of the synthetic workload and 80% of its input tokens. The table reports medians over three matched burst runs.

| Layout | Goodput (req/s) | vs. colocated | Short TTFT P99 | Short TPOT P99 |
|---|---:|---:|---:|---:|
| Four colocated replicas | 1.975 | Baseline | 2,150 ms | 70.5 ms |
| 2P2D | 1.525 | −22.8% | 3,200 ms | **26.9 ms** |
| 3P1D | **2.117** | **+7.2%** | **896 ms** | 30.4 ms |

![Initial goodput sweep across four layouts and short TTFT in the matched trials](assets/p3_layout_comparison.en.png)

2P2D had the lowest time per output token. Yet **215 of 225 misses exceeded their first-token deadline during the dispatch-to-prefill-return interval alone**. This includes queueing, computation and control overhead. [Trials](results/p3_layout/trials.csv) · [Miss breakdown](results/p3_layout/overview.json) · [Methodology](docs/methodology.md)

## Keeping the other decode GPU available

The [router](src/pd_router.py) reserves KV blocks before dispatch. If the head cannot fit, it scans up to eight subsequent requests. After 500 ms or four bypasses, local protection sets aside one decode GPU for the head. The other GPU can still take smaller requests.

![D1 protects the head while D0 accepts three short requests. Two now meet their deadline.](assets/p5_dispatch.en.svg)

- [One decode GPU, 14 GiB](results/p4_capacity/paired.csv)　Backfill with aging improved the short-request pass rate by **5.14 percentage points** over FIFO.
- [Two decode GPUs, 8.5 GiB each](results/p5_locality/trials.csv)　Local protection reduced short queue P99 by **417 ms** and short TTFT P99 by **327 ms** versus global protection. The baseline without admission control still passed five more requests.

These are median within-seed differences across four pairs. No backfills occurred in the full-capacity layout comparison. The gains cannot be added.

<details>
<summary>Transfer checks across 120 disaggregated runs and 11.77 TiB of KV</summary>

UCX logs showed CUDA IPC reads. Per-run NIXL and NVLink receive counters differed by at most 6 KiB per decode GPU. In a separate six-request Nsight Systems capture, 15,552 peer copies matched the expected 2.625 GiB of KV.

![Four GPU timelines with a close-up of the 2 GiB segment](results/p5_locality/nsys.en.png)

[Per-process counts](results/p5_locality/nsys.csv) · [Two-GPU checks](results/p2_correctness/verification.json) · [Limitations](docs/methodology.md)

</details>

## Verify without a GPU

Run from the repository root. The first command checks the published results across **139 four-GPU runs and 27,096 offered requests** using only Python 3.10+ and the standard library. Use Linux for the full suite.

```bash
python tools/check_results.py
python -m pip install -r requirements.txt
python -m unittest discover -v
python src/rehearse.py out/queue-demo
```

Use a fresh output directory. The rehearsal deliberately times out one sample per policy. [Core](src/) · [Experiments](experiments/) · [Source guide](docs/architecture.md) · [Reproduction](docs/reproduce.md) · [Detailed reports in Chinese](results/README.md)

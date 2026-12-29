# Disaggregated Prefill and KV-Aware Scheduling on Four H20 GPUs

[![Verify](https://github.com/kaitzu868/h20-pd-kv-scheduler/actions/workflows/verify.yml/badge.svg?branch=main)](https://github.com/kaitzu868/h20-pd-kv-scheduler/actions/workflows/verify.yml) ![Python 3.12](https://img.shields.io/badge/Python-3.12-356A94)

[简体中文](README.md) · **English**　|　[Architecture](docs/architecture.md) · [Scheduler](docs/scheduler.md) · [Measurements](results/README.md) · [Reproduction](docs/reproduce.en.md)

**Across 768 identical arrivals per layout, 54 requests missed their SLO on four colocated replicas, 225 on 2P2D and only 4 on 3P1D.** On this input-heavy synthetic workload, adding prefill capacity mattered more than faster decoding. Median goodput rose 7.2% with 3P1D and fell 22.8% with 2P2D relative to colocation.

vLLM V1 runs inference and NIXL transfers KV. This project implements scheduling, load generation and measurement outside the engines. It tests layout choices separately from head-of-line blocking under constrained KV capacity.

![Decode initiates a NIXL read. KV moves from prefill to decode over NVLink.](assets/architecture.en.svg)

## Implementation

| Component | Responsibility |
|---|---|
| [KV router](src/pd_router.py) | Reserve blocks before dispatch, bound backfill and protect one decode worker |
| [Open-loop replay](src/replay.py) | Schedule arrivals, forward KV metadata and measure SSE latency from planned arrival |
| [Sampler](src/sampling.py) | Compare engine occupancy and reservations every 500 ms with isolated timeouts |
| [Experiment manager](runtime/manage.py) | Verify receipts, resume interrupted runs and enforce time limits |

## Choosing a layout

Each of four H20 96 GB GPUs runs one Qwen3-32B-FP8 replica with TP=1, BF16 KV and prefix caching disabled. Long requests account for roughly 20% of the synthetic workload and 80% of its input tokens. Each layout uses fewest-in-flight routing for three matched 120-second runs of 256 requests each. The headline sums misses. The table reports medians. TTFT limits are 1 s for short requests and 4 s for long ones, with an 80 ms TPOT limit for both.

| Layout | Goodput (req/s) | vs. colocated | Short TTFT P99 | Short TPOT P99 |
|---|---:|---:|---:|---:|
| Four colocated replicas | 1.975 | Baseline | 2,150 ms | 70.5 ms |
| 2P2D | 1.525 | −22.8% | 3,200 ms | **26.9 ms** |
| 3P1D | **2.117** | **+7.2%** | **896 ms** | 30.4 ms |

![Request TTFT divided by its deadline across three layouts during the burst](assets/p3_burst.en.png)

[2,304 requests](results/p3_layout/burst_requests.csv) · [Four-layout sweep and matched trials](assets/p3_layout_comparison.en.png)

2P2D had the lowest time per output token. Yet **215 of 225 misses exceeded their first-token deadline during the dispatch-to-prefill-return interval alone**. This includes queueing, computation and control overhead. [Trials](results/p3_layout/trials.csv) · [Miss breakdown](results/p3_layout/overview.json) · [Methodology](docs/methodology.md)

## Keeping the other decode GPU available

The [router](src/pd_router.py) reserves KV blocks before dispatch. If the head cannot fit, it scans up to eight subsequent requests. After 500 ms or four bypasses, local protection sets aside one decode GPU for the head. The other GPU can still take smaller requests.

![D1 protects the head while D0 accepts three short requests. Two now meet their deadline.](assets/p5_dispatch.en.svg)

- [One decode GPU, 14 GiB](results/p4_capacity/paired.csv)　Backfill with aging improved the short-request pass rate by **5.14 percentage points** over FIFO.
- [Two decode GPUs, 8.5 GiB each](results/p5_locality/trials.csv)　Local protection reduced short queue P99 by **417 ms** and short TTFT P99 by **327 ms** versus global protection. Local protection passed 741 of 1,024 requests in total, versus 746 without admission control.

The percentage-point and latency changes are median within-seed differences across four pairs. No backfills occurred in the full-capacity layout comparison. The gains cannot be added.

## KV transfers and CUDA Graphs

Across 120 disaggregated runs, **11.77 TiB** of KV moved via CUDA IPC as recorded by UCX. Per-run NIXL and NVLink receive counts differed by at most 6 KiB per decode GPU.

In a separate six-request capture, a 2 GiB transfer on D0 spanned two graph executions. Its 5,376 copy events took 19.96 ms in total across a 40.10 ms span. Concurrent events alone cannot establish end-to-end latency savings.

![D0 graph executions, individual kernels and four copy streams](assets/p5_graph_p2p.en.png)

<details>
<summary>Why look at small copies?</summary>

In this 2 GiB segment, 64 KiB copies accounted for 16.2% of bytes and 76.0% of summed copy time. Testing whether coalescing helps requires a separate experiment.

![Copy counts, bytes and event time by copy size](assets/p5_copy_size.en.png)

</details>

[Events and methodology](docs/profiling.en.md) · [All four GPUs](results/p5_locality/nsys.en.png) · [Two-GPU checks](results/p2_correctness/verification.json)

## Verify the measurements

Run `python tools/check_results.py` to recompute SLO pass counts, policy comparisons and transfer totals from the published tables covering **139 four-GPU runs and 27,096 offered requests**. The script uses only the Python 3.10+ standard library.

[Core](src/) · [Experiments](experiments/) · [Per-run data](results/README.md) · [Methodology](docs/methodology.md) · [Environment and reproduction](docs/reproduce.en.md) · [Use of code, data and figures](docs/usage.md)

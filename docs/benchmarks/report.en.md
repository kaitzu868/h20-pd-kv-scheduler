# Serving Qwen3-32B-FP8 on four H20 GPUs

[English home](../../README.en.md) · [中文](report.md) · [Data index](README.en.md) · [Reproduction](../reproduce.en.md)

**Prefill capacity mattered most on this workload.** Long prompts accounted for about 20% of requests but nearly 80% of input tokens. Under bursts, 2P2D generated subsequent tokens fastest yet missed 225 first-token deadlines. Moving one GPU from decode to prefill left 3P1D with only four misses. Under tight KV budgets, scheduling also reduced short-request waits, sometimes at the expense of long requests.

## 1. Measurement design

Four H20 96 GB GPUs share a host with NV18 between every pair. Each runs one Qwen3-32B-FP8 replica with TP=1, BF16 KV and prefix caching off. vLLM V1 executes inference. Decode workers pull KV from prefill workers through NIXL. See the [architecture guide](../architecture.en.md).

| Request | Input → output tokens | TTFT limit | TPOT limit |
|---|---:|---:|---:|
| Short | 512 → 256 | 1 s | 80 ms |
| Long | 8,192 → 128 | 4 s | 80 ms |

The [open-loop client](../../pd_scheduler/replay.py) starts TTFT at scheduled arrival, including client delay and admission waits. TPOT divides the interval from first to last output by the output token count minus one. Goodput counts successful requests meeting both limits per second of offered load. The pass-rate denominator includes failures, rejections and timeouts.

Steady runs offer two requests per second for 120 seconds. Burst runs offer 1.6, 3.2 and 1.6 requests per second in successive 40-second windows. Each run computes p99 separately by length. With just 51 long requests, nearest-rank p99 equals the maximum. [Measurement notes](../methodology.md)

## 2. Calibration and two-GPU validation

[Single-GPU calibration](p1_calibration/single.csv) compared sequence limits of 64 and 128. The two-GPU test started at 64 sequences and 4,096 tokens per batch. One 8K request diverged under default settings. Single-GPU outputs also varied with configuration. After enabling batch invariance and rebuilding an independent single-GPU reference, all 1,152 output tokens matched across five fixed requests. This check covers those samples only.

The 10,240 input tokens implied 2.5 GiB of KV, matching the NIXL byte delta. Both workers returned to idle after cancellation at the eighth token. In another test, prefill finished without a decode handoff. After the 30-second lease expired, the expiry counter rose by one and KV usage fell. A recovery probe returned 16 tokens. [Verification records](p2_correctness/verification.json)

## 3. Allocating four GPUs

All layouts used fewest-in-flight routing. In the initial 60-second sweep, 1P3D passed only three of 120 requests at two requests per second. The remaining layouts ran with seeds 101, 202 and 303. Pass counts pool all three runs. Other columns report medians across runs. Relative changes use unrounded median goodput.

![Four-layout sweep and short-request latency in matched trials](../charts/p3_layout_comparison.en.png)

| Load | Layout | Passed / offered | Goodput (req/s) | vs. colocated | Short p99 TTFT | Short p99 TPOT |
|---|---|---:|---:|---:|---:|---:|
| Steady | Colocated | 686 / 720 | 1.883 | Baseline | 2,254 ms | 54.5 ms |
| Steady | 2P2D | 665 / 720 | 1.850 | −1.8% | 1,790 ms | 26.1 ms |
| Steady | 3P1D | 720 / 720 | 2.000 | **+6.2%** | 279 ms | 27.3 ms |
| Burst | Colocated | 714 / 768 | 1.975 | Baseline | 2,150 ms | 70.5 ms |
| Burst | 2P2D | 543 / 768 | 1.525 | **−22.8%** | 3,200 ms | 26.9 ms |
| Burst | 3P1D | 764 / 768 | 2.117 | **+7.2%** | 896 ms | 30.4 ms |

![Burst TTFT relative to each request's deadline](../charts/p3_burst.en.png)

For 215 of the 225 misses on 2P2D, the interval from dispatch to prefill return alone exceeded the TTFT limit. That interval includes queueing, prefill computation and control overhead. It cannot isolate a particular kernel. One colocated request missed only the TPOT target. No backfill occurred in the normal-capacity comparison, so the scheduling results below address a separate question.

[Trials](p3_layout/trials.csv) · [2,304 requests](p3_layout/burst_requests.csv) · [Miss breakdown](p3_layout/overview.json)

## 4. Backfill with a single 14 GiB decoder

With 3P1D, the [scheduler](../../pd_scheduler/pd_router.py) reserves the input plus maximum output in blocks of 16 tokens. A long request needs 520 blocks and a short one 48. If the head cannot fit, C2 scans up to eight later requests. Protection starts after 500 ms or four bypasses.

![Four paired comparisons against FIFO and sampled KV usage](../charts/p4_constrained_kv.en.png)

Compared with strict FIFO under the same admission budget, short-request pass rate improved by **5.14 percentage points** and p99 queue time fell by **314 ms**. Both are medians of four within-seed differences. Seed 606 passed the same number of short requests and two fewer long requests. Reservations cover in-flight requests and future output tokens. Physical allocation grows on demand and peaked at 70.39% in the samples.

[Paired results](p4_capacity/paired.csv) · [Requests](p4_capacity/requests.csv) · [Samples](p4_capacity/samples.csv)

## 5. Protecting one of two decoders

With 2P2D, each decoder had 8.5 GiB of KV. Global protection suspended all backfill. Local protection reserved the decoder with the most room for the head, leaving the other eligible for backfill. All other rules stayed fixed. In the example, D1 kept space for a long request and D0 admitted three short requests early. Two changed from misses to passes.

![Three backfills during local protection for seed 1101](../charts/p5_dispatch.en.svg)

Short-request p99 queue time and TTFT fell for all four seeds. Median paired differences were **−417 ms and −327 ms**. The scheduler recorded 21 backfills across 13 protected heads. Total passes changed by +18, 0, −1 and +3. One seed accounted for most of the gain.

![Short-request tail latency and changes in total passes across two decoders](../charts/p5_locality_comparison.en.png)

Of 1,024 requests per policy, 721 passed under global protection, 741 under local protection and 746 with admission disabled. Local protection helped short requests when reservations were required. Disabling admission yielded more total passes here. Peak sampled KV usage reached 93.89%. Neither constrained experiment recorded decode preemptions. Sampling every 500 ms can miss shorter peaks.

[Policy results](p5_locality/trials.csv) · [Backfill events](p5_locality/other_d.csv) · [Pass transitions](p5_locality/transitions.csv) · [Scheduling rules](../scheduler.en.md)

## 6. Cross-checking traffic and the GPU timeline

The 88 layout runs with separate workers, ten single-decoder runs and 22 dual-decoder runs transferred **11.77 TiB**. UCX logs identified the CUDA IPC path. The largest absolute difference between NIXL and NVLink receive counters per decoder per run was 6 KiB. Device counters can include unrelated traffic.

A separate six-request capture recorded 20,486 CUDA kernel events and 15,552 peer copies. The two decoders received 2.625 GiB in total, matching both NIXL counters and the expected input volume.

![Four GPU processes and transfer windows](p5_locality/nsys.en.png)

The largest 2 GiB segment on D0 included 5,376 copies across four streams, 1,344 per stream. First-to-last elapsed time was 40.10 ms and summed copy duration was 19.96 ms. The span includes gaps and the sum can double-count concurrent work. Their difference cannot establish how much communication was hidden.

![Two CUDA Graph executions and four copy streams on D0](../charts/p5_graph_p2p.en.png)

The 64 KiB copies accounted for 16.2% of bytes and 76.0% of summed copy duration in this segment. A separate comparison would be needed to test whether coalescing improves end-to-end latency.

![Copy counts, bytes and event time by copy size](../charts/p5_copy_size.en.png)

[Event analysis](../profiling.en.md) · [Timeline events](p5_locality/graph_p2p.csv) · [Process statistics](p5_locality/nsys.csv)

## 7. Verification scope

The four-GPU dataset includes 107 layout runs, ten single-decoder runs and 22 dual-decoder runs. Of the 139 runs, 82 entered the main comparisons. Of 27,096 requests offered, 27,095 returned and one timed out at admission in the single-decoder experiment. Calibration on one GPU, two-GPU checks, warmups and the independent capture are separate. Conclusions cover these synthetic traces and fixed layouts. Prefix-aware routing and TP=2 performance remain untested.

Run `python scripts/tools/check_results.py` from the repository root to recompute key metrics. See the [reproduction guide](../reproduce.en.md) and the [SHA-256 manifest](SHA256SUMS).

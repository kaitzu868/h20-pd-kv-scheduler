# Disaggregated Prefill and KV-Aware Scheduling on Four H20 GPUs

[简体中文](README.md) · **English**　 |　 [Measurements](实验记录/README.md) · [Scheduler](pd_router.py) · [Result checks](tools/check_results.py) · [Runbook](运行与恢复.md)

How should four GPUs split prefill (P) and decode (D)? On a bursty mix of short and long prompts, **3P1D beat four colocated replicas by 7.2% in median goodput. With 2P2D, goodput fell by 22.8%.** Both comparisons use three matched runs per layout.

![The router forwards metadata. Decode initiates a NIXL read and KV flows from prefill to decode over NVLink.](assets/architecture.en.svg)

Each H20 runs one Qwen3-32B-FP8 replica (TP=1) with BF16 KV and prefix caching disabled. All four 96 GB GPUs share one host with NV18 connectivity between every pair. vLLM V1 (0.35.0) allocates physical blocks and `NixlConnector` handles transfers via NIXL 1.6.0. This repository implements open-loop SSE replay, routing, soft reservations, admission, backfilling, independent sampling and transfer accounting. The router forwards KV metadata only.

| Experiment | Comparison | Main result |
| --- | --- | --- |
| [Layout](实验记录/P3四卡实测.md) | 3P1D vs. four colocated replicas | Median goodput **+6.2% steady / +7.2% burst** |
| [One decode GPU](实验记录/P4受限KV实测.md) | 3P1D, 14 GiB KV on D, backfill with aging vs. FIFO | Short SLO pass rate **+5.14 percentage points**, queue P99 **−314 ms** |
| [Two decode GPUs](实验记录/P5多D局部保护实测.md) | 2P2D, 8.5 GiB KV per D, local vs. global protection | Short queue P99 **−417 ms**, short TTFT P99 **−327 ms** |

The last two rows report the median of four within-seed differences. Each experiment changes a different variable. The gains cannot be added.

## Why 2P2D lost goodput under bursty traffic

![Four layouts in the initial sweep and three in matched runs. Only 3 of 120 requests passed at 2 requests per second on 1P3D.](assets/p3_layout_comparison.en.png)

The 60-second sweep screened layouts. In 120-second runs, 3P1D reduced short-request P99 time to first token (TTFT) from 2,254 to 279 ms at steady load and from 2,150 to 896 ms during bursts. In the 2P2D burst runs, **215 of 225 misses had already exceeded their TTFT limit by the time prefill returned**, counting from dispatch alone. That interval includes queueing, computation and control overhead. No backfills occurred in the full-capacity comparison.

<details>
<summary>Workload, SLOs and per-run results</summary>

Synthetic traffic mixes short and long requests at roughly 4 to 1, with 512→256 and 8,192→128 input/output tokens. Steady traffic runs at 2 requests/s. The burst doubles the rate from 1.6 to 3.2 requests/s for 40 seconds. TTFT starts at scheduled arrival and must stay within 1 second for short requests or 4 seconds for long requests. Time per output token (TPOT) must also stay within 80 ms. Goodput counts requests meeting both limits per second of offered load.

[Trials](实验记录/P3实测/trials.csv) · [Miss breakdown](实验记录/P3实测/overview.json) · [Paired results](实验记录/P3实测/paired.csv)

</details>

## Backfilling under a tight KV budget

The router reserves `ceil((input tokens + maximum output tokens) / 16)` blocks per request. If the queue head cannot fit, the router scans up to eight subsequent requests and dispatches the first smaller request that fits. Protection starts after 500 ms of waiting or four bypasses.

![Short SLO deltas for four seeds and the soft reservation versus engine KV usage in seed 707](assets/p4_constrained_kv.en.png)

With one decode GPU, short-request pass rates improved in three seeds and tied in one. Engine KV usage peaked at 67.37% for seed 707 and 70.39% across the batch. The router budgets for the maximum output length while the engine allocates blocks as generation progresses. The experiment measures queueing under a soft cap. We observed zero decode-side preemptions.

[Requests](实验记录/P4实测/requests.csv) · [500 ms samples](实验记录/P4实测/samples.csv) · [Paired results including the regression in seed 606](实验记录/P4实测/paired.csv)

## Protecting one decode GPU or both

Global protection pauses all backfills. Local protection sets aside the eligible decode GPU with the most free blocks for the queue head. The other GPU can still accept smaller requests. The head takes priority as soon as it fits.

![D1 waits for enough room for the 520-block head while D0 accepts three smaller requests in seed 1101](assets/p5_dispatch.en.svg)

The head `r000151` needed 520 blocks. Each short request needed 48. Earlier dispatch to D0 brought `r000153` and `r000155` within the SLO. The third request, `r000154`, still took 1,310 ms to return its first token.

![Short TTFT P99 fell in all four seeds. Net SLO changes were +18, 0, −1 and +3.](assets/p5_locality_comparison.en.png)

Across four seeds we verified 21 backfills on the other GPU while 13 distinct queue heads were protected, with no conflicts. **Short TTFT P99 fell in every pair, but one seed accounted for 18 of the 20 net extra passes.** The median paired goodput change was +0.0125 requests/s. Local protection passed 741/1,024 requests versus 746/1,024 without admission control. This supports local protection when admission control is required.

[Requests](实验记录/P5实测/requests.csv) · [Protection events](实验记录/P5实测/other_d.csv) · [Five policies](实验记录/P5实测/trials.csv)

## Cross-GPU transfers and correctness

The four-GPU campaign issued **27,096 requests across 139 runs**, including calibration, screening and probes. Across 120 disaggregated runs, we reconciled **11.77 TiB** of KV traffic. UCX logs showed CUDA IPC reads. NIXL byte deltas and NVLink receive counters differed by at most **6 KiB** per decode GPU per run.

![Four GPU timelines captured with Nsight Systems and a close-up of the 2 GiB segment received by D0](实验记录/P5实测/nsys.en.png)

A separate six-request capture contained five 512-token prompts and one 8,192-token prompt. At 256 KiB per input token, the expected **2.625 GiB** matched the bytes in 15,552 peer copies. The largest segment spanned 40.10 ms for 2 GiB, including gaps between events. That span alone cannot establish effective bandwidth or communication overlap.

In the [two-GPU correctness check](实验记录/P2双卡实测.md), one long request diverged under default settings. With batch invariance enabled, standalone and disaggregated inference matched on all 1,152 output tokens across five fixed requests. We also tested cancellation during decode, orphaned KV lease expiry and service recovery.

[Per-process counts](实验记录/P5实测/nsys.csv) · [P3 transfer audit](实验记录/P3实测/transport.csv) · [P5 transfer audit](实验记录/P5实测/transport.csv)

## Verify without a GPU

Run from the repository root. The first command requires only Python 3.10+ and the standard library. It checks the published tables and both dispatch diagrams. Model weights, raw logs and profiler archives are excluded.

```bash
python tools/check_results.py
python -m pip install -r requirements.txt
python -m unittest discover -v
python rehearse.py out/queue-demo
```

Use a fresh output directory for each rehearsal. The mock backend compares FIFO and local protection and deliberately times out one sample per policy. Expect `sampling_errors: 1` and all requests returned. The process supervision and recovery tests require Linux.

With Matplotlib installed, [`python tools/plot_results.py --lang en`](tools/plot_results.py) regenerates the three English comparison plots from the published tables. Detailed reports and operational guides are in Chinese.

| Source | Responsibility |
| --- | --- |
| [pd_router.py](pd_router.py) | `Router.reserve` tracks capacity and routes requests. `AdmissionQueue.attempt` implements backfill and protection. |
| [replay.py](replay.py) · [workload.py](workload.py) | Scheduled arrivals, KV metadata handoff, SSE, TTFT, TPOT and per-length SLOs |
| [sampling.py](sampling.py) · [audit.py](audit.py) | Independent 500 ms samples with a 300 ms timeout, byte accounting and resource recovery checks |
| [h20.py](h20.py) · [campaign.py](campaign.py) · [manage.py](manage.py) | [Eight layout configurations](实验记录/八种布局与并行策略.md), experiment plans, receipts and resume |

[Experiment index](实验记录/README.md) · [Capacity estimates](四卡推理项目建议.md) · [Initial design PDF](output/pdf/四卡H20推理系统技术方案-v2.pdf) · [Runbook](运行与恢复.md)

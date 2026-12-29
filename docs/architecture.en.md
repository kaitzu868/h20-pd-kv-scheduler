# Architecture and code guide

[Home](../README.en.md) · [中文](architecture.md) · [Scheduling](scheduler.en.md) · [Report](benchmarks/report.en.md) · [Reproduction](reproduce.en.md)

![Control messages and the GPU data path](charts/architecture.en.svg)

## Following an 8K prompt

1. [Workload generation](../pd_scheduler/workload.py) fixes the arrival schedule and lengths. [Replay](../pd_scheduler/replay.py) uses a monotonic clock. Scheduled arrival determines both the start of TTFT and the deadline.
2. The [router](../pd_scheduler/pd_router.py) checks the head, backfill candidates and protected workers. It selects a decode worker by policy and a prefill worker by outstanding input tokens. An 8,192-token input with up to 128 output tokens reserves 520 blocks. Selection and accounting run without yielding.
3. The client sends prefill a non-streaming request with `max_tokens=1`. It checks the remote block IDs and pull flag. When prefill returns, the router retires the input load and keeps the decode reservation active.
4. The original request and KV metadata go to decode. The vLLM NIXL connector reads the remote blocks. Python only forwards metadata. With 64 layers, eight KV heads, 128 dimensions, key and value tensors and two bytes per element, each input token requires 256 KiB. The 8K prompt transfers 2 GiB. The eight future output blocks count only toward the reservation.
5. The first visible token on the decode SSE stream determines TTFT. On completion the client confirms release. A timeout before dispatch differs from a timeout while the backend may still be active. See [release rules](scheduler.en.md).

Each GPU runs an independent TP=1 replica. Colocation completes both phases on the same replica. Disaggregation uses one prefill worker and one decoder for each request. These measurements cover external routing without native data-parallel process groups, pipeline stages or tensor-parallel collectives.

## Source map

| Task | Code | What to check |
|---|---|---|
| Start engines | [Layouts](../pd_scheduler/runtime/h20.py) · [Preflight](../scripts/experiments/p2_correctness/pair_prep.py) | Roles, environment, model and connector arguments |
| Observe workers | [Sampling](../pd_scheduler/sampling.py) · [Audit](../pd_scheduler/audit.py) | Separate sampler, 500 ms period, 300 ms timeout and counter deltas |
| Recover a run | [Campaign](../pd_scheduler/runtime/campaign.py) · [Manager](../pd_scheduler/runtime/manage.py) | Plan fingerprints, receipts, timeouts and resume |
| Compare policies | [Layouts](../scripts/experiments/p3_layout/p3.py) · [Single D](../scripts/experiments/p4_capacity/p4.py) · [Dual D](../scripts/experiments/p5_locality/p5.py) | GPU allocation, KV budget and protection scope |
| Audit conclusions | [Checks](../scripts/tools/check_results.py) · [Plots](../scripts/tools/plot_results.py) · [Tests](../tests/) | Recompute metrics, redraw figures and exercise failure paths |

[Staging](../scripts/stage.py) creates an independent working directory with the original runner filenames. Run deployment commands there so source fingerprints, receipts and offline kits agree. For tested configurations use the [data index](benchmarks/README.en.md). The earlier [design proposal](design/h20-proposal-v2.pdf) also contains untested options.

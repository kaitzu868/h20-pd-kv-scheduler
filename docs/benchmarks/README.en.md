# Measurements and verification

[Home](../../README.en.md) · [中文](README.md) · [Full report](report.en.md) · [Reproduction](../reproduce.en.md)

| Question | Measurements | Further checks |
|---|---|---|
| How was concurrency chosen? | [Single GPU](p1_calibration/single.csv) | [Excluded runs](p1_calibration/excluded.json) · [Supplement](p1_calibration/supplement/single.csv) |
| Do outputs match after transfer? | [Two-GPU validation and recovery](p2_correctness/verification.json) | [Configuration](../../scripts/experiments/p2_correctness/pair_manifest.json) |
| Which layout handles bursts? | [Trials](p3_layout/trials.csv) · [Paired results](p3_layout/paired.csv) | [Requests](p3_layout/burst_requests.csv) · [Misses](p3_layout/overview.json) · [Transfers](p3_layout/transport.csv) |
| Does backfill help on one decoder? | [Trials](p4_capacity/trials.csv) · [Pairs](p4_capacity/paired.csv) | [Requests](p4_capacity/requests.csv) · [Samples](p4_capacity/samples.csv) |
| Should both decoders stop backfilling? | [Trials](p5_locality/trials.csv) · [Pairs](p5_locality/paired.csv) | [Requests](p5_locality/requests.csv) · [Backfills](p5_locality/other_d.csv) · [Transitions](p5_locality/transitions.csv) · [Samples](p5_locality/samples.csv) |
| What crossed NVLink? | [Counters](p5_locality/transport.csv) · [Processes](p5_locality/nsys.csv) | [Timeline](p5_locality/nsys.en.png) · [GPU events](p5_locality/graph_p2p.csv) |

## Four-GPU totals

| Phase | Run composition | Offered | Returned | Main comparisons |
|---|---|---:|---:|---:|
| Allocation | 9 calibration + 44 sweep + 54 matched | 19,032 | 19,032 | 54 |
| Single decoder | 2 probes + 8 matched | 2,432 | 2,431 | 8 |
| Dual decoder | 2 probes + 20 matched | 5,632 | 5,632 | 20 |
| Total | 139 runs | 27,096 | 27,095 | 82 |

One admission timeout counts in the denominator. The independent Nsight capture sits outside these totals. Transfer accounting covers 120 disaggregated runs.

## Recompute and inspect

Verify the [55 frozen files](SHA256SUMS) with `sha256sum -c docs/benchmarks/SHA256SUMS` from the repository root. Run `python scripts/tools/check_results.py` to recompute key findings. The [profiling guide](../profiling.en.md) explains the timeline and plots.

Match request IDs within each seed after checking the trace hash. Compare the protected worker with the actual dispatch target. For timeouts, distinguish planned arrival, dispatch and first output. The 500 ms samples may miss brief peaks.

Open the [single-GPU](p1_calibration/H20.html), [layout](p3_layout/H20.html) and [capacity](p4_capacity/H20.html) dashboards in a browser after cloning. The published tables support offline verification. A fresh hardware audit also needs the original private logs and archives. The [single](p4_capacity/sensitivity.csv) and [dual](p5_locality/sensitivity.csv) capacity estimates use historical service times and do not count toward measured results.

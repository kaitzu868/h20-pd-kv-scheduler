# Request latency and peer copies

[中文](profiling.md) · [Home](../README.en.md) · [Reproduction](reproduce.en.md)

## Where did burst requests miss their deadlines?

![TTFT relative to the deadline](charts/p3_burst.en.png)

The [P3 table](benchmarks/p3_layout/burst_requests.csv) covers three layouts with the same fewest-in-flight policy and seeds 101, 202 and 303. Each 120-second run offers 1.6, 3.2 and 1.6 requests per second in three equal windows. Match requests by seed and ID, then check planned arrival and length class.

TTFT is first output time minus planned arrival. Limits are 1,000 ms for short requests, 4,000 ms for long ones and 80 ms per output token for both. Colocated requests have no separate prefill-return timestamp. One colocated request missed only the TPOT limit, so one blue point is below the TTFT line.

Of 225 TTFT misses in 2P2D, 215 spent more than their full TTFT limit between dispatch and prefill return alone. That interval includes queuing, computation and control overhead. It cannot isolate one GPU operator.

## Inside the 40.10 ms interval

![Peer copies across two graph executions on D0](charts/p5_graph_p2p.en.png)

A separate P5 Nsight Systems capture replayed six requests. We mapped processes to devices and split consecutive copies on each decode GPU at gaps above 10 ms. The largest segment begins at time zero in the [event table](benchmarks/p5_locality/graph_p2p.csv). It includes graph executions on both decode GPUs and standalone kernels and copies on D0 intersecting the −5 to 45 ms window. Timestamps are relative nanoseconds. Boundary events retain their full durations. Stream IDs are capture-specific.

D0 received 2 GiB in 5,376 copies. The first start and last end are 40.10 ms apart. Individual copy intervals do not overlap here and sum to 19.96 ms. A standalone kernel ran for 477 µs in the 547 µs gap between graphs. A blank graph lane does not establish GPU idleness. Timing overlap cannot determine critical-path savings.

## How much time went to small copies?

![Copy counts, bytes and duration](charts/p5_copy_size.en.png)

| Copy size | Count | Total bytes | Summed time | Median event |
|---|---:|---:|---:|---:|
| 64 KiB | 5,312 | 332 MiB | 15.170 ms | 2.624 µs |
| 26.8125 MiB | 64 | 1,716 MiB | 4.785 ms | 74.560 µs |

The smaller copies moved 16.2% of bytes and took 76.0% of summed copy time, excluding gaps. Testing whether coalescing improves TTFT requires a separate comparison at fixed layout and load. This segment does not represent all 120 PD runs or establish why a specific P3 request was late.

Run `python scripts/tools/check_results.py` to verify the tables and `python scripts/tools/plot_evidence.py --lang both` to redraw the figures. See the [four-GPU overview](benchmarks/p5_locality/nsys.en.png) and [capture totals](benchmarks/p5_locality/nsys.csv).

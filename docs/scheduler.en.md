# KV-aware admission and local protection

[Home](../README.en.md) · [中文](scheduler.md) · [Router](../pd_scheduler/pd_router.py) · [Replay](../pd_scheduler/replay.py) · [Tests](../tests/test_phase0.py)

## Worker selection and capacity

Reserve `ceil((input tokens + maximum output tokens) / 16)` blocks. Short requests need 48 blocks, long requests 520. Reservations begin before dispatch. Physical allocations grow as decoding progresses. Adding a delayed KV sample to the reserved count would double-count some capacity.

- Prefill favors the worker with the fewest pending input tokens, a proxy for compute.
- Decode excludes offline workers, workers too small for the request and any protected target for this backfill attempt. With admission enabled, the new total must fit within the soft budget.
- KV routing ranks eligible workers by projected reserved fraction, then in-flight count and rotation order. Fewest-in-flight uses only the last two criteria. Without admission, reservations can exceed the soft limit.
- A request larger than every worker budget cannot fit. A temporary shortage leads to waiting subject to queue limits and deadlines.

For equal capacities, three long requests reserve 1,560 blocks on D0 while eight short ones reserve 384 on D1. Fewest-in-flight selects D0 for the next short request. KV routing selects D1.

## Backfill and aging

```text
if head fits on any available D:
    dispatch head first
elif backfill enabled:
    if head waited >= 500 ms or bypasses >= 4:
        if global protection: pause backfill
        if local protection: retain target or choose D with most free blocks
    inspect at most 8 entries after head in queue order
    take the first unexpired, strictly smaller job fitting an unprotected D
    increment head.bypasses only after reservation succeeds
```

Local protection keeps its target until it becomes ineligible. The head can still run on any worker that frees enough space. Four bypasses trigger protection but other workers may keep backfilling. The scheduler checks age on dispatch attempts. These rules cannot guarantee completion before the deadline.

Suppose D0 and D1 have 150 and 400 blocks free and the head needs 520. Independent replicas cannot pool those blocks. Protecting D1 lets D0 take three 48-block jobs with six blocks to spare. If D0 frees 520 blocks first, the head takes priority there.

![Dispatch order for seed 1101](charts/p5_dispatch.en.svg)

In the [request table](benchmarks/p5_locality/requests.csv), compare seed 1101 and request `r000154`. Queue time fell from 603.36 ms to about 0.005 ms, but dispatch to first token still took 1,309.29 ms, exceeding the one-second limit.

## Reservation lifecycle

| Event | State change |
|---|---|
| `reserve` | Select workers and issue an attempt-specific ticket in one event-loop turn. Charge prefill load, decode blocks and in-flight count. |
| `prefill_done` | Release prefill input load only. The engine and connector own remotely readable KV. |
| `cancel` | Mark cleanup pending. HTTP disconnection alone cannot confirm backend release. |
| `confirm_released` | Settle the matching ticket once. Stale and duplicate callbacks cannot subtract twice. |
| Post-dispatch failure | Halt new dispatch and retain unresolved reservations for audit. An isolated metrics timeout does not trigger this path. |

Selection scans P and D workers in O(P+D). A bounded scan of K candidates costs O(KD) with K at most eight. One wakeup may trigger multiple attempts. State grows linearly with active requests, waiters and workers. One event loop owns the ledger. Independent routers could promise the same capacity twice and would need explicit ownership or atomic reservations with idempotent retries.

## Experimental checks

[Single-decoder trials](benchmarks/p4_capacity/paired.csv) compare FIFO with backfill plus aging, so the effect of aging alone is unknown. [Dual-decoder trials](benchmarks/p5_locality/paired.csv) change the protection scope. The [event table](benchmarks/p5_locality/other_d.csv) records 21 backfills for 13 protected heads, with no assignment to the protected worker. Local protection passed 741 of 1,024 requests and the baseline without admission passed 746. See the [full report](benchmarks/report.en.md) for conditions and limits.

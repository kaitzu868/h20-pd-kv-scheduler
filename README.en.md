# Disaggregated Prefill and KV-Aware Scheduling on Four H20 GPUs

<p align="center">
  <a href="README.md">简体中文</a> | <b>English</b>
</p>

Four **H20 96 GB** GPUs serve **Qwen3-32B-FP8** with vLLM V1 and NIXL KV transfer over NVLink. Beyond external block-level reservation, bounded backfill and local decoder protection, v1.5 adds a whole-row GQA NIXL data-plane fix (`blhnc_row`), precision-matched TP2 hybrid parallelism sweeps and normal-VRAM saturation boundaries.

![In 2P2D the router forwards metadata. Decode initiates a read and KV moves from prefill to decode over NVLink.](docs/charts/architecture.en.svg)

---

## Benchmark highlights

One host with NV18 between every pair, one replica per GPU, TP=1, BF16 KV and prefix caching off. P denotes a prefill GPU and D a decode GPU. Goodput counts requests per second that meet both first-token and per-output-token latency targets.

| Measurement | Result | Conditions |
|---|---|---|
| **Whole-row GQA NIXL patch (v1.5)** | **16.8×** faster 2P2D and **60×** faster TP2-PD copies; sync `post` **305 → 1.66 ms** | In-memory `blhnc_row` fix for vLLM 0.35.0 GQA packing. Un-instrumented Nsight: 2P2D 136.8 → 8.1 ms, TP2-PD 326.0 → 5.4 ms |
| **TP2 hybrid & saturation (v1.5)** | 3P1D mixed peak **3.18 req/s**; colocated decode **4.0 req/s (100%)** | Precision-matched 32B-FP8 TP2 sweep plus normal-VRAM mirror inversion (64 / 192 / 240+ passing seqs) |
| **GPU allocation (v1)** | Goodput **+6.2%** steady and **+7.2%** under bursts | 3P1D vs. four colocated replicas. On the same burst workload, 2P2D lost 22.8% |
| **KV admission and backfill** | Short-request SLO pass rate **+5.14 percentage points** | 3P1D, 14 GiB on D. Backfill with aging vs. strict FIFO |
| **Local protection** | Short-request p99 TTFT **down 327 ms** | 2P2D, 8.5 GiB per D. Protect one decoder vs. both |
| **Transfer accounting** | **11.77 TiB**, maximum gap 6 KiB | NIXL bytes vs. NVLink receive counters per decoder across 120 disaggregated runs |
| **GPU timeline** | 2 GiB of copies spanned **40.10 ms** | Separate Nsight Systems capture. The window of 5,376 copies on D0 intersected two CUDA Graph executions |
| **Coverage** | **139 runs, 27,096 requests** | Includes calibration, sweeps and probes. 27,095 returned. One admission timeout counts against the SLO |

The gains come from separate comparisons and cannot be added. Local protection lowered short-request p99 TTFT for all four seeds, yet five fewer requests met both targets than with admission disabled.

![v1.5 whole-row GQA optimization: 2P2D sync post_xfer latency and un-instrumented Nsight GPU transfer spans on 2P2D and TP2-PD](docs/charts/v15_whole_row_gqa.en.png)

---

## Project layout

| Directory | Contents |
|---|---|
| [pd_scheduler/](pd_scheduler/) | KV scheduling, open-loop SSE replay, continuous sampling and run recovery |
| [scripts/](scripts/) | Experiment runners, workload traces, deployment kits, checks and plots |
| [tests/](tests/) | Scheduling, recovery, data integrity and deployment tests |
| [docs/](docs/) | Design notes, benchmark reports, exported measurements and figures |

---

## Quick start

Run from the repository root. Recomputing metrics needs only the Python 3.10+ standard library. Linux with Python 3.12 is recommended for the full suite. Both steps run without GPUs.

```bash
# Recompute the published results
python scripts/tools/check_results.py

# Install client dependencies and run the regression suite
python -m pip install -r requirements.txt
python -m unittest discover -v
```

---

## Documentation and data

- **[v1.5 NIXL data-plane optimization, TP2 & saturation report](docs/v15.en.md)** · [v1.5 exported tables](docs/benchmarks/v15_optimization/bundles.json)
- **[v1 full benchmark report](docs/benchmarks/report.en.md)** · [Measurements and checksums](docs/benchmarks/README.en.md)
- [Architecture](docs/architecture.en.md) · [Scheduler](docs/scheduler.en.md) · [Nsight Systems analysis](docs/profiling.en.md)
- [Environment and reproduction](docs/reproduce.en.md) · [Use of code, data and figures](docs/usage.md)

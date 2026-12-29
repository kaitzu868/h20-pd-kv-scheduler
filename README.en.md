# Disaggregated Prefill and KV-Aware Scheduling on Four H20 GPUs

<p align="center">
  <a href="README.md">简体中文</a> | <b>English</b>
</p>

Four **H20 96 GB** GPUs serve **Qwen3-32B-FP8** with vLLM V1. NIXL transfers KV over NVLink. An external scheduler reserves KV blocks, bounds backfill and protects one decoder for an aging request. Open-loop replay tests how to split GPUs between prefill and decode and how to reduce head-of-line blocking under tight KV budgets.

![In 2P2D the router forwards metadata. Decode initiates a read and KV moves from prefill to decode over NVLink.](docs/charts/architecture.en.svg)

---

## Benchmark highlights

One host with NV18 between every pair, one replica per GPU, TP=1, BF16 KV and prefix caching off. P denotes a prefill GPU and D a decode GPU. Goodput counts requests per second that meet both first-token and per-output-token latency targets.

| Measurement | Result | Conditions |
|---|---|---|
| **GPU allocation** | Goodput **+6.2%** steady and **+7.2%** under bursts | 3P1D vs. four colocated replicas. On the same burst workload, 2P2D lost 22.8% |
| **KV admission and backfill** | Short-request SLO pass rate **+5.14 percentage points** | 3P1D, 14 GiB on D. Backfill with aging vs. strict FIFO |
| **Local protection** | Short-request p99 TTFT **down 327 ms** | 2P2D, 8.5 GiB per D. Protect one decoder vs. both |
| **Transfer accounting** | **11.77 TiB**, maximum gap 6 KiB | NIXL bytes vs. NVLink receive counters per decoder across 120 disaggregated runs |
| **GPU timeline** | 2 GiB of copies spanned **40.10 ms** | Separate Nsight Systems capture. The window of 5,376 copies on D0 intersected two CUDA Graph executions |
| **Coverage** | **139 runs, 27,096 requests** | Includes calibration, sweeps and probes. 27,095 returned. One admission timeout counts against the SLO |

The gains come from separate comparisons and cannot be added. Local protection lowered short-request p99 TTFT for all four seeds, yet five fewer requests met both targets than with admission disabled.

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

- **[Full benchmark report](docs/benchmarks/report.en.md)** · [Measurements and checksums](docs/benchmarks/README.en.md)
- [Architecture](docs/architecture.en.md) · [Scheduler](docs/scheduler.en.md) · [Nsight Systems analysis](docs/profiling.en.md)
- [Environment and reproduction](docs/reproduce.en.md) · [Use of code, data and figures](docs/usage.md)

# 四卡 H20 上的 PD 分离与 KV 感知调度

[![Verify](https://github.com/kaitzu868/h20-pd-kv-scheduler/actions/workflows/verify.yml/badge.svg?branch=main)](https://github.com/kaitzu868/h20-pd-kv-scheduler/actions/workflows/verify.yml) ![Python 3.12](https://img.shields.io/badge/Python-3.12-356A94)

**简体中文** · [English](README.en.md)　｜　[系统架构](docs/architecture.md) · [调度算法](docs/scheduler.md) · [实测数据](results/README.md) · [复现实验](docs/reproduce.md)

**同一组突发请求，四副本混布有 54 条未达标，2P2D 有 225 条，3P1D 只有 4 条。** 在这组输入偏长的合成流量下，增加一张预填充卡比降低解码时延更有效。相对混布，3P1D 的达标吞吐提高 7.2%，2P2D 下降 22.8%。

vLLM V1 执行推理，NIXL 传输 KV。项目在引擎外实现请求调度、压测和测量，分别验证布局选择与受限 KV 下的队头阻塞。

![2P2D 请求路径。路由器转交元数据，D 发起拉取，KV 经 NVLink 从 P 到 D](assets/architecture.svg)

## 核心实现

| 模块 | 解决的问题 |
|---|---|
| [KV 调度器](src/pd_router.py) | 派发前按块预留，队首阻塞时有界回填，只保护一张解码卡 |
| [开环回放](src/replay.py) | 固定到达时刻，转交 KV 元数据，从计划到达算到 SSE 首字 |
| [连续采样](src/sampling.py) | 每 500 ms 记录引擎水位和路由预留，隔离指标请求超时 |
| [实验管理](runtime/manage.py) | 校验批次收据，恢复中断任务，限制运行时长 |

## 四张卡怎么分

单机 4×H20 96 GB，每卡一份 Qwen3-32B-FP8，TP=1，BF16 KV，关闭前缀缓存。合成流量中约两成长请求贡献了近八成输入 token。每种布局用相同的最少在途策略跑三个种子，每次 120 秒、256 条请求。上文为合计，表中为各指标的中位数。短、长请求的首字时限分别为 1 秒和 4 秒，TPOT 均不得超过 80 ms。

| 布局 | 达标请求/秒 | 相对混布 | 短请求 TTFT P99 | 短请求 TPOT P99 |
|---|---:|---:|---:|---:|
| 四副本混布 | 1.975 | 基准 | 2,150 ms | 70.5 ms |
| 2P2D | 1.525 | −22.8% | 3,200 ms | **26.9 ms** |
| 3P1D | **2.117** | **+7.2%** | **896 ms** | 30.4 ms |

![双倍突发期间三种布局的逐请求首字延迟与各自时限之比](assets/p3_burst.png)

[2,304 条请求](results/p3_layout/burst_requests.csv) · [四布局初筛与精测图](assets/p3_layout_comparison.png)

2P2D 的生成延迟最低，但 225 条未达标请求中，**215 条仅从派发到 P 返回就已超过首字时限**。这个阶段包含排队、预填充计算与控制响应。[布局实验](results/p3_layout/README.md) · [超时分解](results/p3_layout/overview.json) · [测量口径](docs/methodology.md)

## 长请求等空间时，另一张卡能否继续接单

[调度器](src/pd_router.py)按块预留 KV。队首暂时放不下时，最多向后检查 8 条请求。队首等满 500 ms 或被绕过 4 次后，只为它保留一张 D，另一张仍可接收短请求。

![种子 1101 中，D1 为队首留空间，D0 提前接收三条短请求，其中两条由超时变为达标](assets/p5_dispatch.svg)

- [单 D，14 GiB](results/p4_capacity/README.md)　相对严格 FIFO，回填加老化保护让短请求达标率提高 **5.14 个百分点**。
- [双 D，每卡 8.5 GiB](results/p5_locality/README.md)　相对全局保护，局部保护让短请求排队和首字 P99 分别降低 **417 ms 和 327 ms**。合计 1,024 条中，局部保护达标 741 条，无准入基线达标 746 条。

上述百分比和延迟变化取四组配对差的中位数。正常容量下的布局精测没有触发回填，三项收益不能相加。

## 跨卡传输与 CUDA Graph

120 组 PD 实验合计传输 **11.77 TiB**。UCX 日志记录 CUDA IPC 路径。逐组逐卡核对 NIXL 与 NVLink 接收计数，最大绝对差为 6 KiB。

另一次独立采集回放 6 条请求。D0 上的 2 GiB 传输段跨越两次 Graph 执行，首末复制相距 40.10 ms，5,376 次复制事件累计 19.96 ms。事件同时发生不能证明端到端节省了多少时间。

![D0 的两次 CUDA Graph 执行、独立内核与四条复制流](assets/p5_graph_p2p.png)

<details>
<summary>为什么 64 KiB 小复制值得关注？</summary>

在这个 2 GiB 片段里，64 KiB 复制占 16.2% 的字节，耗时占复制事件时长之和的 76.0%。合并复制是否有效还需要单独验证。

![按复制粒度比较次数、字节与事件时长](assets/p5_copy_size.png)

</details>

[事件与统计口径](docs/profiling.md) · [四卡全景](results/p5_locality/nsys.png) · [双卡输出与异常回收](results/p2_correctness/README.md)

## 复核实测结果

运行 `python tools/check_results.py`，从已发布的表格复算 **139 组四卡实验、27,096 条请求**的达标数、策略差异和传输量。只需 Python 3.10 及以上版本的标准库。

[核心源码](src/) · [实验脚本](experiments/) · [逐组数据](results/README.md) · [统计口径](docs/methodology.md) · [环境与复现](docs/reproduce.md) · [代码、数据和图表的使用范围](docs/usage.md)

# 系统架构与源码导览

[English](architecture.en.md) · [首页](../README.md) · [调度策略](scheduler.md) · [测量方法](methodology.md) · [复现指南](reproduce.md) · [实验索引](benchmarks/README.md)

![控制信息和 GPU 数据路径](charts/architecture.svg)

## 沿一条 8K 请求读代码

1. [workload.py](../pd_scheduler/workload.py) 生成固定到达时刻和长度。[replay.py](../pd_scheduler/replay.py) 的 `run` 按单调时钟发流。计划时刻同时决定首字计时原点和截止时间。
2. [pd_router.py](../pd_scheduler/pd_router.py) 的 `AdmissionQueue.attempt` 检查队首、回填和保护。`Router.reserve` 按策略选择 D，按未完成的输入 token 总量选择 P。8,192 输入加 128 输出上限需 520 个软预留块。选择和写账之间没有异步让出点。
3. `transfer` 向 P 发送非流式请求，设置 `max_tokens=1`。检查响应中的远端块 ID 和拉取标志。P 返回只完成控制交接，路由器调用 `prefill_done` 扣除 P 负载，D 预留继续生效。
4. 原请求与 KV 元数据一起交给 D。vLLM 的 NixlConnector 发起读取，数据从 P 流向 D。64 层、8 个 KV 头、每头 128 维、K/V 各一份、每元素 2 字节，输入每 token 对应 256 KiB KV。8K 输入传 2 GiB，未来输出的 8 块只计入预算。
5. D 返回 SSE。首字取流中第一个可见输出。正常结束调用 `confirm_released`。超时需要区分排队未派发和后端可能仍在执行两种情形，详见[回收约束](scheduler.md)。

单机上每个引擎都是 TP=1 的独立副本。混布由外部客户端分流，每个请求在一个副本上完成。分离时一条请求经过一个 P 和一个 D。实际测量范围没有原生 DP 进程组、跨层流水线或 TP 集合通信。配置中还有其他[候选布局](layouts.md)。

## 源码入口

| 问题 | 入口 | 重点检查 |
|---|---|---|
| 什么时间算到达 | [workload.py](../pd_scheduler/workload.py)、[replay.py](../pd_scheduler/replay.py) | 计划发流、迟发、首末 token、排队上限 |
| 谁能派发 | [pd_router.py](../pd_scheduler/pd_router.py) | `Ticket`、`reserve`、`attempt`、`confirm_released` |
| 怎样启动引擎 | [h20.py](../pd_scheduler/runtime/h20.py)、[pair_prep.py](../scripts/experiments/p2_correctness/pair_prep.py) | 实例、角色、环境、模型和连接器参数 |
| 如何观测 | [sampling.py](../pd_scheduler/sampling.py)、[audit.py](../pd_scheduler/audit.py) | 500 ms 独立采样，300 ms 超时，前后计数差 |
| 如何恢复实验 | [campaign.py](../pd_scheduler/runtime/campaign.py)、[manage.py](../pd_scheduler/runtime/manage.py) | 计划指纹、收据、超时与恢复 |
| 如何进入阶段实验 | [P3](../scripts/experiments/p3_layout/p3.py)、[P4](../scripts/experiments/p4_capacity/p4.py)、[P5](../scripts/experiments/p5_locality/p5.py) | 布局初筛、单 D 配额、双 D 保护范围 |
| 如何复算 | [tests](../tests/)、[scripts/tools/check_results.py](../scripts/tools/check_results.py)、[绘图脚本](../scripts/tools/plot_results.py) | 本地模拟、统计检查、可重绘图表 |

[pd_scheduler/](../pd_scheduler/) 放置调度和回放逻辑，[pd_scheduler/runtime/](../pd_scheduler/runtime/) 管理实验生命周期，[scripts/experiments/](../scripts/experiments/) 按 P1–P5 组织。部署前用 [stage.py](../scripts/stage.py) 在新目录生成兼容旧文件名的运行副本，保持脚本字节、历史收据与离线包对应。测试集中于 `tests/`，报告与原始导出表位于 [实验记录](benchmarks/README.md)。部署前区分历史方案和实际配置，历史 [v2 PDF](design/h20-proposal-v2.pdf) 含未实施选项。

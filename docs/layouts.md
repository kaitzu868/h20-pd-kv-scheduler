# 八种部署布局与并行策略

以下列出 `h20.py` 支持的八种配置，其中六种 TP=1 布局已实测，两种 TP=2 布局仅验证启动参数。PD 分离是服务阶段拆分，可以和副本并行、张量并行组合。

下表是在本地用 h20.worker 逐个生成启动配置的结果。M 表示同一实例处理两个阶段，P 表示 Prefill，D 表示 Decode。括号内是 GPU 编号，逗号连接的两张卡共同承载同一个 TP=2 实例。

| 布局 | GPU 与实例 | 并行与通信 |
| --- | --- | --- |
| single | M(0) | 单卡混布，TP=1，单卡参照 |
| mixed | M(0)、M(1)、M(2)、M(3) | 四个独立混布副本，外部按请求分流。单个请求无需跨副本传 KV |
| pair | P(0)、D(1) | 两卡 1P1D，验证跨实例 KV 传输与输出一致性。两侧都没有多副本选路 |
| 1p3d | P(0)、D(1)、D(2)、D(3) | 一个 P，三个 D，可比较 D 端选路和准入 |
| 2p2d | P(0)、P(1)、D(2)、D(3) | 两个 P、两个 D，两侧独立选实例。每个请求只选一对 P、D |
| 3p1d | P(0)、P(1)、P(2)、D(3) | 三个 P，一个 D。可测 P 端分流和 D 端准入，无法比较多个 D 的选路 |
| tp2-mixed | M(0,1)、M(2,3) | 两个独立混布副本，每个副本内部 TP=2，有组内集合通信 |
| tp2-pd | P(0,1)、D(2,3) | 一个双卡 P 和一个双卡 D。组内 TP 通信，组间传 KV，没有多 D 选路 |

前六种布局计划用 Qwen3-32B-FP8，后两种用 Qwen3-32B BF16。两类实验默认保留 BF16 KV。若要单独衡量 TP 的影响，需要固定模型精度和负载。

## 容易说错的地方

1. **副本数和 vLLM 原生 DP 参数有区别。** mixed 在服务层可描述为四副本数据并行。h20.py 为每个副本分别启动 vLLM 服务，使用外部路由器分配请求，未设置 --data-parallel-size 4。tp2-mixed 同理。
2. **D 端策略随实验变化。** P 端按未完成的提示词 token 总量选负载较小的实例。D 端可用最短队列或基于 KV 预算的选路，准入控制单独开关。只有 1p3d 和 2p2d 能比较多 D 选路。软预留不能等同于引擎实际锁定显存块。
3. **传输方向和发起方向不同。** 当前配置是 NixlConnector 拉取模式。P 生成 KV，客户端把传输元数据转给 D，D 发起读取，KV 数据从 P 到 D。客户端不转发 KV 张量。
4. **配置只能证明设计。** TP 组内预期有 AllReduce 等集合通信。已实测的 TP=1 分离布局有 NVLink 计数、NIXL 字节和 UCX 协议证据。TP=2 的通信与带宽竞争没有本项目的实测结果。
5. **未启用 PP 或 EP。** 没有按层做流水线切分，主模型为稠密模型。PD 将一次请求分成两个推理阶段，两端各自具备执行完整模型的能力。

## 代码定位

- [布局与进程参数](../pd_scheduler/runtime/h20.py)
- [分组和消融策略](../pd_scheduler/runtime/campaign.py)
- [P/D 选路与准入](../pd_scheduler/pd_router.py)
- [传输元数据交接](../pd_scheduler/replay.py)

实测范围见[双卡验收](benchmarks/p2_correctness/README.md)、[四卡主线](benchmarks/p3_layout/README.md)、[受限 KV 补测](benchmarks/p4_capacity/README.md)和[双 D 局部保护](benchmarks/p5_locality/README.md)。

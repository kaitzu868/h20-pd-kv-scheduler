# KV 感知路由、准入与单卡保护

[首页](../README.md) · [实现](../src/pd_router.py) · [回放调用方](../src/replay.py) · [单元测试](../tests/test_phase0.py) · [多 D 对照](../results/p5_locality/README.md)

**English overview.** Routing ranks eligible workers. Admission checks the remaining soft budget. Backfill admits the oldest smaller request that fits within a bounded scan. Once the head has waited 500 ms or has been bypassed four times, local protection excludes one decode worker from backfill. The head can use any eligible worker that becomes available. This is a single-owner router.

## 1. 分开计算负载与可用空间

对请求 i，记 `bᵢ = ceil((输入长度 + 最大输出长度) / 16)`。短请求 512→256 占 48 块，长请求 8,192→128 占 520 块。路由器从派发前就开始记账，引擎按实际生成进度分配物理块。采样水位有延迟，与软预留存在重叠，不应直接相加。

- P 端比较当前尚未完成的输入 token 总量。输入长度只近似反映预填充工作量。
- D 端先排除下线实例、总预算无法独立容纳本请求的实例和本次回填的保护目标。开启准入后，进一步要求 `used[d] + bᵢ ≤ capacity[d]`。
- 在合格卡中，KV 路由按 `((used[d] + bᵢ) / capacity[d], 在途数, 轮转次序)` 做字典序比较。最短队列基线只看在途数与轮转。关闭准入时，软预留可以超过软上限。
- 单条请求超过所有卡总预算属于不可满足的配置。暂时没有可用空间则等待，受队列上限和截止时间约束。

假设同容量 D0 有三条长请求，D1 有八条短请求，当前分别占 1,560 和 384 块。新来一条 48 块短请求，最少在途会选 D0，KV 路由会选 D1。启用准入和改变选路是两项独立操作。

## 2. 队首阻塞时怎样选择候选

以下伪代码省略了入队、过期清理和异常回收。代码在每次尝试派发时重新检查条件。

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

保护对象是队首，保护目标是为它积累可用容量的一张 D。选中后目标保持稳定，失效时重选。队首可去任意能容纳它的可用卡。四次绕过是触发保护的条件，局部保护时其他卡仍可回填。500 ms 在调度尝试中判断。两者都不能保证长请求一定在截止时间前完成。

假设 D0、D1 分别余 150 和 400 块，队首要 520 块。单卡副本无法合并两张卡的空闲量。已触发局部保护时，D1 留给队首，D0 可接三条各 48 块的短请求，剩 6 块。若 D0 反而先释放到 520 块，队首同样优先。

![种子 1101 实测的派发顺序](../assets/p5_dispatch.svg)

在[逐请求记录](../results/p5_locality/requests.csv)中按种子 1101 和 `r000154` 配对。全局保护下排队 603.36 ms，局部保护下约 0.005 ms。后者从派发到首字仍需 1,309.29 ms，已超过短请求的 1 秒门槛。改善排队未必增加达标数。

## 3. 账本一致性与开销

| 事件 | 状态变化 |
|---|---|
| `reserve` | 当前事件循环同步选卡并生成带尝试编号的票据，增加 P 输入量、D 预留和在途数 |
| `prefill_done` | 只结算 P 输入量。P 端可被远程读取的 KV 由引擎和连接器管理 |
| `cancel` | 标记待清理，不能以 HTTP 断开代替后端释放确认 |
| `confirm_released` | 匹配当前票据再结算，旧票据或重复回调不重复扣减 |
| 派发后异常 | 回放停止新派发，保留未决预算以供核对。采样接口独立失败不会触发这条路径 |

一次选卡扫描 P 和 D，耗时 O(P+D)。单次候选判断最坏检查 K 个请求各自可用的 D，耗时 O(KD)，K 上限为 8。一次唤醒可能触发多个等待者重试，不能把单次判断成本当成整轮事件循环开销。账本、等待队列与各卡计数随活跃请求、排队请求和实例数线性增长。

当前设计要求一个事件循环拥有账本，多个进程各持一份副本可能同时承诺同一份容量。扩展时需要分片所有权或原子预留与幂等重试。项目未实测多路由器一致性、预测式预留或热切换。

## 4. 如何检验策略

[P4](../results/p4_capacity/README.md) 固定 3P1D 配额，对照 FIFO 与回填加老化。它不能单独识别老化的贡献。[P5](../results/p5_locality/README.md) 固定 2P2D 配额，只改变保护范围。用 [other_d.csv](../results/p5_locality/other_d.csv) 核验保护卡、实际派发卡、回填请求和队首顺序。四个种子上 13 个受保护队首共发生 21 次异卡回填，未发现冲突。无准入基线达到 746/1,024，局部保护为 741/1,024。结论限于需要准入时两种保护范围的比较。

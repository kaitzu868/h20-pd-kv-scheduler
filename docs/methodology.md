# 实验设计与结论边界

[首页](../README.md) · [逐组数据索引](../results/README.md) · [复算](reproduce.md)

**English summary.** Goodput counts successful requests meeting both TTFT and TPOT limits per second of offered load. TTFT starts at scheduled arrival. Short and long limits are 1 s and 4 s respectively, with an 80 ms TPOT limit for both. P3 compares medians across three matched seeds. P4 and P5 report medians of four paired differences. Synthetic traces and fixed layouts limit generalization.

## 如何读一次回放

- 短请求为 512 输入和 256 输出，长请求为 8,192 输入和 128 输出。计划到达时间固定，回放器单独记录迟发。突发轨迹每段 40 秒，按 1.6、3.2、1.6 req/s 发出，总计 256 条。稳态每秒 2 条，共 240 条。
- TTFT 从计划到达到首个输出。TPOT 为首末输出间隔除以输出 token 数减一。短请求首字门槛 1 秒，长请求 4 秒，TPOT 均为 80 ms。返回失败、拒绝和超时保留在达标率分母中。Goodput 为同时达标的成功数除以发流窗口秒数，排空时间单列。
- 各组按长度独立计算 P99，再对多个种子汇总。单组 51 条长请求的近邻秩 P99 就是最大值。不同阶段的 P99 可能落在不同请求上，不能直接相加。
- 139 组是四卡覆盖范围，含标定、粗扫、探针。发出 27,096 条，返回 27,095 条，P4 有一条准入超时。分组和未返回情况见[统计范围](../results/README.md)。

## P3　布局对照

先以种子 42 做每点 60 秒的四布局筛选，1P3D 在 2 req/s 下只有 3/120 达标。精测固定最少在途策略，比较混布、2P2D、3P1D，种子为 101、202、303，各 120 秒。突发下三种布局达标数中位数为 237、183、254。由此得到 `183/237−1 ≈ −22.8%` 和 `254/237−1 ≈ +7.2%`。稳态 3P1D 相对混布为 +6.2%。

| 突发短请求 P99 的组中位数 | 2P2D | 3P1D |
|---|---:|---:|
| 路由排队 | 0.019 ms | 0.012 ms |
| 派发至 P 返回 | 3,121 ms | 807 ms |
| P 返回至首字 | 145 ms | 135 ms |

[超时分解](../results/p3_layout/overview.json)显示，2P2D 中 215/225 条违约请求仅在 P 服务阶段就耗尽首字预算。排查应优先覆盖 P 端引擎排队、预填充和控制响应。该对照不能进一步定位到某个内核。[完整分析](../results/p3_layout/README.md)

## P4　单 D 的受限容量

![四组回填收益与种子 707 的水位](../assets/p4_constrained_kv.png)

3P1D 的 D 端为 14 GiB。C2 同时引入有界回填和老化，相对 C1 严格 FIFO 的短达标率提升 5.14 个百分点，排队 P99 下降 314 ms。种子 606 中整体少达标两条。图中单组物理 KV 峰值为 67.37%，全轮最高为 70.39%。路由器预留最大输出并覆盖在途预填充，物理占用按进度增长。[逐请求反例](../results/p4_capacity/README.md) · [English figure](../assets/p4_constrained_kv.en.png)

## P5　双 D 的保护范围

![双 D 下的短请求配对结果和总达标变化](../assets/p5_locality_comparison.png)

2P2D 每张 D 配额 8.5 GiB。C2-L 对 C2-G 的四组净增达标数为 +18、0、−1、+3，配对差中位数为 1.5 条，即 +0.0125 req/s。短请求 TTFT P99 在四组都下降。无准入基线 B0 仍多达标 5 条。P4 和 P5 均未观测到 D 抢占，不能据此声称准入消除了抢占。[五策略对照](../results/p5_locality/README.md) · [English figure](../assets/p5_locality_comparison.en.png)

## 通信与正确性

- [双卡验收](../results/p2_correctness/README.md)中，默认模式一条 8K 请求分叉。单卡也出现配置相关差异。在批次不变模式下重建同模式单卡基准后，五条固定请求共 1,152 个输出 token 全部匹配。这个结论不覆盖所有性能回放。
- 88 组 P3、10 组 P4、22 组 P5 的 PD 实验累计核对 11.77 TiB。独立 Nsight 窗口中 5 个 512 输入和 1 个 8K 输入对应 2.625 GiB。最大 2 GiB 段跨度 40.10 ms，包括事件间隙，不能据此估计链路极限或通信隐藏率。[逐进程记录](../results/p5_locality/nsys.csv)
- 测量限于单机、TP=1、固定角色和关闭前缀缓存。八卡、动态角色切换、跨机 RDMA、TP=2 性能和 Mooncake 后端对照均未纳入结果。

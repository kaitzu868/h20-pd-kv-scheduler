# 设计取舍 · Design decisions

[系统架构](architecture.md) · [调度实现](scheduler.md) · [实测索引](benchmarks/README.md) · [初期方案 PDF](design/h20-proposal-v2.pdf)

## 为什么先比较布局

固定 Qwen3-32B-FP8、TP=1、BF16 KV 和最少在途请求策略，改变四张卡的分工。长输入让预填充压力集中。P3 先问增加解码副本能否弥补预填充排队，再根据首字延迟和生成速度分别判断。真实流量的输入分布或前缀复用率改变后需要重新选型。

## 为什么单独限制 KV

P3 精测的 D 端最高采样水位只有 21.42%，没有触发回填。为隔离调度效果，P4 固定 3P1D，把 D 的 KV 限制为 14 GiB，对比 FIFO 和回填加老化。P5 固定 2P2D，每张 D 8.5 GiB，在相同准入规则下比较两种保护范围。软预留覆盖整个在途请求，和实际驻留块数分开统计。

## 哪些仍是候选方案

PDF 保留早期假设。实际测量只覆盖 TP=1，未测前缀联合路由、TP=2 性能或 Mooncake 对照。模型执行和 KV 传输使用现有引擎和连接器，外部控制逻辑见[源码导览](architecture.md)。

## English

P3 varies the prefill and decode split under the same fewest-in-flight policy. Peak sampled decode KV usage was 21.42% in the matched trials, with no backfill. P4 therefore isolates FIFO versus backfill with aging on one constrained decoder. P5 varies the protection scope on two constrained decoders. Reservations cover in-flight requests and are tracked separately from resident KV blocks.

The PDF describes early hypotheses. TP=2 performance, joint prefix routing and Mooncake comparisons were not measured. Layout gains and admission-policy gains come from different conditions.

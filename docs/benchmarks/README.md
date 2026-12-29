# 实验索引与复核指南

[综合报告](report.md) · [English](README.en.md) · [项目首页](../../README.md) · [复现指南](../reproduce.md) · [调度算法](../scheduler.md) · [运行与恢复](../operations.md) · [布局配置](../layouts.md)

## 从问题找到数据

| 问题 | 结论与报告 | 可直接查看的证据 |
| --- | --- | --- |
| 并发上限如何选取？ | [P1 单卡标定](p1_calibration/README.md)　64 / 128 路对照，单列超时组与补测 | [主表](p1_calibration/single.csv) · [未通过组](p1_calibration/excluded.json) · [补测](p1_calibration/supplement/single.csv) |
| 拉取 KV 后生成是否一致？ | [P2 双卡对照](p2_correctness/README.md)　默认模式出现差异，批次不变模式下固定样例对齐 | [逐次比对与恢复探针](p2_correctness/verification.json) |
| 同一批请求用什么布局？ | [P3 四卡对照](p3_layout/README.md)　四种布局初筛，三种布局精测 | [逐组](p3_layout/trials.csv) · [配对](p3_layout/paired.csv) · [超时](p3_layout/overview.json) · [传输](p3_layout/transport.csv) |
| 队首阻塞时回填有用吗？ | [P4 单 D，14 GiB](p4_capacity/README.md)　FIFO 对比回填与老化保护 | [逐组](p4_capacity/trials.csv) · [配对](p4_capacity/paired.csv) · [请求](p4_capacity/requests.csv) · [采样](p4_capacity/samples.csv) |
| 只保护一张 D 有什么代价？ | [P5-A 双 D，每卡 8.5 GiB](p5_locality/README.md)　五策略轮换，四种子配对 | [逐组](p5_locality/trials.csv) · [请求](p5_locality/requests.csv) · [回填](p5_locality/other_d.csv) · [达标变化](p5_locality/transitions.csv) · [采样](p5_locality/samples.csv) |
| 传输量与链路怎样核验？ | [P5-C 独立采集](p5_locality/README.md)　四卡进程映射与 P2P 字节核对 | [时间线](p5_locality/nsys.png) · [逐进程](p5_locality/nsys.csv) · [逐 D 硬件计数](p5_locality/transport.csv) |

## 139 组的统计范围

| 阶段 | 组数构成 | 发出 | 返回 | 进入主对照的组数 |
| --- | --- | ---: | ---: | ---: |
| P3 | 9 标定 + 44 粗扫 + 54 精测 | 19,032 | 19,032 | 54 |
| P4 | 2 探针 + 8 配对实验 | 2,432 | 2,431 | 8 |
| P5-A | 2 探针 + 20 正式组 | 5,632 | 5,632 | 20 |
| 合计 | 139 组 | 27,096 | 27,095 | 82 |

P4 有一条准入超时，计入发出数和 SLO 分母。P1、P2、预热、连通性探针及独立 Nsight 窗口不计入表内。传输量覆盖其中 88 + 10 + 22 组 PD 实验，排除了混布。P3 用各布局的 Goodput 中位数之比，P4 和 P5 在同种子内做差后取中位数。种子数有限，结果只描述本次轨迹。

## 如何重算

[逐请求和 GPU 事件分析](../profiling.md) · [English](../profiling.en.md)

可在仓库根目录执行 `sha256sum -c docs/benchmarks/SHA256SUMS` 逐文件核对基准数据与请求轨迹。

在仓库根目录运行 `python scripts/tools/check_results.py`。脚本基于已提交的 CSV 和 JSON，检查组数、P3 布局比值、P4/P5 配对结果和传输量。对 P5 正式组的 5,120 条请求还会重算达标数与短请求 P99，逐次校验回填时被保护的 D。执行 `python scripts/tools/check_results.py --write-figure` 可重绘中英两版[派发图](../charts/p5_dispatch.svg)。安装 Matplotlib 后，运行 [`python scripts/tools/plot_results.py`](../../scripts/tools/plot_results.py) 可用仓库内的表格重绘 P3、P4、P5 的中英文对照图。只需英文图时可加 `--lang en`，无需中文字体。

- **追踪一条请求**　按 `seed + policy + id` 连接 P5 请求记录。用 `backfill_for` 查队首，用 `excluded_d` 和 `d` 对照保护卡和实际派发卡。按同种子的 `C2-G` 与 `C2-L` 比较时，先核对两组的 `trace_sha`。
- **解释一次未达标**　比较 `planned_ms`、`dispatch_ms`、`first_ms`。TTFT 包含迟发和路由等待，路由排队只占其中一段。500 ms 采样不能排除更短的尖峰。
- **查看离线图表**　克隆后在浏览器打开 [P1](p1_calibration/H20.html)、[P3](p3_layout/H20.html)、[P4](p4_capacity/H20.html) 的 HTML 文件。GitHub 文件页主要展示源码。
- **重做原始审计**　各报告中的 `out/`、`runs/` 路径是实验机或本地归档路径。含设备标识的日志、ZIP、Nsight 原始文件及模型没有提交。需持有相应原始归档及校验值才能运行 [P2](../../scripts/experiments/p2_correctness/p2_review.py)、[P3](../../scripts/experiments/p3_layout/p3_finish.py)、[P4](../../scripts/experiments/p4_capacity/p4_review.py)、[P5](../../scripts/experiments/p5_locality/p5_review.py) 的原始复核流程。表格复算不替代硬件采集。

## 实验设计与配置

[初期设计](../design.md)与[技术方案 v2](../design/h20-proposal-v2.pdf)记录了最初的候选配置，最终配额和策略见上方实测报告。P5-B 前缀缓存联合路由和 TP=2 性能对照未实测。

- [单卡部署](../runbooks/p1.md) · [四卡部署](../runbooks/p3.md) · [P4 容量配置](../runbooks/p4.md) · [P5 容量与采集配置](../runbooks/p5.md)
- [P4 选额试算](p4_capacity/sensitivity.csv) · [P5 选额试算](p5_locality/sensitivity.csv)

选额试算固定历史服务时长，只用于选择真机配额。模拟结果不参与上表统计。

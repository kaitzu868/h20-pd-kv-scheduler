# 四卡 H20 上的 PD 分离与 KV 感知调度

<p align="center">
  <b>简体中文</b> | <a href="README.en.md">English</a>
</p>

在 **4 张 H20 96 GB** 上部署 **Qwen3-32B-FP8**，用 vLLM V1 执行推理，用 NIXL 沿 NVLink 传输 KV。项目覆盖引擎外按块预留、有界回填与单卡保护调度，并在 v1.5 中打穿了 NIXL 整行 GQA 数据面碎包优化（`blhnc_row`）、同精度 TP2 混合并行对照和正常显存下的饱和容量边界。

![2P2D 系统架构。路由器传递元数据，解码卡发起拉取，KV 从预填充卡经 NVLink 传至解码卡](docs/charts/architecture.svg)

---

## 核心实测摘要

单机 NV18 全互联，每卡一份模型，TP=1，BF16 KV，关闭前缀缓存。P 表示预填充卡，D 表示解码卡。达标吞吐（Goodput）统计每秒同时满足首字和逐 token 延迟要求的请求数。

| 维度 | 核心结果 | 对照与测量条件 |
|---|---|---|
| **NIXL 整行 GQA 源码优化（v1.5）** | 2P2D 传输快 **16.8 倍**，TP2-PD 快 **60 倍**，同步 `post` **305 → 1.66 ms** | 修复 vLLM 0.35.0 下 `BLHNC` 未整行注册 GQA 的问题（`blhnc_row`），无插桩 Nsight 实测 2P2D 136.8 → 8.1 ms、TP2-PD 326.0 → 5.4 ms |
| **TP2 混合并行与饱和边界（v1.5）** | 3P1D 混合上限 **3.18 req/s**，长输出混布 **4.0 req/s 满达标** | 同精度 32B-FP8 对照 `3p1d`、`tp2-mixed`、`tp2-pd`；正常显存下偏预填充与偏解码呈严格 1×、3×、4× 镜像反转 |
| **四卡布局（v1）** | 稳态 Goodput **+6.2%**，突发 **+7.2%** | 3P1D 对比四副本混布。相同突发流量下，2P2D 下降 22.8% |
| **KV 准入与回填** | 短请求达标率 **+5.14 个百分点** | 3P1D，D 端 14 GiB。回填加老化保护对比严格 FIFO |
| **双 D 局部保护** | 短请求首字延迟 P99 **降低 327 ms** | 2P2D，每张 D 8.5 GiB。单卡保护对比全局保护 |
| **跨卡传输核验** | **11.77 TiB**，最大差值 6 KiB | 120 组 PD 实验，逐组逐卡比对 NIXL 与 NVLink 接收计数 |
| **GPU 时间线** | 2 GiB 复制跨度 **40.10 ms** | 独立 Nsight Systems 采集，D0 上 5,376 次复制与两次 CUDA Graph 执行交叠 |
| **实验覆盖** | **139 组，27,096 条请求** | 含标定、粗扫和探针。27,095 条返回，1 条准入超时计入分母 |

各项收益来自不同对照，不能相加。局部保护在四个种子中均降低短请求首字 P99，但比无准入基线少达标 5 条。

![v1.5 整行 GQA 优化前后对比：2P2D 同步提交 post 耗时与 2P2D、TP2-PD 无插桩 Nsight GPU 跨卡拷贝总跨度](docs/charts/v15_whole_row_gqa.png)

---

## 项目结构

| 目录 | 说明 |
|---|---|
| [pd_scheduler/](pd_scheduler/) | KV 调度、SSE 开环回放、连续采样与实验恢复 |
| [scripts/](scripts/) | 分阶段实验、请求轨迹、部署打包、结果复算与绘图 |
| [tests/](tests/) | 调度、故障恢复、数据一致性与部署回归测试 |
| [docs/](docs/) | 架构设计、实验报告、原始导出表和图表 |

---

## 快速开始

从仓库根目录运行。复算仅需 Python 3.10 及以上版本的标准库，完整测试推荐 Linux 和 Python 3.12。以下步骤均无需 GPU。

```bash
# 复算已发布的测量结果
python scripts/tools/check_results.py

# 安装客户端依赖并运行回归测试
python -m pip install -r requirements.txt
python -m unittest discover -v
```

---

## 技术文档与可追溯数据

- **[v1.5 数据面源码优化、TP2 与饱和边界报告](docs/v15.md)** · [v1.5 导出表](docs/benchmarks/v15_optimization/bundles.json)
- **[v1 完整实测报告](docs/benchmarks/report.md)** · [逐组数据与校验清单](docs/benchmarks/README.md)
- [系统架构](docs/architecture.md) · [调度算法](docs/scheduler.md) · [Nsight Systems 分析](docs/profiling.md)
- [环境与复现](docs/reproduce.md) · [代码、数据与图表的使用范围](docs/usage.md)

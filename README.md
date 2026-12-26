# 四卡 H20 上的 PD 分离与 KV 感知调度

**简体中文** · [English](README.en.md)　｜　[系统架构](docs/architecture.md) · [调度算法](docs/scheduler.md) · [实测数据](results/README.md) · [复现实验](docs/reproduce.md)

在四张 H20 上，怎样分配预填充（P）和解码（D），才能让更多请求按时返回？项目基于 vLLM V1 与 NIXL，实现开环 SSE 回放、跨实例 KV 软预留、有界回填和单卡保护。**同一组突发流量下，相比四副本混布，3P1D 的达标吞吐提高 7.2%，2P2D 却下降 22.8%。**

![2P2D 请求路径。路由器转交元数据，D 发起拉取，KV 经 NVLink 从 P 到 D](assets/architecture.svg)

## 四张卡怎么分

单机 4×H20 96 GB，每卡一份 Qwen3-32B-FP8，TP=1，BF16 KV，关闭前缀缓存。合成流量中约两成长请求贡献了近八成输入 token。下表是三组配对突发实验的中位数。

| 布局 | 达标请求/秒 | 相对混布 | 短请求 TTFT P99 | 短请求 TPOT P99 |
|---|---:|---:|---:|---:|
| 四副本混布 | 1.975 | 基准 | 2,150 ms | 70.5 ms |
| 2P2D | 1.525 | −22.8% | 3,200 ms | **26.9 ms** |
| 3P1D | **2.117** | **+7.2%** | **896 ms** | 30.4 ms |

![四种布局的吞吐初筛与三种布局的首字延迟精测](assets/p3_layout_comparison.png)

2P2D 的生成延迟最低，但 225 条未达标请求中，**215 条仅从派发到 P 返回就已超过首字时限**。这个阶段包含排队、预填充计算与控制响应。[布局实验](results/p3_layout/README.md) · [超时分解](results/p3_layout/overview.json) · [测量口径](docs/methodology.md)

## 长请求等空间时，另一张卡能否继续接单

[调度器](src/pd_router.py)按块预留 KV。队首暂时放不下时，最多向后检查 8 条请求。队首等满 500 ms 或被绕过 4 次后，只为它保留一张 D，另一张仍可接收短请求。

![种子 1101 中，D1 为队首留空间，D0 提前接收三条短请求，其中两条由超时变为达标](assets/p5_dispatch.svg)

- [单 D，14 GiB](results/p4_capacity/README.md)　相对严格 FIFO，回填加老化保护让短请求达标率提高 **5.14 个百分点**。
- [双 D，每卡 8.5 GiB](results/p5_locality/README.md)　相对全局保护，局部保护让短请求排队和首字 P99 分别降低 **417 ms 和 327 ms**。无准入基线仍多达标 5 条。

两项均为四组配对差的中位数。正常容量下的布局精测没有触发回填，三项收益不能相加。

<details>
<summary>跨卡传输核验 · 120 组 PD 实验，11.77 TiB KV</summary>

UCX 日志记录 CUDA IPC 读取。逐组逐 D 核对 NIXL 与 NVLink 接收计数，最大绝对差 6 KiB。另用 Nsight Systems 采集 6 条请求，15,552 次 P2P 复制合计 2.625 GiB，与输入 KV 量一致。

![独立采集的四卡时间线与 2 GiB 传输段](results/p5_locality/nsys.png)

[逐进程统计](results/p5_locality/nsys.csv) · [双卡输出与异常回收](results/p2_correctness/README.md) · [证据边界](docs/methodology.md)

</details>

## 无 GPU 快速复核

在仓库根目录运行。第一条只需 Python 3.10+ 标准库，核对四卡实验的 **139 组、27,096 条发出请求**及主要结论。完整测试使用 Linux。

```bash
python tools/check_results.py
python -m pip install -r requirements.txt
python -m unittest discover -v
python src/rehearse.py out/queue-demo
```

预演需要新输出目录，每种策略故意触发一次采样超时。[源码](src/) · [实验脚本](experiments/) · [代码导览](docs/architecture.md) · [实验索引与逐组数据](results/README.md) · [运行与恢复](docs/operations.md)

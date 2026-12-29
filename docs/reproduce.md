# 复现实验

[English guide](reproduce.en.md) · [中文首页](../README.md) · [English](../README.en.md) · [数据索引](benchmarks/README.md) · [统计口径](methodology.md)

下列数据复核和自动化测试无需 GPU。模型权重、机器日志和完整采集归档需另行准备。

## 1　只复算仓库内数据

从仓库根目录校验 [55 份基准文件](benchmarks/SHA256SUMS)，包含实验导出与输入轨迹。路径变更不影响内容校验。

```bash
sha256sum --check --quiet docs/benchmarks/SHA256SUMS
```

```bash
python scripts/tools/check_results.py
```

Python 3.10+ 标准库即可。预期最后一行包含 `both dispatch figures agree`。脚本从已提交表格复算组数与达标数、P3 相对变化、P4/P5 配对差、传输量和 P5 的派发约束。可直接查看 [P3](benchmarks/p3_layout/trials.csv)、[P4](benchmarks/p4_capacity/trials.csv)、[P5](benchmarks/p5_locality/trials.csv)。

## 2　重绘图表

以下命令会改写对应图文件。若只生成英文统计图，可保留绘图命令中的 `en`。生成两种语言时改用 `--lang both`，需要微软雅黑或 Noto Sans CJK SC 等字体。

```bash
python scripts/tools/check_results.py --write-figure
python -m pip install matplotlib
python scripts/tools/plot_results.py --lang en
python scripts/tools/plot_evidence.py --lang en
```

[新图复核](profiling.md)使用已脱敏的逐请求表和 CUDA 事件片段。原有[绘图脚本](../scripts/tools/plot_results.py)读取仓库里的 CSV 和 JSON。Nsight 时间线单独由 [p5_timeline.py](../scripts/experiments/p5_locality/p5_timeline.py) 读取原始采集归档绘制。仓库提供导出的[计数](benchmarks/p5_locality/nsys.csv)和[时间线](benchmarks/p5_locality/nsys.png)，不包含可重新解析的原始 SQLite。

## 3　生成兼容运行目录

在仓库根目录执行以下命令。使用原始归档进行复核前先进入生成目录。跨机部署请直接看第 4 节。

阶段脚本依赖历史文件名和源码指纹。[stage.py](../scripts/stage.py) 根据[部署清单](../scripts/layout.json)生成隔离副本，先校验输入，再复制运行文件。

```bash
python scripts/stage.py build/lab
cd build/lab
```

副本保留旧版中文数据路径，避免改变历史实验的相对文件名。已有目录会被拒绝，不会自动搬运旧的 `runs/`、`out/`、原始 ZIP 或本地配置。复查历史归档时按报告传入归档路径，结果写入新目录。恢复已有批次时应使用原实验目录与同一版本，不能用新副本代替运行中的工作区。

## 4　准备独立 Linux 实验机

### 环境与设备

| 层次 | 已验证环境或约束 |
|---|---|
| 客户端 | Linux、Python 3.12、httpx 0.28.1。根目录依赖文件只安装客户端库。 |
| 推理 | vLLM 0.35.0、PyTorch 2.14.0+cu130、NIXL 1.6.0。双卡准备脚本要求加载 nixl_cu13._api。 |
| P3 实测环境 | 四张 H20 96 GB，六对 GPU 均为 NV18。驱动 595.71.05，CUDA runtime 13.0.96，nvcc 13.0.88。 |
| 模型 | 本地 Qwen3-32B-FP8，TP=1，BF16 KV，块长 16，关闭前缀缓存。权重按 [P2 清单](../scripts/experiments/p2_correctness/pair_manifest.json)核验。 |
| 可选分析 | P5 单独使用 Nsight Systems 2025.6.3.541，绘制本文图表只需 Matplotlib 和对应字体。 |

上述版本来自测量环境，不代表最低兼容版本。实验机需单独准备推理环境，确认 CUDA 13 编译器和头文件位于环境内的 nvidia/cu13。用 `nvidia-smi topo -m` 和 P2P 可达性检查验证拓扑。UCX 的 cuda_ipc 日志、NIXL 和 NVLink 计数需共同核对。单机四卡有 12 条有向路径，2P2D 中有 4 条 P 到 D 路径。

[环境激活脚本](../scripts/activate-h20.sh)默认使用 /root/h20-env 和 /root/autodl-tmp/models/Qwen3-32B-FP8。可设置 H20_ENV 和 MODEL 覆盖。部分包装脚本会优先使用 /root/h20-env/bin/python，迁移时应检查路径、离线权重缓存及 [prepare 版本检查](../scripts/experiments/p2_correctness/pair_prep.py)。整机关机依赖原平台的主机与路径检查，迁移或共享环境请保持默认关闭。

### 打包

另开终端，从仓库根目录开始。仅在需要离线部署时执行。以下命令仅生成包，不启动实例。

```bash
python -m pip download --only-binary=:all: -r requirements.txt -d wheels
python scripts/stage.py build/offline --wheels
cd build/offline
python pair_pack.py
python p3_pack.py
python p3_pack.py --p4
python p3_pack.py --p5
```

- [单卡配置](runbooks/p1.md)与[双卡参考](benchmarks/p2_correctness/README.md)。`pair_manifest.json` 固定了模型文件与参考输出摘要，先核实版本。
- [四卡 P3](runbooks/p3.md) · [受限 KV P4](runbooks/p4.md) · [双 D P5](runbooks/p5.md)。参考环境为单机 H20、vLLM 0.35.0 和 NIXL 1.6.0。实验机的权重路径、GPU 拓扑和环境需另行配置。
- [运行与恢复](operations.md)说明守护、计划指纹、超时和收据。真实实验脚本包含可选整机关机参数，先确认机器归属和其他任务。离线测试不需要关机参数。
- 运行日志、主机标识、私有笔记、模型和 ZIP 归档不随仓库分发。不要把本机的 `runs/` 和 `out/` 整体提交。每次复测保留独立输出，避免覆盖原始证据。

## 5　自动化测试

从仓库根目录运行 Linux 测试，详见[测试指南](../tests/README.md)。测试不会加载模型，也不计入实测样本。

```bash
python -m pip install -r requirements.txt
python -m unittest discover -v
python -m pip install markdown-it-py==4.0.0
python scripts/tools/check_links.py
```

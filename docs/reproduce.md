# 复现实验 · Reproduction guide

[中文首页](../README.md) · [English](../README.en.md) · [数据索引](../results/README.md) · [统计口径](methodology.md)

Start at the repository root. Use Python 3.12 on Linux for the full suite. The commands below run locally without GPUs. No model weights or raw hardware logs are included. The GPU scripts are specific to the original environment. Review paths, capacity limits and host power settings before using them.

## 1　只复算仓库内数据

从仓库根目录校验 [53 份基准文件](../results/SHA256SUMS)，包含实验导出与输入轨迹。路径变更不影响内容校验。

```bash
sha256sum --check --quiet results/SHA256SUMS
```

```bash
python tools/check_results.py
```

Python 3.10+ 标准库即可。预期最后一行包含 `both dispatch figures agree`。脚本从已提交表格复算组数与达标数、P3 相对变化、P4/P5 配对差、传输量和 P5 的派发约束。可直接查看 [P3](../results/p3_layout/trials.csv)、[P4](../results/p4_capacity/trials.csv)、[P5](../results/p5_locality/trials.csv)。

## 2　运行 CPU 测试与模拟

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest discover -v
python src/rehearse.py out/queue-demo
```

建议 Linux，需允许创建子进程和绑定本地回环端口。上一次预演目录应保留，重跑请更换输出目录。预演比较 FIFO 与局部保护，每组人为注入一次采样超时，预期 `sampling_errors: 1`。模拟结果仅验证行为，不代表 GPU 性能。

| 测试入口 | 关注点 |
|---|---|
| [调度与回放](../tests/test_phase0.py) · [采样与选型](../tests/test_upgrade.py) | 票据、超时、流式接收、采样隔离 |
| [后台任务](../tests/test_manager.py) · [双卡验收模拟](../tests/test_paircheck.py) | 断点恢复、停止、回环服务与单卡基准 |
| [P3](../tests/test_p3.py) · [P4](../tests/test_p4.py) · [P5](../tests/test_p5.py) · [采集编排](../tests/test_p5_offline.py) | 组间对照、保护目标、采集条件 |

## 3　重绘图表

以下命令会改写对应图文件。若只生成英文统计图，可将最后一行的 `en` 保留。生成两种语言时改用 `--lang both`，需要微软雅黑或 Noto Sans CJK SC 等字体。

```bash
python tools/check_results.py --write-figure
python -m pip install matplotlib
python tools/plot_results.py --lang en
```

[绘图脚本](../tools/plot_results.py)读取仓库里的 CSV 和 JSON。Nsight 时间线单独由 [p5_timeline.py](../experiments/p5_locality/p5_timeline.py) 读取原始采集归档绘制。仓库提供导出的[计数](../results/p5_locality/nsys.csv)和[时间线](../results/p5_locality/nsys.png)，不包含可重新解析的原始 SQLite。

## 4　生成兼容运行目录

The repository separates source, experiments and results. Run `python scripts/stage.py build/lab` from the repository root, then `cd build/lab` before invoking the original worker, replay and review commands. Use a new directory each time. For offline packaging, use the wheel-enabled variant in section 5 instead.

核心回放器可直接运行 `python src/rehearse.py out/queue-demo`。跨目录的阶段脚本依赖历史文件名和源码指纹，请先用 [stage.py](../scripts/stage.py) 按[清单](../scripts/layout.json)生成隔离副本。下例只使用 CPU。四个预演命令依次运行，避免本地端口竞争。

```bash
python scripts/stage.py build/lab
cd build/lab
python p3_rehearse.py evidence/full
python p3_rehearse.py evidence/quota --quota
python p4_rehearse.py evidence/limited
python p5_rehearse.py evidence/locality
```

副本保留旧版中文数据路径，避免改变历史实验的相对文件名。已有目录会被拒绝，不会自动搬运旧的 `runs/`、`out/`、原始 ZIP 或本地配置。复查历史归档时按报告传入归档路径，结果写入新目录。恢复已有批次时应使用原实验目录与同一版本，不能用新副本代替运行中的工作区。

## 5　准备独立 Linux 实验机

另开终端，从仓库根目录开始。只在需要跨机拷贝离线实验包时准备依赖目录。以下命令仅生成包，不启动实例。

```bash
python -m pip download --only-binary=:all: -r requirements.txt -d wheels
python scripts/stage.py build/offline --wheels
cd build/offline
python prepare.py
python pair_pack.py
python p3_pack.py
python p3_pack.py --p4
python p3_pack.py --p5
```

- [单卡配置](runbooks/p1.md)与[双卡参考](../results/p2_correctness/README.md)。`pair_manifest.json` 固定了模型文件与参考输出摘要，先核实版本。
- [四卡 P3](runbooks/p3.md) · [受限 KV P4](runbooks/p4.md) · [双 D P5](runbooks/p5.md)。参考环境为单机 H20、vLLM 0.35.0 和 NIXL 1.6.0。实验机的权重路径、GPU 拓扑和环境需另行配置。
- [运行与恢复](operations.md)说明守护、计划指纹、超时和收据。真实实验脚本包含可选整机关机参数，先确认机器归属和其他任务。离线测试不需要关机参数。
- 运行日志、主机标识、私有笔记、模型和 ZIP 归档不随仓库分发。不要把本机的 `runs/` 和 `out/` 整体提交。每次复测保留独立输出，避免覆盖原始证据。

# 复现实验 · Reproduction guide

[中文首页](../README.md) · [English](../README.en.md) · [数据索引](../实验记录/README.md) · [统计口径](methodology.md)

Start at the repository root. Use Python 3.12 on Linux for the full suite. The commands below run locally without GPUs. No model weights or raw hardware logs are included. The GPU scripts are specific to the original environment. Review paths, capacity limits and host power settings before using them.

## 1　只复算仓库内数据

```bash
python tools/check_results.py
```

Python 3.10+ 标准库即可。预期最后一行包含 `both dispatch figures agree`。脚本从已提交表格复算组数与达标数、P3 相对变化、P4/P5 配对差、传输量和 P5 的派发约束。可直接查看 [P3](../实验记录/P3实测/trials.csv)、[P4](../实验记录/P4实测/trials.csv)、[P5](../实验记录/P5实测/trials.csv)。

## 2　运行 CPU 测试与模拟

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest discover -v
python rehearse.py out/queue-demo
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

[绘图脚本](../tools/plot_results.py)读取仓库里的 CSV 和 JSON。Nsight 时间线单独由 [p5_timeline.py](../p5_timeline.py) 读取原始采集归档绘制。仓库提供导出的[计数](../实验记录/P5实测/nsys.csv)和[时间线](../实验记录/P5实测/nsys.png)，不包含可重新解析的原始 SQLite。

## 4　准备独立 Linux 实验机

只在需要跨机拷贝离线实验包时准备依赖目录。以下命令仅生成包，不启动实例。

```bash
python -m pip download --only-binary=:all: -r requirements.txt -d wheels
python pair_pack.py
python p3_pack.py
python p3_pack.py --p4
python p3_pack.py --p5
```

- [单卡配置](../H20单卡验收.md)与[双卡参考](../实验记录/P2双卡实测.md)。`pair_manifest.json` 固定了模型文件与参考输出摘要，先核实版本。
- [四卡 P3](../四卡开机与验收.md) · [受限 KV P4](../受限KV开机与验收.md) · [双 D P5](../P5开卡与验收.md)。参考环境为单机 H20、vLLM 0.35.0 和 NIXL 1.6.0。实验机的权重路径、GPU 拓扑和环境需另行配置。
- [运行与恢复](../运行与恢复.md)说明守护、计划指纹、超时和收据。真实实验脚本包含可选整机关机参数，先确认机器归属和其他任务。离线测试不需要关机参数。
- 运行日志、主机标识、私有笔记、模型和 ZIP 归档不随仓库分发。不要把本机的 `runs/` 和 `out/` 整体提交。每次复测保留独立输出，避免覆盖原始证据。

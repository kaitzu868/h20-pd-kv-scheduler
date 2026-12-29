# 实验运行与断点恢复

[复现指南](reproduce.md) · [实测索引](../results/README.md) · [自动化测试](../tests/README.md)

以下命令在对应阶段的独立 Linux 目录中执行。离线包使用全新目录解压，保留启动脚本、依赖与参考输出的相对路径。核对模型路径、软件版本和 GPU 拓扑后再启动。每个用户同时只运行一个批次。

## 选择实验

| 阶段 | 复现目标 | 操作入口 |
| --- | --- | --- |
| P1 | 记录单卡容量与长短请求延迟 | [单卡标定](runbooks/p1.md) |
| P2 | 对照单卡参考，核验 KV 传输与异常回收 | [双卡结果与核对方法](../results/p2_correctness/README.md) |
| P3 | 同一负载比较混布和三种 PD 布局 | [布局与策略选择](runbooks/p3.md) |
| P4 | 固定 3P1D，对比严格 FIFO 与有界回填 | [单 D 配额](runbooks/p4.md) |
| P5 | 固定 2P2D，只改变保护范围 | [双 D 配额与时间线](runbooks/p5.md) |

双卡包自带 P1 输出摘要和参考文件。先检查 `pair_manifest.json`，确保本机权重与参考版本一致。在解压后的双卡包目录运行以下命令。

```bash
bash pair.sh plan
bash pair.sh prepare
bash pair.sh start p2
bash pair.sh status p2
```

核对两端的传输字节、输出 token 与空闲状态。命令成功退出只表示任务结束，正确性结论还需结合执行模式和逐 token 对照。

## 查看进度与恢复

以 P3 为例，先查看运行中的守护进程和最近一次尝试的日志。

```bash
bash p3.sh status p3main
cat runs/p3main/progress.md
attempt=$(cat runs/p3main/current)
tail -n 40 "runs/p3main/attempts/$attempt/guard.log"
tail -n 40 "runs/p3main/attempts/$attempt/runner.log"
```

- 守护进程仍在运行时继续观察。SSH 断开不会停止已启动的后台进程。
- 中断后先排除残留进程和失败原因，使用原工作目录续跑。管理器核对计划指纹及每组收据，跳过校验通过的组。缺失或损坏的组从头重跑，旧目录保留。
- 模型、硬件、代码、轨迹或依赖发生变化时新建批次。记录跨批次复用的结果及其可比性限制。
- 对照 `runs/<id>/receipts/` 的记录和各次尝试的原始结果。阶段输出包括请求记录、采样快照与审计摘要，批次状态 DONE 可能包含按预设条件提前结束的实验。

## 时限与主机保护

默认只停止实验进程，实例仍在运行。总时限与无进展时限分别约束任务。归档与关机宽限期另计。

整机关机只适用于明确授权的专用 AutoDL 实例。P3 至 P5 仅在本次启动或续跑显式指定 `--poweroff-host` 并通过主机检查时启用。任务完成、失败、超时或主动停止都可能触发倒计时。共享机器不要启用。

如需保留机器，先执行对应阶段的 disarm，确认状态为 cancelled 后再 stop。`shutdown.requested` 只表示发出了请求，仍需独立核实主机状态。断电、守护进程被强制终止或磁盘异常可能使保护失效。

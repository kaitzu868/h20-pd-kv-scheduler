# P4 开卡前记录

> 归档复核命令在[独立运行目录](../../docs/reproduce.md)中执行。下方数据链接指向仓库内的历史测量结果。

> 本文保留开卡前的预演条件。设备实测结果见[P4 受限 KV 实测](README.md)。

本地阶段只读 P3 原始归档，使用 CPU 和回环网络。没有连接 AutoDL、开卡或复用关机授权。P3 的 107 组结果及归档保留不动。

## 选择与复现

- [协议和部署步骤](../../docs/runbooks/p4.md) · [48 组离线回放](sensitivity.csv) · 预生成轨迹和任务索引（本地 `out/P4-plan/plan.json`）
- 独立部署包（本地 `out/H20-P4-ready.zip`） · SHA-256（本地 `out/H20-P4-ready.sha256`） · Linux 验收日志（本地 `out/p4-verified.log`）
- 在项目根目录执行 `python p4_estimate.py` 可重算选档结果。依赖本地原始 P3 ZIP。部署包不含原始实验日志、模型和登录凭据。正式实验在新目录根据固定种子生成同一对请求，并核对两组轨迹摘要。
- 新建临时目录解压，使用 WSL Linux 和 Python 3.12.16，限定本地验证进程在逻辑 CPU 1 上执行 `taskset -c 1 bash p4_validate.sh`。清单中 54 个文件及全部 62 项测试通过。模拟只在临时副本替换模型服务和硬件检查，关机始终为 dry-run。

## 本地调试记录

最初在 WSL 的 Python 3.12 和系统 Python 3.14 均观察到不同子进程 SIGSEGV，系统日志中也出现其他进程的相同信号。根因未确定。单核运行是本地复测条件，不能据此认定硬件故障，也没有改远端 CPU 配置。一次高密度模拟中，连续 35 ms 发流触发了客户端迟到质量保护。测试夹具把第二条请求推迟，继续使用原有 50 ms 迟到阈值。正式实验的流量、阈值与模型配置保持固定。

## 三条模拟路径均通过

| 场景 | 验收结果 |
| --- | --- |
| 无压力（本地 `out/p4-verified/stop.json`） | 两组后 PROBE_ONLY，未执行后续八组 |
| 构造队头阻塞（本地 `out/p4-verified/full.json`） | 两组探针通过，四个种子各跑两组，十组后 MEASURED |
| 故障恢复（本地 `out/p4-verified/recover.json`） | 故意少计 D 端传输字节，审计拦截。恢复后两组探针收据未更改，完成其余八组，跨尝试结果标记 REVIEW |

三份模拟归档均在 Windows 独立临时目录通过 CRC 和 SHA-256 校验，使用归档中的代码重算摘要，结果与 Linux 侧完全一致。损坏收据会使最终验收失败。完成后再次 resume 不会启动服务。部署包 SHA-256 为 `ba548e75ecabb1786d5d791073c2bb80e62f711b6c18cfa5075941228ce8457e`。

## 真机前的边界

物理配额是否准确生效，vLLM 的运行时参数、显存与 NIXL 链路必须在四张 H20 上验收。此前先用无卡模式检查原系统盘环境和持久盘模型。默认不关机，管理器限时不会替代平台停机。所有模拟数字只说明逻辑走到了相应分支。

## 真机结束后的关机脚本修复

本轮平台的 /usr/bin/shutdown 是缺少解释器声明的文本脚本，直接执行返回 ENOEXEC。手动通过 Bash 调用后 SSH 断开。新版管理器只在 ENOEXEC 时复查授权和 DISARM，再通过固定的 /bin/bash 执行同一平台文件。其他类型的错误不会重试。保留原包和原始实测源码，单独生成 v2 部署包（本地 `out/H20-P4-ready-v2.zip`）。

Windows 上 58 项测试（本地 `out/p4-win-unit.log`）通过。WSL 的 Python 3.12 在不同子进程出现过 SIGSEGV，见首轮（本地 `out/p4-v2check.log`）、重试（本地 `out/p4-v2final.log`）和另一逻辑核心（本地 `out/p4-v2cpu0.log`）。未确认崩溃根因。用 WSL 系统 Python 3.14.4、PYTHONMALLOC=malloc、逻辑 CPU 1 重新解压同一 v2 包后，64 项测试与全部三条模拟路径（本地 `out/p4-v2system.log`）一次通过。关机调用在单测中均为模拟，未另开实例验证新版自动关机。

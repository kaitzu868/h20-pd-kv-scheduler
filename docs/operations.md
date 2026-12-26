# 后台实验、断点恢复与关机保护

> 下文的脚本名相对独立运行目录。使用仓库源码时请先按[复现指南](reproduce.md)生成运行副本，或进入对应的离线包解压目录。

实验管理器面向 Linux 单机，建议使用 Python 3.12。首次克隆请先按[复现指南](reproduce.md)运行 CPU 预演。进程守护仅覆盖启动的批次，重启后请先核对收据。

## 离线实验机演练

以下示例适用于已准备好 wheels 依赖和启动脚本的独立实验目录。按实际路径调整。推理实例使用单独的 /root/h20-env，先确认推理环境安装完成。

```bash
cd /root/autodl-tmp/h20-lab
source ./activate-h20.sh
python -m venv .client
.client/bin/python -m pip install --no-index --find-links wheels -r requirements.txt
.client/bin/python -m unittest -v
.client/bin/python src/rehearse.py out/queue-demo
python manage.py start demo offline --limit-sec 120
python manage.py status demo
cat runs/demo/progress.md
```

在本地 Linux 上演练只需 Python 3.10+ 和离线客户端依赖，无需推理环境。offline 只跑 CPU 模拟，拒绝启用关机。测试使用隔离临时目录和本机端口，测试前不要先启动 GPU 服务。管理器只允许同一 Linux 用户同一时间启动一个批次。请勿在运行中更新源文件或请求轨迹。

## 选择实验

| 预设 | 默认轨迹 | 一轮内容 |
| --- | --- | --- |
| offline | mixed | 干净回放、故障注入 |
| single | smoke、short、long | 一卡混布，保留贪心输出 |
| pair | smoke | 1P1D，校验 NIXL 计数，支持单卡参考输出比对 |
| calibrate | mixed | 只启动四个混布副本，按 --traces 指定不同到达率做标定 |
| coarse | 自动生成 | 4 档稳态，各 60 秒，种子 42，共 44 组 |
| fine | 自动生成 | 临界档稳态与 80% 档突发，各 120 秒，种子 101、202、303 |
| four | mixed | 四卡混布一组，1P3D 与 2P2D 各四组，3P1D 两组，共 11 组 |
| tp2 | mixed | BF16 TP2 混布与 TP2 分离，需另外准备 BF16 模型目录 |

每组以布局、轨迹、策略和重复序号命名。shortest 是最短队列，route 是仅改选路，admit 是仅加入准入，both 同时启用两者。组内使用同一输入和配置。--repeat 复用相同轨迹观察波动。独立随机种子用 bench.py trace 生成多份文件并放入 traces/，通过 --traces seed101 seed102 seed103 传入。--batch 选择 2048、4096 或 8192，每个取值使用不同批次名。正式实验前确定 SLO，当前沿用 bench.py 默认测试值。

以下指令分别在对应阶段使用，示例时限可调整。默认 power=dry-run，停止实验进程后实例仍在运行。脚本启动后先确认 guard_alive=true 或 DONE，再断开 SSH。

```bash
python manage.py start p1 single --limit-sec 5400
python manage.py status p1
# 单卡完成后，选出通过校验的 smoke 结果目录，跨实例时先复制该目录
REF=$(python -c 'import json; print("runs/p1/attempts/"+json.load(open("runs/p1/receipts/single_smoke_shortest_01.json"))["attempt"]+"/single_smoke_shortest_01/result")')
python manage.py start p2 pair --reference "$REF" --limit-sec 7200
```

## 四卡 v2 的执行顺序

以下预览只生成计划，不会租卡、启动服务或注册关机。2 RPS 仅为语法示例。先按单卡日志确认 BF16 KV、每块 16 token 和物理容量。64 路起测，单独比较 128，只有确有并发瓶颈且有余量才试 256。双卡单独验收，不能用 CPU 模拟或单卡估计替代。

```bash
python h20.py plan 2p2d --seqs 128 --kv-gib 16
python funnel.py coarse --base-rps 2
python funnel.py fine --base-rps 2 --winner 2p2d --c2
python funnel.py fine --base-rps 2 --winner 3p1d --multi 1p3d --c2
```

以下为分阶段执行示例。每次 start 都会启动独立后台任务，等到该批次 DONE 并核验结果后才进入下一步。时限仅作示例。代码或配置变化时使用新批次 ID。使用同一套 GPU、模型、并发、batch、SLO 和输入分布，先在混布上递增加压。用独立于粗扫和精测的种子生成轨迹，按实测区间替换示例速率。长短达标率均不低于 95% 且队列没有持续增长的最高测试档作为基准。如果最高档仍稳定或最低档已超载，扩展范围重测。

```bash
for r in 1 2 3 4; do
  python bench.py trace "traces/cal${r}.json" --steady --rate "$r" --seconds 60 --seed 17
done
python manage.py start cal64 calibrate --traces cal1 cal2 cal3 cal4 --seqs 64 --limit-sec 2400
python manage.py status cal64
python report.py runs/cal64 > cal64.csv
```

在启动粗扫前确定选择布局的负载档，默认 100%。同一档只比较最短队列策略的 PD 布局，先最大化 Goodput，同分时比较长短达标率的较小值。混布总是进入精测。下方 2p2d 为占位示例，替换成 report 的选择结果。若 3p1d 得分最高，report 会同时给出 --multi 参数。不要在多个档上反复挑选最有利的差值。

```bash
read -rp '实测混布基准 RPS ' R
python manage.py start sweep coarse --base-rps "$R" --seqs 64 --limit-sec 7200
# 完成后
python report.py runs/sweep > sweep.csv
python report.py runs/sweep --select-pct 100
# 按上一步的选择替换 winner 和可选的 multi，分批启动，保持其他参数相同
python manage.py start confirm fine --base-rps "$R" --winner 2p2d --critical-pct 100 --c2 --seqs 64 --limit-sec 10800
# 正常容量精测结束后，受限组按需要选择 16 或 24 GiB
python manage.py start quota16 fine --base-rps "$R" --winner 2p2d --critical-pct 100 --c2 --seqs 64 --kv-gib 16 --limit-sec 10800
```

coarse 与 fine 不接受自定义 --traces 或多次 --repeat。--long-prompt 支持 8192、12288、15360，改变长度需另立实验。--kv-gib 0 为默认 0.90 配置，16 或 24 仅替换 D 和混布的 KV 容量参数，物理容量按每次启动日志读取。精测包含混布以及入选布局的各策略。常规组数 30，加 --c2 后为 36。3P1D 入选并补多 D 时分别为 42 和 54。按每组额外 30 秒估算，44 组粗扫约 66 分钟，36 或 54 组精测约 90 或 135 分钟。受限组另计，实际还需模型加载、标定、切换和故障处理时间。

### 结果和缺测

每次尝试的 traces/ 留存生成轨迹。每组 result/ 中的 requests.jsonl 按请求记录排队、派发、回填目标、绕过次数和被保护的 D。summary.json 分长短记录排队 P99、超时率和达标率，queue.hol_ms 统计队首首次申请失败到离队的累计时间。C2 的 --scan 8、--bypass-limit 4 和 --aging-ms 500 可以在 bench.py run 中单独调节。达到阈值仅限制目标 D，其他 D 继续服务。

samples.jsonl 中 at_ms 和 end_ms 使用与回放相同的单调时钟。gap_pp 为预留块占物理容量的比例减实际 KV 使用率，乘 100。samples 失败只记缺测，压测前后空闲检查与传输审计仍严格执行。检查 summary.sampling 的 errors、skipped_ticks、failure 和每实例 valid。重置、漏采和计数器缺失要单列。report.py 只读取完整且摘要校验通过的批次。CSV 的各角色 peak 为观测最大值，gap_pp 为该角色各实例平均绝对偏差中的最大值，preemptions 来自前后快照差值，空值表示无数据。若怀疑采样开销，手工 bench.py run 可加 --sample-ms 0 做对照。

GPU 预设会启动自己的 worker，需确保相应端口空闲。预检通过后按布局顺序拉起服务，解析真实 KV token 容量，预热、记录前后指标、测量、验证并回收进程。相同布局内复用 worker。双卡启用 --reference 会核对输入和逐 token 输出。未提供时只检查传输计数、请求结果和回收指标。真实 NVLink 路径、故障注入和 Nsight 仍须单独验收。停机或换机前确认所需数据已在持久盘。

## 关机与预算

- 每次 start 或 resume 必须给出本次总时限 --limit-sec，使用单调时钟。--idle-sec 默认 900 秒，根据阶段变化、启动日志或本轮请求记录的增长判断进展。命令行退出、SSH 中断不会停止已成功启动的后台保护进程。持续有日志时仍有总时限。
- 实例自动关机仅适用于有明确授权的独占 AutoDL GPU 实例。在实际命令末尾加 --poweroff-host "$(hostname)"。仅本次运行有效，要求当前主机名一致、root、GPU 设备与数据盘目录等条件满足。启动前先排除其他在用任务。不要在本地或共享机器启用。
- 启用后，无论 DONE、FAILED、TIMEOUT、STALLED 或 STOPPED，均清理本次进程组、保存状态并进入关机倒计时。默认 60 秒，可用 --grace-sec 调整，最低 10 秒。时限外还要计入收尾和倒计时。关机前再次核验并写入一次性请求标记。未启用时只停止自己的实验，绝不请求系统关机。
- 要保留实例，先执行 disarm，看到 power 为 cancelled 后再 stop。若只执行 stop，已启用的关机策略仍有效。shutdown.requested 表示指令进入提交阶段，请另行确认实例已关闭。
- 保护进程与实验进程分离。主机掉电、容器重启、保护进程本身被强杀、磁盘故障、关机命令失败等情况不能保证自动关机。长批次建议配合平台定时关机作独立兜底，留足数据落盘时间。

## 中断后恢复

```bash
python manage.py status main
cat runs/main/progress.md
ATTEMPT=$(cat runs/main/current)
tail -n 40 "runs/main/attempts/$ATTEMPT/runner.log"
tail -n 40 "runs/main/attempts/$ATTEMPT/guard.log"
# 只有确实需要停止且保留实例时，才按顺序执行以下两条
python manage.py disarm main
python manage.py stop main
# 确认旧进程已退出，排除失败原因。此命令默认不启用关机
python manage.py resume main --limit-sec 10800
```

RUNNING 且 guard_alive=true 时继续原任务。INTERRUPTED 表示先前保护进程已消失，应先查实例状态与残留进程。resume 使用同一计划，重新确认源码、轨迹与参考输出指纹，逐组校验结果目录。不完整或校验失败的组从该组开头重跑，旧目录不覆盖。模型路径、布局、代码或轨迹变更应新建批次。更换机型、模型内容或依赖版本时也应新建批次。所有组均验证通过时 resume 直接返回，不触发关机。

## 进度与取证

- runs/<批次>/progress.md 为动态进度，plan.json 为实验计划，history.jsonl 追加历次运行摘要，current 指向最近一次尝试。receipts/ 是各组完成凭据。
- attempts/<尝试>/ 保存状态 JSON、保护日志、运行日志、版本、实际启动参数及每组结果。按组目录检查 before、after、audit.json、compare.json 和 result/。故障保留原始现场。中断时只承认已写入凭据并通过校验的结果。
- 服务器数据与本地不会自动同步。回传归档后先验证哈希和收据，模拟与真机结果分别归档。共享表格与原始日志的区别见[实验索引](../results/README.md)。

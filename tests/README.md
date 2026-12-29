# 调度与故障恢复测试

从仓库根目录运行，推荐 Linux 和 Python 3.12。测试需要创建子进程并绑定回环端口。请勿与 GPU 服务共用同一组端口。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest discover -v
python pd_scheduler/rehearse.py out/queue-demo
```

上一次预演目录应保留，重跑请更换输出目录。预演比较 FIFO 与局部保护，每组人为注入一次采样超时，预期 `sampling_errors: 1`。模拟结果仅验证行为，不代表 GPU 性能。

| 测试入口 | 关注点 |
|---|---|
| [调度与回放](test_phase0.py) · [采样与选型](test_upgrade.py) | 票据、超时、流式接收、采样隔离 |
| [后台任务](test_manager.py) · [双卡验收模拟](test_paircheck.py) | 断点恢复、停止、回环服务与单卡基准 |
| [P3](test_p3.py) · [P4](test_p4.py) · [P5](test_p5.py) · [采集编排](test_p5_offline.py) | 组间对照、保护目标、采集条件 |

## 阶段集成测试

以下命令在独立目录中模拟阶段切换、故障和恢复。各阶段按顺序执行，避免端口竞争。已有输出需保留，重跑时换一个工作目录。

```bash
python scripts/stage.py build/check
cd build/check
python p3_rehearse.py evidence/full
python p3_rehearse.py evidence/quota --quota
python p4_rehearse.py evidence/limited
python p5_rehearse.py evidence/locality
```

要验证离线包，可在独立 Linux 目录解压相应版本后运行 `bash p3_validate.sh`、`bash p4_validate.sh` 或 `bash p5_validate.sh`。各包使用各自的全新目录。测试只检验程序行为，真机数据见[实测索引](../docs/benchmarks/README.md)。

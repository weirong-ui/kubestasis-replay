# KubeStasis Replay

[![Replay checks](https://github.com/weirong-ui/kubestasis-replay/actions/workflows/verify.yml/badge.svg)](https://github.com/weirong-ui/kubestasis-replay/actions/workflows/verify.yml)

当节点状态变成 Unknown，原 Leader 还在做决策吗？这个离线工具把 [KubeStasis](https://github.com/weirong-ui/kubestasis) 演练里的节点状态、Lease、计数器和失败事件放在同一条时间线上。点开引用可以核对原始行。策略题通过固定版本的 Go `Decide` 复算。

**[先看一题](reports/verification.md) · [运行手册](docs/runbook.md) · [数据契约](docs/data-contract.md) · [评测协议](docs/protocol.md)**

![D01 复盘页，节点异常窗口内的决策计数从 54 增长到 58，右侧列出原始行和判断边界](docs/replay.png)

## 本地运行

需要 Python 3.11 或更新版本。请在仓库根目录执行，推荐使用虚拟环境。安装完成后，查看开发题不需要集群、Go 或在线模型。

```bash
git clone https://github.com/weirong-ui/kubestasis-replay.git
cd kubestasis-replay
python -m pip install -e ".[test]"
python -m replay serve
```

打开 [本机复盘页](http://127.0.0.1:8765/) 或 [API 文档](http://127.0.0.1:8765/docs)。服务仅监听本机。Windows 用户也可按[分步说明](docs/runbook.md)启动。

| 打开案例 | 观察结果 |
| --- | --- |
| [D01](http://127.0.0.1:8765/?case=D01) | 53 条 Lease 采样指向 z9bf7，窗口内两个计数采样之间增加 4 次决策。无法据此确认写入次数。 |
| [D02](http://127.0.0.1:8765/?case=D02) | 同一问题移除决策计数。租约证据仍在，控制循环是否继续执行无法确定。 |
| [D07](http://127.0.0.1:8765/?case=D07) | 把检查窗口调到 ±40 秒，点击两个圆点。它们指向同一条失败记录，仍只计一次。 |
| [P04](http://127.0.0.1:8765/?case=P04) 和 [P05](http://127.0.0.1:8765/?case=P05) | 低负载持续 59 秒时保持 5 副本，达到 60 秒后按 20% 步长缩至 4。 |

## 命令行

```bash
python eval/dev/verify/check.py
python -m replay import
python -m replay show D01
python -m replay show D02 --raw
python -m replay show P05
python -m pytest -q
```

`show` 对历史题现场计算，对策略题展示[已核验的 Go 输出](reports/go.json)。`--raw` 只显示本题允许的输入。需要从头执行 Go 或检查逐轮 JSONL 时，见[复算步骤](docs/runbook.md#重新执行-go)。

## 历史遥测的交叉检查

[11 个控制器隔离场景](reports/controller.md)调用上游 Reconcile 和内存客户端，记录实际投票与写入。10 条可回放决策一致，1 条提前返回。相同的扩容建议在 spec 写入失败和最终状态更新失败时，会留下不同的期望副本数。

在上游另外 [28 轮稳定窗口实验](reports/sweep.md)中，程序从 6,412 个采样点找出 64 个副本下降点。采集区间内的 1,483 条失败中，3 条在下降采样前后 30 秒内。报告链接到每条命中的原始行。这个检查用于验证时间对齐和重叠窗口计数，不能推断因果，也不计入模型评测。

## 进度与适用范围

- [公开开发题](eval/dev/README.md)包括 5 道预测题、5 道解释题和 8 道历史题。以 [4864321](https://github.com/weirong-ui/kubestasis/tree/4864321faa001568fb607b4a07a940d76cabb0b0) 为基线，对照 16 个上游文件和 767 条题内引用，同一行在不同题中会重复计入。
- [三种模型流程](docs/protocol.md)共用题级白名单。未指定模型时只做配置检查。[首轮检查](reports/preflight/report.md)的 54 项均为未运行，尚无真实模型成绩。
- v0.1 可读取和复算符合契约的逐轮快照。未改动上游控制器或接入线上采集，未做外部用户试用。历史计数不能还原每次操作。开发题之间有关联，正式评测需要独立采样。

## 许可

代码与开发题采用 [Apache-2.0](LICENSE)。开发题包保留了上游[原始来源与散列](eval/dev/verify/sources.json)和[许可证](eval/dev/LICENSE)。界面使用 [Lucide Activity 0.468.0](https://github.com/lucide-icons/lucide/blob/0.468.0/icons/activity.svg)，见[图标许可](src/replay/web/LUCIDE-LICENSE.txt)。

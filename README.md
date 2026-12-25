# KubeStasis Replay

[![Replay checks](https://github.com/weirong-ui/kubestasis-replay/actions/workflows/verify.yml/badge.svg)](https://github.com/weirong-ui/kubestasis-replay/actions/workflows/verify.yml)

当节点状态变成 Unknown，原 Leader 还在做决策吗？这个离线工具把 [KubeStasis](https://github.com/weirong-ui/kubestasis) 演练里的节点状态、Lease、计数器和失败事件放在同一条时间线上。点开引用可以核对原始行。策略题通过固定版本的 Go `Decide` 复算。

**[先看一题](reports/verification.md) · [模型实验与错误分析](reports/experiments.md) · [运行手册](docs/runbook.md) · [数据契约](docs/data-contract.md) · [评测协议](docs/protocol.md)**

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

## v0.4 第三阶段 · 隔离集群采集

在一次[单节点 kind 试验](reports/cluster-capture.md)中，KubeStasis 依据 Prometheus 的 QPS 投票把期望副本从 1 调到 4，停流后缩回 1。写入期望 4 时，App 仍报告 1 个就绪副本。Replay 用固定版本 Go 复算了全部 38 轮决策，并通过独立的 API watch 核对了 44 个成功写入步骤对应的 18 个资源版本。

[运行手册](docs/runbook.md#隔离集群采集)说明如何准备上游源码与镜像。预检只检查本机并渲染清单。正式采集会新建临时集群、在集群内打流并停止测试 Prometheus，完成后回收集群。原件只保留在本地。复核已导出的批次不需要运行集群。

```bash
python -m replay cluster-preflight .local/kubestasis-capture --run demo-01 --out .local/pre-demo-01
python -m replay cluster-capture .local/kubestasis-capture --run demo-01 --out .local/demo-01 --apply
python -m replay cluster-check .local/demo-01 --upstream .local/kubestasis-capture
```

## v0.4 第二阶段 · 记录控制器实际做了什么

同样建议从 4 扩到 6，冷却预写失败时，回读的期望副本仍是 4。最终状态写入失败时，期望副本已经是 6。两轮的决策都能复算，写入结果却不同。

KubeStasis 新增默认关闭的 DecisionSink。Replay 用内存客户端跑了[12 个对照场景](reports/decision-sink.md)，直接读取采集器输出。10 轮决策复算一致，2 轮在决策前退出。这些故障由内存客户端模拟。按[运行手册](docs/runbook.md#验证-decisionsink)准备采集器版本后执行以下命令。

```bash
python -m replay capture-demo .local/kubestasis-sink --inspect-failure --save .local/sink.jsonl
python -m replay trace .local/sink.jsonl --upstream .local/kubestasis-sink
```

## v0.4 第一阶段 · 按控制器版本回放

同样遇到 Pod 列表读取失败，KubeStasis 的两个版本会怎样处理？在[控制器模拟实验](docs/runbook.md#跨版本回放)中，`4864321` 继续查询指标，期望副本从 4 改为 6。`0ed8c47` 返回错误并跳过决策，期望副本保持 4。该对照只使用内存客户端。

用[混合版本样例](tests/fixtures/mixed_builds.jsonl)检查两条构造记录。第一条命令只检查记录和写入顺序。按[运行手册](docs/runbook.md#跨版本回放)准备两个工作树后，第二条命令会按每行的完整提交号分别调用 Go。

```bash
python -m replay trace tests/fixtures/mixed_builds.jsonl
python -m replay trace tests/fixtures/mixed_builds.jsonl --upstream .local/kubestasis --upstream .local/kubestasis-0ed8c47
```

复算后两行均应为 `match`，各自的 `replayed_build` 与 `build` 相同。历史题包和已发布报告仍使用 `4864321`。

## v0.3 · 决策一致，写入记录也可信吗？

三个[构造样本](tests/fixtures/write_sequence.jsonl)的策略都建议从 5 缩到 4。只用 Python 就可以检查控制器每一步写入的顺序。

```bash
python -m replay trace tests/fixtures/write_sequence.jsonl
```

| 行 | 冷却时间预写 | 期望副本写入 | 写入顺序检查 |
| --- | --- | --- | --- |
| 1 | 成功 | 成功 | 符合 |
| 2 | 失败 | 未尝试 | 符合，控制器提前返回 |
| 3 | 失败 | 成功 | 矛盾，报告 `spec_after_prewrite_failure` |

按[运行手册](docs/runbook.md#检查写入顺序)加上 `--upstream` 复算，三行的 `decision_match` 都是 `true`。第三行仍有 `write_sequence_valid=false`。字段含义和未知状态见[逐轮快照](docs/data-contract.md#逐轮快照)。

历史复盘已按场景分成[四个分析器](src/replay/analyzers)。遇到空失败表，只有采集登记也为零时才确认零条。缺表、空表无登记或条数冲突都会标为证据不足，其他批次继续分析。原有 18 道题与 v0.2 评测协议保持不变。

## 模型引用能定位，就能相信回答吗？

在 [D03 模型原文](http://127.0.0.1:8765/?case=D03&study=dev&attempt=1%2Fdirect#archive)中，Qwen3 引用第 32 行，算出接管耗时 18.516 秒。点开那行，持有者仍是旧 Pod。第 35 行才首次采到新 Pod，按记录值相差 21.955 秒。两行都在模型输入里，只有核对内容才能看出错误。

本地 Qwen3-4B-Instruct-2507 在 18 道开发题上运行 3 种方法各 3 轮。[主实验](reports/experiments.md)共 162 次尝试。发现模型常把字段路径写错后，用相同的首轮消息重跑 10 道策略题，限制它只能引用已提供的字段。下表只比较[两批共有的 90 对记录](reports/field-comparison.md)。

| 检查项 | [主实验](reports/qwen3-4b-dev/report.md) | [字段约束](reports/qwen3-4b-fields/report.md) |
| --- | ---: | ---: |
| 预测与解释的格式和引用通过 | 0/90 | 90/90 |
| 预测动作与目标匹配 Go | 21/45 | 27/45 |
| 预测同时通过格式、引用、判断和决策检查 | 0/45 | 27/45 |

**新增的 6 次决策匹配全部来自 P03。** [这次回答](http://127.0.0.1:8765/?case=P03&study=policy&attempt=1%2Fdirect#archive)正确给出扩容至 6，却把 QPS 和延迟的阈值当成副本需求。打开[本机逐题对照](http://127.0.0.1:8765/study?study=policy)可切换同题、同方法、同轮次的两份记录，无需模型。

[AI 辅助语义复核](reports/ai-assisted-review/README.md)覆盖两批共 126 条回答。字段约束组中，自动通过的 27 次预测均未通过理由与证据复核，整题通过为 **0/45**。30 个去重单元已完成裁定，独立人工评审尚未完成。上表和交互页保留原始自动评分。

## 工程系统能独立核实 AI 回答的哪些部分？

在[离线核验实验](docs/trust-study.md)里，Qwen3 找到了首次采到新持有者的第 35 行，却给出 154 毫秒。将同一行号分别配上错误时间、正确时间和缺行的工具结果，观察程序如何判断。

```bash
python -m replay check-handoff 35 154
python -m replay check-handoff 35 21955
python -m replay check-handoff 35 21955 --condition gap
python -m replay trust-study
```

[逐条结果](reports/trust/report.md)包含两款本地模型的 36 次新推理和旧批次的 90 次策略预测。新推理只覆盖同一次历史演练及两个构造变体。两字段完整答对的样本为零，因此无法估计正确回答误拦率。以上命令无需启动模型。

## 命令行

```bash
python eval/dev/verify/check.py
python -m replay import
python -m replay show D01
python -m replay show D02 --raw
python -m replay show P05
python -m replay check-report reports/qwen3-4b-dev
python -m replay check-report reports/qwen3-4b-fields
python -m replay compare-fields reports/qwen3-4b-dev reports/qwen3-4b-fields
python -m pytest -q
```

`show` 对历史题现场计算，对策略题展示[已核验的 Go 输出](reports/go.json)。`--raw` 只显示本题允许的输入。需要从头执行 Go 或检查逐轮 JSONL 时，见[复算步骤](docs/runbook.md#重新执行-go)。

## 历史遥测的交叉检查

[11 个控制器隔离场景](reports/controller.md)调用上游 Reconcile 和内存客户端，记录实际投票与写入。10 条可回放决策一致，1 条提前返回。相同的扩容建议在 spec 写入失败和最终状态更新失败时，会留下不同的期望副本数。

在上游另外 [28 轮稳定窗口实验](reports/sweep.md)中，程序从 6,412 个采样点找出 64 个副本下降点。采集区间内的 1,483 条失败中，3 条在下降采样前后 30 秒内。报告链接到每条命中的原始行。这个检查用于验证时间对齐和重叠窗口计数，不能推断因果，也不计入模型评测。

## 进度与适用范围

- [公开开发题](eval/dev/README.md)包括 5 道预测题、5 道解释题和 8 道历史题。以 [4864321](https://github.com/weirong-ui/kubestasis/tree/4864321faa001568fb607b4a07a940d76cabb0b0) 为基线，对照 16 个上游文件和 767 条题内引用，同一行在不同题中会重复计入。
- [三种模型流程](docs/protocol.md)共用题级白名单。v0.2 按各轮实际发送的行与字段核验引用。未指定模型时批量命令只做配置检查，保留 [v0.1 的 54 项预检](reports/preflight/report.md)供追溯。
- 支持读取和复算逐轮快照，未修改上游仓库或接入线上采集，未做外部用户试用。历史计数不能还原每次操作。开发题之间有关联，正式评测需要[独立采样与留出检查](docs/splits.md)。

## 许可

代码与开发题采用 [Apache-2.0](LICENSE)。开发题包保留了上游[原始来源与散列](eval/dev/verify/sources.json)和[许可证](eval/dev/LICENSE)。界面使用 [Lucide Activity 0.468.0](https://github.com/lucide-icons/lucide/blob/0.468.0/icons/activity.svg)，见[图标许可](src/replay/web/LUCIDE-LICENSE.txt)。

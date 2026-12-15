# 控制器隔离试验

固定 [KubeStasis 4864321](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/internal/controller/app_controller.go#L204-L247)，使用 controller-runtime 的内存客户端。每个场景从 4 个期望副本和空的状态副本计数开始，单独执行一次 Reconcile。未连接集群、拉取镜像或发起 Prometheus 查询。

## 从决策到写入

同一组指标都建议从 4 扩到 6。先更新上次伸缩时间，再写期望副本，最后更新状态。在模拟接口的指定位置返回一次普通错误，回读对象得到下表。

| 注入位置 | 冷却起点预写 | spec 更新 | 最终状态更新 | 回读 spec.replicas | 回读 status.desiredReplicas |
| --- | --- | --- | --- | ---: | ---: |
| 无 | 成功 | 成功 | 成功 | 6 | 6 |
| 预写 | 失败 | 未尝试 | 未尝试 | 4 | 0 |
| spec | 成功 | 失败 | 未尝试 | 4 | 0 |
| 最终状态 | 成功 | 成功 | 失败 | 6 | 0 |

四行的决策和原因码都一致。最后一行的调和返回错误，但期望副本已经变为 6。表中的 0 是未更新的初始值，无法反映运行中的 Pod 数量。这也解释了为什么 [D06](../eval/dev/cases/D06.json) 仅靠扩容计数和 spec 采样无法逐笔确认写入成功。

## 另外七个场景

- 持续低负载已超过 60 秒，投票建议 1，本轮按步长从 4 缩至 3。
- 首次低负载时设置稳定窗口起点。分别检查起点更新成功、起点更新失败。失败后不再更新最终状态。
- 全弃权、未配置策略、未配置指标源都保持 4。原因码分别为 `no_metrics_data`、`no_policy`、`no_metrics_source`。后两种没有指标查询。
- 首次添加 finalizer 后提前返回，标为 skipped，无决策可回放。

## 复现和边界

按照[运行手册](../docs/runbook.md#重新执行-go)准备只读快照。下列命令在当前仓库运行。保存位置必须是新文件。

```bash
python -m replay capture-demo .local/kubestasis --save .local/rounds.jsonl
python -m replay trace .local/rounds.jsonl --upstream .local/kubestasis
```

[临时覆盖](../src/replay/capture.py)只在 go test 编译时替换一处 Decide 调用，固定该调用的时钟。在[测试桥接代码](../src/replay/bridge/capture_test.go)中分别关闭和开启输入、投票和决策记录。两次均使用相同的接口拦截器，核对查询次数、各步写入、回读副本、计时字段是否存在、调和错误与重新入队结果。投票按请求顺序记录，两次 QPS 的目标不同，第二次弃权，记录时不额外查询。

再将这 11 条快照交给未替换 Decide 的[回放程序](../src/replay/engine.py)。10 条决策的动作、目标、原因码、计时操作和信号一致。1 条跳过。CI 的[集成测试](../tests/test_capture.py)还会改动一份副本中的信号，要求检查器仅报告该字段不符。

原始快照属于测试输入。模拟客户端无法覆盖真实 API 并发、缓存延迟、实际就绪或网络异常。此试验也没有测试生产采集队列、关停与写盘性能。

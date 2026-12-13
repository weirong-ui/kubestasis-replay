# v0.1 复算记录

2026-12-13 在 Windows 上使用 Python 3.13 和 Go 1.27.3 核验。固定代码快照为 [4864321](https://github.com/weirong-ui/kubestasis/tree/4864321faa001568fb607b4a07a940d76cabb0b0)。历史数据仅核对当时保留的观测，无法从快照推定演练所用镜像版本。

## D01 手算

节点 [299 行](https://github.com/weirong-ui/kubestasis/blob/4864321/docs/drill/artifacts/nodes.csv#L299) 和 [455 行](https://github.com/weirong-ui/kubestasis/blob/4864321/docs/drill/artifacts/nodes.csv#L455) 给出 UTC 窗口 `[10:31:10.336, 10:32:11.200)`，共 60.864 秒。

| UTC | 计数 | 取舍 |
| --- | --- | --- |
| 10:31:07.194 | [51](https://github.com/weirong-ui/kubestasis/blob/4864321/docs/drill/artifacts/metrics.csv#L47) | 早于起点，排除。此行仅用于说明协议，不进入本题输入。 |
| 10:31:12.308 | [54](https://github.com/weirong-ui/kubestasis/blob/4864321/docs/drill/artifacts/metrics.csv#L49) | 窗口内第一条 |
| 10:32:08.747 | [58](https://github.com/weirong-ui/kubestasis/blob/4864321/docs/drill/artifacts/metrics.csv#L71) | 窗口内最后一条 |

[Lease 第 102 至 154 行](https://github.com/weirong-ui/kubestasis/blob/4864321/docs/drill/artifacts/samples.csv#L102-L154)有 53 条，均指向 z9bf7。其 12 个计数样本单调不减，首末相差 4。能确认原 Leader 做过决策。[控制器计数位置](https://github.com/weirong-ui/kubestasis/blob/4864321/internal/controller/app_controller.go#L204-L247)说明无动作也会计数。写入是否成功、采样间是否中断、每次续约时间均需要额外证据。

## 其余历史题

| 题号 | 可复核结果 | 需要避免的误判 |
| --- | --- | --- |
| [D02](../eval/dev/cases/D02.json) | 持有者采样未变，缺少计数或执行记录 | 从租约倒推决策 |
| [D03](../eval/dev/cases/D03.json) | 注入到首个新持有者样本相差 21.955 秒，约 22 秒 | 注入只到秒，不能报告精确切换时刻 |
| [D04](../eval/dev/cases/D04.json) | 只见持有者切换 | 缺少进程执行区间，无法判断瞬时重叠 |
| [D05](../eval/dev/cases/D05.json) | 34 个副本样本、13 个指标时刻、各 Pod 峰值之和 4、spec 峰值 2 | 26 条 Pod 记录重复覆盖同一时刻 |
| [D06](../eval/dev/cases/D06.json) | 缺少逐笔写入回执 | 用累计计数替代成功写入 |
| [D07](../eval/dev/cases/D07.json) | 935 和 950 秒下降，窗口并集内的唯一失败早于首次下降约 18 秒 | 时间邻近无法证明因果 |
| [D08](../eval/dev/cases/D08.json) | P1 和 P3 各有 3 次下降，检查 195 和 226 条失败事件，邻近窗口内各 0 条 | 外推到其他运行 |

## Go 回放

[结果文件](go.json)保留原始动作、目标、分支、计时操作与信号。10 例均与[预登记答案](../eval/dev/grading/answers.json)的动作、目标和原因码一致。P04 和 P05 只改持续时间，目标从 5 变为 4。额外的纳秒测试在边界前 1 ns 仍保持，正好到边界时允许缩容。

## 评测准备

[检查表](preflight/report.md)记录 18 × 3 个未配置模型的任务。测试用的模拟响应只验证控制流程，未计入实验。最值得关注的已知风险是 D08 的直接阅读输入会按预算截断尾部，检索也可能漏掉零事件结论所需的完整区间。后续检查每题的截断、工具入参、引用与人工支持度，保留失败记录。

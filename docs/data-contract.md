# 数据契约

## 历史证据

`eval/dev/cases` 只含裁剪后的题目。导入器检查清单及题目 SHA-256，在 SQLite 中写入允许的视图与来源索引。原始 CSV 和 JSONL 保留在独立的上游快照，原始路径和换行归一后的 SHA-256 见 [sources.json](../eval/dev/verify/sources.json)。`verify` 读取这些文件核对内容，不将其全量送进模型。

CSV 表头占第 1 行，JSONL 从第 1 条开始。节点、Lease 和 Pod 计数使用 UTC，遥测按对应 meta 的 started_at 对齐。题包保留的相对失败事件时间精度为微秒，核验原始纳秒时误差需小于 1 微秒。时间线使用左闭右开区间，边界上下文可单独引用。

| 查询 | 参数和边界 |
| --- | --- |
| timeline | start 和 end 为 UTC，kinds 为表名列表。按时间升序，显示同一来源流采样间隔。 |
| counter_delta | pod 用全名，field 为 decisions_total 或 scaleup_total。只比较同一 Pod，少于两个样本、乱序或计数回退时拒算。传 max_gap_s 可限制间隔，D01 采用 10 秒。 |
| events_near | trial 绑定本题运行，anchors 为副本行引用列表。按正负 radius_s 含边界，重叠窗口按运行与失败行号去重。 |
| evidence | ids 最多 32 个，只展开当前题实际存在的引用。 |

## 逐轮快照

`trace` 读取本地 UTF-8 JSONL，逐行报告诊断。以下为构造样例，示范边界前 1 纳秒。文件中的时间戳须以 Z 结尾。

```bash
python -m replay trace tests/fixtures/boundary.jsonl
python -m replay trace tests/fixtures/boundary.jsonl --upstream .local/kubestasis
```

| 字段 | 约束 |
| --- | --- |
| v / build | 版本 1 和上游的完整提交号，其他版本标记 incomplete |
| run / instance / seq | 运行批次、包含 Pod UID 与进程启动标识的实例名、非负序号。重复键拒收。跳号、时间回退或 dropped 记录为缺口。 |
| at / evaluated | 决策时钟。未进入伸缩分支时填写 false，保留写入信息并跳过回放。 |
| input | 实际传入的 current、has_policy、has_source。策略存在时需提供 min、max、window_s、cooldown_s、step_pct、hysteresis_pct 及实际 below_target_since、last_scaling_at。无历史为 null。 |
| input.metrics / votes | 有来源和策略时保留实际指标顺序，逐一校验类型、目标、连续 index。重复类型分开消费。弃权时 ok=false 且 want=null，无法判断具体原因。 |
| decision | 记录 action、to、reason_code、timer_op。计时建议为 keep、set 或 clear。只供本地比较。可选 signals 为原引擎按指标类型记录的整数映射，若存在也须与回放一致。相同类型的每次投票仍按 index 单独保留。 |
| result | 可选 timer 记录低负载起点更新。prewrite、spec、status 分别记录 not_attempted、ok、failed 或 unknown。写入成功不能证明 Pod 已经 Ready。 |

受控开发题以固定 UTC 时刻和题内秒差构造快照，正式逐轮记录保留原始时钟。两者不能混用。检查器不将上一轮的建议作为下一轮的已知状态。可选 dropped 必须是非负整数。部分 JSON、重复字段、重复行和缺字段保留物理行号，原始输入文件保持不变。未采到的数据不能补零。

## 采集边界

本仓库负责读取、核验和回放，尚无来自真实 DecisionSink 的新数据。上游接入时需在原调和路径复制输入，记录三步写入状态和结束路径，默认关闭。需要在控制器侧另测写满丢弃、关停、写盘失败与开启前后的行为一致性。[控制器隔离试验](../reports/controller.md)已经用模拟接口核对了各步写入与回放结果。它没有接入线上采集，也未测量写盘对控制器的影响。请将真实数据与模型调用记录放入 `.local/`，脱敏审核后再决定是否分享。

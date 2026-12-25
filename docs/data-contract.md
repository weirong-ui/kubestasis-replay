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

### 空表和缺失记录

在事件窗口分析器中，单个批次可以带有与 `starts_utc` 同级的非负整数 `failures_events`，来自采集端的元数据。核验上游时会比对原始行数和元数据。保留原表，即使表内 `rows` 为空。计数元数据可以按 `P1.failures_events` 这样的字段路径引用。

| 失败事件表 | 邻近计数 |
| --- | --- |
| 有表，0 行，登记为 0 | 可确认 0 次，引用登记和下降点 |
| 有表，0 行，无登记 | 未知，查询返回 `unconfirmed_empty` |
| 缺表，包括登记为 0 的情况 | 未知，查询返回 `missing_failures` |
| 行数与登记不符 | 未知，查询返回 `failure_count_mismatch` |
| 有记录且无登记 | 沿用冻结开发题的规则，统计给定行，不能外推到采集范围之外 |

缺少副本样本时无法确定下降点。若副本表有采样但没有下降，且失败表可用，则下降窗口为空，窗口内计数为 0。每轮独立判断，未知值在摘要中用 `null` 表示。空表变体见[回归测试](../tests/test_analyzers.py)，没有更改公开题包或开放上传接口。

## 逐轮快照

`trace` 读取本地 UTF-8 JSONL，逐行报告诊断。以下为构造样例，示范边界前 1 纳秒。文件中的时间戳须以 Z 结尾。

```bash
python -m replay trace tests/fixtures/boundary.jsonl
python -m replay trace tests/fixtures/boundary.jsonl --upstream .local/kubestasis
```

| 字段 | 约束 |
| --- | --- |
| v / build | v 为整数 1。build 必须精确匹配[支持列表](../src/replay/upstream.py)中的完整提交号。短前缀、分支名、未知提交或不支持的格式版本标记为 incomplete，不送入 Go。 |
| run / instance / seq | 运行批次、包含 Pod UID 与进程启动标识的实例名、非负序号。重复键拒收。跳号、时间回退或 dropped 记录为缺口。 |
| at / evaluated | 决策时钟。未进入伸缩分支时填写 false，保留写入信息并跳过回放。 |
| input | 实际传入的 current、has_policy、has_source。策略存在时需提供 min、max、window_s、cooldown_s、step_pct、hysteresis_pct 及实际 below_target_since、last_scaling_at。无历史为 null。 |
| input.metrics / votes | 有来源和策略时保留实际指标顺序，逐一校验类型、目标、连续 index。重复类型分开消费。弃权时 ok=false 且 want=null，无法判断具体原因。 |
| decision | 记录 action、to、reason_code、timer_op。计时建议为 keep、set 或 clear。只供本地比较。可选 signals 为原引擎按指标类型记录的整数映射，若存在也须与回放一致。相同类型的每次投票仍按 index 单独保留。 |
| result | 可选 timer 记录低负载起点更新。prewrite、spec、status 分别记录 not_attempted、ok、failed 或 unknown。写入成功不能证明 Pod 已经 Ready。 |

受控开发题以固定 UTC 时刻和题内秒差构造快照，正式逐轮记录保留原始时钟。两者不能混用。检查器不将上一轮的建议作为下一轮的已知状态。可选 dropped 必须是非负整数。部分 JSON、重复字段、重复行和缺字段保留物理行号，原始输入文件保持不变。未采到的数据不能补零。

### 读取 trace 的检查结果

每行的 `status` 描述解析和决策回放情况。未提供源码时只做本地验证，`validated` 表示输入可复算。未进入决策的行标为 `skipped`。

| 字段 | 如何解释 |
| --- | --- |
| `build` | 记录声明的提交号，无法取得字符串时为 `null`。该值本身不能证明采集端运行了对应二进制文件。 |
| `replayed_build` | 执行 Go 复算所用工作树的提交号。没有执行复算时为 `null`。 |
| `decision_match` | 与对应提交的 Go 决策相同为 `true`，有差异为 `false` 并列出 `diff`。未复算时为 `null`。 |
| `write_sequence_valid` | 写入路径符合记录的决策为 `true`，有明确矛盾为 `false`，无法判定为 `null`。 |
| `write_issues` | 每行的写入矛盾代码，同时列入顶层 `issues` 并标注物理行号。`failed` 仍记录实际报告失败的步骤。 |

传入一个或多个 `--upstream` 后，程序先按[完整提交号](runbook.md#跨版本回放)匹配所有可复算行。缺少必要工作树、重复提供同一提交、提供未支持的源码或存在 Git 可见改动时，命令会在启动 Go 前报错。程序不会下载或切换源码。各版本分批运行，结果按原始物理行号写回报告。去重与连续性检查仍使用原来的批次、实例和序号。

四个版本进入伸缩决策后遵循相同的[控制器写入路径](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/internal/controller/app_controller.go#L204-L247)。稳定计时值发生变化才写 `timer`。需要伸缩时先写 `prewrite`，再写 `spec`。保持不变时跳过这两步。正常路径最后写 `status`。任一步失败后应停止。每步记录的是该步骤的最终结果，内部重试不单独计入。

预写失败后停止是合法的失败路径。后续若仍尝试写副本，就会报告 `spec_after_prewrite_failure`。保持不变却写副本会报告 `unexpected_spec`。应执行的步骤结果未知、缺少必要的计时写入记录，或流程在必要步骤前中止且原因不明时，不能确认完整顺序。已知矛盾优先于未知。未执行决策或输入无效的行不做写入顺序推断。

写入检查只核对记录与执行路径的相容性。实际持久化结果仍需 API 回执和对象回读。命令沿用诊断输出模式，自动化检查应读取报告中的 `issues` 与各行字段。

## 采集边界

上游 `b2e7b5a` 增加了默认关闭的 DecisionSink。保留 v1 公共字段，对该提交和采集部署版本 `e0fdaf3` 的记录增加以下校验。旧版样例与报告保持原契约。

| 字段 | 解释与约束 |
| --- | --- |
| `run`、`instance`、`seq`、`dropped` | 批次、Pod UID 与随机进程标识、从 1 开始的提交序号、上次入队后因队列满而丢弃的条数。首条序号大于 1 也报告缺口。跳号和丢弃可能描述同一批缺记录，不能直接相加。 |
| `namespace`、`name`、`uid`、`resource_version` | 请求中的对象键和初次读到的 App 身份、版本。`get` 和 `not_found` 未成功读取，不要求后两项。 |
| `path`、`at`、`finished_at` | 仅 `scaler` 允许决策。其他路径没有 input 和 decision，votes 为空数组。金丝雀和自愈分支仍可能写 status。at 为决策时钟，未决策时取调和开始时间。结束时间不得早于 at。并发调和按完成时提交，可出现开始时钟乱序。 |
| `input.metrics`、`votes`、`decision.signals` | 策略存在时明确列出指标。策略省略指标时采集器写出空数组，此时允许零票。配置了指标和来源时缺票仍拒收。signals 为必填映射。 |
| `result`、`write_versions`、`returned_error` | 四个步骤都需记录。仅结果为 ok 的步骤必须有对应非空版本字符串。版本是 API 返回的不透明标识，不推断连续性。spec 表示整个 Apply 的最终结果，含内部读取和冲突重试。冲突可能转为重新排队，控制器未返回错误也可有失败步骤。 |

报告的 `sink` 字段列出核对原件所需的身份、时间和回执。没有完整收尾日志时，仅凭文件无法排除尾部丢失。正常关停还应核对上游统计的 Submitted、Written、Dropped、TrailingDrops、Failed 和文件行数。任何丢弃、写盘失败、关闭失败或缺少收尾证据都需要单独披露。

[采集器对照试验](../reports/decision-sink.md)保留了程序真实输出，输入来自模拟场景。历史[控制器隔离试验](../reports/controller.md)使用临时钩子。前两者未采集真实集群，也未测量生产延迟。第三阶段的单节点开发批次另见[集群采集报告](../reports/cluster-capture.md)。请将原始记录、对象标识、关停日志与模型调用记录留在 `.local/`，脱敏审核后再决定是否分享。

[单节点集群试验](../reports/cluster-capture.md)另存白名单 App 事件和阶段快照。观测字段 `current` 对应 spec.replicas，`desired` 对应 status.desiredReplicas，`ready` 对应 status.currentReplicas。缺少状态时保留 null。API 事件的 at 为客户端接收批次后记录的时间，不等于服务端写入时间。资源版本只作同一对象的查找键，顺序采用 watch 返回顺序。

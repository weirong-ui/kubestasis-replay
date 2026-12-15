# v0.2 开发集评测协议

2026-12-14。沿用 [v0.1 题包](../eval/dev/manifest.json)，SHA-256 为 `d627ffba5c5181426a07538cd93fe3a3aaf3375e916f35ab98c48e2383828232`。保留[旧协议](protocol-v0.1.md)与[首次预检](../reports/preflight/report.md)。v0.2 改变了输入、工具返回和判分，禁止把旧记录补列后与新结果合并。

## 实验单位

共有 5 道 P 预测题、5 道 E 解释题、8 道 D 复盘题。D01/D02、D03/D04、D05/D06、P04/P05 成对相关。767 条题内引用包括重复行。开发题用于调试与回归。独立测试须另采数据，同一运行、同一场景族、删减或改写样例整体分组。

每次尝试从空历史开始。各组只接触[白名单](../src/replay/views.py)内的材料。P 从有序投票开始，E 额外知道动作与目标。D 只见本题的表列、行、时间范围和采样说明。D02 无计数，D04 无注入时刻，D05/D06 包含计数先于写入的 definition。模型不能选择其他题或访问评分表。

## 三种方法

| 方法 | 初始输入与选择规则 |
| --- | --- |
| direct | 所有候选片段按时间排序，历史表每十行一片，超预算从尾部逐片移除。多轮遥测先保留各轮副本变化表。 |
| retrieval | 只在本题选最多六片，恢复时间顺序，多轮遥测副本表优先。默认 overlap 按词项和汉字重合排序。可选 bm25 按词频、长度和文档频率打分。 |
| tools | 历史题提供结构、注入时刻或遥测副本变化。按需调用 evidence、timeline、counter_delta、events_near。策略题仅允许 evidence。 |

BM25 用小写英文、数字、下划线词和中文双字组，附[固定领域词表](../src/replay/retrieval.py)。参数 k1=1.2、b=0.75，IDF 为 ln((N+1)/(df+0.5))。每个来源优先选最高分片段，剩余名额按分数分配，同分保留先后顺序。策略题若片段不超过六个则保留全部。旧版词项选择逻辑可在 [797b89e](https://github.com/weirong-ui/kubestasis-replay/tree/797b89e) 复现。

同一个批次固定模型、量化、后端、检索器、温度 0 和输出协议。模型文件 SHA-256 与后端标签由运行者登记，每轮记录实际返回的模型名。每题最多 4 次工具调用，累计输入 16,000 tokens，输出 1,200 tokens，默认限时 60 秒。请求前按 UTF-8 字节数加每条消息 32 字节保守估算，服务返回后累加 usage，重复发送的历史也计入。累计开销可能在服务返回后才发现超限。未指定价格时费用记为 N/A。

可选 `--structured` 要求后端支持 JSON Schema。它固定题号和字段类型、限制数组长度，允许从可见表名和已提供的遥测锚点选参数。回答中的引用仍由模型生成。相同参数重复查询返回 duplicate 并提示作答。一次无时间限制的 timeline 覆盖全部表、所有遥测批次都已查询或达到调用次数上限时提示最终作答。结果过大时只传 result_too_large。

附加实验开关 `--structured --field-refs` 仅约束 P/E 题的回答引用。把本轮消息中出现的字段路径作为 JSON Schema 枚举，整条投票也允许引用它的子字段。只有成功回传的 evidence 结果能增加选项，模型自己的文字与调用参数不增加选项。D 题和工具参数的取值规则保持原样。此设置不限制模型预测的目标副本数，也不会纠正推理或放宽评分。请使用单独批次，勿与默认设置合并。

## 引用的三层判断

1. 原行或字段必须存在于题内白名单。策略题可引用 `input.current`、`votes[0]` 或 `votes[0].want` 等。历史题可用 `metrics:71`、`samples:102-154`、`definition` 等。范围内的每一行都要存在。不满足记 citation。
2. 初始请求按截断后的消息取引用，工具只能从实际返回给模型的内容补充。只给表名、工具参数、模型猜测、截断替代消息或未进入下一轮的结果不增加可见行。允许但未发送的引用记 citation_not_observed。这里的“收到”指后端返回响应的请求携带过该内容，无法证明模型理解了它。
3. 人工核对引用是否支持断言及关键事实是否完整。E、D 的候选通过项在复核前保持 pending。可解析的引用不能替代语义判断。

事件查询返回 `query_id`、题号、批次、去重后的锚点、半径、检查数、命中数和命中行。ID 由查询摘要、事件结果及受检数据的 SHA-256 前 16 位组成。零命中可以引用该 ID，只支持这次查询范围的统计。未返回的失败行不可引用。counter_delta 仅返回首末采样和统计值。

每条本地 JSONL 保存首轮提示摘要、逐轮请求摘要、回复、用量、最终可见清单、工具参数、发送前后摘要与查询结果。独立评分进程用相同配置、冻结题包与记录的模型输出重建请求并重算工具结果。摘要不符记 trace_mismatch，旧记录记 untraceable，均拒绝合并。网络和预算失败不产生通过项。离线重算检查内部一致性，不能独立证明服务端执行过推理。

## 操作

在仓库根目录运行。仅允许本机 HTTP 回环地址。模型后端应支持 Chat Completions 和 usage，确认其未转发请求。完整批次按方法、题号顺序串行运行，写入新文件。先做一次通路检查，正式重复使用 `--repeat 3`。所有原始调用记录仅保存在本机。

```bash
python -m replay batch --out .local/check-v2.jsonl
python -m replay grade .local/check-v2.jsonl --out .local/check-v2
python -m replay batch --model MODEL_ID --endpoint http://127.0.0.1:18471/v1/chat/completions --ranker bm25 --structured --timeout 180 --backend BACKEND_VERSION --model-sha256 MODEL_SHA256 --out .local/study.jsonl
python -m replay audit .local/study.jsonl 1/tools/D08 --messages
python -m replay grade .local/study.jsonl --out .local/study
```

省略 `--model` 只生成预检。可用 `--input-usd` 和 `--output-usd` 提供每百万 tokens 美元单价。查看[复核指南](review.md)获取盲审和分歧裁定命令。

### 从中断处继续

确认原进程已经停止，保留全部原参数，给 `--resume-from` 传入旧文件，为 `--out` 选择新路径。例如原先运行了三轮计划，命令如下。

```bash
python -m replay batch --model MODEL_ID --endpoint http://127.0.0.1:18471/v1/chat/completions --ranker bm25 --structured --timeout 180 --backend BACKEND_VERSION --model-sha256 MODEL_SHA256 --repeat 3 --resume-from .local/study.jsonl --out .local/continued.jsonl
```

程序按轮次、方法、题号检查文件是否为任务列表的连续开头，并核对清单、配置、提示摘要和可重建的回复。已有超时、无效输出等失败原样保留。验证后将原始字节复制到新文件，再从第一条未落盘的任务开始。缺行、重复、损坏的 JSON 和配置变化会导致停止，不覆盖任何已有文件。若末行写到一半，另存一份保留全部完整行的副本，记录舍弃的尾部字节。模型文件和服务端实际版本仍需运行者自行核实。复核和评分均使用续跑产生的新文件。

## 读报告

- CSV 的 `decision_match` 单独检查预测题的题号、动作和整数目标。分母包含全部已运行预测题，无有效预测记未匹配。引用错误时仍可能匹配，这一诊断不改变主判分，也不能证明理由成立。
- P 同时比较动作和目标，要求格式及引用通过。E、D 要求判断正确、覆盖必要事实、无禁止推断且引用支持对应断言。未完成语义审核的组不公布最终通过率。超时、无效输出、引用错误和超限均计失败。未配置模型的任务单列 unrun。
- 支持率按受支持断言数除以所有可核查断言数。拒答召回只统计应拒答且正确说明缺口的题，误拒统计可答题中的 insufficient。分母为零标 N/A。
- 每题记录耗时、用量、工具次数和错误类型。按同题同轮配对，只统计双方有最终判分的结果。直接阅读与检索按首轮消息是否相同分层。首轮材料相同的题只作为一致性对照。
- CSV 的 `status` 保存运行状态，`grade` 另含预登记答案比对与可用的复核结论。`response_sha256` 对逐轮原始回复字符串组成的数组按紧凑 UTF-8 JSON 计算摘要，保留空格和标点差异。中断或缺少回复时留空。原文相同比例只使用双方都有摘要的配对，格式错误的原文也计入。
- `tools` 包括全部工具调用，`delivered_calls` 包括已回传的替代消息。`truncated_calls`、`unavailable_calls` 和 `duplicate_calls` 分别统计超长替换、无可用数据及重复参数。工具成功也可能未送达。`query_count` 只计核验时可引用的查询摘要。中断记录只提供诊断，已收到的用量可能低估实际消耗。
- 完整三轮的汇总任务通过率等于各轮均值。重复次数不增加独立样本数。多种错误可能同时出现，主错误按格式、引用、判断、决策或语义顺序登记。如发现泄漏，停止比较并重建受影响批次。

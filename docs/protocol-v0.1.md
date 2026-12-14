# v0.1 开发集评测协议

冻结日期为 2026-12-13。[清单](../eval/dev/manifest.json)的 SHA-256 是 `d627ffba5c5181426a07538cd93fe3a3aaf3375e916f35ab98c48e2383828232`。换题、调整可见字段或计分规则时需另存版本并重新建立基线。公开 18 题只用于开发。正式留出集按运行批次与场景族隔离，近重复和删减题整体划分。

## 输入隔离

| 任务 | 可见信息 | 排除项 |
| --- | --- | --- |
| P 预测 | 题干、策略、决策前快照、有序投票 | 当轮动作、目标、原因、执行结果 |
| E 解释 | 同 P，另含已知动作与目标 | 原因码、分支文本、后续状态 |
| D 复盘 | 本题指定的原始列、边界观测、采样说明 | 其他题、总结、补齐后的观测 |

每题先按白名单生成新视图，再建片段、请求模型、分派工具和检查引用。每次请求从空历史开始。D02 不含 metrics，D04 不含注入时刻。P 和 E 从投票开始，无法评估 PromQL 解析能力。Go、参考答案与复盘页摘要均不进入模型上下文。模型不能自行选择题号、文件路径或运行批次。

## 三种方法

1. `direct` 依次提供策略片段或按起始时间排序的历史片段，同一表每 10 行一个片段。超预算从尾部逐片移除并记录数量。
2. `retrieval` 只在当前题按问题词项、汉字及字段别名的交集数排序，同分优先原顺序，取最多 6 个片段，按原顺序展示。
3. `tools` 提供表结构、时间和可用锚点。策略题允许用 evidence 查询字段。历史题另允许 timeline、counter_delta 和 events_near。模型一次只请求一个 JSON 工具对象，最多 4 次。结果过大时明确返回 result_too_large，禁止读取评分侧。

每组使用同一模型快照、温度 0 和相同输出协议。默认每题限时 60 秒，累计输入上限 16,000 tokens，累计输出 1,200 tokens。每次请求前使用 UTF-8 字节数加消息开销保守估算，可能提前截断。以服务返回的 usage 累加实际用量，重复发送的历史也计入。调用次数、逐轮用量、延迟、截断、模型名、提示摘要、工具参数、答案或失败状态均写入本地 JSONL。

## 运行

后端需要提供本地兼容 Chat Completions 的 JSON 接口，支持 `response_format=json_object` 并返回 usage。仅允许 HTTP 回环地址，默认端口 11434。不自动下载模型。指定实际已安装的模型名，确认该后端本身不会把数据转发到外部。

```bash
python -m replay batch --out .local/preflight.jsonl
python -m replay grade .local/preflight.jsonl --out .local/preflight
python -m replay batch --model MODEL_ID --out .local/smoke.jsonl
python -m replay grade .local/smoke.jsonl --out .local/smoke
python -m replay batch --model MODEL_ID --repeat 3 --out .local/study.jsonl
python -m replay grade .local/study.jsonl --out .local/study
```

第一组命令只检查流程，不请求模型。另一个本地接口可用 `--endpoint http://127.0.0.1:8000/v1/chat/completions`。已知价格时同时传 `--input-usd` 和 `--output-usd`，单位为每百万 tokens 的美元价格。无价格标 N/A。页面体验可用 `python -m replay serve --model MODEL_ID`。

## 引用与判分

模型输出示例取自 D02。

```json
{
  "case": "D02",
  "verdict": "insufficient",
  "claims": [{"text": "租约采样中的持有者未变。", "refs": ["samples:102-154"]}],
  "missing": ["需要逐 Pod 决策计数或逐次执行记录。"],
  "limits": ["租约持有者身份无法证明控制循环在执行。"]
}
```

引用必须是当前视图的字段路径或表名与原行号。范围引用要求中间每行均可见。P 另需给出 action 和整数 to。逐题拒答需说明具体缺口。程序先检查 JSON、字段和引用，再由独立评分进程加载[公开开发题评分表](../eval/dev/grading/cases.csv)。P 题比较动作与目标。E 和 D 要求事实完整、无禁止推断且每个断言都得到引用支持。自动检查无法裁定语义，合格候选标为 pending。

对照原行逐条复审后，在 `.local/reviews.json` 记录人工结论。键由轮次、方法和题号组成。下例仅说明格式，supported 填实际获支持的断言数。P 的断言也需人工核实才能报告整体支持率。

```json
{"1/tools/D02":{"pass":true,"supported":1}}
```

```bash
python -m replay grade .local/study.jsonl --reviews .local/reviews.json --out .local/reviewed
```

- 任务通过率按 P、E、D 分开，分母含超时、无效 JSON、无效引用、超预算和服务错误。未配置模型的任务单列 unrun。人工审核未结束的组标待审。
- 证据支持率为受支持断言数除以可核查断言数。拒答召回以应拒答题为分母，要求指出缺口并通过复核。误拒以可答题为分母。分母为零显示 N/A。
- Markdown 汇总与 CSV 明细保留错误状态和开销。同题配对只统计双方均已判定的轮次。三轮题数相同，汇总通过率等于三轮通过率均值。重复运行不会增加独立样本数。
- 冻结输入泄漏时停止比较，核对投影、缓存、工具和索引。保留不利结果和检索漏项，不能用确定性回放替换失败的模型回答。

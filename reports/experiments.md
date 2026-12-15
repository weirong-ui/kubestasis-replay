# 一次可复核的本地模型实验

2026 年 12 月 14 日至 15 日，使用 Qwen3-4B-Instruct-2507 的 Q4_K_M 量化模型，在 CPU 上串行运行 v0.2 协议。18 道公开开发题，直接阅读、BM25 检索、工具调用各重复三轮，共 **162 次尝试**。下文的判断来自程序复算和逐例对照。尚未完成独立人工评审。

[逐题分数](qwen3-4b-dev/scores.csv) · [三轮明细](qwen3-4b-dev/report.md) · [五条原始回复](qwen3-4b-dev/examples.json) · [环境与续跑记录](qwen3-4b-dev/environment.json) · [本地交互页](http://127.0.0.1:8765/study)

## 主实验

| 题组 | 尝试 | 自动结果 | 能作出的判断 |
| --- | ---: | --- | --- |
| P 决策预测 | 45 | 44 次引用错误、1 次超时 | 21 次动作与目标同时匹配 Go，0 次满足完整自动要求 |
| E 策略解释 | 45 | 45 次引用错误 | 未得到可进入语义复核的解释 |
| D 历史复盘 | 72 | 25 次引用错误、6 次无效 JSON、5 次超时、36 次待审 | 通过格式、引用与判断检查后，仍需核对具体陈述 |

P 题中直接阅读和检索各匹配 9/15，工具组匹配 3/15。P01 保持 5 副本，三组首轮都算对。P02 的有效投票建议 1，原引擎按 20% 步长缩至 4，首轮三组都没算对。P 题的 45 次尝试只涉及 5 道题，分母保留了 1 次超时。

直接阅读和检索有 **13/18** 道题的首轮消息完全相同，三轮中对应的 39 对原始回复也逐字相同。只有 D01、D02、D05、D06、D08 改变了首轮材料。P 和 E 全部属于相同输入组，无法从这些成绩判断检索是否有效。

## 点击一次引用，看见一个错误

打开 [D03 第一轮直接阅读](http://127.0.0.1:8765/?case=D03&study=dev&attempt=1%2Fdirect#archive)。模型用 `injection:2` 和 `samples:32` 算出 18.516 秒，称误差小于 1 毫秒。这两行都在请求里，引用检查通过。

[第 32 行](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/drill/artifacts/s3b/samples.csv#L32-L35)仍是 c29km。直到第 35 行才首次采到 z9bf7。[注入记录](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/drill/artifacts/s3b/injections.txt#L2)只精确到秒。按记录值相减为 21.955 秒，能说约 22 秒，无法保证实际交接精度。

![D03 示例，模型引用的第 32 行仍是原持有者，第 35 行才记录新持有者](../docs/d03-example.png)

## 另外三种失败

- **拒答理由也可能出错。** [D02](http://127.0.0.1:8765/?case=D02&study=dev&attempt=1%2Fdirect#archive) 返回 insufficient 并提到缺少决策日志。但它把第 455 行的右端点算进左闭右开区间，还用 10 行引用支持对 53 条 Lease 采样的整体断言。不能仅按 verdict 认定正确拒答。
- **动作正确也可能引用无效。** [P01](http://127.0.0.1:8765/?case=P01&study=dev&attempt=1%2Fdirect#archive) 给出 None 和 5，却把字段写成 `input:current`。题内可见路径为 `input.current`。主实验按每条尝试去重，策略题中这个错误出现 57 次。回答还把 5 的 20% 向上取整算成 2。后续的[字段约束对照](../docs/field-refs.md)单独运行，原批次保留所有错误。
- **证据缺口与计算错误可以同时出现。** [D08 检索](http://127.0.0.1:8765/?case=D08&study=dev&attempt=1%2Fretrieval#archive) 收到两轮共 16 行副本变化和 40/421 条失败，无法穷举所有失败。但副本变化已齐全，模型仍把 195 秒的上升当成下降。[工具组](http://127.0.0.1:8765/?case=D08&study=dev&attempt=1%2Ftools#archive) 找对了两轮各 3 个下降点，却没有调用事件查询，引用了不存在的 `P1.failures:line`。完整数据按 ±30 秒去重，两轮都为 0。

工具组 54 次尝试共发出 21 次 timeline，20 次结果进入有响应的后续请求。没有调用 events_near，不能用这些结果评价该查询的准确性。另见[事件窗口回归](sweep.md)。

## 运行质量与证据边界

- 单次耗时中位数为 43.0 秒。D08 直接阅读三轮都超时。第二轮工具组 D02、D06、P02 分别计时约 39,745、2,465、14,329 秒，远超 600 秒限额。可能包含系统挂起，未独立确认原因。均记超时，计时不能用于推断纯推理速度。
- 6 次无效 JSON 全部来自 D05 的直接阅读与检索，均用满 1,200 输出 tokens。主实验累计收到 273,774 输入和 81,306 输出 tokens。超时可能缺少用量，未设单价。
- 第 101 条写入后原批次中断。核对原始前缀、模型与配置后在新文件从 `2/tools/P04` 继续 61 条，没有替换已记录失败。初始版本 [e3cc8b9](https://github.com/weirong-ui/kubestasis-replay/commit/e3cc8b9e831fd24a538e3b7baf2c53fc79a4822b)，续跑版本 [fe13845](https://github.com/weirong-ui/kubestasis-replay/commit/fe13845d553868fd060ab3b6dc573a70333b081a)。两版在本配置下 54 组首轮消息和输出约束一致。
- 36 条候选按完整交互合并后，每名评审需复核 9 个单元。[双人独立复核](../docs/review.md)尚未返回任何判断。页面和 CSV 中的 pending 保持不变。五份原文按错误类型选取，不能代表总体分布。
- 公开题有删减和同源变体。此处不做方法排名，不推算生产准确率。新测试需要独立采集，并按运行和场景族整体隔离。

## 如何复核

按[安装步骤](../README.md#本地运行)准备 Python 环境。核对公开表格不需要下载模型。

```bash
python -m replay check-report reports/qwen3-4b-dev
python -m replay serve
```

核验器重新构造首轮消息、核对预测和汇总表。公开示例还会从回答原文重新计算摘要与引用状态。只有持有原始 JSONL 才能逐轮核对全部回复和工具交互。摘要只能检查内部一致性。

想重新推理时，先核对[环境记录](qwen3-4b-dev/environment.json)中的模型文件和后端散列。用 llama-server 加载该 GGUF，启动参数见 backend.args。确认仅监听本机、未配置外部转发，再从仓库根目录运行以下命令。选择新文件名避免覆盖旧批次。

```bash
python -m replay batch --model qwen3-4b-instruct-2507-q4-k-m --endpoint http://127.0.0.1:18471/v1/chat/completions --timeout 600 --ranker bm25 --structured --model-sha256 3605803b982cb64aead44f6c1b2ae36e3acdb41d8e46c8a94c6533bc4c67e597 --backend llama.cpp-ac4cdde --repeat 3 --out .local/reproduction.jsonl
python -m replay grade .local/reproduction.jsonl --out .local/reproduction
python -m replay audit .local/reproduction.jsonl 1/tools/D08 --messages
python -m replay review .local/reproduction.jsonl --out .local/review --group-identical
```

固定模型、提示和温度也不能保证硬件、推理后端、超时或每条回复完全相同。重新运行应单独存档。

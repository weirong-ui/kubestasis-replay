# 策略题字段引用对照

2026 年 12 月 15 日。第一轮公开题运行后观察到，模型会把 `input.current` 写成 `input:current`，也会引用不存在的投票。以下补充实验在看到这些错误后设计，适合诊断同一开发集，不能作为独立测试。

[逐题对照表](../reports/field-comparison.md)和[原文分析](../reports/experiments.md)记录了实际结果。90 对记录中，格式与引用通过从 0 次增加到 90 次，预测动作和目标新增匹配的 6 次都来自 P03。

## 比较对象

保留主批次的全部 18 题、三种方法和三轮原始判分。只取其中预先定义的 P01–P05、E01–E05 作为对照，共 90 条。补充批次用 `--suite policy --field-refs` 再运行相同 90 个任务。相同的模型文件、服务、量化、提示、证据、温度和预算。唯一改变生成内容的设置是把回答中 `claims[].refs[]` 的可选值限制为实际提供的字段路径。

不改投票和决策字段，不允许补填遗漏的引用，不重试失败。工具返回值仍需进入下一次请求才可引用。两次实验串行，缓存、机器负载和休眠可能影响耗时。字段选择也会改变后续生成的文字，不能把动作变化完全归因于标点。

## 观察指标

- 按轮次、方法和题号配对，逐对核对首轮消息摘要。两份答案都保留原始错误。不同批次分别评分。
- P/E 共 90 对，核对格式与引用通过数、引用错误、输出截断、超时及工具次数。记录通过到失败、失败到通过的变化。
- P 共 45 对，分别比较动作和整数目标匹配、自动判分通过。缺失预测计失败。记录两边都匹配、只在一侧匹配、两边都不匹配的次数。
- 解释和历史事实是否成立仍由[独立复核](review.md)判断。相同题目重复三次仍只有 5 道 P 和 5 道 E。直接阅读和检索的这些题输入相同，不能用于推断检索提升。

## 操作

在[评测协议](protocol.md)的模型参数之后使用以下选项，两个批次需选择不同的输出文件。

```bash
python -m replay batch --model MODEL_ID --endpoint http://127.0.0.1:18471/v1/chat/completions --timeout 600 --ranker bm25 --structured --model-sha256 MODEL_SHA256 --backend BACKEND_VERSION --repeat 3 --suite policy --field-refs --out .local/policy.jsonl
python -m replay grade .local/policy.jsonl --out .local/policy
python -m replay compare-fields .local/study .local/policy --out .local/comparison.md
```

最后一条命令读取两份已评分的报告目录。主批次和补充批次应使用相同轮数且尚未导入人工判断。程序先独立核对两份公开得分表，检查模型配置和每一对首轮消息摘要，再按题号输出变化。两边都提供 `environment.json` 时，还会比较后端版本、程序 SHA-256 和启动参数；缺少环境记录时会标明无法核对。省略 `--out` 可直接在终端查看。

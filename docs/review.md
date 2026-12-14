# 独立复核与分歧裁定

```bash
python -m replay review .local/study.jsonl --out .local/round1
```

协调人保留原始批次和 `coordinator.json`。每名评审只收到 A 或 B 目录。两套答案独立随机排序、使用不同的随机 ID。仅分发通过格式和可见性核验的模型回答。包内有题干、允许的证据、回答与实际引用展开，隐藏模型、方法、标准答案、评分状态和另一人的判断。工具查询 ID 和答案措辞仍可能暗示方法，不能保证完全盲化。命令不会自动联系评审或发送文件。

## 评审者

先根据题干和证据独立推导，再逐条核对回答。请在本人的 `review.json` 中保留所有随机 ID，每题填写三个字段。

| 字段 | 填写方法 |
| --- | --- |
| supported | 由所引内容支持的 claim 数量。一个 claim 含多项事实时，所有事实都获得支持才记 1。 |
| pass | 对应问题完整作答、关键数值和因果边界正确，所有断言均受支持时填 true。否则填 false。 |
| note | 记录分歧依据、缺失行或推导错误。 |

逐项检查时请注意采样与实际发生时刻的差别、单 Pod 累计值与写入结果的差别、窗口边界、计数回退、事件去重和观测缺口。无对应证据时给出原因及所需观测。引用存在但内容无关、用单点证明整个区间、把时间邻近当因果都应标记。

## 协调人

两位评审独立交回后运行以下命令。

```bash
python -m replay review .local/study.jsonl --out .local/round1 --merge
```

根据批次 SHA-256 检查文件一致性。通过结论或支持数不同的项目写入 `disputes.json`，一致项写入 `resolved.json`。分歧交给独立裁定人，复查实际引用和题目证据。在 `adjudications.json` 按内部批次键记录最终判断、支持数和非空说明。以下仅为文件格式示意。

```json
{"1/tools/D02":{"pass":false,"supported":1,"note":"第二条事实缺少逐轮记录。"}}
```

```bash
python -m replay review .local/study.jsonl --out .local/round1 --merge --adjudications .local/round1/adjudications.json
python -m replay grade .local/study.jsonl --reviews .local/round1/resolved.json --out .local/reviewed
```

`resolved.json` 保存批次摘要 `batch_sha256` 与按题目键索引的 `decisions`。评分时会核对原始文件字节，换行变化也会造成不匹配。不要复用同名题目的其他批次结论。

确认 pending 分歧为零，再发布复核结论。自动失败不能由人工改为通过。对未进入复核包的错误答案，若需计算完整断言支持率，仍应独立核实其全部断言。没有人工复核的报告必须保留待审标记。

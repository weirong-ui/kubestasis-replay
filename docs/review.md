# 独立复核与分歧裁定

```bash
python -m replay review .local/study.jsonl --out .local/round1
```

协调人保留原始批次和 `coordinator.json`。每名评审只收到 A 或 B 目录。两套答案独立随机排序、使用不同的随机 ID。仅分发通过格式和可见性核验的模型回答。包内有题干、允许的证据、回答与实际引用展开，隐藏模型、方法、标准答案、评分状态和另一人的判断。工具查询 ID 和答案措辞仍可能暗示方法，不能保证完全盲化。命令不会自动联系评审或发送文件。

## 评审者

直接用浏览器打开分配给你的 `review.html`。页面已内嵌题目，不需要安装软件或连接模型。

1. 先看题干和题内证据，独立推导答案。点击「查看回答」，再点每条陈述的引用，对照原始行。
2. 每条陈述都要选「支持」或「不支持」，再作整题判断并记录依据。全部陈述都获支持时，仍可能遗漏关键事实，此时应填「不通过」。
3. 中途离开前点「保存草稿」，下次打开同一份页面后导入草稿。页面不会自动上传或保存评语。
4. 全部完成后点「导出复核表」，将下载的 `review.json` 交回协调人。浏览器可能自动为重名文件添加序号。

也可直接编辑个人目录的 `review.json`。保留所有随机 ID，每题填写下表的前三个字段。网页导出的文件还会保存逐条选择。

| 字段 | 填写方法 |
| --- | --- |
| supported | 由所引内容支持的 claim 数量。一个 claim 含多项事实时，所有事实都获得支持才记 1。 |
| pass | 对应问题完整作答、关键数值和因果边界正确，所有断言均受支持时填 true。否则填 false。 |
| note | 记录分歧依据、缺失行或推导错误。 |
| claim_support | 按原顺序列出每条陈述的布尔判断，true 的数量必须等于 supported。 |

逐项检查时请注意采样与实际发生时刻的差别、单 Pod 累计值与写入结果的差别、窗口边界、计数回退、事件去重和观测缺口。无对应证据时给出原因及所需观测。引用存在但内容无关、用单点证明整个区间、把时间邻近当因果都应标记。

## 协调人

把两份交回的文件分别放到对应的 `A/review.json` 和 `B/review.json`，然后运行以下命令。

```bash
python -m replay review .local/study.jsonl --out .local/round1 --merge
```

根据批次 SHA-256 检查文件一致性。通过结论或支持数不同的项目写入 `disputes.json`，一致项写入 `resolved.json`。当两人都提供逐条判断时，支持数相同但具体判断不同也计入分歧。分歧交给独立裁定人，复查实际引用和题目证据。在 `adjudications.json` 按内部批次键记录最终判断、支持数和非空说明。以下仅为文件格式示意。

```json
{"1/tools/D02":{"pass":false,"supported":1,"note":"第二条事实缺少逐轮记录。"}}
```

```bash
python -m replay review .local/study.jsonl --out .local/round1 --merge --adjudications .local/round1/adjudications.json
python -m replay grade .local/study.jsonl --reviews .local/round1/resolved.json --out .local/reviewed
```

`resolved.json` 保存批次摘要 `batch_sha256` 与按题目键索引的 `decisions`。评分时会核对原始文件字节，换行变化也会造成不匹配。不要复用同名题目的其他批次结论。

确认 pending 分歧为零，再发布复核结论。自动失败不能由人工改为通过。对未进入复核包的错误答案，若需计算完整断言支持率，仍应独立核实其全部断言。没有人工复核的报告必须保留待审标记。

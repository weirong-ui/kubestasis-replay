# 开发集与后续留出集

现有 18 题全部用于开发，没有独立留出成绩。按保守原则把相关题目放在同一侧。以下 5 组用于防止重复材料跨集合，不能解释为 5 个独立事故或统计样本。

| 场景族 | 对应题目 | 分组依据 |
| --- | --- | --- |
| leader-activity | D01、D02 | 同一次节点异常，删去计数后的变体 |
| leader-handoff | D03、D04 | 同一组租约采样和注入记录 |
| scaling-writes | D05、D06 | 同一次 HA 验证的计数与副本数据 |
| failure-window | D07、D08 | 遥测 P2、P1 和 P3，共用事件窗口推理方式 |
| controlled-scaling | 全部 P 和 E | 构造投票共用同一策略与规则，包括 59 秒、60 秒的边界变体 |

上游另 28 轮遥测已经用于[回归验证](../reports/sweep.md)，也归入 failure-window，不能再作为未见过的新场景。开发集索引只列 18 题直接使用的材料。检查时还会比对这 28 轮的[运行 ID 与原文件散列](../reports/sweep-sources.json)。空事件文件在不同实验中可能相同，单独命中空文件的散列不视为复用。

## 检查方式

```bash
python -m replay check-split --save-dev .local/dev-split.json
git diff --no-index reports/dev-split.json .local/dev-split.json
python -m replay check-split .local/candidate.json
```

前两条可直接运行。最后一条需要预先整理候选材料的元数据。命令只执行隔离检查，不会把候选内容送进模型或写进开发集。未提供候选时 holdout_checked 为 0。输出路径使用新文件。

候选格式与[开发集索引](../reports/dev-split.json)相同，UTF-8 JSON 数组，每条仅含下列字段。

- `id` 为唯一题号。`family` 为预先登记的场景族，改写题干或删减观测不改变所属族。
- `runs` 包含该题所有演练批次 ID。必须能追溯到原始运行，同一运行不因切片或再次导出而改名。
- `sources` 为原始来源文件的 SHA-256 数组。历史材料把 CRLF 替换成 LF 后计算，沿用[来源清单](../eval/dev/verify/sources.json)。受控策略题没有采集文件，采用冻结用例原始字节的摘要。
- `evidence_sha256` 为白名单投影后 evidence 对象的摘要。按 [evidence_digest](../src/replay/splits.py) 排序键并生成紧凑的 UTF-8 JSON，不包含题号和题干。

标识符允许数字、英文、点、横线和下划线，须以字母或数字开头。比对时忽略标识符大小写。与开发题任一标识、运行、场景族、文件摘要、证据摘要重合就会停止，列出候选序号、冲突维度和对应开发题号。

## 正式使用前

先固定采集计划、场景分组、允许字段、指标和排除规则，再收集独立运行。由未参与提示调试的人员保管原件和答案，检查改写、裁剪和近似重复。检查器信任所提供的元数据，无法验证标签是否诚实，也无法发现所有语义近重复。通过检查只表示没有发现登记项冲突。保留候选清单与原始证据之间的映射供独立核对。评测前冻结后端与评分配置，复核结束前不根据结果调参。

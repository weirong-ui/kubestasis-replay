# 28 轮稳定窗口遥测复算

数据来自[上游固定快照](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep-results.md)。每轮只读取采样 CSV、失败事件 JSONL 和元数据，共 84 个文件。这里核验时间对齐、去重和计数，未将这些记录作为模型题目或独立留出集。

共 6412 个副本采样点、64 个下降点、4122 条失败记录。预热期 2639 条，采集区间内 1483 条，结束后 0 条。采集区间内有 **3 条**落在下降点前后 30 秒内。

按每轮 started_at 对齐 UTC 纳秒时间戳。采集区间为 0 到 1140 秒，包含两个端点。副本采样相邻两行出现下降时，以后一行的时间为锚点。邻近窗口也包含两端，重叠部分按运行与原始行号去重。

## 命中行

| 轮次 | 失败原行 | 类型 | 相对起点（秒） | 下降点原行 | 相对下降点（秒） |
| --- | --- | --- | --- | --- | --- |
| A3 | [1](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-A3.failures.jsonl#L1) | connection_refused | 920.903408785 | [190](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-A3.csv#L190) | -19.096591215 |
| A3 | [2](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-A3.failures.jsonl#L2) | connection_refused | 920.985930979 | [190](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-A3.csv#L190) | -19.014069021 |
| S0-5 | [242](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S0-5.failures.jsonl#L242) | connection_refused | 1074.360204225 | [217](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S0-5.csv#L217) | -0.639795775 |

负值表示失败早于首次采到对应副本下降的时间。采样间隔为 5 秒，时间戳记录到纳秒也无法确定缩容操作的实际时刻或因果。数据来自单节点合成负载，不能据此判断某个稳定窗口最优。

## 全部轮次

轮次链接指向元数据。A 为 HPA 参照轮，S 为 KubeStasis 轮。A2 的事件文件为空，元数据登记 0 条，属于有效观测。文件缺失或登记数量不符时核验会停止。

| 轮次 | 下降点（秒） | 失败总数 | 预热 | 采集区间内 | 区间后 | 邻近失败 |
| --- | --- | --- | --- | --- | --- | --- |
| [A1](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-A1.meta.txt) | 950 | 104 | 6 | 98 | 0 | 0 |
| [A2](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-A2.meta.txt) | 935、950 | 0 | 0 | 0 | 0 | 0 |
| [A3](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-A3.meta.txt) | 940 | 2 | 0 | 2 | 0 | 2 |
| [S0-1](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S0-1.meta.txt) | 835、955、1075 | 104 | 104 | 0 | 0 | 0 |
| [S0-2](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S0-2.meta.txt) | 835、960、1080 | 235 | 98 | 137 | 0 | 0 |
| [S0-3](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S0-3.meta.txt) | 845、965、1085 | 110 | 110 | 0 | 0 | 0 |
| [S0-4](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S0-4.meta.txt) | 830、955、1075 | 134 | 103 | 31 | 0 | 0 |
| [S0-5](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S0-5.meta.txt) | 835、955、1075 | 242 | 109 | 133 | 0 | 1 |
| [S30-1](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S30-1.meta.txt) | 865、985、1105 | 105 | 105 | 0 | 0 | 0 |
| [S30-2](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S30-2.meta.txt) | 865、985、1110 | 110 | 110 | 0 | 0 | 0 |
| [S30-3](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S30-3.meta.txt) | 865、985、1105 | 231 | 104 | 127 | 0 | 0 |
| [S30-4](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S30-4.meta.txt) | 870、990、1110 | 262 | 110 | 152 | 0 | 0 |
| [S30-5](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S30-5.meta.txt) | 865、985、1105 | 105 | 105 | 0 | 0 | 0 |
| [S60-1](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S60-1.meta.txt) | 900、1020、1140 | 258 | 106 | 152 | 0 | 0 |
| [S60-2](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S60-2.meta.txt) | 885、1005、1125 | 109 | 109 | 0 | 0 | 0 |
| [S60-3](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S60-3.meta.txt) | 895、1015、1135 | 110 | 98 | 12 | 0 | 0 |
| [S60-4](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S60-4.meta.txt) | 895、1015、1135 | 320 | 99 | 221 | 0 | 0 |
| [S60-5](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S60-5.meta.txt) | 895、1015、1135 | 202 | 122 | 80 | 0 | 0 |
| [S120-1](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S120-1.meta.txt) | 955、1075 | 104 | 104 | 0 | 0 | 0 |
| [S120-2](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S120-2.meta.txt) | 955、1075 | 175 | 110 | 65 | 0 | 0 |
| [S120-3](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S120-3.meta.txt) | 950、1070 | 108 | 108 | 0 | 0 | 0 |
| [S120-4](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S120-4.meta.txt) | 950、1070 | 104 | 104 | 0 | 0 | 0 |
| [S120-5](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S120-5.meta.txt) | 955、1080 | 108 | 108 | 0 | 0 | 0 |
| [S300-1](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S300-1.meta.txt) | 1140 | 99 | 99 | 0 | 0 | 0 |
| [S300-2](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S300-2.meta.txt) | 1135 | 152 | 101 | 51 | 0 | 0 |
| [S300-3](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S300-3.meta.txt) | 1135 | 101 | 101 | 0 | 0 | 0 |
| [S300-4](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S300-4.meta.txt) | 1135 | 324 | 102 | 222 | 0 | 0 |
| [S300-5](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/docs/benchmark/stabilization-sweep/run-S300-5.meta.txt) | 1135 | 104 | 104 | 0 | 0 | 0 |

复算需要[上游快照](../docs/runbook.md#重新执行-go)。在本仓库根目录运行以下命令，比较生成的 Markdown 与本文件。

```bash
python -m replay sweep .local/kubestasis --save .local/sweep.md
git diff --no-index reports/sweep.md .local/sweep.md
```

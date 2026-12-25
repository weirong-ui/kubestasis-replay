# 运行手册

使用已克隆的仓库根目录。所有路径均相对此目录。首次安装 Python 依赖、下载上游仓库或 Go 模块可能联网。已导入的案例、本地计算和静态资源可离线使用。点击外部来源链接时浏览器会访问 GitHub。

## Windows PowerShell

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[test]"
.\.venv\Scripts\python.exe -m replay serve
```

访问 [D01](http://127.0.0.1:8765/?case=D01)。端口占用时加 `--port 8766`。前台服务用 Ctrl+C 停止。后文的 `python` 指虚拟环境中的解释器。

## Linux 和 macOS

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[test]"
python -m replay serve
```

## 重新执行 Go

使用 Git 和 Go 1.22 或更新版本。以下命令使用单独的只读基线副本。已有干净快照时直接传入路径。

```bash
git clone --no-checkout https://github.com/weirong-ui/kubestasis.git .local/kubestasis
git -C .local/kubestasis checkout --detach 4864321faa001568fb607b4a07a940d76cabb0b0
python eval/dev/verify/check.py .local/kubestasis
python -m replay verify .local/kubestasis --save .local/go.json
git diff --no-index --ignore-space-at-eol reports/go.json .local/go.json
```

题包脚本运行其自带的 10 个固定用例。第二条核验读取题内策略和投票，校验原文件与对应行，再将临时测试通过 `go test -overlay` 编入上游 `internal/scaler`。每场回放独立注入时钟和有序指标源，只调用 Decide。结果与评分侧的动作、目标和原因码逐项比较。应得到 16 个文件、767 条引用和 10 个结果。不同提交或工作树有改动时会停止。

## 跨版本回放

先按上一节准备 `.local/kubestasis`。只需再创建一次新工作树，原目录仍停在历史基线。已有第二个干净工作树时直接使用它的路径。

```bash
git -C .local/kubestasis worktree add --detach ../kubestasis-0ed8c47 0ed8c470b2013a7e2fbb77d7ac54b392ac709f0d
python -m replay trace tests/fixtures/mixed_builds.jsonl --upstream .local/kubestasis-0ed8c47 --upstream .local/kubestasis
```

`trace` 根据每个工作树的 Git HEAD 匹配记录，路径顺序和目录名不影响结果。单一版本只需一个 `--upstream`。混合样例中，第一条记录距离 60 秒的低负载窗口还差 1 纳秒，保持 5 个副本。第二条恰满 60 秒，缩至 4 个副本。两条输入的计时条件不同，不能用它们推断版本改变了缩容规则。

### 在相同输入上比较控制器

下面的命令使用临时 Go overlay 和内存客户端，不访问集群。默认的 11 个场景保持不变。`--inspect-failure` 额外模拟第 12 个场景，在健康检查时让 Pod 列表查询返回错误。需要保留每轮原始记录时，加 `--save` 并为每次运行指定新的 JSONL 路径。

```bash
python -m replay capture-demo .local/kubestasis --inspect-failure
python -m replay capture-demo .local/kubestasis-0ed8c47 --inspect-failure
```

查看 `inspect-failure` 项。两个版本均从 4 个期望副本开始，指标源配置相同。

| 上游 | 查询指标次数 | 返回错误 | 回读 App 的期望副本 | 决策回放 |
| --- | ---: | --- | ---: | --- |
| [4864321](https://github.com/weirong-ui/kubestasis/blob/4864321faa001568fb607b4a07a940d76cabb0b0/internal/healer/engine.go#L143-L152) | 2 | 否 | 6 | `match` |
| [0ed8c47](https://github.com/weirong-ui/kubestasis/blob/0ed8c470b2013a7e2fbb77d7ac54b392ac709f0d/internal/controller/app_controller.go#L166-L172) | 0 | 是 | 4 | `skipped` |

新版在调用 `Decide` 前返回，因而没有决策可以复算。此处 `skipped` 保留了提前退出与“决策保持不动”的区别。回读值只描述内存客户端中的 App 对象。

## 验证 DecisionSink

需要 KubeStasis 提交 `b2e7b5a3287202a37406979e75352cd4a8a073d1`。本地已有这个干净工作树时，直接运行第二组命令。跨仓库发布要先让 KubeStasis 提交在远端可用，再推送依赖该版本的 Replay，CI 会按完整提交号检出。使用合并后产生的新提交编译时，按下一节重新核验版本。

若本地尚无此工作树，先确认上游仓库已包含该提交，再创建一个副本。

```bash
git -C .local/kubestasis worktree add --detach ../kubestasis-sink b2e7b5a3287202a37406979e75352cd4a8a073d1
```

在 Replay 的虚拟环境中执行。每次保存用新路径，以免覆盖之前的记录。

```bash
python -m replay capture-demo .local/kubestasis-sink --inspect-failure --save .local/sink.jsonl
python -m replay trace .local/sink.jsonl --upstream .local/kubestasis-sink
```

第一条命令只通过 overlay 增加测试文件，保留原始控制器源码和时钟。每个场景分别关闭、开启采集，比较调和结果、读请求数和指标调用数。测试程序从内存客户端单独记录写入与回读，按顺序和采集器输出对照。命令输出包含场景名和回读值，`--save` 只保留采集器原始 JSONL。历史两个版本仍用原来的临时决策钩子。

第二条命令重新读取原件。预期 `issues` 为空，前 10 行是 `match`，最后两行为 `skipped`。核对第 2、4 行的 `failed` 和 `sink.write_versions`，结合第一条命令中的 `persisted` 阅读[实验结果](../reports/decision-sink.md)。`issues` 为空只说明没发现记录矛盾，单次写入仍可能失败。采集器配置与关停汇总见上游工作树的 `docs/decision-sink.md`。

### 在临时 API Server 上核对一次写入

[可选集成测试](../tests/test_sink_api.py)需要上游采集器工作树、Go 和 Kubernetes 1.31 的 envtest 二进制。安装工具并下载组件可能需要联网。测试强制创建本地临时 API Server 和 etcd，忽略已有集群。若已安装组件，可用 `setup-envtest use -i 1.31.x -p path` 取得路径。

```bash
go install sigs.k8s.io/controller-runtime/tools/setup-envtest@release-0.19
export KUBEBUILDER_ASSETS="$(setup-envtest use 1.31.x -p path)"
export KUBESTASIS_SOURCE_SINK=.local/kubestasis-sink
python -m pytest -q tests/test_sink_api.py
```

Windows PowerShell 已安装上述工具和组件时可执行以下命令。

```powershell
$env:KUBEBUILDER_ASSETS = setup-envtest use -i 1.31.x -p path
$env:KUBESTASIS_SOURCE_SINK = ".local/kubestasis-sink"
.\.venv\Scripts\python.exe -m pytest -q tests/test_sink_api.py
```

请确认显示 `1 passed`。缺少任一环境变量时用例跳过。Windows 不支持 controller-runtime v0.19.0 使用的 SIGTERM，测试只在临时模块副本中将 envtest 对自己启动的子进程的关停操作改为 Kill，不改 Go 模块缓存和上游工作树。CI 在 Linux 使用原依赖。

## 隔离集群采集

[第三阶段试验](../reports/cluster-capture.md)使用 KubeStasis 的干净工作树 `e0fdaf387d75020d4279983c5f41a2a7c84a1e8d`。已有该目录时跳过下面的 worktree 命令。跨仓库发布时先公开上游提交，确保 Replay 的 CI 可以检出该版本。

```bash
git -C .local/kubestasis worktree add --detach ../kubestasis-capture e0fdaf387d75020d4279983c5f41a2a7c84a1e8d
```

需要 Python 环境、Git、Go、kubectl（含 Kustomize）、kind 0.32.0 和支持 `docker image save --platform` 的本机 Linux amd64 Docker 引擎。实测 Docker 29.9.2 和 kubectl 1.36.1。先执行 `python -m pip install -e ".[test]"`。若缺少工具或镜像，分别执行以下准备命令，下载依赖需要联网。将 Go 安装工具的目录加入 PATH。

```bash
go install sigs.k8s.io/kind@v0.32.0
docker pull kindest/node:v1.36.1
docker pull prom/prometheus:v2.54.1
```

在已激活虚拟环境的 PowerShell 中运行。每次换新的批次名。若 kind 已在 PATH，可跳过第一行。

```powershell
if (Test-Path .local/tools/kind.exe) { $env:PATH = "$(Resolve-Path .local/tools);$env:PATH" }
$run = "pilot-" + (Get-Date -Format "yyyyMMddHHmmss")
$source = ".local/kubestasis-capture"
$batch = ".local/cluster-phase3/$run"
python -m replay cluster-preflight $source --run $run --out "${batch}-preflight"
python -m replay cluster-capture $source --run $run --out $batch --apply
python -m replay cluster-check $batch --upstream $source
```

预检只检查本机工具、镜像和上游版本，渲染四份清单，不会创建 Kubernetes 对象。采集会再次预检，构建 manager、demoapp 和只读导出程序，使用随机名称和专用 kubeconfig 创建一次性 kind 集群。它在集群内依次预热、打流、停流、停止测试 Prometheus。详见[采集协议](../reports/cluster-capture-protocol.md)。仅允许固定的测试应用，manager 的访问范围覆盖这个临时集群。结束时删除该集群，保留本地 Docker 镜像。若进程被强杀，检查 `kind get clusters` 和该批次元数据，确认归属后再清理。

`cluster-check` 只读本地文件和源码，通过 Go 复算。首次运行需准备好 Go 模块。命令核对 `metadata.json` 中的文件摘要、manager 身份、关停日志、记录数、序号、决策和 API 版本。文件缺失、日志不全、步骤失败或状态冲突都会返回非零退出码。对比 `receipts` 与 `distinct_write_versions` 时注意，同一个版本可能对应多次成功回执。场景覆盖和完整性分开报告，不同批次的记录条数可以不同。

采集成功写入 `summary.json`。复核命令重新计算摘要，不依赖已有摘要。查看每行差异可执行 `python -m replay trace "$batch/decision.jsonl" --upstream $source`。保持原始目录私有，只把核对后的汇总加入版本管理。GitHub Actions 手动运行时可选 `cluster_pilot` 复跑完整试验，常规测试不会启动 kind。

### 增加上游版本

历史题包、`verify`、`sweep` 和 `trust-study --upstream` 继续使用原始基线。给采集器增加新提交时，先核对快照字段、投票顺序、决策接口和控制器写入路径，再更新[支持的提交](../src/replay/upstream.py)和[跨版本测试](../tests/test_upstream.py)，由 CI 检出对应提交。记录应填写实际编译的提交号。不要重写旧记录的 `build`。

## 检查写入顺序

使用三个构造样本对照正常写入、预写失败后停止、预写失败后继续写入。第一条只需本地 Python 环境，第二条使用前面准备的上游快照。

```bash
python -m replay trace tests/fixtures/write_sequence.jsonl
python -m replay trace tests/fixtures/write_sequence.jsonl --upstream .local/kubestasis
```

两次检查都应只在第 3 行看到 `spec_after_prewrite_failure`。加上上游快照后，三行的决策都匹配。第 2 行存在写入失败，写入顺序仍符合控制器的提前返回逻辑。逐字段说明见[数据契约](data-contract.md#读取-trace-的检查结果)。

## 运行控制器隔离试验

准备好上游快照后，按[试验记录](../reports/controller.md)执行 `capture-demo`。它以模拟接口分别触发预写、spec、计时字段与最终状态更新失败，再复算每条记录。不需要 Kubernetes 集群。

## 探索事件窗口

打开 [D07](http://127.0.0.1:8765/?case=D07) 调节时间窗口。935 秒与 950 秒首次采到副本下降。失败流第 22 行比它们分别早约 18 秒和 33 秒。±10 秒时没有命中，±30 秒时命中一个下降点，±40 秒时命中两个。点击任一圆点会定位同一行。题目和评分仍按 ±30 秒计算。

[D08](http://127.0.0.1:8765/?case=D08) 分开处理两次实验。逐轮展示检查条数、每个下降点之前和之后 60 秒内的失败，以及离下降点最近的一条失败。图形使用整道题的证据。模型实际收到的内容需看评测记录。

## 复算历史遥测

沿用上一步的固定快照，在 28 轮稳定窗口实验中检查 D07、D08 共用的事件邻近判断。该步骤只需 Python 与 Git。

```bash
python -m replay sweep .local/kubestasis --save .local/sweep.md
git diff --no-index reports/sweep.md .local/sweep.md
```

[逐轮明细](../reports/sweep.md)列出了失败原行和相对下降点的偏移。每轮以元数据记录的 UTC 起点对齐，排除采集前后的事件。对比的是副本采样时刻，无法推断实际执行缩容的时刻。空文件须有相符的零条登记。任一文件缺失、采样间隔或计数不符都会终止复算。

## 测试与诊断

```bash
python -m pytest -q
python -m ruff check src tests
python -m ruff format --check src tests
```

设置 `KUBESTASIS_SOURCE` 为基线路径后，pytest 会额外执行 Go 纳秒边界、重复投票与稳定窗口遥测集成测试。四个版本都提供时可运行跨版本与采集器集成测试，采集清单测试还需 kubectl。CI 的 Go 作业按完整提交号检出四个版本。本机 PowerShell 可执行以下命令。

```powershell
$env:KUBESTASIS_SOURCE = ".local/kubestasis"
$env:KUBESTASIS_SOURCE_0ED8C47 = ".local/kubestasis-0ed8c47"
$env:KUBESTASIS_SOURCE_SINK = ".local/kubestasis-sink"
$env:KUBESTASIS_SOURCE_CAPTURE = ".local/kubestasis-capture"
.\.venv\Scripts\python.exe -m pytest -q
```

| 现象 | 核对方式 |
| --- | --- |
| 题包哈希不符 | 对照 `git diff -- eval/dev`。题包按原字节冻结，包括换行。不要直接改写清单。 |
| SQLite 内容过期 | 执行 `python -m replay import`。整包在事务内更新，失败时保留原视图。 |
| 计数差不可用 | 检查同一 Pod 的样本数量、相邻时间、重置和允许的最大采样间隔。 |
| 本地模型不可用 | 查看 JSONL 的 status 与 turns。模型不可用时页面保留确定性结果，评分单独处理失败。 |
| 批次已存在 | 使用新的 `--out` 文件名，保留旧批次的可复核记录。 |

## 本地 API

| 请求 | 内容 |
| --- | --- |
| `POST /runs/import` | `{"package":"dev-v0.1"}`，仅允许随仓库提供的包，返回清单摘要、各题行数与时间范围 |
| `GET /cases/D01` | 仅含题干、任务类型与可见证据 |
| `POST /answers` | `{"case_id":"D01","method":"tools","max_input":16000,"max_output":1200}`，使用服务启动时绑定的模型 |
| `GET /answers/{id}/evidence` | 成功回答的题内引用展开，最近 100 个成功回答保存在进程内存 |
| `POST /evaluations` | 仅回环请求。提供 `batch_id` 和 `manifest`，读取 `.local/<batch_id>.jsonl`，校验清单摘要后启动独立评分进程 |

API 只为本机单用户设计。不要将服务代理到公网。原始数据、评分输入和模型运行记录应放在忽略目录 `.local/`。对外分享前重新核对文件内容。

## 浏览公开评测

默认启动 `python -m replay serve` 后，点导航栏的「模型评测」进入[逐题对照](http://127.0.0.1:8765/study)。每格的数字代表轮次，可以按题型和结果筛选。点开一格核对模型判断、固定 Go 输出、输入与输出用量、调用和引用数量。顶部统计始终对应整个批次。

带「回看模型原文与引用」的记录附有选取的单轮原文。载入时会核对回答摘要和首轮输入、重新分类引用。其他记录链接到该题的证据页。此页只读取仓库内指定的公开报告，未加载你的本地实验文件。配置本地模型或加载个人批次时，界面仅展示该模式的数据。

两份报告都在时，选中预测题或解释题后点击「查看同题同轮」，能保留题号、方法和轮次，切换字段约束设置。历史复盘只在主实验中运行。

## 回看本地评测

运行[评测命令](protocol.md#操作)得到本地批次后，可以直接打开历史回答。服务在启动时读取一次指定文件，复算请求和工具内容，不会重新请求模型。进程启动后新增的记录需要重启服务才能看到。只允许查看启动时指定的批次，不接收浏览器上传的路径。

```bash
python -m replay serve --attempts .local/study.jsonl --port 8767
```

打开 [D03 第一轮直接阅读](http://127.0.0.1:8767/?case=D03&attempt=1%2Fdirect#archive)。在「离线回看」里切换方法与轮次，点击有效引用可定位原始行。「筛选实际发送」仅展示后端已有响应的请求所含原始行。零命中查询单独展示。首轮预览说明输入计划，实际发送可能因工具调用和超时而不同。

「未发送」表示题包中存在对应证据但本次回答没有收到。「引用不存在」表示无法解析为本题证据。通过引用检查的回答仍需核对事实。中断的尝试可展开已保存的用量、调用与回复，这部分标为未完成轨迹核验，不提供证据可见性结论。页面含模型原文与确定性结果，请用[独立复核包](review.md)组织盲审。

## 试用记录

尚未安排外部试用。让试用者独立定位 D01 的两个边界和首末采样，再说明 D02 缺失的观测。记录用时、求助点和首次误解。修改后交给另一位试用者重复任务。真实反馈到位前不报告节省工时。

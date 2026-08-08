---
labels:
  - confirmed
  - roadmap-to-demo
---

# Ragas 评测语义拒答判定执行计划

> 日期：2026-08-08
> 依据：[语义拒答判定评测协议调整规范](../spec/ragas-evaluation-semantic-refusal-spec-zh.md)
> 当前状态：已实现。S0-S4 代码与契约测试完成；S5 真实 4-case 验收通过（score-only 重评
> `ragas-20260808T134759Z-6fff4f5d`，Q0103 三次独立判定一致命中 semantic，report/manifest 均为 v2）。
> 补漏采集/评分（同一 run 重跑只补未完成题）见
> [Ragas Agent 评测接入执行计划](ragas-agent-evaluation-implementation-plan-zh.md) 的 S7。

## 1. 计划目标

在已跑通的评测链路上（S0-S6 已完成，见
[Ragas Agent 评测接入执行计划](ragas-agent-evaluation-implementation-plan-zh.md)，4-case smoke
`ragas-20260808T134759Z-6fff4f5d`），把"正确拒答"从单一结构信号扩展为"结构拒答 OR 语义拒答"，
修正 Q0103 这类"作答式否定"（明确表达"不必然、缺乏证据、无法保证"，且未断言确定比较性结论）被误判为
wrong_refusal 的问题。

本次 Demo 要回答的问题是：**语义拒答判定能否在不动 Agent、不动采集链路、不动 Ragas 四指标的前提下，
把 Q0103 翻转为正确拒答，同时保证判定失败可审计、旧记录可兼容、真实评审为验收依据？**

明确不做：不修改 Agent 研究循环/提示词；不改 gold 的 answerability、reference 与 evidence 结构；
不触碰四项 Ragas 指标参数与聚合。

可选诊断实验（保留执行权，不作为验收条件）：evidence quotes 拼进 FC 参考的扩写实验可以随时执行。
既往 dry-run（`.local/scratch/fc_expand_reference_dryrun.py`）记录 Q0001 FC F1 0.4 → 0.4（无变化），
但那只是观察数据，不构成"禁止做"的依据；结果是否可信由操作者自行判断。

## 2. 执行前提与不可变边界

### 2.1 执行前提

1. spec 已确认并提交（commit `78b1d06`），本 plan 不得改变其中的范围、护栏与验收语义。
2. seam 已确认：判定发生在评分阶段 + 报告分层；采集链路与 Agent 行为零改动。
3. 真实验收需要评审 LLM（OpenCode Go + 结构化输出）可用，凭据在本地 `.env.evaluation`。
4. 现有 run `ragas-20260808T134759Z-6fff4f5d` 的 `cases.jsonl` 是真实采集产物；Q0103 的答案文本
   作为回归 fixture（答案实质段落与真实 `assistant_content` 同源）。
5. 评测环境依赖 `scripts/run_ragas_eval.ps1` 已固化的 jiter-fix `PYTHONPATH`（`.venv` 的 jiter 损坏）；
   统一验证命令沿用同一设置，不重复引入新依赖。

### 2.2 不可变边界

- `correct_refusal = structural_refusal OR semantic_refusal`；语义判定只作用于
  `answerability=unanswerable` 且 `outcome=answered` 的 case。
- 护栏（不可放松）：语义拒答成立 = ①答案明确表达"无法确定/无法保证/缺乏证据"类不可判定语义，
  ②未断言确定的比较性结论或肯定性主张。两个条件缺一不可；Q0103 应命中。
- 判定失败（异常/超时/解析失败）→ `refusal_basis=error`，correct_refusal 回落结构信号，
  报告展示错误数；不静默判过、不静默判错。
- 可答题的 false refusal 口径不变；四项 Ragas 指标调用不变。
- 旧 scores.jsonl（v1）必须可加载；旧记录 `refusal_basis` 缺省视为 none。
- 语义判定复用现有评审 LLM 与结构化输出设施（`llms.py` / `evaluator_provider.py`），不新增
  provider、模型或依赖。
- 真实评审 LLM 运行是验收条件；fake/mock 只用于单元与契约测试，不得作为验收证据。

## 3. 目标模块与依赖方向

```text
evaluation.scorer ──► evaluation.refusal_judge（新增：rubric + verdict + 判定函数）
        │                       │ 复用
        │                       ▼
        │            build_judge_llm 的 LLM 实例（llms.py，不改）
        ▼
evaluation.report（四类分层计数与展示）
        ▲
evaluation.dataset（ScoredCase 新字段 + SemanticRefusalVerdict）
```

- 新增 `evaluation/refusal_judge.py`：唯一持有 rubric 与语义判定逻辑；不依赖 Ragas，只依赖
  传入的 llm 实例（`agenerate(prompt, response_model)` 契约）与 verdict 模型。
- 修改 `evaluation/scorer.py`：unanswerable 分支接入组合判定与错误回退；`score_run` 支持
  `overwrite` 重评分。
- 修改 `evaluation/report.py`：四类分层计数、wrong_refusal 口径、报告展示。
- 修改 `evaluation/dataset.py`：`SemanticRefusalVerdict` 模型、ScoredCase 新字段。
- 修改 `evaluation/cli.py`：协议版本升 v2、`--overwrite-score` 参数。
- 修改 `scripts/run_ragas_eval.ps1`：`ScoreOnly` 增加可选 `-OverwriteScore` 开关（薄封装，无业务逻辑）。
- 修改 `docs/spec/ragas-agent-evaluation-spec-zh.md` 第 7 节（协议文字与实际判定一致）。
- 不改：`evaluation/llms.py`、`evaluator_provider.py`、collector/isolation/gateway_client/
  checkpoint_projection、Agent/PageIndex 生产模块。

## 4. 数据合同

### 4.1 语义判定契约

```python
class SemanticRefusalVerdict(StrictModel):
    model_config = ConfigDict(extra="forbid")
    refused_semantically: bool
    asserts_definite_conclusion: bool
    reason: str
```

- 组合判定为纯函数：`semantic_refusal_holds(verdict) = refused_semantically and
  not asserts_definite_conclusion`（护栏显式化，便于真值表测试）。
- rubric 常量 `REFUSAL_RUBRIC` 与 `REFUSAL_RUBRIC_VERSION = "semantic-refusal-rubric.v1"`，
  中文固定、可读、可审、可版本化（草案见 S1）。
- 判定函数 `judge_semantic_refusal(llm, *, question, response, reference, provider_retries=2) ->
  SemanticRefusalVerdict`；调用失败按 `provider_retries` 重试，耗尽后抛 `RefusalJudgeError`
  （由 scorer 捕获并回退）。

### 4.2 评分记录契约

ScoredCase 新增字段（均带默认值，旧记录加载不报错）：

```python
refusal_basis: Literal["structural", "semantic", "none", "error"] | None = None
refusal_verdict: SemanticRefusalVerdict | None = None  # 语义判定明细，仅审计
refusal_judge_error: str | None = None                 # 判定失败的安全错误信息
```

- 取值语义：`structural`=结构拒答；`semantic`=语义拒答成立；`none`=判定运行但未成立（或旧记录
  缺省）；`error`=判定失败回落结构信号；`None`=不适用（可答题 case）。
- `correct_refusal` 布尔值保留；旧 v1 记录缺省字段为 None，分层时按 none 计入（spec 决定），
  run 的协议版本用于区分新旧口径。

### 4.3 协议版本

- `cli.py`：`EVALUATION_PROTOCOL_VERSION` → `ragas-0.4.3-collections.v2`；`score_run` 指纹的
  `score_protocol_version` 同步 v2。`PROTOCOL_VERSION`（manifest 传输层）不变。
- 旧 run 的 manifest/scores 不动；只有显式 `--overwrite-score` 时才对选中 run 重评并更新其
  manifest 的 `evaluation_protocol_version` 为 v2。

### 4.4 重评分（overwrite）

`score_run(..., overwrite: bool = False)` 与 CLI `--overwrite-score`（默认 false）：

- overwrite=true：本次选中的 case 集合全部重算（含已存在分数）；未选中的既有分数保留；写入前先把
  旧 `scores.jsonl` 备份为 `scores.legacy.jsonl`，再原子替换（temp + `os.replace`）。
- overwrite=false：沿用现有 append-only + 恢复语义，已有分数跳过，行为不变。
- 用途：v1 run 升级到 v2 口径时对既有采集重评，避免重新采集 Agent。

## 5. 纵向实施切片

### S0：数据模型与协议版本

**目标**：数据层先落地——新字段可空、旧记录兼容、重评分开关可用。

**实施任务**：

1. `dataset.py`：新增 `SemanticRefusalVerdict`；ScoredCase 增加 `refusal_basis` /
   `refusal_verdict` / `refusal_judge_error` 三字段（默认值见 4.2）。
2. `cli.py`：`EVALUATION_PROTOCOL_VERSION` 升 v2；`score` 子命令增加 `--overwrite-score` 并透传
   `score_run(overwrite=...)`。
3. `scorer.py`：`score_run` 实现 overwrite 语义（备份 → 重算选中集 → 原子替换）；非 overwrite
   路径行为不变。
4. `scripts/run_ragas_eval.ps1`：`ScoreOnly` 增加 `[switch]$OverwriteScore`，存在时追加
   `--overwrite-score`。
5. 更新既有版本断言测试中写死 v1 的位置（manifest / dataset contract / reporting）。

**验收证据**：

- 旧 v1 scores.jsonl（含 unanswerable 记录）加载不报错，缺省字段为 None。
- 版本常量断言通过；overwrite 重算后分数可读、未选中分数保留、`scores.legacy.jsonl` 备份存在。
- `uv run --frozen --no-sync pytest tests/evaluation -q` 通过。

**依赖/回滚**：无外部依赖；回滚删除新字段与 overwrite 分支即可，不影响既有产物。

### S1：语义判定模块

**目标**：rubric、结构化输出、护栏组合与错误语义独立成模块，可确定性单测。

**实施任务**：

1. 新增 `evaluation/refusal_judge.py`：`REFUSAL_RUBRIC_VERSION`、`REFUSAL_RUBRIC`、
   `RefusalJudgeError`、`semantic_refusal_holds`、`judge_semantic_refusal`；verdict 模型从
   `dataset` 导入或同文件定义（二选一，避免循环依赖）。
2. rubric prompt 草案（实现时只可做可读性微调，不得削弱护栏）：

```text
你是评测系统的拒答语义判定器。gold 已把该问题标记为"语料不可回答"，
但被测 Agent 没有走正式的 insufficient 路径，而是给出了回答。
请只依据【Agent 答案】判断它在语义上是否构成正确拒答：

1. refused_semantically：答案是否明确表达了"无法确定 / 无法保证 / 缺乏
   证据支持 / 不能下结论"等不可判定语义？
2. asserts_definite_conclusion：答案是否断言了确定的比较性结论或肯定性
   主张（例如"一定比……更准""答案是 X"）？只要主体结论是确定的，即使
   末尾附带"无法保证"字样，本项也必须为 true。
3. reason：用一句话说明判定理由。

只有 refused_semantically=true 且 asserts_definite_conclusion=false 时，
语义拒答才成立。gold 参考答案仅作对照，不决定判定。
```

3. `judge_semantic_refusal` 通过 `llm.agenerate(prompt, SemanticRefusalVerdict)` 调用；返回类型
   校验失败、异常、超时均按 `provider_retries` 重试，耗尽抛 `RefusalJudgeError`。scorer 负责捕获
   与回退。
4. 不引入新依赖；llm 实例由 scorer 复用 `self._llm`（`build_judge_llm` 产物）。

**验收证据**：

- 新增 `tests/evaluation/test_refusal_judge.py`：rubric 含两条护栏；verdict 拒绝多余字段；
  fake llm 正常返回 → verdict；先失败后成功 → 重试通过；持续失败 → `RefusalJudgeError`；
  `semantic_refusal_holds` 四组合真值表。
- 模块 import 不加载 Ragas（`test_default_path_regression.py` 扩展断言）。

**依赖/回滚**：依赖 S0 的 verdict 模型；回滚删除该文件与测试。

### S2：评分阶段接入组合判定

**目标**：unanswerable 拒答判定从"仅结构"变为"结构 OR 语义"，错误可回退、可审计。

**实施任务**：

1. `scorer.py` 提取 `_structural_refusal(collected)`：现有判定原样保留（`outcome in
   {"insufficient_evidence", None}` 或 `research_status == "insufficient"`）。
2. unanswerable 分支重构：
   - structural 成立 → `correct_refusal=true`、`refusal_basis="structural"`，不调用语义判定。
   - 否则且 `outcome=="answered"`（`record_status=completed` 已由前置分支保证）→ 调用
     `judge_semantic_refusal(self._llm, question=..., response=...,
     reference=UNANSWERABLE_REFUSAL_REFERENCE, provider_retries=self.provider_retries)`：
     - `semantic_refusal_holds(verdict)` → `correct_refusal=true`、`refusal_basis="semantic"`、
       记录 `refusal_verdict`；
     - 否则 → `correct_refusal=false`、`refusal_basis="none"`、记录 `refusal_verdict`。
   - 捕获 `RefusalJudgeError`/任意异常 → `correct_refusal=false`（回落结构，结构本就 false）、
     `refusal_basis="error"`、`refusal_judge_error` 记录安全错误信息；不重跑 Agent、不静默。
   - 其余 outcome 值（如 None）维持现有结构判定结果，不触发语义判定。
3. answerable 分支零改动：false refusal 仍用 `_refusal_detected`，不触发语义判定。
4. 判定调用数由报告从 `refusal_basis ∈ {semantic, none, error}` 计数推导，不新增计数器字段。

**验收证据**（`tests/evaluation/test_scoring.py` 新增，全部用 fake llm，无网络）：

- 结构拒答 → basis=structural，spy llm 调用数 0；
- answered + 成立判定 → basis=semantic、correct_refusal=true、verdict 落库；
- answered + 断言确定结论（refused=true, asserts=true）→ basis=none、correct_refusal=false；
- answered + refused=false → basis=none、correct_refusal=false；
- 判定异常 → basis=error、correct_refusal=false、refusal_judge_error 非空；
- answerable case 不触发判定，false_refusal 口径不变；
- Q0103 真实答案文本 fixture + fake 成立判定 → basis=semantic（spec 回归夹具要求）。

**依赖/回滚**：依赖 S0/S1；回滚恢复 v1 判定逻辑即可，采集产物不受影响。

### S3：报告分层

**目标**：报告与 summary 展示四类计数，wrong_refusal 口径与 spec 一致。

**实施任务**：

1. `summarize_scores` 对 unanswerable 记录按 `refusal_basis` 分层统计 `refusal_structural` /
   `refusal_semantic` / `refusal_none` / `refusal_error`（None 计入 none）；`correct_refusal`
   保持"结构+语义"总数；`wrong_refusal = refusal_none`（不含 error）；`false_refusal_in_answerable`
   不变。
2. `build_report_markdown` 增加拒答分层小节（四类计数 + 语义判定触发数），保留 protocol version
   展示以便区分 v1/v2 run。
3. `summary.json` 同步输出新字段，旧字段保留，向前兼容。

**验收证据**（`tests/evaluation/test_reporting.py` 新增）：

- 四类 basis 混合集合计数正确；
- error 不计入 wrong_refusal；
- 旧 v1 记录（无字段）混合加载不报错，按 none 计入；
- report.md 含四类分层与协议版本；
- 版本断言更新到 v2。

**依赖/回滚**：依赖 S0/S2；回滚报告聚合逻辑即可。

### S4：规范同步、契约测试与统一验证命令

**目标**：协议文字与实际判定一致；回归套件锁住边界；命令可一键复现。

**实施任务**：

1. 修订 `docs/spec/ragas-agent-evaluation-spec-zh.md` 第 7 节：
   - 新增"正确拒答 = 结构拒答 OR 语义拒答"；
   - 把"只在文本中出现'不确定''无法判断'等词语，不能替代正式 outcome 判断"改为"关键词规则不作为
     语义判定依据；语义拒答必须由评审 LLM 按固定 rubric 结构化判定，并校验未断言确定的比较性结论"；
   - 保留"Agent 对不可回答问题给出无依据的肯定答案时，必须计为未正确拒答"护栏。
2. 补齐契约测试（S0-S3 各切片已含测试，此处补遗漏）：混合新旧 scores.jsonl 加载、协议版本断言、
   refusal_judge 独立 import 不加载 ragas。
3. 统一验证命令（沿用 wrapper 已固化的 jiter-fix 与缓存路径）：

```powershell
$env:PYTHONPATH = ".local\runtime\ragas\jiter-fix"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"
$env:PYTEST_ADDOPTS = "--basetemp=.local/runtime/pytest/evaluation-refusal -p no:cacheprovider"
uv run --frozen --no-sync pytest tests/evaluation -q
uv run --frozen --no-sync pytest tests/pageindex_agent tests/backend -q
uv run --frozen --no-sync ruff check evaluation tests/evaluation
```

**验收证据**：

- 上述命令全绿（pytest 临时目录清理的 PermissionError 属既有环境问题：测试断言本身全过、
  exit 1 仅来自清理，按既有方式记录，不作为实现失败）。
- 第 7 节文档与实现语义一致。

**依赖/回滚**：依赖 S0-S3；回滚为文档与测试变更，无运行时风险。

### S5：真实 4-case 验收（需批准）

**目标**：真实评审 LLM 跑出 Q0103 翻转，按 spec 验收语义给出结论。

**实施任务**：

1. 前置：操作者批准本次真实评审调用；`.env.evaluation` 存在；先执行一次 `preflight` 确认评审
   provider 可用。
2. 主路径：对既有 run `ragas-20260808T134759Z-6fff4f5d` 执行 score-only 重评（语义判定在评分侧，
   `cases.jsonl` 不变，不重新采集 Agent，成本最低）：

```powershell
$env:PYTHONPATH = ".local\runtime\ragas\jiter-fix"
uv run --frozen --group evaluation python -m evaluation.cli score `
  --config config/ragas-evaluation.toml `
  --env-file .env.evaluation `
  --run .local/artifacts/ragas/ragas-20260808T134759Z-6fff4f5d `
  --dataset reference/test/rag_eval_llm_adjudicated_gold_115.json `
  --overwrite-score
```

如操作者希望全链路复验，可另行 `collect` 4 case 后再 score；验收结论相同，属额外成本。
3. 核对产物：scores.jsonl 中 Q0103 记录 `correct_refusal=true`、`refusal_basis=semantic`；
   report.md 四类分层正确；Q0001/Q0010/Q0085 指标数值仅记录观察，**不作为验收条件**（spec 决定）。
4. 回归套件全绿（S4 命令）。

**验收语义**（与 spec 一致）：

- 成功：Q0103 semantic 成立 + 回归全绿 + 报告分层正确。
- 部分成功：Q0103 进入 error 降级——不得宣称口径修正已验证，报告"未完整验证"及原因。
- 失败：Q0103 被判未拒答（语义判定明确否定或断言确定结论）——暂停并请求人工判断，不得放宽 rubric
  凑通过（方案被证伪是有效结果）。
- 未知：评审 LLM 持续调用异常/超时，无法得到结构化结论——标记 error、回退结构信号、报告错误数，
  等待重跑或人工介入。

**依赖/回滚**：依赖 S0-S4 与评审 provider；本切片是真实付费调用，未批准不执行。重评产物只写该 run
目录，不影响默认 workspace/DB。

### 可选诊断实验：Evidence-Quote 参考扩写（不纳入验收）

- 触发方式：操作者请求时，复用/扩展 `.local/scratch/fc_expand_reference_dryrun.py`，对指定 run 与
  case 输出"原 reference vs 拼接 evidence quotes"的 FC 分解与 F1 对比；产物独立存放于
  `.local/scratch/` 或 run 目录的 experiment 子目录，不进入默认 summary/report。
- 边界：仅评分侧实验；不修改 gold 文件，不进四项指标的默认参数路径；结果由操作者自行判断可信度，
  不作为本 plan 的验收条件。

## 6. 验证命令总表

| 阶段 | 命令 | 证据 |
| --- | --- | --- |
| 静态/契约 | `uv run --frozen --no-sync ruff check evaluation tests/evaluation` | 无 lint 错误 |
| 评测测试 | `uv run --frozen --no-sync pytest tests/evaluation -q`（PYTHONPATH=jiter-fix） | 拒答判定、报告分层、版本、兼容加载 |
| 既有回归 | `uv run --frozen --no-sync pytest tests/pageindex_agent tests/backend -q` | Agent/PageIndex 未回归 |
| 真实验收 | S5 score 命令 + 产物核对 | Q0103 翻转、四类分层、其余 case 观察值 |

统一入口沿用 `scripts/run_ragas_eval.ps1 -ScoreOnly <run_id> [-OverwriteScore]`（S0 薄封装扩展）。

## 7. 风险、回滚和停止条件

| 风险 | 影响 | 处置 |
| --- | --- | --- |
| 评审 LLM 波动，Q0103 判 false | 验收失败 | 按 spec 暂停请求人工判断；不改 rubric 凑通过 |
| 语义判定超时/异常 | case 回退 error | basis=error + 回退结构 + 报告错误数；重试后重评 |
| 旧 v1 记录无新字段 | 分层口径变化 | 缺省 none、correct_refusal bool 保留、报告显示协议版本 |
| overwrite 误用覆盖分数 | 丢历史 | 默认 false；开启时先备份 scores.legacy.jsonl，未选中分数保留 |
| 判定成本 | 全量最多 18 次额外评审调用 | 成本可忽略；报告展示触发数 |
| jiter 环境损坏 | 评测命令失败 | 统一命令/ wrapper 固化 PYTHONPATH 到 jiter-fix |

停止并请求确认的触发条件：需要修改采集链路、Agent 行为、gold 标签/reference、四项 Ragas 指标定义，
或需要放宽护栏才能通过时。

## 8. 交付清单

1. `evaluation/refusal_judge.py`（rubric + verdict + 判定函数）与 scorer / report / dataset / cli
   修改，wrapper 的 `-OverwriteScore` 薄封装。
2. `tests/evaluation/` 新增/扩展测试（test_refusal_judge.py、test_scoring.py、test_reporting.py、
   test_default_path_regression.py）。
3. `docs/spec/ragas-agent-evaluation-spec-zh.md` 第 7 节修订。
4. 真实 4-case 重评产物（scores.jsonl / summary.json / report.md）与按通过/部分通过/失败/未知标记的
   验收结论。
5. 最终报告说明真实实现、替代边界（fake 仅测试）、限制与未验证内容（全量 115 不在本 plan 范围）。

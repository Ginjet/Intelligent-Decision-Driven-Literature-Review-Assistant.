---
labels:
  - ready-for-implementation
---

# 大 Agent 自主 Ledger、证据链与终态闭环实施计划

> 日期：2026-08-07
>
> 依据：[大 Agent 自主 Ledger、证据链与终态闭环 Spec](../spec/agent-ledger-terminal-flow-spec-zh.md)
>
> 方法：按 `roadmap-to-demo` 准则，以可运行、可验证的纵向切片推进

## 1. 计划目标

本计划把当前“大 Agent 必须先维护整张 Ledger、终态重复提交 dispositions、系统用关键词猜测文档事实、最终错误被应用层泛化”的实现，收敛为以下单一业务协议：

1. 上下文解析器只解析问题、指代、活动文档和歧义。
2. 大 Agent 自主选择直接回答、请求澄清或创建 Ledger。
3. Ledger 是系统托管、模型增量操作的 turn-local 任务表；没有 Ledger 时不阻止合法直接回答。
4. 新 PageIndex 研究只能服务于开放的 `evidence_task`，但是否创建该任务、何时停止研究和证据是否充分仍由大 Agent 判断。
5. 系统只执行可确定校验：状态转换、身份、版本、scope/revision、Observation 资格、任务关联和 citation 生成。
6. 最终答案只提交来源明确的 answer blocks 和 limitations；Ledger 是研究状态的唯一事实来源。
7. 三次 `submit_answer` 被拒后结束当前 Attempt，并把三次提交中的全部结构化错误贯通到 SQLite、API 和 UI。

最终要真实证明三条主路径：

- 无 Ledger 的 `model_judgment/history_recall/history_evidence` 直接回答；
- 只有 `response_requirement`、不调用 PageIndex 的 Ledger 回答；
- 有 `evidence_task`、真实经过 PageIndex Observation 和 citation 的研究回答。

## 2. 冻结边界

### 2.1 模型与系统职责

| 能力 | 大 Agent 负责 | 系统负责 |
| --- | --- | --- |
| 意图与研究判断 | 是否直接回答、是否建 Ledger、是否检索、是否继续、证据是否充分 | 不做关键词分类，不增加第二个判断模型 |
| Ledger 语义 | 创建任务内容、选择终态、填写 `resolution/reason` | ID、版本、时间、审计、字段不可变性、状态转换 |
| 用户约束 | 判断 `response_requirement` 是 `satisfied` 还是 `unsatisfied` | 只校验状态和必填字段，不检查自然语言答案是否真的满足 |
| 研究结论 | 判断 `supported/conflicted/insufficient/blocked` | 校验证据存在、可引用、已关联、在 scope/revision 内 |
| 最终答案 | 选择 block source、写答案和 limitations | 校验来源字段组合并生成 citation |
| 错误修复 | 根据结构化错误继续研究、更新 Ledger 或重提答案 | 最多记录三次终态提交及其全部错误 |

### 2.2 PageIndex 边界

- 不修改 `index_tree/` 的公共 HTTP API、Ref、revision、搜索、树导航、证据读取或页面渲染。
- `evidence_task_ids` 是 Agent 元数据，只存在于 `pageindex_agent` 工具合同和状态中，不进入 PageIndex HTTP body。
- PageIndex 继续只提供 identity、navigation 和 evidence；不接收 Ledger，不判断充分性，不生成答案。
- 搜索命中、节点摘要、Handle、locator 和 ResultSet 继续只能导航，不能直接形成 citation。

### 2.3 不新增的能力

- 不增加 Planner、意图分类器、第二审查模型、子 Agent 或模型投票。
- 不建设通用任务数据库、跨 Turn Ledger、事件溯源平台或 Ledger 分页。
- 不保证模型永不把文档事实错误标成 `model_judgment`；通过来源透明和 citation 兜底让阅读者判断。
- 不为旧 checkpoint 实现跨协议数据迁移；采用明确失效策略。
- 不重做前端视觉体系，只扩展现有失败块以展示结构化终态错误。

## 3. 当前实现基线与处理决定

| 区域 | 可复用基线 | 当前缺口 | 处理 |
| --- | --- | --- | --- |
| 大 Agent 循环 | `_run_function_loop()` 已使用原生 function call、Provider replay 和稳定 checkpoint hooks | 同文件仍保留生产不可达的 legacy LangGraph/Decision 循环 | 保留原生循环，删除 legacy 路径和专用合同 |
| 上下文解析 | `ResolvedTurnContext` 已只表达 dialogue act、问题、活动文档和歧义 | Prompt 仍暗含强制研究流程 | 保留解析器，仅回归验证边界 |
| Ledger | `ControlState` 已集中持有 Ledger、历史和终态计数 | 模型生成 ID/版本/审计并反复重传整表；字段重复 | 重写为系统托管的 `create/add/update` 增量表 |
| Observation | `ObservationRegistry` 是工具、citation 和 checkpoint 的实际接线对象 | 同文件另有未接入主流程的 `EvidenceLedger` | 复用 `ObservationRegistry`，删除未接线的重复实现 |
| 研究工具 | PageIndex search/inspect/read/view/visual 路径已可用 | 只有部分 schema 接收 `research_item_ids`，且未统一验证开放任务 | 全部改为必填 `evidence_task_ids`，执行前统一准入 |
| 引用 | `RefRegistry`、`CitationRegistry`、历史 citation 投影已存在 | disposition 与 answer 重复引用；未严格检查任务关联 | 复用注册表，增加 EvidenceLink 校验，删除重复终态副本 |
| 最终答案 | 持久层已经使用四种 `AnswerBlockRecord.source` | 模型侧仍使用 `claim_type`，并有关键词拦截 | 模型侧也统一为四种 `source`，彻底删除关键词规则 |
| 聚合结果 | 已有 `complete/partial/insufficient` | 依赖模型重复上报；insufficient 被固定英文文案覆盖 | 只从冻结 Ledger 推导，始终保留模型答案 |
| 终态修复 | 已有三次提交边界和 Pydantic 错误辅助函数 | 每轮只保留部分原因；第三次抛一个 code；应用层再次泛化 | 改为逐次、逐字段错误集合并端到端持久化 |
| checkpoint | 已能保存真实 `ResearchContext`、Attempt 和协议指纹 | 快照字段绑定旧 Ledger；旧协议恢复会产生歧义 | 升级 schema/protocol，明确拒绝旧 checkpoint |
| Gateway/UI | Turn、Attempt、answer blocks、citation 和失败块已存在 | failure 只有单一 code/message | 增加有界 `terminalAttempts`，现有失败块内展开显示 |
| 验证 | 已有统一 PowerShell 验证、浏览器 smoke 和 live recovery | 缺少三条新协议真实模型 smoke | 扩展现有脚本，不另建验证框架 |

## 4. 目标执行结构

```mermaid
flowchart TD
    U[用户问题] --> C[上下文解析]
    C --> M[大 Agent 原生 function loop]
    M --> Q[request_clarification]
    M --> D[无 Ledger submit_answer]
    M --> L[manage_research_ledger]
    L --> R{是否有开放 evidence_task}
    R -->|否| X[关闭 response_requirement]
    R -->|是| P[PageIndex 研究工具]
    P --> N[导航结果]
    P --> O[可引用 Observation]
    O --> E[EvidenceLink]
    E --> L
    X --> S[Ledger 全终态 submit_answer]
    L --> S
    D --> V[确定性终态校验]
    S --> V
    V -->|通过| A[系统生成 citation 与聚合结果]
    V -->|第 1/2 次失败| M
    V -->|第 3 次失败| F[Attempt error + 三次结构化错误]
```

依赖方向保持为：

```mermaid
flowchart LR
    UI[Gateway / UI] --> APP[Application]
    APP --> RUNNER[ResearchTurnRunner]
    RUNNER --> STATE[Ledger / Observation / EvidenceLink]
    RUNNER --> TOOLS[ResearchTools]
    TOOLS --> PORT[PageIndexResearchView port]
    PORT --> HTTP[PageIndex HTTP adapter]
    HTTP --> BACKEND[index_tree backend]
```

`index_tree` 不反向依赖任何 Agent Ledger、Attempt 或答案类型。

## 5. 目标代码合同

### 5.1 系统托管 Ledger

Ledger 仍是 `ResearchContext.control` 中的 turn-local 状态，不新增独立 SQL 任务表。SQLite 通过现有 checkpoint 保存其快照；公开 Trace 保存有界状态事件。

权威快照建议保持一个简单模型，而不是为每种状态建立大量子类：

```python
class LedgerItem(StrictModel):
    item_id: str
    kind: Literal["response_requirement", "evidence_task"]
    requirement: str | None
    question: str | None
    status: LedgerStatus
    resolution: str
    reason: str
    evidence_ids: list[str]
    history_citation_refs: list[HistoricalCitationReference]
    created_at: str
    updated_at: str


class ResearchLedger(StrictModel):
    ledger_id: str
    version: int
    items: list[LedgerItem]
    audit_events: list[LedgerAuditEvent]
    created_at: str
    updated_at: str
```

字段规则：

- `response_requirement` 只有非空 `requirement`，`question` 为 `None`。
- `evidence_task` 只有非空 `question`，`requirement` 为 `None`。
- 新项目固定为 `open`，`resolution/reason/evidence_ids/history_citation_refs` 初始为空。
- 项目 `kind` 和原始 `requirement/question` 永久不可变。
- 项目只允许从 `open` 进入一个合法终态；不提供 `open -> open` 内容更新，也不允许终态之间互换。
- 终态项目不可重新打开或改成另一终态；完全相同的重放可以返回当前权威状态，不产生新版本。
- 错误拆分或不再需要的项目使用 `cancelled + resolution + reason`；替代内容通过 `add` 创建新项目。

系统生成：

- 单 Turn Ledger ID：`ledger_001`；
- 回答约束 ID：`rr_001`、`rr_002`；
- 证据任务 ID：`et_001`、`et_002`；
- 审计事件 ID、Ledger version、`created_at/updated_at`。

计数器必须进入 checkpoint，恢复后不能重用 ID。

### 5.2 Ledger 状态转换

固定状态只控制流程，自由文本承载语义：

| kind | 非终态 | 成功终态 | 非成功终态 |
| --- | --- | --- | --- |
| `response_requirement` | `open` | `satisfied` | `unsatisfied`、`cancelled` |
| `evidence_task` | `open` | `supported`、`conflicted` | `insufficient`、`blocked`、`cancelled` |

确定性校验：

- 所有终态要求非空 `resolution`。
- `unsatisfied/insufficient/blocked/cancelled` 额外要求非空 `reason`。
- `response_requirement` 不接受 current/history evidence 引用；它的满足情况完全由大 Agent 声明。
- `supported/conflicted` 要求至少一项当前 Observation 或当前 scope 内历史 citation。
- 当前 Observation 必须真实存在、可引用、revision 有效，并通过 EvidenceLink 属于当前 item。
- `insufficient/blocked` 不要求先耗尽预算或发生工具错误；删除当前“必须到硬边界才能关闭”的限制。
- 系统不判断 `resolution` 是否语义正确，也不判断 evidence 是否真的支持结论。

### 5.3 Ledger 工具

复用单一 `manage_research_ledger` 工具，避免增加三个近似工具。严格 schema 使用统一必填字段和空数组，规避 Provider 对条件 schema 支持不一致：

```json
{
  "action": "create | add | update",
  "objective": "公开的简短动作目的",
  "new_items": [
    {"kind": "response_requirement | evidence_task", "text": "原始任务含义"}
  ],
  "updates": [
    {
      "item_id": "et_001",
      "status": "supported",
      "resolution": "检索结论",
      "reason": "",
      "evidence_ids": ["obs_001"],
      "history_citation_refs": []
    }
  ]
}
```

操作规则：

- `create`：当前无 Ledger，`new_items` 非空，`updates` 为空。
- `add`：当前有 Ledger，`new_items` 非空，`updates` 为空。
- `update`：当前有 Ledger，`updates` 非空，`new_items` 为空。
- 一次调用按事务语义全成或全败，成功后 version 只加 1。
- 输入不接受 `ledger_id/item_id/version/timestamp/audit_event`。
- 工具结果返回本次生成的 ID、最新 version 和完整权威 Ledger。
- 每次模型决策的 `research_state.ledger` 也包含完整权威 Ledger，因此不增加单独 `get` 操作。

### 5.4 研究工具准入和任务关联

以下 Agent 工具 schema 统一增加必填、至少一项的 `evidence_task_ids`：

- `search`
- `continue_result`
- `inspect`
- `read_text`
- `locate_page`
- `view_page`
- `view_asset`
- `record_visual_findings`

统一准入发生在预算预留和 PageIndex 调用之前：

1. Ledger 已存在；
2. 每个 ID 存在；
3. 每个项目 kind 为 `evidence_task`；
4. 每个项目 status 为 `open`；
5. ID 无重复且数量在上限内。

失败返回可修复工具错误：

- 无 Ledger 或空任务列表：`evidence_task_required`；
- ID 不存在：`evidence_task_unknown`；
- 类型错误或项目已终态：`evidence_task_not_open`。

系统保存两种不同关系：

```python
ResearchActionLink(call_id, tool_name, evidence_task_id)
EvidenceLink(observation_id, evidence_task_id, source_call_id)
```

- `ResearchActionLink` 记录所有研究调用的目的关联，即使只得到导航或失败。
- `EvidenceLink` 只在工具产生合法 Observation 时建立。
- 同一 Observation 可链接多个开放 evidence task。
- 两种关系进入 checkpoint 和内部 trace；只有必要的有界摘要进入模型上下文。
- Agent 元数据在调用 `PageIndexResearchView` 前剥离，适配器继续构造原有 PageIndex 请求体。

### 5.5 Observation 与 citation

保留当前实际接线的 `ObservationRegistry`、`Observation`、`RefRegistry` 和 `CitationRegistry`：

- 文本证据来源继续为 `markdown_lines/pdf_page`；
- `rendered_page/asset` 仍只是视觉输入，必须经过 `record_visual_findings` 生成 `visual_finding` 才可引用；
- Observation 建立后不可原地改写；
- navigation/Handle/ResultSet 不能作为 `evidence_ids`；
- LLM 永远只提交 Observation ID 或历史 citation 身份；citation ID 和 snapshot 由系统生成。

删除 `state.py` 中未被主流程使用的 `ObservationRecord/EvidenceLinked/EvidenceLedger/ResearchProgressDelta`，并把其唯一测试价值迁移到实际 `ObservationRegistry + EvidenceLink` 测试。这样避免继续维护两套名字相近但行为不同的证据账本。

### 5.6 最终答案

模型侧和持久化侧统一使用相同来源词汇：

```python
class AnswerBlock(StrictModel):
    text: str
    source: Literal[
        "current_evidence",
        "history_evidence",
        "history_recall",
        "model_judgment",
    ]
    evidence_ids: list[str]
    history_citation_refs: list[HistoricalCitationReference]
    history_message_ids: list[str]


class SubmitAnswerArguments(StrictModel):
    answer_blocks: list[AnswerBlock]
    limitations: list[str]
```

来源组合：

| source | 必须提供 | 必须为空 |
| --- | --- | --- |
| `current_evidence` | `evidence_ids` | history refs/message IDs |
| `history_evidence` | `history_citation_refs` | current evidence/message IDs |
| `history_recall` | `history_message_ids` | evidence/history citation refs |
| `model_judgment` | 无来源 ID | 三类来源字段 |

实施要求：

- 删除 `claim_type`、`direct/inference/context_only` 和所有文本关键词扫描。
- `answer_blocks` 至少一项，包括聚合结果为 `insufficient` 的情况；模型必须给用户一个有信息量的总结。
- `limitations` 可以为空，但提交后必须保存在 `TurnResult`，并渲染到可见 assistant content，不能只存在于瞬时事件中。
- 最终提交不含 `research_status/research_item_dispositions/missing_aspects/ledger_item_ids`。
- 有 Ledger 时先检查全终态，再从权威 Ledger 推导结果；无 Ledger 的合法提交直接为 `complete`。

### 5.7 结果聚合

忽略 `cancelled` 后统计：

- 正向状态：`satisfied/supported/conflicted`；
- 非成功状态：`unsatisfied/insufficient/blocked`。

算法固定为：

```text
无 Ledger                         -> complete
positive > 0 且 negative == 0    -> complete
positive > 0 且 negative > 0     -> partial
positive == 0                    -> insufficient
```

全部项目均 `cancelled` 时没有可回答结果，因此为 `insufficient`，不使用空集合的“全部成功”解释。

- `complete/partial` 对应现有 `outcome="answered"`。
- `insufficient` 暂时保持兼容的 `outcome="insufficient_evidence"`，但仍持久化并显示模型提交的 answer blocks 和 limitations。
- 删除固定的 `Evidence was not sufficient...` 覆盖文案。

### 5.8 三次终态错误

增加有界公开合同：

```python
class TerminalValidationIssue(StrictModel):
    code: str
    stage: Literal[
        "ledger_closure",
        "terminal_schema",
        "answer_source",
        "reference_validation",
        "citation_generation",
    ]
    path: list[str | int]
    message: str
    item_ids: list[str]
    evidence_ids: list[str]


class TerminalSubmissionFailure(StrictModel):
    attempt: int
    issues: list[TerminalValidationIssue]


class PublicFailure(StrictModel):
    failure_code: ... | Literal["terminal_submission_exhausted"]
    retryable: bool
    public_message: str
    terminal_attempts: list[TerminalSubmissionFailure]
```

规则：

- `submit_answer` 才增加计数；Provider 重试、协议修复、研究工具错误和 Ledger 更新错误不计数。
- 每次提交先收集 Ledger closure 和 schema 错误；schema 可解析时继续收集所有 block/source/reference/citation 错误，不在第一个问题处短路。
- 每次最多公开 32 个 issue、64 个 item/evidence ID，超限时追加明确的 `validation_errors_truncated` issue。
- 第 1、2 次把当前提交的完整结构化错误作为 tool output 返回模型。
- 第 3 次抛出专用 `TerminalSubmissionExhausted`，携带按顺序排列的三次错误集合。
- 顶层 failure code 表达“修复机会耗尽”，每个 issue code 保留真实原因；应用层不得再改成通用 `invalid_terminal_submission`。
- 沿用现有公开生命周期词汇：失败的 Attempt 状态为 `error`，其 Turn 状态为 `failed` 并携带 `PublicFailure`；不为 Ledger item 增加 `error` 状态。
- 计数和 issue 集合属于 Attempt；错误恢复创建新 Attempt 时计数清零，但失败 Attempt 的公开 failure 和本地诊断保留。

建议稳定 issue code 至少覆盖：

- `item_still_open`
- `terminal_schema_invalid`
- `answer_source_invalid`
- `invalid_evidence_reference`
- `evidence_task_link_missing`
- `history_reference_invalid`
- `scope_violation`
- `stale_revision`
- `citation_generation_failed`

### 5.9 本地诊断

扩展 `pageindex_agent/diagnostics.py`，增加本地结构化诊断记录入口：

- 每次终态提交保存原始 function arguments、完整 issue 集合和 Attempt 身份；
- 未预期异常保存完整 traceback；
- 不对普通业务文本做“安全投影”或关键词过滤；
- 仍按键和值模式移除 API key、Authorization、cookie、token、`.env` 凭据和认证头；
- 使用现有 `.local/runtime/logs/` 有界轮转文件，不写入 Git，不新增远程日志服务。

公开 API/UI 只读取 `PublicFailure.terminal_attempts`；原始提交和栈不进入普通会话 DTO。

### 5.10 checkpoint 与旧数据兼容

- `CHECKPOINT_SCHEMA_VERSION` 升级，研究协议、Prompt 和工具 schema 版本同步升级。
- 新快照保存新 Ledger、系统 ID 计数器、ResearchActionLink、EvidenceLink 和当前 Attempt 的终态错误集合。
- 不保存原始终态提交、凭据、图片 base64 或 Provider replay。
- `restore_context()` 对旧 Ledger/checkpoint 返回明确 `checkpoint_protocol_mismatch`，不猜测映射 `user_constraint/research_item` 或旧 disposition。
- 旧 paused/error Attempt 的 `checkpointAvailable` 派生为 `false`，UI 显示不可恢复但仍允许重写问题。
- 旧 completed Turn、assistant content、citations、history evidence 和 message answer blocks 继续原样读取。
- SQLite 迁移只新增终态错误 JSON 列，不删除或重写旧会话数据；旧行默认空数组。

## 6. 复用、重构和删除清单

### 6.1 直接复用

- `pageindex_agent/context_resolution.py` 的解析和校验。
- `ResearchContext` 的 scope、history、budget、Handle、ResultSet、Continuation、visual attachment 状态。
- `ObservationRegistry`、`RefRegistry`、`CitationRegistry` 和历史 citation 复制逻辑。
- `ResearchTools` 内实际 PageIndex search/inspect/read/view/visual 实现。
- `ResearchTurnRunner._run_function_loop()` 的 Provider replay、并行独立调用限制、Attempt hooks 和 checkpoint 边界。
- Attempt/checkpoint SQLite 基础设施、Gateway 生命周期、SSE/Trace 和现有前端工作区。
- `scripts/verify_agent_workspace.ps1`、浏览器 smoke 和 live smoke 框架。

### 6.2 集中重构

- `pageindex_agent/research/contracts.py`：新 Ledger 输入、AnswerBlock 和 submit 合同。
- `pageindex_agent/research/state.py`：系统托管 Ledger、状态转换、关联记录和聚合。
- `pageindex_agent/research/tools.py`：增量 Ledger 工具、统一 evidence task 准入。
- `pageindex_agent/research/graph.py`：直接回答、确定性终态校验、citation 和错误收集。
- `pageindex_agent/research/prompts.py`：简明自主决策规则。
- `pageindex_agent/research/checkpoint.py`：新状态快照和版本失效。
- `pageindex_agent/domain.py`、SQLite、Gateway DTO 和前端 failure 类型：结构化错误贯通。

### 6.3 明确删除

- `_run_legacy`、LangGraph `_GraphState` 和仅为旧 loop 服务的分支。
- `Decision/FinalAnswer/ResearchItemDisposition` 及其兼容别名。
- `RESEARCH_DECISION_PROMPT/decision_prompt/repair_prompt` 和 `ModelTurnSession.decide()/repair_structured_output()`。
- `langgraph` 直接依赖；更新 `pyproject.toml` 和 `uv.lock`。
- 旧 `LedgerItemInput` 的 `lifecycle/disposition/missing/completion_basis` 整表协议。
- `claim_type` 及 `context_only_document_claim` 关键词检查。
- submit 中的 `research_status/research_item_dispositions/missing_aspects`。
- 未接入主流程的第二套 `EvidenceLedger` 类型及只测试该死代码的用例。
- `ledger_trigger_count` 等仅为强制 Ledger 旧策略保留、且确认无消费方的状态。

删除前需用 CodeGraph 再确认生产调用路径；若发现真实生产 consumer，先迁移 consumer，再删除符号。

## 7. 纵向切片总览

| 切片 | 可演示结论 | 依赖 | 完成后应用状态 |
| --- | --- | --- | --- |
| S1 自主回答与系统 Ledger | 大 Agent 可直接回答，也可创建仅约束 Ledger 后回答 | 无 | 无 PageIndex 研究的两条主路径可运行 |
| S2 证据任务与引用闭环 | 研究必须关联开放 evidence task，合法 Observation 可形成 citation | S1 | 三条业务主路径全部可运行 |
| S3 终态错误端到端 | 三次提交的全部错误在模型、SQLite、API、UI 和本地日志中可定位 | S2 | 失败路径可诊断且不再泛化 |
| S4 兼容、清理与统一验收 | 旧会话可读、旧 checkpoint 明确失效、死代码删除、真实模型 smoke 完成 | S1-S3 | Demo 可按成功/部分成功/失败/未知交付 |

每个切片完成后必须保持本地应用可启动，不能先横向创建一批空合同再到最后集成。

## 8. 切片 S1：自主回答与系统托管 Ledger

### 8.1 演示场景

1. 用户要求“大 Agent 靠自己判断”；模型不创建 Ledger，直接用 `model_judgment` 回答。答案即使包含“论文、文档、表、行”等词也通过。
2. 用户提出格式、语言或比较维度等硬约束；模型创建一个或多个 `response_requirement`，逐项关闭后回答，全程不调用 PageIndex。
3. 指代存在真实歧义时，模型使用 `request_clarification`；Ledger 是否存在不阻止澄清终态。

### 8.2 修改文件

- `pageindex_agent/research/contracts.py`
- `pageindex_agent/research/state.py`
- `pageindex_agent/research/tools.py`
- `pageindex_agent/research/graph.py`
- `pageindex_agent/research/prompts.py`
- `pageindex_agent/research/checkpoint.py`
- `pageindex_agent/infrastructure/model_adapter.py`
- `pageindex_agent/ports.py`
- `pageindex_agent/config.py`
- `pyproject.toml`
- `uv.lock`
- `tests/pageindex_agent/test_research_ledger.py`
- `tests/pageindex_agent/test_unified_responses.py`
- `tests/pageindex_agent/test_prompt_contract.py`
- `tests/pageindex_agent/test_recovery_lifecycle.py`
- `tests/pageindex_agent/test_model_adapter.py`

### 8.3 实施任务

1. 先以新 Pydantic 合同替换 Ledger create/update 输入和 submit answer 输入。
2. 在 `ControlState` 实现 `create_ledger/add_items/update_items/current_snapshot/all_terminal`，所有成功写操作原子替换权威 snapshot。
3. 增加系统 ID、version、时间和审计生成；冻结 item kind 和原始 text。
4. 改写 `manage_research_ledger` schema 和执行逻辑，返回完整权威 Ledger。
5. 改写模型上下文，只暴露 `ledger/open_items/audit summary`，不再暴露旧 lifecycle/disposition 副本。
6. 改写 `submit_answer` schema 为 `source + refs`；删除关键词扫描。
7. `_finalize_submission()` 允许 `ledger is None`，并支持仅 `response_requirement` Ledger。
8. 从 Ledger 推导聚合结果并渲染模型答案/limitations；删除固定 insufficient 文案。
9. 更新 Prompt，明确 Ledger 可选、创建后必须闭合、模型拥有语义判断。
10. 更新 checkpoint snapshot/restore 和协议版本，保证新 Ledger 可往返。
11. 删除 legacy loop、旧 Decision 合同和 ModelAdapter legacy 方法；移除 `langgraph` 依赖并重锁依赖。
12. 把仍有业务价值的 legacy scripted 场景改写为原生 `next_step` session；删除只断言旧内部结构的测试。

### 8.4 自动化验证

- 无 Ledger `model_judgment` 成功且不触发关键词拦截。
- 无 Ledger `history_recall` 只接受公开 history message ID。
- 无 Ledger `history_evidence` 只接受当前 scope 内历史 citation。
- `create/add/update` 生成稳定 ID 和递增版本。
- 模型不能提交 ID、版本、时间或审计字段。
- 原始 item text 和 kind 不可改；终态不可重开。
- `cancelled` 后可 add 替代项目，旧项目仍存在。
- 仅 response requirement 的 complete/partial/insufficient 聚合正确。
- checkpoint 往返后 Ledger、计数器、版本和终态保持一致。
- 生产 Runner 只存在原生 function loop。

定向命令：

```powershell
uv run --frozen --no-sync pytest `
  tests/pageindex_agent/test_research_ledger.py `
  tests/pageindex_agent/test_unified_responses.py `
  tests/pageindex_agent/test_prompt_contract.py `
  tests/pageindex_agent/test_recovery_lifecycle.py `
  tests/pageindex_agent/test_model_adapter.py -q
```

### 8.5 完成条件

- 两条无 PageIndex 主路径通过真实 Runner、真实 `ResearchContext` 和 SQLite 应用入口。
- `rg` 不再找到生产代码中的 `context_only_document_claim`、旧 submit dispositions 或 LangGraph import。
- 应用可启动，现有历史会话可读取。

## 9. 切片 S2：证据任务与 citation 闭环

### 9.1 演示场景

1. 模型未创建 evidence task 就调用 search，收到 `evidence_task_required`，随后创建任务并正常研究。
2. search/inspect 只产生导航；read_text 或 visual finding 产生 Observation 和 EvidenceLink。
3. 模型把 evidence task 关闭为 `supported/conflicted/insufficient/blocked/cancelled`，系统只校验确定性条件。
4. 最终 answer block 不携带 Ledger item ID，系统仍能从 Observation 追到任务并生成 citation。

### 9.2 修改文件

- `pageindex_agent/research/contracts.py`
- `pageindex_agent/research/state.py`
- `pageindex_agent/research/tools.py`
- `pageindex_agent/research/graph.py`
- `pageindex_agent/research/prompts.py`
- `pageindex_agent/research/checkpoint.py`
- `tests/pageindex_agent/test_evidence_guards.py`
- `tests/pageindex_agent/test_retrieval_scenarios.py`
- `tests/pageindex_agent/test_visual_flow.py`
- `tests/pageindex_agent/test_research_budget_terminal.py`
- `tests/pageindex_agent/test_unified_responses.py`
- `tests/pageindex_agent/test_pageindex_http.py`

### 9.3 实施任务

1. 给全部研究工具 schema 增加非空 `evidence_task_ids`，删除旧 `research_item_ids`。
2. 在 `ResearchTurnRunner._execute_function_call()` 的预算预留前执行统一准入。
3. 成功准入后记录每个 `ResearchActionLink`；工具返回 Observation 后记录 `EvidenceLink`。
4. 确保 PageIndex view 调用只获得原业务参数，task ID 不进入 HTTP adapter。
5. 在 Ledger update 时批量验证当前 Observation、历史 citation、scope、revision 和任务关联。
6. 在 answer finalization 时验证四种 source，不检查自然语言文本。
7. 复用 CitationRegistry 生成当前和历史 citation，保持去重、offset 和 provenance。
8. 允许模型随时以 reason 关闭 `insufficient/blocked`，删除预算边界语义门槛。
9. 实现固定聚合算法；insufficient 也保留模型 answer blocks 和 limitations。
10. 更新 checkpoint 保存 action/evidence links；恢复后不得重复计费、重复 Observation 或丢失任务关联。
11. 删除未接线 `EvidenceLedger` 等重复类型，把测试迁移到真实注册表和链接。

### 9.4 自动化验证

- 八个研究工具均拒绝空、未知、非 evidence 或已终态 task ID。
- 准入失败不消耗研究预算、不调用 PageIndex、不创建 action/evidence link。
- 每个有效研究调用都创建 action link；只有 Observation 创建 evidence link。
- 同一 Observation 可链接多个开放任务且不重复存储正文。
- navigation ID/Handle/ResultSet 不能关闭 `supported/conflicted`，也不能进入 current evidence block。
- 不存在、未关联、错误 source kind、越界和 stale evidence 均被拒绝。
- `insufficient/blocked/cancelled` 不依赖 budget/stop reason。
- 视觉 source 必须先转为 visual finding 才可引用。
- history evidence 继续生成 `provenance=history_turn` citation。
- 混合成功和非成功状态生成 `partial`；全无正向结果生成 `insufficient`，但模型内容未被覆盖。

定向命令：

```powershell
uv run --frozen --no-sync pytest `
  tests/pageindex_agent/test_evidence_guards.py `
  tests/pageindex_agent/test_retrieval_scenarios.py `
  tests/pageindex_agent/test_visual_flow.py `
  tests/pageindex_agent/test_research_budget_terminal.py `
  tests/pageindex_agent/test_unified_responses.py `
  tests/pageindex_agent/test_pageindex_http.py -q
```

### 9.5 完成条件

- 带 evidence task 的完整 scripted 单轮经过真实 PageIndex transport substitute、真实状态和 citation 生成后成功。
- PageIndex HTTP contract 测试证明请求体没有 Agent task ID。
- 三条业务主路径均可运行，且没有恢复任何语义关键词拦截。

## 10. 切片 S3：结构化终态错误贯通

### 10.1 演示场景

模型连续三次提交不同错误：

1. 第一次 Ledger 仍有开放项目，同时 block schema 缺字段；
2. 第二次引用不存在或未关联 Observation；
3. 第三次 history citation 越界。

前两次模型收到本次全部 issue；第三次 Attempt 进入 `error`。刷新页面和重开 SQLite 后，UI 仍按尝试顺序显示所有 issue，本地日志还可看到三次原始提交。

### 10.2 修改文件

- `pageindex_agent/research/state.py`
- `pageindex_agent/research/graph.py`
- `pageindex_agent/research/checkpoint.py`
- `pageindex_agent/domain.py`
- `pageindex_agent/application.py`
- `pageindex_agent/diagnostics.py`
- `pageindex_agent/infrastructure/sqlite_repository.py`
- `pageindex_agent/gateway/dto.py`
- `pageindex_agent/gateway/app.py`
- `pageindex_agent/ui/history_component_frontend/src/lib/api.ts`
- `pageindex_agent/ui/history_component_frontend/src/main.tsx`
- `pageindex_agent/ui/history_component_frontend/src/styles.css`
- `tests/pageindex_agent/test_research_budget_terminal.py`
- `tests/pageindex_agent/test_sqlite_repository.py`
- `tests/pageindex_agent/test_gateway.py`
- `tests/pageindex_agent/test_diagnostics.py`
- `scripts/verify_agent_workspace_browser.py`

### 10.3 实施任务

1. 增加 `TerminalValidationIssue/TerminalSubmissionFailure/TerminalSubmissionExhausted`。
2. 把 finalization 拆成无副作用的验证收集和通过后的 citation/result 提交两个阶段。
3. 将 Pydantic 多错误转换为稳定 path；合同校验改为收集全部可独立判断的 issue。
4. `ControlState` 保存当前 Attempt 的 rejection count 和三次 issue 集合；checkpoint 只保存结构化集合。
5. 前两次生成结构化 tool output；第三次异常携带完整历史。
6. `AgentApplicationService._failure()` 专门保留 `terminal_submission_exhausted` 及 attempts，不再只给 stale revision 放行原始信息。
7. SQLite `turns` 增加 `terminal_attempts_json TEXT NOT NULL DEFAULT '[]'` 的幂等迁移。
8. `fail_turn/finish_attempt/_turn` 完整写入和读取 attempts；错误公开事件携带同一结构。
9. Gateway DTO 输出 `failure.terminalAttempts`；旧 failure 返回空数组。
10. 前端失败块保留顶层 code/message，并按 Attempt 001-003 展开 issue code、stage、path 和相关 ID。
11. 诊断日志记录原始 submission 和完整 traceback，只做凭据移除。
12. 浏览器 smoke 增加三次错误展示断言，避免只测 TypeScript 类型。

### 10.4 SQLite 迁移

迁移必须幂等且不重写旧数据：

```sql
ALTER TABLE turns
ADD COLUMN terminal_attempts_json TEXT NOT NULL DEFAULT '[]';
```

实施代码先通过 `PRAGMA table_info(turns)` 判断列是否存在。JSON 读取失败视为本地数据损坏，返回可定位内部错误并写完整日志，不能静默丢弃三次错误。

### 10.5 自动化验证

- 一次提交内多个 schema/path 错误全部返回。
- Ledger closure 与 schema 错误可以同时出现。
- 工具/Ledger/Provider 错误不增加终态计数。
- 三次不同错误按顺序保存，第三次顶层 code 为 `terminal_submission_exhausted`。
- Application、SQLite、Gateway DTO、SSE error event 和页面展示内容一致。
- SQLite close/reopen 后 attempts 不丢失。
- 新恢复 Attempt 的计数从 0 开始；旧失败 Attempt 的三次错误仍可读。
- 本地日志包含原始 submission 和异常栈，不包含测试 API key/Authorization/token。
- 普通 API 不暴露原始 submission、环境变量或栈。

定向命令：

```powershell
uv run --frozen --no-sync pytest `
  tests/pageindex_agent/test_research_budget_terminal.py `
  tests/pageindex_agent/test_sqlite_repository.py `
  tests/pageindex_agent/test_gateway.py `
  tests/pageindex_agent/test_diagnostics.py -q

Push-Location pageindex_agent/ui/history_component_frontend
npm run typecheck
npm run build -- --outDir .local/artifacts/agent-workspace
Pop-Location
```

### 10.6 完成条件

- UI 不再只显示 `invalid_terminal_submission` 通用文案。
- 三次错误从 Runner 到页面刷新后的 DTO 全链路一致。
- 本地诊断满足个人产品的原始排障需求，同时凭据不落盘。

## 11. 切片 S4：兼容、清理与统一验收

### 11.1 修改文件

- `pageindex_agent/research/checkpoint.py`
- `pageindex_agent/infrastructure/checkpoint_store.py`
- `pageindex_agent/application.py`
- `pageindex_agent/gateway/app.py`
- `pageindex_agent/config.py`
- `scripts/verify_agent_workspace.ps1`
- `scripts/verify_agent_workspace_browser.py`
- `scripts/agentic_rag_smoke.py`
- `README.md`
- 受旧合同影响的 `tests/pageindex_agent/*.py`

### 11.2 实施任务

1. 完成协议版本和 checkpoint schema 升级测试。
2. 对旧 checkpoint 返回稳定不兼容原因，并在 execution view 中取消恢复按钮。
3. 验证旧 completed Turn、citation、history recall/evidence 和 rewrite 仍可读可用。
4. 清理所有旧合同兼容别名、死 import、死测试 fixture 和已移除依赖。
5. 保留一个最小回归测试覆盖每条稳定行为，不为同一内部细节保留多份生成测试。
6. 扩展统一验证脚本，继续把 uv/pytest/npm/Playwright/log/DB 输出定向到 `.local`。
7. 扩展 live smoke，显式运行 `direct`、`requirement-ledger`、`evidence-ledger` 三个场景。
8. live smoke 记录模型 profile、Turn/Attempt、Ledger 是否创建、PageIndex 调用数、聚合结果和 citation 数；不记录凭据或隐藏推理。
9. 检查仓库根目录和 Git 状态，只报告本任务文件及用户原有改动，不清理未知材料。

### 11.3 统一验证命令

标准验证：

```powershell
pwsh -NoLogo -NoProfile -File .\scripts\verify_agent_workspace.ps1 -Reset
```

该脚本必须顺序执行并在任一步失败时返回非零：

1. Ruff；
2. `tests/pageindex_agent` 和 `tests/backend`；
3. 前端 typecheck；
4. 前端 build 到 `.local/artifacts/agent-workspace`；
5. Playwright 工作区主路径和三次错误展示。

真实模型三场景 smoke 使用现有正式文档和配置 profile，建议入口：

```powershell
uv run --frozen --no-sync python scripts/agentic_rag_smoke.py `
  reference/P06_Structural_Deep_Clustering_Network.pdf `
  "请完成自主 Ledger 三路径验证" `
  --ledger-flow `
  --profile-id deepseek-v4-flash
```

具体 profile ID 以实施时 `config/agent.toml` 为准，不在协议代码中硬编码。无视觉模型使用文本证据路径即可；视觉路径由自动化回归保护，不是本功能唯一验收前提。

### 11.4 完成条件

- 全量自动化和浏览器验证通过。
- 至少一个正式支持模型真实完成三条 smoke，才可报告完整成功。
- 外部模型或 PageIndex 不可用时，保留明确失败阶段和记录，结论最多为部分成功或未知。
- 旧 checkpoint 明确不可恢复但旧完成会话无数据丢失。
- 无旧 `claim_type`、整表 Ledger、重复 dispositions、legacy loop 或未接线 EvidenceLedger 残留。

## 12. 测试矩阵

| 场景 | 主要测试层 | 核心断言 |
| --- | --- | --- |
| 无 Ledger 模型判断 | 原生单轮 + Gateway | `complete`、无 PageIndex、关键词不误拒 |
| 无 Ledger history recall | 单轮 | message ID 属于公开历史 |
| 无 Ledger history evidence | 单轮 + citation | scope 内历史 citation 复制 provenance |
| 仅回答约束 Ledger | 单轮 + checkpoint | 无检索、全终态、答案成功 |
| 增量 add/update | 合同 + 状态 | 系统 ID/version/audit、原义不可变 |
| 取消并替代 | 状态 | 旧 item 保留，新 item 独立 ID |
| 无 evidence task 研究 | 工具 + 单轮 | 可修复错误、无预算/HTTP 副作用 |
| 全研究工具关联 | 工具 + spy transport | action link 完整、task ID 不进 PageIndex |
| navigation 非证据 | 合同 + finalization | Handle/ResultSet 不能生成 citation |
| 当前文本证据 | 单轮 + SQLite | Observation -> EvidenceLink -> citation |
| 视觉证据 | 单轮 | source image -> visual finding -> citation |
| 历史证据关闭任务 | 单轮 | 历史 citation scope/revision 合法 |
| 自主 insufficient/blocked | 状态 + 单轮 | 无预算门槛、reason 必填 |
| partial/insufficient 聚合 | 单元 + Gateway | 固定算法且不覆盖模型答案 |
| 三次不同终态错误 | 单轮 + SQLite + UI | 全 issue、顺序、刷新后仍存在 |
| checkpoint 恢复 | 恢复生命周期 | 新协议完整恢复，Attempt 计数重置 |
| 旧 checkpoint | 恢复生命周期 + Gateway | 明确不可恢复，不伪造新状态 |
| 旧完成会话 | SQLite + Gateway | content/citation/history 继续读取 |
| 本地诊断 | diagnostics | 原始提交和栈存在，凭据不存在 |

测试优先断言公开行为和持久结果，不锁定内部函数调用顺序。低层单元测试只保护状态机、来源组合、引用资格和聚合等稳定合同。

## 13. 实施顺序与提交边界

建议每个切片独立形成一个可回退提交：

1. `Refactor Agent ledger and direct answer flow`
2. `Gate research tools by evidence tasks`
3. `Expose terminal validation attempts`
4. `Finalize ledger flow compatibility and validation`

每个提交必须：

- 只包含该切片的源码、正式测试、文档和必要 lockfile 变化；
- 不包含 `.local`、日志、数据库、Playwright 输出或 smoke 记录；
- 通过该切片定向测试；
- 保持应用可启动，不能依赖后续切片修复当前提交。

当前工作区已有用户修改和归档移动。实施时必须基于现状工作，不回滚这些文件；提交前按实际 diff 精确选择本功能文件。

## 14. 风险与缓解

| 风险 | 影响 | 缓解 |
| --- | --- | --- |
| 模型不稳定遵循新 schema | 三条主路径自动化通过但真实运行失败 | 单一 manage 工具、统一必填数组、简短 Prompt、正式模型三场景 smoke |
| 合同一次性替换范围大 | 中间提交不可运行 | S1 同时更新合同、Runner、Prompt、checkpoint 和测试，删除 legacy 分支 |
| 任务准入漏掉某个工具 | 无目的研究或证据链断裂 | 工具目录参数化测试遍历全部研究工具 |
| current evidence 未关联任务 | citation 无法追溯 | closure 和 final answer 均检查 EvidenceLink |
| 终态错误再次被应用层覆盖 | UI 仍无法排障 | 专用异常和顶层 code，SQLite/Gateway/browser 端到端断言 |
| 旧 checkpoint 被错误恢复 | 状态含义漂移 | schema/protocol 双版本拒绝，不做猜测迁移 |
| 删除 legacy loop 影响生产 | Provider 路径回归 | CodeGraph 确认生产 session 都实现 `next_step`，删除前保留覆盖测试 |
| 本地原始日志包含凭据 | 密钥泄露到磁盘 | 仅凭据级红线过滤、专门 secret fixture 测试、有界轮转 |
| 过度重构 PageIndex | 核心业务边界受损 | `index_tree` 零协议改动，HTTP spy 和 architecture test 固定依赖方向 |

## 15. 需要人工重新确认的触发条件

实施中只有出现以下情况才暂停并请求用户判断：

- 必须恢复“每轮强制 Ledger”或禁止无 Ledger 直接回答；
- 必须由代码或第二个模型判断 evidence 语义充分性、冲突真实性或用户约束是否满足；
- 必须修改 PageIndex 公共 API 或把 task ID 发给 PageIndex；
- 必须丢弃旧完成会话、citation 或历史消息；
- 必须让第三次终态失败自动重开 Turn、换模型或从头研究；
- 生产中发现真实 consumer 只能使用 legacy Decision/LangGraph 路径，且无法迁移到原生 function loop。

局部文件位置、类名和测试拆分可以在不改变上述语义的前提下调整，不需要额外确认。

## 16. 最终验收语义

- **成功**：三条主路径、确定性校验、citation、三次终态错误、SQLite/Gateway/UI 和旧会话读取全部通过，且至少一个正式模型完成三场景 smoke。
- **部分成功**：自动化和浏览器主路径通过，但真实模型 smoke 或旧 checkpoint 失效展示因外部条件无法验证。
- **失败**：合法模型判断仍被文本规则拒绝；无 evidence task 可以研究；伪造或未关联 evidence 可以生成 citation；开放 Ledger 可以提交；insufficient 覆盖模型答案；或终态具体原因仍被泛化。
- **未知**：外部模型、PageIndex 或测试文档不可用，无法对相应真实能力形成结论。

达到上述验收条件后停止扩展，不为跨 Turn Ledger、多 Agent 或生产部署预建能力。

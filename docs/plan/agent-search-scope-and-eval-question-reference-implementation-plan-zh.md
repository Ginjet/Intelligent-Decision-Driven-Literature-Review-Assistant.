---
labels:
  - ready-for-review
  - roadmap-to-demo
---

# Agent 检索范围与评测题干指代修正实施计划

> 日期：2026-08-09
>
> 依据：[Agent 检索范围与评测题干指代修正 Spec](../spec/agent-search-scope-and-eval-question-reference-spec-zh.md)
>
> 当前状态：待确认。本文只定义实施顺序、合同、测试和真实验证证据，不包含代码改动。

## 1. 计划目标

本计划交付两个相互独立、分别可验收的纵向切片：

1. 修正 Agent 的研究范围语义。用户冻结的 `scope_doc_ids` 成为唯一可见性、权限、定位和引用边界；主研究
   LLM 通过新增的 `search.doc_ids` 自主选择搜索完整 scope 或 scope 内子集；旧上下文解析结果不再收缩任何
   工具权限。
2. 建立独立的评测题干维护流程。使用现有 `opencode-deepseek-v4-flash` profile 对 115 道题做顺序、两阶段、
   可恢复的真实模型审核，只修复单轮题干中的语义指代，并在 115/115 全部通过后发布 v1.1.0。

两个切片必须分别报告 `通过`、`部分通过`、`失败` 或 `未知`。Agent 切片完成不能替代题干切片的真实审核，
题干 v1.1.0 就绪也不能掩盖 Agent 工具合同失败。

## 2. 不可变边界与非目标

### 2.1 Agent 边界

- `scope_doc_ids` 是唯一权限事实；PageIndex 后端的 workspace 全量默认值不能替代 Agent 侧 scope 校验。
- PageIndex 继续只提供身份、导航、页面/行证据和资源；研究策略、指代判断、充分性和最终答案仍属于 Agent。
- `/agent/search` HTTP 合同不变。实施前先复核 `docs/backend-api.md`，本计划不要求修改后端搜索实现。
- 主研究 LLM 继续看到原始题干、公开历史和完整 scope 文档安全描述，自行完成意图与指代理解。
- 保留现有 `request_clarification` 终态，但不新增独立澄清阶段；多轮指代消解能力不在本次优化范围内。
- 页面证据继续按完整物理页注入；不做 blocks/excerpt 选择。

### 2.2 评测数据边界

- 只允许修改 `test_cases[].input.question_zh`；ID、顺序、answerability、reference answer、claims、evidence、
  closest context 和其余 gold 字段必须逐字段保持不变。
- 全量审核 115 题，不使用正则或关键词预筛选。
- 审核与验证均使用 `opencode-deepseek-v4-flash`，复用 `config/agent.toml`、OpenCode Go endpoint 和
  `DEEPSEEK_API_KEY`；不新增 provider 配置或密钥变量。
- 模型可看到完整 gold；答案泄漏风险由窄 Prompt、独立验证和发布前字段差异护栏控制，不做输入硬裁剪。
- 不读取 PDF、PageIndex workspace、整页文本或 blocks。输入仅来自活动 dataset 和 manifest。
- 任一 case unresolved 时不发布 v1.1.0，也不覆盖活动 dataset/manifest。
- `reference/` 当前整体被 `.gitignore` 忽略；本计划保持该本地数据资产策略，不顺带改变 Git 跟踪规则。

### 2.3 明确延期

- 跨论文召回调优、每论文配额、检索探针、BM25/semantic/reranker 候选池调整。
- Context Precision 排序优化、页内片段抽取和上下文压缩。
- Agent 拒答行为和不可答题终态协议。
- gold 粒度、evidence sets 完整性和 Factual Correctness 修复。
- Ragas 分数阈值。后续重跑只用于建立新 baseline 和诊断，不作为本次验收门槛。

## 3. 当前基线与改动面

### 3.1 上下文解析主路径

当前研究轮次由以下链路产生权威语义范围：

```text
pageindex_agent.bootstrap.build_application
  -> ModelAdapter.resolve_context 注入 AgentApplicationService
  -> AgentApplicationService 每轮调用 fallback_resolve_context / 模型 resolver
  -> repository.set_turn_context 持久化 ResolvedTurnContext
  -> TurnRequest.resolved_context
  -> ResearchContext.active_document_ids
  -> search / inspect / read_text / locate_page 的合法 doc_id 与搜索范围
```

实施后的主路径应为：

```text
冻结 scope、revision、公开历史结构
  -> TurnRequest(question, public_history, scope_doc_ids, documents)
  -> ResearchContext 以完整 scope 建立 RefRegistry 与工具 schema
  -> 主研究 LLM 选择 search.doc_ids=null 或 scope 子集
  -> Agent 运行时校验并把明确的非空 doc_ids 传给 PageIndex
```

新轮次不再需要独立语义 resolver。为读取旧会话和旧 checkpoint，`ResolvedTurnContext` DTO、数据库列和历史投影
可以保留，但其 `active_document_ids` 只能作为旧诊断数据，不能进入权限、定位、搜索去重或错误修正值。

### 3.2 搜索结果基线

当前 `SearchResultSet` 分别保存 `ordered_document_hits` 与 `ordered_node_hits`，但 `visible_hits()` 和
`hits_after()` 会先拼接 document hits，再拼接 node hits。`ResearchTools._expose_result_page()` 随后给两类命中都
创建 handle，导致论文命中消耗首屏和 handle 额度。

目标结构仍保存两类结果，但语义改为：

- `document_matches`：论文级元数据，不创建 handle，不进入 continuation，不可读、不可引用。
- `node_candidates`：唯一分页主体，按后端返回的 reranked `node_hits` 顺序创建 candidate handle。
- `visible_page_size`：只表示每页节点候选数量。

### 3.3 数据集基线

- 活动 dataset：`reference/test/rag_eval_llm_adjudicated_gold_115.json`。
- 活动 manifest：`reference/test/rag_eval_llm_adjudicated_gold_115_manifest.json`。
- 当前版本：dataset `1.0.0`，schema `1`，115 题，其中 97 answerable、18 unanswerable。
- manifest 已声明 10 篇论文标题和每题 `paper_ids`；活动 dataset 的全部 evidence/closest context 都有合法
  `paper_id` 和非空 quote。
- manifest 中已有 `archive/...` provenance 路径，但当前 `reference/test/archive/` 不存在。实施时必须显式创建
  新归档阶段，不能假设旧目录已在 checkout 中。

## 4. 目标模块与依赖方向

### 4.1 Agent 生产代码

计划修改：

- `pageindex_agent/application.py`
  - 移除每轮权威语义 context resolution 调用及其应用服务依赖。
  - 新轮次直接使用原始题干、冻结 scope、文档描述和公开历史构造 `TurnRequest`。
- `pageindex_agent/bootstrap.py`
  - 不再把 `adapter.resolve_context` 注入 `AgentApplicationService`。
- `pageindex_agent/infrastructure/model_adapter.py`
  - 删除不再有生产调用者的 `resolve_context` provider 调用；模型研究与最终回答适配保持不变。
- `pageindex_agent/context_resolution.py`
  - 在调用图确认无生产依赖后删除，或仅保留明确标注为 legacy diagnostic 的最小解析兼容代码。
  - 不保留任何能返回工具权限子集的活动入口。
- `pageindex_agent/research/contracts.py`
  - `SearchArguments` 增加 `doc_ids: list[str] | None`，并表达非空、无重复子集合同。
- `pageindex_agent/research/state.py`
  - 完整 scope 成为工具合法 ID 来源。
  - `SearchResultSet` 保存 effective search subset，并把节点候选作为唯一分页序列。
  - 搜索去重键加入规范化 query 和有效 doc subset。
- `pageindex_agent/research/tools.py`
  - 增加动态 `search.doc_ids` schema、运行时校验、错误修正上下文、明确后端参数转换。
  - 暴露无 handle 的 `document_matches`，只给 node hits 创建 handle 和 continuation。
- `pageindex_agent/research/checkpoint.py`
  - 升级 `SearchResultSet` checkpoint 投影和恢复逻辑，兼容旧 checkpoint 中缺少 effective subset 的记录。
- `pageindex_agent/infrastructure/pageindex_http.py`
  - 不改变公共 HTTP 语义；仅在需要时收紧适配器断言，确保接收到的是 Agent 已解析的非空 scope 子集。

保持不变：

- `index_tree/` 搜索候选、reranker、`document_hits`/`node_hits` 返回合同。
- `pageindex_agent/domain.py` 中用于读取旧记录的 `ResolvedTurnContext` 结构。
- Gateway API、SQLite schema、前端和 citation DTO。

### 4.2 题干维护模块

新增一个不进入 Agent/PageIndex 生产 import graph 的子包：

```text
evaluation.question_reference.cli
  -> evaluation.question_reference.dataset   （dataset/manifest 读取、target paper、alias、diff）
  -> evaluation.question_reference.contracts （审核、验证、状态、运行记录模型）
  -> evaluation.question_reference.provider  （Agent profile + OpenAITransport）
  -> evaluation.question_reference.workflow  （顺序两阶段状态机、有限重试、resume）
  -> evaluation.question_reference.publish   （候选组装、归档、哈希、原子发布/回滚）
```

拟新增文件：

- `evaluation/question_reference/__init__.py`
- `evaluation/question_reference/contracts.py`
- `evaluation/question_reference/dataset.py`
- `evaluation/question_reference/prompts.py`
- `evaluation/question_reference/provider.py`
- `evaluation/question_reference/workflow.py`
- `evaluation/question_reference/publish.py`
- `evaluation/question_reference/cli.py`
- `scripts/run_question_reference_rewrite.ps1`，只作薄封装。

拟新增测试：

- `tests/evaluation/test_question_reference_dataset.py`
- `tests/evaluation/test_question_reference_contracts.py`
- `tests/evaluation/test_question_reference_provider.py`
- `tests/evaluation/test_question_reference_workflow.py`
- `tests/evaluation/test_question_reference_publish.py`
- `tests/evaluation/test_question_reference_cli.py`

不新增依赖组。结构化输出继续使用项目已有 Pydantic、Agent 配置加载器、OpenAI SDK 和
`OpenAITransport.complete()`。

## 5. 详细数据与工具合同

### 5.1 冻结 scope 合同

`ResearchContext` 提供一个语义明确的完整 scope 视图，例如 `scope_document_ids`：

```python
scope_document_ids == [
    doc_id
    for doc_id in request.scope_doc_ids
    if doc_id in refs.scope_doc_ids
]
```

所有动态 `doc_id` enum、自然定位、修正提示和合法 ID 列表都从该属性产生。若为内部兼容暂时保留
`active_document_ids`，它必须只是完整 scope 的只读别名，不得读取 `request.resolved_context`。

### 5.2 `search.doc_ids` 合同

模型可观察的逻辑合同：

| 输入 | 语义 | 后端调用 |
|---|---|---|
| 字段省略 | 完整冻结 scope | 显式传完整非空 scope |
| `null` | 完整冻结 scope | 显式传完整非空 scope |
| 非空列表 | 仅搜索合法 scope 子集 | 显式传已验证子集 |
| `[]` | 模型参数错误 | 不调用后端 |
| 重复 ID | 模型参数错误 | 不调用后端 |
| 未知或 scope 外 ID | scope 参数错误 | 不调用后端 |

由于 OpenAI-compatible strict tool schema 要求所有声明字段都进入 `required`，provider 线缆中的
`search.doc_ids` 设为 required + nullable：

```json
{
  "doc_ids": {
    "type": ["array", "null"],
    "items": {"type": "string", "enum": ["<scope doc ids>"]},
    "minItems": 1,
    "maxItems": "<scope size>",
    "uniqueItems": true
  }
}
```

`ResearchTools.search()` 仍使用 `arguments.get("doc_ids")`，因此内部调用省略字段与 `null` 等价。运行时必须
重复校验类型、空列表、重复项和 scope 关系，不能只信 provider schema。

错误沿用当前模型修正链路，至少包含：

```json
{
  "code": "invalid_model_output",
  "retryable": true,
  "details": {
    "retry_instruction": "Call search again with doc_ids=null or a unique non-empty scope subset.",
    "allowed_fields": ["objective", "query", "doc_ids", "evidence_task_ids"],
    "required_fields": ["objective", "query", "doc_ids", "evidence_task_ids"],
    "allowed_values": {"doc_ids": ["<full frozen scope>"]}
  }
}
```

`_repair_details("search")` 必须把完整 scope 放入 `allowed_values.doc_ids`，不能引用旧 active context。

### 5.3 搜索去重与结果集合同

有效搜索子集按冻结 scope 顺序规范化，以避免模型传入顺序改变去重身份：

```text
effective_doc_ids = scope_doc_ids 中属于请求集合的稳定子序列
result_set_key = sha/json(normalized_query, scope_revision_fingerprint, effective_doc_ids)
```

同一 query + 同一有效子集返回 `duplicate_without_progress`；同一 query + 不同合法子集允许产生新结果集。

目标 `SearchResultSet` 至少包含：

```text
search_result_set_id
source_call_id
query
objective
scope_fingerprint
effective_document_ids
mode_used
warnings
diagnostics
document_matches        # 后端 document_hits 的不可操作投影
ordered_node_hits       # 唯一分页主体
visible_page_size       # 每页节点数
```

`document_matches` 对模型至少暴露：

- `doc_id`
- `document_name`
- `rank`
- `match_level`，缺省为 `document`

它不得包含 handle、正文、quote、page/line locator 或 citation ID。后端 `document_revision` 可以留在内部结果集
用于冻结校验，但模型投影不需要把它包装成可操作 ref。

### 5.4 首屏、continuation 与模型上下文

- `_expose_result_page(start=0)` 只读取 `ordered_node_hits[0:page_size]`。
- 每个合法 node hit 创建一个 `candidate` handle；document match 数量不影响 handle registry。
- continuation 的 `next_position` 是 node hit 下标，`remaining` 只统计未曝光 node hits。
- `continue_result` 只暴露下一批 node hits；document matches 不重复进入任何页。
- 首次工具结果包含完整 `document_matches` 元数据和 `search_summary`；后续 continuation 不重复大段元数据，
  只保留 result set ID 和节点分页摘要。
- `ResearchContext.result_set_context()` 只投影已曝光 node hits 和可见 document matches；尚未翻页的 node hits
  不能提前进入主模型上下文。
- `inspect`、`read_text`、`locate_page` 和 citation 继续只能通过完整 scope 中的自然 locator 或系统 handle 工作。

### 5.5 Checkpoint 兼容合同

checkpoint 恢复以“权限不被旧数据收缩”为首要规则：

- 新 checkpoint 持久化 `effective_document_ids`、`document_matches`、`ordered_node_hits` 和 node-only continuation
  位置。
- 读取旧 checkpoint 时：
  - 缺少 `effective_document_ids`，按当前冻结完整 scope 解释。
  - 旧 `ordered_document_hits` 迁移为 `document_matches`。
  - 旧 continuation 如果位置落在 document-hit 前缀，不能照旧恢复成错误 node 下标；最小安全策略是使该旧
    continuation 失效并要求重新 search，而不是猜测位置。
  - 旧 `resolved_context.active_document_ids` 永远不参与恢复后的 refs 和工具 schema。
- 当前 turn、revision fingerprint 或 scope 不匹配时继续执行已有 stale checkpoint/revision 失败语义。

### 5.6 题干审核输入合同

每题构造一个确定性 `QuestionReferenceInput`，字段来源如下：

```text
case_id                  <- test_cases[].id
original_question_zh     <- test_cases[].input.question_zh
answerability            <- gold.answerability
reference_answer_zh      <- gold.reference_answer_zh（若存在）
claims                   <- gold.claims
evidence_contexts        <- evidence_sets[].evidence 或 closest_context_for_unanswerable
why_unanswerable         <- gold.why_unanswerable（若存在）
target_paper_ids         <- evidence/closest context 的 paper_id 去重稳定序列
target_papers            <- manifest.corpus 的标题 + 固定 alias
```

`evidence_contexts` 保留 `paper_id`、section、source label、quote、supports_claims 和必要页号，只用于模型理解
gold 归属，不访问 PDF。

固定 alias 表放在 `dataset.py`，必须精确覆盖 P01-P10：

| paper_id | 主要 alias |
|---|---|
| P01 | DeepWalk |
| P02 | GCN、图卷积网络 |
| P03 | Spectral Clustering Tutorial、谱聚类教程 |
| P04 | AHSCAN |
| P05 | Normalized Cuts、Ncut、归一化割 |
| P06 | SDCN、Structural Deep Clustering Network |
| P07 | DEC、Deep Embedded Clustering |
| P08 | node2vec |
| P09 | Fast Unfolding、Louvain、快速展开算法 |
| P10 | VGAE、Variational Graph Auto-Encoder |

加载阶段必须验证 115/115 均有 target paper、所有 paper ID 可映射、quote 非空、case ID 唯一且顺序稳定。

### 5.7 第一阶段审核输出

严格结构化 `RewriteDecision`：

```text
case_id
decision: unchanged | rewrite_referent | unresolved
candidate_question_zh: string | null
referent_changes[]:
  kind: paper | method | author | contextual_subject
  original_expression
  replacement_expression
  target_paper_ids[]
reason
audit_findings[]          # 只记录其他 gold 问题，不自动修复
```

约束：

- `unchanged` 时 candidate 必须与原题完全相同，`referent_changes=[]`。
- `rewrite_referent` 时 candidate 必须非空，至少一个 referent change，且不能等于原题。
- `unresolved` 不生成可发布 candidate。
- Prompt 明确允许完整 gold 输入，但禁止把参考答案、结论、公式值或额外提示写入题干。

### 5.8 第二阶段验证输出

验证调用使用独立 provider request，不携带审核模型隐藏推理，只接收原 case、候选、结构化修改说明和相同 gold
上下文。严格输出 `ValidationDecision`：

```text
case_id
verdict: pass | fail | unresolved
checks:
  self_contained
  target_alignment
  semantic_equivalence
  answerability_preserved
  no_answer_leakage
  referent_only_edit
issues[]:
  code
  message
  rewrite_guidance
```

只有全部 checks 为 true 且 `verdict=pass` 才能通过。`unchanged` 也必须进入第二阶段，验证原题确实自包含。

### 5.9 Case 状态机与调用上限

```text
pending_audit
  -> pending_validation
  -> passed
  -> retryable_rewrite -> pending_validation   （最多再生成两版）
  -> unresolved                              （三版耗尽或输入不足）
```

每题最多三个 candidate：首次候选加两次带 validator issues 的重写。Provider 自身瞬时网络重试仍由
`OpenAITransport` 的有限重试负责，不计作新 candidate；结构化输出不可解析、语义 validator fail 或审核模型
返回 unresolved 都写入 case 记录。

### 5.10 Run 产物与 resume 合同

运行目录：

```text
.local/agent-runs/question-reference-rewrite/<run-id>/
  run-manifest.json
  case-states.jsonl
  rewrite-attempts.jsonl
  validation-attempts.jsonl
  unresolved.json
  audit-findings.json
  candidate-dataset.json
  candidate-manifest.json
  publication-check.json
```

规则：

- `run-manifest.json` 记录 dataset/manifest 输入哈希、Git revision、profile ID、provider/model/base URL、非秘密
  有效参数、Prompt 版本/哈希、开始/结束时间和状态；不得记录 API key。
- 每次模型返回并通过结构解析后立即追加 attempt；每次 case 状态改变后立即追加 state event。
- resume 以输入哈希、Prompt 版本和 profile 指纹为前置条件；不匹配则拒绝混用旧 checkpoint。
- 加载 JSONL 时允许忽略一次进程崩溃造成的末尾半行，但中间损坏必须失败并保留原文件诊断。
- `passed` case 的最终题干不可变且不再调用模型；默认 resume 只处理 pending/retryable/unresolved。
- unresolved 续跑必须显式使用 `--retry-unresolved`，并仍遵守总 candidate 上限；需要人工放宽上限时暂停确认。

### 5.11 发布合同

归档阶段固定为：

```text
reference/test/archive/07_question_reference_rewrite_v1_1_0/
```

至少保存：

- `rag_eval_llm_adjudicated_gold_115_v1.0.0.json`
- `rag_eval_llm_adjudicated_gold_115_manifest_v1.0.0.json`
- `question_reference_run_manifest.json`
- `question_reference_case_states.jsonl`
- `question_reference_rewrite_attempts.jsonl`
- `question_reference_validation_attempts.jsonl`
- `question_reference_changes.json`
- `question_reference_audit_findings.json`
- `question_reference_publication_check.json`

发布前置条件：

1. 115/115 均为 `passed`，`unresolved=0`。
2. 活动 v1.0.0 dataset 哈希仍等于 run 输入哈希和 manifest `files.clean_dataset.sha256`。
3. 字段级 diff 证明仅 `input.question_zh` 变化。
4. dataset ID、schema version、case ID 集合、顺序和 97/18 answerability 统计不变。
5. 已知代表 Q0041/Q0046/Q0047/Q0050/Q0073 均通过且题干显式标明目标论文或方法。
6. 归档目录不存在；若已存在，必须由显式 resume/verify 命令确认同一 run 和相同哈希，禁止覆盖未知资产。

发布顺序：

1. 在 run 目录生成候选 dataset/manifest 和 `publication-check.json`。
2. 创建新归档目录，将活动 v1.0.0 文件与完整真实审核记录复制进去并校验哈希。
3. 构造 v1.1.0 manifest：保持 dataset ID/schema version，更新 `dataset_version=1.1.0` 和 clean dataset 哈希，
   追加 question-reference provenance 与归档文件条目。
4. 使用同目录临时文件 + `os.replace` 原子替换活动 dataset，再替换 manifest。
5. 替换任一步失败时，从归档恢复两个活动文件，并把 run 标记为 `publication_failed`。

## 6. 纵向实施切片

### S0：基线刻画与合同测试落点

**目标**

先用测试固定当前错误和目标行为，避免删除 resolver 后只得到“测试没覆盖”的假成功。

**实施**

1. 阅读 `docs/backend-api.md`，记录 `/agent/search` 可选 `doc_ids` 的现有后端语义，确认本次无后端改动。
2. 在 `tests/pageindex_agent/test_context_resolution.py` 重写旧权威范围断言：
   - 删除“correction 必须继承单篇”“模型不能 broaden singular correction”“search 使用 active docs”这类产品
     行为测试。
   - 保留旧 `ResolvedTurnContext` 可序列化/可读取的兼容测试。
   - 新增旧 resolved context 不能缩小完整 scope 的失败先行测试。
3. 在 `test_retrieval_scenarios.py` 和 `test_unified_responses.py` 增加 `search.doc_ids`、document matches、node-only
   pagination 的目标合同测试。
4. 在 `test_checkpoint_store.py` 或新建 focused checkpoint 测试覆盖新旧 result set 恢复预期。

**验证**

先运行目标测试并记录预期失败列表，确认失败原因正是当前 active scope 门禁和 document handle 前缀，而非 fixture
错误。

**完成条件**

- 每项核心验收至少有一个行为测试落点。
- 测试不依赖真实 PageIndex 模型或外部 LLM。
- 当前代码下的预期失败被记录，既有无关测试仍通过。

### S1：移除独立语义 resolver 的权威主路径

**目标**

新研究轮次不再执行 regex/独立 LLM context resolution，完整 scope 直接进入研究上下文。

**实施**

1. 从 `AgentApplicationService.__init__`、`bootstrap.build_application` 删除 `context_resolver` 依赖。
2. 删除 `AgentApplicationService` 每轮 fallback/model resolve、验证和 `set_turn_context` 写入步骤。
3. 新 `TurnRequest` 的 `resolved_context` 留空；原始题干与公开历史不被重写。
4. `ResearchContext` 的工具 scope 属性只返回完整冻结 scope。
5. `_history_context` 可继续投影旧 turn 的 `resolved_context` 供诊断，但模型 prompt/tool schema 不把它解释为
   权限事实。
6. 调用图确认无生产调用后删除 `ModelAdapter.resolve_context` 及 `context_resolution.py`；若旧记录读取仍需
   helper，则只留下不参与主路径的兼容函数并加回归测试。

**测试**

- 多文档 scope + 旧历史 focus 单篇，search/inspect/read/locate 的合法 ID 仍是完整 scope。
- 新 turn 不调用 context resolver，不持久化新 resolved context。
- 旧 SQLite turn/RecentTurn 中的 resolved context 仍可加载和展示。
- 原始 `question`、public history 和 scope metadata 仍进入 `model_context()`。

**完成条件**

- 主研究调用链中不存在 pre-research 语义 provider 请求。
- 任意旧 active IDs 都无法改变 `RefRegistry.scope_doc_ids` 或工具 enum。
- Agent application、gateway history 和 recovery 相关测试通过。

### S2：新增 `search.doc_ids` 与 Agent 侧 scope 校验

**目标**

让主研究 LLM 明确选择完整 scope 或合法子集，且非法参数绝不离开 Agent 进程。

**实施**

1. 更新 `SearchArguments` 和动态 tool schema；strict wire 要求显式 `doc_ids=null`，内部省略仍兼容。
2. 在 `ResearchTools.search()` 开头解析 effective subset：
   - null/省略 -> 完整 scope；
   - 非空 list -> scope 顺序规范化；
   - 空、重复、非字符串、未知、scope 外 -> 模型可修正错误。
3. `_repair_details("search")` 返回完整 allowed `doc_ids`。
4. 只有校验通过后才调用 `view.search(query, effective_doc_ids)`。
5. `PageIndexResearchHTTPView` 继续接收非空 `Sequence[str]`；HTTP 测试确认请求 body 精确包含 effective subset。

**测试**

- null、字段省略、完整列表和合法子集。
- 空、重复、未知、scope 外、混合合法/非法列表。
- 非法参数下 Research view 调用次数为零。
- 修正详情只泄露当前 scope ID，不泄露 workspace 其他文档。
- 相同 query 不同 subset 可执行；相同 query 同一规范化 subset 被去重。

**完成条件**

- 工具 schema、Pydantic 合同和运行时校验三层语义一致。
- 后端始终收到明确非空列表。
- scope 外搜索无法通过 direct tool call、provider tool call 或恢复路径发生。

### S3：重构 SearchResultSet、document matches 与 node-only 分页

**目标**

论文命中向 LLM 提供规划信号，但不占 handle、首屏节点或 continuation 额度。

**实施**

1. `SearchResultSet` 增加 `effective_document_ids`，将 `ordered_document_hits` 的公开语义迁移为
   `document_matches`。
2. `total_hits`、`visible_hits`、`hits_after` 改为只计算 node hits；另提供 `document_match_count`。
3. `create_result_set` 注入有效 subset，并将去重 key 与 checkpoint 数据一起升级。
4. `_expose_result_page` 只遍历 node hits，删除 document handle 分支。
5. 首次结果追加无 handle `document_matches` 和分项 summary；continuation 只保存 node 下标。
6. `result_set_context` 投影 document matches 与已曝光 nodes，不投影隐藏 node。
7. checkpoint 恢复按 5.5 的兼容规则迁移或使旧 continuation 失效。

**测试**

- 十个 document hits + 多个 node hits 时，首屏 handle 全部是 candidate。
- `visible_top_k=N` 时首屏最多 N 个 node，document 数量不影响 N。
- HandleRegistry 使用量只增加 node 数量。
- continuation 从第 N 个 node 后继续，不重复 document matches 或旧 node。
- 隐藏 node 不出现在 `model_context()`。
- document match 不能传给 inspect/read/citation，因为不存在 handle。
- checkpoint round trip 保持 effective subset、document matches 和 node cursor。

**完成条件**

- search 首屏和 continuation 的唯一可操作对象是 reranked node hits。
- document matches 可见但不可操作。
- 既有 search-inspect-read 证据链和完整页文本读取不变。

### S4：Agent 集成回归与真实多文档 smoke

**目标**

用真实主模型与真实 PageIndex 路径证明新工具能力，不把 fake 单元测试扩大成真实结论。

**实施**

1. 新增 `scripts/agent_search_scope_smoke.py`，复用 `load_agent_config`、现有 workspace/Gateway 装配和本地论文，
   不复制 provider 配置。
2. smoke 使用至少三篇文档构造冻结 scope，运行三个场景：
   - 明确要求完整 scope 搜索；
   - 明确要求只在一个合法子集内继续搜索；
   - 尝试 scope 外 ID 的受控工具调用，验证后端未收到请求。
3. 从 attempt checkpoint/replay/debug trace 提取实际 search arguments、后端 doc IDs、document matches、node handles
   和一次完整页读取。
4. 真实模型不按指令选择预期 subset 时，将该场景报告为 `未知/模型未触发`，不伪造工具成功；工具层合同仍由自动化
   测试单独判定。

**验证证据**

- smoke run ID、profile/model、scope IDs、每次 search effective IDs。
- document matches 数量与 node handle 数量。
- 读取证据的 doc ID、revision 和物理页。
- scope 外尝试的模型修正错误及 Research view 零调用记录。

**完成条件**

- 自动化 Agent focused tests 全通过。
- 至少一次真实 full-scope search、一次真实 subset search、一次 node->page evidence read 成功。
- 未观察到 scope 外后端请求。

### S5：题干输入构建、结构化合同与 profile 适配

**目标**

在调用真实模型前，先证明 115 题输入完整、Prompt 数据最小且 provider 配置确实复用 Agent profile。

**实施**

1. 实现 dataset/manifest loader、输入哈希和严格结构校验。
2. 提取 answerable evidence 或 unanswerable closest context 的 target papers 与 quote。
3. 实现并测试 P01-P10 固定 alias map。
4. 定义 `RewriteDecision`、`ValidationDecision`、case state 和 run manifest Pydantic 模型。
5. `provider.py` 显式调用：
   - `load_agent_config()`；
   - `config.profile("opencode-deepseek-v4-flash")`；
   - `config.api_key("opencode-deepseek-v4-flash")`；
   - `OpenAITransport.complete(...)`。
6. Prompt 常量独立版本化并记录哈希；审核与验证使用不同 system/user prompt 和不同 schema name。

**测试**

- 115/115 输入完整，97/18 分类和 manifest 统计一致。
- 缺 paper、title、quote、duplicate case 或未知 alias 时 fail-fast。
- provider fake 断言 profile/base URL/model/wire API/credential env 来自 Agent config。
- 日志、run manifest 和异常文本不包含 API key。
- 非法结构化输出不能进入 candidate dataset。

**完成条件**

- 不启动 Agent/Gateway 即可构造全部审核输入。
- 没有 PDF/PageIndex 读取调用。
- 没有第二套 provider 配置或新密钥字段。

### S6：顺序两阶段状态机、有限重试与 checkpoint resume

**目标**

实现可中断、可审计、不会重复调用通过题的真实维护流程。

**实施**

1. CLI 提供：
   - `preflight`：配置、密钥、输入哈希和一次最小结构化请求检查；
   - `run`：按 dataset 顺序处理 pending case；
   - `status`：汇总 unchanged/rewrite/passed/retryable/unresolved；
   - `publish`：只执行离线 diff、归档和原子发布，不调用模型。
2. `workflow.run_case()` 对每个 candidate 使用新的审核调用和新的验证调用。
3. validator fail 的 issues 作为下一次审核的显式输入；最多三版。
4. 每次状态转换立刻写 JSONL；通过题 resume 跳过。
5. Ctrl+C、provider error、结构解析失败和磁盘写入失败均保留最后一个完整状态，不发布候选。

**测试**

- unchanged case 仍经过 validator 并通过。
- ambiguous case 经一版或多版 rewrite 后通过。
- validator 连续失败三版后进入 unresolved。
- 中断在 audit 后、validation 前或 case 通过后均可正确 resume。
- resume 不重复调用 passed case，输入/Prompt/profile 指纹变化时拒绝 resume。
- `publish` 在 unresolved>0 时返回非零且不改活动文件。

**完成条件**

- fake provider 下可重复运行完整 115-case 状态机。
- 任一失败都有限、有记录且不会产生半发布状态。
- 续跑只处理未完成或显式 unresolved case。

### S7：Dry-run 与真实 DeepSeek Flash 小样本验证

**目标**

在付费全量运行前验证 Prompt、schema、endpoint 和窄修改边界。

**实施与样本**

1. Dry-run 不调用 provider，只输出 115 题输入摘要、target papers、Prompt 字符数和预估调用上限。
2. 真实 smoke 至少包括：
   - 已知歧义：Q0041、Q0046、Q0047、Q0050、Q0073；
   - 至少 3 道本身自包含的 single-paper 题；
   - 至少 1 道 cross-paper 题；
   - 至少 1 道 unanswerable 题。
3. 人工只检查 smoke 证据是否符合既定规则，不直接编辑输出替代 validator。

**验收**

- 五道代表题候选明确指出 P05/P06/P09 或相应方法主体。
- 自包含题返回 unchanged 且逐字不变。
- cross-paper 题保留全部目标论文，不把比较题缩成单篇。
- unanswerable 题不被改成可回答问题。
- 没有答案、公式结果或额外结论泄漏到题干。
- 真实 endpoint 的结构化输出可被稳定解析；失败原样记为 `未知`，不切换 provider。

**完成条件**

- 至少一组真实 DeepSeek Flash 审核+独立验证闭环成功。
- Prompt 或 schema 问题在全量前修正并提升版本，旧 smoke checkpoint 不混入新版本。

### S8：真实 115 题全量运行与 unresolved 续跑

**目标**

获得 115/115 第一阶段和第二阶段真实模型记录，并收敛 unresolved。

**实施**

1. 新建 run ID，顺序运行全部 case；不启用并发。
2. 运行中定期用 `status` 报告 passed/retryable/unresolved，不修改活动 dataset。
3. 中断或限流后用同一 run resume；passed case 保持不可变。
4. 首轮结束后生成 `unresolved.json` 和 `audit-findings.json`。
5. 对仍可按 validator guidance 修正且未耗尽三版的 case 使用 `--retry-unresolved`；已耗尽或 gold 不足的 case
   请求人工判断。

**完成条件**

- 每个 case 都有审核和验证记录。
- 每个 case candidate 数 <= 3。
- 115/115 passed 时进入 S9。
- 任一 unresolved 时整体题干切片为 `部分通过` 或 `未知`，停止发布但保留全部 checkpoint。

### S9：v1.0.0 归档与 v1.1.0 原子发布

**目标**

只在真实全量通过后生成可恢复、可审计的新活动数据集。

**实施**

1. 生成 change list：case ID、原题、终题、decision、target paper、attempt count、validator verdict。
2. 运行字段级 deep diff 和全部统计/hash 护栏。
3. 创建 `archive/07_question_reference_rewrite_v1_1_0/` 并复制 v1.0.0、完整审核记录和发布检查。
4. 更新活动 manifest 到 v1.1.0，记录旧/新哈希、run ID、profile/model、Prompt 哈希和 archive 路径。
5. 原子替换活动 dataset/manifest，再重新读取验证 hash 与 115-case 合同。
6. 更新 `reference/test/README.md` 的 Active Files、版本说明、只改题干约束和归档阶段说明。

**测试与故障注入**

- unresolved 阻止发布。
- 非题干字段变化阻止发布。
- 活动 v1.0.0 输入 hash 漂移阻止发布。
- archive 目标已存在且来源未知时阻止发布。
- dataset 替换后 manifest 替换失败时可恢复两个 v1.0.0 活动文件。

**完成条件**

- 活动 dataset 为 v1.1.0，只有预期 question_zh diff。
- manifest hash 与实际文件一致。
- v1.0.0 可由 archive 完整恢复。
- 真实 run 的所有审计文件均存在且不含密钥。

### S10：统一验证与新 baseline 交接

**目标**

证明两个切片没有破坏仓库默认路径，并为后续 Ragas 诊断建立干净起点。

**验证顺序**

1. Agent focused tests。
2. question-reference focused tests。
3. 全部 `tests/pageindex_agent/` 和 `tests/evaluation/`。
4. `tests/backend/`，确认 Agent 改动未反向影响后端合同。
5. 仓库统一验证脚本。
6. Agent 真实 scope smoke 与 DeepSeek Flash 真实全量运行证据复核。
7. 可选重跑 115-case Ragas baseline，只报告变化和残留问题，不设门槛。

**完成条件**

- 自动化测试和统一验证命令通过。
- Agent 切片与题干切片分别有真实运行记录。
- 限制项明确保留：跨论文 recall、CP、拒答和 gold/FC 仍是后续议题。
- 新 baseline 的输入 dataset hash、Agent Git revision、model profile 和运行配置可追溯。

## 7. 测试矩阵

| 风险 | 主要测试文件 | 必须证明 |
|---|---|---|
| 旧解析结果收缩 scope | `test_context_resolution.py` | 旧 active IDs 不影响任何工具合法范围 |
| 搜索越权 | `test_retrieval_scenarios.py` | scope 外 ID 在 HTTP 前失败 |
| strict schema 语义偏差 | `test_unified_responses.py` | provider schema required+nullable，运行时仍支持 omitted/null |
| subset 传错 | `test_pageindex_http.py` | 后端 body 精确等于 effective subset |
| document hits 占 handle | `test_unified_responses.py` | 只有 node hits 创建 handle |
| continuation 泄漏隐藏节点 | `test_unified_responses.py` | node-only cursor，隐藏 node 不进 context |
| checkpoint 旧数据误恢复 | focused checkpoint test | 不恢复成收缩 scope 或错位 node cursor |
| 题干输入不足 | `test_question_reference_dataset.py` | 115 题 target paper/title/quote 完整 |
| 模型越界改写 | `test_question_reference_workflow.py` | validator fail、有限重试、无静默接受 |
| resume 重复付费 | `test_question_reference_workflow.py` | passed case 不重跑 |
| gold 被修改 | `test_question_reference_publish.py` | 非 question_zh diff 阻止发布 |
| 未完成即发布 | `test_question_reference_publish.py` | unresolved>0 必须失败 |
| 归档/替换损坏 | `test_question_reference_publish.py` | hash、原子替换和恢复路径有效 |

## 8. 验证命令

实现阶段统一把缓存和临时产物放入 `.local/`：

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:PYTHONPYCACHEPREFIX = ".local/runtime/pycache"
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"
$env:RUFF_CACHE_DIR = ".local/runtime/ruff-cache"
```

Agent focused：

```powershell
uv run --frozen pytest `
  tests/pageindex_agent/test_context_resolution.py `
  tests/pageindex_agent/test_retrieval_scenarios.py `
  tests/pageindex_agent/test_unified_responses.py `
  tests/pageindex_agent/test_pageindex_http.py `
  tests/pageindex_agent/test_checkpoint_store.py
```

题干维护 focused：

```powershell
uv run --frozen pytest tests/evaluation/test_question_reference_*.py
```

题干 dry-run、真实 smoke 和全量运行的目标 CLI：

```powershell
pwsh -File .\scripts\run_question_reference_rewrite.ps1 -Command preflight
pwsh -File .\scripts\run_question_reference_rewrite.ps1 -Command run -DryRun
pwsh -File .\scripts\run_question_reference_rewrite.ps1 -Command run -CaseIds Q0041,Q0046,Q0047,Q0050,Q0073
pwsh -File .\scripts\run_question_reference_rewrite.ps1 -Command run
pwsh -File .\scripts\run_question_reference_rewrite.ps1 -Command status -RunId <run-id>
pwsh -File .\scripts\run_question_reference_rewrite.ps1 -Command publish -RunId <run-id>
```

完整 Python 回归：

```powershell
uv run --frozen pytest tests/pageindex_agent/ tests/evaluation/ tests/backend/
```

仓库统一验证：

```powershell
pwsh -File .\scripts\verify_agent_workspace.ps1 -Reset -SkipBrowser
```

真实 smoke 不纳入默认 pytest，必须单独记录 run ID、模型和产物路径。若实现没有改变 UI，浏览器验证不是本次
核心验收条件。

## 9. 风险、失败处理与回滚

### 9.1 Agent 风险

- **严格 schema 不接受 optional**：线缆中使用 required+nullable，保持逻辑层 omitted/null 等价；若 provider
  连 nullable array 都不支持，暂停确认，不改变“null=完整 scope”的产品语义。
- **删除 resolver 影响旧会话**：保留 DTO/SQLite 读取兼容；只删除新轮次权威调用，不迁移或清空旧数据。
- **旧 checkpoint pagination 无法无歧义迁移**：使旧 continuation 失效并要求重新 search，不能猜 node 位置。
- **document matches 过多增加模型上下文**：最多沿用后端 top_k，并只投影安全短元数据；不以重新创建 handle
  解决。
- **真实 LLM 不主动使用 subset**：报告模型行为未知或不足，工具合同仍以真实 schema + 自动化校验为准；不在
  预处理层重新替模型选文档。

### 9.2 题干流程风险

- **DeepSeek Flash/endpoint 不可用**：保留 checkpoint，状态为 `未知`，不切换模型、不发布。
- **结构化输出不稳定**：记录 provider 原始错误摘要和有限重试；不能用手写固定 JSON 冒充真实审核。
- **模型进行文风润色**：validator 的 `referent_only_edit` 拒绝，下一版只接收结构化 issues。
- **答案泄漏**：validator 的 `no_answer_leakage` 和人工 smoke 拒绝；不通过的题进入 unresolved。
- **gold 不足以确认指代**：记录 audit finding/unresolved，请求人工判断；不修改 gold。
- **运行中断**：从最后完整 JSONL state 恢复，passed case 不重跑。
- **活动文件在 run 后被手工修改**：发布前 hash precondition 失败，重新建立输入基线，不覆盖。
- **发布中途失败**：从新 archive 恢复 v1.0.0 dataset/manifest；保留 failed publication 记录。

### 9.3 停止并请求人工判断

- 实现必须重新引入能收缩工具权限的独立语义 resolver。
- 某 case 三版后仍不能只靠语义指代编辑通过。
- 需要修改 gold、answerability、claims 或 evidence 才能让题目成立。
- 需要改变 DeepSeek Flash profile、endpoint、密钥或真实/替代实现边界。
- 发布需要覆盖一个无法确认来源的既有 archive stage。
- 真实 scope smoke 证明完整 scope 或 subset 参数仍无法到达后端，且修复需要改变已确认公共边界。

## 10. 每切片证据与交付清单

| 切片 | 代码/产物 | 自动化证据 | 真实证据 | 状态口径 |
|---|---|---|---|---|
| S0-S1 | resolver 主路径移除 | scope/history/recovery tests | 无额外真实调用 | 旧 context 不再权威 |
| S2 | `search.doc_ids` | schema、校验、HTTP zero-call tests | Agent full/subset smoke | 权限与策略能力通过 |
| S3 | result set/pagination | handle、continuation、checkpoint tests | smoke trace 中 node-only handles | 结果暴露通过 |
| S4 | scope smoke script/run | focused suite | 真实主模型 + PageIndex | Agent 切片最终状态 |
| S5-S6 | question-reference package/CLI | fake provider 状态机和发布护栏 | 无 | 流程实现就绪 |
| S7 | smoke run | schema/parser tests | DeepSeek Flash 小样本 | Prompt/endpoint 可用 |
| S8 | full run directory | 状态完整性检查 | 115 题真实两阶段记录 | passed 或 unresolved |
| S9 | v1.1.0 + archive stage | deep diff/hash/rollback tests | 真实 run 作为发布来源 | 题干切片最终状态 |
| S10 | 验证报告/new baseline metadata | 全仓测试与 verify script | 两类真实证据复核 | 整体结论 |

最终实施交付至少包括：

- Agent scope/search/result exposure 代码与 focused tests。
- `scripts/agent_search_scope_smoke.py` 及真实 run 记录。
- `evaluation/question_reference/` 维护模块、CLI、PowerShell 薄封装和确定性测试。
- `.local/agent-runs/question-reference-rewrite/<run-id>/` 的真实 115-case run。
- 全量通过时的 v1.1.0 活动 dataset/manifest 和 `archive/07_question_reference_rewrite_v1_1_0/`。
- 更新后的 `reference/test/README.md`。
- 分别报告 Agent 切片与题干切片的通过/部分通过/失败/未知，以及仍延期的 cross-paper、CP、拒答和 gold 问题。

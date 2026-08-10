# 研究 Agent 与双 Provider 统一 Responses 原子实施计划

状态：待实施，必须作为单一原子工作单元执行

日期：2026-08-05

对应规范：

- `docs/spec/26-8-5-research-agent-function-loop-evidence-spec-zh.md`
- `docs/spec/26-8-5-unified-responses-dual-provider-spec-zh.md`

稳定后端边界：`docs/backend-api.md`

## 1. 文档定位与原子交付规则

本计划是上述两份 Spec 的唯一实施计划。研究循环、检索结果集、证据账本、完整公开历史、OpenAI/
DeepSeek Responses、原生 replay、缓存、usage、视觉、持久化和开发调试时间线必须在同一个实施工作
单元内完成，不再拆成两份可以独立启动或独立交付的 Plan。

“原子实施”在本计划中的含义是：

1. 本计划是唯一的范围、排期和完成状态单位；
2. 第 7 节的内部阶段只用于依赖排序、调试和持续验证，不构成可单独验收或交付的子计划；
3. 一旦进入正式实施，不得在完成某个内部阶段后把该阶段标记为项目完成、合并为正式结果或转入其他
   功能开发；
4. 只有全部代码、迁移、自动化测试、两家官方 provider 真实 smoke、视觉路径、缓存/usage 观察、
   调试时间线和工作区检查同时通过，整份 Plan 才能标记 `passed`；
5. 任一核心场景为 `partial`、`failed` 或 `unknown`，整份 Plan 均保持未完成；
6. 内部可以保留便于恢复和审查的本地提交，但这些提交不是独立交付物，不得替代最终统一验收；
7. 若第 3 节前置条件不满足，则不开始正式代码改造；若实施中发现已确认核心假设不成立，则停止、保留
   未合并工作并请求人工判断，不通过降低验收标准形成“部分完成”。

本计划仍采用纵向阶段保持实现过程可运行，但“可运行”只用于降低集成风险，不改变整个 Plan 的原子
完成语义。

## 2. 总体目标与非目标

### 2.1 总体目标

完成后，系统必须同时具备：

- 正式研究循环只使用原生 function calls，不再以结构化 `Decision` 作为业务主路径；
- 简单问题直接研究，复杂问题按需维护 ResearchChecklist，不增加独立 Planner 或复杂度分类调用；
- 一次 PageIndex 搜索的完整候选池保存为 turn-local SearchResultSet，并能本地继续展开；
- 多个 SearchResultSet 和已暴露 Handle 可以并存，新搜索不批量失效旧结果；
- search、inspect 和 locator 只产生导航，文本 Observation 和派生视觉 Observation 才能引用；
- Observation 不可变，EvidenceLinked 独立，文本证据不静默截断；
- 视觉证据使用“原始视觉来源 + 结构化 finding”两阶段固化，图片只进入一次模型请求；
- complete、partial、insufficient、公开 outcome 和 lifecycle status 分离并由代码校验；
- 完整公开历史持续保留到当前模型容量边界，不使用最近 N 条窗口；
- OpenAI GPT-5.6 Luna 与 DeepSeek V4 Flash 使用同一个 provider-neutral 模型合同和同一套研究工具；
- 两家各自保留正确的原生 Responses replay、参数 allowlist、reasoning、status、usage 和错误语义；
- provider/model 在 turn 创建时冻结，失败后当前 turn 终止，不切换模型、不回退 Chat；
- 上下文使用统一稳定前缀、append-only replay 和动态尾部，以最大化两家缓存命中；
- 单请求动态边界、单 turn 900K/1M 累计输入边界、三次无进展和局部资源边界稳定收敛；
- 完整 Agent/provider/PageIndex 执行时间线进入既有 `.local/runtime/sessions.sqlite3`；
- 业务 `.local/runtime/agent/agent.db` 只保存会话、消息、公开进度、结果和 citations。

### 2.2 非目标

- 不修改 PageIndex HTTP contract、检索算法或后端默认向量/BM25/混合策略；
- 不让 PageIndex 保存 Agent 状态、判断充分性或生成答案；
- 不引入 QueryPlan、独立 Planner、多 Agent、模型投票或动态 provider 路由；
- 不在同一 turn 内切换 provider/model，也不迁移失败 turn 的原生 replay；
- 不维护 Chat Completions 作为 `pageindex_agent` 正式路径或透明 fallback；
- 不迁移或删除 `index_tree` Backend 自身的 Chat LLM 调用；
- 不启用 OpenAI built-in tools、server-side Conversations、`previous_response_id` 或 `store=true`；
- 不为 DeepSeek 增加独立 VLM、OCR 替代或视觉模型路由；
- 不在本阶段实现历史摘要、上下文压缩、跨 turn 研究检查点或生产级 retention；
- 不新建第二套 RAG、citation、Agent trace 数据库或计费系统；
- 不要求两家模型生成相同文本、工具轨迹、token 数或延迟。

## 3. 开始实施前的硬门禁

原子实施要求在修改正式代码前确认完成条件可达。以下任一项不满足时，不开始本计划：

### 3.1 规范与范围

- 两份 2026-08-05 Spec 保持当前已确认语义；
- PageIndex/Agent 模块边界和 `docs/backend-api.md` 不需要修改；
- complete/partial/insufficient、证据资格、完整历史和 provider 生命周期没有待确认冲突；
- 本计划被确认为唯一实施入口，旧的两份独立 Plan 不再使用。

### 3.2 环境与外部服务

- 可通过 `.env.local` 或等价本地方式取得官方 OpenAI 与官方 DeepSeek API key；
- OpenAI 官方验收请求能够发送到 `https://api.openai.com/v1`；
- DeepSeek 官方验收请求能够发送到 `https://api.deepseek.com`；
- 目标模型和 Responses 能力仍与 Spec 一致；若官方能力变化影响共同合同，必须先回到人工确认；
- PageIndex Backend 能在本地启动，并已有至少一份可重复使用的受控测试文档；
- `.local/runtime/sessions.sqlite3` 和 `.local/runtime/agent/agent.db` 所在目录可写；
- 不读取、输出或提交 API key，真实原始响应只进入本地调试库。

第三方 `openai-compatible` 代理不能替代官方 OpenAI 门禁。缺少任一官方 key 时，本计划不能以
`unknown` 状态启动后再宣称原子完成。

### 3.3 代码与测试基线

- 记录当前 `git status`，识别并保留用户已有改动；
- 使用独立 `.local/runtime/pytest-*` 路径运行相关基线测试；
- 若基线存在与本计划无关的失败，先分类并由用户决定是否处理；
- 现有业务数据库若包含有价值会话，迁移必须在副本 fixture 上先验证，不能删除或重建用户数据库；
- 权限受限的旧 pytest 目录不删除、不接管。

### 3.4 开始判定

只有 3.1 至 3.3 全部通过，才进入第 7 节正式实施。前置检查的安全摘要进入实施记录，密钥和原始
provider 内容不进入 Git。

## 4. 当前基线与目标差距

| 区域 | 当前实现 | 原子完成后的目标 |
| --- | --- | --- |
| 模型循环 | `ResearchTurnRunner` 调用 `session.decide()` 并消费 `Decision` | `next_step()` 返回 `ModelStep.function_calls` |
| 模型 transport | `openai_transport.py` 同时承载 Responses/Chat，`ProviderReply` 信息不足 | 唯一 Responses 主路径，完整 status/items/usage/error 投影 |
| replay | 每轮重建 user JSON，未完整回放 reasoning/function/output | provider session 内原生 append-only item replay |
| 工具 DTO | 通用 ToolCall，终止动作嵌在 Decision | 每个函数独立 strict DTO，控制/研究/终止互斥 |
| 研究状态 | 每轮投影完整 handles/observations 等快照 | TurnEnvelope 冻结，事件和增量 append-only |
| 研究覆盖 | 无正式答案覆盖清单 | 可选 ResearchChecklist，不包含执行步骤 |
| 搜索 | 未形成正式完整候选池；新搜索失效旧候选 | 不可变 SearchResultSet、多结果集、本地 continue |
| evidence | Observation 可变，文本投影存在 `text[:N]` | EvidenceLedger 不可变、分片完整、EvidenceLinked 多对多 |
| 视觉 | attachment 存在，但无派生 finding 证据层 | 原始视觉来源 + `record_visual_findings` |
| 最终化 | answered/insufficient 与生命周期容易混用 | research status、outcome、lifecycle 三轴分离 |
| 历史 | `recent_completed_turns(max_turns, max_chars)` | 自会话开始的完整公开历史，满容量则拒绝新 turn |
| 资源 | max actions/tool/vision 总次数 | 动态 token、900K/1M、三次无进展和局部边界 |
| profile | `provider=openai` 可以指向 `https://tkapi.pw/v1` | official OpenAI/DeepSeek 与 compatible proxy 明确分类 |
| reasoning | effort 可空，context 语义未区分 | fast/balanced/deep；OpenAI all_turns，DeepSeek 省略 |
| usage/cache | usage 过度简化，动态内容破坏稳定前缀 | 完整 nullable usage、统一缓存布局和命中率数据 |
| 调试 | Backend 已写 sessions DB，Agent 模型事件未接入 | 同一 session/turn 下完整 Agent/provider/Backend 时间线 |

## 5. 统一架构与数据合同

### 5.1 模块边界

```text
Application
    |
    v
ResearchTurnRunner
    |  ModelStepInput / ModelStep
    v
ModelTurnSession port
    |
    v
Provider Responses session / transport
    |
    +-- OpenAI official
    +-- DeepSeek official
    `-- explicit openai-compatible profile

Research tools
    |
    v
PageIndexResearchView
    |
    v
PageIndex HTTP identity/navigation/evidence API
```

- Research 负责研究状态、工具执行、充分性判断入口、evidence 和最终化；
- Provider adapter 负责 wire、原生 replay、status、reasoning、usage、cache 和 transport 重试；
- Application 负责完整公开历史、turn 生命周期和业务持久化；
- PageIndex 继续只负责 identity、revision、navigation 和 evidence；
- Session Observability 是被动调试记录，不驱动 Graph、不恢复 turn、不改变 evidence 资格。

### 5.2 Provider-neutral 模型合同

新增 `pageindex_agent/model_contracts.py`：

```text
ModelOperation = research | visual_finding | finalization | protocol_repair
ProviderResponseStatus = completed | incomplete | failed

ModelFunctionCall:
  call_id
  name
  arguments

ModelToolOutput:
  call_id
  name
  result                 # 已通过 ToolResult DTO 校验的完整安全对象

ModelUsage:
  input_tokens
  output_tokens
  total_tokens
  reasoning_tokens?
  cache_read_tokens?
  cache_write_tokens?
  cache_miss_tokens?

ModelStepInput:
  operation
  tool_outputs[]         # 只包含本次新增结果，保持原调用顺序
  state_events[]         # 只包含本次新增控制和进度事件
  temporary_images[]     # 只用于一次 visual_finding 请求
  must_finalize

ModelStep:
  status
  function_calls[]
  output_text?           # 仅协议诊断，不能成为第二条 Decision 路径
  incomplete_reason?
  request_id?
  usage
  failure?
```

最终 `ModelTurnSession` port 只保留：

```text
next_step(step_input: ModelStepInput) -> ModelStep
set_retry_callback(callback)
close()
```

Session 创建时冻结 TurnEnvelope、profile、tool catalog 和稳定 prompt/schema 版本。Research 不读取
provider 原生 items；Provider 不读取 Research registry 的内部容器。

### 5.3 TurnEnvelope 与公开历史

`TurnEnvelope` 在 turn 创建时冻结：

```text
turn_id / conversation_id
question
public_history[]
scope: doc_id + document_revision
capabilities
provider / model
protocol / prompt / tool schema versions
```

完整公开历史只包含按原顺序保存的 user/assistant 业务消息、最终回答、澄清和公开 citations。它不包含
前一 turn 的 reasoning、function replay、SearchResultSet、Observation 正文、图片或调试事件。

当前阶段不滚动裁剪、不摘要、不压缩。新 turn 创建前若完整历史、当前问题和必要输出余量放不进冻结
模型的实际上下文窗口，则返回 `context_capacity_exhausted`，且不创建 running turn。

### 5.4 ResearchChecklist

ResearchChecklist 是可选答案覆盖清单，不是 QueryPlan：

```text
ResearchChecklist:
  checklist_id
  version
  items[]

ResearchItem:
  research_item_id
  question
  priority = required | supporting
  evidence_requirement
  supersedes[]
```

- 简单问题不创建清单；
- 软目标 2 至 6 项，硬上限 8 项；
- 不包含工具、query、node/page、Handle、调用顺序或预设答案；
- `manage_research_checklist` 必须单独调用；
- 修订必须由新 ToolResult、Observation、范围变化或能力阻塞触发并产生真实结构变化；
- 版本只追加，已有证据关联的项目不能静默删除；
- 换 query、翻页或 continue 不产生新版本。

### 5.5 SearchResultSet、Continuation 与 Handle

一次 `/agent/search` 完整响应形成不可变 SearchResultSet：

```text
search_result_set_id
source_call_id
query / objective
scope_fingerprint
mode_used / warnings / diagnostics
ordered_document_hits
ordered_node_hits
visible_page_size
```

- 完整候选顺序保存在 Agent 本地和调试时间线；
- 首次只暴露后端推荐前缀，未暴露候选不进入模型上下文、不创建 Handle；
- 暴露位置通过 `SearchResultPageExposed` 事件记录，不修改结果集；
- 相同规范化 query + 冻结 scope 复用已有结果集，不重复调用 PageIndex；
- 新搜索不失效旧结果集或其可用 Handle；
- 所有继续读取使用一次性 opaque `continuation_id`；
- SearchResultSet 的 `continue_result` 只访问本地状态，不再次搜索；
- 模型不接触 cursor、offset、page size、向量/BM25/混合、reranker 或内部 top-k。

Agent HTTP client 中未进入请求体的 `top_k` 形参必须删除。后端继续使用当前默认
`mode=auto`、`bm25_union_top_k=0`，检索策略不属于本计划改动范围。

工具与后端能力固定映射：

| 模型工具 | Agent 行为 | PageIndex 能力 | 结果资格 |
| --- | --- | --- | --- |
| `search` | 创建 SearchResultSet、暴露首批候选 | `POST /agent/search` | 导航，不可引用 |
| `continue_result` | 本地展开结果集或消费保存的后端 cursor | 搜索结果集无 HTTP；其他类型按令牌调用 | 导航，不可引用 |
| `inspect` | 展示 descriptor/tree/node guide | descriptors、`/agent/tree*` | 导航，不可引用 |
| `locate_page` | 把节点定位为 evidence refs | `/agent/evidence/refs` | locator，不可引用 |
| `read_text` | 读取有界文本并创建 Observation | evidence lines/parsed pages | 文本 evidence，可引用 |
| `view_page` | 创建原始视觉来源和 attachment | rendered pages | finding 后可引用 |
| `view_asset` | 创建原始视觉来源和 attachment | extracted assets | finding 后可引用 |
| `record_visual_findings` | 创建派生视觉 Observation | 无后端调用 | 视觉 evidence，可引用 |
| `manage_research_checklist` | 创建或修订覆盖清单 | 无后端调用 | 控制状态 |
| `submit_answer` | 校验并结束 turn | 无后端调用 | 最终化 |
| `request_clarification` | 校验并结束 turn | 无后端调用 | 最终化 |

`objective` 和 `research_item_ids` 是 Agent 元数据，不进入 PageIndex HTTP body。PageIndex batch 返回的
原始顺序和 per-item error 必须保留。`stale_revision` 使相关 ResultSet、Handle、continuation 和
Observation 失效，并终止当前冻结 revision 的 turn。

### 5.6 EvidenceLedger 与证据资格

Observation 是不可变记录：

```text
observation_id
source_kind
source_ref
content
content_hash
created_call_id
parent_observation_id?
metadata
attachment_refs
```

研究项与证据通过独立事件关联：

```text
EvidenceLinked(observation_id, research_item_id, source_call_id)
```

证据规则：

- search、continue、inspect、locator、caption、visual summary 和 Handle 只能导航，不可引用；
- `read_text` 创建文本 Observation；
- Markdown 使用精确 line range，PDF 使用物理页或稳定页面块；
- 超长内容拆为多个 Observation，记录 `part_index/part_count` 并返回 continuation；
- 禁止在上下文投影中静默 `text[:N]`；
- 完整有界正文只在 Observation 创建 ToolResult 中出现一次，之后只追加 ID、关联和进度；
- 视觉原始来源必须经过结构化 finding 才能支持具体文档 claim；
- direct/inference 只引用当前 turn 合格 evidence IDs；history recall 只引用公开历史 message IDs；
- inference 必须使用推断语气。

文本 Observation 按 `source_kind + exact source_ref` 去重；派生视觉 finding 按
`parent_observation_id + content_hash + finding_type` 区分，不能因为来自同一页面而只保留第一条。

### 5.7 视觉证据固化

第一阶段 `view_page`/`view_asset`：

- 获取并校验图片；
- 创建 `rendered_page`/`asset` 原始视觉来源 Observation；
- 登记 attachment 和 revision-bound source_ref；
- 把图片作为下一模型步骤的一次性动态输入。

第二阶段 `record_visual_findings`：

```text
source_observation_id
research_item_ids
findings[]:
  finding_type = transcription | description | inference
  text
  location_hint
```

只有当前 turn 中确实展示给当前模型的视觉来源可固化。每条 finding 生成派生 Observation，继承父
source_ref，最终 citation 解析到原始页面或资产。finding 固化后，后续常规模型请求不再发送原图，只
追加 finding、source_ref 和 function linkage。

OpenAI 视觉 profile 暴露视觉工具；DeepSeek 非视觉 profile 不暴露、不接受、不执行视觉工具。

### 5.8 函数调用与最终化

工具分为：

| 类别 | 工具 |
| --- | --- |
| 控制 | `manage_research_checklist`、`record_visual_findings` |
| 研究 | `search`、`continue_result`、`inspect`、`read_text`、`locate_page`、`view_page`、`view_asset` |
| 终止 | `submit_answer`、`request_clarification` |

调用规则：

- 一个响应最多执行前三个相互独立的研究 calls；
- 按模型返回顺序串行执行；
- 依赖 sibling 新 ID/Handle/Observation/continuation 的调用返回
  `dependency_requires_next_decision`；
- 超出三个的调用返回 `tool_call_limit`；
- 控制和终止工具必须单独出现；
- 被拒绝调用仍保留原 call ID 并产生确定性 ToolResult；
- 成功终止调用直接结束 turn，不生成 function output 或额外 provider 请求；
- 终止校验失败才返回 ToolResult，允许同 provider 在边界内修正；
- 普通 assistant 文本、未知工具、半截参数和空输出是协议错误，不恢复为 Decision。

`submit_answer` 使用：

```text
research_status = complete | partial | insufficient
answer_blocks[]
research_item_dispositions[]
limitations[]
missing_aspects[]
```

研究项处置为 `supported | conflicted | insufficient`：

- complete：所有 required 项 supported 或 conflicted，冲突被准确报告；
- partial：至少一个有意义且有合格来源的 AnswerBlock，但仍有 required 项 insufficient；
- insufficient：无法形成有意义的文档答案或历史回顾答案；
- 未尝试 required 项不能直接标记 insufficient 提前结束；只有 must-finalize、硬资源边界或明确能力
  阻塞时，才可随客观 stop reason 收敛为不足；
- 没有清单的简单问题按 AnswerBlock 和 missing aspects 校验，不创建虚假单项清单。

代码维护的客观研究进度只使用：

```text
unattempted | attempted_no_evidence | candidate_evidence | blocked
```

代码记录调用、候选、Handle、Observation、EvidenceLink 和公开错误，但不根据证据数量自行推断
supported/conflicted/insufficient，也不增加第二个 LLM 评审语义充分性。纯 history recall 可以在没有
Observation 时为 complete，但必须引用冻结公开历史中的 message IDs。

状态映射：

| 终止结果 | lifecycle_status | outcome | research_status |
| --- | --- | --- | --- |
| complete | completed | answered | complete |
| partial | completed | answered | partial |
| insufficient | completed | insufficient_evidence | insufficient |
| clarification | completed | clarification_required | null |
| provider/内部失败 | failed | null | null |

### 5.9 Provider replay 与 capability

同一 turn 同时维护：

- provider-native replay：只存在于 ModelTurnSession 内存和本地调试时间线；
- provider-neutral events：function calls、ToolResult、证据和控制状态，用于 Research 校验与调试。

OpenAI：

- 官方 profile 必须指向 `https://api.openai.com/v1`；
- 发送 `store=false`；
- 回放所有 replay-safe `response.output` items，包括适用的 encrypted reasoning；
- 显式使用 `reasoning.context=all_turns`；
- function outputs 按 call 顺序追加；
- 支持图片、稳定 prompt cache key 和经真实数据验证的 cache breakpoint。

DeepSeek：

- 官方 profile 必须指向 `https://api.deepseek.com`；
- 不发送 `store`、`previous_response_id`、`reasoning.context`、OpenAI cache 或 safety 参数；
- 回放实际支持的明文 reasoning、function calls 和 outputs；
- 不发送图片，不伪造 OpenAI reasoning items；
- 使用服务端自动前缀缓存。

非官方 OpenAI base URL 必须标记为 `openai-compatible`，独立验收，不能替代官方结果。当前
`config/agent.toml` 中指向 `https://tkapi.pw/v1` 的 profile 必须修正身份。

reasoning 语义档位初始映射固定为：

| 语义档位 | 使用位置 | OpenAI | DeepSeek |
| --- | --- | --- | --- |
| `fast` | 常规研究步骤、协议修复 | `low` | `low` |
| `balanced` | finalization、一般复杂综合 | `medium` | `high` |
| `deep` | 仅代表性评测证明有收益后启用 | `high` | `max` |

不得把 effort 留空依赖 provider 默认。`deep` 默认关闭；启用必须在同一原子实施记录中保留质量、延迟
和 token 对比证据。

### 5.10 稳定上下文、缓存与资源边界

每次模型请求按固定顺序组织：

1. L0：稳定 Agent 规则、工具定义、终止 schema、协议版本；
2. L1：冻结 scope/revision/capabilities 和完整公开历史，当前问题在末尾；
3. L2：当前 turn 的 provider output、function calls、ToolResult 和增量状态事件；
4. L3：动态 token/no-progress/must-finalize/stop reason 和一次性图片。

固定工具/schema 顺序、字段顺序、空值处理和序列化必须稳定。时间戳、turn/request ID、usage、缓存
统计和动态 budget 不进入稳定前缀。

`prompt_cache_key` 由 model、prompt、tool、capability 和 schema 版本组成，不包含问题、文档名、
turn ID、request ID、时间戳或直接身份。缓存命中率按
`cache_read_tokens / input_tokens` 计算，不按“发生过命中”的请求数量计算。provider 不提供字段时保存
null，不伪造为 0。

动态边界：

```text
continue_research_limit = context_window - max_output_tokens - protocol_margin - finalization_margin
hard_input_limit       = context_window - max_output_tokens - protocol_margin
turn_input_soft_limit  = 900_000
turn_input_hard_limit  = 1_000_000
unknown_image_reserve  = 8_000 input tokens / image
```

初始 operation 输出和余量配置：

| 配置 | 初始值 | 说明 |
| --- | --- | --- |
| research `max_output_tokens` | 8,192 | 多 function calls 和常规研究动作 |
| visual_finding `max_output_tokens` | 8,192 | 结构化 transcription/description/inference |
| finalization `max_output_tokens` | 16,384 | 多 AnswerBlock、limitations 和 research dispositions |
| protocol_repair `max_output_tokens` | 4,096 | 只修复协议，不重新研究 |
| `protocol_margin_tokens` | 8,192 | 请求编码和估算误差余量 |
| `finalization_margin_tokens` | 32,768 | 为最后一次完整 finalization 保留的输入空间 |

所有值必须为正且不超过冻结模型的官方限制。capture 和代表性 smoke 可以在本次原子实施内降低这些
初始值，但不能留空、静默使用 provider 默认或在两家业务层维护不同算法；调整结果必须进入验收记录。

局部资源初始值继续使用：

| 边界 | 初始值 | 语义 |
| --- | --- | --- |
| 单响应独立研究 calls | 3 | 超出部分返回 `tool_call_limit` |
| PageIndex batch items | 3 | 保留输入顺序和逐项错误 |
| 单 evidence chunk | 12,000 chars 目标上限 | 分片并返回 continuation，禁止截断 |
| 单 attachment bytes | 8,000,000 | 超限明确 blocked/error |
| 单次 attachment 数量 | 4 | 只限制一次请求资源，不限制整个 turn 次数 |
| PageIndex/model timeout | 300 seconds | 超时显式失败，有界重试仅适用于 provider 临时错误 |
| 连续无进展 | 3 steps | 进入 must-finalize |

- 达到 continue/900K soft 边界后进入 must-finalize；
- 达到单请求或 1M hard 边界且无法再调用模型时，由代码形成 context-limit insufficient；
- 缓存命中 token 仍计入输入和累计值；
- 连续三次没有新增候选页、可操作 Handle、Observation、EvidenceLink 或有效状态变化时进入
  must-finalize；
- 不使用整个 turn 的工具或视觉总次数；
- batch、证据分片、attachment 字节、HTTP timeout、重复调用和 continuation 一次性仍独立有界。

### 5.11 业务持久化与调试时间线

`.local/runtime/agent/agent.db` 保存：

- conversation、turn、user/assistant message；
- lifecycle、outcome、research status；
- 公开 progress、limitations、stop reason；
- final citations。

`.local/runtime/sessions.sqlite3` 完整保存：

- TurnEnvelope、模型步骤和协议修复；
- provider 逻辑请求、原始 response items、reasoning 和原生 replay；
- function calls、call IDs、ToolResult 和 outputs；
- Checklist、SearchResultSet、continuation、Handle、Observation、EvidenceLinked 和 ProgressDelta；
- PageIndex HTTP 时间线、错误、usage、重试和延迟；
- 原始视觉 bytes、模型视觉输入和结构化 finding；
- stop reason 和失败状态。

调试库按原始业务内容保存，不做业务内容脱敏，但 API key、Authorization、Cookie 和鉴权 header 永不
写入。调试库只写不读，不作为 checkpoint、恢复输入、模型上下文或 evidence 来源，也不自动清理。

## 6. 文件影响与最终所有权

| 文件 | 原子实施中的最终改动 |
| --- | --- |
| `pageindex_agent/model_contracts.py` | 新增 ModelStep/Input/Usage/Failure provider-neutral DTO |
| `pageindex_agent/ports.py` | 最终只暴露 `next_step()`；完整公开历史 repository port；删除旧 decide port |
| `pageindex_agent/research/contracts.py` | 独立工具参数 DTO、ToolResult、终止 DTO、研究项处置；删除 Decision 主合同 |
| `pageindex_agent/research/state.py` | TurnEnvelope、Checklist、ResultSet、Continuation、Handle、EvidenceLedger、Progress/Control |
| `pageindex_agent/research/tools.py` | 结果集、本地 continue、文本分片、视觉 finding 和稳定错误 |
| `pageindex_agent/research/graph.py` | 原生 function-call 调度、互斥、串行执行、no-progress 和最终化 |
| `pageindex_agent/research/prompts.py` | 稳定工具/证据/终止语义，不再要求 Decision JSON |
| `pageindex_agent/domain.py` | 完整 public history、research_status、容量错误和最终公开事实 |
| `pageindex_agent/application.py` | 完整历史、容量预检、turn 生命周期和最终持久化 |
| `pageindex_agent/infrastructure/model_adapter.py` | turn-local Responses session、原生 replay、status/error/usage 投影 |
| `pageindex_agent/infrastructure/openai_transport.py` | Responses-only SDK/HTTP transport 和 provider allowlist；必要时准确重命名 |
| `pageindex_agent/infrastructure/pageindex_http.py` | 删除无效 `top_k`，保持后端请求合同不变 |
| `pageindex_agent/infrastructure/sqlite_repository.py` | 完整历史查询、research_status 幂等迁移 |
| `pageindex_agent/config.py` | profile capability、context/output/effort 校验；删除旧窗口和全 turn 动作预算 |
| `config/agent.toml` | official/compatible 分类、Responses-only profiles、删除旧运行配置 |
| `pageindex_agent/bootstrap.py` | 装配唯一 active Responses session 和 trace writer |
| `pageindex_agent/trace.py` | 使用既有 SessionStore 写 Agent/provider/research 事件 |
| `index_tree/observability/session_store.py` | 仅在现有入口不足时增加最窄通用写入入口，不改变 Backend API |
| `tests/pageindex_agent/` | 扩展现有合同、循环、检索、证据、视觉、历史、配置和持久化测试 |
| `tests/backend/test_session_observability.py` | 验证 Agent 事件复用既有 SessionStore |
| `scripts/` | 仅在无现成入口时增加可重复双 provider smoke 脚本 |

不得修改 `docs/backend-api.md`、PageIndex 公开 DTO 或 Backend Chat LLM 工作负载。

## 7. 单一原子实施顺序

以下阶段必须按顺序在同一工作单元内连续完成。每阶段的局部测试是继续下一阶段的 gate，不是独立交付
完成条件。

### 阶段 1：统一合同、状态事件与 scripted session

目标：先固定 Research 与 Provider 之间唯一语义边界，避免 wire 形状反向控制业务状态。

实施任务：

- 新增 `model_contracts.py`；
- 为控制、研究和终止工具新增独立 strict 参数 DTO；
- 新增 TurnEnvelope、ResearchChecklist、SearchResultSet、ContinuationRegistry、EvidenceLedger、
  ResearchProgressDelta、ReplayLog 和 ControlState 的不变量；
- 在 ModelTurnSession 中加入 `next_step()`；
- 建立 scripted/capture session，支持 function calls 和有序 ModelToolOutput；
- 校验重复、遗漏、未知 call ID 和错误 ToolResult；
- 暂时保留旧 `decide()` 只供尚未切换的 Graph 测试，禁止新代码依赖。

局部验证：

- TurnEnvelope 和不可变状态不能原地修改；
- DTO 拒绝未知字段和非法互斥组合；
- scripted `search -> read_text -> submit_answer` 的模型步骤可以表达；
- provider 原生类型不进入 Research state。

继续 gate：合同测试全部通过，旧 Demo 仍可运行。

### 阶段 2：SearchResultSet、Continuation 与 Handle 生命周期

目标：完整保存一次搜索的候选池，并在不重复调用后端的情况下按需展开。

实施任务：

- 删除 Agent search client 无效 `top_k`；
- 保存完整 PageIndex search response 和有序 diagnostics；
- 首次只暴露后端推荐前缀；
- 实现 SearchResultPageExposed 和一次性 continuation；
- `continue_result` 对搜索结果集只读取 Agent 本地状态；
- 支持多个结果集并存；
- 同 query/scope 复用已有结果集并记 no-progress；
- 新搜索不失效旧候选 Handle；
- stale revision 终止当前 turn。

局部验证：

- `/agent/search` 请求体无 top_k；
- continue 后端 search 调用次数仍为 1；
- continuation consumed/expired/cross-turn/stale 全部拒绝；
- 未暴露候选无 Handle、无模型上下文；
- 两个结果集互不覆盖。

继续 gate：RLF-S3 的 scripted 场景通过。

### 阶段 3：不可变证据、文本分片与最终化合同

目标：建立完整、不可静默截断、可精确引用的文本证据路径。

实施任务：

- 把 ObservationRegistry 升级为不可变 EvidenceLedger；
- 增加 content hash、created call ID、parent observation 和附件引用；
- 新增 EvidenceLinked 多对多事件；
- Markdown/PDF 使用稳定分片和 evidence continuation；
- 删除 `text[:max_text]` 投影；
- 实现 navigation/evidence 资格隔离；
- 实现 AnswerBlock、research item dispositions、complete/partial/insufficient 和状态映射校验；
- 实现 no-match 与“文档未披露”的语义隔离。

局部验证：

- 超长证据无静默丢字并可完整继续；
- 相同文本 source 去重，不同分片或 finding 不错误合并；
- navigation ID 不能引用；
- partial 至少有一个有意义且有来源的答案块；
- insufficient 具有真实研究轨迹、阻塞或 stop reason；
- conflict 引用双方证据；
- citation source_ref 与模型实际收到的内容一致。

继续 gate：RLF-S4、RLF-S5 的 scripted 文本路径通过。

### 阶段 4：正式原生函数研究循环

目标：把 Research Graph 从 Decision 主路径切换到 ModelStep.function_calls。

实施任务：

- 注册全部 strict function tools；
- 实现控制/研究/终止分组和互斥；
- 实现最多三个独立研究 calls、保序串行和 sibling 依赖拒绝；
- 被拒绝调用生成确定性 ToolResult；
- 成功终止直接结束，失败终止返回 ToolResult；
- 实现 ResearchChecklist 创建/修订触发条件；
- 普通文本和未知函数进入有界协议修复；
- 正式 Graph 切换后删除 Research 中的 Decision DTO、FinalAnswer 旧包装和旧 Graph 分支；
- 保持 provider adapter 的过渡 decide 入口，待真实 Responses 合流后最终删除。

局部验证：

- 简单问题不创建 checklist；
- 复杂问题创建并正确关联 2-6 个研究项；
- 控制/终止混合调用不产生部分执行；
- sibling 依赖和第四个调用得到正确 error output；
- ToolResult 顺序与 call ID 精确；
- 终止成功无额外模型步骤；
- complete/partial/insufficient/clarification 映射正确。

继续 gate：provider-neutral Research 主路径完全通过，但此时不能宣称真实 provider 已完成。

### 阶段 5：Profile、唯一 Responses 装配与调试入口

目标：在真实 provider 调用前完成能力校验、官方身份和完整事件记录基础。

实施任务：

- 扩展 ModelProfile：provider、context window、operation output limits、effort map、vision、cache mode；
- 支持 `openai | deepseek | openai-compatible`；
- 修正 `tkapi.pw` profile 身份，增加明确官方 profiles；
- 冻结 `wire_api=responses`，移除 Agent 正式 Chat fallback 和重复 Chat profile；
- 在 bootstrap 创建 turn 时冻结 profile 和 capability；
- 扩展 `pageindex_agent/trace.py`，复用 RequestTrace/SessionStore；
- 建立安全事件过滤，阻止 key、Authorization、Cookie 和鉴权 header；
- 调试写入失败形成明确开发诊断。

局部验证：

- official provider 与 endpoint 不匹配时启动失败；
- DeepSeek vision/OpenAI-only capability 冲突提前失败；
- active profile 改变不影响已创建 turn；
- Responses 失败不会调用 Chat 或另一 profile；
- Agent 事件能进入现有 sessions DB，agent.db 不接收原始 payload。

继续 gate：官方/代理身份和 trace 基础合同通过。

### 阶段 6：OpenAI 与 DeepSeek 原生 replay、status、usage 和重试

目标：两家官方 provider 都能消费真实多步 function outputs 并继续研究。

OpenAI 实施：

- Responses request allowlist；
- `store=false`、`reasoning.context=all_turns`；
- 保存有序 `response.output` replay-safe items 和 encrypted reasoning；
- 按 call 顺序追加 function outputs；
- 解析 completed/incomplete/failed、refusal、filter、截断、request ID 和 usage。

DeepSeek 实施：

- 独立 Responses allowlist；
- 省略 store/state/reasoning context/OpenAI cache/safety/image 参数；
- 回放 DeepSeek 支持的 reasoning/function/output items；
- 归一化 status、request ID、usage、cache hit/miss 和错误。

共同实施：

- fast/balanced/deep effort 映射和各 operation 明确 max output；
- function outputs 必须位于任何新 message/图片之前；
- 非重试错误、临时错误、jitter 和 Retry-After；
- 工具执行开始后不允许通过模型重试重复执行；
- 重试耗尽后当前 turn lifecycle=failed，不产生正常 outcome；
- provider request/response/reasoning/replay/usage 全部进入 sessions DB；
- 删除 adapter/port 中过渡 `decide()` 和 Decision repair 入口。

局部验证：

- 两家 capture 请求字段、顺序、call ID 和原生 replay；
- OpenAI 总有 store=false/all_turns，DeepSeek 总无这些字段；
- incomplete/failed/截断不变成成功；
- usage 不可用字段为 null；
- provider replay 不进入 Graph、公开 DTO 或 agent.db；
- 两家各完成一次官方多步文本 smoke。

继续 gate：OpenAI 和 DeepSeek 官方文本多步 replay 都通过。任一 key、endpoint 或模型不可用时，整份
Plan 停止为未完成，不用代理替代。

### 阶段 7：视觉来源、结构化 finding 与一次性图片

目标：完整打通 OpenAI 真实视觉 evidence，同时保证 DeepSeek 明确非视觉降级。

实施任务：

- `view_page`/`view_asset` 创建原始视觉来源和 attachment；
- 记录图片确实展示给当前 model step；
- 实现 `record_visual_findings` 和派生 Observation identity；
- citation 解析到父页面/资产；
- OpenAI 在全部 function outputs 后追加 temporary image；
- finding 完成后的常规请求不再发送原图；
- DeepSeek 工具目录和 transport 同时拒绝视觉；
- 原始 bytes 只进入本地调试时间线。

局部验证：

- 未展示、其他 turn、stale source 不能固化；
- 原始视觉来源不能直接支持具体 claim；
- 同页面多个 finding 不错误去重；
- finding 后下一请求无原图但保留 reasoning/function linkage；
- 官方 OpenAI 完成真实图片证据问题；
- 官方 DeepSeek 对同问题形成准确 partial/insufficient。

继续 gate：RLF-S6 与 URP-S6 同时通过。

### 阶段 8：完整公开历史、稳定缓存与硬收敛

目标：统一处理跨 turn 历史、turn 内增量 replay、缓存命中和 token/no-progress 收敛。

实施任务：

- repository 提供完整公开历史，不再使用 recent window；
- 删除 `max_recent_turns/max_recent_chars` 和全 turn action/vision budget 配置；
- 实现 L0-L3 确定性上下文布局；
- 不重复完整 Checklist/Handle/Observation/ResultSet/Budget 快照；
- 建立 prompt/tool/capability/schema 版本和稳定 prompt cache key；
- OpenAI 对比 implicit/explicit cache，DeepSeek 只使用自动缓存；
- 实现 provider-aware estimator、动态单请求 continue/hard 边界和 900K/1M turn 边界；
- 新 turn 容量预检返回 context_capacity_exhausted；
- 三次无进展和 900K soft 进入 must-finalize；
- hard limit 由代码以 context_limit insufficient 收敛。

局部验证：

- 长会话完整公开历史按原顺序保留；
- 前一 turn 内部 replay 不进入新 turn；
- Observation 原文只出现一次；
- 相邻请求稳定段不变，动态字段只追加到尾部；
- cache hit token 仍计入边界；
- 无固定工具总次数导致的提前停止；
- 两家真实 usage 展示 input/output/reasoning/cache 字段和 token 比例命中率；
- OpenAI 显式 cache 只有在真实成本或延迟收益成立时启用。

继续 gate：RLF-S7、RLF-S8、URP-S5、URP-S8 同时通过。

### 阶段 9：业务迁移、完整调试覆盖与 UI 公开结果

目标：完成最终数据结构迁移，并保证业务视图与完整开发调试视图严格隔离。

实施任务：

- TurnResult/TurnRecord 持久化 research_status；
- 为现有 SQLite 增加幂等窄迁移，先在数据库副本 fixture 验证；
- UI/公开 DTO 显示业务消息、进度、outcome、research status、limitations 和 citations；
- 所有 Research 状态事件写入既有 sessions DB；
- 检查关闭 debug sessions 只关闭查询入口，不关闭记录；
- 检查调试库不驱动 Graph 或恢复；
- 检查敏感 header 永不落盘。

局部验证：

- complete/partial/insufficient 持久化和 UI 读取一致；
- clarification 无 research status，provider failure 无正常 outcome；
- 旧 agent DB 可无损、幂等迁移；
- agent.db 无候选池、正文、图片、reasoning 或 replay；
- sessions DB 能按 session/turn 顺序查询 Agent/provider/Backend 完整时间线；
- trace 写入失败不伪装为已完整记录。

继续 gate：URP-S9 和业务数据库边界全部通过。

### 阶段 10：旧路径清理、全量回归与原子验收

目标：清除所有过渡路径，只保留最终架构，并对整份 Plan 做一次不可拆分验收。

实施任务：

- 删除剩余 Decision、recent history、固定 turn 工具/视觉预算和 Agent Chat 正式路径死代码；
- 删除不再使用的配置字段、测试 fixture 和 serializer；
- 更新必要 README/config comments/examples，但不修改 Backend API 文档语义；
- 运行 targeted、完整 pytest 和真实 smoke；
- 检查业务 DB、调试 DB、公开 UI、provider profile 和缓存 usage；
- 检查所有未跟踪路径，只保留正式 Spec、Plan、代码、测试和可复用脚本；
- 不删除用户数据、`.env.local`、现有 SQLite 或权限受限运行目录。

整体验收场景：

1. OpenAI 简单事实直接研究；
2. DeepSeek 简单事实直接研究；
3. 两家各一个多步函数工具研究；
4. 复杂问题创建并完成 ResearchChecklist；
5. SearchResultSet 本地展开且不重复搜索；
6. 导航/evidence 隔离和超长文本分片；
7. partial/insufficient 与 no-match 诚实表达；
8. OpenAI 真实视觉 finding；
9. DeepSeek 视觉能力降级；
10. 完整公开历史和 history recall；
11. cache/usage/token/no-progress 边界；
12. provider failure 终止 turn；
13. 完整 sessions DB 时间线和干净 agent DB；
14. 官方 OpenAI、官方 DeepSeek和可选 compatible proxy 结果分离。

最终 gate：第 10 节原子完成标准全部满足后，整份 Plan 一次性标记 passed。否则整份 Plan 未完成。

## 8. 确定性错误与失败语义

至少实现并测试：

```text
invalid_tool_arguments
unknown_tool
capability_not_available
control_call_must_be_exclusive
terminal_call_must_be_exclusive
dependency_requires_next_decision
tool_call_limit
duplicate_without_progress
invalid_continuation
continuation_consumed
handle_not_available
stale_revision
scope_violation
invalid_evidence_reference
invalid_terminal_submission
context_capacity_exhausted
context_limit
pageindex_unavailable
model_unavailable
invalid_model_output
```

错误结果保留 call ID、工具名和安全诊断。Backend 技术错误不能成为文档事实。Provider failure 不能
伪装为 insufficient evidence。

## 9. 测试、运行与验证

### 9.1 自动化测试范围

优先扩展现有测试文件：

- `tests/pageindex_agent/test_model_adapter.py`
- `tests/pageindex_agent/test_environment_config.py`
- `tests/pageindex_agent/test_prompt_contract.py`
- `tests/pageindex_agent/test_research_loop.py`
- `tests/pageindex_agent/test_retrieval_scenarios.py`
- `tests/pageindex_agent/test_evidence_guards.py`
- `tests/pageindex_agent/test_visual_flow.py`
- `tests/pageindex_agent/test_vertical_text.py`
- `tests/pageindex_agent/test_pageindex_http.py`
- `tests/pageindex_agent/test_sqlite_repository.py`
- `tests/pageindex_agent/test_architecture.py`
- `tests/backend/test_session_observability.py`

测试使用 scripted session、capture client、fake SDK responses、mock PageIndex 和本地 SQLite fixture，
不访问公网或真实 key。测试证明本地合同和 request shape，不能替代真实 provider 质量或兼容性。

### 9.2 基线与日常验证

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"
$env:PYTEST_ADDOPTS = "--basetemp=.local/runtime/pytest-unified-agent"
uv run --frozen pytest tests/pageindex_agent/ tests/backend/test_session_observability.py
```

### 9.3 完整自动化验证

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"
$env:PYTEST_ADDOPTS = "--basetemp=.local/runtime/pytest-unified-agent-full"
uv run --frozen pytest tests/
```

### 9.4 本地 Backend

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"
uv run --frozen uvicorn index_tree.api.app:create_app --factory --host 127.0.0.1 --port 8000
```

如 8000 已占用，使用其他端口并同步 Agent 配置，不终止未知服务。

### 9.5 真实 smoke 证据

真实 smoke 必须调用真实 PageIndex、官方 OpenAI 和官方 DeepSeek。可复用入口优先放在 `scripts/`，
原始运行数据全部进入 `.local/runtime/sessions.sqlite3`。

每家 provider 至少记录：

- profile 身份和 official/compatible 分类；
- completed/incomplete/failed；
- input/output/total/reasoning/cache tokens；
- 请求次数、重试次数、tool calls、latency 和 stop reason；
- 最终事实正确性、research status 和 citation 合法性。

版本库只保存安全摘要。API key、完整 prompt、reasoning、图片、文档正文和原始 provider payload 不得
进入 Git。

### 9.6 Spec 验收覆盖

| Spec 场景 | 本计划阶段 | 必须证据 |
| --- | --- | --- |
| RLF-S1 简单事实 | 4、6、10 | 无 checklist 的真实 search/read/submit |
| RLF-S2 复杂清单 | 4、10 | 2-6 项 checklist、关联和最终处置 |
| RLF-S3 结果集展开 | 2、10 | 一次 search、本地 continue、多结果集 |
| RLF-S4 导航/evidence 隔离 | 3、10 | 导航引用失败、文本 Observation 成功 |
| RLF-S5 缺失与部分答案 | 3、4、10 | partial、missing、无错误“未披露” |
| RLF-S6 视觉固化 | 7、10 | OpenAI finding、一次图片、DeepSeek 降级 |
| RLF-S7 append-only 上下文 | 8、10 | 正文只出现一次、完整公开历史 |
| RLF-S8 最终化与收敛 | 4、8、10 | 状态映射、三次无进展、硬边界 |
| RLF-S9 Provider 失败 | 6、10 | 同 provider 重试耗尽、turn failed |
| URP-S1 共同文本主路径 | 6、10 | 两家官方相同问题集和合格 citations |
| URP-S2 原生工具 replay | 6、10 | reasoning/function/output 顺序和 call ID |
| URP-S3 结构化答案与截断 | 3、4、6、10 | 合法终止、无效 schema、截断失败 |
| URP-S4 推理与输出边界 | 5、6、8 | effort 映射、显式 max output、all_turns 差异 |
| URP-S5 缓存与 usage | 8、10 | token 比例命中率、nullable usage、稳定前缀 |
| URP-S6 视觉不对称 | 7、10 | OpenAI 视觉、DeepSeek capability gate |
| URP-S7 官方与代理隔离 | 5、6、10 | official/compatible 分开记录 |
| URP-S8 Token 与循环 | 4、8、10 | 三-call、动态请求边界、900K/1M |
| URP-S9 完整调试时间线 | 5、6、9、10 | sessions DB 全链路、agent DB 纯净 |

## 10. 原子完成标准

本计划只有在以下条件全部同时满足时完成：

1. 正式 Research Graph 只使用原生 function calls；
2. Provider/Application/Research 只通过 provider-neutral ModelStep 合同协作；
3. 简单问题无固定 Planner 往返，复杂问题可审计地使用 ResearchChecklist；
4. SearchResultSet 保存完整候选池，continue 不重复搜索，多结果集和 Handle 生命周期正确；
5. 搜索/导航不可引用，文本和派生视觉 Observation 可引用；
6. Observation 不可变，EvidenceLinked 正确，文本证据无静默截断；
7. 找不到证据时不产生错误“文档未披露”事实；
8. complete/partial/insufficient、outcome、lifecycle 和研究项处置通过本地校验；
9. OpenAI 与 DeepSeek 各自通过官方多步文本 replay；
10. OpenAI 正确使用 store=false/all_turns，DeepSeek 省略不支持字段；
11. OpenAI 真实视觉 finding 和 DeepSeek 非视觉降级同时通过；
12. 完整公开历史、稳定前缀和 append-only replay 生效，无最近窗口或重复完整状态快照；
13. 缓存 usage 可观察，命中率按 token 比例计算，显式 cache 结论来自真实数据；
14. 单请求动态边界、turn 900K/1M 和三次无进展边界稳定收敛；
15. provider/model 在 turn 内冻结，失败后当前 turn 终止，无 Chat 或跨 provider fallback；
16. completed/incomplete/failed、截断、拒绝、重试和 request ID 可区分；
17. 完整 Agent/provider/PageIndex 时间线进入现有 sessions DB；
18. agent.db 只保存业务事实，旧数据库迁移无损且幂等；
19. targeted 和完整自动化测试全部通过；
20. 官方 OpenAI、官方 DeepSeek 和可选代理的真实结果分别记录；
21. PageIndex API、Backend Chat 工作负载和已有 scope/revision/citation 行为不回归；
22. 过渡 Decision、recent history、固定 turn 动作预算和 Agent Chat 正式路径代码已经删除；
23. 工作区没有本计划产生的临时根目录文件，原始运行数据仅位于 `.local/`；
24. 两份 Spec、实现、测试和验收结果语义一致，没有未确认的核心变化。

只有 24 项全部通过，最终状态为 `passed`。`partial`、`failed` 或 `unknown` 都表示整份 Plan 未完成，
不能拆出已通过阶段作为独立交付。

## 11. 风险与必须暂停的变化

### 11.1 主要风险

| 风险 | 处置 |
| --- | --- |
| 两家 Responses item 形状不同 | provider-specific allowlist/parser，统一上层 ModelStep，不伪造共同字段 |
| DeepSeek 静默忽略参数 | capture 断言实际请求，不以 HTTP 200 证明 capability |
| 原生 replay 泄漏到业务状态 | session 私有类型、架构测试和 agent DB schema 测试 |
| SearchResultSet 占用 turn 内存 | 分页暴露、turn 结束释放，不用全 turn Handle 上限替代 |
| 文本分片破坏 citation | 每片精确 source_ref 和 part metadata，只引用模型实际收到内容 |
| checklist 退化为执行计划 | schema 禁止工具/query/顺序，修订要求真实触发事件 |
| 视觉模型看错 | 父来源、finding type、位置和文本交叉验证；不宣称绝对正确 |
| 完整历史填满窗口 | 新 turn 明确拒绝，不静默裁剪；压缩另行设计 |
| 缓存参数增加成本 | 真实 cache write/read/latency 决定 OpenAI 显式策略 |
| token estimator 偏差 | 请求前保守估算，请求后用 provider usage 校正，保留协议余量 |
| 调试库记录敏感业务内容 | 本地保存、不进 Git/公网；鉴权信息结构化过滤 |
| 官方 provider 暂时不可用 | 原子计划保持未完成，不使用另一 provider 或代理替代 |

### 11.2 必须暂停并请求人工确认

- 需要修改 PageIndex HTTP contract 或让后端保存 Agent 状态；
- 需要向模型暴露向量/BM25/混合、union、reranker 或 top-k；
- 需要重新引入 QueryPlan、Planner、多 Agent 或模型投票；
- 需要把搜索、导航、caption 或未固化视觉来源变成 evidence；
- 需要改变 complete/partial/insufficient 或研究项处置语义；
- 需要使用全 turn 工具/视觉总次数作为正式预算；
- 需要在当前阶段加入滚动历史、静默裁剪、摘要或压缩；
- 需要在同一 turn 切换 provider/model 或迁移 replay；
- 需要启用 store=true、previous response、Conversations 或 built-in tools；
- 需要为 DeepSeek 增加视觉替代路径；
- 需要把 provider reasoning、图片或 replay 写入 agent.db、公开 UI 或外部服务；
- 官方模型能力变化导致两份 Spec 的共同合同不再成立。

## 12. 工作区与交付卫生

- 本 Plan、两份 Spec、正式代码、持续维护测试和可复用 smoke 脚本属于 durable assets，应进入 Git；
- `.env.local`、API keys、SQLite、图片、模型原始输入输出和 usage 明细保留在 `.local/`，不进入 Git；
- 不创建根目录临时结果目录、嵌套仓库或第二套 trace 文件；
- 不自动删除或轮转 sessions DB、agent DB、用户文档、`.venv` 或未知材料；
- 验证使用新的 `.local/runtime/pytest-*` 路径，不处理权限受限旧目录；
- 交付前复查所有 untracked/ignored 路径，并单独报告无法访问的 leftovers；
- 被本 Plan 取代的两份独立 Plan 删除，不保留重复或冲突的实施入口。

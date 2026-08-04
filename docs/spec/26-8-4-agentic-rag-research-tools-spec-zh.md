# Agentic RAG 研究工具与会话上下文规范

状态：已确认，待实施计划

上位规范：

- `docs/spec/26-8-1-pageindex-local-conversational-agent-roadmap-spec-zh.md`
- `docs/spec/26-8-2-pageindex-local-conversational-agent-mvp-architecture-spec-zh.md`

历史实施计划：

- `docs/plan/26-8-3-pageindex-agent-prompt-vision-capability-implementation-plan-zh.md`

本文是当前 Agentic RAG 改造的优先基线。历史计划中与本文冲突的固定检索顺序、QueryPlan、
candidate pool 和工具契约不再适用；LangGraph、Model Adapter、PageIndex HTTP、视觉能力门控、
scope/revision/citation 校验等兼容的技术边界可以继续复用。

## 1. 文档定位

本文将已经确认的 Agentic RAG 方向转换为一个可实施、可运行、可验证的 Spec。目标不是
重新建设 RAG 后端，也不是规定 LLM 必须按固定顺序检索，而是重新定义 Agent 如何发现、
调用和组合 PageIndex 已有能力。

本文只覆盖研究 turn 内的工具、上下文、证据和预算语义。会话、文档管理、SQLite 持久化、
模型供应商适配和 Streamlit 工作区仍遵循上位 MVP 规范。

## 2. Problem Statement

当前 Agent 已能调用搜索、树导航、节点证据、PDF 页面和图片资产接口，但研究决策仍被以下
实现语义限制：

- 初始搜索由代码固定触发，模型不能决定是否需要搜索或先读哪类导航信息；
- “候选池”被当作长期研究状态，模型需要管理候选游标、池窗口和候选 ID，工具失败后也容易
  继续围绕无价值候选打转；
- 工具描述主要解释 API 行为，没有清楚表达每次行动应解决的具体信息缺口；
- 页面和图片可以由 RAG 侧提供，但模型在用户明确指出页码时仍可能不知道如何从自然页码
  取得可视证据；
- 预算只在 Graph 外层体现，模型收到的进度信息不完整，无法在剩余预算内做出有意识的取舍；
- 历史对话、导航摘要和当前证据混在一个上下文里，增加了把候选或旧回答误当成证据的风险。

这使系统更像固定检索工作流，而不是由 LLM 自主决策、由代码保证边界的 Agentic RAG。

## 3. Goal and Non-goals

### 3.1 目标

G1. 让 LLM 自主决定是否调用搜索、树导航、描述读取、文本证据或视觉证据工具。

G2. 让每次检索动作都围绕一个明确的信息目标；目标完成后只保留已确认的信息，不要求保留
   已消费候选池。

G3. 让模型可以使用两种等价定位方式：

- 从工具返回的 opaque handle 继续操作；
- 使用文档、revision、物理页码、行号和资产 ID 等自然坐标直接请求可读证据。

G4. 让 RAG 侧负责图片定位和读取，Agent 侧只在本 turn 内保存和转发图片附件，不建立第二
   套图片索引。

G5. 用代码强制作用域、revision、证据引用、重复动作和硬预算，并将剩余预算、已获得信息和
   可用工具反馈给 LLM。

G6. 保持本地受控环境可重复运行，使用现有 PageIndex HTTP API 和 Agent/Research 模块边界。

### 3.2 非目标

- 不重写 PageIndex 的索引、reranker、解析器或公开 HTTP API；
- 不引入向量数据库、对象存储、图片持久缓存或新的记忆系统；
- 不实现确定性计算、复杂多 Agent 协作、后台任务、工具级 checkpoint 或事件重放；
- 不要求一次性保留完整搜索结果、完整 provider replay、图片 base64 或隐藏推理；
- 不为了“完备性”增加策略插件、工具层级继承和多套检索工作流；
- 不改变既有文档、会话、引用快照和 revision 的产品语义。

## 4. 需求与路线追溯

| ID | 需求 | 对应上位路线/用户故事 | 可观察结果 |
| --- | --- | --- | --- |
| ARAG-01 | Agent 能自主选择研究工具和结束时机 | Deliverable A；MVP-05、MVP-06 | 没有强制 QueryPlan、初始搜索或固定工具顺序；统一 Decision 可选择工具、回答或澄清 |
| ARAG-02 | 每次检索服务一个信息目标 | Deliverable A；MVP-05 | 工具输入和结果包含目标/进展语义；目标完成后不再向模型暴露已消费候选池 |
| ARAG-03 | 候选仅为导航材料 | 路线 4.3；MVP-05、MVP-07 | 候选、摘要、树结构不能直接进入引用；只有 evidence observation 可被答案引用 |
| ARAG-04 | 支持 opaque handle 和自然坐标 | 路线 4.1、4.4；MVP-06、MVP-07 | 用户说“第二页”时，模型能直接获得该页；工具生成的句柄可跨工具调用但仅在本 turn 有效 |
| ARAG-05 | 图片由 RAG 侧定位并作为附件传入模型 | 路线 4.1；MVP-06 | 页面/资产 bytes 来源于 PageIndex；Agent 不猜路径、不访问 workspace、不持久化图片 bytes |
| ARAG-06 | 硬预算由代码约束并反馈状态 | 路线 4.2、6.4；MVP-08、MVP-12 | 工具、无进展和视觉子预算由代码约束；模型每轮可见剩余预算和停止原因 |
| ARAG-07 | 多轮上下文分层 | 路线 4.3；MVP-04、MVP-10 | 完整 turn 持久化，Prompt 只接收 `context_only` 最小投影；新文档事实重新取证，历史回顾引用消息来源 |
| ARAG-08 | 失败语义可区分 | 路线 4.4、6.2；MVP-08、MVP-09 | 空结果、工具错误、过期 revision、预算耗尽、证据不足和模型失败分别可定位 |

## 5. 已确认的系统边界

### 5.1 PageIndex/RAG 侧

PageIndex 是文档 identity、revision、navigation 和 evidence 服务。它现有能力包括：

- 文档和 revision 绑定的搜索候选；
- 文档树、节点 guide、节点 descriptor 和视觉线索；
- Markdown 行范围和 PDF 解析页证据；
- 提取资产及其稳定 `asset_id`；
- 按文档 revision 和物理页渲染页面；
- 通过公开 HTTP API 返回结构化结果和图片 bytes。

PageIndex 不负责问题理解、检索策略、证据充分性、引用选择和最终答案，也不接收 Agent 的
视觉能力标志。

节点 descriptor、摘要、caption 和视觉线索由 PageIndex 现有解析/索引能力提供。Agent 可以
请求并裁剪这些轻量描述用于导航，但不得让 LLM 重新生成一套导航摘要，也不得把描述当作
事实证据。描述应受单条大小、批量数量和本轮上下文预算限制；描述缺失只能表示导航信息
不足，不能伪造 observation。

### 5.2 Agent 侧

Agent 负责：

- 将用户问题与从近期持久消息确定性裁剪的最小 `context_only` 投影合并为本轮问题语义；
- 向模型暴露当前 scope、revision pin、工具能力、已确认信息和预算；
- 执行模型选择的工具并登记 observation；
- 阻止范围外、过期、重复、无效或超预算动作；
- 判断文档 claim 是否只引用当前 observation、历史回顾 claim 是否只引用当前投影中的消息，
  并将回答与引用快照持久化。

Agent 不直接读取 PageIndex workspace、索引文件、缓存或本地图片路径。

## 6. 核心业务语义

### 6.1 信息目标（Research Objective）

每次信息获取工具调用都必须携带一个短语化的信息目标，例如“确定框架图所在页”、“找到
报告截止日期的原文”、“验证文档 A 对该概念的定义”。一个调用只服务一个 objective；一次
批量读取的多个对象也必须服务同一 objective。

Objective 由 LLM 提供，代码只校验非空、长度和安全边界，不建立 Objective 实体、数据库或
独立状态机。工具原样回传 objective，帮助模型把结果与信息缺口对应起来。

工具只报告客观结果：

- `progress`：获得了新的 handle、导航信息或 observation；
- `no_match`：RAG 正常执行但没有找到匹配项；
- `blocked`：Agent 的能力、scope、handle、重复动作或预算规则阻止了调用；
- `error`：PageIndex、模型输出或内部执行失败。

工具不返回 `satisfied`。目标是否满足、是否继续研究和证据是否充分由 LLM 根据当前问题与
observations 判断；代码只校验 evidence、输出合同和硬约束。

### 6.2 候选的生命周期

搜索命中、候选节点、descriptor、tree 和 guide 均为导航材料：

- 只在当前动作和紧邻上下文中暴露；
- 不属于答案证据；
- 不要求持久化完整候选列表；
- 当信息目标已满足、明确失败或候选已被消费后，候选池必须从后续研究状态和模型上下文中
  移除；只保留已登记的 observation，以及仍有明确后续用途且受数量/生命周期限制的 handle；
- 只有仍需展开的 handle 才可短暂保留，且必须有数量和时间边界。

已确认信息由 observation registry 保存。相同来源 identity 在本 turn 内去重，避免重复读取
和重复引用。跨 turn 只保存用户可见回答及 citation snapshot，不保存候选池作为隐式记忆。

### 6.3 多轮信息的资格

完整用户消息、回答和 citation snapshot 作为会话事实持久化。新轮次不原样注入完整 turn，
而是从已有事实中确定性选择必要的用户消息、Agent 回答和 citation locator，形成受预算约束的
`context_only` 最小语义投影，用于指代解析、研究假设、比较基线和结果回顾。

- 旧回答和旧结论是有价值的工作记忆，但不能因为由 Agent 生成就自动成为当前事实证据；
- 旧 observation ID 不属于新轮次的 evidence registry，不能出现在新答案的 evidence ID 集合；
- 旧 citation snapshot 可以提供文档、revision、页码、行号或 asset 坐标，作为重新定位和复核线索；
- 新问题提出文档事实时，即使 document revision 未变，也必须重新读取 PageIndex 并登记当前轮
  observation；
- 仅要求回顾、解释或复述历史回答的内容使用 `history_recall` claim，并通过本轮上下文中的
  `history_message_ids` 校验，不要求重新检索，也不生成 PageIndex citation；
- 不生成新的摘要、实体表、Claim Ledger、MemoryCard、历史 embedding 或长期记忆数据层。

因此，多轮研究遵循“结论可以传递，证据资格不能隐式传递；引用可以帮助定位，不能默认
成为当前轮证据”的原则。

### 6.4 Opaque handle 与自然坐标

Opaque handle 是 Agent 为一次 turn 内可继续操作的对象生成和管理的不透明标识，例如 `h_017`。
PageIndex 不认识 Agent handle。模型只能把它原样传回工具，不能从字符串推断路径、数据库 ID
或页码。handle 必须绑定：

- 文档 `doc_id` 和 pinned `document_revision`；
- 对象类型（候选、页面、资产、行范围或导航结果）；
- RAG 侧公开的自然坐标；
- 创建动作、生命周期状态和有限 TTL/使用次数。

候选目标完成、明确失败或候选被消费后，关联候选 handle 立即失效。尚未使用的 page/asset
handle 可以保留到本轮结束，但仍受数量和预算限制。handle 不跨 turn、不持久化；跨轮只能
使用 citation locator 等自然坐标重新定位。未知或已失效 handle 返回稳定的 `handle_invalid`
或 `handle_expired`，不能静默重新解析。

自然坐标是用户和模型可以直接表达、也能由 RAG 校验的定位信息：
`doc_id`、`document_revision`、`node_id`、`physical_page`、`start_line`、`end_line`、
`asset_id`。自然坐标不绕过 scope 和 revision 校验；它只减少“必须先拿候选 ID 才能读取”的
人为依赖。

当 scope 只有一个可分页文档时，用户的“第二页”可以直接解析为该文档的
`physical_page=2`。多文档 scope 只有在当前问题或 `context_only` 上下文能唯一确定文档时才
允许直接读取；否则先用导航信息消歧，仍无法唯一确定时返回 `clarification_required`，不得
猜测文档或盲目读取所有文档的同一页。自然页码统一表示 PDF 物理页，不等同于印刷页码。

两者关系：工具返回 handle 供继续探索，自然坐标供明确目标的直接读取。二者最终都必须解析
为同一类 revision-bound evidence ref，并经过同一 observation registry。

### 6.5 图片和附件

图片索引和图片内容均由 RAG 侧提供。Agent 侧只保存本 turn 的附件表：

- `attachment_ref`：不透明的附件名；
- `source_ref`：PageIndex 返回的 page/asset 自然坐标；
- `media_type` 和校验后的 bytes；
- 对应的 visual observation ID。

视觉工具可以接收 page handle、asset handle 或自然坐标。成功后，图片作为模型当前请求的
多模态附件传入，并登记可引用 visual observation。图片 bytes 不进入持久化消息、历史上下文、
普通日志或长期索引。没有视觉能力时，工具目录中不暴露视觉工具，文本不足时必须返回
`insufficient_evidence`。

### 6.6 多轮上下文

每个 turn 的模型上下文按语义分区：

1. `question`：当前用户原文；
2. `recent_context`：从已有用户消息、Agent 回答和 citation snapshot 确定性裁剪出的
   `context_only` 投影；
3. `scope`：本轮冻结的文档及 revision 可用范围；
4. `research_state`：本轮 objective、已确认 observations、短期 handles 和工具错误；
5. `capabilities`：当前模型可用文本/视觉工具；
6. `budget`：剩余工具/视觉调用、无进展次数和停止原因。

`recent_context` 不是当前 PageIndex evidence。历史 citation 只能作为重新定位线索，不能放入
新答案的 evidence ID 集合；历史回顾通过 `history_message_ids` 绑定到当前投影中的持久消息。
投影按完整消息和字符预算选择，不截断半条消息，也不包含工具轨迹、候选池、evidence 正文、
进度事件、provider replay、隐藏推理、图片 base64 或私有路径。

## 7. 工具产品契约

工具名称可以沿用现有能力，但对模型的公开描述必须短且面向业务目标。最低能力集合如下：

| 工具能力 | 模型何时使用 | 返回 | 引用资格 |
| --- | --- | --- | --- |
| `search` | 需要发现主题、文档或节点 | 目标状态、少量 handles、候选数量和 warning | 否 |
| `inspect` | 需要判断节点摘要、父子结构或文档目录 | 导航描述和 handles | 否 |
| `read_text` | 需要确认原文事实 | 文本 observation 和自然坐标 | 是 |
| `locate_page` | 已知页码/页窗口或需要把 handle 解析为页面 | page handles 和页定位 | 否 |
| `view_page` | 问题依赖页面版式、图表或图片且模型具备视觉能力 | 图片附件和 visual observation | 是 |
| `view_asset` | 已有 asset handle/asset ID 且需要查看提取图像 | 图片附件和 visual observation | 是 |

实现可以将多个能力映射到现有 HTTP endpoint，但不得让模型承担 PageIndex endpoint 细节。
工具可以批量处理多个明确对象，但每次调用应有单一 objective。

每个工具输入必须包含 `objective`，并按能力接收 query、handles、自然坐标或可选 count。
工具执行器负责补充 scope/revision 并拒绝模型伪造这些字段。

所有研究工具使用同一个轻量结果 envelope，不建立工具继承体系：

```json
{
  "objective": "确认框架图所在页",
  "status": "progress",
  "effect": {
    "kind": "navigation",
    "new_navigation": 1,
    "new_actionable_handles": 1,
    "new_observations": 0
  },
  "handles": [],
  "observations": [],
  "navigation": [],
  "continuation": null,
  "warnings": [],
  "error": null
}
```

- `effect` 由 Agent 代码从 turn-local registry 计算，`kind` 为 `navigation`、`evidence`、`mixed` 或
  `none`；`progress` 必须有正的 navigation、actionable handle 或 observation 增量。重复
  descriptor、重复 observation 和只改变 objective 的同一语义动作不会伪造 progress；budget 的
  no-progress streak 根据该增量更新。
- `handles`：仍可继续操作的单轮 opaque handles；
- `observations`：本次成功登记的可引用 evidence；
- `navigation`：不可引用的候选、descriptor、tree 或 locator；
- `continuation`：长行范围或多页证据的下一次 `read_text` 输入，至少包含 `kind`、`remaining` 和
  一个可执行 handle；
- `warnings`：PageIndex 公开 warning；
- `error`：稳定的公开错误对象。

工具 selector 保持扁平 nullable schema 以兼容不同模型 provider，但执行器验证恰好一种定位方式：
`inspect` 接受 document/node handle 或自然 document/node 坐标，`read_text` 接受
document/node/page/line-range handle 或一种自然坐标，页面和资产视觉工具分别只接受 page 或
asset handle/自然坐标。所有 handle 先无副作用解析，PageIndex batch 按原始 `input_index` 归一化，
只有成功或确定性终止的 item 才提交消费；retryable item 保留原 handle 和重试资格。

结束研究不是信息获取工具。模型继续使用结构化 `Decision(action="answer")`，不增加 `finish`
工具，也不为结束动作消耗工具预算。

## 8. Agent 决策与硬约束

### 8.1 LLM 自主决策

不再强制生成 QueryPlan、`standalone_query` 或 `required_aspects`，也不保留代码驱动的
`bootstrap_search`。当前问题、`recent_context`、scope、research state、capabilities 和 budget
直接进入统一 Decision。每次初始决策或获得工具结果后，LLM 可以：

- 返回一个或多个工具调用；
- 结束并返回结构化答案；
- 对无法通过工具探索解决的真实歧义提出澄清；
- 针对同一目标继续搜索或读取；
- 创建新的目标；
- 使用导航工具缩小范围；
- 直接用自然坐标读取页面或行范围；
- 在有视觉能力时查看页面或资产；
- 报告证据不足或工具不可用。

统一 Decision 的 action 为 `tool | answer | clarify`。三种 action 对应字段必须互斥；clarify 不
消耗工具预算，但结束当前 turn。模型只有决定调用 `search` 时才在该工具参数中完成 query
rewrite；直接页面、行范围或 asset 读取不生成无意义 query。

模型一次可以返回多个互相独立的工具调用，Agent 按返回顺序串行执行并一次性返回结果。
依赖前一调用结果或新 handle 的动作必须等待下一轮 Decision，不能在同一响应中猜测参数。
同一 turn 可以交错维护多个信息目标，但不引入真实并发、依赖图或多目标状态机。

代码不自动执行“初始搜索 → 读候选 → 读证据”的固定序列，也不根据某个工具结果强制调用
另一个工具。模型若选择无效动作，执行器返回统一错误和预算状态，由模型自行调整或收敛。

### 8.2 代码强制约束

以下规则不能由 Prompt 豁免：

- scope：所有 ref 必须属于本轮冻结文档；
- revision：同一文档本轮只能固定一个 revision；
- support：文档 claim 只能引用本轮 observation，history recall 只能引用当前投影中的持久消息；
- visual capability：无视觉 profile 不提供或执行视觉工具；
- handles：未知、过期、跨 turn 或跨 scope 的 handle 拒绝；
- duplicate：相同 objective、输入 identity 和动作签名在无新状态时拒绝重复；
- batch：每次调用对象数、树 token 和单条证据大小有上限；
- budget：工具调用、视觉调用和 no-progress 连续次数由代码计数；
- output：结构化答案必须通过现有 Pydantic 合同和 citation 校验。

工具失败分类保持小而稳定：

- `no_match`：正常执行但未命中，不是系统错误；
- `blocked`：`handle_invalid`、`handle_expired`、`scope_violation`、
  `visual_capability_disabled`、`budget_exhausted` 或 `duplicate_tool_call` 等代码拒绝；
- `error`：复用 `pageindex_unavailable`、`stale_revision`、`invalid_model_output` 和
  `internal_error` 等现有错误码。

错误对象只包含稳定 code、安全 message 和 retryable，不泄露路径、堆栈或内部状态。
`stale_revision` 直接终止当前 turn；其他已尝试工具动作均消耗一次工具预算。`no_match`、重复、
无效 handle 和可恢复无进展错误增加 no-progress streak。

### 8.3 预算反馈

研究预算只保留总工具调用、连续无进展和视觉调用子预算。模型 transport 的调用与重试由
Model Adapter 自己限制，不进入 Research 预算。代码在每次 Decision 上下文中反馈：

```json
{
  "tool_calls_remaining": 8,
  "vision_calls_remaining": 2,
  "no_progress_streak": 1,
  "max_no_progress": 3,
  "stop_reason": null
}
```

预算在接受一次工具尝试前扣减，成功、无命中、blocked 和 error 都不能绕过计数。工具或
no-progress 预算耗尽时，代码禁止新工具调用并要求模型输出最终状态；若当前证据不能支持
答案，结果为 `insufficient_evidence`。预算不足、服务错误、无命中和真正证据不足使用不同的
`stop_reason`。

## 9. 答案与证据规则

`answered` 保持单一 outcome，不增加历史回顾专用 Graph 分支。每个 AnswerBlock 显式声明
支持来源：

- `claim_type=direct|inference`：必须绑定当前轮 `evidence_ids`，且
  `history_message_ids` 为空；
- `claim_type=history_recall`：必须绑定当前 `recent_context` 中存在的
  `history_message_ids`，且 `evidence_ids` 为空，不生成 PageIndex citation。

一个答案可以同时包含历史回顾 block 和当前文档事实 block。导航描述、搜索命中、历史回答、
模型常识和未查看的视觉线索不能成为文档 citation；`history_recall` 只能陈述会话中已经说过
什么，不能支持新的文档事实。

`insufficient_evidence` 必须列出：

- 未覆盖的信息目标或问题方面；
- 已尝试的能力和公开限制；
- 用户可以采取的下一步（如补充文档、澄清对象或选择视觉模型）。

`clarification_required` 只用于问题本身缺少必要对象、范围或约束；不能把可通过工具探索的
不确定性提前升级成澄清。

## 10. 模块与实现约束

保持现有模块化单体和边界：

- UI/Application 继续拥有会话、scope 和持久化；
- Research 拥有 turn 状态、工具目录、handle registry、observation registry、预算和答案校验；
- Infrastructure 继续提供 PageIndex HTTP 和模型 transport；
- PageIndex 公开 API 不因 Agentic RAG 改造而改变。

实现继续使用既有 LangGraph、Model Adapter、PageIndex HTTP 和模块边界；只调整 Research
内部的决策上下文、模型合同、工具契约和执行调度。目标 Graph 以统一 Decision 为入口，
移除强制 QueryPlan 和 bootstrap search；具体节点划分不作为业务契约。不得因此替换既有 turn
编排技术，也不得新增第二套 RAG、第二套视觉附件存储、独立 planner、目标状态机或记忆层。
Spec 不要求文件路径、类名或具体 SDK 调用方式；这些由后续 Plan 决定。

## 11. Demo 路线与验收条件

### ARAG-S1：文本事实的自主研究

向真实 LLM 输入一个明确事实问题。模型自主决定是否搜索，并在选择 search 时才生成 query；
主路径真实调用 PageIndex，只用当前文本 observation 回答。验收：Graph 没有 QueryPlan 和
bootstrap search，实际工具轨迹来自模型 Decision，最终引用通过校验。

### ARAG-S2：以信息目标为中心的候选消费

让搜索返回多个候选，模型读取其中一部分后判断目标已满足。验收：已确认 observation 保留，
已消费候选及 handle 不再出现在后续上下文；目标完成后不保留候选池；无新进展的重复动作
返回 blocked、计入预算并促使模型收敛。

### ARAG-S3：自然页码的视觉读取

用户明确说“框架图在文档第二页”或提出依赖版式的问题。视觉 profile 能通过自然页码或等价
handle 直接请求 RAG 页面，真实视觉 LLM 收到图片附件并生成 visual observation/citation。
验收：该路径不生成 search query、不依赖搜索命中先出现、不访问本地路径；非视觉 profile
明确返回证据不足。多文档无法唯一确定“第二页”时必须消歧或澄清。

### ARAG-S4：树导航与自然坐标混合

模型先查看树/节点 guide，再使用返回的 handle 或自然坐标读取行、页或资产。验收：导航结果
不可引用，最终答案只引用读取结果；handle 只在本 turn 有效，消费后失效；跨 revision 的 ref
被拒绝。模型一次返回多个独立调用时 Agent 保序串行执行；依赖新 handle 的调用必须等待下一
轮 Decision。

### ARAG-S5：硬预算下的收敛

脚本化模型持续请求无进展、重复或无效动作。验收：每次尝试消耗 tool budget，无进展动作
增加 streak，代码在上限处阻止调用并反馈剩余预算/停止原因；最终结果为证据不足而不是无限
循环或固定成功答案。stale revision 直接终止本轮。

### ARAG-S6：多轮上下文继承与证据隔离

先完成一轮带引用回答，再分别追问“它为什么这样”和“你上一轮的结论是什么”。验收：Prompt
只接收已有用户消息、回答和 citation locator 的最小 `context_only` 投影，不接收完整 turn
内部状态；新的文档事实重新读取 PageIndex 并生成新 observation；纯历史回顾使用
`history_recall` 和合法 `history_message_ids`，不发起 RAG 检索，也不生成 PageIndex citation。

### 结果分类

- `passed`：主路径真实运行、核心约束和证据都满足；
- `partial`：主路径可运行但有明确未验证能力，例如供应商视觉 transport 未接通；
- `failed`：无法完成主路径、引用越界、预算失效或使用了固定成功结果；
- `unknown`：受外部 API、密钥或未提供的真实样例阻塞，不能据此宣称路线可行。

## 12. 测试与运行证据

必须保留可复用的自动化测试：

- 工具目录随视觉能力变化；
- handle 绑定 scope/revision/生命周期；
- 自然页码和 asset ID 能解析为同一 evidence contract；
- 候选和导航不可引用；
- 预算、重复动作和 no-progress 上限强制生效；
- 图片 bytes 只进入当前模型请求和 visual observation，不进入持久化历史；
- 最小历史投影、`history_recall` 支持来源和新事实重新取证；
- 多个独立工具调用保序串行执行，依赖未知 handle 的调用被拒绝；
- 统一 Decision 的 tool、answer、clarify 字段互斥；
- query 只在 search 工具调用中出现，不存在强制 QueryPlan 或 required aspects；
- `answered`、`insufficient_evidence`、`clarification_required`、错误和中断可区分。

验证证据按能力边界分工：

| 场景 | 必需证据 | 不能宣称的结论 |
| --- | --- | --- |
| S1 文本自主研究 | 真实 LLM + 真实 PageIndex，记录实际工具轨迹 | scripted model 不能证明 LLM 会自主决策 |
| S2 候选生命周期 | scripted model + 状态/上下文断言 | 不证明真实模型的候选选择质量 |
| S3 视觉直接读取 | 真实视觉 LLM + 真实 PageIndex 图片 endpoint | capture 或假图片不能证明模型理解图片 |
| S4 handle/坐标/串行调用 | 真实 PageIndex HTTP contract + scripted model | mock ref 不证明真实后端定位正确 |
| S5 硬预算 | scripted model 持续产生无进展动作 | 不证明真实模型会主动节约预算 |
| S6 多轮上下文 | scripted contract test + 一条真实追问 smoke | 只检查 Prompt 字符串不能证明多轮行为 |

自动化测试可以使用 scripted model 和 HTTP mock 验证代码契约，但不能替代 S1、S3 和 S6 所列
真实模型证据。真实模型或外部条件不可用时，对应场景只能标记 `partial` 或 `unknown`。统一
验证命令沿用仓库现有测试入口，并在后续 Plan 中加入文本、视觉和多轮 live smoke。

## 13. 工作区与交付卫生

遵循轻量学生项目工作区约束：

- Durable Spec、测试和可复用脚本进入现有 `docs/`、`tests/`、`scripts/`；
- Agent traces、模型 replay、图片探针、临时索引和运行日志只写入 `.local/agent-runs/`、
  `.local/scratch/` 或 `.local/runtime/`；
- 不新增根目录 `tmp`、`results-final`、临时 worktree 或嵌套 Git 仓库；
- 不把 `.env`、数据库、下载数据、build output、图片 bytes 或缓存提交到 Git；
- 完成后检查未跟踪文件、忽略规则和 `git status`，删除已经没有验证价值的 disposable probes；
- 保持 `main` 可运行。多日或 Agent-heavy 实验才使用 `feat/*` 分支，不引入 `develop` 或
  永久分支层级。

## 14. 需要人工确认的变更

以下变化不能在 Plan 或实现阶段自行决定，必须先更新本 Spec 或上位路线：

- 改变 PageIndex/Agent 的责任边界或公开 HTTP contract；
- 把候选、图片 bytes、历史 evidence 或模型摘要变成长期事实；
- 改变“一个通用 Agent”或引入领域工作流分支；
- 放宽 scope、revision、citation 或预算硬约束；
- 引入对象存储、向量数据库、后台 worker、多用户权限或公网部署；
- 将 Demo 的 substitute runtime 当作真实 RAG/VLM 能力结论；
- 修改本 Spec 的需求范围、路线优先级或验收结论。

## 15. 完成标准

本 Spec 对应的实现只有在以下条件都满足时才可标记完成：

1. ARAG-S1 至 ARAG-S6 全部有与场景匹配的自动化或真实运行证据；
2. S1、S3 和 S6 完成规定的真实 LLM + 真实 PageIndex smoke，否则对应项不能标记 passed；
3. Agent 可以自主选择第一项和后续工具，代码不生成 QueryPlan、不强制初始搜索；
4. 证据、历史来源、引用、图片附件、scope、revision、handle 和多轮语义通过自动化测试；
5. 预算耗尽、无进展和工具失败不会生成误导性成功答案；
6. 主路径可从锁定依赖和示例数据重复启动；
7. 交付记录明确每个场景为 `passed`、`partial`、`failed` 或 `unknown`，并附运行证据；
8. 仓库只保留有持续维护价值的文件，临时 Agent 输出集中在 `.local/`。

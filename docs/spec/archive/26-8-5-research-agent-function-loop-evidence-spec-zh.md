# 研究 Agent 函数循环、检索结果集与证据规范

状态：修订草案，关键业务取舍已确认，待分阶段实施

日期：2026-08-05

适用范围：`pageindex_agent` 单 turn 研究循环、模型工具、上下文事件、证据与最终化流程

上位规范：

- `docs/spec/26-8-2-pageindex-local-conversational-agent-mvp-architecture-spec-zh.md`
- `docs/spec/26-8-4-agentic-rag-research-tools-spec-zh.md`

配套规范：

- `docs/spec/26-8-5-unified-responses-dual-provider-spec-zh.md`

稳定后端边界：`docs/backend-api.md`

## 1. 文档定位与优先级

本文定义研究 Agent 如何围绕用户问题持续选择工具、保存检索结果、登记证据、处理视觉内容并提交
最终答案。本文不定义 OpenAI 或 DeepSeek 的 wire payload；provider 原生 replay、缓存、usage、
reasoning 和请求参数由配套 Provider Spec 定义。

本文对 `26-8-4-agentic-rag-research-tools-spec-zh.md` 作窄范围升级。发生冲突时，下列内容以本文为准：

- 不再以结构化 `Decision(action=tool|answer|clarify)` 作为研究循环核心；
- 正式动作统一通过原生 function calls 表达；
- 可选的“研究清单”取代固定 QueryPlan 或执行计划；
- 后端完整候选池由 Agent 保存为“检索结果集”，不在第一次工具结果中丢弃；
- Observation 改为不可变证据记录，并以独立关联事件连接研究问题；
- 视觉证据采用“原始视觉来源 + 结构化视觉发现”两层结构；
- 最终答案增加 `complete | partial | insufficient` 研究完成度；
- 不使用整个 turn 的工具调用总次数作为正式停止预算。

PageIndex 的 identity、navigation、evidence 边界，scope/revision 安全规则和 citation 资格继续有效。

## 2. 目标与非目标

### 2.1 目标

- 简单问题直接研究，不因规划机制增加固定模型往返；
- 复杂问题可以维护一份回答覆盖清单，避免遗漏独立问题方面；
- 每轮都由当前模型根据最新工具结果自主决定下一动作；
- OpenAI 和 DeepSeek 使用同一套 Agent 工具、状态和证据合同；
- 后端返回的完整候选池只检索一次，并由 Agent 按需增量展开；
- 搜索、树摘要和 locator 始终只是导航，只有证据读取可以形成可引用 Observation；
- 文本和视觉证据可追溯到精确 revision-bound Ref；
- 找不到证据时能够形成诚实的部分结果，而不是无限搜索或伪造完整答案；
- 上下文采用完整公开会话历史、冻结前缀、append-only replay 和状态增量，避免滚动裁剪与重复完整
  快照；
- 完整 Agent/provider/后端执行信息进入既有本地调试时间线，业务数据库只保存业务事实。

### 2.2 非目标

- 不新增独立 Planner 模型、多 Agent、模型投票或领域工作流分支；
- 不让 PageIndex 判断研究充分性、回答问题或保存 Agent 状态；
- 不让模型直接操作 PageIndex HTTP endpoint、搜索索引参数或本地 workspace；
- 不在本阶段改变后端的向量、BM25、混合检索或 reranker 策略；
- 不把完整候选池、工具轨迹、图片 bytes 或中间证据写入业务 `agent.db`；
- 不在同一 turn 切换 provider 或模型；
- 不建设跨 turn 研究检查点恢复；
- 不以不同 provider 输出相同工具轨迹或相同答案文本作为兼容标准。

## 3. 总体流程

一个 turn 的正式流程为：

```text
创建 TurnEnvelope 并冻结 provider/model/scope
        ↓
模型返回一个或多个 function calls
        ↓
Agent 校验调用独立性、能力、scope 和参数
        ↓
控制工具：更新 Agent 状态并按原 call_id 追加 ToolResult/function output
研究工具：调用 PageIndex 或读取 Agent 本地结果集，并按原 call_id 追加结果
终止工具：校验成功后直接结束 turn；校验失败才返回 ToolResult
        ↓
仍需继续时，模型根据 append-only replay 再次判断
```

模型每一轮都隐式判断：当前是否需要研究清单、已有证据是否足够、下一项最有价值的动作是什么、
是否应当澄清或结束。不得增加一次独立的“复杂度分类”模型调用。

## 4. 模块责任

### 4.1 模型负责

- 理解用户问题和研究目标；
- 判断是否需要创建或调整研究清单；
- 选择搜索、导航、文本读取或视觉读取工具；
- 生成搜索 query 和每次调用的短 objective；
- 判断候选证据在语义上是否支持问题；
- 判断证据是否冲突、是否需要继续研究；
- 区分直接陈述、推断和历史回顾；
- 提交完整、部分或证据不足的最终答案。

### 4.2 Agent 代码负责

- 冻结 turn scope、document revision、provider 和 model；
- 管理工具 schema、call ID、串行执行和 function outputs；
- 管理研究清单、检索结果集、继续令牌、Handle 和证据账本；
- 注入 PageIndex scope 和后端技术参数；
- 校验重复调用、依赖调用、能力和引用资格；
- 计算客观进度增量、no-progress 和 token 边界；
- 校验研究完成度、公开 outcome、研究项处置、Observation 和 citation；
- 写入业务结果和完整本地调试时间线。

### 4.3 PageIndex 负责

- 文档和 revision identity；
- 搜索候选身份；
- 文档树、节点摘要和视觉 locator；
- revision-bound 行、页、资产和渲染页面读取；
- 批量输入顺序、公开 warning 和稳定错误语义。

PageIndex 不接收 `research_item_ids`，不保存研究清单，不判断证据充分性，也不生成答案。

## 5. Turn 运行时状态模型

### 5.1 TurnEnvelope

`TurnEnvelope` 在 turn 创建时冻结：

- 用户原始问题；
- 自会话开始以来顺序不变的完整公开业务历史；
- `doc_id + document_revision` 范围；
- 模型文本/视觉能力；
- provider、model 和协议版本；
- 稳定 Agent 规则、工具目录和终止 schema 版本。

Turn 内不得修改这些字段。文档 revision 变化时，受影响的研究状态失效并按稳定错误收敛。

### 5.2 研究清单 ResearchChecklist

研究清单不是工具执行计划，而是“最终答案必须处理哪些独立问题”的可选清单。

简单事实、明确定位、单一证据链和基于已有证据的追问不需要创建清单。多维比较、跨文档综合、
原因/风险/限制并列、冲突处理或明确要求完整覆盖的问题可以创建清单。

清单项至少包含：

```text
research_item_id
question
priority = required | supporting
evidence_requirement
```

约束：

- 软目标为 2 至 6 个语义方面，硬上限 8 个；
- 只有一个方面时应直接研究；
- 不包含工具名、query、node/page、Handle、调用顺序或预设答案；
- ID 由模型提出并由 Agent 校验唯一性和格式；
- 清单创建或结构调整通过 `manage_research_checklist`，且该控制调用必须单独出现。

调整清单必须由新增 ToolResult、Observation、用户范围变化或明确能力阻塞触发，并产生真实结构变化。
换搜索词、翻页、继续读取或证据暂时不足不属于调整清单。清单版本只追加，不原地覆盖；已有证据
关联的项目只能 supersede、拆分或合并，不能静默删除。不设置固定修改次数，由 token、no-progress、
触发事件唯一性和结构变化校验共同约束。

### 5.3 检索结果集 SearchResultSet

检索结果集是 Agent 对一次 `POST /agent/search` 完整响应候选池的 turn-local 不可变快照，不是新的
检索算法、第二个索引或证据容器。

至少保存：

```text
search_result_set_id
source_call_id
query
objective
scope fingerprint
mode_used / warnings / diagnostics
ordered document_hits
ordered node_hits
visible_page_size
```

候选 payload、顺序和检索元数据不可变；已经向模型暴露到哪个位置属于独立的 append-only
`SearchResultPageExposed` 事件和运行时投影，不回写或重排 SearchResultSet。

PageIndex 返回的完整候选顺序必须保留。Agent 第一次只向模型暴露后端 `visible_top_k` 推荐前缀；
未暴露候选只保存在本地结果集中。完整结果写入本地调试时间线，但不整包进入模型上下文。

多个 SearchResultSet 可以在同一 turn 并存。新的搜索不得使旧结果集或其尚可使用的候选 Handle
失效。相同规范化 query 和冻结 scope 再次出现时，不重复调用 PageIndex；Agent 返回已有结果集和
可用 continuation，并把重复行为计入客观 no-progress。

### 5.4 ContinuationRegistry

所有可继续结果使用一次性、不透明的 `continuation_id`。模型调用统一工具：

```text
continue_result(continuation_id, objective, research_item_ids)
```

继续令牌绑定 turn、revision、来源结果、下一位置和处理器类型。使用后立即失效，并在仍有剩余内容时
返回新令牌。模型不直接操作 cursor、offset 或 page size。

对于 SearchResultSet，继续操作只读取 Agent 本地状态，不再次调用 PageIndex。对于节点子级或证据
分页，Agent 可以使用令牌中保存的 revision-bound Ref 和后端 cursor 调用相应 PageIndex endpoint。

### 5.5 HandleRegistry

只有已向模型暴露且可以继续操作的候选、节点、页面、资产或行范围才创建 Handle。未暴露的完整
候选池只存在于 SearchResultSet。

Handle 继续保持 turn-local、opaque、scope/revision-bound。新的搜索不能批量失效旧搜索 Handle；
Handle 在消费、确定性失败、显式失效、stale revision 或 turn 结束后失效。固定 Handle 总数不得被
用作整个研究 turn 的正式终止预算；实现可以通过回收已消费 Handle、分页暴露和 token 边界保护内存。

### 5.6 证据账本 EvidenceLedger

Observation 是不可变证据记录，至少包含：

```text
observation_id
source_kind
source_ref
content
content_hash
created_call_id
parent_observation_id
metadata
attachment_refs
```

文本来源可以按 `source_kind + exact source_ref` 去重。派生视觉发现必须按
`parent_observation_id + content_hash + finding_type` 区分，不能因来源页面相同而只保留第一条。

Observation 本身不固定归属某个研究问题。研究问题与证据通过 append-only 事件关联：

```text
EvidenceLinked(observation_id, research_item_id, source_call_id)
```

同一证据可以支持多个研究项而不修改 Observation。

### 5.7 研究进度 ResearchProgress

代码只维护客观进度，不判断语义充分性。每个研究项可以投影为：

```text
unattempted
attempted_no_evidence
candidate_evidence
blocked
```

代码记录关联 call IDs、SearchResultSet、Handle、Observation 和公开错误。`supported`、`conflicted`
或 `insufficient` 只在模型提交最终研究结果时出现，不能由代码根据 Observation 数量自动推断。

### 5.8 ReplayLog 与 ControlState

规范化语义 replay 只追加：

- 模型 function calls；
- ToolResult/function outputs；
- ChecklistCreated/ChecklistRevised；
- SearchResultSetCreated/SearchResultPageExposed；
- ObservationCreated/EvidenceLinked；
- ResearchProgressDelta；
- stop reason 和 finalization 状态。

Provider 原生 replay 由配套 Provider Spec 维护，不能被统一事件日志替代。

`ControlState` 只保存 token、连续无进展、必须收敛、provider/后端错误和停止原因。每轮不得重新
序列化全部 handles、observations、候选池或研究状态快照。

## 6. 模型工具合同

### 6.1 工具分组

Agent 暴露三类 function tools：

| 类别 | 工具 | 执行位置 |
| --- | --- | --- |
| 控制工具 | `manage_research_checklist`、`record_visual_findings` | Agent 内部 |
| 研究工具 | `search`、`continue_result`、`inspect`、`read_text`、`locate_page`、`view_page`、`view_asset` | Agent/ PageIndex |
| 终止工具 | `submit_answer`、`request_clarification` | Agent 内部 |

研究工具共享 Agent 元数据：

```text
objective
research_item_ids
```

这些字段用于研究状态和调试，不进入 PageIndex HTTP body。PageIndex 参数由 Agent 从冻结 scope、
Handle、自然坐标和配置中生成。

### 6.2 单响应调用规则

- 一个模型响应最多接受三个相互独立的研究调用；
- Agent 按模型返回顺序串行执行；
- 依赖 sibling 新产生 ID、Handle、Observation 或 continuation 的调用必须等下一轮；
- 超出边界或存在依赖的调用不执行，但保留原 call ID 并返回确定性 ToolResult；
- 控制工具和终止工具必须单独出现；
- `submit_answer` 不能与尚未返回结果的研究调用混合；
- 合法终止调用成功后直接结束 turn，不生成 function output 或额外 provider 请求；终止校验失败时
  保留原 call ID 并返回结构化 ToolResult；
- 普通 assistant 文本不是正式动作，必须被视为协议错误并有界修复。

## 7. PageIndex 接口配合

### 7.1 搜索

模型只提供 query、objective 和研究项关联。当前阶段不向模型暴露向量/BM25/混合模式、union 数量、
reranker、degraded、候选规模或内部 top-k。

Agent 使用后端当前默认策略：`mode=auto`、`bm25_union_top_k=0`，并读取实际 `mode_used`、warnings、
diagnostics 和完整候选池。后端决定实际检索实现，后续若需要扩展检索策略必须单独修改后端规范。

公开 `/agent/search` 请求没有 `top_k` 字段。Agent HTTP client 中没有进入请求体的 `top_k` 形参是
无效接口，应删除而不是假装传递。候选规模由后端配置控制；Agent 通过 SearchResultSet 展开已有
完整候选池。

### 7.2 导航与证据

| 模型工具 | PageIndex 能力 | 结果资格 |
| --- | --- | --- |
| `search` | `/agent/search` | 导航，不可引用 |
| `continue_result` | 本地结果集或保存的后端 cursor | 导航，不可引用 |
| `inspect` | descriptors、`/agent/tree*` | 导航，不可引用 |
| `locate_page` | `/agent/evidence/refs` | locator，不可引用 |
| `read_text` | evidence refs、lines、pages | 文本 Observation，可引用 |
| `view_page` | rendered pages | 原始视觉来源，需结构化发现后引用 |
| `view_asset` | extracted assets | 原始视觉来源，需结构化发现后引用 |

搜索命中、树摘要、caption、visual summary、Page Handle 和 SearchResultSet 永远不能进入最终
`evidence_ids`。

### 7.3 批量与错误

PageIndex batch 顺序和 per-item error 必须保留。成功项可以登记状态，失败项形成 warning/error；
`stale_revision` 使相关 Ref、SearchResultSet、Handle、continuation 和 Observation 失效。由于
TurnEnvelope 的 revision 已冻结，当前 turn 必须终止；新 revision 只能在新 turn 中重新冻结和研究。
后端技术错误不得被模型改写为文档事实。

## 8. 文本证据读取

证据读取阶段必须生成有界、完整、可感知是否结束的证据单元，不得在上下文投影时静默
`text[:N]`。

- Markdown 使用精确 line range；
- PDF 优先按物理页或稳定页面块；
- 超长结果拆成多个 Observation，并记录 `part_index/part_count`；
- 尚未读完时返回 continuation；
- 后端原始完整结果可保存在本地调试记录中；
- 模型收到的 Observation 内容必须与最终 citation 的 source_ref 对应。

Observation 创建时，完整有界内容只作为一次 ToolResult 进入 replay。后续只追加 ID、关联和进度
增量，不再复制完整 Observation 列表。

## 9. 视觉证据固化

视觉证据采用两阶段合同。

第一阶段，`view_page` 或 `view_asset`：

- 获取并校验图片 bytes；
- 创建 `rendered_page` 或 `asset` 原始视觉来源 Observation；
- 登记 attachment 和 revision-bound source_ref；
- 将图片作为动态多模态输入提供给下一模型步骤；
- 原始视觉来源本身不包含具体文档事实文本。

第二阶段，模型看到图片后单独调用 `record_visual_findings`：

```text
source_observation_id
research_item_ids
findings[]:
  finding_type = transcription | description | inference
  text
  location_hint
```

Agent 只接受当前 turn 中、确实已向当前模型展示的视觉来源。每条 finding 生成派生 Observation，
继承原始 source_ref 并绑定 parent observation。最终文档 claim 应引用派生视觉 Observation，citation
解析到原始页面或资产。

固化只能保证可追溯和可复查，不能证明模型绝对没有看错。重要数字应优先与 parsed text 交叉验证；
无法验证时保留表格行列、单位、页面和完整调试记录。视觉 inference 在最终答案中必须使用推断语气。

图片是一次性动态尾部输入，不进入业务消息或每轮完整状态快照。它只在视觉模型生成
`record_visual_findings` 所需的模型请求中出现；结构化视觉发现完成后，后续常规模型上下文不再携带
原始图片、base64 或图片 URL，只使用文本化 finding 和 source_ref。原始 bytes 仍可进入开发调试
时间线；provider 原生 item 与该一次性输入的保留规则由配套 Provider Spec 决定。

## 10. 找不到证据时的行为

一次搜索或一个 SearchResultSet 耗尽不等于证据不存在。模型可以：

1. 使用不同术语、原文短语或语言重新搜索；
2. 检查文档树、父子节点和邻近页面；
3. 切换文本、页面或视觉证据路径；
4. 根据 scope 歧义请求用户澄清；
5. 在替代路径仍无证据时标记研究项不足。

“本次研究未找到”不能写成“文档没有披露”。只有文档明确陈述未披露、不适用或不存在时，才能
依据相应 Observation 形成文档事实。

无证据的研究项提交：

```text
disposition = insufficient
missing = 尚缺少的可验证信息
evidence_ids = 已有但不完整的证据，可为空
```

最终答案可以诚实回答已有部分，并明确当前选定材料无法支持的比较或结论。

## 11. 最终化合同

### 11.1 终止工具

正式结束只通过：

- `submit_answer`；
- `request_clarification`。

终止工具必须单独出现。成功的 `submit_answer` 结束 turn，不需要再向 provider 发送 function output。
校验失败时，Agent 返回结构化错误，允许同 provider 在 token/no-progress 边界内修正。

### 11.2 结果类型与研究完成度

为避免与现有 Application DTO 混淆，turn 的三个状态轴必须分开：

- 生命周期 `lifecycle_status`：`running | completed | failed | interrupted`；
- 公开结果 `outcome`：继续兼容 `answered | insufficient_evidence | clarification_required`；
- `submit_answer` 的研究完成度 `research_status`：

```text
complete
partial
insufficient
```

- `complete`：问题已被完整处理；存在研究清单时，所有 required 项都形成受证据支持或准确报告的
  冲突结果；
- `partial`：至少形成一个有意义且有合格来源的答案块，同时用户问题仍有明确缺失方面；存在研究
  清单时，至少一个 required 项为不足；
- `insufficient`：无法形成有意义的文档答案或历史回顾答案。

没有研究清单时不得为了通过校验而创建虚假单项清单：纯文档答案根据 AnswerBlock 支持关系和
`missing_aspects` 判断完成度；纯 `history_recall` 回答可以在没有 Observation 时为 `complete`；混合
回答分别校验历史 message IDs 和当前 turn evidence IDs。

公开映射保持确定：`complete` 和 `partial` 映射为 `outcome=answered`，`insufficient` 映射为
`outcome=insufficient_evidence`。`research_status` 是最终业务事实，应随最终结果持久化并可供 UI
区分完整与部分回答；它不是 TurnRecord 生命周期 `status`。

成功 `request_clarification` 映射为 `outcome=clarification_required`、生命周期 `completed`，且不设置
`research_status`。provider 或内部失败映射为生命周期 `failed`，不伪装成上述任何正常 outcome。

### 11.3 研究项处置

```text
supported
conflicted
insufficient
```

`supported` 必须引用有效 Observation。`conflicted` 必须引用冲突依据并在答案中报告差异。
`insufficient` 必须说明缺失信息，并且应有真实研究尝试、明确能力阻塞或 stop reason；未尝试的
required 项目不能被模型直接标记为不足以提前结束。只有进入 must-finalize、达到硬资源边界或存在
明确能力阻塞时，未尝试项才可随客观 stop reason 收敛为不足。

### 11.4 AnswerBlock

继续使用：

```text
claim_type = direct | inference | history_recall
```

direct/inference 必须绑定当前 turn evidence IDs；history recall 只能绑定冻结完整公开历史中的 message IDs。
推断必须使用推断语气。搜索结果、导航、模型常识和未查看视觉线索不能支持文档 claim。

### 11.5 代码校验边界

代码验证：

- required 清单项都有处置；
- `research_status` 与研究项处置、AnswerBlock 和 `missing_aspects` 一致；
- lifecycle status、公开 outcome 和 research status 的映射合法；
- evidence IDs 存在、scope/revision 合法；
- 视觉 finding 可追溯到已展示原始视觉来源；
- citation 只来自合格 Observation；
- `insufficient` 具有缺失说明和客观研究轨迹；
- 终止动作未与研究调用混合。

代码不增加第二个 LLM 判断“证据在语义上是否支持结论”。语义充分性属于当前研究模型；完整调试
时间线用于开发阶段纠错和评测。

## 12. 上下文与缓存布局

每次模型请求按固定顺序组织：

1. L0 全局稳定前缀：Agent 规则、工具定义、终止 schema、协议版本；
2. L1 会话稳定前缀：冻结 scope/revision、capabilities，以及自会话开始以来顺序不变的完整公开
   user/assistant 消息；当前问题作为最后一条公开 user 消息；
3. L2 Turn 冻结和 append-only replay：当前问题所需的冻结 turn 语义、provider output、function
   calls、ToolResult 和状态增量；
4. L3 动态尾部：仅在状态真正变化时追加的 token/no-progress、must-finalize、stop reason，以及只
   使用一次的临时图片。

“完整公开历史”只包含业务会话消息、最终回答、澄清和可公开引用，不包含前一 turn 的 provider
reasoning、内部工具 replay、候选池或调试事件。前一 turn 的内部执行继续完整保存在
`sessions.sqlite3`，但新 turn 不把它们作为模型上下文复用。

当前阶段不使用“最近 N 条”窗口，不滚动删除旧消息，也不实现历史摘要或压缩。新 turn 创建前若完整
公开历史、当前问题和必要输出余量已经无法放入当前模型的实际上下文窗口，则拒绝启动新 turn，并
返回稳定的 `context_capacity_exhausted` 错误；不能静默裁剪。未来引入压缩时，只允许在 turn 边界
生成一次不可变摘要检查点并开启新的上下文纪元，不得每轮重算摘要；该功能不属于本 Spec 当前实施
范围。

统一上下文投影必须使用确定性顺序和稳定序列化。工具/schema 顺序、固定文案、字段顺序和空值处理
不得随请求变化；时间戳、request/turn ID、缓存统计和每轮 budget 不得进入稳定前缀。OpenAI 和
DeepSeek 共享这一套前缀布局和历史策略，不维护两套业务缓存算法。

不得每轮重新发送：

- 全部 ResearchContext JSON；
- 全部 Observation/Handle/SearchResultSet 快照；
- 每轮变化的 remaining 工具次数；
- 已经进入 replay 的证据原文副本。

provider adapter 只处理 wire 差异：OpenAI 可以增加稳定 `prompt_cache_key` 和 cache breakpoint；
DeepSeek 省略不支持的显式参数并使用自动前缀缓存。具体参数和统一 usage 投影由配套 Provider Spec
定义。

## 13. 资源、无进展与收敛

不使用整个 turn 的工具总次数或视觉总次数作为正式预算。正式资源边界沿用 Provider Spec：

- 单请求输入继续研究/硬边界根据当前模型实际 `context_window`、本次 `max_output_tokens`、协议余量和
  一次 finalization 所需余量动态计算，不使用统一的 192K/256K 固定值；
- 单 turn 累计输入软/硬上限：900K / 1M；
- 无法估算的图片仅在其一次性视觉请求中按每张 8K input tokens 预留。

继续保留局部风险边界：

- 一个模型响应最多三个独立研究 calls；
- 每个 PageIndex batch、单条证据、附件字节和 HTTP timeout 有界；
- 完全相同且无新状态的动作拒绝；
- continuation 一次性；
- 连续三次没有新增候选页、可操作 Handle、Observation、EvidenceLink 或有效状态变化时进入
  must-finalize。

must-finalize 时只允许 `submit_answer` 或 `request_clarification`。此时允许尚未尝试的 required 项按
客观 stop reason 处置为不足，但必须列出缺失信息，不能伪装成已经研究。达到单 turn 900K 软边界
同样进入 must-finalize；达到当前模型单请求硬边界或单 turn 1M 硬边界、无法再调用模型时，代码形成
明确 `research_status=insufficient`、`outcome=insufficient_evidence` 和 `context_limit` stop reason，
不伪装成模型答案。缓存命中 token 仍计入单 turn 累计输入。

## 14. Provider 生命周期

Provider 和 model 在 TurnEnvelope 创建时冻结。Turn 内只允许同 provider、同 model、同输入语义的
有界 transport 重试。重试耗尽后：

- 当前 turn 以 `model_unavailable` 或等价稳定错误失败；
- 不生成部分模型答案；
- 不切换 provider；
- 不迁移 provider reasoning、replay 或运行时证据到另一 provider；
- 用户或应用切换 profile 后只能创建新 turn。

如未来需要复用失败 turn 的研究成果，必须设计显式研究检查点功能，不能作为 transport failover。

## 15. 持久化与调试

`.local/runtime/agent/agent.db` 只保存业务会话、turn、消息、公开进度、最终结果和 citations。

既有 `.local/runtime/sessions.sqlite3` 在开发阶段完整保存：

- TurnEnvelope 和模型步骤；
- provider 原始请求、响应、reasoning 和原生 replay；
- function calls、ToolResult 和 call ID；
- ResearchChecklist、SearchResultSet、continuation、Handle、Observation 和 EvidenceLink 事件；
- PageIndex HTTP 请求、响应、错误、usage 和延迟；
- 原始视觉 bytes、模型视觉输入和结构化 finding；
- stop reason、协议修复和失败状态。

调试库不脱敏业务内容，但必须排除 API key、Authorization、Cookie 和鉴权 header。它是被动观察，
不驱动 turn、不恢复状态、不改变证据资格，也不自动清理。

## 16. 分阶段实施顺序

### 阶段 A：合同与状态事件

- 新增函数工具 DTO 和统一 ModelStep；
- 新增 TurnEnvelope、ResearchChecklist、SearchResultSet、ContinuationRegistry；
- 新增不可变 EvidenceLedger、EvidenceLinked 和 ResearchProgressDelta；
- 新增带 `research_status=complete | partial | insufficient` 的终止 DTO；
- 保持现有流程可测试，不同时重写全部 transport。

### 阶段 B：检索结果集与继续读取

- 删除 Agent HTTP client 无效 `top_k`；
- 保存完整 PageIndex 搜索候选池；
- 实现推荐前缀暴露和 `continue_result`；
- 支持多个结果集并存；
- 新搜索不再批量失效旧候选 Handle。

### 阶段 C：证据账本与视觉固化

- Observation 不可变和内容 hash；
- EvidenceLink 独立事件；
- 有界证据分片和 continuation；
- `record_visual_findings` 与派生视觉 Observation；
- 最终 citation 解析父视觉来源。

### 阶段 D：函数调用研究循环

- 用原生 function calls 替换 Decision 主路径；
- 加入控制工具和终止工具互斥；
- 实现多调用独立性、串行执行和确定性错误 outputs；
- 实现研究清单、客观进度和最终化校验。

阶段 D 先使用 scripted model/capture session 验证 provider-neutral 编排和业务合同。它在阶段 E
接通两家 provider 的原生 item replay 前，不得宣称真实多步 Provider 主路径已经完成。

### 阶段 E：Provider replay、缓存与完整可观测性

- OpenAI/DeepSeek 原生 replay 与统一语义事件双轨记录；
- 稳定前缀、增量 replay 和临时图片布局；
- usage、token 边界、重试和 provider failure；
- 既有 `sessions.sqlite3` 完整 Agent 时间线。

每个阶段必须先通过局部合同测试再进入下一阶段；真实 provider smoke 在 D/E 合流后执行。

## 17. 验收场景

### RLF-S1：简单事实直接研究

简单问题不创建研究清单，模型直接 search/read_text/submit_answer。答案引用合格 Observation，规划机制
不增加额外模型调用。

### RLF-S2：复杂问题研究清单

多维比较创建 2 至 6 个研究项，工具调用关联研究项。模型可以在新证据触发时结构调整，但换 query
或翻页不会生成计划版本。

### RLF-S3：完整检索结果集展开

PageIndex 返回超过 `visible_top_k` 的候选。Agent 只暴露首批，`continue_result` 本地展开下一批且不
重复调用 `/agent/search`；多个结果集同时有效。

### RLF-S4：导航与证据隔离

search、inspect、locator 只能产生导航；read_text 产生文本 Observation。最终答案尝试引用导航 ID
时必须失败。

### RLF-S5：证据缺失与部分答案

一个 required 研究项在替代 query、树导航和可用证据路径后仍无结果。模型提交 `partial`，准确说明
缺失信息，不把 no-match 写成“文档未披露”。

### RLF-S6：视觉证据固化

OpenAI 视觉 profile 先生成原始视觉来源，再调用 `record_visual_findings` 生成派生证据并完成引用。
图片只进入生成该 finding 所需的一次模型请求，之后的常规模型上下文只保留 finding 和 source_ref。
DeepSeek 非视觉 profile 不暴露视觉工具，并对视觉必需方面形成不足结果。

### RLF-S7：append-only 证据上下文

多轮工具读取产生多条 Observation。每条原文只在创建 ToolResult 中出现一次，后续只追加关联和状态
增量；Prompt 不重复完整 Observation/Handle/SearchResultSet 快照。跨 turn 完整保留公开业务消息，
不使用最近 N 条滚动窗口，也不带入上一 turn 的内部 provider replay。

### RLF-S8：最终化和硬收敛

验证 lifecycle status、公开 outcome、complete/partial/insufficient、conflicted、clarification、
协议错误和 must-finalize 的映射。重复或无进展模型在连续三次后不能继续研究。

### RLF-S9：Provider 失败终止 Turn

同 provider 重试耗尽后当前 turn 失败。系统没有 turn 内 provider 切换、replay 迁移或隐式续跑。

## 18. 自动化与真实验证

自动化测试至少覆盖：

- 所有 function tool schema 和互斥规则；
- 研究清单创建、版本、触发条件和研究项 ID；
- SearchResultSet 完整池、推荐前缀、重复搜索和多个结果集；
- continuation 一次性、过期、stale revision 和本地展开；
- 新搜索不失效旧候选 Handle；
- 导航不可引用、文本/视觉派生 Observation 可引用；
- Observation 去重、视觉 finding identity、EvidenceLink 多对多；
- 超长证据分片，无静默截断；
- supported/conflicted/insufficient、complete/partial/insufficient、公开 outcome 和生命周期状态的
  一致性，包括无研究清单和纯 history recall；
- 完整公开历史不使用滚动窗口，前一 turn 内部 replay 不进入新 turn，稳定前缀投影具有确定性；
- 新 turn 超过当前模型动态输入硬边界时返回 `context_capacity_exhausted`，单 turn 900K/1M 和
  no-progress 边界分别生效；
- 图片只进入生成视觉 finding 的一次请求，finding 后续请求不再包含原始图片输入；
- token、batch、attachment 和 timeout 边界；
- provider 固定、同 provider 重试和失败 turn；
- 调试库与业务库职责隔离。

真实 smoke 至少覆盖：

1. OpenAI 简单文本问题；
2. DeepSeek 简单文本问题；
3. 两家各一个多步工具研究问题；
4. 一个需要 SearchResultSet 展开的复杂问题；
5. OpenAI 视觉证据固化；
6. 一个 partial/insufficient 场景；
7. 缓存、usage 和完整调试时间线检查。

## 19. 需要人工确认的变化

以下变化不得在 Plan 或实现中自行引入：

- 改变 PageIndex HTTP contract 或让后端保存 Agent 状态；
- 向模型暴露后端向量/BM25/混合检索参数；
- 重新引入固定 QueryPlan、独立 Planner 模型或多 Agent；
- 把搜索/导航结果变成 evidence；
- 允许视觉原始来源在没有结构化 finding 时支持具体文档 claim；
- 将中间候选、证据正文、图片或 provider replay 写入业务 `agent.db`；
- 使用 turn 总工具次数作为正式预算；
- 在当前阶段引入滚动历史窗口、静默裁剪或自动历史压缩；
- 在同一 turn 切换 provider/model 或迁移原生 replay；
- 自动清理或轮转开发调试库；
- 改变 complete/partial/insufficient 和 supported/conflicted/insufficient 语义。

## 20. 完成标准

1. 正式研究循环只使用函数调用动作，不依赖 Decision 业务主路径；
2. 简单问题不因研究清单增加固定调用，复杂问题可维护可审计清单；
3. 后端完整候选池保存为 SearchResultSet，并能无重复检索地继续展开；
4. 多个结果集和候选 Handle 生命周期正确；
5. PageIndex 搜索、导航和 evidence 责任边界不变；
6. Observation 不可变，EvidenceLink 与研究项关联正确；
7. 文本证据不静默截断，视觉证据完成两阶段固化；
8. complete、partial、insufficient、公开 outcome、生命周期状态和研究项处置通过本地校验；
9. 找不到证据时不生成错误的“未披露”事实；
10. 上下文完整保留公开历史，采用统一冻结前缀和 append-only 增量，不滚动裁剪或重复完整状态快照；
11. token/no-progress 和局部资源边界能够稳定收敛；
12. OpenAI/DeepSeek 使用同一业务工具和证据合同，各自保留原生 replay；
13. Provider 在 turn 内不可变，失败后 turn 终止；
14. 完整开发调试时间线进入现有 `sessions.sqlite3`，业务 `agent.db` 保持干净；
15. 自动化合同测试和真实 smoke 产生与能力边界匹配的证据。

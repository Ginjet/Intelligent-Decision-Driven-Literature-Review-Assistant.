# Agentic RAG 工具协议闭环修复执行计划

状态：已实施；自动化闭环完成，真实文本 smoke 为 partial/answered，vision smoke 因 provider 502 为 unknown

日期：2026-08-04

依据：

- 当前研究工具规范：`docs/spec/26-8-4-agentic-rag-research-tools-spec-zh.md`
- 当前研究工具实施计划：
  `docs/plan/26-8-4-agentic-rag-research-tools-implementation-plan-zh.md`
- PageIndex HTTP 契约：`docs/backend-api.md`
- 2026-08-04 对当前 Agent、RAG、工具输入输出、handle 生命周期和完整问答链路的代码审查

本计划是现有 Agentic RAG 实施计划的闭环修复，不重新引入 QueryPlan、固定 bootstrap search、
长期候选池或 Backend 回答接口。实现顺序优先修复最可能让完整问答链路失效的协议问题，并要求
每个切片结束后 Demo 仍可运行。

实施记录：Slice 1-5 已落地并由 `tests/pageindex_agent` 与 Ruff 验证；Slice 6 的安全 smoke runner
写入 `.local/agent-runs/tool-protocol-closure/`。2026-08-04 Markdown 文本 profile 初次因真实模型连续
产生无进展工具参数而分类为 `unknown`；补充 locator 提示、structured tool-call 兼容和 repair 规范化后，
真实 smoke 已恢复为 `answered`（runner 状态为 `partial`，含 citation）。vision profile 仍因 provider
502 分类为 `unknown`；自动化 scripted/HTTP 证据仍保留在测试中。

## 1. 目标与结论

当前 PageIndex Backend 已提供完成文档问答所需的基础能力：revision-bound identity、候选搜索、
descriptor、完整树、node guide、Markdown 行证据、PDF 页面证据、页面渲染和提取资产。当前主要
缺口位于 Agent 工具映射和 turn-local 状态语义：Backend 能力存在，但部分工具之间不能稳定衔接。

本计划完成后，至少必须稳定支持以下主路径：

```text
文本事实：search -> inspect -> read_text -> observation -> answer
直接坐标：read_text(line/page/node coordinate) -> observation -> answer
大树导航：inspect(document) -> inspect(root/child) -> read_text -> answer
PDF 文本：search/inspect -> node/page handle -> read_text -> answer
PDF 视觉：inspect/locate_page -> page/asset handle -> view_page/view_asset -> answer
部分失败：batch partial success -> 保留正确 identity -> 继续读取或收敛
```

完成标准不是“工具调用不报错”，而是：

1. 每个成功导航动作都留下模型下一步可使用的 handle 或自然坐标；
2. 任何失效、消费、重试和部分失败都不会悄悄破坏其他有效对象；
3. 导航进展与可引用证据在合同、预算和 UI 中明确区分；
4. 大文档和长证据不会因静默截断而产生虚假的完整性；
5. scripted/mock 证明代码合同，真实 LLM + 真实 PageIndex smoke 证明实际主链路。

## 2. 冻结边界与非目标

### 2.1 保持不变的边界

- PageIndex 继续只负责 document identity、revision、navigation 和 evidence；不保存 Agent 任务状态，
  不判断 sufficiency，不生成最终答案。
- Agent 继续拥有 objective、handle、observation、预算、工具策略、历史上下文、答案和 citation。
- navigation、descriptor、tree、guide 和候选均不可作为最终答案 evidence。
- 最终文档事实只能引用当前 turn 已登记 observation；历史回顾继续使用 `history_message_ids`。
- handle 只在当前 turn 有效，不持久化，不跨 turn 恢复。
- 本计划不修改 `index_tree/api` 的公开 endpoint 或请求/响应 DTO。
- 保留 `Decision(action="tool|answer|clarify")`，不新增 `finish` 工具或固定工具调用序列。

### 2.2 本计划不处理

- 不新增 planner、memory layer、Claim Ledger、向量数据库、后台 worker 或并发依赖图；
- 不调整 PageIndex parser、索引算法、embedding 或 reranker 模型质量；
- 不把完整工具 trace、文档正文、图片 base64 或 provider payload 写入持久会话；
- 不在本计划内引入第二个语义裁判模型。现有代码继续校验证据资格；回答与证据是否真正蕴含由
  当前模型决策和真实验收评估。本项若要升级为独立 verifier，需先更新 Spec 并单独确认成本和行为。

## 3. 审查确认的当前缺陷

| 优先级 | 缺陷 | 当前影响 | 目标状态 |
| --- | --- | --- | --- |
| P0 | `inspect` 消费 candidate 后不返回同节点的 node handle | `search -> inspect -> read_text` 复用过期 handle | `inspect` 成功后原子地用 node handle 替换 candidate |
| P0 | Backend `visual_items.page` 与 Agent `physical_page` 不匹配 | page-only visual 不产生 page handle | Adapter 明确转换为 `physical_page` |
| P0 | `read_text` 声称接受 handle，但不接受 page handle | `locate_page -> read_text` 不能读取 parsed PDF text | 按 handle kind 分发到 node、page、line evidence |
| P0 | `tree_roots/node_guide` 未进入 ResearchTools | 大树只能看到根，不能稳定向下导航 | `inspect` 映射完整树、roots、guide 和 cursor |
| P1 | `status=progress` 同时表示导航、handle 和 evidence | no-progress 与 UI 含义失真 | 保留 status 兼容性，增加代码计算的 effect/delta |
| P1 | handle 在 Backend 成功前消费 | batch 无效项或临时失败会损失有效 handle | resolve、执行、登记、commit 四阶段处理 |
| P1 | batch 先删除失败项再与 refs `zip` | 成功结果可能绑定到错误 ref | 全程保留 input index 和请求 identity |
| P1 | 工具签名执行前登记且只做 JSON 字符串比较 | 临时错误不能安全重试，objective 可绕过 duplicate | 使用 canonical identity + state version，区分 attempt/completed |
| P1 | 新 search 清除 candidate/node/page/asset 全部 handle | 多目标研究丢失已定位页面和资产 | 只淘汰旧 candidate generation，保留后续能力 handle |
| P1 | 长文本截 12000 字、PDF 节点只读前三页且无提示 | 关键证据可能静默遗漏 | 返回实际覆盖范围、truncated 和 continuation |
| P2 | search 丢弃 document hits、候选总数和继续信息 | 文档级命中和后续候选不可利用 | 保留有界候选、文档导航和候选统计 |
| P2 | 现有测试只覆盖 `search -> read_text` happy path | 绿测不能证明 inspect 链路 | 增加协议回归、HTTP 集成和真实 smoke |

## 4. 目标工具协议

### 4.1 ToolResult 保持兼容并增加状态增量

现有 `status=progress|no_match|blocked|error` 保留，避免一次修改 Prompt、Graph、UI 和既有测试的
全部判定。新增由 Agent 代码计算而非模型填写的 `effect`：

```json
{
  "objective": "确认报告截止日期",
  "status": "progress",
  "effect": {
    "kind": "navigation",
    "new_navigation": 1,
    "new_actionable_handles": 1,
    "new_observations": 0
  },
  "handles": [
    {
      "handle": "h_009",
      "kind": "node",
      "ref": {"doc_id": "doc_1", "node_id": "0004"}
    }
  ],
  "observations": [],
  "navigation": [],
  "continuation": null,
  "warnings": [],
  "error": null
}
```

约束：

- `effect.kind` 为 `navigation | evidence | mixed | none`；
- `new_observations > 0` 才能向 UI 发出 evidence 事件；
- 第一次获得未见过的导航 identity 或可执行 handle 可以是 navigation progress；
- 重复 descriptor、重复 observation、只换 objective 的相同动作不产生新 delta；
- `status=progress` 必须至少有一个正 delta，否则降为 `no_match` 或稳定的 duplicate/no-progress 结果；
- no-progress streak 根据 delta 更新，不能只根据 `status` 字符串更新。

### 4.2 Handle 类型和允许的后续动作

| Handle kind | 来源 | 可用于 | 生命周期 |
| --- | --- | --- | --- |
| `document` | document search hit、scope/tree roots | `inspect` | 成功展开后可失效并返回 root/node handles |
| `candidate` | node search hit | `inspect`、`read_text`、`locate_page` | 单次选择；成功后消费并产生后继 handle/observation |
| `node` | `inspect` descriptor/guide/tree | `inspect`、`read_text`、`locate_page` | turn-local、有限操作次数；成功操作后提交使用次数 |
| `page` | `locate_page`、node evidence、visual item | `read_text`、`view_page` | turn-local；parsed text 与 visual read 分别去重 |
| `asset` | descriptor/page/node evidence | `view_asset` | turn-local；按 asset identity 去重 |
| `line_range` | node evidence continuation | `read_text` | 读取当前 chunk 后失效或产生下一 continuation |

Candidate 仍然是短期导航对象，但 `inspect(candidate)` 不能把它变成死路。成功结果必须包含同一
revision-bound NodeRef 的新 `node` handle。Node handle 不再因为 kind 是 `node` 就在第一次消费时
无条件失效；Registry 按剩余次数和已执行 operation 管理，turn 结束统一清空。

### 4.3 工具输入选择器

为兼容严格 function schema，现阶段保留扁平 nullable 参数，但每个工具必须在代码中验证“恰好一种
定位方式”，禁止依赖字段优先级默默忽略冲突参数：

- `inspect`：handles、`doc_id+node_id`、document target 三选一；
- `read_text`：handles、node coordinate、page coordinate、完整 line range 四选一；
- `locate_page`：candidate/node handle 或 `doc_id+physical_page` 二选一；
- `view_page`：page handle 或 `doc_id+physical_page` 二选一；
- `view_asset`：asset handle 或 `doc_id+asset_id` 二选一。

工具 description 必须明确列出接受的 handle kind、自然坐标和成功后的输出，不要求模型推断内部
PageIndex endpoint。

### 4.4 原子消费和错误语义

每次 handle 工具调用按以下顺序执行：

```text
validate selectors
  -> resolve all handles without consuming
  -> call PageIndex with ordered refs
  -> validate each indexed result
  -> register navigation/handles/observations
  -> commit consumption only for completed items
  -> return ordered result
```

- 本地 selector/handle 校验失败：不消费任何输入 handle，不调用 Backend；
- Backend retryable error：扣减一次工具预算，但保留输入 handle 和 duplicate retry 资格；
- item terminal failure：只提交该 item 的终止状态，不影响同 batch 其他 handle；
- stale revision：保持当前直接终止 turn 的规则；
- duplicate guard 使用规范化后的操作和 ref identity，不允许通过修改 objective、handle 别名或字段顺序
  重复同一无新增状态的动作；
- `retryable`、原始公开 error code 和 input index 必须保留到 Research tool result。

## 5. 模块影响与职责

| 文件/目录 | 计划改动 | 保持边界 |
| --- | --- | --- |
| `pageindex_agent/research/contracts.py` | 增加 `ToolEffect`、continuation 和受约束的 tool result 项；严格校验 progress/delta 一致性 | 不包含 Backend 私有 DTO |
| `pageindex_agent/research/state.py` | HandleRegistry 增加 monotonic ID、active capacity、operation-aware commit；新增 navigation identity/state version；Observation add 返回 created/reused | 不持久化 turn 内状态 |
| `pageindex_agent/research/tools.py` | 修复 handle 转换、visual page 映射、按 kind 分发、selector 验证、tree guide、batch index、continuation | 不判断 sufficiency，不生成答案 |
| `pageindex_agent/research/graph.py` | 根据 effect 更新预算和 progress event；retryable 失败后允许下一 Decision；保留串行执行 | 不自动插入固定 search/inspect/read 流程 |
| `pageindex_agent/research/prompts.py` | 明确导航不是证据、handle 转换、page/node natural coordinate、continuation 用法 | 不用 Prompt 替代代码校验 |
| `pageindex_agent/ports.py` | 如现有类型不足，增加最小 ordered batch item 和结构化 progress 字段 | 不暴露 HTTP 库类型 |
| `pageindex_agent/infrastructure/pageindex_http.py` | 保留 batch input index、公开 error code/retryable；增加受配置控制的 degraded-search 策略 | 不实现研究策略 |
| `pageindex_agent/config.py`、`bootstrap.py` | 仅在需要时增加 `allow_degraded_search`、导航/证据 chunk 上限 | 不改变锁定依赖或 provider 选择 |
| `pageindex_agent/streamlit_app.py` | 仅映射 navigation/evidence/error 三类安全进度；不展示内部 handle 或文档正文 | 不承担工具状态机 |
| `tests/pageindex_agent/` | 增加协议回归、batch、树、视觉、budget、HTTP 和完整 turn 测试 | mock 不冒充真实模型质量 |
| `docs/spec/...` | 实施前同步 effect、原子消费、continuation 的合同补充 | 不修改 PageIndex Backend 职责 |

预计不需要修改 `index_tree/`。如果 Agent 无法仅通过已有 `/agent/tree/*`、`/agent/evidence/*` 和
`/agent/search` 完成切片，必须先暂停并确认公开 Backend API 变化。

## 6. 纵向执行切片

### Slice 1：锁定失败路径并闭合核心 handle 链路

**用户场景**：模型先检查候选摘要，再读取同一节点正文；PDF 模型可从 page handle 读取 parsed text，
视觉项只有 page 而没有 asset 时仍能查看整页。

**实现任务**：

1. 先新增失败回归测试，稳定复现：
   `search -> inspect(candidate) -> read_text(old candidate) -> handle_expired`。
2. `inspect` 在 descriptor 成功登记后创建同一 ref 的 `node` handle，再提交 candidate 消费。
3. direct `inspect(doc_id,node_id)` 同样返回 node handle，避免两种入口行为不同。
4. 将 Backend `visual_items.page` 明确转换为 `physical_page`；有 asset 时可以同时返回 asset handle 和
   page handle，不用 `elif` 丢掉页面 fallback。
5. `read_text` 按 handle kind 分发：candidate/node 走 evidence refs，page 走 parsed pages，line range 走
   evidence lines；asset handle 返回稳定 `handle_invalid`。
6. 移除 HandleRegistry 中 node kind 第一次 consume 必然失效的特殊分支，改为 operation-aware commit。
7. 更新工具 description 和 prompt，明确 `inspect` 返回后必须使用新 node handle，旧 candidate 已失效。

**自动化测试**：

- `test_retrieval_scenarios.py::test_search_inspect_read_text_closes_handle_chain`
- `test_retrieval_scenarios.py::test_direct_node_inspect_returns_readable_node_handle`
- `test_retrieval_scenarios.py::test_page_handle_can_read_parsed_pdf_text`
- `test_visual_flow.py::test_descriptor_page_field_creates_page_and_asset_handles`
- `test_evidence_guards.py` 中补充 handle kind/operation/turn TTL 断言

**完成条件**：四条目标链均能产生 observation 或明确 terminal error；成功的 `inspect` 不再留下无后继
状态；旧 candidate 不再出现在下一 Decision，新 node/page/asset handle 可见且用途明确。

### Slice 2：分离导航、证据和真实 no-progress

**用户场景**：模型检查一个新节点时 UI 显示“获得导航信息”；读取原文后才显示“获得证据”；重复检查
同一节点或重读同一 observation 不会伪造进展并重置 no-progress。

**实现任务**：

1. 在 contracts/state 中加入 `ToolEffect` 和 turn-local navigation identity set。
2. `ObservationRegistry.add()` 返回 observation 与 `created` 标记；重复来源的 objective 变化不产生
   `new_observations`。
3. `HandleRegistry.create_or_reuse()` 对同一 kind/ref/operation 复用活跃 handle，不用新 ID 伪造增量。
4. `record_tool_result()` 只在结果包含非空新 navigation 时替换 latest navigation；失败调用不能清空
   上一步仍可操作的 node/page 信息。
5. BudgetState 使用 effect delta 更新 no-progress；blocked、no_match、重复和零 delta 增加 streak。
6. Graph/ProgressEvent 分别发送 navigation checkpoint、evidence 和 error，不把 descriptor 文案写成证据。
7. Prompt 只接收代码生成的 effect 和剩余预算，不允许模型声明自己取得了进展。

**自动化测试**：

- 首次 descriptor 是 navigation progress，但 observation count 为 0；
- 重复 descriptor、重复 observation、只换 objective 的相同动作增加 no-progress；
- read_text 失败后，仍能看到 inspect 返回的新 node handle和最新导航；
- 三次真实零 delta 触发 `no_progress_limit`，新证据会重置 streak；
- UI progress 记录中 navigation 与 evidence 类型和文案不同。

**完成条件**：`progress` 必须对应可证明的 turn state delta；UI、预算和模型上下文对导航与证据使用
同一套事实，不再只凭工具返回的 status 字符串判断。

### Slice 3：接通大树导航并补齐搜索状态

**用户场景**：搜索不足或完整树超预算时，模型可以从 document/root 节点逐层查看 parent/current/children，
选择子节点并最终读取证据；新搜索不会删除已经定位的 page/asset。

**实现任务**：

1. `search` 保留 Backend 的 document hits、node candidate count、visible prefix 和 warning；输出有界
   document/candidate handles，并标明总数和当前暴露数量。
2. HandleRegistry 使用独立 monotonic counter，容量按 active handles 计算；创建前优先清理 inactive
   record，避免失效历史永久占满 24 个槽位。
3. 新搜索成功后只淘汰旧 candidate/document search generation，不清除 node/page/asset/continuation。
4. `inspect(document)` 调用 bounded document tree；树超预算时为 root nodes 创建 node handles。
5. `inspect(candidate/node)` 获取 descriptor；需要展开时调用 `node_guide`，返回 parent/current/child
   navigation 和 bounded node handles。
6. schema 增加 nullable `cursor` 和有界 `limit`；cursor 只用于 guide children，不由模型猜测内部偏移。
7. guide 有下一页时返回 continuation；无 children、越界 cursor 和空 summary 使用明确状态。

**自动化测试**：

- 完整树 fits 和 requires_navigation 两条分支；
- root -> child -> grandchild -> read_text 的完整 scripted turn；
- guide child pagination 不重复、不遗漏、不污染 evidence；
- document hit 可进入 inspect，不会被误报为 search no_match；
- 第二次 search 后已有 page/asset/node handle 仍可使用，旧 candidate generation 已失效；
- 大量失效 handles 不会提前耗尽 active handle capacity。

**完成条件**：Backend 已有 `document_tree/tree_roots/node_guide` 能力全部可通过 Agent 的 `inspect`
产品工具到达；大文档路径不依赖搜索一定命中最终节点。

### Slice 4：批量原子性、错误保真和安全重试

**用户场景**：一次 inspect/read batch 中第一个 ref 失败而第二个成功时，成功结果仍绑定第二个 ref；Backend
临时失败后模型可以重试原动作，且不会误用已经消费的 handle。

**实现任务**：

1. HTTP Adapter 将 batch 归一化为 ordered items，保留 `input_index`、value/error、公开 code、message、
   retryable 和请求 identity；stale revision 继续上抛。
2. 删除会压缩成功项位置的 `_batch_values()` 用法；所有调用按原始 index 处理 value 或 failure。
3. HandleRegistry 增加 resolve token/commit API；同一工具的所有本地 handle 先验证，再发起 Backend 请求。
4. 对每个成功 item 先登记后继状态再提交消费；retryable item 保留 handle；terminal item 独立收口。
5. duplicate signature 去掉非语义字段和 objective 绕过，基于 canonical ref/action 和 state version；
   retryable error 只记录 attempt，不记录 completed signature。
6. 保持所有工具尝试计入总预算，避免通过网络错误或 duplicate 反复绕过 max actions。
7. 搜索 degradation 只能由 Agent 配置决定，不作为模型参数；默认继续遵守 Backend 的高质量策略，
   配置显式允许时才发送 `allow_degraded=true` 并保留 warning。

**自动化测试**：

- descriptor/evidence/page/asset batch 的 first-fail-second-success 和 middle-fail 场景；
- 混合未知 handle 的本地校验失败不消费其他有效 handle；
- timeout/503 后相同调用可重试，成功后再次调用才触发 duplicate；
- objective、字段顺序和等价 handle 不能绕过 semantic duplicate；
- stale revision 直接终止，公开错误不泄露路径或内部异常；
- degraded search 默认拒绝、显式配置允许、warning 保留三条路径。

**完成条件**：任何 batch 结果都能追溯到原始 input index 和 ref；失败不会造成跨 item 消费；临时错误
可以恢复，确定性重复会收敛。

### Slice 5：证据覆盖范围和 continuation

**用户场景**：目标节点跨越多页或长 Markdown 子树时，模型知道本次实际读了哪些页/行、还剩多少，
并能继续读取，而不是把前三页或前 12000 字误当完整节点证据。

**实现任务**：

1. 删除无说明的字符串硬截断和 page list `[:3]`；限制仍然保留，但必须在结果中表达实际覆盖范围。
2. Markdown node evidence 在调用 `/evidence/lines` 前拆分成有界 line range；每个 observation citation
   只绑定真实读取的行范围。
3. PDF node evidence 每次读取 `max_batch_items` 页；未读页生成有界 page continuation，不一次创建
   无限制 handle。
4. continuation 至少包含 kind、remaining count 和可执行 handle；模型下一次仍通过 `read_text`，不新增
   专用 finish/paginate 工具。
5. 极长单行、空 PDF text、只有 asset 的节点和超过 handle capacity 使用显式 warning/limitation，不能
   静默报告完整 evidence。
6. observation metadata 记录 `truncated`、coverage 和 objective；这些字段可进入当前模型上下文，但不
   改变 citation snapshot 的稳定定位字段。

**自动化测试**：

- 4 页和 10 页 PDF node 分批读取，页码无重复、无遗漏；
- 长 Markdown 子树产生准确 line-range observations 和下一 continuation；
- 单页超长文本明确 `truncated=true`，不引用未实际提供给模型的范围；
- continuation 消费、duplicate 和 turn TTL 与其他 handle 使用相同规则；
- 空文本但有 asset/page 的 PDF 节点不会错误标为完整文本 evidence。

**完成条件**：每个 observation 都能说明模型实际看到的范围；未读内容具有明确 continuation 或限制；
预算耗尽时最终答案能准确报告缺失范围。

### Slice 6：完整问答验收和交付收口

**用户场景**：在锁定依赖和受控本地配置中，使用真实 PageIndex 与真实模型完成 Markdown、PDF 文本、
大树和视觉问答；失败场景输出可定位的 stop reason，不返回固定成功结果。

**实现任务**：

1. 增加一个可复用、非交互 smoke runner 或扩展现有验证脚本；运行产物写入
   `.local/agent-runs/tool-protocol-closure/`，缓存和服务状态写入 `.local/runtime/`。
2. 使用可重建的小型 Markdown、普通 PDF、多页 PDF 和大树 fixture；正式 fixture 才进入 `tests/`，
   临时文档和截图进入 `.local/scratch/`。
3. 记录安全 trace 摘要：tool name、effect counts、handle kind 转换、observation/citation locator、预算、
   stop reason 和公开错误；不保存 prompt、文档正文、图片 bytes、密钥或完整 provider 响应。
4. 对每个场景按 `passed/partial/failed/unknown` 分类；缺少有效凭据或真实视觉能力时不得用 scripted
   session 宣称通过。
5. 更新对应 Spec/Plan 状态和验收记录；只记录真实运行证据，不重写历史验收结果。

**必须覆盖的验收场景**：

| 场景 | 自动化证据 | 真实证据 | 通过条件 |
| --- | --- | --- | --- |
| Markdown inspect 链 | scripted model + real HTTP test app | 真实文本模型 + PageIndex | 实际选择 search/inspect/read_text 并生成合法 citation |
| PDF parsed text | fake model + real PDF evidence endpoint | 真实文本模型 + PageIndex | page/node handle 读取正文，无静默页遗漏 |
| 大树导航 | scripted root/child decisions + real catalog | 真实模型建议运行 | requires_navigation 后能到达深层 node；真实项未跑则标 partial |
| page-only visual | fake image contract | 真实视觉模型 + rendered page | `visual_items.page` 可到 view_page 并产生 visual citation |
| batch partial success | deterministic adapter/service fixture | 不要求外部 provider | identity、消费和 warning 全部正确 |
| no-progress 收敛 | scripted stuck model | 不要求外部 provider | 有界结束且 stop reason 为 `no_progress_limit` |
| 长证据 continuation | deterministic long fixture | 真实模型建议运行 | 覆盖范围明确，能继续或诚实报告限制 |

**完成条件**：P0/P1 缺陷全部有持久回归测试；统一验证命令通过；至少 Markdown inspect 链和一条 PDF
链路完成真实 PageIndex + 真实模型 smoke；视觉能力未真实验证时整体状态不得高于 `partial`。

## 7. 测试和验证命令

### 7.1 切片级验证

所有缓存和临时 pytest 工作区放入 `.local/`：

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"

uv run --frozen --no-sync ruff check `
  pageindex_agent/research `
  pageindex_agent/infrastructure/pageindex_http.py `
  tests/pageindex_agent

uv run --frozen --no-sync pytest `
  -o cache_dir=.local/runtime/pytest-tool-protocol `
  --basetemp=.local/scratch/pytest-tool-protocol `
  tests/pageindex_agent/test_retrieval_scenarios.py `
  tests/pageindex_agent/test_evidence_guards.py `
  tests/pageindex_agent/test_research_loop.py `
  tests/pageindex_agent/test_visual_flow.py `
  tests/pageindex_agent/test_pageindex_http.py
```

### 7.2 全量回归

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"

uv sync --frozen --dev
uv run --frozen --no-sync ruff check pageindex_agent tests/pageindex_agent scripts
uv run --frozen --no-sync pytest `
  -o cache_dir=.local/runtime/pytest-full-tool-protocol `
  --basetemp=.local/scratch/pytest-full-tool-protocol `
  tests/
```

### 7.3 Live smoke

复用现有服务入口，不新增内部服务：

```powershell
uv run --frozen uvicorn index_tree.api.app:create_app `
  --factory --host 127.0.0.1 --port 8000

uv run --frozen streamlit run pageindex_agent/streamlit_app.py `
  --server.address 127.0.0.1 --server.port 8501
```

Live runner 必须显式记录模型 profile、vision capability、PageIndex URL、fixture identity 和最终分类。
外部 provider 不可用属于 `unknown/partial`，不是自动化测试失败，也不能改用固定答案绕过。

## 8. 实施顺序、依赖和提交建议

实施顺序固定为：

```text
Slice 1 核心闭环
  -> Slice 2 真实进展
  -> Slice 3 树与搜索
  -> Slice 4 原子性与重试
  -> Slice 5 证据续读
  -> Slice 6 真实验收
```

每个 Slice 应形成一个可独立审查的提交，建议主题：

1. `Close inspect handle transitions`
2. `Separate navigation and evidence progress`
3. `Connect bounded tree navigation`
4. `Make research batches atomic`
5. `Add evidence continuations`
6. `Validate complete research tool chains`

不得先横向重写所有 DTO 再统一接线。每个提交必须保留可运行主路径，且只在测试证明需要时增加抽象。

## 9. 风险与停止条件

| 风险 | 影响 | 处置 |
| --- | --- | --- |
| Provider 对复杂 `oneOf` function schema 兼容不足 | 工具参数无法生成 | 保留 flat nullable schema，在 Agent 代码中做互斥校验 |
| node guide 返回 children 过多 | handle/context 膨胀 | 使用有界 limit、cursor 和 active handle capacity |
| continuation 增加模型决策轮次 | 更快达到 action budget | 先保证覆盖范围真实，再按 fixture 调整默认 chunk，不提高硬上限掩盖问题 |
| operation-aware handle 复杂度失控 | Registry 变成工具状态机 | 只保存 kind/ref/allowed operation/use count；策略仍由模型决定 |
| degraded search 降低答案质量 | 召回顺序不稳定 | 默认关闭，仅由本地配置显式允许，并在结果中保留 warning |
| semantic citation 仍可能不蕴含 claim | 回答正确性不能由类型系统保证 | 真实问答评估记录限制；独立 verifier 需另行更新 Spec |
| 当前 worktree 有并行未提交修改 | 合并冲突或误覆盖 | 逐文件读取当前磁盘版本，只修改本计划列出的相关区域，不回退他人变更 |

遇到以下情况必须暂停当前切片并请求确认：

- 必须修改 PageIndex 公开 endpoint、DTO、revision 或 evidence identity 才能继续；
- 必须改变 `answered/insufficient_evidence/clarification_required` 或 citation 资格；
- 必须持久化 handle、observation、候选、图片 bytes 或工具 trace；
- 需要引入第二模型 verifier、planner、长期 memory 或新的外部服务；
- 真实 provider 能力不足，且替代路线会改变验收结论；
- continuation 或 tree navigation 需要无界上下文、无界 handle 或无界 Backend 请求。

## 10. 工作区与交付卫生

- 本计划和后续稳定协议文档、源码、测试、可复用脚本属于 durable tracked assets；
- `.env.local`、`.venv/`、现有 datasets/workspace 和未知用户材料保持不变；
- pytest、uv、Ruff、服务日志和数据库统一放入 `.local/runtime/`；
- smoke fixture 临时副本、截图和探针放入 `.local/scratch/`；
- 安全 trace 摘要放入 `.local/agent-runs/tool-protocol-closure/`；
- 不新增根目录 cache、results、temp 或重复测试目录；
- 完成每个 Slice 后检查 `git status --short`、`git diff --check` 和全部 untracked paths；
- 权限受限的既有 pytest 临时目录不在本计划中删除，单独报告，不把清理失败当实现成功或失败。

## 11. 交付定义

本计划实施完成必须同时满足：

1. `search -> inspect -> read_text -> answer` 在 Markdown 和 PDF 文本路径均有持久自动化回归；
2. page-only visual、page handle text read 和大树 node guide 路径可到达；
3. handle 消费、batch partial success、retry、duplicate 和 no-progress 使用同一可验证状态语义；
4. navigation progress 不被表示为 evidence，重复状态不重置 no-progress；
5. 长文本和多页节点不存在无提示截断，未读范围可继续或明确报告；
6. scope、revision、current-turn evidence 和 citation guard 没有放宽；
7. 统一验证命令通过，真实 smoke 按 `passed/partial/failed/unknown` 留下安全证据；
8. 未修改 PageIndex 职责边界，未引入无关基础设施，未覆盖当前 worktree 中的用户修改；
9. 根目录无新增临时文件，所有任务输出按生命周期位于既定 tracked 路径或 `.local/`。

只有以上条件均满足，才能将当前 Agent 工具协议从“部分 happy path 可运行”更新为“完整问答主链路已闭合”。

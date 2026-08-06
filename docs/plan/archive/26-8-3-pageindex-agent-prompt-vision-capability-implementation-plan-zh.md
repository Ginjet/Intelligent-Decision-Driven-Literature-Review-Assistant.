# PageIndex Agent Prompt 与视觉能力改造计划

状态：已完成

本计划是已完成的 PageIndex 本地研究对话 Agent MVP 之后的增量改造计划，范围只有：

1. 重建 Agent 的检索 Prompt；
2. 在 Agent 端增加视觉能力的工具门控。

本计划不覆盖已完成的 MVP，也不覆盖 PageIndex 后端目录树生成、PageIndex 公开 API、模型 wire
协议迁移、会话持久化或 UI 重构。

## 1. 基线与约束

### 1.1 依据

- 产品路线：`docs/spec/26-8-1-pageindex-local-conversational-agent-roadmap-spec-zh.md`
- MVP 架构：`docs/spec/26-8-2-pageindex-local-conversational-agent-mvp-architecture-spec-zh.md`
- PageIndex HTTP 边界：`docs/backend-api.md`
- 已完成的 MVP 计划：`docs/plan/26-8-2-pageindex-local-conversational-agent-mvp-implementation-plan-zh.md`

本计划不重新定义 Spec，也不改变既有验收项。若实施中发现必须修改用户行为、公开 API、模块所有权或
验收结论，必须暂停并请求确认。

### 1.2 已确认架构决策

- PageIndex/RAG 与 Agent 是两个独立进程，通过 PageIndex 公开 FastAPI HTTP API 通信。
- PageIndex 自己读取后端配置；Agent 自己读取 Agent 配置。两边不共享内部配置对象或 Python 模块。
- PageIndex 负责 document identity、revision、navigation 和 evidence；Agent 负责检索策略、证据充分性、
  视觉判断、引用选择和最终答案。
- Agent Prompt 只负责指导模型；工具执行器负责能力硬约束，不能只依赖 LLM 自我判断。
- 视觉能力使用一份公共 Prompt 加动态能力说明，不维护两套完整 Prompt。
- `vision=false` 时 Agent 不允许执行视觉相关工具；PageIndex 不需要知道调用方的视觉能力。
- 目录树、搜索、证据读取和现有 HTTP 契约不在本计划中重写。
- 不引入 LangChain、Prompt Registry、复杂策略引擎、生产级观测或新的异步任务系统。

### 1.3 允许的最小实现调整

- 调整 Agent 内部 Prompt、研究决策上下文和工具描述；
- 在 Agent 工具目录与执行入口增加视觉能力门控；
- 为 Prompt 和门控增加独立自动化测试及最小 live smoke；
- 如果当前 Graph 没有把检索阶段、剩余 action、scope 或证据覆盖情况传给模型，可以增加一个轻量上下文投影，
  但不改变 Graph 的公开结果和持久化语义。

## 2. 追溯矩阵

| 改造项 | 用户故事 | 验收项 | 验证方式 |
| --- | --- | --- | --- |
| P1 检索 Prompt | MVP-04、MVP-05、MVP-07、MVP-08、MVP-11、MVP-12 | AC-02、AC-03、AC-05、AC-06、AC-09、AC-11 | scripted research scenarios + Prompt contract test + live text smoke |
| P2 视觉能力门控 | MVP-06、MVP-07、MVP-11 | AC-04、AC-05、AC-10 | tool contract test + visual/no-visual scenario + live visual smoke |

P1 和 P2 都必须在完成后保持已有 Agent Demo 可启动。测试替代只能证明 Agent 契约和控制逻辑，不能证明
真实模型的检索质量。

## 3. 目标模块边界

沿用已完成 MVP 的正式 Agent 包，不修改 `examples/react_agent/` 参考实现：

```text
pageindex_agent/
|-- config.py                 # 已有 Agent 配置与 model profile
|-- research/
|   |-- contracts.py          # 已有 QueryPlan、EvidenceAssessment、FinalAnswer 等契约
|   |-- graph.py              # 已有 turn 研究循环
|   |-- prompts.py            # P1 改造目标
|   |-- state.py              # 必要时增加轻量 progress/context projection
|   `-- tools.py              # P2 工具目录与执行门控
`-- infrastructure/
    `-- model_adapter.py      # 只接收 Prompt 和上下文，不承载视觉策略

tests/pageindex_agent/
|-- test_prompt_contract.py
|-- test_retrieval_scenarios.py
|-- test_visual_capability.py
`-- test_prompt_vision_live.py  # 仅在显式 live 模式运行
```

Prompt 不直接调用 PageIndex、HTTP client、数据库或 UI。工具门控不修改 PageIndex FastAPI，只阻断 Agent
在能力不允许时发出的工具动作。

## 4. P1：重建检索 Prompt

### 4.1 目标

让 Agent 按 PageIndex 当前真实能力执行以下闭环，而不是把搜索结果直接当作答案上下文：

```text
理解问题
→ 识别所需答案要点
→ 搜索候选
→ 必要时树导航
→ 读取真实 evidence
→ 判断覆盖、缺口和冲突
→ 继续检索或生成带引用答案
```

### 4.2 Prompt 结构

使用一份公共研究 Prompt，按职责拆分为四段；不复制两份完整 Prompt：

1. `QUERY_PLANNER_PROMPT`
   - 保留用户原意、专有名词、数字、日期、否定和精确短语；
   - 提取 `required_aspects`、可选 `subqueries`、`lexical_sensitive` 和 `visual_intent`；
   - 不执行搜索，不把搜索结果预先写入计划；
   - 不输出隐藏推理。

2. `RESEARCH_DECISION_PROMPT`
   - 每次只选择当前缺口对应的下一类动作；
   - 优先复用已经存在的 candidate pool、NodeRef、PageRef 和 observation；
   - 依赖前一步结果的动作不得并行猜测；同类独立证据可以使用列表参数批量读取；
   - 不重复相同 query、pool 窗口或已经读取的 evidence。

3. `EVIDENCE_ASSESSMENT` 约束
   - 每次读取或后续动作记录 `covered_aspects`、`missing_aspects`、`conflicts` 和 `needs_visual`；
   - search hit、descriptor、tree、root node、node guide、visual summary 和 caption 只能导航，不能引用；
   - 只有成功读取的 lines、pages、rendered pages 或 assets observation 可以进入最终引用。

4. `FINALIZE_PROMPT`
   - 只能使用本轮已读取或已查看的 observation；
   - 每个事实 claim 必须绑定合法 evidence observation；
   - 证据不覆盖全部必需方面时返回现有的 `insufficient_evidence` 结果；
   - 不再调用工具，不输出隐藏推理。

### 4.3 检索决策表

Prompt 使用下面的业务场景规则，而不是让模型在所有工具之间自由试错：

| 当前状态 | 推荐动作 |
| --- | --- |
| 没有候选或问题需要新的主题 | `search_documents` |
| 已有候选但尚未读取事实 | `read_node_text` |
| 需要判断父子、兄弟或章节范围 | `get_node_guide` 或有限 `get_document_tree` |
| 当前 candidate pool 仍有未检查候选 | `inspect_more_candidates` |
| 精确名称、编号、日期或短语未命中 | 保留原词并进行一次 lexical-sensitive 搜索或扩大候选池 |
| 文本证据提到图表、图片或版式且视觉能力可用 | `view_pages` 或 `view_assets` |
| 证据已覆盖所有 required aspects | 生成最终答案 |
| 候选耗尽、证据冲突无法解决或视觉能力不可用 | 返回 `insufficient_evidence` |

默认搜索走 PageIndex 的 `auto` 能力；Prompt 不要求模型理解 PageIndex 私有索引或直接读取 workspace。

### 4.4 动态上下文

每次 Research Decision 向模型投影最小的可行动上下文：

- 原问题和 QueryPlan；
- 冻结的 scope document refs 与 revision；
- candidate pool 的 ID、已读游标和剩余数量；
- 已注册 NodeRef/PageRef/AssetRef；
- 已接受 observation 的摘要、covered/missing aspects 和 conflicts；
- 当前 `vision_enabled`；
- 剩余 action 与 no-progress 次数；
- PageIndex warning 或工具错误。

不把完整 provider replay、图片 base64、数据库记录或 PageIndex 私有路径放入 Prompt。

### 4.5 具体实现步骤

1. 以 `docs/backend-api.md` 为准核对工具名称、输入 refs、返回值和 evidence 边界，清理旧 Prompt 中不再
   存在或含义不准确的描述。
2. 重写 `pageindex_agent/research/prompts.py`，保留现有模型契约，先不新增状态枚举或复杂 schema。
3. 在 Graph 的 model decision context 中加入 scope、progress、evidence coverage 和视觉能力字段；如果
   已有字段可直接复用，不新建重复状态。
4. 把工具描述改为“何时使用、返回什么、能否引用”的短说明，避免 Prompt 承担工具实现细节。
5. 保留现有 Graph/执行器对 citation、revision、action/no-progress 和结构化输出的代码校验；Prompt 不
   取代这些硬约束。
6. 仅在当前 `QueryPlan` 无法表达真实场景时增加单个字段，并先通过 scripted scenario 证明需要；不为
   未来搜索策略预建插件或策略注册表。

### 4.6 P1 完成条件

- 直接事实问题走“搜索 → 读取 evidence → 回答”，不引用导航结果；
- 层级问题能够在候选不足时使用 node guide/tree，再读取 evidence；
- 多文档问题分别覆盖各文档所需方面，引用不串 revision；
- 候选池耗尽或证据不足时返回 `insufficient_evidence`，不编造答案；
- Prompt 不要求模型泄露隐藏推理；
- action/no-progress 上限、scope/revision 和 citation 代码校验继续有效；
- Prompt 场景测试通过，已有 MVP 测试不回归。

## 5. P2：Agent 端视觉能力门控

### 5.1 目标

让 Prompt 提示和工具执行能力保持一致，并确保错误的 LLM 工具调用不能越过能力边界：

```text
vision=true  -> 允许文本工具和视觉工具
vision=false -> 只允许文本工具，视觉动作在 Agent 端拒绝
```

PageIndex 不接收 `vision_enabled`，也不根据模型名做视觉判断。

### 5.2 公共 Prompt 能力块

在公共 Prompt 中只注入一个动态能力块：

`vision=true`：

- 文本证据不足且问题依赖图表、图片或版式时，可以使用视觉工具；
- 必须先有相关 PageRef/AssetRef，视觉 observation 才能进入引用选择。

`vision=false`：

- 不得调用视觉工具；
- 先读取可用文本证据；
- 文本不足以回答视觉问题时返回 `insufficient_evidence`。

不维护第二份 Prompt，不让模型自行猜测当前模型是否支持视觉。

### 5.3 工具目录与执行器

在 `pageindex_agent/research/tools.py` 的 Agent 侧统一定义视觉工具集合：

- `explore_page_window`
- `view_pages`
- `view_assets`

实现两层控制：

1. `specs()` 层：`vision=false` 时不把三个工具发送给模型；
2. `execute()` 层：即使模型手动构造调用，也返回稳定的 `visual_capability_disabled`，并且在调用
   PageIndex 前终止。

拒绝调用必须：

- 不发出 `/agent/evidence/rendered-pages` 或 `/agent/evidence/assets` 请求；
- 不接收、解码或保存图片 bytes；
- 不生成视觉 observation；
- 不将错误伪装成可引用 evidence；
- 允许 Graph 按既有 no-progress/action limit 结束或返回证据不足。

`read_node_text` 始终保留。它可以返回 PDF 文本和视觉候选元数据，但候选、caption 和 visual summary
仍然只能导航，不能直接成为引用。

### 5.4 视觉可用路径

`vision=true` 时沿用已有真实视觉流程：

1. Agent 先读取文本 evidence，确认视觉缺口；
2. 调用 rendered page 或 asset 工具；
3. 图片 bytes 只在本 turn 的内存附件中传给模型；
4. 成功查看后登记视觉 observation；
5. 最终答案只引用真实查看过的 page/asset observation。

不新增图片缓存、对象存储、持久视觉索引或视觉专用 Agent。

### 5.5 P2 完成条件

- `vision=false` 的模型请求工具列表不包含三个视觉工具；
- 手工调用三个视觉工具都被 Agent 执行器拒绝；
- 拒绝路径不会请求 PageIndex 视觉 endpoint，也不会产生图片数据；
- `vision=true` 仍能完成真实页面/asset 查看和视觉 citation；
- 非视觉 profile 面对图表问题会读取文本并在证据不足时收敛，而不是伪造视觉结论；
- PageIndex FastAPI 和其文档管理、搜索、evidence API 不发生变化。

## 6. 验证方案

### 6.1 自动化场景

使用真实 SQLite、真实 Graph 和 scripted model；PageIndex 使用 HTTPX MockTransport。Mock 只验证 Agent
契约，不证明模型质量。

| 场景 | 预期路径 | 主要验证 |
| --- | --- | --- |
| 精确 Markdown 事实 | search → read lines → answered | Prompt 顺序、evidence citation |
| PDF 章节定位 | search → node guide → read pages | 树导航不是 evidence |
| 多文档比较 | 分别读取各文档 evidence → answered | scope/revision/citation 隔离 |
| 候选耗尽 | search → inspect pool → insufficient | 不循环、不编造 |
| 视觉关闭的图表问题 | search → read text → insufficient | 不暴露、不执行视觉工具 |
| 视觉开启的图表问题 | search → read text → view page/asset → answered | 图片 observation 和引用 |
| 重复视觉调用 | 手工调用 disabled tool | 执行器硬拒绝且无 HTTP 请求 |
| stale revision | 旧 ref 读取失败 | 旧 ref 不进入答案 |

测试不得只断言 Prompt 包含某几个字符串；至少要通过 scripted model 驱动完整研究循环，检查实际工具
调用、状态变化和最终结果。

### 6.2 测试文件

- `tests/pageindex_agent/test_prompt_contract.py`
  - 公共 Prompt、动态视觉能力块、QueryPlan/EvidenceAssessment/FinalAnswer 契约。
- `tests/pageindex_agent/test_retrieval_scenarios.py`
  - 直接事实、树导航、多文档、候选耗尽和证据不足。
- `tests/pageindex_agent/test_visual_capability.py`
  - 工具隐藏、硬拒绝、无远程视觉请求、视觉 observation 和 citation。
- `tests/pageindex_agent/test_prompt_vision_live.py`
  - 只在显式 live 模式运行，验证真实模型是否遵守检索策略；失败不能用 scripted 结果替代。

### 6.3 统一验证命令

日常验证：

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"
uv sync --frozen --dev
uv run --frozen ruff check pageindex_agent tests/pageindex_agent scripts
uv run --frozen pytest -o cache_dir=.local/runtime/pytest-agent tests/pageindex_agent -m "not live"
```

改造前后都必须运行已有 MVP 回归：

```powershell
uv run --frozen pytest -o cache_dir=.local/runtime/pytest-reference tests/agent_mvp
```

显式 live 验证至少包含：

1. 一个只需要文本 evidence 的问题；
2. `vision=false` 下一个需要图表/图片的问题，结果为证据不足且无视觉请求；
3. `vision=true` 下一个真实页面或 asset 视觉问题，结果包含真实视觉 citation。

live 输出只记录 profile、outcome、citation locator 和失败原因，不保存完整 Prompt、provider response、
文档正文或图片 base64。

## 7. 真实实现与替代边界

| 能力 | 正式运行 | 自动化替代 | 结论边界 |
| --- | --- | --- | --- |
| Prompt 研究策略 | 真实 Agent + 真实模型 | scripted model | scripted 只证明流程和契约 |
| PageIndex | 真实 FastAPI HTTP | MockTransport | mock 不证明真实 backend 可用 |
| 视觉关闭 | 真实 profile + Agent gate | fake tool client | fake 只证明无视觉请求 |
| 视觉开启 | 真实 profile + PageIndex image endpoint | image capture | capture 不证明模型真正理解图片 |
| 引用 | 真实 Observation/Citation registry | 合成 refs | 合成只证明规则，不证明内容质量 |

## 8. 非目标与停止条件

### 8.1 非目标

- 不修改 PageIndex 后端目录树生成、目录树格式、提示词、校验或修复流程；
- 不修改 PageIndex FastAPI 公开 API；
- 不在本计划切换 Chat Completions/Responses wire API；
- 不实现两套完整 Prompt；
- 不引入 LangChain、Prompt Registry、自动策略学习或评测平台；
- 不建设生产级日志、追踪、重试、缓存、并发调度或视觉存储；
- 不用 Prompt 替代 scope、revision、citation 和视觉能力的代码校验。

### 8.2 必须暂停并确认的变化

- 需要修改 PageIndex 公开 endpoint 或 DTO；
- 需要让 PageIndex 感知 Agent 模型或视觉能力；
- 需要新增用户可见行为、答案状态或 citation 语义；
- 需要新增复杂的检索状态机、工具类型或持久化字段；
- 需要用固定答案、caption 或 mock 图片代替真实模型/证据；
- 需要改变已完成 MVP 的模块依赖方向。

## 9. 完成报告

完成后记录：

| 项目 | 状态 | 证据 |
| --- | --- | --- |
| P1 Prompt 检索闭环 | passed | `tests/pageindex_agent` 41 passed；Prompt contract、候选池游标/耗尽、scope/revision 投影；真实文本 smoke answered，7 个 `pdf_page` citations |
| P2 视觉能力门控 | passed | 视觉工具契约与流程测试通过；真实 `vision=false` 返回 `insufficient_evidence` 且视觉 endpoint 请求为 0；真实 `vision=true` answered，5 个 `rendered_page` citations，物理页 2 |
| MVP 回归 | passed | `tests/agent_mvp` 85 passed |

只有在 P1、P2 的核心场景通过、MVP 回归通过、至少一条真实文本 smoke 完成，并且视觉开启/关闭的
真实边界被明确验证后，才能宣称本次改造完成。Prompt 优化、模型质量、视觉识别准确率和生产工程化
留到后续经确认的计划。

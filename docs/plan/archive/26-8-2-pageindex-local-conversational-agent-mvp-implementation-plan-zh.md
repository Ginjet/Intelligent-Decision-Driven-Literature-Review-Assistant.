# PageIndex 本地研究对话 Agent MVP 实施计划

状态：待实施

主要架构规范：
`docs/spec/26-8-2-pageindex-local-conversational-agent-mvp-architecture-spec-zh.md`

上位产品路线：
`docs/spec/26-8-1-pageindex-local-conversational-agent-roadmap-spec-zh.md`

PageIndex 稳定边界：`docs/backend-api.md`

## 1. 计划目标

本计划只实施总路线规范的 Deliverable A，并以最快得到可信 Demo 结论为目标。实施顺序不按
domain、数据库、HTTP、Graph、UI 等技术层横向展开，而按可运行的用户场景组成纵向切片。

每个切片都必须：

1. 形成一个可实际操作的增量，不批量创建空模块；
2. 使用已经确认的正式技术和模块边界；
3. 给出独立测试与可观察证据；
4. 完成后保持 Streamlit Demo 可启动；
5. 达到退出条件后停止打磨，进入下一切片。

以下决定不可在实施中自行改变：

- PageIndex 只通过公开 HTTP API 提供文档管理、identity、navigation 和 evidence；
- Agent 负责会话、研究策略、证据充分性、视觉输入、引用和最终答案；
- 正式运行使用 LangGraph、SQLite、Streamlit、HTTPX、OpenAI SDK 和项目自有 Model Adapter；
- Responses 是 GPT 和 DeepSeek V4 Flash 的主路径，Chat Completions 只显式兼容；
- GPT 默认 profile 支持视觉，DeepSeek V4 Flash profile 不支持视觉；
- scope、revision、evidence 和 citation 规则不能为了更快展示而放宽；
- scripted model、HTTP mock 和 capture 只用于自动化验证，不能冒充真实 provider/PageIndex 结论。

## 2. 纵向切片与追溯

| 切片 | 用户可见增量 | Spec 用户故事 | Spec 验收项 | 前置依赖 | 主要证据 |
| --- | --- | --- | --- | --- | --- |
| S1 文本证据闭环 | 选择已有文档并提出一个问题，得到持久化、带引用的 GPT Responses 回答 | MVP-03、MVP-05、MVP-07、MVP-11、MVP-12 | AC-03、AC-05、AC-06、AC-09、AC-11 | PageIndex 可启动；GPT credential 用于 live smoke | 完整 `submit_turn` 测试 + GPT 文本 smoke |
| S2 本地研究工作区 | 管理会话与文档、恢复历史、查看失败/中断并重试 | MVP-01、MVP-02、MVP-08、MVP-09、MVP-10、MVP-12 | AC-01、AC-07、AC-08、AC-10 | S1 | workspace 集成测试 + UI smoke |
| S3 完整文本研究 | 多轮追问、树导航、PDF parsed text、证据不足/澄清、DeepSeek Responses 与 Chat 兼容 | MVP-04、MVP-05、MVP-07、MVP-08、MVP-11 | AC-02、AC-03、AC-05、AC-06、AC-11 | S1、S2 | research loop 测试 + DeepSeek 文本 smoke |
| S4 视觉证据闭环 | GPT 查看真实 PDF 页面/资产并形成视觉引用；非视觉 profile 保守结束 | MVP-06、MVP-07、MVP-11 | AC-04、AC-05、AC-10 | S3 | image capture 测试 + GPT 视觉 smoke |
| S5 可复现 Demo 交付 | fresh checkout 可准备样例、启动、验证并报告每项验收状态 | 全部 | AC-01 至 AC-12 | S1 至 S4 | 统一验证命令 + 三条 live smoke + 验收记录 |

每个切片下列工作项都继承表中的追溯关系。若某项工作不能追溯到这些用户故事或验收项，应从
MVP 删除或先请求修改 spec。

## 3. 当前基线与目标文件

### 3.1 可用基线

当前仓库已经提供：

- `index_tree/`：可独立启动的 PageIndex FastAPI backend；
- `docs/backend-api.md`：文档管理、搜索、导航、evidence、revision 和错误语义；
- `examples/react_agent/`：候选池、工具循环、证据/引用和视觉输入的参考行为；
- `tests/agent_mvp/`：可用于筛选核心行为的 scripted tests；
- OpenAI Python SDK、Pydantic、pytest 和 Ruff 的现有依赖基础。

正式 Agent 不 import `index_tree`、`examples.react_agent` 或 `reference.agent`。允许阅读并按新边界
重写已有确定性行为，但不复制旧 orchestrator、trace、CLI 或 Chat-only 模型路径。

### 3.2 正式包结构

新增与 `index_tree` 并列的 `pageindex_agent` 包：

```text
pageindex_agent/
|-- __init__.py
|-- domain.py                 # 会话、turn、消息、引用和公开结果 DTO
|-- ports.py                  # ConversationRepository、TurnRunner、PageIndex 两个能力视图
|-- application.py            # UI 唯一业务入口和 submit_turn
|-- config.py                 # 独立 Agent TOML 与环境密钥加载
|-- bootstrap.py              # 唯一 composition root
|-- streamlit_app.py          # Streamlit 启动和工作区渲染
|-- research/
|   |-- contracts.py          # QueryPlan、Decision、工具与答案 schema
|   |-- state.py              # 每 turn refs、observations、citations、limits
|   |-- tools.py              # PageIndex research capability 到安全 observation
|   |-- graph.py              # 单张同步 LangGraph 和 TurnRunner
|   `-- prompts.py            # 单一路径 planning/decide/repair prompts
`-- infrastructure/
    |-- sqlite_repository.py  # 简单 DDL 与业务原子操作
    |-- pageindex_http.py      # 同步 HTTPX、DTO 和两个受限视图
    |-- model_adapter.py      # 三个研究操作、profile 与 ModelTurnSession
    `-- openai_transport.py   # Responses/Chat wire 投影和规范化
```

这是目标上限，不是要求第一步创建全部空文件。每个文件随所属纵向切片首次需要时创建。只有出现
明确的第二个变化原因或文件已经妨碍理解时才继续拆分。

正式测试集中到：

```text
tests/pageindex_agent/
|-- conftest.py
|-- test_architecture.py
|-- test_vertical_text.py
|-- test_evidence_guards.py
|-- test_workspace_flow.py
|-- test_pageindex_http.py
|-- test_research_loop.py
|-- test_model_adapter.py
|-- test_visual_flow.py
`-- test_streamlit_smoke.py
```

不创建 gold-derived fixture、日志测试包、性能测试包或按每个内部类拆分的测试文件。

## 4. 共同实现契约

### 4.1 模块依赖

- `domain.py` 只使用标准库与 Pydantic，不依赖 UI、SQL、HTTP、LangGraph 或 SDK 类型；
- `application.py` 只依赖 domain 和 ports；
- `research` 实现 `TurnRunner`，只获得 PageIndex research view 和内部模型契约；
- `infrastructure` 实现 repository、HTTP 和模型边界，不决定研究充分性；
- `streamlit_app.py` 只调用 Application Service；
- `bootstrap.py` 创建配置、repository、HTTP client、Model Adapter、TurnRunner 和 Application Service；
- 不使用模块级可变全局对象，也不创建同时掌握 UI、SQL、HTTP、Graph State 和 prompt 的 facade。

用一个轻量 import test 保护最重要的禁止依赖，不建设复杂 AST 规则系统。

### 4.2 Domain 与 SQLite

`domain.py` 实现当前工作流需要的最小类型：

| 类型 | 关键字段 |
| --- | --- |
| `Conversation` | conversation ID、title、当前 scope doc IDs、时间 |
| `TurnRecord` | turn/conversation ID、turn number、status、scope snapshot、outcome/stop/failure、retry 来源、时间 |
| `Message` | message/turn ID、role、正文、citation snapshots、时间 |
| `CitationSnapshot` | citation ID、doc ID、revision、回答时文档名、source kind、页码/行范围/asset locator |
| `DocumentSummary` | PageIndex doc ID、revision、名称、类型和公开描述 |
| `RecentTurn` | 一个完整 completed turn 的 user/assistant 内容 |
| `TurnRequest` | 当前问题、冻结 scope、近期 turns、文档描述和运行上限 |
| `TurnResult` | outcome、assistant 正文、citations、limitations、stop reason、observed revisions |
| `PublicFailure` | failure code、retryable、public message |

应用 identity 使用不透明字符串；PageIndex doc/node/ref identity 保持 backend 原格式，不假定为 UUID。

SQLite 使用 `CREATE TABLE IF NOT EXISTS` 初始化三个表：

```sql
CREATE TABLE conversations (
    conversation_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    scope_doc_ids_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE turns (
    turn_id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
    turn_number INTEGER NOT NULL,
    retry_of_turn_id TEXT,
    status TEXT NOT NULL,
    scope_doc_ids_json TEXT NOT NULL,
    outcome TEXT,
    stop_reason TEXT,
    observed_revisions_json TEXT,
    failure_code TEXT,
    retryable INTEGER,
    public_message TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    UNIQUE (conversation_id, turn_number)
);

CREATE TABLE messages (
    message_id TEXT PRIMARY KEY,
    turn_id TEXT NOT NULL REFERENCES turns(turn_id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    citations_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    UNIQUE (turn_id, role)
);
```

每个 connection 开启 `foreign_keys=ON`。不实现 migration framework、`user_version`、WAL、busy timeout
或数据库并发调优；开发期 schema 变化时重建 `.local/runtime/agent/agent.db`。

Repository 只暴露业务操作：conversation CRUD、set scope、begin/complete/fail turn、list history、
mark running interrupted 和 retry 所需读取。它不向 Application 暴露 connection、cursor 或通用 SQL。

### 4.3 Application Service 与事务顺序

UI 只调用一个 `AgentApplicationService`：

- conversations：create/list/get/rename/delete；
- documents：list/upload/replace/delete；
- scope：get/set；
- history：messages、turns 和 citation 当前状态；
- turn：submit/retry；
- startup：mark interrupted。

`submit_turn` 固定执行：

1. 校验 conversation、非空问题和非空 scope；
2. 在短事务内冻结 scope，创建 user message 与 `running` turn；
3. 事务结束后选取近期完整 turns，并组装 `TurnRequest`；
4. 同步执行 TurnRunner，期间不保持 SQLite transaction；
5. 成功时在短事务内保存 assistant message、citation snapshots 和 completed 结果；
6. 失败时保存最小 `PublicFailure` 并将 turn 标为 failed；
7. 进程下次启动时把遗留 running 标为 interrupted；
8. retry 使用原问题和当前 scope 创建新 turn，不恢复旧 Graph State。

近期上下文从最新 completed turn 向前选择，同时受 `max_recent_turns` 和 `max_recent_chars` 限制；只添加
完整 turn，超出时移除最旧 turn，不实现 tokenizer 或语义历史召回。

### 4.4 PageIndex HTTP 方法

`pageindex_http.py` 使用一个生命周期内复用的同步 `httpx.Client`。Application 获得 management view，
TurnRunner 只获得 research view。

| 视图 | Endpoint | 实施切片 | 用途 |
| --- | --- | --- | --- |
| management | `GET /documents` | S2 | 文档列表 |
| management | `POST /documents` | S2 | 上传 PDF/Markdown |
| management | `PUT /documents/{doc_id}` | S2 | 替换并保留 doc ID |
| management | `DELETE /documents/{doc_id}` | S2 | 删除文档 |
| identity | `GET /agent/documents` | S1 | 获取当前 DocumentRefs |
| identity | `POST /agent/documents/descriptors` | S1 | scope 描述与 revision |
| research | `POST /agent/search` | S1 | navigation candidates；始终注入 frozen scope |
| research | `POST /agent/evidence/refs` | S1 | NodeRef 到 evidence refs |
| research | `POST /agent/evidence/lines` | S1 | Markdown evidence |
| research | `POST /agent/nodes/descriptors` | S3 | 节点导航摘要 |
| research | `POST /agent/tree/roots` | S3 | 根节点导航 |
| research | `POST /agent/tree/node-guide` | S3 | 局部树导航 |
| research | `POST /agent/tree` | S3 | 有界完整树 |
| research | `POST /agent/evidence/pages` | S3 | parsed PDF 文本 evidence |
| research | `POST /agent/evidence/rendered-pages` | S4 | 页面图片 |
| research | `POST /agent/evidence/assets` | S4 | 提取视觉资产 |

每次请求有单一有限 timeout，并校验 PageIndex 的公开 JSON 形状。MVP 不自动重试。transport、timeout、
top-level HTTP error、invalid JSON/DTO 和任意 `stale_revision` 结束当前命令或 turn。安全的 search
warnings 和非 stale 工具错误可以交给模型判断，但不得进入 ObservationRegistry。

文档删除成功后从当前 conversation scopes 移除 doc ID，但不删除历史 turn/message/citation。PageIndex
离线时不执行 scope 清理。历史 citation 状态只在 PageIndex 可用时比较当前 DocumentRef：revision
相同为 current，不同为 stale，doc 缺失为 deleted，服务不可用为 unknown。

### 4.5 Research Graph、工具与引用

`research/graph.py` 建立一张无 checkpointer 的同步 Graph：

```text
plan_or_clarify
  -> bootstrap_search
  -> decide
  -> execute_tools_serially
  -> update_limits -> decide
  -> validate_result
```

`plan_or_clarify` 负责上下文消解、查询和证据需求；`decide` 是唯一的工具/答案语义决策点。达到
action 或 no-progress 上限后，只再执行一次 `decide(must_finalize=true)`，不允许继续调用工具。
结构化输出无效时最多调用一次 `repair_structured_output`。

工具目录：

- `search_documents`；
- `inspect_more_candidates`；
- `read_node_descriptors`；
- `read_document_tree`；
- `read_node_guide`；
- `read_node_evidence`；
- `explore_page_window`、`view_pages`、`view_assets`，仅视觉 profile 可见。

每个 turn 独立维护 RefRegistry、CandidatePool、ObservationRegistry 和 CitationRegistry：

```text
search/navigation
  -> scope + revision 校验
  -> refs/candidates
  -> evidence endpoint 成功读取
  -> observation
  -> final answer 选择 observation IDs
  -> 确定性 citation markers + CitationSnapshots
```

模型不能创建 doc ID、revision、locator 或 citation ID。candidate、descriptor、tree、历史消息、历史
citation、warning 和工具错误不能注册为 evidence。`answered` 的事实 block 必须引用当前 observation；
无法满足时返回 `insufficient_evidence`，无法确定问题时返回 `clarification_required`。

### 4.6 Model Adapter、replay 与视觉附件

Research 内部模型契约只有：

- `plan_or_clarify`；
- `decide`；
- `repair_structured_output`。

每次 `TurnRunner.run` 创建私有 `ModelTurnSession`。它拥有当前 turn 的 provider replay 和视觉附件表，
向 Graph 只暴露三个研究操作。Responses output items、Chat messages、reasoning items、response IDs 和
完整 provider payload 不进入 Graph State、Application、SQLite、progress 或 console diagnostics。

`openai_transport.py` 分开实现三种投影：

1. GPT Responses：`responses.create`、`store=false`、工具与结构化输出、必要 output item replay；
2. DeepSeek V4 Flash Responses：使用其无状态兼容子集，不发送图片、conversation、
   `previous_response_id` 或不支持参数；
3. Chat Completions：显式 profile 下使用 messages/tool calls/tool outputs，不作为 fallback。

所有投影规范化为项目自己的 plan、decision、usage 和错误类型。active profile 在启动时固定，失败不
切换 model 或 wire API。

视觉附件规则：

- `vision=false` 时隐藏并拒绝 `explore_page_window`、`view_pages`、`view_assets`；
- `explore_page_window` 只计算/发现相邻 PageRefs，不下载图片；
- `view_pages`/`view_assets` 解码 PageIndex base64 后只把 bytes 放入 `ModelTurnSession` 内存表；
- Graph State 和 observation 只保存不透明 attachment ref 与来源 locator；
- adapter 在当前模型请求中临时展开为 Responses image block 或 Chat image content；
- turn 结束在 `finally` 清空 replay 和附件；
- 非视觉 profile 遇到必须查看图片的问题时返回 `insufficient_evidence` limitation。

### 4.7 配置、进度与错误

新增独立 `pageindex-agent.toml`，不修改参考 Agent 的配置语义。最小配置包括：

- PageIndex base URL 和单次 HTTP timeout；
- SQLite 路径；
- recent turn 数量和字符上限；
- action/no-progress/model timeout；
- active model profile；
- 每个 profile 的 provider、model、base URL、wire API、credential env、structured output、tool 与
  vision capability。

默认 profile 使用 GPT Responses、`vision=true`；另提供 `deepseek-v4-flash` Responses、
`vision=false`，以及一个显式 Chat compatibility profile。真实 API key 只从 `.env` 或进程环境中按
profile 指定的变量名读取。

配置使用 `tomllib` + Pydantic 校验，未知 TOML key 拒绝。为了 Demo 简洁，不实现大批环境变量覆盖、
配置版本迁移、远程 capability 探测或安装包内第二份默认配置。

progress 是可选同步 callback，只发送 planning、searching、reading、finalizing、completed/failed
等阶段字符串和少量计数，不建立事件 schema、event bus 或持久 trace。

公开失败只保存 `failure_code`、`retryable`、`public_message`，至少覆盖 `pageindex_unavailable`、
`provider_unavailable`、`stale_revision`、`invalid_model_output` 和 `internal_error`。终端只输出异常类型
及安全的 status/code/request ID，不输出异常携带的完整 request/response、prompt、evidence、密钥、
图片或本地用户路径。不实现 error ID、轮转日志或异常关联平台。

## 5. 实施切片

### 5.1 S1：真实文本证据闭环

目标：尽早验证最可能使路线失败的假设，即正式 Agent 能否用 GPT Responses 从 PageIndex 当前文本
evidence 形成带引用回答，并把结果保存到 SQLite。

工作项：

1. 更新 `pyproject.toml` 和 `uv.lock`，加入正式 runtime 的 `httpx`、`langgraph`、`streamlit` 和直接
   使用的 Pydantic 依赖；把 `pageindex_agent` 加入 wheel/sdist package 列表。
2. 创建 `pageindex-agent.toml` 的 PageIndex、SQLite、runtime 与 GPT Responses profile；更新
   `.env.example`，只增加 credential 和配置文件路径说明。
3. 创建首批 domain、ports、config 和 bootstrap，实现最小 Conversation、Turn、Message、Citation、
   TurnRequest/Result 与 PublicFailure。
4. 实现 SQLite 简单初始化，以及 create conversation、set scope、begin turn、complete/fail turn、
   list messages。
5. 实现 PageIndex identity/search/evidence refs/Markdown lines HTTP 方法和 research-only view；冻结 scope，
   首次 revision pin，拒绝范围外或不同 revision refs。
6. 实现 GPT Responses transport、ModelTurnSession 和三个研究操作；本切片先支持文本工具和最小
   QueryPlan/Decision/Answer schema。
7. 实现最小 LangGraph：规划、一次或多次 search/read、decide、limits 和 citation validation。
8. 实现 `submit_turn`，以及可选择现有 PageIndex 文档、提交问题、显示并恢复回答/引用的最小
   Streamlit 页面。
9. 增加最小 architecture import test、`test_vertical_text.py`、`test_evidence_guards.py` 和 GPT
   Responses capture 测试。
10. 用真实 PageIndex 与 GPT Responses 对合成 Markdown 完成首次 live smoke。

退出条件：

- `submit_turn` 自动化从真实 SQLite + LangGraph 走到 persisted assistant/citations；
- search request 含 frozen scope，candidate/descriptor/history 不能被引用；
- citation marker、snapshot 和 observation 来源一致；
- action/no-progress 上限和单次 timeout 生效；
- GPT Responses 失败不会转 Chat；
- 真实 Markdown smoke 得到可核验回答，AC-03 标记为 passed 或记录真实失败原因；
- Streamlit 在切片结束时可启动并重载刚才的历史。

### 5.2 S2：本地研究工作区与恢复

目标：把 S1 的单条研究链路扩展为路线图要求的本地日常工作流。

工作项：

1. 补齐 conversation create/list/switch/rename/delete 和每会话 scope CRUD。
2. 实现 PageIndex management view 的 list/upload/replace/delete，所有文档操作只调用公开 HTTP API。
3. 文档删除成功后移除 scopes 中的 doc ID；conversation 删除只级联本地数据；replace 保留 doc ID。
4. 补齐 turn/message history、citation snapshots 和 current/stale/deleted/unknown 状态解析。
5. 启动时把遗留 running turn 标记为 interrupted；实现 failed/interrupted retry 为新 turn。
6. 扩展 Streamlit 为会话、文档、scope、history、composer、progress、citations 和 retry 的单工作区；
   两类删除分别确认。
7. PageIndex 离线时保留 SQLite history 和 scope，只让需要 PageIndex 的命令显式失败。
8. 增加 repository/workspace/PageIndex management/UI smoke tests。

退出条件：

- UI 可完成 MVP-01、MVP-02、MVP-03 的所有命令；
- 重启后会话、消息、turn 和 citations 恢复；
- running 恢复为 interrupted，retry 保留旧 turn 并创建新 turn；
- 删除会话不调用 PageIndex，删除/替换文档不删除历史消息；
- PageIndex 离线时历史可读且 scope 不被清空；
- AC-01、AC-07、AC-08 的自动化与 UI smoke 证据可重复运行。

### 5.3 S3：完整文本研究、多轮与 provider 兼容

目标：在不增加第二条 Agent 路径的前提下，补齐连续研究和 PDF 文本导航，并验证 DeepSeek
Responses 与 Chat wire 兼容。

工作项：

1. 实现按完整 completed turn、数量和字符上限选择近期上下文；规划器用同一 QueryPlan 消解指代。
2. 补齐 descriptors、tree roots/guide/full tree、parsed PDF evidence 和 candidate window 工具。
3. 完成多工具顺序执行、action/no-progress 计数、一次 must-finalize 和一次结构化 repair。
4. 完成 `answered`、`insufficient_evidence`、`clarification_required`、failed、interrupted 的分离显示。
5. 对 search warning 和安全工具错误只建立非 evidence tool result；任何 stale revision 立即失败。
6. 实现 DeepSeek V4 Flash Responses projection 与 profile 参数 allowlist；模型不可见视觉工具。
7. 实现显式 Chat Completions projection/capture，保持同一 plan/decision/result DTO，不增加 fallback。
8. 增加多轮指代、无关历史抑制、PDF 文本导航、证据不足、澄清、stale revision、DeepSeek 和 Chat
   contract tests。
9. 用真实 PageIndex + DeepSeek Responses 完成一个文本问题 smoke。

退出条件：

- 多轮追问使用近期完整 turns，failed/interrupted 不进入上下文；
- Markdown 与 PDF parsed text 共用一张 Graph 和 citation 流程；
- 达到研究上限后最多一次无工具收尾，不存在 deadline reserve 或后台任务；
- DeepSeek 请求不含图片和不支持字段；
- Chat capture 证明 wire 投影可用，未做 live endpoint 时明确标记 partial；
- AC-02、AC-05、AC-06、AC-11 有自动化证据，DeepSeek text live 状态已记录。

### 5.4 S4：视觉证据闭环

目标：证明完整 GPT profile 能实际查看 PageIndex 返回的视觉内容，并且非视觉 profile 不会伪装成
已查看图片。

工作项：

1. 实现 rendered-pages 与 assets HTTP 方法，以及 base64/media type 的必要校验。
2. 实现 `explore_page_window` 只生成相邻 PageRefs，`view_pages`/`view_assets` 获取图片 observation。
3. 在 ModelTurnSession 中加入内存附件表，并在 GPT Responses 请求中组装真实 image block。
4. 从 vision=false 工具 schema 移除三个视觉工具，执行层拒绝伪造调用。
5. 让视觉 observation 使用与文本相同的 CitationRegistry 生成 page/asset snapshots。
6. 增加 capture 测试，证明 GPT 请求收到图片，同时 Graph dump、TurnResult 和 SQLite 不含 bytes/base64。
7. 用真实 PageIndex + GPT Responses 完成一个需要查看合成 PDF 表格/图片的问题。

退出条件：

- GPT capture 中存在真实 image content，不是“已查看”占位文本；
- DeepSeek/其他 vision=false profile 看不到三个视觉工具且请求不含图片；
- visual summary/caption 只能导航，不能直接成为 citation；
- 视觉回答引用实际查看的 page/asset observation；
- turn 完成或失败后附件与 replay 均释放；
- AC-04 和视觉部分 AC-10 有自动化与 live smoke 证据。

### 5.5 S5：可复现 Demo 与验收收口

目标：让另一个开发者从 fresh checkout 能复现 Demo，并基于真实证据判断路线通过、部分通过、失败
或未知。

工作项：

1. 添加 `scripts/prepare_agent_demo_data.py`，用仓库已有 PyMuPDF 生成确定性 Markdown 和含简单表格/
   图形的 PDF 到 `.local/scratch/agent-demo-inputs/`；重复运行可覆盖自己的生成目录，不接触用户文档。
2. 添加 `scripts/verify_agent_demo.ps1`，串行执行 Ruff、正式 Agent 自动化测试和必要参考回归；`-Full`
   额外执行全仓库 pytest。
3. 更新 README：安装、准备样例、启动 PageIndex、启动 Streamlit、选择 GPT/DeepSeek profile、数据库
   reset、失败重试和三条 live smoke。
4. 更新 pyproject 打包清单、`.env.example` 和必要第三方声明；不把 `.env`、SQLite、样例生成物、
   provider 输出或上传文档打入分发包。
5. 人工检查首屏、两类删除确认、窄视口主路径、历史离线显示和 citation 状态；只记录结果，不建设
   完整浏览器矩阵。
6. 运行 GPT 文本、GPT 视觉、DeepSeek 文本三条 live smoke；Chat live 未配置时保留 contract-only 结论。
7. 按 AC-01 至 AC-12 记录 evidence path 与 `passed/partial/failed/unknown`，不得用 mock 扩大结论。
8. 审查工作区和 `git status`，清理 `.local/scratch` 中无需保留的临时输出，保留必要验证记录在
   `.local/artifacts/agent-mvp/`。

退出条件：

- `scripts/verify_agent_demo.ps1 -Full` 返回成功；
- fresh checkout 命令能够准备样例并启动 backend 与 Agent；
- 三条 live smoke 都有真实结果或明确外部阻塞，未运行项标记 unknown；
- Streamlit 桌面和窄视口均可完成主要流程；
- 每个 MVP 用户故事、AC 和 live 能力都有可定位证据；
- 未实现任何 Deliverable B/C 或 spec Out of Scope 能力。

## 6. 测试与验证

### 6.1 测试原则

- 最高价值自动化接缝是完整 `AgentApplicationService.submit_turn`；
- 该垂直测试使用真实 SQLite 和 LangGraph，外部模型/PageIndex 用 scripted model 与 MockTransport；
- adapter contract tests 单独验证 Responses、Chat、DeepSeek 参数和视觉 content blocks；
- 核心证据规则使用最小合成数据，不复制 reference gold set；
- 默认测试不访问网络、不需要 API key/GPU，也不写工作区外的文件；
- live smoke 必须显式运行并使用非敏感合成数据。

### 6.2 自动化覆盖与 AC 映射

| 测试文件 | 主要行为 | AC |
| --- | --- | --- |
| `test_architecture.py` | backend/example/reference 隔离和核心依赖方向 | AC-09 |
| `test_vertical_text.py` | submit_turn 到 SQLite 的完整文本回答和 citation | AC-03、AC-11 |
| `test_evidence_guards.py` | scope、revision、candidate/history/warning 不可引用 | AC-05、AC-06、AC-10 |
| `test_workspace_flow.py` | conversations、scope、history、interrupted、retry、offline | AC-01、AC-07、AC-08 |
| `test_pageindex_http.py` | 公开 endpoint、DTO、timeout、无自动重试、两个能力视图 | AC-01、AC-03、AC-08 |
| `test_research_loop.py` | 多轮、导航、outcomes、action/no-progress、一次 repair/finalize | AC-02、AC-03、AC-05、AC-11 |
| `test_model_adapter.py` | GPT/DeepSeek Responses、Chat、replay 私有、无 fallback | AC-04、AC-06、AC-10 |
| `test_visual_flow.py` | 三工具门控、image block、视觉 citation、无持久图片 | AC-04、AC-05、AC-10 |
| `test_streamlit_smoke.py` | 首屏、发送、history、citation、retry 的最小 AppTest | AC-01、AC-07、AC-12 |

### 6.3 统一验证命令

实现 `scripts/verify_agent_demo.ps1` 后，日常验证使用：

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"

pwsh -File scripts/verify_agent_demo.ps1
```

脚本依次执行：

```powershell
uv sync --frozen --dev
uv run --frozen ruff check pageindex_agent tests/pageindex_agent scripts
uv run --frozen pytest -o cache_dir=.local/runtime/pytest-agent tests/pageindex_agent -m "not live"
uv run --frozen pytest -o cache_dir=.local/runtime/pytest-reference tests/agent_mvp
```

最终验收使用：

```powershell
pwsh -File scripts/verify_agent_demo.ps1 -Full
```

`-Full` 在以上步骤后执行 `uv run --frozen pytest -o cache_dir=.local/runtime/pytest-full tests/`。
任一步失败，脚本立即返回非零状态并保留失败命令。

### 6.4 启动和 live smoke

准备可重置合成数据：

```powershell
uv run python scripts/prepare_agent_demo_data.py
```

启动 PageIndex：

```powershell
$env:PAGEINDEX_WORKSPACE = ".local/scratch/agent-demo-workspace"
uv run --frozen uvicorn index_tree.api.app:create_app --factory --host 127.0.0.1 --port 8000
```

另一个终端启动 Agent：

```powershell
uv run --frozen streamlit run pageindex_agent/streamlit_app.py
```

通过 UI 上传 `.local/scratch/agent-demo-inputs/` 中的 Markdown 与 PDF，并依次验证：

1. GPT Responses 文本回答；
2. GPT Responses 视觉回答；
3. DeepSeek V4 Flash Responses 文本回答。

live 输出只记录 outcome、citation locator、所用 profile 和是否通过，不保存完整 prompt、provider
response、文档正文或图片 base64。

## 7. 文件影响面

### 7.1 新增

- `pageindex_agent/`：正式模块化 Agent；
- `tests/pageindex_agent/`：聚焦自动化测试；
- `pageindex-agent.toml`：独立无秘密 Demo 配置；
- `scripts/prepare_agent_demo_data.py`：确定性样例生成；
- `scripts/verify_agent_demo.ps1`：统一验证入口。

### 7.2 修改

- `pyproject.toml`：runtime dependencies、正式 package 和 sdist 内容；
- `uv.lock`：锁定新增依赖；
- `.env.example`：GPT/DeepSeek credential 与 Agent config path；
- `README.md`：准备、启动、验证和限制；
- `THIRD_PARTY_NOTICES.md`：仅按新增直接依赖实际需要更新。

### 7.3 原则上不修改

- `index_tree/api/`、`index_tree/services/`、`index_tree/domain/`、`index_tree/infrastructure/`；
- `docs/backend-api.md`；
- `examples/react_agent/` 与 `tests/agent_mvp/`；
- `reference/`。

若实施发现 PageIndex 公开 endpoint/DTO 不能支持确认的 MVP，不得通过 import backend 私有实现绕过；
应暂停并先修改 spec、API 文档与本计划。

## 8. 真实实现与测试替代

| 能力 | 正式 Demo | 自动化替代 | 允许声明的结论 |
| --- | --- | --- | --- |
| PageIndex HTTP | 真实 backend 与 workspace | HTTPX MockTransport | mock 只证明 Agent contract；live 才证明真实集成 |
| SQLite | 真实文件数据库 | 临时真实 SQLite 文件 | 两者都证明 SQLite 语义，不使用内存仓库冒充 |
| LangGraph | 正式与测试都用真实 Graph | scripted model 驱动节点 | 可证明编排，不证明模型质量 |
| GPT Responses | 真实 provider smoke | fake SDK/capture | capture 证明 wire；live 证明端到端 |
| DeepSeek Responses | 真实 provider text smoke | fake SDK/capture | 同上，只声明文本能力 |
| Chat Completions | 有 endpoint 时可 live | fake SDK/capture | 未 live 时只能标记 contract passed/端到端 unknown |
| 视觉 | GPT 真实 PDF smoke | 最小 image capture | capture 证明图片进入请求；live 证明模型实际使用视觉 |
| Streamlit | 人工完成主路径 | 最小 AppTest | AppTest 不代替桌面/窄视口人工 smoke |

## 9. 实施风险与停止条件

### 9.1 只保留影响 Demo 结论的风险

- **PageIndex/Agent 越界**：通过两个能力视图和 import test 防止 Research 修改文档或导入 backend；
- **错误证据进入答案**：scope/revision/Observation/Citation 本地校验是硬边界，不能仅靠 prompt；
- **Responses/Chat 状态混入 Graph**：ModelTurnSession 独占 provider replay，TurnResult/SQLite 不保存；
- **非视觉模型伪装查看图片**：schema 与执行层双重门控三个视觉工具；
- **SQLite 半提交**：外部调用前后分别使用短事务，成功结果与 citations 同事务保存；
- **mock 被误当成真实成功**：验收表分开记录 contract test 和 live smoke；
- **旧示例被复制为正式实现**：生产 import 禁止依赖 example/reference，按新契约重写最小行为。

### 9.2 必须暂停并请求确认的变化

- 需要新增或修改 PageIndex 公开 API；
- 要删除或降低 MVP 用户故事、AC 或 live smoke 要求；
- 要把 SQLite、LangGraph、Streamlit、Responses 主路径换成其他技术；
- 要改变 PageIndex/Application/Research/Infrastructure 的所有权或依赖方向；
- 要让 scripted model、mock backend、caption 或固定回答替代正式运行能力；
- 要把 DeepSeek 声明为视觉 profile，或增加 turn 内自动 provider/wire fallback；
- 要加入 Deliverable B/C、生产日志、迁移系统、异步 worker 等范围外能力。

普通文件拆分、函数命名、局部 DTO 字段或任务先后微调，只要不改变上述约束，可以在实施记录中
说明后继续。

## 10. 完成与证据报告

实施完成时创建一份简短验收记录，逐项列出：

| AC | 状态 | 自动化证据 | live/UI 证据 | 限制 |
| --- | --- | --- | --- | --- |
| AC-01 至 AC-12 | passed/partial/failed/unknown | 测试名或统一命令结果 | smoke 场景和结果位置 | 未验证边界 |

只有同时满足以下条件，MVP 才能整体标记为 `passed`：

1. AC-01 至 AC-12 均有证据且没有 failed/unknown；
2. 统一 `-Full` 验证命令通过；
3. GPT 文本、GPT 视觉和 DeepSeek 文本 live smoke 真实运行；
4. Chat 若只完成 contract test，明确作为兼容路径 partial，不阻止核心 Responses Demo，但不能宣称
   Chat 端到端已验证；
5. fresh checkout 可重复准备样例并启动；
6. 模块边界、真实/替代边界和安全底线没有被破坏；
7. 工作区没有遗留根级临时目录、数据库、上传文档或 provider 输出。

达到这些条件后停止继续工程化。migration、自动重试、严格 deadline、轮转日志、完整监控、并发、
性能和长期研究能力留给后续经确认的交付。

# Claude 风格本地研究工作台前端全量重做执行计划

状态：待实施

日期：2026-08-06

依据：

- 主规格：`docs/spec/claude-research-workspace-spec-zh.md`
- PageIndex 公共 HTTP 契约：`docs/backend-api.md`
- 项目约束：`AGENTS.md`
- Demo 准则：`roadmap-to-demo` 的 Spec/Plan、架构、Demo、测试和运行章节

本计划把已确认的 Spec 转换成可以逐片运行、逐片验证的实施顺序。它不是按数据库、服务、前端三层横向铺开的重构清单，而是以用户可以实际完成的研究场景为单位交付纵向切片。

## 1. 计划目标

### 1.1 要验证的问题

完成本计划后，Demo 必须能够用真实的 React、Agent gateway、Agent SQLite、SSE、浏览器交互和 PageIndex HTTP seam 证明以下问题：

1. 本地单用户可以从一个启动入口打开新的研究工作台，并完成会话、文档和 scope 管理。
2. 一个真实研究问题可以在冻结的 scope/revision 上执行，按顺序显示研究进度，最终一次性呈现经过校验的答案和引用。
3. 暂停、gateway 重启、错误重试和用户重写不会混淆 Turn、Attempt 和 Checkpoint 语义。
4. 用户可以从引用进入 Markdown 行、PDF 页面或资产预览，并能看见 stale、deleted、unavailable 和加载失败状态。
5. 长历史中的 Turn、Attempt 和 Interaction Trace 可定位、展开、筛选和脱敏导出，刷新及浏览器前进/后退不会重复提交命令。
6. 桌面与移动 viewport 均能完成主路径，键盘用户可以完成提交、暂停/继续、重试、重写、引用检查和轮次跳转。

### 1.2 交付原则

- 每个切片完成后都保留可启动的 Demo；不得先创建大量空模块再统一接线。
- 核心结论必须来自真实运行。静态 JSON、截图、固定答案和假 SSE 不能作为主路径证据。
- 已确认的 React 19、TypeScript、Vite、React Router、TanStack Query、Zustand、`@tanstack/react-virtual` 和 SQLite 决策不可静默替换。
- PageIndex 继续只负责 document identity、revision、navigation 和 evidence；Agent 继续负责研究状态、策略、checkpoint、充分性和答案。
- 测试可以使用 scripted model、deterministic PageIndex transport 和合成 fixture，但必须明确它们没有证明真实 provider 的可用性。
- 不为远程多人、权限、分布式 worker、云部署或生产级观测预建基础设施。

## 2. 冻结边界

以下决定已由 Spec 确认，实施中不重新讨论：

### 2.1 产品行为

- 一次性全量替换 Streamlit 展示层，不保留双轨兼容 UI。
- 本地单用户，默认只绑定 `127.0.0.1`，不实现登录、租户、远程多人或公网部署。
- 保留会话创建/切换/重命名/单个删除/批量删除；文档上传/替换/删除；scope；历史和窗口化历史；提交、进度、答案、引用和重试。
- 逻辑 `Turn` 表示一个用户问题；`Attempt` 表示该问题的一次执行；`Checkpoint` 表示可恢复的安全边界。
- 暂停在同一 Attempt 中继续；任何错误在同一 Turn 下创建新 Attempt 并优先尝试最后有效 Checkpoint；Checkpoint 不可验证时从当前 revision 重新研究。
- 重写创建新 Turn；旧 Turn 从公共历史和 Agent 上下文隐藏，但私有诊断 Trace 保留。
- 一个工作区只允许一个顶层活动 Turn；可以浏览和切换会话，但不能同时提交第二个问题。
- 最终答案只在结构、引用和持久化校验完成后一次性呈现，不做 provider token streaming。

### 2.2 数据和安全

- 旧运行时会话和旧 Agent SQLite 数据不属于兼容目标，不做隐式迁移；不兼容时只允许显式 reset。
- Agent SQLite 是 Turn、Attempt、Checkpoint、Interaction Trace、公开消息和 citation snapshot 的事实来源。
- SessionStore 只保存脱敏的 best-effort 请求关联和底层诊断，不作为用户历史或 checkpoint 来源。
- Trace 不保存隐藏推理、API key、完整 provider payload、原始文档副本和无界二进制。
- 证据请求必须携带 revision-bound ref，不接受任意路径；文档替换保留 `docId` 但生成新 revision，旧引用显示 `stale`；删除后的历史引用显示 `deleted`。

### 2.3 技术和模块边界

- React 19 + TypeScript + Vite 是前端运行时；样式使用 CSS tokens/CSS Modules，不引入默认主题型 UI 套件或 Tailwind。
- Agent gateway 是独立于 PageIndex backend 的本地应用边界，可以和 backend 由同一个 launcher 管理。
- gateway 只编排 `AgentApplicationService`、repository、research loop、model adapter 和 PageIndex client；不得把答案生成或 Agent state 移入 `index_tree`。
- 研究工具在一个模型响应内仍按返回顺序串行执行；不实现工具并行、线程池、worker queue 或自动 call coalescing。

## 3. 当前基线与目标结构

### 3.1 已有可复用基线

当前仓库已经提供可复用的事实和 seam：

- `pageindex_agent/application.py`：当前 Agent application service，承载会话、scope、turn、历史和研究调用。
- `pageindex_agent/domain.py`、`ports.py`：现有公开业务 DTO 和适配器边界。
- `pageindex_agent/research/`：ResearchContext、工具协议、研究循环、Ledger 和答案合同。
- `pageindex_agent/infrastructure/pageindex_http.py`：PageIndex 管理视图和 research view，包含文档、搜索、导航和 evidence 访问。
- `pageindex_agent/infrastructure/sqlite_repository.py`：当前 Agent SQLite repository，作为新 schema 的实现起点，不承诺旧数据兼容。
- `pageindex_agent/config.py`：严格配置、model profile、预算和环境密钥读取。
- `pageindex_agent/ui/history_component_frontend/`：现有 React/Vite 构建基础和虚拟化历史参考；它不是新产品运行时，必须移除 Streamlit component 依赖和旧交互入口。
- `pageindex_environment/launcher.py`、`scripts/start_pageindex_*.ps1`：现有 backend/Agent 启动逻辑，需扩展为统一 workspace launcher。
- `scripts/prepare_agent_demo_data.py`：已生成 canonical Markdown/PDF fixture 的基础脚本。

不直接复用的内容：

- `pageindex_agent/streamlit_app.py` 和 `pageindex_agent/ui/history_component.py` 不再作为新 UI 入口。
- 旧 Streamlit rerun 状态、旧历史组件消息格式和旧 SQLite 记录不作为新协议。
- `dist/`、`node_modules/`、`.pytest_cache/` 等生成物不属于计划交付内容。

### 3.2 目标代码结构

第一版只建立实际切片需要的文件，目标边界如下；不要求一开始创建全部空文件：

```text
pageindex_agent/
|-- application.py                    # 会话、文档、Turn 生命周期的唯一业务入口
|-- domain.py                         # Turn/Attempt/Checkpoint/Trace/DTO
|-- ports.py                          # repository、runner、PageIndex 和事件公开 seam
|-- bootstrap.py                      # composition root
|-- config.py                         # 现有严格配置，补充 gateway/storage/replay 限制
|-- research/                         # 现有研究 loop 和工具合同
|-- infrastructure/
|   |-- sqlite_repository.py           # 新 Agent schema 与事务操作
|   |-- checkpoint_store.py            # checkpoint 序列化、校验、恢复
|   |-- pageindex_http.py              # 保持 PageIndex public contract
|   `-- model_adapter.py               # profile 冻结和模型调用
|-- gateway/
|   |-- app.py                         # FastAPI Agent gateway
|   |-- dto.py                         # HTTP DTO/error envelope
|   |-- commands.py                    # commandId 幂等和生命周期命令
|   |-- events.py                      # 公开事件、seq、replay 和快照
|   |-- evidence.py                    # revision-bound evidence proxy
|   `-- static.py                      # React production build 静态资源
`-- ui/
    `-- history_component_frontend/    # 物理构建目录改造成完整 workspace app
        |-- src/
        |   |-- app/                   # router、query client、composition
        |   |-- features/conversations/
        |   |-- features/documents/
        |   |-- features/research/
        |   |-- features/evidence/
        |   |-- features/trace/
        |   |-- lib/api.ts
        |   |-- lib/sse.ts
        |   |-- state/workspaceStore.ts
        |   `-- styles/
        `-- e2e/                        # Playwright 主路径
```

继续使用现有 Vite 物理目录是成本控制决定，不代表保留旧组件行为。第一切片会删除 `streamlit-component-lib` 依赖和 `Streamlit.setComponentValue` 等入口；新 gateway 直接提供 production build，不再由 Streamlit 嵌入。

## 4. 纵向切片总览

| 切片 | 用户可见增量 | 主要风险/假设 | 前置 | 完成证据 |
| --- | --- | --- | --- | --- |
| S1 工作区启动与读路径 | 一条命令打开 React 空工作区，读取会话、文档和 scope | gateway 静态服务、现有 Application Service 读取边界可复用 | 无；依赖现有 PageIndex health | launcher smoke、gateway contract、React build |
| S2 提问、进度与答案 | 真实提交问题，看到 SSE 阶段/工具/证据，得到一次性带引用答案 | Agent runner 可在 gateway 长任务中稳定工作；一个 active Turn 约束正确 | S1 | scripted model + real gateway + SQLite + browser submit |
| S3 生命周期恢复与诊断 | pause/resume、restart、error retry、rewrite、checkpoint 和 Interaction Trace | checkpoint 可重建研究上下文；事务与迟到事件不互相污染 | S2 | lifecycle/recovery/replay/trace tests |
| S4 证据检查器 | Markdown 行、PDF 页面、资产、stale/deleted/unavailable | revision-bound ref 和大响应边界不被绕过 | S2，S3 的 citation/trace DTO | evidence contract + Playwright citation flow |
| S5 历史导航、视觉和无障碍验收 | Turn 导航、URL 恢复、Trace 展开/导出、桌面/移动完整体验 | 长历史、焦点、抽屉和响应式布局不破坏主路径 | S1-S4 | 四组 viewport Playwright + keyboard + final verify |

每个切片包含真实实现、确定性测试和退出条件。达到退出条件后停止该切片的打磨；未验证能力列入报告，不通过降低验收标准掩盖。

## 5. 切片 S1：工作区启动与读路径

### 5.1 用户场景和目标

用户执行一个 workspace launcher，在一个 localhost 地址打开暖象牙画布的 React 工作区；可以看到空状态、会话列表、文档列表和当前 scope，不需要 Streamlit。

这一切片验证：gateway 能装配现有 Application Service、React production build 能由 gateway 提供、PageIndex 管理读取仍然走公开 HTTP seam、空 workspace 不显示假成功内容。

### 5.2 实施任务

1. 建立 gateway composition root。
   - 在 `pageindex_agent/gateway/app.py` 暴露 `/health`、`/api/v1/bootstrap` 和静态资源入口。
   - 通过 `bootstrap.py` 创建配置、repository、PageIndex management/research view、model adapter 和 `AgentApplicationService`。
   - health 必须报告 Agent SQLite、PageIndex health、production build 和 active model profile 的明确状态；缺失密钥或 profile capability 不匹配返回失败，不返回固定成功。
2. 扩展公开 read DTO。
   - 会话列表包含 id、标题、更新时间、公开 Turn 数量和活动状态。
   - 文档列表来自 PageIndex，包含 `docId`、revision、名称、类型、页数/行数和 availability。
   - scope 返回当前 doc IDs、文档摘要、revision 摘要和空 scope 状态。
   - 统一响应使用 `conversationId`、`turnId`、`attemptId`、`status`、`data`、`error` 字段，错误至少含稳定 `code` 和安全 `message`。
3. 提供会话和文档管理主路径。
   - 保留创建、切换、重命名、单个删除和批量删除。
   - 含活动 Turn 的会话删除必须被 gateway 拒绝，UI 要求先暂停/结束并显式确认；删除只清理 Agent 侧事实，不删除 PageIndex 文档。
   - 保留文档上传、替换、删除和 scope 设置；当前活动 Turn scope 内文档 mutation 先返回冲突错误。
   - 新上传/替换只在 PageIndex 解析和索引成功后更新 UI；失败不能显示半成品。
4. 将 Vite 工程改成独立 app。
   - 保留 React 19、TypeScript、Vite 和现有锁文件基础，移除 `streamlit-component-lib`。
   - 使用 React Router、TanStack Query、Zustand、`@tanstack/react-virtual`、`lucide-react` 和 CSS tokens。
   - 实现三栏骨架：左会话/scope、中空状态/读取流、右检查器占位；所有占位都必须显示明确 loading/empty/unavailable，而不是静态研究结果。
5. 增加 workspace launcher。
   - 新增 `scripts/start_agent_workspace.ps1`，负责启动 PageIndex backend 和 Agent gateway、健康检查、端口冲突、统一退出和日志路径。
   - `pageindex_environment/launcher.py` 增加 `workspace` target，保留现有 backend target 供 PageIndex contract 测试使用；不再用 `streamlit` 作为新产品入口。
   - 新增 `scripts/build_agent_workspace.ps1`，将 npm cache 和输出放在 `.local/runtime`/`.local/artifacts`。

### 5.3 交付和验证

- `GET /health` 能区分 PageIndex、Agent DB、frontend build、profile error。
- Playwright 能打开 production build，创建会话、重命名、切换、批量删除，并看见空 workspace。
- 上传 Markdown/PDF 后列表显示真实 PageIndex revision；scope 选择刷新后保持。
- 无 scope 时提交入口显示阻止状态，但此切片不启动研究。
- `npm run typecheck`、`npm run build` 和 gateway contract tests 通过。

### 5.4 退出条件

S1 完成后可以从 launcher 启动并访问 React 工作区；所有会话/文档/scope read/write 请求已通过 gateway，且没有任何新 UI 路径依赖 Streamlit。

## 6. 切片 S2：提问、进度和一次性答案

### 6.1 用户场景和目标

用户选择一个或多个文档 scope，提交问题，在中间章节流看到 `phase`、`action`、`evidence` 和 `checkpoint` 进度，研究完成后一次性看到经过 citation 校验的答案；答案正文中的引用可被选中。

这一切片优先验证最高价值的真实闭环：React -> gateway -> Application Service -> research loop -> PageIndex HTTP -> gateway SSE -> React。

### 6.2 实施任务

1. 实现 submit contract。
   - `POST /api/v1/conversations/{conversationId}/turns` 接收问题和客户端 `commandId`，服务端原子冻结 scope doc IDs 与当前 revisions。
   - 创建 `Turn` 和首个 `Attempt`，返回 IDs 和当前状态；空 scope、超长问题和已有 active Turn 返回稳定错误。
   - profile 在创建 Attempt 时冻结为安全快照，后续配置变更不影响当前 Turn。
2. 实现单 active Turn runner。
   - gateway 使用单一 execution coordinator 调用既有 `AgentApplicationService`/research runner；不引入 worker queue。
   - runner 为每个 ProgressEvent 生成公开事件适配，按真实工具执行顺序发送，不把多个 tool call 表现为并行。
   - 研究错误统一转换为 `error + code + message`；正常的 `answered`、`insufficient_evidence`、`clarification_required` 不与 error 混合。
3. 实现 SSE 协议第一版。
   - 事件统一包含 `id`、`event`、`turnId`、`attemptId`、`seq`、`createdAt`、`data`。
   - S2 先覆盖 `state`、`phase`、`action`、`evidence`、`answer`、`complete` 和 `error`；`checkpoint`、`paused`、`retrying` 事件在 S3 的持久生命周期 seam 接通后启用，不能发送不可恢复的假 checkpoint。
   - 先持久化公开事实，再发送事件；SSE 发送失败不回滚事实。
   - answer 事件只在答案结构、citation 和持久化校验完成后发送。
4. 实现 React 研究流。
   - TanStack Query 读取当前 conversation/history；Zustand 保存活动 attempt、事件和检查器局部状态。
   - SSE adapter 按 event ID/attempt 去重，断线时先重新读取状态；S1 阶段先支持快照恢复，S3 完成完整 replay。
   - 研究进行中显示当前 scope/revision 已冻结，禁止误导用户修改活动文档。
   - 最终答案使用编辑式章节正文，不使用聊天气泡；引用以脚注按钮呈现。
5. 持久化最小公开结果。
   - 保存 Turn、Attempt、公开消息、citation snapshot 和公开进度，保证刷新可读。
   - 不把 provider payload、隐藏推理或图片 base64 写入公开响应。

### 6.3 交付和验证

   - 使用 scripted model + deterministic PageIndex transport，浏览器可以真实提交问题并接收至少一条 phase、action、evidence、answer、complete 事件。
- 使用真实 PageIndex HTTP TestClient 验证 scope、search、evidence citation 的 DTO 契约。
- 真实答案不是前端固定 JSON；模型失败时 UI 显示 error code 和原因。
- 一个 response 返回多个合法工具调用时，UI 按执行顺序显示；sibling call 不消费同响应新 handle。
- 答案刷新后仍从 SQLite 恢复；无效 citation 不得进入 answer 事件。

### 6.4 退出条件

从工作区选择 scope 到获得一次性验证答案的完整路径可重复执行；SSE 事实和 UI 状态没有依赖 Streamlit rerun，且单 active Turn 规则有自动化测试。

## 7. 切片 S3：生命周期恢复、checkpoint 与 Interaction Trace

### 7.1 用户场景和目标

用户可以暂停当前研究、继续同一 Attempt；gateway 重启后看到 interrupted 并手动恢复；模型或 PageIndex 抛错后点击重试，在同一 Turn 下创建新 Attempt 并复用可验证 Checkpoint；用户暂停后重写问题，旧 Turn 从公共历史隐藏但可从诊断入口查看 Trace。

这是整个方案的最高风险切片，必须先验证事务、取消、迟到结果和 checkpoint 可重建上下文，而不是只保存“进度文字”。

### 7.2 Agent SQLite schema

在 `pageindex_agent/infrastructure/sqlite_repository.py` 中建立新 schema。旧表只作为迁移输入参考，不做旧数据兼容。

| 表 | 关键字段和职责 |
| --- | --- |
| `conversations` | `conversation_id`、标题、当前 scope doc IDs、时间、删除/更新状态 |
| `turns` | `turn_id`、conversation、问题、scope snapshot、revision fingerprint、replacement 关系、public visibility、当前 attempt、时间 |
| `attempts` | `attempt_id`、turn、`running/paused/completed/error/interrupted`、profile snapshot、错误 code/message、stop reason、checkpoint ref、时间 |
| `checkpoints` | attempt、序号、schema version、revision fingerprint、结构化 state、校验摘要、创建时间 |
| `messages` | 公开 user/assistant 内容、可见性、时间；不保存隐藏 reasoning |
| `citations` | citation ID、doc/revision、source kind、locator、availability、snapshot metadata |
| `interaction_trace_events` | append-only seq、session/turn/attempt、event kind、脱敏 payload、状态、耗时、时间 |
| `sse_events` | event ID、attempt、seq、公开事件 payload、可 replay 期限/清理信息 |
| `command_receipts` | commandId、命令类型、目标、原始结果、创建时间，保证幂等 |

必须建立 `conversation_id`、`turn_id`、`attempt_id`、`seq` 和 revision fingerprint 索引；删除会话只级联删除 Agent 事实，不删除 PageIndex 文档。

### 7.3 Checkpoint serializer 和事务规则

1. 在 `checkpoint_store.py` 增加带 schema version 的序列化/反序列化。
2. `ResearchContext` 必须能导出并恢复下一次模型决策所需的 observations、handles、continuations、ledger、budget、scope/revision 和 replay tail；只保存描述文字不算可恢复。
3. 校验包括 schema version、scope doc IDs、每个 document revision、state hash、attempt identity 和 required fields。
4. 不兼容、缺失、损坏或 revision mismatch 时，恢复调用返回明确的 `checkpoint_unavailable` 结果，retry 创建新 Attempt 从当前 revision 研究，不使用部分状态。
5. checkpoint、Attempt/Turn 状态和 Interaction Trace 在同一 Agent SQLite transaction 中提交；提交成功后才 publish SSE。
6. 强制暂停在 cancellation token 被当前调用确认后提交最新安全边界；未提交调用结果不写入 checkpoint、答案或业务 Trace。迟到 transport 结果按 attempt generation 丢弃。
7. 终态答案保存成功后可以清理临时 checkpoint，但公开答案、citation、错误和 Attempt 摘要仍保留。

### 7.4 生命周期命令

- `pause`：`running -> paused`，取消 LLM/PageIndex，回退至最近 committed checkpoint。
- `resume`：`paused -> running`，同一 Turn/Attempt；不存在有效 checkpoint 时返回明确错误。
- `retry`：`error -> new Attempt(running)`，先验证 checkpoint；新 Attempt 不能复制未提交结果。
- `rewrite`：`paused/error/interrupted -> new Turn(running)`，设置 replacement relation；旧 Turn 不进入 public history/Agent context。
- gateway startup：所有遗留 `running -> interrupted`，不自动再次调用模型。
- commandId：相同命令重复提交返回首次结果，不重复创建 Attempt/Turn；状态冲突返回稳定 conflict code。

### 7.5 Interaction Trace

Trace 记录问题、命令、状态转换、phase/action/evidence/checkpoint/error、工具名、call ID、脱敏参数摘要、结果状态、引用 ID、预算、耗时和 model profile。它不进入 Agent context。

- 右栏按 attempt 展示，支持 error/tool/evidence/attempt 筛选和展开。
- rewrite 隐藏 Turn 仍可按 ID 查询；删除会话或明确诊断清理后不可查询。
- 默认随 Agent 会话保留；导出只生成用户主动请求的脱敏 JSON 到 `.local/agent-runs/`，不被运行时重新读取。
- export payload 有字段白名单和大小上限；禁止密钥、hidden reasoning、provider payload、原始文档和无界 base64。

### 7.6 交付和验证

- `test_checkpoint_recovery.py`：有效恢复、schema mismatch、corrupt state、stale revision、预算/ledger/handle 恢复。
- `test_turn_lifecycle.py`：pause/resume 同 attempt、error retry 新 attempt、rewrite 新 Turn、restart interrupted、active Turn 全局互斥。
- `test_command_idempotency.py`：重复 submit/pause/resume/retry/rewrite 无重复事实。
- `test_sqlite_transaction_order.py`：DB commit 失败不发 SSE；SSE 发送失败事实仍可从 snapshot 读取。
- `test_interaction_trace.py`：事件完整、私密字段剥离、隐藏 Turn 查询和删除语义。
- `test_sse_reconnect.py`：Last-Event-ID、event dedupe、snapshot first、replay unavailable、终态重复幂等。
- Playwright：暂停后继续、错误重试、暂停后重写、刷新后恢复当前状态。

### 7.7 退出条件

所有生命周期行为都能由 deterministic runner 重复证明；任何失败均显示统一错误标签，不依赖“可重试原因”分类；checkpoint 无法恢复时没有静默混用部分状态。

## 8. 切片 S4：证据检查器与页面预览

### 8.1 用户场景和目标

用户点击答案脚注，右侧切换为证据检查器：Markdown 显示行号上下文，PDF 显示页码和 rendered page，资产按需加载；文档被替换或删除后，历史 citation 显示 stale/deleted；加载失败有 error 和 retry，而不是空白。

### 8.2 实施任务

1. gateway evidence proxy。
   - 新增按 citation ID 或 revision-bound locator 获取 Markdown line range、parsed PDF page、rendered PDF page 和 extracted asset 的接口。
   - 所有请求服务端重新验证 docId/revision/ref 与 citation snapshot，不接受前端任意路径。
   - 对响应设置有限的最大字节数、页图尺寸和 asset 类型白名单；超限返回 `evidence_too_large`，不静默截断。
   - PageIndex document replacement/deletion 后进行 availability re-check，保留历史 snapshot。
2. React evidence inspector。
   - 引用按钮带 accessible name、citation ID、source、revision、页码/行号和 availability。
   - Markdown 预览显示精确行号和有界上下文，超长/缺失/stale 有文字状态。
   - PDF 预览分离 parsed text、blocks、rendered image 和 asset；使用按需加载和 AbortController。
   - 错误显示稳定 code、source locator、retry；不将空响应当作成功。
3. 右栏模式和移动抽屉。
   - research trace/evidence inspector 通过轻量 segmented control 切换。
   - 桌面右栏聚焦当前 evidence；移动改为底部抽屉，关闭后焦点回到 citation。

### 8.3 交付和验证

- `test_evidence_gateway_contract.py` 覆盖 Markdown/PDF/asset、stale/deleted/unavailable 和跨 revision 拒绝。
- Playwright 点击 Markdown citation 后能定位行号；点击 PDF citation 后能看到页码与渲染页；资产加载失败可重试。
- 超大响应不会写入无限 Zustand/Query 缓存；预览请求被取消时不覆盖新选中的 citation。

### 8.4 退出条件

引用检查路径在桌面和移动端可操作，且历史引用不会静默跳转到新 revision；PageIndex 仍只提供 evidence，不产生 Agent answer。

## 9. 切片 S5：轮次导航、视觉系统、无障碍和最终 Demo

### 9.1 用户场景和目标

用户在长会话中通过窄导航轨跳转到任意 Turn，当前可见 Turn 随滚动高亮，点击“跳到最新”回到底部；刷新、前进、后退保持阅读位置和 citation 选择。桌面三栏和移动抽屉均满足 Claude 风格与 WCAG 2.2 AA 主路径要求。

### 9.2 实施任务

1. 历史和轮次导航。
   - gateway 提供窗口化 history、Turn summary、稳定 Turn anchor 和 cursor/offset；不把完整长日志一次加载到内存。
   - 使用 `@tanstack/react-virtual` 渲染章节流和导航列表；按需加载目标 Turn。
   - public navigation 过滤 rewrite-hidden Turn；诊断入口可按 ID 跳转。
   - citation inspector 提供“返回答案位置”，不破坏 URL。
2. URL 和浏览器语义。
   - React Router 保存 `conversationId`、`turnId`、`attemptId`、`citationId` 和 inspector mode。
   - refresh 先加载 snapshot/history，再按 Last-Event-ID 重新连接；前进/后退只改变阅读位置，不重发 command。
   - 缺失、deleted、unavailable 对象显示明确状态页，不重定向为其他对象。
3. Claude 视觉系统。
   - 暖象牙 `#FAF9F6` 画布、近黑墨色、单一 earthy clay 强调色、硬边分隔、零阴影、默认零圆角。
   - 研究章节采用编辑式排版；问题是章节标题，答案是正文；状态以文字/结构/图标共同表达。
   - 使用本地/开放字体 fallback，不从 CDN 运行时加载；引用、revision、页码和 trace 元数据使用 mono。
4. 键盘和焦点。
   - `Ctrl+Enter` 提交，`Shift+Enter` 换行，`Esc` 关闭抽屉/检查器。
   - 会话、Turn、citation 列表支持 roving/tab navigation；焦点进入 inspector，关闭后恢复触发引用。
   - loading/error/paused/unavailable 使用 `aria-live` 和文本；focus-visible 对比度通过检查。
5. 视觉验收和收口。
   - Playwright 固定验证 `1440x900`、`1280x800`、`390x844`、`768x1024`。
   - 断言不只检查截图：同时检查 canvas/DOM 非空、关键按钮可操作、没有横向溢出、引用定位和抽屉焦点。
   - 生成脱敏验证报告到 `.local/agent-runs/`，不将截图或运行日志作为业务事实。

### 9.3 退出条件

长历史可跳转、URL 可恢复、Trace 可展开/导出、键盘主路径可完成，四组 viewport 没有内容遮挡或功能缺失；统一 verify 命令的确定性层全绿。

## 10. Gateway 与 API 执行合同

### 10.1 核心 HTTP 路径

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| `GET` | `/health` | 服务、Agent DB、PageIndex、frontend build、profile/preflight 状态 |
| `GET` | `/api/v1/bootstrap` | 会话、文档、scope、当前 active Turn 和 capability |
| `GET/POST/PATCH/DELETE` | `/api/v1/conversations` | 会话列表、创建、重命名、删除 |
| `POST/DELETE` | `/api/v1/conversations/batch-delete` | 批量删除并返回删除摘要 |
| `GET/POST/PUT/DELETE` | `/api/v1/documents`、`/api/v1/documents/{docId}` | 文档列表、上传、替换、删除 |
| `GET/PUT` | `/api/v1/conversations/{conversationId}/scope` | scope 读取和设置 |
| `GET` | `/api/v1/conversations/{conversationId}/turns` | 窗口化 Turn/history 摘要 |
| `GET` | `/api/v1/turns/{turnId}` | Turn、Attempt、公开消息和 citation |
| `POST` | `/api/v1/conversations/{conversationId}/turns` | 创建 Turn + Attempt 并启动研究 |
| `POST` | `/api/v1/turns/{turnId}/attempts/{attemptId}/pause` | 强制暂停 |
| `POST` | `/api/v1/turns/{turnId}/attempts/{attemptId}/resume` | 同 Attempt 继续 |
| `POST` | `/api/v1/turns/{turnId}/attempts/{attemptId}/retry` | 同 Turn 新 Attempt |
| `POST` | `/api/v1/turns/{turnId}/rewrite` | 创建 replacement Turn |
| `GET` | `/api/v1/turns/{turnId}/attempts/{attemptId}/events` | SSE 和 Last-Event-ID replay |
| `GET` | `/api/v1/citations/{citationId}/preview` | revision-bound evidence preview |
| `GET` | `/api/v1/turns/{turnId}/trace` | Trace 查询、过滤、分页 |
| `POST` | `/api/v1/turns/{turnId}/trace/export` | 生成脱敏 JSON 导出 |

具体字段以 OpenAPI/DTO contract test 为准；前端不直接依赖 Python 内部类型。

### 10.2 命令和事件规则

- submit、pause、resume、retry、rewrite 均要求 client-generated `commandId`。
- 相同 `commandId` 返回首次命令结果；不同命令同时作用于不允许的状态时返回 conflict code。
- 每条 SSE 事件含 `id/event/turnId/attemptId/seq/createdAt/data`；按 attempt 单调递增。
- 连接重建先获取当前公开 snapshot，再按 `Last-Event-ID` 补发可用事件；无法补发时发送 `replay_unavailable` 和恢复建议，不伪造历史。
- 终态事件可以重复，React adapter 必须幂等；旧 attempt 事件不能污染新 attempt。

## 11. 前端模块执行合同

| 模块 | 责任 | 不负责 |
| --- | --- | --- |
| `app` | Router、QueryClient、错误边界、bootstrap、全局快捷键 | 业务 API 细节、研究策略 |
| `features/conversations` | 会话列表、创建/重命名/删除、窗口化历史入口 | 直接读 SQLite |
| `features/documents` | 文档列表、上传/替换/删除、scope 摘要和 mutation 状态 | 解析 PDF、判断 citation 可信度 |
| `features/research` | composer、章节流、progress/action/evidence/answer、Turn commands | 生成答案、决定充分性 |
| `features/evidence` | citation footnote、Markdown/PDF/asset inspector、stale/deleted/error | 直接访问文件路径 |
| `features/trace` | trace 展开、过滤、attempt 切换、脱敏导出 | 展示 hidden reasoning/provider payload |
| `lib/api.ts` | OpenAPI 生成类型和 HTTP error envelope | Zustand 业务状态 |
| `lib/sse.ts` | 事件解析、Last-Event-ID、dedupe、replay fallback | 直接修改 DOM |
| `state/workspaceStore.ts` | 活动 attempt、选中 citation、inspector、抽屉和 SSE 索引 | 长期 server facts |
| `styles` | tokens、布局、状态、响应式、focus-visible | 业务条件判断 |

服务端 adapter 和前端 DTO 必须在同一 contract fixture 下验证，禁止在 UI 里把稳定错误码转换成模糊成功。

## 12. 启动、配置和 Demo 数据

### 12.1 日常命令

首次准备：

```powershell
uv sync --frozen --dev
Push-Location pageindex_agent/ui/history_component_frontend
npm ci
Pop-Location
```

构建和验证：

```powershell
pwsh -File .\scripts\build_agent_workspace.ps1
pwsh -File .\scripts\verify_agent_workspace.ps1 -Reset
```

日常启动：

```powershell
pwsh -File .\scripts\start_agent_workspace.ps1 -EnvFile .env.local
```

launcher 必须设置 `PYTHONDONTWRITEBYTECODE=1`、`UV_CACHE_DIR=.local/runtime/uv-cache` 和 npm cache 到 `.local/runtime/npm-cache`；日志写入 `.local/runtime`，不得新建根目录临时输出。

### 12.2 正式与 Demo 路径

- 正式 PageIndex workspace：`workspace/` 或 `PAGEINDEX_WORKSPACE` 指定路径。
- Agent 事实库：`.local/runtime/agent/agent.db`。
- PageIndex/SessionStore best-effort 诊断：`.local/runtime/sessions.sqlite3`。
- 用户主动导出：`.local/agent-runs/`。
- Demo runtime：`.local/runtime/demo`。
- Demo fixture：`.local/scratch/agent-demo-inputs/reporting-deadlines.md`、`.local/scratch/agent-demo-inputs/visual-report.pdf`。

`-Reset` 只能删除 Demo runtime 和 Demo fixture，重新运行 `scripts/prepare_agent_demo_data.py`；不得删除正式 workspace、`.env.local` 或用户导出。

### 12.3 Model profile

- profile 从 `config/agent.toml` 和 `.env.local` 加载，preflight 预先校验 credential、wire API、tool calling、structured output 和 vision capability。
- 创建 Turn 时写入 profile snapshot；运行中修改配置不影响当前 Attempt，修改后必须重启 gateway。
- 缺 key、profile 不存在、capability mismatch 和 provider transport error 都以错误标签、稳定 code 和安全 message 返回。
- 日常 deterministic verify 使用 scripted model；真实模型 live smoke 单独运行，不是统一验证的必要条件。

## 13. 测试与验证矩阵

### 13.1 Python 契约和业务测试

保留现有 `tests/pageindex_agent` 的 research loop、evidence guard、unified response、workspace flow 和 history 测试；新增或调整以下测试：

| 测试 | 证明内容 |
| --- | --- |
| `test_gateway_contract.py` | HTTP DTO、错误 envelope、OpenAPI 路径和 preflight |
| `test_sqlite_agent_schema.py` | 新 schema、索引、级联删除和 reset |
| `test_turn_lifecycle.py` | Turn/Attempt 状态转换、active Turn、rewrite visibility |
| `test_checkpoint_recovery.py` | 序列化恢复、schema/stale/corrupt fallback |
| `test_transaction_order.py` | SQLite commit 与 SSE publish 顺序 |
| `test_command_idempotency.py` | commandId 去重和冲突 |
| `test_sse_reconnect.py` | Last-Event-ID、replay、snapshot、终态重复 |
| `test_trace_export.py` | trace 白名单、清理、导出、敏感字段剥离 |
| `test_document_mutation_guards.py` | active scope 文档 mutation、stale/deleted citation |
| `test_evidence_preview_contract.py` | Markdown/PDF/asset、大小边界、revision guard |
| `test_workspace_launcher.py` | child process、health check、端口冲突和统一退出 |

### 13.2 浏览器和视觉测试

Playwright 运行真实 production build 和 gateway，使用 scripted model/deterministic PageIndex transport：

1. 空 workspace -> 创建会话 -> 上传 Markdown/PDF -> 设置 scope。
2. 提交问题 -> SSE 进度 -> 一次性答案 -> citation 预览。
3. pause -> resume 同 Attempt；模拟 error -> retry 新 Attempt。
4. pause -> rewrite，新 Turn 公共可见，旧 Turn 仅诊断可见。
5. 刷新、断线、前进/后退恢复 URL、Turn、Attempt、citation 和 inspector mode。
6. Turn navigator 点击跳转、当前高亮、跳转最新、虚拟化历史。
7. Trace 展开、过滤、Attempt 切换、脱敏导出。
8. 键盘提交/暂停/继续/重试、Esc 关闭 inspector、焦点回到 citation。
9. `1440x900`、`1280x800`、`390x844`、`768x1024` 无横向溢出、遮挡或空白假成功。

### 13.3 统一验证脚本

新增 `scripts/verify_agent_workspace.ps1`，默认按顺序执行：

1. 配置/路径/preflight 检查；
2. `ruff check` 和 Python import/architecture checks；
3. Agent SQLite/gateway/research/evidence/SSE 测试；
4. frontend `npm run typecheck` 和 `npm run build`；
5. Playwright desktop/mobile 主路径；
6. 汇总每项为 `success`、`partial`、`failed` 或 `unknown`，任一确定性步骤失败返回非零。

`-Reset` 才重建隔离 Demo fixture/runtime；不传 `-Reset` 不做破坏性删除。真实模型/PageIndex live smoke 使用单独脚本，报告 provider 不可用时的 `unknown`，不能伪造 `success`。

## 14. 实施顺序与变更门禁

### 14.1 推荐顺序

1. S1 先打通 launcher、gateway health、React shell、会话/文档/scope 读写。
2. S2 再打通一个真实 Turn 的 submit/SSE/answer/citation 闭环。
3. S3 在已有闭环上加入 checkpoint、pause/resume/retry/rewrite、restart 和 Trace；不提前把生命周期逻辑塞进前端。
4. S4 接通 revision-bound citation 的 Markdown/PDF/asset 读取和右栏检查器。
5. S5 最后处理长历史、Turn 导航、URL、视觉、键盘、移动 drawer 和完整 Playwright 验收。

### 14.2 必须暂停并请求确认的变化

以下变化不能在实施中自行决定：

- 改用非 React/Vite 技术栈或改变已确认状态机；
- 将 Agent state、答案生成或 checkpoint 移入 PageIndex backend；
- 修改 PageIndex public HTTP schema、revision 或 evidence identity 语义；
- 引入工具并发、远程 worker、用户登录、多人会话或新的生产部署边界；
- 将错误拆成新的产品状态、改变 retry/rewrite 的公共行为；
- 将最终答案改成未经校验的 token streaming；
- 把 hidden reasoning、provider payload 或原始文档写入 Trace。

局部文件拆分、CSS token 数值、测试 fixture 内容、内部函数名和模块内实现可以按工程需要调整，只要不改变上述契约。

## 15. 风险、证据和完成定义

### 15.1 最高风险

| 风险 | 处理方式 | 未解决时的结论 |
| --- | --- | --- |
| Checkpoint 只能保存进度文字，不能重建 research context | 以 `ResearchContext export/restore` contract test 作为 S3 闸门 | S3 failed，不进入视觉收口 |
| SQLite commit 与 SSE publish 竞态 | 事务事件测试、snapshot-first reconnect、event dedupe | SSE/recovery partial 或 failed |
| 迟到 provider/PageIndex 结果覆盖暂停/新 Attempt | generation token + attempt guard + cancellation test | lifecycle failed |
| 前端 DTO 与 gateway 漂移 | OpenAPI/contract fixture + CI build | S2/S4 failed |
| stale/deleted 引用误读新版本 | 服务端 revision guard + replacement/deletion integration test | evidence failed |
| PDF/asset 大响应导致前端无界缓存 | 服务端限额、按需请求、AbortController、virtualized UI | evidence partial |
| 旧 Streamlit 入口仍被启动 | launcher smoke 断言 gateway/static route，搜索禁止依赖 | full rewrite not achieved |
| 真实 provider 不可用 | deterministic path 与 live smoke 分离 | deterministic success，live unknown |

### 15.2 每片证据报告

每个切片完成时记录：

- 用户操作路径和实际 URL；
- 运行命令、配置 profile、fixture 和 reset 状态；
- 自动化测试命令及结果；
- Playwright viewport/keyboard 结果；
- 真实实现、测试替代、未验证能力；
- `success`、`partial`、`failed` 或 `unknown` 结论及原因。

记录放在 `.local/agent-runs/`，只保留脱敏诊断和用户主动导出的结果，不把临时日志提交到 Git。

### 15.3 总完成定义

本计划完成必须同时满足：

1. `scripts/start_agent_workspace.ps1` 能在受控本地环境启动 PageIndex backend 和 Agent gateway，打开 React production build。
2. 会话、文档、scope、history、Turn navigator、submit/progress/answer/citation、pause/resume/retry/rewrite 和 Trace 主路径真实可操作。
3. Agent SQLite 的 Turn/Attempt/Checkpoint/Trace 事务和恢复合同通过自动化测试；旧数据不兼容时能显式 reset。
4. SSE 的 event ID、seq、Last-Event-ID、snapshot fallback 和幂等终态事件通过测试。
5. Markdown 行、PDF 页面、asset preview 通过 revision-bound evidence contract，stale/deleted/unavailable 可见。
6. 桌面、移动、键盘、焦点、URL refresh/back 和轮次跳转通过 Playwright。
7. `pwsh -File .\scripts\verify_agent_workspace.ps1 -Reset` 的确定性层全部通过；真实模型 live smoke 单独报告，不用固定答案掩盖 unavailable。
8. README/启动脚本/配置路径已同步，旧 Streamlit 不再是新产品运行时，PageIndex backend 边界未被破坏。

达到以上条件后停止扩展，不为远程部署、并发执行、复杂 migration 或未来产品功能预建基础设施。

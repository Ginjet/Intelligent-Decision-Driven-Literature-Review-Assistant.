# Claude 风格本地研究工作台前端全量重做规格

状态：已对齐，待实施

标签：`ready-for-implementation`

## Problem Statement

PageIndex 当前的正式 Agent 界面由 Streamlit 外壳和一个独立的 React 历史组件共同组成。它已经能够管理文档和会话、选择研究范围、提交问题、执行 Agentic RAG、显示研究进度、保存历史和显示引用，但界面层存在以下问题：

- Streamlit DOM 和 rerun 机制限制了复杂交互、响应式布局、证据检查和实时状态恢复。
- React 组件只覆盖历史列表，引用是不可交互的文本，不能打开证据正文、PDF 页面或提取资产。
- 现有 UI 使用浅灰画布、青绿色强调色、圆角卡片和胶囊状态，与研究日志式的权威阅读体验不一致。
- 会话、研究过程、失败重试和证据核对被拆在不同层中，用户无法在一个连续工作区内完成完整的研究流程。
- 当前 Agent 日志能够关联模型、工具和 PageIndex 事件，但它是 best-effort 诊断日志，不是可恢复的研究 checkpoint；失败后不能安全复用已完成的证据。
- 现有 retry 以新的 turn 行表达，不能区分“同一个问题的执行尝试”和“用户已经改写了问题”。

用户需要一个本地单用户研究工作台，在不损失现有业务能力和 PageIndex 边界的前提下，获得更高质量的阅读、证据核验、实时进度和失败恢复体验。

## Solution

一次性将现有展示层替换为独立的 React 应用，并增加一个薄的本地 Agent gateway。React 负责完整界面和交互，Agent gateway 负责把现有 `AgentApplicationService` 暴露为同源 HTTP/SSE API，PageIndex backend 继续只负责文档 identity、revision、navigation 和 evidence。

最终产品采用 Claude 风格的研究日志语言：暖象牙画布、近黑墨色、单一黏土强调色、硬边分隔、零阴影、默认零圆角，以排版和留白表达层级。桌面端使用左侧工作区、中间研究章节流和右侧检查器三栏布局；移动端将左右区域改为抽屉或底部面板。

研究过程使用 SSE 实时传递阶段、工具动作、证据和 checkpoint 事件；最终答案必须在引用、Research Ledger 和结构全部验证完成后一次性呈现，不做未经验证的 token streaming。

研究生命周期将逻辑问题和执行尝试分开：`Turn` 表示一个用户问题，`Attempt` 表示该问题的一次执行。用户暂停后可以在同一个 attempt 中继续；发生任何错误后，用户都可以在同一个 turn 下创建新的 attempt，并由系统尝试从持久 checkpoint 继续；checkpoint 不可恢复时自动从当前 revision 重新研究。用户重写问题时创建新的逻辑 turn，旧问题从公共界面和 Agent 上下文中覆盖掉，但私有诊断日志保留。

## User Stories

1. 作为本地研究者，我想一条命令启动完整工作区，以便不需要手动管理多个服务。
2. 作为本地研究者，我想在一个地址打开 React 工作区，以便研究体验不依赖 Streamlit 控件行为。
3. 作为本地研究者，我想创建会话，以便把不同研究问题分开管理。
4. 作为本地研究者，我想切换会话，以便恢复不同研究工作的上下文。
5. 作为本地研究者，我想重命名会话，以便快速识别研究主题。
6. 作为本地研究者，我想删除会话，以便清理不再需要的研究记录。
7. 作为本地研究者，我想搜索会话列表，以便历史变长后仍能定位目标。
8. 作为本地研究者，我想上传 PDF 或 Markdown 文档，以便维护研究材料。
9. 作为本地研究者，我想查看文档名称、类型、页数/行数和 revision，以便知道研究材料的当前版本。
10. 作为本地研究者，我想替换文档内容，以便在保持稳定文档身份的同时更新材料。
11. 作为本地研究者，我想删除文档，以便移除不再需要的材料。
12. 作为本地研究者，我想为会话选择研究范围，以便答案不会混入无关文档。
13. 作为本地研究者，我想看到当前研究范围的摘要，以便在提问前确认范围正确。
14. 作为本地研究者，我想在研究进行期间知道范围和 revision 已被冻结，以便理解当前 turn 使用的材料。
15. 作为本地研究者，我想在文档发生替换或删除后看到 current、stale、deleted 或 unknown 状态，以便不误解历史引用。
16. 作为本地研究者，我想提交一个问题，以便 Agent 围绕选定文档进行真实研究。
17. 作为本地研究者，我想继续追问“它”“上一项”等问题，以便利用最近已完成 turn 的公共上下文。
18. 作为本地研究者，我想看到每个 turn 的编号、问题、状态、来源数量和完成时间，以便快速扫描研究历史。
19. 作为本地研究者，我想以章节流阅读多轮会话，以便不被聊天气泡和重复卡片打断。
20. 作为本地研究者，我想看到追问与上一轮的轻量关系提示，以便理解连续问题的上下文，但不被嵌套线程淹没。
21. 作为本地研究者，我想在研究过程中看到阶段和工具动作，以便知道 Agent 正在做什么。
22. 作为本地研究者，我想在研究进行时看到新的证据和 checkpoint 状态，以便判断研究是否持续取得进展。
23. 作为本地研究者，我想在研究进行时暂停当前工作，以便检查过程或修改问题。
24. 作为本地研究者，我想从暂停时继续同一个 attempt，以便不重复已经完成的工作。
25. 作为本地研究者，我想在模型或后端出现错误后继续同一个问题，以便复用已经验证的证据。
26. 作为本地研究者，我想看到错误代码、原因和下一步动作，以便选择继续、重试、重写或放弃。
27. 作为本地研究者，我想在 checkpoint 因 stale revision 失效时得到明确提示，以便理解为什么不能复用旧证据。
28. 作为本地研究者，我想重写当前暂停或中断的问题，以便用新的输入重新开始研究。
29. 作为本地研究者，我想让被重写的问题从公共研究日志中消失，以便旧问题不污染新的 Agent 上下文。
30. 作为本地研究者，我想在需要时查看旧 attempt 的失败原因和进度，以便诊断问题而不让它干扰主阅读流。
31. 作为本地研究者，我想在一轮内看到多个工具动作按真实执行顺序出现，以便不把串行执行误解为并行。
32. 作为本地研究者，我想让一个工具内部批量读取多个引用，以便使用现有 PageIndex ordered batch 能力。
33. 作为本地研究者，我想点击答案正文中的引用脚注，以便直接核验支持该段落的证据。
34. 作为本地研究者，我想在右侧检查器看到 Markdown 的行号上下文，以便核对原文。
35. 作为本地研究者，我想在右侧检查器看到 PDF 的页码和页面预览，以便核对版面、表格和图表。
36. 作为本地研究者，我想在右侧检查器查看提取的 PDF 资产，以便核对图片或其他视觉材料。
37. 作为本地研究者，我想在证据加载失败时看到可理解的状态和重试入口，以便不把空白预览当成没有证据。
38. 作为本地研究者，我想在研究进行时让右栏默认显示研究轨迹，以便实时关注 Agent 状态。
39. 作为本地研究者，我想点击引用后让右栏切换到证据检查，以便不必离开答案去核对来源。
40. 作为本地研究者，我想在页面刷新后回到当前会话和选中的证据，以便保持阅读位置。
41. 作为本地研究者，我想在 SSE 短暂断线后继续接收未读研究事件，以便不丢失过程状态。
42. 作为本地研究者，我想在 Agent gateway 重启后恢复历史和可恢复 checkpoint，以便本地工作不会因进程退出而丢失。
43. 作为本地研究者，我想在研究没有文档范围时得到明确提示，以便不会误以为 Agent 搜索了全部文档。
44. 作为本地研究者，我想看到 loading、empty、error、paused、stale、deleted 和 unavailable 状态，以便每个异常状态都可判断。
45. 作为本地研究者，我想在桌面和移动窗口使用同一工作流，以便不因为屏幕尺寸改变而失去核心操作。
46. 作为本地研究者，我想用键盘完成会话导航、证据选择、抽屉关闭和重试，以便不依赖鼠标。
47. 作为本地研究者，我想看到清晰的焦点和错误提示，以便辅助技术和键盘用户可以完成主路径。
48. 作为项目维护者，我想保留 PageIndex 的 identity、navigation、evidence 边界，以便前端重做不会把 Agent 状态或答案生成塞回 backend。
49. 作为项目维护者，我想用 deterministic scripted model 和 mock transport 测试主路径，以便测试不依赖外部模型、API key、Ollama 或公网。
50. 作为项目维护者，我想用 Playwright 在受控本地环境验证桌面和移动工作流，以便视觉验收不依赖静态截图。
51. 作为本地研究者，我想通过轮次导航快速跳转到任意研究轮次，以便在长历史中定位问题。
52. 作为本地研究者，我想展开结构化研究轨迹，以便阅读 Agent 的工具、证据、checkpoint 和错误过程。
53. 作为项目维护者，我想导出脱敏的 Interaction Trace，以便排查业务问题而不泄露密钥或隐藏推理。

## Implementation Decisions

### 1. 产品范围和切换方式

- 本规格是一次性全量前端重做，不提供旧 Streamlit UI 的双轨兼容入口。
- Streamlit 和现有历史组件只作为行为参考和迁移输入，不作为新产品运行时。
- 研究核心、Application Service、SQLite 事实库和 PageIndex backend 的业务边界保留；为 Agent gateway、checkpoint、Attempt 和证据预览增加必要能力。
- 新产品仍然是本地单用户应用，默认绑定 localhost，不设计远程多人、登录、租户或公网部署。
- 保留已经验证的用户可见能力：会话创建/切换/重命名/单个删除/批量删除，文档上传/替换/删除，scope 选择，历史和窗口化历史，提问、研究进度、回答、引用和失败重试。
- 旧运行时会话和旧 SQLite 数据不属于兼容目标。新架构可以使用全新 schema；发现不兼容数据时必须明确提示并允许显式 reset，不做隐式迁移或静默读取。
- 删除会话只删除该会话的 Turn、Attempt、Checkpoint、Interaction Trace、消息和 citation snapshot，不删除 PageIndex 文档；含活动 Turn 的会话必须先暂停或结束，并需要显式确认。
- 研究进行中，当前 Turn scope 内的文档禁止替换或删除；可以上传不在当前 scope 的新文档。文档替换保留 `docId`、生成新 revision，旧引用显示 `stale`；文档删除移除所有 scope 关联但保留历史 citation 快照并显示 `deleted`。
- 文档上传和替换采用同步事务：只有 PageIndex 解析、revision 和索引准备完成后才返回成功；失败不得留下半成品或破坏旧 revision。

### 2. 技术栈

- React 19、TypeScript 和 Vite 作为前端运行时和构建工具。
- React Router 管理会话和证据的 URL 状态。
- TanStack Query 管理会话、文档、历史和证据等服务器状态。
- Zustand 管理当前活动 turn/attempt、SSE 事件、选中引用、检查器模式和局部 UI 状态。
- `@tanstack/react-virtual` 继续用于长研究日志。
- CSS Modules 或按业务域拆分的标准 CSS 加统一 CSS tokens 作为样式基础。
- `lucide-react` 提供图标；弹层、抽屉、Disclosure、焦点陷阱等可以使用无默认主题的可访问 primitives。
- 不引入 Tailwind 或带有默认圆角、阴影和颜色体系的通用 UI 主题。

### 3. Claude 视觉系统

- 画布使用暖象牙 `#FAF9F6`，不使用纯白作为主背景。
- 主墨色使用近黑 `#141413`，次级文字使用满足 WCAG 2.2 AA 的石墨灰。
- 只保留一个稀缺的 earthy clay 强调色，主操作、当前引用和少量状态使用它。
- 成功、警告和错误使用语义色，但不铺满大面积彩色卡片。
- 默认 `border-radius: 0`，不使用阴影；层级通过硬边、分隔线、留白、下划线和字体权重表达。
- 优先使用 Anthropic Sans、Anthropic Serif 和 JetBrains Mono；没有合法自托管字体资产时，使用同一 token 比例的本地/开放字体回退，不从运行时 CDN 加载。
- UI 和正文以 Anthropic Sans 类无衬线为主；编辑式重点区域可使用 Anthropic Serif 类显示字体；引用编号、revision、页码和诊断元数据使用 mono。
- 所有交互状态必须明确覆盖 default、hover、focus-visible、active、disabled、loading、error、paused、stale、deleted 和 unavailable（适用时）。
- 不用颜色作为唯一状态表达方式；状态还必须有文字、图标、规则线或结构变化。

### 4. 应用布局

桌面端采用三栏研究工作台：

- 左栏：上部会话导航，下部研究范围；文档上传、替换、删除和完整管理在独立抽屉/对话框中完成。
- 中栏：按时间平铺的研究章节流；问题作为章节标题，答案作为编辑式正文，不使用聊天气泡、头像或默认卡片阴影。
- 右栏：研究轨迹和证据检查两个模式，使用轻量 segmented control 切换。

移动端采用：

- 会话导航抽屉；
- 顶部或可折叠的研究范围摘要；
- 中央章节流保持完整阅读宽度；
- 右栏证据检查器改为底部抽屉；
- 研究轨迹可在当前 turn 下展开，不把长日志挤压在首屏。

每个逻辑 turn 包含问题、最新有效 attempt、状态摘要、答案、引用和可折叠 attempt 记录。旧失败 attempt 默认折叠；暂停中的 attempt 保持展开；重写后旧逻辑 turn 从公共时间线隐藏。

### 5. Turn、Attempt 和 Rewrite 语义

逻辑关系采用以下抽象：

```text
Turn = 一个用户问题和它的冻结研究范围
Attempt = 该 Turn 的一次执行过程
Checkpoint = Attempt 在安全边界上的可恢复状态
```

建议的持久事实包括：

- `Turn`：逻辑身份、会话、问题、scope snapshot、replacement 关系、当前 attempt。
- `Attempt`：attempt identity、turn identity、生命周期状态、开始/结束时间、失败、停止原因、checkpoint 引用和公开进度。
- `Checkpoint`：序号、文档 revisions、成功工具输出、validated observations、handles、continuations、Research Ledger、预算、replay 尾部和恢复所需版本信息。

Attempt 的持久状态为 `running`、`paused`、`completed`、`error` 和 `interrupted`。`interrupted` 主要用于 gateway 重启后的恢复；产品界面将它显示为错误状态。`Turn` 不复制 Attempt 的全部状态，而是根据最新有效 attempt 显示当前公共状态。

正常研究结果与执行错误分开：

- `answered`：形成答案，`research_status` 可以是 `complete` 或 `partial`；
- `insufficient_evidence`：研究正常结束但证据不足；
- `clarification_required`：需要用户补充问题；
- `error`：程序、模型、PageIndex 或取消过程发生异常，并携带错误代码和安全原因。

`success`、`partial`、`failed` 和 `unknown` 只用于 Demo 验收报告，不作为产品运行时状态。

状态规则：

- 用户暂停：立即取消当前 LLM/PageIndex 调用；未提交的调用结果直接丢弃，attempt 回退到最近一次已提交 checkpoint，然后进入 `paused`。迟到的 transport 结果不得再次写入该 attempt。
- 用户继续：同一个 turn、同一个 attempt 从 paused 恢复 running，不重复问题或创建新逻辑 turn。
- 任何错误：当前 attempt 进入 `error`，显示错误代码和原因；用户点击重试后，同一个 turn 创建新的 attempt，并先尝试恢复最后有效 checkpoint。
- checkpoint schema 不兼容、缺失、损坏或 revision 不匹配时，不复用部分状态；新 attempt 自动从当前 revision 重新研究。
- gateway 重启：遗留 `running` attempt 标记为 `interrupted`；有有效 checkpoint 时，用户继续可恢复同一个 attempt；checkpoint 无法验证时，重试创建新 attempt 从头研究；不自动继续调用模型或 PageIndex。
- 用户重写当前 paused/interrupted turn：创建新的逻辑 turn，旧 turn 从公共历史和 Agent 上下文排除。
- `paused` 或 `error` 状态允许重写；`running` 必须先暂停；已完成历史 turn 不允许编辑或重写。
- 不物理覆盖私有诊断日志；公共研究日志使用 replacement 关系隐藏旧问题，避免上下文污染。
- 一个工作区同时只允许一个顶层活动 turn；一轮内部多个工具调用仍按 Agent 现有规则串行执行。
- 一个 workspace 可以浏览和切换会话，但活动 turn 仍在原会话中执行；研究期间不能在其他会话提交第二个顶层问题，也不能删除含活动 turn 的会话。

### 6. Checkpoint 边界

- checkpoint 必须写入 Agent 自己的本地 SQLite 持久层，而不是 PageIndex backend 的 session observability 表。
- checkpoint 在成功的工具调用、证据登记、Research Ledger 状态变化和可安全暂停边界提交。
- checkpoint 必须包含恢复下一次模型决策所需的结构化状态；只保存引用而无法重建 observation 上下文不算可恢复。
- checkpoint 可以包含受控的已验证证据摘要和必要正文，以支持离线恢复；必须受文档 revision 约束。
- checkpoint 禁止保存 API key、隐藏推理、完整 provider request/response、无界图片副本和与恢复无关的调试载荷。
- `SessionStore` 继续用于 best-effort 诊断和请求关联，不作为 checkpoint 或公共历史来源。
- checkpoint 需要版本号、schema 校验和不兼容处理；校验失败必须明确降级为全新 attempt，不得静默使用部分状态。
- 终态结果保存成功后可以按保留策略清理临时 checkpoint，但公开回答、引用快照和失败/尝试摘要必须继续可读。
- checkpoint、Attempt/Turn 状态和 Interaction Trace 在同一个 Agent SQLite 事务中提交；事务提交成功后才发送对应 SSE。SSE 发送失败不回滚事实，重连时通过公开状态快照恢复。
- 强制暂停只保留最近一次已提交 checkpoint；当前调用的未提交结果不进入 checkpoint、答案或 Interaction Trace 的业务事实。
- 正式 Interaction Trace 是可查询的 append-only 业务事实，记录用户问题、命令、phase/action/evidence/checkpoint/error 事件、工具调用摘要、证据引用、状态转换、耗时和模型 profile。它不是 Agent 上下文，也不包含隐藏推理、密钥、完整 provider payload、原始文档或无界二进制。
- Interaction Trace 默认随 Agent 会话保留，不按错误类型或是否重写自动裁剪；重写隐藏的旧 Turn 仍保留在私有诊断范围内，直到用户删除会话或执行明确的诊断清理。清理不得影响 PageIndex 文档和其他会话事实。
- 导出只生成用户主动请求的脱敏 JSON 快照，写入 `.local/agent-runs/`，不反向成为运行时事实来源；导出文件可由用户显式清理，不自动上传或复制到正式 workspace。
- SessionStore 继续保存请求关联和 best-effort 底层诊断，不再作为 Interaction Trace 或 checkpoint 的唯一来源。

### 7. Agent gateway 和 API

Agent gateway 是独立于 PageIndex backend 的应用边界，但可以在同一个本地启动脚本中管理。它负责：

- 创建、读取、重命名、删除会话；
- 文档列表、上传、替换、删除和 scope 管理；
- 获取 turn/attempt/history 摘要和完整公开消息；
- 提交问题、暂停、继续、错误重试和当前问题重写；
- 为证据检查器解析 revision-bound citation 并代理证据读取；
- 提供 SSE 研究事件；
- 提供健康状态和前端静态构建产物。

接口必须有稳定的 JSON DTO、统一错误 envelope 和公开错误码。Gateway 不能把 Agent 状态或答案生成移动到 PageIndex backend；它只编排 Application Service 和本地 transport。

核心 HTTP 语义包括：

- 会话/文档/scope 的查询和变更接口；
- 提交 turn 返回 `turnId`、`attemptId` 和当前状态；
- 按 turn/attempt 连接 SSE，事件具有单调序列号和可恢复的 event ID；
- `Last-Event-ID` 断线重连只补发可用事件，无法补发时返回当前公开状态和恢复建议；
- pause/resume/retry/rewrite 命令具有幂等性和明确冲突错误；
- submit、pause、resume、retry、rewrite 都带客户端生成的 `commandId`；相同 commandId 重复提交时返回原命令结果，不重复创建 Turn/Attempt。
- 证据接口始终要求 document revision 和稳定 ref，不接受任意文件路径；
- 前端使用 gateway 的 OpenAPI schema 生成类型化客户端，SSE 使用单独的事件适配器。

HTTP 响应统一包含 `conversationId`、`turnId`、`attemptId`、`status`、`data` 和 `error`；错误至少包含稳定 `code` 和安全 `message`。

SSE 每条事件统一包含 `id`、`event`、`turnId`、`attemptId`、`seq`、`createdAt` 和 `data`。事件至少覆盖 phase、action、evidence、checkpoint、state、answer、complete、paused、error 和 retrying。客户端按 event ID 去重；断线重连先读取当前公开状态，再补发仍可用的事件；无法补发时发送 `replay_unavailable`，不得伪造历史事件。终态事件可以重复发送，客户端必须幂等处理。

最终 `answer` 事件只在答案完成结构校验、引用校验、持久化成功后发送；不发送未经验证的 token 草稿。

### 8. 研究过程和多工具展示

- Agent 可以一次返回多个合法工具调用，但 orchestrator 按返回顺序逐个执行。
- UI 按真实执行顺序显示每个 action/evidence 事件，不表现为并行任务。
- 右栏研究轨迹默认显示当前 attempt 的事件；事件可展开查看序号、时间、阶段、工具名、call ID、脱敏参数摘要、结果状态、错误代码、证据引用和 checkpoint。支持按错误、工具、证据和 attempt 筛选，并可导出脱敏 JSON。
- 单个调用失败不取消同一响应中尚未执行的独立调用；每个调用保留自己的 call ID 和结果。
- sibling call 不能消费同一响应中前一个调用新产生的 handle、continuation 或 observation；这类依赖交给下一次模型决策。
- control/terminal call 与其他工具调用继续互斥。
- 工具内部的 ordered batch 可以一次读取多个 refs，但不等同于工具并发。
- 一个工作区不能同时启动两个顶层问题；研究中仍可浏览历史、切换证据和查看文档。

### 9. 证据检查器和页面预览

- 答案正文引用转换为可访问的脚注按钮，保留 citation ID、文档名、revision、页码/行号、asset ID 和 availability。
- 点击引用后，右栏切换到证据检查模式并聚焦对应 evidence。
- Markdown 显示精确行号及适量上下文，并明确超长、缺失和 stale 状态。
- PDF 显示页码和按需加载的 rendered page；可以查看相关解析文本、blocks 和 assets。
- 提取资产按需加载，限制尺寸和类型，禁止在前端保存不必要的 base64 副本。
- 证据预览失败必须显示 error、retry 和 source locator，不显示空白占位冒充成功。
- preview 所有请求都使用 revision-bound refs；文档替换/删除后不会静默指向新版本。
- 证据检查器支持键盘切换引用、关闭抽屉、返回答案位置和移动端底部面板操作。
- 轮次导航保留现有已验证能力：桌面端在中央章节流旁提供窄的研究节点导航轨，点击轮次后按需加载并定位到稳定 Turn 锚点，当前可见轮次随滚动高亮，并提供跳转到最新；移动端使用顶部入口或底部抽屉。公共导航不显示被 rewrite 隐藏的 Turn，但诊断入口仍可按 ID 跳转。

### 10. 状态管理和 URL

- React Router 保存当前 conversation、turn、attempt、选中 citation 和检查器模式的可恢复地址状态。
- TanStack Query 缓存会话、文档、scope、history 和 evidence 读取，并按变更命令失效相关查询。
- Zustand 保存当前活动 attempt、SSE 事件、检查器模式、选中 citation、抽屉开合和局部 UI 状态。
- SSE 事件按 attempt 存储；刷新时先读取公开状态，再依据 event ID 恢复连接。
- URL 不保存密钥、完整文档内容、隐藏推理或大体积证据数据。
- 浏览器前进/后退只改变阅读位置和检查器选择，不重复提交研究命令；不存在的 conversation/turn/citation 显示明确的 not found、deleted 或 unavailable 状态。

### 11. 可访问性和内容规则

- 目标为 WCAG 2.2 AA；语义 HTML、键盘可操作、focus-visible、合理的 tab 顺序和可读对比度必须覆盖主路径。
- 研究状态使用文字和结构，同时可以使用图标或颜色；颜色不能是唯一信号。
- 所有异步操作都要有可感知的 loading、success、error、paused 和 unavailable 状态。
- 长文、长文件名、长引用和窄视口不得溢出或遮挡前后内容。
- 文案使用简洁、确定、帮助用户做下一步判断的中文；错误应说明等待、重试、检查 revision 或重写中的可行动作。
- 不在界面中显示隐藏推理、完整 provider payload、API key、内部路径或不必要的调试字段。
- 多行问题输入使用 `Shift+Enter` 换行、`Ctrl+Enter` 提交；`Esc` 关闭抽屉或检查器；会话、轮次和 citation 列表支持键盘导航。
- 打开检查器时焦点进入检查器，关闭后恢复到触发引用；异步状态使用 `aria-live` 和文字，不依赖颜色或隐藏快捷键。

### 12. 运行和启动

- 生产式本地运行由一个启动入口管理 PageIndex backend 和 Agent gateway 两个进程。首次安装执行 `uv sync --frozen --dev` 和前端 `npm ci`；日常运行只需一个 workspace launcher。
- Agent gateway 提供 React build；开发环境可以使用 Vite dev server，但验证路径必须使用可复现的 production build。
- 默认只绑定 `127.0.0.1`；不实现远程认证、TLS、多人会话和公网暴露。
- uv、pytest、Ruff、服务日志和临时输出遵守项目 `.local`/`.scratch` 工作区约定，不新增根目录缓存。
- 启动时执行 health/preflight；任一核心服务不可用必须显式失败，不显示固定成功页面。
- launcher 负责两个进程的 health check、端口冲突提示和统一退出；不在每次启动时自动安装依赖或构建前端。缺少 production build 时明确失败并提示构建命令。
- model profile 从本地配置读取并在创建 Turn 时冻结；profile 缺失、密钥缺失、wire API 或 capability 不匹配时，health/preflight 明确失败。运行中不切换 profile，修改配置后重启 gateway。
- gateway 复用现有研究预算和超时配置；新增上传、问题长度、预览响应和 SSE replay 限制必须配置化并为有限值。超过限制返回错误，不静默截断。诊断日志只保存脱敏、限长的请求关联、事件类型、错误代码和耗时。

正式数据布局：

- `workspace/`（或 `PAGEINDEX_WORKSPACE` 指定路径）保存 `workspace.json`、用户 PDF/Markdown、PageIndex indexes、staging 和解析检查点；
- `.local/runtime/agent/agent.db` 保存 Agent 的 conversations、Turn、Attempt、Checkpoint、Interaction Trace、公开消息和 citation snapshot；
- `.local/runtime/sessions.sqlite3` 保存 PageIndex/Agent 请求关联和 best-effort 诊断；
- `.local/agent-runs/` 只保存用户主动导出的脱敏诊断 JSON；
- `.env.local` 保存密钥和本地配置，不写入上述业务数据库。

Demo 使用隔离路径 `.local/runtime/demo` 和 `.local/scratch/agent-demo-inputs`。显式 `-Reset` 只删除这些路径并重新生成 canonical fixtures，不触碰正式 workspace 或 `.env.local`。

### 13. 真实实现边界

必须真实实现：

- React 主路径交互和响应式布局；
- Agent gateway 的会话、文档、scope、turn、attempt、SSE 和证据接口；
- Application Service 与现有 research loop 的真实调用；
- 本地 SQLite 事实和 checkpoint 持久化；
- PageIndex HTTP 的真实文档、搜索和 evidence 读取；
- PDF/Markdown/asset 预览的真实数据链路。
- 已验证的会话、文档、scope、历史窗口、轮次导航和引用可用性行为。

允许只在自动化测试中使用：

- scripted model；
- fake PageIndex transport；
- deterministic SSE fixture；
- 合成 PDF/Markdown 测试材料。

禁止用静态 JSON、固定答案、截图或假成功状态冒充主路径完成。

自动化主路径必须真实运行 React、Agent gateway、SQLite、Turn/Attempt/Checkpoint、SSE 和浏览器交互；可以使用 scripted model 和 deterministic PageIndex transport。PageIndex HTTP 公共契约使用独立的真实 backend/TestClient 集成测试验证；真实模型、Ollama、公网和真实 PDF 只作为受控人工 live smoke，不是日常自动化前置条件。

canonical deterministic fixture 固定为 `.local/scratch/agent-demo-inputs/reporting-deadlines.md` 和 `.local/scratch/agent-demo-inputs/visual-report.pdf`；前者覆盖 Markdown 行号和 follow-up，后者覆盖 PDF 页面、表格和资产预览。fixture 每次由显式 reset 重新生成，不进入正式 workspace。

## Testing Decisions

测试必须关注外部行为和业务契约，不锁定私有 helper、组件内部 DOM 结构或特定 CSS 类名。最高价值 seam 是 Agent gateway 调用 Application Service 的真实主路径；其次是 React API/SSE adapter 与可视化工作区的用户交互。

必须覆盖以下自动化测试：

1. Application Service 能创建、切换、重命名和删除会话。
2. 文档上传、替换、删除和 scope 选择能通过 PageIndex public HTTP seam 完成。
3. 空 scope 拒绝提交，当前 turn 始终使用冻结 scope 和 revision。
4. 多轮 follow-up 只使用允许进入公共上下文的已完成 turn。
5. 一个 response 中多个工具调用按返回顺序串行执行，call ID、预算、no-progress、replay 和错误隔离正确。
6. 一个工具失败不会取消同组尚未执行的独立工具调用。
7. sibling dependency、control exclusivity、terminal exclusivity 和 tool-call limit 保持既有语义。
8. 合法 research turn 完成后只保存经过 evidence 和 citation 校验的答案。
9. 失败后的 checkpoint 能在新 attempt 中恢复文档 revision、observations、handles、ledger 和 replay 状态。
10. checkpoint schema 不兼容或 stale revision 会安全降级为全新 attempt。
11. 用户 pause/resume 使用同一个 attempt；任何 error retry 使用同一 Turn 下的新 attempt；rewrite 创建新 Turn。
12. rewrite 后旧 Turn 不进入 public history 和 Agent 上下文，但私有诊断日志仍可按 ID 查询。
13. pause、resume、retry、rewrite 命令幂等，重复命令不会创建重复 attempt 或重复重写。
14. gateway 的 SSE 事件具有单调序列、attempt 关联和 Last-Event-ID 恢复行为。
15. SSE 连接丢失后，客户端先恢复公开状态，再补发可用事件或显示明确的无法恢复提示。
16. 证据检查器能够按 citation 请求 Markdown 行上下文、PDF 页面和资产，并正确显示 stale/deleted/unavailable。
17. evidence ref 跨 revision 使用时被拒绝，不会静默读取新版本。
18. React 主路径覆盖空 workspace、无 scope、loading、running、paused、completed、interrupted、stale、deleted 和 error。
19. React 主路径覆盖桌面三栏、移动抽屉、右栏模式切换、引用聚焦、重试、继续和重写。
20. 键盘可以完成会话选择、提交问题、暂停/继续、打开/关闭检查器、切换引用和重试。
21. API DTO 与 OpenAPI 生成客户端一致，稳定错误码不会被 UI 转换成模糊成功。
22. 页面预览按需加载且对超大响应有边界，不把无限数据放入前端内存。
23. 已验证的轮次时间线支持点击跳转、当前轮次高亮、跳转到最新、虚拟化历史和 URL 恢复。
24. Interaction Trace 能按 session/turn/attempt 查询、展开和导出脱敏 JSON；重写隐藏 Turn 仍可按 ID 诊断，删除会话或明确清理后不可查询，且不显示隐藏推理或敏感 transport payload。
25. 会话删除只删除 Agent 侧会话事实，不删除 PageIndex 文档；文档替换/删除正确更新 scope 和历史 citation availability；活动 Turn 期间的文档 mutation 被拒绝。
26. 文档上传/替换只有在解析和索引成功后才提交；失败不会留下半成品或改变旧 revision。
27. profile/preflight 错误、上传/预览/问题长度限制和诊断日志脱敏规则通过 contract 测试验证。

可复用的测试先例包括现有 `tests/pageindex_agent` 的 workspace flow、research loop、evidence guard、unified response 和 history 测试，以及现有 backend TestClient/observability 测试。新增前端测试应使用 React Testing Library 或 Playwright，优先验证真实用户路径而不是组件内部实现。

主路径 Demo 验收至少包含：

- 本地启动后打开工作区；
- 上传一份 Markdown 和一份 PDF，创建会话并选择范围；
- 提交问题并看到 SSE 研究阶段；
- 得到一次性验证后的带引用答案；
- 点击引用打开行号上下文或 PDF 页面预览；
- 暂停后继续同一 attempt；
- 模拟 LLM error，点击重试后从 checkpoint 开始新 attempt；
- 暂停后重写问题，公共日志只显示新问题；
- 刷新/断线后恢复 URL、历史和可恢复状态；
- 在桌面和移动 viewport 通过视觉和交互检查。
- 从轮次导航跳转到历史 Turn，刷新后仍定位到该 Turn，并能从 citation 返回答案位置；
- 展开当前 attempt 的 Interaction Trace，查看工具、证据、checkpoint 和错误事件，并导出脱敏诊断 JSON。

验证环境必须默认不需要真实模型、Ollama 或公网；真实模型和真实 PDF 作为受控人工验收，不得成为日常自动化测试的唯一证据。成功、部分成功、失败和未知的结论必须分别报告，不能用静态数据掩盖外部服务不可用。

## Out of Scope

- 不保留 Streamlit 作为新产品的兼容 UI，也不实施渐进式双轨发布。
- 不迁移旧运行时会话或旧 Agent SQLite 数据；schema 不兼容时允许显式重置本地运行数据。
- 不把 Agent state、答案生成、checkpoint 或证据充分性决策移入 PageIndex backend。
- 不实现远程多人、登录、租户、权限、TLS、公网访问或云端部署。
- 不实现 Agent 工具并行执行、线程池、worker queue、GPU 并发或自动 call coalescing。
- 不实现最终答案的 provider token streaming；最终答案仍在完整校验后一次性呈现。
- 不允许编辑已完成历史 turn，不实现任意历史分支和通用对话 fork。
- 不物理覆盖或删除私有诊断日志；公共历史覆盖通过 replacement 关系和过滤实现。
- 不保存隐藏推理、API key、完整 provider payload 或无界原始文档副本。
- 不建设生产级分布式 checkpoint、跨机器恢复、复杂 migration framework 或长期运维监控。
- 不默认替换已有 PageIndex HTTP schema；需要改变公共 backend contract 时必须另立并确认规范。
- 不以静态页面、截图、固定答案或假 SSE 事件冒充真实研究路径。
- 不把 Interaction Trace 当作 Agent 上下文，不保存或展示隐藏推理、API key、完整 provider payload、原始文档副本或无界二进制。

## Further Notes

### 与现有 Agent 和 PageIndex 规格的关系

本规格保留现有 Agent 的 domain、research、model adapter、PageIndex HTTP 和 SQLite 责任边界，并把原有 Streamlit MVP 的展示入口替换为 React + Agent gateway。它补充并细化了现有规格没有覆盖的前端、SSE、evidence preview、Turn/Attempt 和 durable checkpoint 行为；如实施需要改变 PageIndex 的 identity/navigation/evidence 公共契约，必须先暂停并重新确认。

现有 SessionStore 仍是诊断系统：它保存经过脱敏和大小限制的请求关联与 best-effort 事件；它不能被解释为 checkpoint，也不能作为用户可见的研究历史。完整可读的业务过程由 Agent SQLite 中的 Interaction Trace 提供。

### 实施顺序建议

本 spec 是验证契约，不是逐层重构计划。实施时应优先形成可运行的纵向切片：

1. Agent gateway health、静态 React shell、会话/文档/scope 查询。完成证据：一条启动命令可打开 production build，空 workspace、读取列表和 scope 状态可用。
2. 提交 turn、单 active turn、SSE progress 和一次性答案。完成证据：scripted model 主路径产生真实 gateway 请求、顺序事件、持久答案和 citation。
3. Turn/Attempt/checkpoint 持久化与 pause/resume/retry/rewrite。完成证据：强制暂停、重启恢复、错误重试、checkpoint 降级和公共 rewrite 语义通过 deterministic 测试。
4. 证据检查器、Markdown 行上下文、PDF 页面和资产预览。完成证据：citation 点击、revision 状态、预览失败重试和移动端抽屉通过 Playwright。
5. Claude 视觉精修、响应式、键盘无障碍、轮次导航和 Playwright 视觉验收。完成证据：确认的四组 viewport、键盘路径、轮次跳转和截图/交互断言通过。

每个切片都必须能真实启动并完成对应主路径；不得先批量创建空模块再统一接线。达到本 spec 的核心验收后停止扩展，不为远程部署或未来并发预建基础设施。

统一验证入口为 `pwsh -File ./scripts/verify_agent_workspace.ps1`。默认执行 Python 核心测试、gateway contract、SSE reconnect、React typecheck/build 和 Playwright 桌面/移动主路径；使用 `-Reset` 时才重建隔离的 canonical fixture 和 Demo runtime。确定性层任一失败返回非零。真实模型 live smoke 单独运行，不影响日常验证命令。

### 关键风险与处理

- Checkpoint 需要可重建研究上下文，而不仅是复制进度文字；必须在研究状态和工具结果的最高现有 seam 持久化。
- 用户重写要求公共上下文过滤与私有诊断保留同时成立；不得用删除日志来解决上下文污染。
- PDF/asset 预览可能产生大响应；必须按需加载、设定尺寸边界并避免前端无界缓存。
- SSE 事件和 SQLite 终态写入必须有明确顺序：先持久化可恢复/终态事实，再发送不可逆的 complete/answer 事件。
- 真实模型或 PageIndex 不可用时，Demo 必须显示带错误代码的 error；不得返回固定成功答案。验收报告仍需区分 success、partial、failed 和 unknown。
- 研究轨迹必须同时满足可读性和脱敏：用户可见的工具、证据、checkpoint、错误和状态转换要完整保存，底层 provider payload 和隐藏推理不得进入公开轨迹。
- 文档修改与活动 Turn 互斥；替换保留 docId 并生成新 revision，删除保留历史 citation 快照并显示 deleted。

### 完成定义

本规格在以下证据齐备时视为完成：

- React 主路径可在本地单用户环境真实运行；
- Agent gateway、PageIndex backend 和 launcher 的模块边界未被破坏；
- 核心业务测试、gateway contract 测试、SSE reconnect 测试和前端主路径测试通过；
- Playwright 桌面/移动验收确认布局、引用、预览、暂停/继续、重试/重写和错误状态可操作；
- checkpoint、revision、citation 和公共上下文语义通过 deterministic 测试；
- 受控环境中可以重复启动，失败能被定位，未验证能力和替代实现已经明确记录。
- 已验证的轮次跳转、Interaction Trace 展开/导出、正式数据布局和 Demo reset 行为通过自动化或 Playwright 证据确认。
- Interaction Trace 的会话级保留、明确清理和脱敏导出边界通过 contract 测试确认；导出文件不被运行时重新读取。

# PageIndex 本地研究对话 Agent MVP 架构规范

状态：已按 Demo 优先级重写，待实施

标签：`ready-for-agent`

上位规范：`docs/spec/26-8-1-pageindex-local-conversational-agent-roadmap-spec-zh.md`

## 1. 文档定位

本文把总路线规范中的 Deliverable A 转换为一个可实现、可运行、可验证的 Demo 契约。目标是
尽快证明下面这条路线可行：

```text
管理文档和会话
  -> 选择研究范围
  -> 围绕当前问题搜索、导航并读取证据
  -> 生成带可核验引用的回答
  -> 重启后恢复历史并继续研究
```

当前优先级是：

1. 真实跑通用户主路径；
2. 保住 PageIndex、研究编排、持久化、模型和 UI 的模块边界；
3. 保证范围、revision、证据和引用不会产生错误结论；
4. 在本地受控环境中可重复运行；
5. 暂不建设生产环境才需要的可靠性、运维和扩展能力。

本文不改变总路线规范的产品范围。`reference/agent` 与 `examples/react_agent` 只作为行为参考，
正式 Agent 不以它们为运行时依赖，也不导入 PageIndex 的私有 Python 实现。

## 2. Problem Statement

仓库已经具备文档管理、搜索、树导航和证据读取接口，也有可参考的 Agent 行为，但缺少一条
正式、连贯的本地研究路径。用户目前不能在一个界面中完成文档管理、范围选择、连续提问、
证据引用和历史恢复，也无法用 GPT Responses 或 DeepSeek Responses 运行同一套研究逻辑。

MVP 要验证的不是生产级 Agent 平台，而是以下核心假设：PageIndex 提供身份、导航和证据后，
一个模块化的本地 Agent 能否用统一研究流程完成多轮、可引用、可持久化的文档问答。

## 3. Solution

交付一个本地 Streamlit 研究工作区。它通过 Application Service 管理会话、文档和 turn；通过
PageIndex 公开 HTTP API 管理文档并读取当前证据；通过一张同步 LangGraph 执行单个 turn；
通过项目自有 Model Adapter 调用 Responses 或显式选择的 Chat Completions；通过 SQLite 保存
会话、消息、turn 结果和引用快照。

MVP 采用模块化单体。模块边界按长期业务职责划分，但实现只创建当前主路径真正需要的接口，
不为未来能力预建插件系统、通用框架或空层。

## 4. User Stories 与路线追溯

| ID | 用户故事 | 对应路线 | 可观察结果 |
| --- | --- | --- | --- |
| MVP-01 | 作为本地研究者，我要上传、查看、替换和删除 PDF/Markdown，以便维护研究材料 | 6.2 文档与研究范围 | 所有文档命令经 PageIndex HTTP API 完成，界面反映真实结果 |
| MVP-02 | 作为本地研究者，我要创建、切换、重命名和删除会话，以便并行组织不同问题 | 6.2 持久会话 | 会话操作立即生效，重启后仍存在 |
| MVP-03 | 作为本地研究者，我要为每个会话选择文档范围，以免答案混入无关材料 | 6.2 文档与研究范围 | 每个 turn 使用提交时冻结的范围；空范围不退化为全库搜索 |
| MVP-04 | 作为本地研究者，我要继续追问“它”“上一项”等问题，以便保持短期研究连续性 | 6.2 近期上下文 | 最近若干个完整已完成 turn 被送入同一规划流程，不存在 follow-up 专用分支 |
| MVP-05 | 作为本地研究者，我要让 Agent 搜索、导航并读取文本证据，以便获得基于材料的回答 | 6.2 完整证据问答 | 文本主路径真实调用 PageIndex，最终答案只引用本轮实际读取的 evidence |
| MVP-06 | 作为本地研究者，我要在问题依赖图表或图片时让支持视觉的模型查看原图，以便回答视觉问题 | 6.2 完整证据问答 | 视觉 profile 能接收真实页面/资产图片；非视觉 profile 明确返回证据不足 |
| MVP-07 | 作为本地研究者，我要看到页码、行范围或资产定位，以便核验答案 | 6.2 完整证据问答 | 正文引用标记与持久化引用快照一一对应 |
| MVP-08 | 作为本地研究者，我要在失败或中断后重试，以便继续工作 | 6.2 结果与恢复 | 失败和中断与正常回答分开显示；重试创建新 turn，不恢复临时 Graph State |
| MVP-09 | 作为本地研究者，我要在应用重启或 PageIndex 离线时查看历史，以免研究记录丢失 | 6.2 结果与恢复 | 历史消息和引用由 SQLite 加载，不依赖 PageIndex 在线 |
| MVP-10 | 作为本地研究者，我要知道历史引用的来源是否已替换、删除或暂时无法确认，以免误解旧结果 | 4.4、6.4 | 在线时比较当前 revision；离线时标记未知，同时保留回答时快照 |
| MVP-11 | 作为本地研究者，我要使用 GPT 或 DeepSeek，而不改变研究流程，以便选择适合的模型 | 已确认技术选型 | profile 在启动时显式选择，Graph 和 Application 不感知 wire API |
| MVP-12 | 作为本地研究者，我要看到简洁的当前阶段和可理解错误，以便判断应等待、修改问题还是重试 | 6.2 本地研究界面 | UI 只显示安全阶段、公开结果和简短失败说明 |

## 5. Implementation Decisions

### 5.1 技术栈

| 责任 | MVP 选型 | 使用边界 |
| --- | --- | --- |
| 运行时 | Python 3.12 | 与当前仓库一致 |
| turn 编排 | LangGraph | 一张同步 Graph，只执行一个 turn |
| 模型语义边界 | 项目自有 Model Adapter | 统一研究操作和能力门控 |
| 模型传输 | OpenAI Python SDK | Responses 默认，Chat Completions 显式兼容 |
| PageIndex 调用 | 同步 HTTPX | 只调用公开 HTTP API |
| 持久化 | 标准库 SQLite | 会话、turn、消息和引用事实 |
| 数据校验 | Pydantic | 外部输入、模型输出和持久边界 |
| 本地界面 | Streamlit | 单用户研究工作区 |
| 测试 | pytest + scripted model + mock transport | 默认无网络、无 API key |

MVP 不引入 LangChain、ORM、消息队列、后台 worker、Agent HTTP 服务或第二种数据库。

### 5.2 模块边界与依赖方向

逻辑模块保持为：

- `domain`：会话、turn、消息、结果、引用和公开失败等稳定业务类型；
- `application`：会话命令、文档命令、范围管理、上下文选择和提交 turn；
- `research`：LangGraph、研究工具、证据注册、充分性判断和答案校验；
- `infrastructure`：SQLite、PageIndex HTTP 和模型 SDK 的具体实现；
- `ui`：Streamlit 展示和用户输入；
- composition root：读取配置并组装具体实现。

依赖方向固定为：

```text
UI -> Application -> Domain
          |             ^
          v             |
        Ports <- Research
          ^          |
          |          v
       Infrastructure
```

边界规则：

- UI 只调用 Application Service，不直接发 SQL、请求 PageIndex 或调用模型；
- Application 不读取 Graph 内部状态，也不依赖 LangGraph、HTTPX、SQLite 或 SDK 类型；
- Research 实现单个 `TurnRunner`，不拥有会话事务和文档管理权限；
- Infrastructure 不决定研究策略、证据是否充分或最终答案；
- composition root 是唯一同时认识具体实现的地方；
- 只为真实替换边界建立窄接口，不为每个辅助函数创建 Protocol 或转发类。

MVP 保留四个明确接缝：会话仓库、单 turn runner、PageIndex 的两个受限能力视图，以及
Research 内部的模型契约。最高价值的自动化测试接缝是 Application Service 的完整
`submit_turn` 行为。

### 5.3 PageIndex 与文档管理边界

PageIndex 始终是文档 identity、revision、navigation 和 evidence 服务。Agent 不实现第二套
RAG，也不直接操作 PageIndex workspace、索引、缓存或 reranker。

- Application 获得文档管理视图，用公开 `/documents` 能力完成上传、查看、替换和删除；
- Application 还可读取 `/agent/documents` 与 descriptors，用于范围和历史引用状态检查；
- TurnRunner 只获得 search、navigation 和 evidence 的只读视图，不能修改文档；
- 文档删除不会删除会话和历史消息；会话删除不会修改 PageIndex 文档；
- PageIndex 离线时禁止把会话范围误清空，已有历史仍可读取。

每个 turn 在提交时冻结 `scope_doc_ids`。工具执行层把冻结范围注入每次搜索，并拒绝范围外 ref；
空范围直接要求用户选择文档。某个文档在本轮首次接受的 revision 成为 pin，后续出现不同
revision 或 `stale_revision` 时本轮失败并允许整轮重试，不能在同一 turn 静默刷新。

搜索命中、descriptor、tree、node guide、visual summary 和 caption 都只用于导航。只有本轮成功
调用 evidence endpoint、通过范围与 revision 校验并登记为 observation 的内容可以被引用。
工具错误和 search warnings 可以作为安全诊断信息交给模型，但不能登记为 evidence，也不能产生
citation。

### 5.4 单 turn 研究流程

MVP 只维护一张通用 Graph：

```text
规划或澄清
  -> 初始搜索
  -> 判断：调用工具或形成结果
  -> 串行执行工具并登记 observation
  -> 判断是否继续
  -> 校验答案和引用
```

规划同时处理近期上下文消解、查询表达和所需证据方面。不增加 intent、follow-up、领域模式或
第二张 Graph。模型可以一次返回多个工具调用，但当前实现按返回顺序串行执行。

循环只保留 Demo 必需的边界：

- action 数量上限，防止无界工具调用；
- no-progress 上限，防止重复搜索或读取；
- 每次 PageIndex 和模型调用使用有限 timeout；
- 达到研究上限后，只允许再进行一次禁止工具调用的有界收尾。

MVP 不实现严格 wall-clock deadline、finalization reserve、同步调用强制取消或 late-result 状态机。
PageIndex 或模型调用超时直接映射为对应失败，用户可以创建新 turn 重试。

Graph 不启用 checkpointer。一次 turn 的研究状态只存在内存中；进程中断后不从工具节点恢复。

### 5.5 Model Adapter 与 Responses/Chat 取舍

Research 只依赖一个小型内部模型契约，包含三个语义操作：

- `plan_or_clarify`：输出研究计划或澄清问题；
- `decide`：输出工具调用或最终结果；
- `repair_structured_output`：在结构化输出无效时执行一次有界修复。

具体 Model Adapter 和 scripted test model 实现同一契约。OpenAI SDK 只存在于模型 transport 内，
不会把 Responses item、Chat message、SDK response 或 provider 参数带入 Research、Application、
SQLite 或公开 DTO。因此不需要 LangChain adapter，也不引入 LangChain 的 Agent、Memory、Retriever、
VectorStore 或 tracing 体系。

Responses 和 Chat Completions 在请求状态、工具回放和输出结构上存在实质差异，但这些是 transport
内部差异，不形成两套研究流程：

- Responses 是 GPT 与 `deepseek-v4-flash` 的默认 wire API；
- Chat Completions 只由 profile 显式选择，用于兼容支持该接口的模型；
- 启动时固定一个 active profile，一个 turn 内不切换模型或 wire API；
- Responses 失败后不透明重发 Chat Completions；
- Adapter 按 profile allowlist 发送参数，不依赖 provider 静默忽略不支持字段。

每个 turn 创建一个私有 `ModelTurnSession`，由 turn 执行上下文拥有。它维护 Responses output items
或 Chat messages 的必要回放，并向 Graph 暴露上述三个语义操作。provider replay、response ID、
reasoning item 和完整请求/响应不得进入 Graph State、SQLite、事件或日志；turn 结束后全部释放。

随项目提供的最小 profile：

| Profile | Wire API | 视觉能力 | 用途 |
| --- | --- | --- | --- |
| GPT Responses | Responses | `vision=true` | 默认完整 Demo，覆盖文本与视觉证据 |
| DeepSeek V4 Flash | Responses | `vision=false` | 文本研究主力备选 |
| Chat compatibility | Chat Completions | profile 显式声明 | 兼容路径，不自动降级到此路径 |

### 5.6 视觉能力取舍

视觉能力由 active profile 静态声明，与文本研究共用同一 Graph、同一 `decide` 和同一引用规则。

当 `vision=false` 时：

- 工具目录隐藏 `explore_page_window`、`view_pages` 和 `view_assets`；
- 执行层也拒绝模型伪造的视觉工具调用；
- PDF parsed text 仍可作为文本证据；
- visual summary、caption 和表格标题只能帮助导航，不能冒充已查看的视觉证据；
- 问题必须查看图片或图表才能回答时，返回 `insufficient_evidence` 和明确 limitation。

当 `vision=true` 时：

- `explore_page_window` 只发现相邻页面引用，不获取图片；
- `view_pages` 和 `view_assets` 获取真实图片并形成视觉 observation；
- 图片 bytes/base64 只存在于当前 `ModelTurnSession` 的内存附件表；
- Graph State 只保存不透明附件引用，turn 完成后释放附件；
- 图片不得进入 SQLite、进度信息、日志、状态 dump 或持久文件；
- 视觉结论仍必须通过 observation 生成页码或 asset citation。

### 5.7 Turn 契约与近期上下文

Application 传给 TurnRunner 的不可变输入只包含当前 turn 所需的业务事实：turn/conversation identity、
原始问题、冻结文档范围、近期完整 turns、必要的文档描述和研究限制。

TurnRunner 只返回：

- `outcome`：`answered`、`insufficient_evidence` 或 `clarification_required`；
- 对用户展示的正文；
- 本轮接受的结构化 citations；
- limitations 和简短 stop reason；
- 本轮观察到的 document revisions。

`failed` 和 `interrupted` 是 Application 管理的 turn 生命周期状态，不伪装成正常回答。研究过程中的
required/covered/missing aspects、候选池、工具回放和 provider 状态都不属于公共结果。

近期上下文使用最近若干个完整 completed turns，并设置简单字符上限；超出时移除最旧完整 turn，
不截断半轮。MVP 不实现精确 token estimator、长期记忆或语义历史召回。

### 5.8 SQLite 持久事实

SQLite 只保存完成用户工作流必需的事实：

- conversations：标题、当前文档范围和时间；
- turns：问题、范围快照、生命周期状态、outcome、stop reason 和公开失败；
- messages：用户原文、回答正文和结构化 citation snapshots。

使用显式 SQL 和简单初始化建表。MVP 不建设 migration 框架、schema version、WAL 调优、busy timeout
策略或并发写优化；开发期 schema 不兼容时允许重建本地 Demo 数据库。

Application 用短事务创建 user message 与 `running` turn，释放事务后调用外部服务，再用短事务原子
保存 assistant message、citations 和终态。启动时把遗留 `running` 标记为 `interrupted`。重试创建
新 turn 并保留旧记录。

每条 citation 保存回答形成时的文档名、revision 和页码/行范围/asset 等不可变显示快照，因此
PageIndex 离线或文档删除后仍能显示历史。PageIndex 在线时可用当前 DocumentRef 判断来源是 current、
stale 或 deleted；离线时显示 unknown。Graph State、candidate、observation、模型 replay、图片和完整
provider payload 不持久化。

### 5.9 进度、错误和 HTTP 可靠性

UI 只接收少量内存进度阶段，例如 planning、searching、reading、finalizing 和 completed。它们不是
业务事件、持久 trace 或 checkpoint，也不建立 EventSink 子系统。

失败只保留 UI 和重试需要的最小公开信息：`failure_code`、`retryable` 和安全的 `public_message`。
至少区分 PageIndex 不可用、provider 不可用、stale revision、无效模型输出和内部失败。开发者通过
终端查看安全诊断投影，包括异常类型以及可用的 HTTP status、公开 error code 或 request ID。

MVP 不实现持久 `error_id`、轮转日志、完整异常关联系统、分布式 tracing 或错误分析平台。控制台和
UI 都不得输出密钥、Authorization、完整 prompt/response、文档正文、图片/base64 或本地私有路径。

HTTPX client 在应用生命周期内复用，每次请求使用有限 timeout，校验公开 DTO，并把 transport、
HTTP error、无效响应和 stale revision 映射为明确失败。MVP 不自动重试 PageIndex 请求；用户通过
新 turn 或再次执行文档命令重试，避免隐藏重复操作和额外状态机。

### 5.10 Streamlit 工作区

首屏直接是可操作的研究工作区，至少包含：

- 会话创建、切换、重命名和删除；
- 文档上传、查看、替换和删除；
- 当前会话的文档范围选择；
- 消息历史、问题输入、简单进度、回答、引用和失败重试。

删除会话与删除文档分别确认并说明影响。Streamlit session state 只保存当前控件选择，不复制会话、
turn 或消息事实；rerun 后从 Application/SQLite 重新读取。桌面和窄视口都应能完成主路径，但 MVP
不要求复杂视觉系统、动画或像素级跨浏览器适配。

## 6. 真实实现与允许简化

| 能力 | Demo 中的要求 | 可否用替代实现 |
| --- | --- | --- |
| PageIndex 文档管理、搜索和 evidence | 正式运行必须走真实公开 HTTP API | 自动化测试可用 HTTP mock |
| 会话、turn、消息和 citations | 正式运行必须用真实 SQLite | 测试使用临时 SQLite，不用内存仓库冒充持久化 |
| 单 turn 编排 | 正式运行必须用真实 LangGraph | 单元测试可调用较小节点或 scripted model |
| GPT/DeepSeek 模型调用 | 正式运行使用项目 Model Adapter 和真实 provider profile | 默认自动化使用 scripted model；交付前做显式 live smoke |
| Responses/Chat 兼容 | Adapter 必须真实生成并解析各自 wire shape | Chat 路径可先由 capture/fixture 证明，未做 live smoke 时不得宣称真实端到端已验证 |
| 文本与视觉证据 | 完整 Demo 用 GPT Responses profile 真实读取文本和至少一个视觉证据 | DeepSeek profile 只验证文本，不用 caption 冒充视觉 |
| UI | 必须可实际完成主路径 | 自动化不要求覆盖全部 Streamlit 细节，可用人工 smoke 补充 |

脚本模型只能证明编排和契约正确，不能证明真实模型的研究质量。mock transport 只能证明 Agent 的
HTTP 行为，不能证明 PageIndex 真实服务可用。交付结论必须明确这些边界。

## 7. Testing Decisions

测试优先覆盖会使 Demo 结论失真的行为，不追求生产级矩阵或覆盖率数字。

### 7.1 最高测试接缝

以 Application Service 的完整 `submit_turn` 为最高接缝：使用真实临时 SQLite、真实 LangGraph、
scripted model 和 mock PageIndex，从用户问题一直验证到持久化回答和 citations。这个接缝同时证明
模块可组装、事务边界、研究循环和最终提交，不为每层重复同一测试。

### 7.2 必需自动化测试

1. 文本垂直链路：问题、搜索、证据读取、回答、citation 和 SQLite 提交；
2. 证据边界：空/冻结 scope、revision pin、stale failure，以及 candidate/history/warning 不可引用；
3. 模型边界：GPT Responses、DeepSeek Responses、显式 Chat 的请求/响应投影及无透明 fallback；
4. 视觉能力：`vision=false` 隐藏三个视觉工具；`vision=true` 将真实 image block 送入 capture，并且
   图片不进入可序列化状态和持久化；
5. 会话恢复：重启后历史可读、遗留 running 变为 interrupted、retry 创建新 turn；
6. 文档语义：会话删除不删除文档，文档删除不删除历史，PageIndex 离线不清空 scope；
7. 最小 UI smoke：创建会话、选择文档、发送问题、查看引用和重试失败 turn。

不在 MVP 中构建 gold-derived 大型 fixture、全失败分类矩阵、完整 Streamlit AppTest、日志 canary
矩阵、性能测试或所有旧 Agent 测试的复制版。

### 7.3 真实运行验证

自动化通过后，在本地受控数据上完成三条显式 smoke：

1. 真实 PageIndex + GPT Responses：一个 Markdown 文本问题；
2. 真实 PageIndex + GPT Responses：一个需要查看 PDF 页面或 asset 的视觉问题；
3. 真实 PageIndex + DeepSeek Responses：一个只依赖文本证据的问题。

Chat compatibility 若没有合适的真实 endpoint，可标记为“契约通过、live 未验证”，不能扩大结论。
统一验证命令、启动命令、示例输入和 smoke 记录由实施计划定义。

## 8. 验收标准

| ID | 验收条件 | 主要证据 |
| --- | --- | --- |
| AC-01 | Streamlit 中可完成会话、文档和每会话范围管理 | UI smoke，MVP-01/02/03 |
| AC-02 | 连续追问进入同一规划流程并使用近期完整 turns | 文本垂直测试，MVP-04 |
| AC-03 | 文本问题从真实 PageIndex evidence 形成回答和 citation | 自动化垂直测试 + live smoke，MVP-05/07 |
| AC-04 | GPT Responses 能查看真实图片；DeepSeek 非视觉路径不会收到图片 | adapter 测试 + live smoke，MVP-06/11 |
| AC-05 | candidate、导航摘要、历史引用、warning 和工具错误不能支持当前答案 | 证据边界测试，MVP-05/07 |
| AC-06 | 冻结 scope 和 revision pin 阻止范围外及新旧 revision 混用 | scope/revision 测试，MVP-03 |
| AC-07 | 重启后历史恢复，遗留运行 turn 中断，重试创建新 turn | SQLite 集成测试，MVP-08/09 |
| AC-08 | PageIndex 离线时历史仍可读；删除/替换不破坏引用快照 | 文档语义测试，MVP-09/10 |
| AC-09 | Application、Research、Infrastructure 和 UI 只通过确认的窄边界协作 | import/组装检查 + 垂直测试 |
| AC-10 | UI、SQLite、状态和终端不包含 hidden reasoning、密钥、图片或完整 provider payload | 聚焦安全断言 |
| AC-11 | 研究循环有 action/no-progress 边界，外部调用有 timeout，不会无界运行 | Graph limit tests |
| AC-12 | fresh checkout 可按文档启动 backend 与 Agent，并重复完成 smoke | 启动记录和统一验证结果 |

每个验收项最终标记为：

- `passed`：真实主路径和所需自动化证据都通过；
- `partial`：核心路径通过，但某个明确声明的 live provider、视觉或 UI 证据未完成；
- `failed`：实际结果与验收条件不符；
- `unknown`：尚未运行，或外部条件不足以形成结论。

不能用 scripted model、固定成功输出或 mock PageIndex 把尚未真实运行的能力标记为 `passed`。

## 9. Out of Scope

当前 MVP 明确不包含：

- 长期记忆、MemoryCard、历史 Embedding、memory reranker 或 rolling summary；
- 研究工作区对象、用户笔记、证据收藏、比较矩阵、报告保存或导出；
- 第二种领域模式、follow-up 分支、Context Planner 或第二张业务 Graph；
- LangGraph checkpoint、节点恢复、事件重放或工具级断点续跑；
- LangChain adapter、第二套模型框架或 provider 自动 failover；
- 严格全局 deadline、同步调用强制取消、后台执行或并行工具调用；
- migration 框架、数据库并发调优、生产备份与恢复；
- 自动 HTTP 重试、断路器、速率限制和容灾；
- 轮转文件日志、持久 error correlation、完整 trace、监控和告警；
- Agent HTTP API、多用户、认证、权限、公网部署或横向扩展；
- 全量语义评测、性能压测、全浏览器 UI 回归和生产级可访问性认证。

## 10. Further Notes

- 当前实施计划包含若干已移出 MVP 的生产级工作，不能直接作为重写后 spec 的执行基线；下一步应
  按本规范重新收敛为纵向切片计划。
- 若实施发现必须修改 PageIndex 公开 API、改变默认模型能力、删除路线图验收项、用替代实现取代
  正式运行路径，或改变模块所有权，必须先更新并重新确认规范。
- 局部文件组织、函数命名和内部 DTO 可以在实施计划中调整，只要不改变本文的用户行为、依赖方向、
  真实/替代边界和验收条件。
- 达到 AC-01 至 AC-12 所需证据后停止扩展，将生产可靠性和长期研究能力留给后续交付。

# PageIndex 后端与本地研究 Agent

当前版本：`v0.2.0`，本地研究 Agent MVP。

这是一个面向本地文档研究的轻量项目，由 PageIndex 后端和正式的本地研究 Agent
组成。后端负责文档身份、索引树、检索和证据读取；Agent 负责研究任务状态、检索
策略、视觉证据判断和最终回答。

## 项目定位

| 组件 | 位置 | 负责内容 |
| --- | --- | --- |
| PageIndex 后端 | `index_tree/` | 文档管理、解析、检索、目录树导航、文本/页面/资产证据 |
| 本地研究 Agent | `pageindex_agent/` | 会话、研究轮次、工具调用、证据充分性、重试、引用和最终回答 |
| Agent 环境入口 | `pageindex_environment/` | 统一加载配置并启动后端或独立工作区网关 |

后端不保存 Agent 任务状态，也不生成最终答案。它通过带版本的引用保证文档更新后
的身份一致性；是否继续检索、是否读取页面或图片、是否调用 VLM，以及如何组织答案，
都由调用方决定。

## v0.2.0 当前能力

- React 19 + Vite 研究工作台通过同源 Agent 网关管理文档、会话、研究轮次和引用。
- 文档库支持 PDF 与 Markdown 上传、单份删除和批量删除，上传或删除期间会立即显示进度。
- 前端可在 DeepSeek V4 Flash/Pro、GPT 5.6 Luna/Sol/Terra，以及 OpenCode Go
  端点的 DeepSeek V4 Flash / GPT 5.6 Luna 之间选择；模型在下一轮开始时锁定。
- 研究过程通过 SSE 显示带目的、工具和文档/页码定位的公开进度，右侧研究轨迹与当前轮次同步刷新。
- 引用检查器按 `document_revision` 校验来源；PDF 引用直接内嵌原始文件并跳转到引用页。
- 会话与研究记录保存在 SQLite；新轮次使用完整公开对话历史和持久化的实体指代解析结果。
- 后端继续作为独立的文档身份、导航与证据服务，不保存 Agent 任务状态，也不生成最终答案。

## 主要能力

### 后端

- 上传、替换、删除和列举 PDF、Markdown 文档；
- 使用 BM25、语义或融合模式检索文档与节点；
- 读取根节点、单跳节点向导或受 token 预算限制的完整目录树；
- 将节点解析为页码、Markdown 行范围或提取资产引用；
- 读取解析后的 PDF 页面、Markdown 原文、提取资产和渲染页面；
- 使用 `document_revision` 检测文档更新后的过期引用；
- 在同一工作区内以事务方式发布文档、附属文件和搜索索引。

### 本地研究 Agent

- 通过公开 HTTP 接口使用后端，不导入后端内部实现；
- 使用 SQLite 保存会话、turn、回答、研究过程和引用；
- 通过 LangGraph 执行每轮研究，并在工作台中实时展示当前动作与完整公开研究轨迹；
- 支持 Responses API、严格结构化输出、工具调用、多模型配置和 GPT 视觉研究；
- 对模型请求执行有限次数重试，并为失败或中断的研究提供重试入口；
- 支持文档范围选择、文本问题、页面问题、框架图和其他视觉证据问题；
- 保留完整公开对话历史，对含糊指代先做结构化语境解析，并复用稳定提示词前缀的缓存。

## 核心流程图

### 后端文档处理与检索

新增或替换文档共用同一条“解析 -> 规范化 -> 建索引 -> 事务发布”路径；删除文档时
构造删除 delta，复用同一事务发布机制移除文档与派生索引。稳定 HTTP 检索端点固定执行
BM25 与 semantic 双通道召回、RRF 融合和语义重排，不接受模式选择。

```mermaid
flowchart TD
    A[输入文档<br/>PDF 或 Markdown 上传] --> B[校验扩展名与 mode<br/>分配稳定 doc_id]
    B --> C{文档类型}
    C -->|PDF| D[PDF 解析<br/>MinerU 或原生 pdfium<br/>可选 LLM 摘要与视觉索引]
    C -->|Markdown| E[Markdown 解析<br/>标题树与可选 LLM 摘要]
    D --> F[规范化 ParsedDocument<br/>生成 search sidecar 与 document_revision]
    E --> F
    F --> G[写入 staging<br/>source、document.json、assets]
    G --> H[校验当前工作区 sidecars]
    H --> I[事务准备派生索引]
    I --> J[构建 BM25 词法索引]
    I --> K[构建 dense embeddings 与 FAISS<br/>无 embedding provider 时禁用]
    J --> L[校验 staged 索引<br/>注册索引槽]
    K --> L
    L --> M[StagingArea.publish 原子发布<br/>文档、附件与索引一致生效]
    M --> N[POST /agent/search]
    N --> O[校验 active document revisions]
    O --> P[BM25 词项候选]
    O --> Q[Embedding 与 FAISS 语义候选]
    P --> R[RRF 融合文档与节点候选]
    Q --> R
    R --> S[语义 Reranker 重排]
    S --> T[投影 document_hits 与 node_hits<br/>再次校验 document_revision]
    T --> U[返回带版本身份与排名的候选]
```

### Agent 研究流程

下图对应一轮正式函数调用研究：外层冻结文档范围并持久化 Attempt，内层由模型反复
选择研究、控制或终态工具，直到澄清、提交答案或达到预算边界。每个关键边界都会提交
checkpoint 并同步公开 SSE 进度；暂停或可恢复错误会创建后继 Attempt，从 checkpoint
继续，但要求文档版本指纹仍然一致。

```mermaid
flowchart TD
    U[在会话中选择文档范围并提交问题] --> V{会话是否已有非空 scope}
    V -->|否| W[返回 scope_required]
    V -->|是| X[创建 Turn 与首个 Attempt<br/>冻结 scope_doc_ids]
    X --> Y[读取公开历史与当前 DocumentRef<br/>估算模型上下文容量]
    Y --> Z[构造 ResearchContext<br/>固定 document_revision 与历史 message IDs]
    Z --> AA[配置模型会话与工具目录<br/>研究工具 + Ledger 控制 + 终态工具]
    AA --> AB{模型返回下一步}
    AB -->|模型失败或无合法函数调用| AC[模型重试或协议修复]
    AC --> AB
    AB -->|预算耗尽、无进展或上下文限制| AD[进入 finalization<br/>只允许 Ledger 与视觉发现工具]
    AD --> AB
    AB -->|search 或 continue_result| AE[调用 POST /agent/search<br/>或展开既有结果集]
    AE --> AF[登记 handles、observations 与 continuations<br/>按 evidence_task_id 建立链接]
    AF --> AB
    AB -->|inspect 或 locate_page| AG[读取候选描述或页面定位]
    AG --> AF
    AB -->|read_text、view_page 或 view_asset| AH[读取行、页、资产或渲染页面<br/>生成可引用 observation]
    AH --> AF
    AB -->|manage_research_ledger| AI[创建或更新 Research Ledger<br/>维护响应要求与证据任务]
    AI --> AB
    AB -->|record_visual_findings| AJ[把已展示视觉源记录为视觉发现]
    AJ --> AB
    AB -->|request_clarification| AK[返回澄清问题<br/>outcome 为 clarification_required]
    AB -->|submit_answer| AL{终态校验}
    AL -->|Ledger 未关闭或引用非法| AM[结构化拒绝并返回修正提示<br/>最多 3 次]
    AM --> AB
    AL -->|通过| AN[生成 answer_blocks 与引用<br/>outcome 为 answered 或 insufficient_evidence]
```

## 快速开始

### 运行要求

- Windows 或 Linux；
- Python 3.12；
- [uv](https://docs.astral.sh/uv/)；
- Node.js 与 npm（首次构建 React 工作区）；
- 使用语义检索时，需要可用的 embedding 提供方；
- 使用本地 reranker 或 MinerU 时，需要对应模型和运行环境。

代码默认 PDF 解析器为 `auto`（优先 MinerU，失败回退原生）；仓库
`config/backend.toml` 当前配置为 `mineru`。需要无 MinerU 环境时，可将
`pdf_parser` 改为 `native`。默认语义检索路径使用本机 Ollama 的
`qwen3-embedding:0.6b`，地址为 `http://127.0.0.1:11434`。

### 安装依赖

在仓库根目录执行：

```powershell
uv sync --frozen --dev
```

需要语义检索时，准备 embedding 模型：

```powershell
ollama pull qwen3-embedding:0.6b
```

### 准备本地环境

复制环境模板并填写本机值：

```powershell
Copy-Item .env.local.example .env.local
```

`.env.local` 只保存 API Key、本机工作区、服务地址和硬件差异，不要提交到 Git。
稳定的后端/RAG 行为配置写在 `config/backend.toml`；正式 Agent 的模型配置、
运行上限、SQLite 路径和 PageIndex 地址写在 `config/agent.toml`。

常用凭据变量为：

```text
OPENAI_API_KEY=
DEEPSEEK_API_KEY=
HF_TOKEN=
```

真实值只填写到本地 `.env.local`。在 `config/agent.toml` 的 `active_profile` 中选择
网关启动时的默认模型。模型配置的 `credential_env` 决定读取哪个环境变量。

| 配置 ID | 前端名称 | 凭据 | 视觉 |
| --- | --- | --- | --- |
| `gpt-responses` | GPT 5.6 Luna | `OPENAI_API_KEY` | 支持 |
| `gpt-5.6-sol` | GPT 5.6 Sol | `OPENAI_API_KEY` | 支持 |
| `gpt-5.6-terra` | GPT 5.6 Terra | `OPENAI_API_KEY` | 支持 |
| `deepseek-v4-flash` | DeepSeek V4 Flash | `DEEPSEEK_API_KEY` | 仅文本 |
| `deepseek-v4-pro` | DeepSeek V4 Pro | `DEEPSEEK_API_KEY` | 仅文本 |
| `opencode-deepseek-v4-flash` | DeepSeek V4 Flash（OpenCode Go） | `DEEPSEEK_API_KEY` | 仅文本 |
| `opencode-gpt-5.6-luna` | GPT 5.6 Luna（OpenCode Go） | `DEEPSEEK_API_KEY` | 支持 |

`deepseek-v4-pro` 是预留的 Responses 模型配置；在 DeepSeek 官方端点支持该模型的
Responses 协议前，不要将它用于实际研究轮次。前端只允许选择已配置对应凭据的
模型配置。

对于明确支持环境覆盖的字段，优先级为：代码默认值 < 对应 TOML < 选定 dotenv 文件 <
进程环境变量 < 显式参数。Agent 的稳定运行限制和模型配置行为以 TOML 为准；
dotenv 只提供凭据、`PAGEINDEX_API_BASE_URL` 等支持的本机覆盖。
完整规则见[运行环境](docs/backend-environment.md)。

## 启动完整系统

### 一键启动完整工作区

执行下面的脚本即可构建 React 前端，并启动 PageIndex 后端与新的 Agent 网关：

```powershell
pwsh -File .\scripts\start_agent_workspace.ps1
```

默认访问新的 React 工作区：`http://127.0.0.1:8501/`。PageIndex 后端
监听 `http://127.0.0.1:8000`，由 Agent 网关使用。

前端源码更新后，脚本会自动重新构建；若已经完成构建且需要跳过构建，可以执行：

```powershell
pwsh -File .\scripts\start_agent_workspace.ps1 -SkipBuild
```

PageIndex 后端也可以单独启动，默认监听 `http://127.0.0.1:8000`：

- OpenAPI：`http://127.0.0.1:8000/openapi.json`
- Swagger UI：`http://127.0.0.1:8000/docs`

后端启动脚本会先检查 `.env.local` 配置的本机 Ollama。若 Ollama 尚未运行，
脚本会在后台启动 `ollama serve` 并等待健康检查通过；已经运行的实例会直接复用。
远程 Ollama 地址不会尝试启动本机进程。若需要禁用自动启动，可执行：

```powershell
pwsh -File .\scripts\start_pageindex_backend.ps1 -NoAutoStartOllama
```

本次自动启动的 Ollama 日志写入 `.local/runtime/ollama/serve.log`，Ollama 默认不会
随着后端退出而关闭。

构建产物写入 `.local/artifacts/agent-workspace/`，依赖缓存写入 `.local/runtime/npm-cache/`。
两个启动脚本都会在启动前清理对应端口的监听进程并等待端口释放；工作区启动器会分别处理
后端和 Agent 网关端口，然后检查健康端点，并把日志写入 `.local/runtime/workspace/`。
该命令会持续运行；按 `Ctrl+C` 时启动器会停止 Agent 网关和本次启动的后端。

### 使用网页研究

1. 打开 `http://127.0.0.1:8501/`，创建或选择会话。
2. 在左侧“文档与来源”上传 PDF 或 Markdown，再从顶部“选择研究范围”加入当前会话。
3. 从顶部模型菜单选择下一轮使用的模型，并根据眼睛图标确认它是否支持视觉研究。
4. 输入问题并提交，中间区显示当前研究动作，右侧研究轨迹显示按序号排列的公开过程。
5. 点击回答引用，在右侧检查来源。PDF 会内嵌原始文件并跳转到引用页，Markdown 显示对应行范围。
6. 长时间任务可以停止，停止后显示“继续”；可恢复错误显示“从断点处恢复”。两种操作都在同一问题轮次下创建新的 Attempt，并从最近 checkpoint 继续。无法恢复的错误只保留安全错误说明和“重写”入口。

桌面端可拖动右侧检查器左边界改变宽度，键盘聚焦该分隔线后也可使用方向键、
`Home` 和 `End`。宽度保存在当前浏览器的本地存储中；移动端使用独立侧栏，不提供拖拽。

### 文档与轮次状态

- 上传一次接受一份 `.pdf`、`.md` 或 `.markdown` 文件，解析完成前会显示文件名和“正在上传”。
- 单份删除和批量删除都需要确认。删除进行时，标题和各文档行会立即显示进度；失败时保留批量选择以便重试。
- 每轮开始时冻结文档范围和文档版本。只有运行中的轮次会冻结范围和文档；停止后可继续、重写、删除会话或修改范围及文档。
- 工作区同一时刻只执行一个研究轮次。模型选择不会改变正在执行的轮次，而是在下一轮开始时重建 Agent 并生效。
- 前端中的待生效模型只存在于当前网关进程，不会改写 `config/agent.toml`；重启后重新使用 `active_profile`。

### 会话与公开研究轨迹

新轮次会读取当前会话的完整公开问答历史、已持久化的实体指代解析以及本轮冻结的文档范围。
上一轮的内部工具过程不会重放给模型。当指代仍不能唯一解析时，Agent 会先请求澄清，而不是自行选择实体。
完整公开历史超出当前模型的上下文容量时，该轮会明确返回 `context_capacity_exhausted`，不会静默丢弃早期轮次。

研究轨迹合并 SSE 实时事件与持久化快照，并在轮次未结束时定期补拉，因此它与中间区的动作进度来自同一事件序列。
它只显示研究目的、工具、位置、证据计数和错误等公开摘要，不暴露模型内部思维链。“导出”将当前轮次的脱敏事件写入
`.local/agent-runs/trace-<turn_id>.json`。

每次继续都会保留原 Attempt 的事件并切换到新的 Attempt SSE 流；旧 Attempt 在停止事务提交后失去写入资格，迟到的模型或工具结果不会出现在公开轨迹。开发时可在 `.local/runtime/logs/agent.log` 查看脱敏 traceback；该日志不会作为 API、SSE 或 Trace 的内容返回。

现有本地工作区和 Agent 数据库可以复用，避免在不需要时重复解析文档：

- `PAGEINDEX_WORKSPACE` 指向后端的文档、附属文件和索引目录；
- `.local/runtime/agent/agent.db` 保存 Agent 会话和研究记录；
- `.local/runtime/sessions.sqlite3` 保存后端的 HTTP 请求时间线和内部调试事件；
- `.local/scratch/` 保存可重复生成的演示输入和界面截图。

上面两个 SQLite 文件都是相对于项目根目录（从项目根目录启动时）的本地运行状态，
彼此独立：`agent.db` 保存对话、研究轮次、消息、进度、结果和引用；
`sessions.sqlite3` 保存后端收到的请求、返回的响应、耗时、错误和解析器 LLM
调用详情，用于定位一次请求中发生了什么。后端调试库按原始内容保存，不做脱敏，
可能包含用户问题、文档内容、提示词、token 或其他凭据；不应提交 Git，也不应通过公网
暴露。需要调整后端调试库位置时，设置 `PAGEINDEX_SESSION_DB`；需要查询它时，
设置 `PAGEINDEX_DEBUG_SESSIONS=true` 后使用 `/debug/sessions` 接口。除非需要重置状态，
不要删除上述本地数据。

## 配置与环境隔离

项目将配置按生命周期分为三层：

- `config/backend.toml`：可复现的解析、检索、重排和索引行为；
- `config/agent.toml`：模型配置、Responses 协议、运行上限、重试和 Agent 数据库；
- `.env.local`：密钥、服务地址、工作区路径和硬件差异。

启动脚本默认读取 `.env.local`，也可以显式指定环境文件：

```powershell
pwsh -File .\scripts\start_pageindex_backend.ps1 -EnvFile .env.local
pwsh -File .\scripts\start_agent_workspace.ps1 -EnvFile .env.local
```

`PAGEINDEX_ENV_FILE` 只由启动入口或进程环境提供，不能写入 dotenv 文件；指定的文件
不存在时直接失败，不会静默回退到其他环境文件。

## 验证

运行不含浏览器的统一工作区检查：

```powershell
pwsh -File .\scripts\verify_agent_workspace.ps1 -Reset -SkipBrowser
```

`-Reset` 只会重建 `.local/runtime/demo/` 和 `.local/scratch/agent-demo-inputs/` 下的可重生成验证数据，
不会删除正式工作区或 Agent 会话库。如需运行 Playwright 浏览器验证，先安装 Chromium：

```powershell
$env:PLAYWRIGHT_BROWSERS_PATH = ".local/runtime/playwright-browsers"
uv run --frozen --no-sync playwright install chromium
pwsh -File .\scripts\verify_agent_workspace.ps1 -Reset
```

统一验证会将每个阶段的命令、输出和退出码写入 `.local/runtime/verification/<timestamp>/`。需要验证已配置的正式模型能完成“取得证据、停止、新会话恢复、提交答案”路径时，显式提供文档与 profile：

```powershell
pwsh -File .\scripts\verify_agent_workspace.ps1 -SkipBrowser -LiveRecovery -Document reference/P06_Structural_Deep_Clustering_Network.pdf -Profile deepseek-v4-flash
```

该可选阶段不会记录密钥、完整模型载荷或隐藏推理；上游服务不可用时会保留 smoke 记录并以非零状态报告未知结果。

准备可重复的演示输入：

```powershell
uv run --frozen --no-sync python .\scripts\prepare_agent_demo_data.py
```

需要进行真实模型验证时，先启动后端、Ollama 或对应远端模型，并在 `.env.local`
中配置凭据。默认测试不访问真实模型提供方；真实 GPT 文本、GPT 视觉和 DeepSeek
验证应单独记录模型、端点和结果。

## HTTP 接口

文档管理端点：

```text
POST   /documents
PUT    /documents/{doc_id}
DELETE /documents/{doc_id}
GET    /documents
```

Agent 证据端点：

```text
POST /agent/search
GET  /agent/documents
GET  /agent/documents/{doc_id}/source
POST /agent/documents/descriptors
POST /agent/nodes/descriptors
POST /agent/tree/roots
POST /agent/tree/node-guide
POST /agent/tree
POST /agent/evidence/refs
POST /agent/evidence/lines
POST /agent/evidence/pages
POST /agent/evidence/assets
POST /agent/evidence/rendered-pages
```

典型调用流程：

```text
检索文档和节点身份
  -> 读取节点描述
  -> 按需导航目录树
  -> 将 NodeRef 解析为证据引用
  -> 读取原始文本、页面或资产
  -> 由调用方判断证据是否充分并生成答案
```

请求与响应结构、分页、批量部分成功、错误码和文档版本规则见
[HTTP 接口文档](docs/backend-api.md)。

## 客户端与 Python 接口

标准库 HTTP 客户端示例：

```powershell
uv run python .\examples\backend_agent_client.py `
  C:\path\to\document.pdf `
  "RAVEN-731 rollback approval" `
  "Who must approve an emergency production rollback?"
```

Python 嵌入式接口：

```python
from index_tree import (
    BackendSettings,
    DocumentRef,
    NodeRef,
    Runtime,
    SearchRequest,
    create_app,
)
```

`Runtime` 管理一个工作区及其共享资源。跨进程或跨语言调用时，优先使用 HTTP 接口；
嵌入同一 Python 进程时，可以使用公开的类型和服务。

## 兼容入口与项目文档

旧后端兼容启动命令仍然保留：

```powershell
uv run --frozen uvicorn index_tree.api.app:create_app --factory --host 127.0.0.1 --port 8000
```

也可以使用项目命令：

```powershell
uv run --frozen pageindex-api
```

`PAGEINDEX_AGENT_CONFIG` 可以选择另一份 Agent TOML；除这个启动选择项外，旧的
`PAGEINDEX_AGENT_*` 行为覆盖项不属于新 Agent 配置入口。新流程请使用
`config/agent.toml` 的模型配置和 `.env.local`。兼容规则与迁移说明见：

- [HTTP 接口](docs/backend-api.md)
- [运行环境](docs/backend-environment.md)
- [安全策略](SECURITY.md)
- [第三方声明](THIRD_PARTY_NOTICES.md)
- [MIT 许可证](LICENSE)

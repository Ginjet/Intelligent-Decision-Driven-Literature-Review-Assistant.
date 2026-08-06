# PageIndex Backend + Local Research Agent

当前版本：`v0.2.0`，本地研究 Agent MVP。

这是一个面向本地文档研究的轻量项目，由 PageIndex Backend 和正式的本地研究 Agent
组成。Backend 负责文档身份、索引树、检索和证据读取；Agent 负责研究任务状态、检索
策略、视觉证据判断和最终回答。

## 项目定位

| 组件 | 位置 | 负责内容 |
| --- | --- | --- |
| PageIndex Backend | `index_tree/` | 文档管理、解析、检索、目录树导航、文本/页面/资产证据 |
| Local Research Agent | `pageindex_agent/` | 会话、研究轮次、工具调用、证据充分性、重试、引用和最终回答 |
| Agent 环境入口 | `pageindex_environment/` | 统一加载配置并启动 Backend 或独立 workspace gateway |

Backend 不保存 Agent 任务状态，也不生成最终答案。它通过带版本的引用保证文档更新后
的身份一致性；是否继续检索、是否读取页面或图片、是否调用 VLM，以及如何组织答案，
都由调用方决定。

## v0.2.0 改进摘要

- 增加正式的本地研究 Agent 工作区，支持持久化会话、研究轮次、回答和引用。
- 打通基于 Responses API 的 GPT 与 DeepSeek 模型 Profile，并保留显式 Chat 兼容模式。
- 增加文本证据、页面渲染和视觉证据的协同检索，支持框架图等页面内容的定位与引用。
- 增加有限次数重试、研究进度时间线、失败任务重试，以及可折叠的过程记录和引用区域。
- 将长会话历史改为按轮次虚拟渲染，完整预加载文本并支持时间线即时跳转；桌面端显示右侧节点，移动端显示顶部横向节点栏。
- 完成 Backend、RAG、Agent 的环境配置隔离，统一本地运行状态和测试工作区的位置。
- 修复 Streamlit 重载场景下的 SQLite 线程访问问题，改善本地 Agent 的稳定性和可读性。
- 优化研究工作区界面，并提供仅捕获 Agent 页面、支持本机 Chrome CDP 的 UI 截图工具。
- 新增 React 19 + Vite 研究工作台、同源 Agent gateway、SSE 进度流和 revision-bound 证据检查器；旧 Streamlit 入口仅保留给兼容测试。
- 移除已被正式 Agent 替代的旧 `examples/react_agent` 示例及其专用测试。

## 主要能力

### Backend

- 上传、替换、删除和列举 PDF、Markdown 文档；
- 使用 BM25、Semantic 或 Fusion 模式检索文档与节点；
- 读取根节点、单跳 Node Guide 或受 token 预算限制的完整目录树；
- 将节点解析为页码、Markdown 行范围或提取资产引用；
- 读取解析后的 PDF 页面、Markdown 原文、提取资产和渲染页面；
- 使用 `document_revision` 检测文档更新后的过期引用；
- 在同一 workspace 内以事务方式发布文档、sidecar 和搜索索引。

### Local Research Agent

- 通过公开 HTTP API 使用 Backend，不导入 Backend 内部实现；
- 使用 SQLite 保存会话、turn、回答、研究过程和引用；
- 通过同步 LangGraph 执行每轮研究，并展示可折叠的过程时间线；
- 支持 Responses API、结构化输出、工具调用和 GPT 视觉 Profile；
- 对模型请求执行有限次数重试，并为失败研究提供一次新的重试入口；
- 支持文档范围选择、文本问题、页面问题、框架图和其他视觉证据问题。

## 快速开始

### 运行要求

- Windows 或 Linux；
- Python 3.12；
- [uv](https://docs.astral.sh/uv/)；
- Node.js 与 npm（首次构建 React workspace）；
- 使用 Semantic 检索时，需要可用的 embedding provider；
- 使用本地 reranker 或 MinerU 时，需要对应模型和运行环境。

默认 PDF parser 为 `native`，不要求 MinerU。默认 Semantic 路径使用本机 Ollama 的
`qwen3-embedding:0.6b`，地址为 `http://127.0.0.1:11434`。

### 安装依赖

在仓库根目录执行：

```powershell
uv sync --frozen --dev
```

需要 Semantic 检索时，准备 embedding 模型：

```powershell
ollama pull qwen3-embedding:0.6b
```

### 准备本地环境

复制环境模板并填写本机值：

```powershell
Copy-Item .env.local.example .env.local
```

`.env.local` 只保存 API key、本机 workspace、服务地址和硬件差异，不要提交到 Git。
稳定的 Backend/RAG 行为配置写在 `config/backend.toml`；正式 Agent 的模型 Profile、
运行上限、SQLite 路径和 PageIndex 地址写在 `config/agent.toml`。

常用凭据变量为：

```text
OPENAI_API_KEY=
DEEPSEEK_API_KEY=
HF_TOKEN=
```

真实值只填写到本地 `.env.local`。在 `config/agent.toml` 的 `active_profile` 中选择
`gpt-responses` 或 `deepseek-v4-flash`。Profile 的 `credential_env` 决定读取哪个环境变量。

配置优先级为：代码默认值 < 对应 TOML < 选定 dotenv 文件 < 进程环境变量 < 显式参数。
完整规则见[运行环境](docs/backend-environment.md)。

## 启动完整系统

### 1. 启动 PageIndex Backend

在第一个终端执行：

```powershell
pwsh -File .\scripts\start_pageindex_backend.ps1
```

默认监听 `http://127.0.0.1:8000`。启动后可访问：

- OpenAPI：`http://127.0.0.1:8000/openapi.json`
- Swagger UI：`http://127.0.0.1:8000/docs`

Backend 启动脚本会先检查 `.env.local` 配置的本机 Ollama。若 Ollama 尚未运行，
脚本会在后台启动 `ollama serve` 并等待健康检查通过；已经运行的实例会直接复用。
远程 Ollama 地址不会尝试启动本机进程。若需要禁用自动启动，可执行：

```powershell
pwsh -File .\scripts\start_pageindex_backend.ps1 -NoAutoStartOllama
```

本次自动启动的 Ollama 日志写入 `.local/runtime/ollama/serve.log`，Ollama 默认不会
随着 Backend 退出而关闭。

### 2. 构建 React workspace

在首次启动或前端源码更新后执行：

```powershell
pwsh -File .\scripts\build_agent_workspace.ps1
```

构建产物写入 `.local/artifacts/agent-workspace/`，依赖缓存写入 `.local/runtime/npm-cache/`。

### 3. 启动 Local Research Agent workspace

在第二个终端执行：

```powershell
pwsh -File .\scripts\start_agent_workspace.ps1
```

然后打开 `http://127.0.0.1:8501`。

workspace launcher 会统一启动 PageIndex backend 和 Agent gateway，检查端口和两个 health
端点，并把日志写入 `.local/runtime/workspace/`。缺少 production build 时会明确失败，
不会显示固定成功页面。旧的 `start_pageindex_agent.ps1` 仅用于兼容 Streamlit 测试路径。

### 4. 使用网页研究

1. 在左侧文档库上传 PDF 或 Markdown，或选择已有文档。
2. 设置当前会话的 Research Scope。
3. 点击“新建会话”创建会话。
4. 输入问题并提交，观察搜索、阅读、视觉证据和整理答案等研究阶段。
5. 点击回答脚注，在右侧检查文档、页码、行范围或页面资产。
6. 研究失败时，在同一轮执行重试；暂停、继续和重写不会重复提交 command。

现有测试工作区和 Agent 数据库可以复用，避免在不需要时重复解析文档：

- `PAGEINDEX_WORKSPACE` 指向 Backend 的文档、sidecar 和索引目录；
- `.local/runtime/agent/agent.db` 保存 Agent 会话和研究记录；
- `.local/runtime/sessions.sqlite3` 保存 Backend 的 HTTP 请求时间线和内部调试事件；
- `.local/scratch/` 保存可重复生成的 Demo 输入和 UI 截图。

上面两个 SQLite 文件都是相对于项目根目录（从项目根目录启动时）的本地运行状态，
彼此独立：`agent.db` 保存对话、研究轮次、消息、进度、结果和引用；
`sessions.sqlite3` 保存 Backend 收到的请求、返回的响应、耗时、错误和解析器 LLM
调用详情，用于定位一次请求中发生了什么。Backend 调试库按原始内容保存，不做脱敏，
可能包含用户问题、文档内容、Prompt、Token 或其他凭据；不应提交 Git，也不应通过公网
暴露。需要调整 Backend 调试库位置时，设置 `PAGEINDEX_SESSION_DB`；需要查询它时，
设置 `PAGEINDEX_DEBUG_SESSIONS=true` 后使用 `/debug/sessions` 接口。除非需要重置状态，
不要删除上述本地数据。

## 配置与环境隔离

项目将配置按生命周期分为三层：

- `config/backend.toml`：可复现的解析、检索、重排和索引行为；
- `config/agent.toml`：模型 Profile、Responses 协议、运行上限、重试和 Agent 数据库；
- `.env.local`：密钥、服务地址、workspace 路径和硬件差异。

启动脚本默认读取 `.env.local`，也可以显式指定环境文件：

```powershell
pwsh -File .\scripts\start_pageindex_backend.ps1 -EnvFile .env.local
pwsh -File .\scripts\start_pageindex_agent.ps1 -EnvFile .env.local
```

`PAGEINDEX_ENV_FILE` 只由启动入口或进程环境提供，不能写入 dotenv 文件；指定的文件
不存在时直接失败，不会静默回退到其他环境文件。

## 验证与 UI 截图

运行统一 workspace 检查：

```powershell
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"
$env:RUFF_CACHE_DIR = ".local/runtime/ruff-cache"
$env:PYTHONDONTWRITEBYTECODE = "1"
uv run --frozen --no-sync ruff check .
uv run --frozen --no-sync pytest tests/
pwsh -File .\scripts\verify_agent_workspace.ps1 -Reset
```

准备可重复的 Demo 输入：

```powershell
uv run --frozen --no-sync python .\scripts\prepare_agent_demo_data.py
```

需要进行真实模型验证时，先启动 Backend、Ollama 或对应远端模型，并在 `.env.local`
中配置凭据。默认测试不访问真实模型 provider；真实 GPT 文本、GPT 视觉和 DeepSeek
验证应单独记录模型、端点和结果。

只捕获当前 Agent 页面时，先在用户 Chrome 中打开 `http://127.0.0.1:8501`，并使用
本地 CDP 端口 `9222` 启动 Chrome，然后执行：

```powershell
uv run --frozen --no-sync python .\scripts\capture_agent_ui.py
```

截图只允许来自精确的 Agent 页面，输出统一保存到 `.local/scratch/ui/`。也可以使用
`--browser chromium` 启动隔离的 Chromium；该工具不会捕获其他网页。

## HTTP API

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

请求与响应结构、分页、批量部分成功、错误码和 revision 规则见
[HTTP API 文档](docs/backend-api.md)。

## 客户端与 Python 接口

标准库 HTTP 客户端示例：

```powershell
uv run python .\examples\backend_agent_client.py `
  C:\path\to\document.pdf `
  "文档规定的报告期限是什么？" `
  --allow-degraded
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

`Runtime` 管理一个 workspace 及其共享资源。跨进程或跨语言调用时，优先使用 HTTP API；
嵌入同一 Python 进程时，可以使用公开的类型和 Service。

## 兼容入口与项目文档

旧 Backend 兼容启动命令仍然保留：

```powershell
uv run --frozen uvicorn index_tree.api.app:create_app --factory --host 127.0.0.1 --port 8000
```

也可以使用项目命令：

```powershell
uv run --frozen pageindex-api
```

旧的 `PAGEINDEX_AGENT_*` 环境覆盖项不属于新 Agent 的配置入口；新流程请使用
`config/agent.toml` 的 Profile 和 `.env.local`。兼容规则与迁移说明见：

- [HTTP API](docs/backend-api.md)
- [运行环境](docs/backend-environment.md)
- [安全策略](SECURITY.md)
- [第三方声明](THIRD_PARTY_NOTICES.md)
- [MIT License](LICENSE)

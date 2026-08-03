# PageIndex Backend

当前版本：`v0.2.0`，本地研究 Agent MVP。

PageIndex Backend 是一个面向 Agent 的文档检索与证据服务。它提供文档管理、
候选检索、目录树导航和原始证据读取能力，并通过带版本的引用保证文档更新后的
身份一致性。

## v0.2.0 改进摘要

- 增加正式的本地研究 Agent 工作区，支持持久化会话、研究轮次、回答和引用。
- 打通基于 Responses API 的 GPT 与 DeepSeek 模型 Profile，并保留显式 Chat 兼容模式。
- 增加文本证据、页面渲染和视觉证据的协同检索，支持框架图等页面内容的定位与引用。
- 增加有限次数重试、研究进度时间线、失败任务重试，以及可折叠的过程记录和引用区域。
- 完成 backend、RAG、Agent 的环境配置隔离，统一本地运行状态和测试工作区的位置。
- 修复 Streamlit 重载场景下的 SQLite 线程访问问题，改善本地 Agent 的稳定性和可读性。
- 优化研究工作区界面，并提供仅捕获 Agent 页面、支持本机 Chrome CDP 的 UI 截图工具。
- 移除已被正式 Agent 替代的旧 `examples/react_agent` 示例及其专用测试。

后端不保存 Agent 任务状态，也不生成最终答案。证据是否充分、如何继续导航、
是否调用 VLM，以及如何组织答案，都由调用方决定。

## 主要能力

- 上传、替换、删除和列举 PDF、Markdown 文档；
- 使用 BM25、Semantic 或 Fusion 模式检索文档与节点；
- 读取根节点、单跳 Node Guide 或受 token 预算限制的完整目录树；
- 将节点解析为页码、Markdown 行范围或提取资产引用；
- 读取解析后的 PDF 页面、Markdown 原文、提取资产和渲染页面；
- 使用 `document_revision` 检测文档更新后的过期引用；
- 在同一 workspace 内以事务方式发布文档、sidecar 和搜索索引。

## 运行要求

- Python 3.12；
- [uv](https://docs.astral.sh/uv/)；
- 使用 Semantic 检索时，需要可用的 embedding provider；
- 使用本地 reranker 或 MinerU 时，需要对应模型和运行环境。

默认 PDF parser 为 `native`，不要求 MinerU。默认 Semantic 路径使用本机
Ollama 的 `qwen3-embedding:0.6b`，地址为 `http://127.0.0.1:11434`。

## 安装

在仓库根目录安装锁定依赖：

```powershell
uv sync --frozen
```

需要 Semantic 检索时，准备默认 embedding 模型：

```powershell
ollama pull qwen3-embedding:0.6b
```

## 配置

PageIndex backend/RAG 与正式 `pageindex_agent` 使用 `config/backend.toml`、
`config/agent.toml`，以及显式选择的 `.env.local`。
不要把真实密钥提交到任何版本化文件。

新环境模板只包含密钥、本机 workspace、服务地址和硬件差异：

```powershell
Copy-Item .env.local.example .env.local
```

`config/backend.toml` 保存 backend/RAG 稳定行为；`config/agent.toml` 保存正式
Agent 的模型 Profile、运行上限、SQLite 和 PageIndex 默认地址。新 Agent 不再读取
旧环境文件中的 `PAGEINDEX_AGENT_*` 覆盖项。

旧兼容环境常用变量包括：

```text
PAGEINDEX_WORKSPACE
PAGEINDEX_AGENT_PROFILE
PAGEINDEX_API_BASE_URL
PAGEINDEX_OLLAMA_BASE_URL
PAGEINDEX_LLM_MODEL
PAGEINDEX_RERANKER_PROVIDER
PAGEINDEX_RERANKER_MODEL
PAGEINDEX_RERANKER_REQUIRED
PAGEINDEX_ALLOW_DEGRADED
```

新 backend 和正式 Agent 的配置优先级为：代码默认值 < 对应 TOML <
选定 dotenv 文件 < 进程环境变量 < 显式 Python 参数或命令行参数。选择变量
`PAGEINDEX_ENV_FILE` 只由启动入口或进程环境提供，不能写入 dotenv 文件；指定文件
不存在时直接失败，不回退到其他环境文件。完整规则见
[运行环境](docs/backend-environment.md)。

## 启动服务

旧 backend 兼容启动：

```powershell
uv run --frozen uvicorn index_tree.api.app:create_app --factory --host 127.0.0.1 --port 8000
```

新 backend/RAG 启动：

```powershell
pwsh -File scripts/start_pageindex_backend.ps1
```

也可以使用项目提供的命令：

```powershell
uv run --frozen pageindex-api
```

服务启动后可访问：

- OpenAPI：`http://127.0.0.1:8000/openapi.json`
- Swagger UI：`http://127.0.0.1:8000/docs`

该 API 不包含身份认证和 TLS。除非前方已经部署可靠的认证、TLS 和网络访问控制，
否则只应监听 `127.0.0.1`。

## HTTP API

文档管理端点：

```text
POST   /documents
PUT    /documents/{doc_id}
DELETE /documents/{doc_id}
GET    /documents
```

Agent 端点：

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

## 客户端示例

`examples/backend_agent_client.py` 仅使用 Python 标准库，通过 HTTP 完成文档上传、
检索和证据读取：

```powershell
uv run python examples/backend_agent_client.py `
  C:\path\to\document.pdf `
  "文档规定的报告期限是什么？" `
  --allow-degraded
```

需要由模型自主规划检索、导航、证据读取和引用时，使用上面的正式本地研究 Agent MVP。
它通过公开 HTTP API 使用 backend；如果接入其他 Agent，应以
[HTTP API 文档](docs/backend-api.md) 的接口、引用和错误契约为准。

## Python 接口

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

`Runtime` 管理一个 workspace 及其共享资源。面向跨进程或跨语言调用时，优先使用
HTTP API；嵌入同一 Python 进程时，可以直接使用公开的类型和 Service。

## 发布内容

- [HTTP API](docs/backend-api.md)
- [运行环境](docs/backend-environment.md)
- [安全策略](SECURITY.md)
- [第三方声明](THIRD_PARTY_NOTICES.md)
- [MIT License](LICENSE)

## 本地研究 Agent MVP

正式的本地研究工作区位于 `pageindex_agent/`，不导入 PageIndex backend 的内部实现。
它通过公开 HTTP API 管理文档和读取证据，用 SQLite 保存会话、turn、回答和引用，并用一张同步
LangGraph 执行每轮研究。Responses 是默认模型路径；Chat Completions 只有在
`config/agent.toml` 显式选择 `chat-compatibility` 时启用，不会作为 fallback。

安装并准备确定性 Demo 输入：

```powershell
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"
uv sync --frozen --dev
uv run python scripts/prepare_agent_demo_data.py
```

启动 backend 和 Streamlit：

```powershell
pwsh -File scripts/start_pageindex_backend.ps1
```

另开终端运行：

```powershell
pwsh -File scripts/start_pageindex_agent.ps1
```

在 `config/agent.toml` 的 `active_profile` 中选择 `gpt-responses`、
`deepseek-v4-flash` 或显式 `chat-compatibility`。密钥只从 profile 的 `credential_env`
指定的环境变量读取；不要把 key 写入 TOML、SQLite、样例或日志。数据库位于
`.local/runtime/agent/agent.db`，需要重置 Demo 时只删除这个 Agent 数据库。

日常验证入口：

```powershell
pwsh -File scripts/verify_agent_demo.ps1
pwsh -File scripts/verify_agent_demo.ps1 -Full
```

默认验证不访问网络和模型 provider；GPT 文本、GPT 视觉、DeepSeek 文本 smoke 需要运行
PageIndex、配置对应凭据并显式记录结果。Chat 路径在没有真实 endpoint 时只能报告 contract
通过，不能报告端到端通过。

# PageIndex Backend

PageIndex Backend 是一个面向 Agent 的文档检索与证据服务。它提供文档管理、
候选检索、目录树导航和原始证据读取能力，并通过带版本的引用保证文档更新后的
身份一致性。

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

核心配置统一位于根目录 `pageindex.toml`，其中的 `[agent.*]` 配置 ReAct
Agent，`[pageindex.*]` 配置后端解析、检索和元数据生成。每个配置项都带有中文注释。

复制 `.env.example` 中需要的变量到根目录本地 `.env`，不要提交真实密钥。
`.env` 同时供 Agent 和后端读取，适合保存密钥、本机服务地址及临时覆盖值。常用变量包括：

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

配置优先级为：代码默认值 < `pageindex.toml` < 根目录 `.env` < 进程环境变量
< 显式 Python 参数或命令行参数。完整运行环境和 parser 选择说明见
[运行环境](docs/backend-environment.md)。

## 启动服务

```powershell
$env:PAGEINDEX_WORKSPACE = "workspace"
uv run uvicorn index_tree.api.app:create_app --factory --host 127.0.0.1 --port 8000
```

也可以使用项目提供的命令：

```powershell
uv run pageindex-api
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

需要由模型自主规划检索、导航、证据读取和引用时，使用
[`examples/react_agent`](examples/react_agent/README.md) 中的终端 ReAct Agent。它支持
文本与视觉证据、引用校验和独立问答状态，也能接收模型在同一轮返回的多个独立工具
调用；当前执行策略严格按模型顺序串行运行，并优先使用后端批量接口，不会在本地并发
占用 embedding 或 reranker 资源。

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

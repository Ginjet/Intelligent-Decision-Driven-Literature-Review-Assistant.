# PageIndex 后端与 Agent 运行环境

## 基础环境

PageIndex 支持 Python 3.12，建议使用 [uv](https://docs.astral.sh/uv/) 管理包与运行环境。
在仓库根目录安装锁定的运行环境：

```powershell
uv sync --frozen
```

React 研究工作区还需要 Node.js 和 npm。工作区启动器使用 `npm ci` 安装锁定的前端依赖，
并将生产构建写入 `.local/artifacts/agent-workspace/`。

`pyproject.toml` 和 `uv.lock` 是 Python 依赖的事实来源。锁文件包含 MinerU、PyTorch、
Transformers、FAISS 和 HTTP 运行时。第三方包独立适用的许可证信息见
[`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md)。

启动服务时设置持久化工作区：

```powershell
$env:PAGEINDEX_WORKSPACE = "workspace"
uv run uvicorn index_tree.api.app:create_app --factory --host 127.0.0.1 --port 8000
```

`PAGEINDEX_WORKSPACE` 默认为 `workspace`。该接口不内置身份验证或 TLS；除非前方已经部署
合适的安全层，否则应始终绑定在本机回环地址。详见 [`SECURITY.md`](../SECURITY.md)。

后端请求时间线保存在启动服务所用项目目录下的 `.local/runtime/sessions.sqlite3`，
其中包括原始请求/响应和后端解析器的 LLM 内容。使用 `PAGEINDEX_SESSION_DB` 可覆盖该路径。
设置 `PAGEINDEX_DEBUG_SESSIONS=true` 可启用本地只读会话检查端点；启用时必须保持服务绑定到回环地址。
该数据库有意不做脱敏，不再需要时应将其删除。

正式本地研究 Agent 将自己的会话和研究状态单独保存在 `.local/runtime/agent/agent.db`，
路径由 [`config/agent.toml`](../config/agent.toml) 中的 `[storage].sqlite_path` 配置。
后端数据库保存 HTTP 和内部事件轨迹，它不是 Agent 会话库，后端也不拥有 Agent 的最终答案。

[`config/backend.toml`](../config/backend.toml) 是纳入版本管理的后端/RAG 配置，正式 Agent 使用
[`config/agent.toml`](../config/agent.toml)。`.env.local` 是后端和正式 Agent 共用的本地环境文件。
后端 TOML 和 dotenv 模板包含中文字段注释，Agent TOML 则使用紧凑表格保存模型配置。

对于明确支持环境覆盖的字段，优先级为：代码默认值 < 选定的 TOML < 选定的 dotenv 文件 <
进程环境 < 显式 Python 或 CLI 参数。Agent 模型行为和运行限制仍由 TOML 管理；它在 dotenv 中只支持
凭据、`PAGEINDEX_API_BASE_URL` 和文档化的启动路径。

## 环境选择

`PAGEINDEX_ENV_FILE` 是由启动器或进程环境提供的启动变量，不得写入任何 dotenv 文件。
未设置时，加载器会读取仓库根目录中可选的 `.env.local`。已设置时，除非给出绝对路径，
该路径都从进程工作目录解析，且选定的文件必须存在。文件缺失、不可读或格式错误都会导致启动失败，
永远不会回退到其他环境文件。

选定的 dotenv 值只加载一次，然后由进程变量覆盖。显式传入的 Python 环境映射已被视为完整快照，
不会再读取任何文件。后端在 `Runtime`、解析操作、LLM 查找和 MinerU 子进程创建中传递同一快照。
正式 Agent 在解析模型凭据和 PageIndex 端点时也会捕获该快照。

下列两个可选启动路径用于选择版本化行为配置：

| 变量 | 默认值 | 用途 |
| --- | --- | --- |
| `PAGEINDEX_CONFIG_FILE` | `config/backend.toml` | 选择后端/RAG TOML |
| `PAGEINDEX_AGENT_CONFIG` | `config/agent.toml` | 选择 Agent 运行时和模型配置 TOML |

相对路径从进程工作目录解析。这两个变量可以写入选定的 dotenv 文件。`PAGEINDEX_ENV_FILE`
不同：它用于选择 dotenv 文件本身，因此必须来自启动器或进程环境。

在本地准备并启动后端：

```powershell
Copy-Item .env.local.example .env.local
pwsh -File scripts/start_pageindex_backend.ps1
```

使用同一选定环境文件启动完整 React 工作区：

```powershell
pwsh -File scripts/start_agent_workspace.ps1
```

该命令构建 React 前端，检查后端和网关的健康端点，并在 `http://127.0.0.1:8501/`
提供工作区。两个服务都会保持附着在启动器上；按 `Ctrl+C` 会停止网关和本命令启动的后端。
只有在 `.local/artifacts/agent-workspace/index.html` 已存在且与源码一致时，才应使用 `-SkipBuild`。

启动器保留 `PATH` 等系统变量，并在覆盖 `.env.local` 前移除继承的项目冲突项，包括
`PAGEINDEX_*`、提供方凭据、`MINERU_*` 和旧 OpenAI 基础地址变量。

启动 `backend` 目标时，启动器会在运行 Uvicorn 前检查已配置的本地 Ollama 端点。如果端点不可用且目标
是本地 HTTP 地址，启动器会以隐藏子进程方式启动 `ollama serve`，并等待 `/api/tags` 恢复健康。
已在运行的 Ollama 实例会直接复用，远程端点永远不会在本地启动，后端退出后 Ollama 进程保持运行。
启动日志写入 `.local/runtime/ollama/serve.log`。

若要在本次启动中禁用该行为，执行：

```powershell
pwsh -File scripts/start_pageindex_backend.ps1 -NoAutoStartOllama
```

## Agent 模型配置

`config/agent.toml` 当前定义了七个 Responses API 模型配置：

| 配置 ID | 模型 | 凭据 | 视觉 |
| --- | --- | --- | --- |
| `gpt-responses` | `gpt-5.6-luna` | `OPENAI_API_KEY` | 启用 |
| `gpt-5.6-sol` | `gpt-5.6-sol` | `OPENAI_API_KEY` | 启用 |
| `gpt-5.6-terra` | `gpt-5.6-terra` | `OPENAI_API_KEY` | 启用 |
| `deepseek-v4-flash` | `deepseek-v4-flash` | `DEEPSEEK_API_KEY` | 禁用 |
| `deepseek-v4-pro` | `deepseek-v4-pro` | `DEEPSEEK_API_KEY` | 禁用 |
| `opencode-deepseek-v4-flash` | `deepseek-v4-flash` | `DEEPSEEK_API_KEY` | 禁用 |
| `opencode-gpt-5.6-luna` | `gpt-5.6-luna` | `DEEPSEEK_API_KEY` | 启用 |

`active_profile` 选择网关启动时使用的模型。缺少凭据的配置仍会显示在工作区中，但无法选择。
DeepSeek 配置会按仅文本能力校验，不能启用视觉附件。当研究动作需要视觉证据时，GPT 配置可以接收
渲染后的 PDF 页面或提取资产。`opencode-*` 配置走 OpenCode Go 端点
（`https://opencode.ai/zen/go/v1`），凭据仍读取 `DEEPSEEK_API_KEY`。

在 React 工作区中更换模型时，新选择会排期到下一个研究轮次。已在运行或已停止的轮次保留原模型快照。
下一轮开始时，网关会使用选定配置重建 Agent，然后清除待生效选择。运行时选择不会改写
`config/agent.toml`；重启网关后会恢复文件中的 `active_profile`。

每个用户问题由一个 Turn 表示。首次执行与每次“继续”或“从断点处恢复”分别创建递增的 Attempt；恢复始终使用该 Turn 冻结的模型快照，而不是当前菜单中的待生效模型。运行、已停止、可恢复错误和不可恢复错误均由服务端执行视图派生，前端不自行构造 Attempt ID。语义 checkpoint、Attempt 链和公开 Trace 保存于 Agent 数据库；本地诊断日志写入 `.local/runtime/logs/agent.log`，其中 traceback 会脱敏配置中可识别的凭据。

`deepseek-v4-pro` 配置为 DeepSeek 未来的 Responses 支持预留。在 DeepSeek 官方端点允许该模型
通过 Responses API 调用之前，选中该配置不代表研究轮次能够完成。

## 运行时能力

所需运行环境取决于部署启用的能力。PageIndex 不要求特定 GPU 型号或固定显存容量。

| 能力 | 运行时要求 |
| --- | --- |
| HTTP API、工作区、Markdown、BM25、原生 PDF 解析 | 从锁文件安装的 Python 环境；仓库默认配置使用 MinerU，切到 `native` 后不需要 MinerU 模型 |
| 语义检索 | 一个 embedding 提供方；默认为位于 `http://127.0.0.1:11434` 且使用 `qwen3-embedding:0.6b` 的 Ollama |
| 本地重排 | PyTorch/Transformers 和已配置的 Hugging Face 模型；设备为 `auto` 时，有 CUDA 则使用 CUDA，否则使用 CPU |
| MinerU PDF 解析 | 已安装的 MinerU CLI、其模型资产，以及选定 MinerU 后端所支持的计算资源 |
| LLM 辅助树元数据 | 已配置的模型，以及它的提供方凭据或端点 |

原生解析器和本地重排器支持 CPU 执行，但模型推理可能明显慢于合适的加速器。模型内存需求取决于
选定模型、批量大小、文档大小和解析后端；应根据实际工作负载配置部署资源。

## PDF 解析器选择

MinerU 是已安装依赖，而不是可选扩展。仅安装它不会自动启用：

- `pdf_parser="auto"` 为代码默认值，优先尝试 MinerU；必须使用已配置的原生回退时，
  会记录回退链。
- `pdf_parser="native"` 只使用原生提取，不需要 MinerU 模型。
- `pdf_parser="mineru"` 要求 MinerU 必须成功；CLI 不可用或解析失败都会报错。

仓库 `config/backend.toml` 当前配置 `pdf_parser="mineru"`；需要无 MinerU 环境时，
可改为 `native` 或 `auto`。

使用 `uv run` 或在已激活的虚拟环境中启动后端，以便已安装的 `mineru` 可执行文件位于 `PATH` 中。
通过绝对路径调用 `.venv\Scripts\python.exe` 不会自动更新 `PATH`；自定义启动器必须在 `PATH` 前方加入
`.venv\Scripts`，并应在启动 Uvicorn 前执行 `Get-Command mineru` 验证。

解析器选择和 MinerU 后端选项都是 `BackendSettings` 值。构造 `Runtime` 时可通过设置映射传入，
也可通过 `config/backend.toml` 中的 `[pageindex.parser]` 设置。`MINERU_DEVICE_MODE` 和
`MINERU_MODEL_SOURCE` 等 MinerU 运行时变量由 MinerU 解释。不要在 PageIndex 设置或公开文档中硬编码
特定机器的缓存路径。

## 检索配置

默认质量路径使用 Ollama embedding、CPU 上的 FAISS 和本地 Hugging Face 重排器。依赖语义检索前，
应启动 Ollama 并确保已配置的 embedding 模型可用：

```powershell
ollama pull qwen3-embedding:0.6b
```

Ollama 端点默认为 `http://127.0.0.1:11434`，可以覆盖：

```powershell
$env:PAGEINDEX_OLLAMA_BASE_URL = "http://127.0.0.1:11434"
```

支持的检索相关环境变量如下：

```text
PAGEINDEX_PDF_PARSER
PAGEINDEX_MINERU_BACKEND
PAGEINDEX_MINERU_FALLBACK_BACKEND
PAGEINDEX_FALLBACK_PARSER
PAGEINDEX_MINERU_HYBRID_BATCH_RATIO
PAGEINDEX_MINERU_TREE_BUILDER
PAGEINDEX_EMBEDDING_PROVIDER
PAGEINDEX_EMBEDDING_MODEL
PAGEINDEX_EMBEDDING_ENDPOINT
PAGEINDEX_EMBEDDING_CREDENTIAL_ENV
PAGEINDEX_EMBEDDING_DIMENSIONS
PAGEINDEX_EMBEDDING_TIMEOUT
PAGEINDEX_EMBEDDING_BATCH_SIZE
PAGEINDEX_EMBEDDING_QUERY_INSTRUCTION
PAGEINDEX_FAISS_DEVICE
PAGEINDEX_BM25_UNION_TOP_K
PAGEINDEX_BM25_FALLBACK_ENABLED
PAGEINDEX_RERANKER_PROVIDER
PAGEINDEX_RERANKER_MODEL
PAGEINDEX_RERANKER_REVISION
PAGEINDEX_RERANKER_INSTRUCTION
PAGEINDEX_RERANKER_MAX_LENGTH
PAGEINDEX_RERANKER_BATCH_SIZE
PAGEINDEX_RERANKER_DTYPE
PAGEINDEX_RERANKER_CANDIDATES
PAGEINDEX_RERANKER_REQUIRED
PAGEINDEX_ALLOW_DEGRADED
PAGEINDEX_OLLAMA_BASE_URL
```

面向 Agent 的稳定 HTTP 检索固定使用 BM25 + semantic 双通道融合并强制重排，
不接受 `mode` 或 `allow_degraded` 请求字段；`allow_degraded` 只保留为后端配置/
环境变量，不通过 HTTP 暴露。精确行为见 [HTTP 接口指南](backend-api.md)。

接口在生命周期开始、接受请求之前预检已配置的重排器。当重排为必需能力时，注册表、模型工厂或模型就绪失败
都会中止启动，并记录失败组件、异常类型和消息。这样可避免第一次 Agent 检索承担模型加载和下载延迟。
将 `reranker_required` 设为 `false` 只允许后端在缺少重排器时继续启动；Agent 检索
仍要求重排器可用。

对固定了 Hugging Face 版本的重排器，系统首先解析精确的本地快照，并直接从该路径加载，
不联系 Hub 元数据服务。若本地没有缓存该快照，仍保留常规 `from_pretrained` 下载行为；任何网络或模型错误
都会在启动预检中显式报告。

## LLM 与密钥

文档树生成使用 [`config/backend.toml`](../config/backend.toml) 中的 `[pageindex.enrichment]`。
对应的 `PAGEINDEX_LLM_*` 变量仍可作为显式后端/进程覆盖，它们有意不放入 `.env.local.example`。
提供方凭据应保存在选定的本地环境文件或进程环境中。永远不要提交已填充的 dotenv 文件、API Key、
访问令牌、包含凭据的私有模型 URL 或本地缓存路径。

旧版/进程级增强覆盖项包括 `PAGEINDEX_LLM_MODEL`、`PAGEINDEX_LLM_PROVIDER`、`PAGEINDEX_LLM_BASE_URL`、
`PAGEINDEX_LLM_WIRE_API`、`PAGEINDEX_LLM_REASONING_EFFORT`、`PAGEINDEX_LLM_THINKING`、
`PAGEINDEX_LLM_STORE`、`PAGEINDEX_LLM_TIMEOUT` 和 `PAGEINDEX_LLM_API_KEY_ENV`。

DeepSeek 增强请求会按官方协议投影：`chat_completions` 使用
`response_format={"type":"json_object"}`，并确保 user prompt 含有 `json` 和 JSON 示例；
`responses` 使用 `text.format` 的 JSON Schema，并省略 DeepSeek 不支持的 `store` 参数。
两条路径都设置有限的输出 token 上限，并把空内容或达到上限的响应作为可重试失败处理。
`llm_provider=auto` 会按 `deepseek` 模型名或 `api.deepseek.com` 地址识别 DeepSeek；
代理转发 DeepSeek 时请显式设置 `provider = "deepseek"` 或 `PAGEINDEX_LLM_PROVIDER=deepseek`。

正式 Agent 的模型选择和传输使用 `config/agent.toml` 中的配置。语境解析、研究动作、协议修复和最终答案生成
都使用当前配置的 `base_url` 和 `credential_env`；Agent 一侧不存在独立的 LLM 端点或密钥。
结构化 Agent 响应和工具参数均使用严格 object schema。

显式 `BackendSettings` 映射值优先于受支持的环境覆盖。环境值优先于 `config/backend.toml`，
后者又优先于 dataclass 默认值。`load_settings()` 会拒绝未知映射键。

## 安装验证

在仓库根目录验证锁文件、包构建和应用导入：

```powershell
uv lock --check
uv build --out-dir .local/artifacts/backend
uv run --frozen python -c "from index_tree import create_app; app = create_app(); print(app.title)"
```

特定环境的模型和加速器检查应由拥有这些资源的部署方维护。

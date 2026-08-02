# PageIndex ReAct Agent MVP

这是一个通过 PageIndex 公开 HTTP API 工作的终端 Agent 客户端。PageIndex
后端继续只负责文档身份、检索、导航和证据访问；Agent 负责查询规划、证据充分性
判断、工具选择、引用管理和最终回答。Agent 不会导入 PageIndex 的 service、runtime
或 workspace 内部实现。

这是一个参考客户端，不是 PageIndex 后端的必要组成部分。重新实现 Agent 时，应以
[后端 HTTP API 契约](../../docs/backend-api.md) 为边界，只依赖公开 HTTP 请求、响应、
revision-bound refs 和错误语义。当前示例的 Pydantic 模型、工具注册表、replay、Trace、
引用状态和串行调度都属于本示例的实现选择；它们不是后端要求。

## 配置

这是旧兼容 Agent，继续使用根目录 `pageindex.toml` 与 `.env`。非敏感设置修改
`pageindex.toml`，密钥和本机覆盖值写入不提交的 `.env`。它不读取新
`.env.pageindex`，也不导入正式 `pageindex_agent`。

修改 `[agent.model]` 下的 `active_profile` 即可切换模型：

```toml
[agent.model]
active_profile = "gpt"       # 或 "deepseek"
```

每个 Profile 独立配置 `model`、`base_url`、`api_key_env`、`structured_output`、
`timeout_seconds` 和能力开关；模型请求默认使用 300 秒超时且不启用 SDK 隐式重试。
GPT Profile 通常使用 `json_schema`；DeepSeek Profile 可使用 `json_object`，Agent
仍会在本地用 Pydantic 严格校验结果。API Key
放在根目录 `.env` 中，不要写入 `pageindex.toml` 或提交 `.env`：

```dotenv
OPENAI_API_KEY=...
DEEPSEEK_API_KEY=...
```

系统环境变量优先于 `.env`；未激活 Profile 的 Key 可以暂时为空。
GPT 和 DeepSeek Profile 都通过 OpenAI-compatible Chat Completions 调用。模型名直接
使用供应商端点接受的标识（例如 `deepseek-v4-pro`），`base_url` 决定实际供应商；
DeepSeek 的扩展思考通过 Profile 的 `thinking = "enabled"` 映射到
`extra_body`，结构化结果仍由 Agent 本地 Pydantic 校验。
DeepSeek 的模型名、端点和能力以
[DeepSeek API 官方文档](https://api-docs.deepseek.com/zh-cn/)为准。

交互式 Agent 需要当前 Profile 的 `tool_calling = true`。`vision = false` 时，
`view_pages` 和 `view_assets` 不会提供给模型，其他文本检索和导航工具仍可使用。
`store = false` 表示客户端不主动发送 `store=true`，不能代替模型供应商自身的日志、
监控和数据保留策略。

`base_url` 指向外部服务时，用户问题、检索到的正文和工具结果会发送给该服务；启用
视觉后，渲染页面或提取资产也会作为图片附件发送。Trace 脱敏只影响本地终端与 JSON
记录，不会删除模型完成任务所需的请求内容。详细边界见
[安全策略](../../SECURITY.md)。

## 能力与执行策略

Agent 通过公开 HTTP API 组合以下能力：

- 列出文档、检索候选并分页检查尚未查看的候选；
- 读取节点描述、完整文档树和单跳 Node Guide；
- 读取 Markdown 行范围或解析后的 PDF 正文；
- 在视觉开启时查看渲染页面、相邻页面窗口和提取的图片或图表资产；
- 只使用当前问答中实际读取的证据生成带引用答案，证据不足时明确停止。

模型可以在一个工具轮中返回一个或多个互相独立的工具调用。兼容请求中的
`parallel_tool_calls=true` 只允许模型生成多个调用，不表示本地并发执行；Agent 始终按
模型返回顺序在当前线程逐个执行，任何时刻最多运行一个工具。某个调用失败时会形成
自己的工具错误结果，不会取消同轮后续调用。

同一操作涉及多个引用时，应优先使用现有列表参数形成一次批处理：
`get_node_descriptors` 和 `read_node_text` 接受多个 NodeRef，`view_pages` 接受多个
PageRef，`view_assets` 接受多个 AssetRef。同轮调用不能依赖兄弟调用尚未返回的结果，
只能使用该轮开始前 replay 中已有的引用、候选池和 observation。

## 启动

在一个终端中启动 PageIndex 后端：

```powershell
uv run --frozen uvicorn index_tree.api.app:create_app --factory --host 127.0.0.1 --port 8000
```

首次问答前，通过后端上传至少一个 Markdown 或 PDF 文档：

```powershell
curl.exe -sS -X POST http://127.0.0.1:8000/documents `
  -F "file=@.\examples\react_agent\README.md" -F "mode=auto"
```

在另一个终端中启动 Agent。默认会读取根目录 `pageindex.toml` 和 `.env`：

```powershell
pwsh -File scripts/start_legacy_agent.ps1
```

启动时会校验 TOML 配置和 API Key，创建 HTTP 客户端，并在发起任何模型请求前
检查 `GET /agent/documents`。检查失败时程序会直接停止。除非前方已经部署认证和
TLS 层，否则应只将后端监听在本机地址。

## REPL 命令

在 `question>` 提示符后输入问题。每个问题都会创建全新的运行状态、候选池、证据
注册表和引用注册表，不会读取上一个问题的答案或证据。启用 `agent.trace.save_json`
时，每个问题还会创建独立的 JSON Trace。

| 命令 | 作用 |
| --- | --- |
| `/trace summary` | 显示精简的实时工具事件，默认模式 |
| `/trace full` | 显示展开后的工具事件，敏感内容仍会脱敏 |
| `/last` | 显示上一次运行的状态、停止原因、动作次数和 Trace 路径或关闭状态 |
| `/exit` | 退出 Agent |

每个工具事件都会显示工具名称、耗时、PageIndex HTTP 子调用和规范化结果摘要。
Agent 会在以下情况停止：生成通过引用校验的答案、明确判定证据不足、检索路径耗尽，
或者达到动作次数/连续无进展上限。达到上限后只会再执行一次不带工具的强制收尾。

## Trace 与引用

`agent.trace.save_json = true` 时，Trace 写入 `agent.trace.output_dir` 指定的目录，默认是
`.local/agent-runs/<run_id>.json`；设为 `false` 时仍显示实时终端事件，但不会创建 JSON
文件或输出目录。Trace 包含结构化查询计划、显式决策摘要、工具结果、HTTP 状态、证据
元数据、引用以及 token/耗时信息。API Key、Authorization header、加密 reasoning 内容和
图片 base64 始终会被脱敏。图片只在内存中转换为 Chat Completions `image_url` 附件并
发送给配置的模型服务。

模型结构化输出或答案校验失败时，trace 会追加 `model_error` 事件；失败结果的
`error.details` 会分别保留 `original_error` 和 `repair_error`，包括异常类型与原生消息，
便于区分首次校验失败和修复请求失败。

最终答案只能引用当前运行中实际读取的证据：

- Markdown 行范围；
- PDF 解析页或渲染页；
- PDF 中提取的图片或图表资产。

搜索排名、descriptor、summary、索引树和 node guide 只用于导航，不能作为事实引用。

## 开发验证

自动化测试使用脚本化模型和 HTTP transport，不会访问真实模型或网络：

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"
$env:RUFF_CACHE_DIR = ".local/runtime/ruff-cache"
uv run --frozen pytest tests/agent_mvp -q `
  --basetemp .local/runtime/pytest-temp `
  -o cache_dir=.local/runtime/pytest-cache
uv run --frozen ruff check examples/react_agent tests/agent_mvp
```

真实模型 smoke test 需要本地有效的 `OPENAI_API_KEY` 或 `DEEPSEEK_API_KEY`、正在运行的
PageIndex 后端和可用的 Chat Completions API。手工验证时应覆盖 Markdown 行号引用、PDF 页码引用、视觉证据
工具（`view_pages`/`view_assets`）、实时工具 Trace 和可复盘的脱敏 JSON。外部服务
不可用时，以确定性自动化测试结果为准。

# PageIndex ReAct Agent MVP

这是一个通过 PageIndex 公开 HTTP API 工作的终端 Agent 客户端。PageIndex
后端继续只负责文档身份、检索、导航和证据访问；Agent 负责查询规划、证据充分性
判断、工具选择、引用管理和最终回答。Agent 不会导入 PageIndex 的 service、runtime
或 workspace 内部实现。

## 配置

将示例配置复制为本地配置文件，只修改其中的非敏感设置：

```powershell
Copy-Item examples/react_agent/agent.example.toml examples/react_agent/agent.toml
```

`agent.toml` 支持模型 Profile。修改 `[model]` 下的 `active_profile` 即可切换模型：

```toml
[model]
active_profile = "gpt"       # 或 "deepseek"
```

每个 Profile 独立配置 `model`、`base_url`、`api_key_env`、`structured_output` 和能力开关。
GPT Profile 通常使用 `json_schema`；DeepSeek Profile 可使用 `json_object`，Agent
仍会在本地用 Pydantic 严格校验结果。API Key
放在与 `agent.toml` 同目录的 `.env` 中，不要写入 `agent.toml` 或提交这两个本地文件：

```dotenv
OPENAI_API_KEY=...
DEEPSEEK_API_KEY=...
```

系统环境变量优先于 `.env`；未激活 Profile 的 Key 可以暂时为空。
DeepSeek 模型名前的 `deepseek/` 是 LiteLLM 的供应商路由前缀，不会发送给
DeepSeek；`wire_api = "responses"` 是 Agent 侧接口，LiteLLM 会将请求转换为
DeepSeek 的 Chat Completions 调用。
DeepSeek 的模型名、端点和能力以
[DeepSeek API 官方文档](https://api-docs.deepseek.com/zh-cn/)为准。

## 启动

在一个终端中启动 PageIndex 后端（使用后端自己的根目录 `.env`）：

```powershell
uv run uvicorn index_tree.api.app:create_app --factory --env-file .env --host 127.0.0.1 --port 8000
```

首次问答前，通过后端上传至少一个 Markdown 或 PDF 文档：

```powershell
curl.exe -sS -X POST http://127.0.0.1:8000/documents `
  -F "file=@.\examples\react_agent\README.md" -F "mode=auto"
```

在另一个终端中启动 Agent。Agent 会自动读取配置文件同目录的 `.env`：

```powershell
uv run python -m examples.react_agent --config examples/react_agent/agent.toml
```

启动时会校验 TOML 配置和 API Key，创建 HTTP 客户端，并在发起任何模型请求前
检查 `GET /agent/documents`。检查失败时程序会直接停止。除非前方已经部署认证和
TLS 层，否则应只将后端监听在本机地址。

## REPL 命令

在 `question>` 提示符后输入问题。每个问题都会创建全新的运行状态、候选池、证据
注册表、引用注册表和 JSON Trace，不会读取上一个问题的答案或证据。

| 命令 | 作用 |
| --- | --- |
| `/trace summary` | 显示精简的实时工具事件，默认模式 |
| `/trace full` | 显示展开后的工具事件，敏感内容仍会脱敏 |
| `/last` | 显示上一次运行的状态、停止原因、动作次数和 Trace 路径 |
| `/exit` | 退出 Agent |

每个工具事件都会显示工具名称、耗时、PageIndex HTTP 子调用和规范化结果摘要。
Agent 会在以下情况停止：生成通过引用校验的答案、明确判定证据不足、检索路径耗尽，
或者达到动作次数/连续无进展上限。达到上限后只会再执行一次不带工具的强制收尾。

## Trace 与引用

Trace 默认写入配置项 `trace.output_dir` 指定的目录，即
`.local/agent-runs/<run_id>.json`。其中包含结构化查询计划、显式决策摘要、工具结果、HTTP
状态、证据元数据、引用以及 token/耗时信息。API Key、Authorization header、加密
reasoning 内容和图片 base64 始终会被脱敏。图片只会在内存中转换为 Responses
`input_image` 附件。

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

真实模型 smoke test 需要本地有效的 `OPENAI_API_KEY`、正在运行的 PageIndex 后端和
可用的 Responses API。手工验证时应覆盖 Markdown 行号引用、PDF 页码引用、视觉证据
工具（`view_pages`/`view_assets`）、实时工具 Trace 和可复盘的脱敏 JSON。外部服务
不可用时，以确定性自动化测试结果为准。

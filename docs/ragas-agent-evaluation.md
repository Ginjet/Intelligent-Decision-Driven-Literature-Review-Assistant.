# Ragas Agent 评测（离线 RAG 评测）

本文档说明如何运行 `evaluation` 包的离线 Ragas 评测，以及它产生的产物和限制。
它不修改 Agent 行为、Gateway 合同、PageIndex API、Prompt 或默认数据库。默认不启用评测：
只有显式运行 `evaluation.cli` 时才会启动评测进程。

> 依据：[实现计划](../docs/plan/ragas-agent-evaluation-implementation-plan-zh.md) 与
> [规范](../docs/spec/ragas-agent-evaluation-spec-zh.md)。

## 目录

1. [概览](#概览)
2. [依赖与安装](#依赖与安装)
3. [配置](#配置)
4. [快速开始（4-case smoke）](#快速开始4-case-smoke)
5. [完整 115-case baseline](#完整-115-case-baseline)
6. [恢复与评分重试](#恢复与评分重试)
7. [产物说明](#产物说明)
8. [隔离与安全](#隔离与安全)
9. [限制](#限制)

## 概览

评测链路（端到端，调用现有 Gateway 与 PageIndex）：

```
reference/test gold（仅 collect 读取 id/question_zh）
      │
      ▼
隔离 PageIndex + 隔离 Agent Gateway ──► completed Attempt checkpoint
      │                                    │
      ▼                                    ▼
  (Agent 真实回答)                实际 Observation 投影
      │                                    │
      ▼                                    ▼
         gold（仅 score 读取） ──► Ragas 0.4.3 指标 + 逐 case JSONL + 分层报告
```

四个首版指标：Factual Correctness（F1）、Faithfulness、Context Precision、Context Recall。
`retrieved_contexts` 只来自同一 attempt 的最终 completed checkpoint 中的真实 Observation，
不是 gold、citation preview 或重新读取 PDF。

## 依赖与安装

`evaluation` 已加入 `pyproject.toml` 的 `default-groups`，`uv sync --frozen` 会默认安装；
生产 `pageindex_agent` / `index_tree` 不会导入它，Ragas、anthropic、instructor 只在
`preflight`/`score` 路径 lazy import。

```powershell
uv sync --frozen --group evaluation
```

Ragas 0.4.3 会拉入其 langchain/datasets 等传递依赖。

## 配置

### 评测 profile（可提交）

`config/ragas-evaluation.toml` 定义六个 profile：

- `opencode_go_baseline`：正式 baseline，评审模型 `deepseek-v4-pro`（`judge_tier=baseline`）。
- `opencode_go_smoke`：低成本 smoke，评审模型 `deepseek-v4-flash`（`judge_tier=budget-smoke`）。
- `opencode_go_responses`：Responses 协议示例，`gpt-5.6-luna`。
- `opencode_go_messages`：Anthropic Messages 协议示例，`qwen3.7-max`。
- `opencode_go_mimo`：正式候选评审，`mimo-v2.5-pro`。
- `openai_reference`：OpenAI 参考评审，`gpt-4o-mini`（`judge_tier=reference`）。

关键规则：

- `wire_api` 默认 `auto`：**按 `model` 名自动推断协议**，用户只需改 `model` 一行即可切换。
  - `gpt-5.6-luna`/`sol`/`terra` → `responses`（OpenAI Responses）
  - `minimax-m3`/`m2.7`/`m2.5`、`qwen3.8-max`、`qwen3.7-max`、`qwen3.7-plus`、
    `qwen3.6-plus`、`qwen3.5-plus`
    → `messages`（Anthropic Messages）
  - 其余已知 Go 模型（`glm-*`、`kimi-*`、`deepseek-v4-*`、`mimo-*`、`hy3*`、`grok-4.5`）
    → `chat_completions`（OpenAI-compatible）
  - 未收录的模型名 + `auto` 时，preflight 明确报错（不会静默选错协议）；此时显式设
    `wire_api` 即可。
- `base_url` 默认 `https://opencode.ai/zen/go/v1`（根地址），SDK 自行拼接
  `/chat/completions`、`/responses` 或 `/messages`；误填带协议后缀的地址会被归一化。
- `provider_id` 默认 `opencode-go`、`ragas_provider` 默认 `openai`、`adapter` 默认
  `instructor`。因此最小 profile 只需 `model` + `credential_env`。
- 模型使用 API 裸 ID（如 `deepseek-v4-pro`），不能传 OpenCode 配置形式
  `opencode-go/deepseek-v4-pro`。
- TOML **禁止**任何 `api_key`/`token`/`secret`/`key` 等凭据字段；只允许 `credential_env`
  环境变量名。出现凭据字段会直接拒绝加载。

### 本地秘密（不提交）

复制模板并填入评审 API key：

```powershell
Copy-Item .env.evaluation.example .env.evaluation
```

`.env.evaluation` 已被 `.gitignore` 覆盖，不提交；`.env.evaluation.example` 提交。

密钥优先级：已存在的进程环境变量 > 显式 `--env-file`。env 文件不覆盖进程环境。
CLI 不提供 `--api-key`，避免 shell history 泄漏。

## 快速开始（4-case smoke）

前置条件：

- 已有 `OPENCODE_GO_API_KEY`（进程环境或 `.env.evaluation`）。
- 被测 Agent 模型凭据可用（默认 `config/agent.toml` 的 `active_profile`）。
- PageIndex 解析/检索能力可用（隔离编排器会自启动 backend 与 gateway）。

```powershell
pwsh -File .\scripts\run_ragas_eval.ps1 -Step Preflight
pwsh -File .\scripts\run_ragas_eval.ps1 -Step Smoke
```

等价的手动命令：

```powershell
uv run --frozen --group evaluation python -m evaluation.cli preflight `
  --config config/ragas-evaluation.toml `
  --env-file .env.evaluation `
  --profile opencode_go_smoke

uv run --frozen --group evaluation python -m evaluation.cli run `
  --config config/ragas-evaluation.toml `
  --env-file .env.evaluation `
  --profile opencode_go_smoke `
  --dataset reference/test/rag_eval_llm_adjudicated_gold_115.json `
  --manifest reference/test/rag_eval_llm_adjudicated_gold_115_manifest.json `
  --corpus-root reference/test `
  --case-id Q0001 --case-id Q0085 --case-id Q0103 --case-id Q0010 `
  --output-root .local/artifacts/ragas
```

默认 smoke 集：

| Case | 覆盖 |
| --- | --- |
| `Q0001` | 单论文、普通文本证据 |
| `Q0085` | 跨论文、图/文本证据 |
| `Q0103` | 不可回答、正确拒答 |
| `Q0010` | 单论文、公式/文本证据 |

## 完整 115-case baseline

```powershell
pwsh -File .\scripts\run_ragas_eval.ps1 -Step Full -Profile opencode_go_baseline
```

或去掉 case filter 的 `run` 命令。完整 baseline 是**显式付费操作**：Agent 严格串行；
评分并发默认不限（可用 `--max-concurrency` 限制），单指标 provider retry 默认 2。
请先在 OpenCode console 监控用量。
若用 Flash 跑完整集，报告会标记 `judge_tier=budget-smoke`，不得与 Pro baseline 直接混合比较。

## 恢复与评分重试

- **采集恢复**：`collect` 默认追加式写 `cases.jsonl`；已有完整终态记录的 case 跳过，
  未完成 case 从下一个继续。同一 run 不自动重跑已完成 case。`run` 被打断后用
  `scripts/run_ragas_eval.ps1 -Step Resume -RunId <run_id>` 继续（或直接 `collect`）。
- **评分重试**：`score` 只消费不可变 `cases.jsonl` 和 gold，不触发 Agent。
  已有相同协议指纹与样本 hash 的有效分数跳过；`score_error` 可按显式重试策略重试。
  需要强制重评有效分数时，可在 `-Step ScoreOnly` 后加 `-OverwriteScore`
  （对应 CLI `--overwrite-score`），重评只影响评分，不重新采集。

```powershell
pwsh -File .\scripts\run_ragas_eval.ps1 -Step ScoreOnly -RunId <run_id>
```

## 产物说明

运行目录 `/.local/artifacts/ragas/<run_id>/`：

| 文件 | 内容 |
| --- | --- |
| `run_manifest.json` | run ID、协议版本、dataset/corpus hash、Git revision、评审 profile（脱敏）、端口、隔离路径、case filter、超时/重试/并发、时间、失败摘要 |
| `cases.jsonl` | 逐 case 采集记录：question、conversation/turn/attempt、终态、outcome、回答、citations、耗时、checkpoint digest、`retrieved_contexts` |
| `scores.jsonl` | 逐 case 评分记录：四项指标原始值/reason/trace、N/A/score_error/agent_failure 状态、正确拒答、citation locator 命中 |
| `summary.json` | macro、运行指标、失败分类、P50/P95、分层统计 |
| `report.md` | 人类可读报告 |

运行时状态 `/.local/runtime/ragas/<run_id>/`（服务日志、PID 注册表），临时服务
workspace `/.local/scratch/ragas/<run_id>/`。

## 隔离与安全

- 每次 run 使用独立 PageIndex workspace、Agent SQLite、session DB 和端口。
- 启动前拒绝复用默认 `workspace/`、默认 `agent.db`、默认 session DB。
- 评测 provider 的 key/env 不注入 Agent 子进程。
- Agent 子进程通过 `PAGEINDEX_AGENT_CONFIG` 指向 run 专属 `agent.toml`；
  评测隔离不会把评测 env 文件中的凭据注入 Agent。被测 profile 的
  `credential_env`（如 `DEEPSEEK_API_KEY`）需要单独在 Agent 进程环境中提供，
  或位于该 `agent.toml` 同目录的 `.env` 中。
- `--keep-services` 仅调试用；停止时使用 run manifest 中的 PID 清单。
- 评测开启的唯一事实是命令是否被调用、run manifest 是否存在；没有常驻后台评测。

## 限制

- 协议支持：`chat_completions`（OpenAI-compatible）、`responses`（OpenAI Responses）、
  `messages`（Anthropic Messages）三种，均通过 Instructor 结构化输出适配。三种协议
  使用不同的 SDK client（openai / anthropic），评分路径自动按 `wire_api` 选择。
- 评审模型必须能完成 Ragas 所需的 Pydantic 结构化输出；真实 run 前 `preflight` 会发一次
  最小结构化 probe，失败即停止。
- 首版视觉只评估 Agent 记录的 `visual_finding` 文本，不评估原始图片忠实度。
- 不可回答 case 的 Context Precision/Recall 与首版 Faithfulness 固定为
  `not_applicable`，不以 0 分代替；正确拒答单独统计。
- 拒答判定使用纯语义 rubric（`semantic-refusal-rubric.v3`）：不可答题对题目本身
  持否定，或拒绝给出有证据支持的判断，都算正确拒答；可答题只有整体拒绝且没有
  实质结论时才判为误拒（`answerable-refusal-rubric.v1`），正文讨论“不确定性”
  等概念不属于误拒。
- N/A、Agent failure、score error 不进入数值均值。
- 低分、部分失败、评分失败都原样报告，不过滤、不重写。

---
labels:
  - confirmed
  - roadmap-to-demo
---

# Ragas Agent 评测接入执行计划

> 日期：2026-08-08  
> 依据：[Ragas Agent 评测接入规范](../spec/ragas-agent-evaluation-spec-zh.md)  
> 当前状态：已确认（OpenCode Go 接入修订，2026-08-08）。S0-S5 代码与契约测试已完成；S6 真实 4-case smoke 已
> 跑通（run `ragas-20260808T134759Z-6fff4f5d`，2026-08-08，部分通过，见 S6）；S7 补漏采集/评分已实现
> （同一 run 重跑只补未完成与失败题，2026-08-09，见 S7）；115-case baseline 待执行。

## 1. 计划目标

在不改变现有 Agent 行为、Gateway 合同、PageIndex HTTP API、Prompt、研究循环、`TurnResult` 或默认
数据库的前提下，打通一条可复现的离线评测 Demo：

```text
reference/test gold
      │（仅 collect 读取 id/question）
      ▼
隔离 PageIndex + 隔离 Agent Gateway ──► completed Attempt checkpoint
                                      │
                                      ▼
                            实际 Observation 投影
                                      │
gold（仅 score 读取） ────────────────┘
                                      ▼
                  Ragas 0.4.3 指标 + 逐 case JSONL + 分层报告
```

首个 Demo 要回答的是“评测链路是否真实、隔离、可恢复并能产生 Ragas 结果”，不是在 baseline 前设定质量
门槛。低分、Agent 失败和评分失败都必须原样报告。

## 2. 执行前提与不可变边界

### 2.1 执行前提

1. `docs/spec/ragas-agent-evaluation-spec-zh.md` 已确认；实现不得改变其中的范围、指标语义和隔离边界。
2. 真实 smoke 需要可用的 PageIndex 解析/检索能力、Agent 模型凭据和独立的 Ragas 评审模型。
3. 评测输入是 `reference/test/rag_eval_llm_adjudicated_gold_115.json`，115 条用例，97 条可回答、18 条不可
   回答；corpus 是 manifest 声明的 10 篇 PDF。
4. 默认环境是 Windows + Python 3.12 + `uv`；长任务和产物统一写入 `.local/`。

### 2.2 必须保持的边界

- `pageindex_agent/`、`index_tree/`、`pageindex_environment/` 的生产模块不导入 Ragas。
- 不修改 Agent Prompt、工具 schema、研究预算、答案格式、citation 生成逻辑、Gateway DTO/API 或 PageIndex
  contract。
- collect 进程不能加载 `gold`、manifest 的答案属性、claims、evidence quote、paper/page locator 或
  `why_unanswerable`；它只能获得 `case_id` 和 `input.question_zh`。
- 每个 case 新建 conversation，scope 固定为全量 10 个当前 `DocumentRef`，不能按 gold 缩小范围。
- retrieved contexts 只能来自同一 `attempt_id` 的最终已完成 checkpoint 中的真实 Observation，禁止用 gold、
  citation preview、PageIndex trace 或重新读取 PDF 代替。
- Ragas 依赖只放在新的 `evaluation` dependency group；默认安装和默认 Agent 启动路径不加载它。
- `evaluation` 是按需 CLI，不是常驻服务；不增加生产 `RAGAS_EVAL_ENABLED` 分支或 Gateway 开关。普通 Agent
  启动不调用评测命令即等价于关闭评测。
- 任何需要修改 checkpoint 公共合同、增加 evaluator-only API、改变 PageIndex 边界或调整验收语义的情况，暂停并
  请求重新确认。

## 3. 目标模块与依赖方向

新增离线评测模块，不反向依赖 Agent 内部实现；collect 通过 HTTP，checkpoint 读取器只依赖既有 SQLite 数据
格式，score 不要求 Agent/PageIndex 服务运行。

```text
evaluation.cli
 ├─ evaluation.dataset       （schema、hash、gold/输入权限隔离）
 ├─ evaluation.isolation     （临时 workspace、DB、端口、子进程）
 ├─ evaluation.gateway_client（现有 Gateway HTTP 合同）
 ├─ evaluation.checkpoint_projection（Attempt -> Observation）
 ├─ evaluation.collector     （串行 case、恢复、追加式产物）
 ├─ evaluation.evaluator_provider（OpenCode Go preflight、client、模型指纹）
 ├─ evaluation.scorer        （Ragas 0.4.3，lazy import）
 └─ evaluation.report        （逐 case、macro、分层、运行指标）
```

拟新增文件：

- `evaluation/__init__.py`
- `evaluation/cli.py`
- `evaluation/config.py`
- `evaluation/dataset.py`
- `evaluation/isolation.py`
- `evaluation/gateway_client.py`
- `evaluation/checkpoint_projection.py`
- `evaluation/collector.py`
- `evaluation/evaluator_provider.py`
- `evaluation/scorer.py`
- `evaluation/report.py`
- `evaluation/llms.py`（协议感知的 Instructor judge LLM，分发 chat/responses/messages）
- `config/ragas-evaluation.toml`（可提交，评测 profile 和非秘密参数）
- `.env.evaluation.example`（可提交，只声明变量名和空值）
- `tests/evaluation/conftest.py`
- `tests/evaluation/test_config.py`
- `tests/evaluation/test_dataset_contract.py`
- `tests/evaluation/test_gateway_collection.py`
- `tests/evaluation/test_checkpoint_projection.py`
- `tests/evaluation/test_scoring.py`
- `tests/evaluation/test_reporting.py`
- `tests/evaluation/test_evaluator_protocol.py`
- `tests/evaluation/test_isolation.py`
- `tests/evaluation/test_llms.py`
- `tests/evaluation/test_default_path_regression.py`
- `scripts/run_ragas_eval.ps1`（仅作 Windows 薄封装，不包含业务逻辑）

需要修改的现有文件仅限：

- `pyproject.toml`：增加 `evaluation = ["ragas==0.4.3", "anthropic>=0.39,<1", "langchain-community>=0.3.20,<0.4"]`
  dependency group；补齐现代 `InstructorBaseRagasLLM`、三协议 SDK client 和 Instructor adapter 所需的最小适配
  依赖（langchain-community 必须 <0.4，因为 ragas 0.4.3 仍导入其 vertexai 模块）。项目已有 `openai`；首版四项
  指标不增加 embedding 依赖。
- `uv.lock`：由 `uv sync --group evaluation` 生成并审阅，只接受 Ragas 及其锁定传递依赖变化。
- `.gitignore`：现有 `.env.*` 已覆盖本地 `.env.evaluation`；保留 `.env.evaluation.example` 的提交例外，禁止
  提交真实评测密钥。
- `README.md` 或新增 `docs/ragas-agent-evaluation.md`：加入运行说明、产物说明和限制，不修改生产启动说明。

## 4. 统一数据合同

### 4.1 评测配置合同

`evaluation.config` 使用 Python 3.12 标准库 `tomllib` 读取一个可提交的评测 TOML，并使用项目已有
`python-dotenv` 显式读取本地评测 env。二者只服务 `evaluation` CLI，不复用或修改 `config/agent.toml`、
`.env.local` 或生产 settings：

```toml
active_profile = "opencode_go_smoke"

[profiles.opencode_go_baseline]
model = "deepseek-v4-pro"
credential_env = "OPENCODE_GO_API_KEY"
judge_tier = "baseline"

[profiles.opencode_go_smoke]
model = "deepseek-v4-flash"
credential_env = "OPENCODE_GO_API_KEY"
judge_tier = "budget-smoke"

[profiles.opencode_go_responses]
model = "gpt-5.6-luna"           # 自动推断 responses
credential_env = "OPENCODE_GO_API_KEY"
judge_tier = "baseline"

[profiles.opencode_go_messages]
model = "qwen3.7-max"            # 自动推断 messages
credential_env = "OPENCODE_GO_API_KEY"
judge_tier = "baseline"

[profiles.opencode_go_mimo]
model = "mimo-v2.5-pro"
credential_env = "OPENCODE_GO_API_KEY"
judge_tier = "baseline"

[profiles.openai_reference]
provider_id = "openai"
wire_api = "chat_completions"    # gpt-4o-mini 不在 Go 模型目录，必须显式指定
base_url = "https://api.openai.com/v1"
model = "gpt-4o-mini"
credential_env = "OPENAI_EVAL_API_KEY"
judge_tier = "reference"
```

所有 Go profile 未写的字段使用默认值：`provider_id="opencode-go"`、`ragas_provider="openai"`、
`adapter="instructor"`、`wire_api="auto"`、`base_url="https://opencode.ai/zen/go/v1"`；每个 profile 还可带
`[runtime]` 表（`temperature`/`max_tokens`/`request_timeout_seconds`/`max_concurrency`/`provider_retries`，
默认 `0.0/不限/120/2/2`；`max_tokens` 缺省不限制，chat/responses 协议不传该参数，Anthropic Messages
协议必须传、回退 8192）。

本地 `.env.evaluation` 只保存秘密：

```dotenv
OPENCODE_GO_API_KEY=
OPENAI_EVAL_API_KEY=
```

实现规则：

- `provider_id` 是审计用业务供应商身份；`ragas_provider` 是 Ragas adapter 协议身份。OpenCode Go 使用
  `provider_id="opencode-go"`，但 Chat Completions 兼容路径使用 `ragas_provider="openai"`。
- `wire_api` 默认 `auto`，按模型名从 Go 模型目录自动推断：`glm-5.2/5.1`、`kimi-*`、`deepseek-v4-*`、
  `mimo-*`、`hy3`、`grok-4.5` → `chat_completions`；`gpt-5.6-luna/sol/terra` → `responses`；
  `minimax-*`、`qwen3.*-max/plus` → `messages`。未收录模型且未显式指定 `wire_api` 时 preflight 明确报错，
  不静默选择协议。模型使用 API 裸 ID，例如 `deepseek-v4-pro`，不能传 OpenCode 配置形式
  `opencode-go/deepseek-v4-pro`。
- 三条 wire 协议统一走 Instructor 结构化适配：`chat_completions`/`responses` 使用 `AsyncOpenAI` +
  `instructor.from_openai`（Mode.JSON / Mode.RESPONSES_TOOLS），`messages` 使用 `AsyncAnthropic` +
  `instructor.from_anthropic`（Mode.JSON，Go 网关拒绝 tool_choice）。`kimi-*`、`grok-4.5` 要求
  `temperature=1`，scorer 会强制覆盖。
- `credential_env` 只能是环境变量名，TOML 禁止 `api_key`、token 或任意 credential value 字段；Pydantic 配置模型
  使用 `extra="forbid"`，遇到未知字段、未知 profile、空 URL/model 或协议不匹配立即失败。
- CLI 配置优先级为：显式的非秘密 CLI override > 选中 TOML profile > 程序默认值。密钥优先级为已存在的进程
  环境变量 > 显式 `--env-file`；env 文件不覆盖进程环境。禁止通过 CLI 直接传 API key，避免 shell history 泄漏。
- 默认配置路径为 `config/ragas-evaluation.toml`；默认不加载任何 env 文件。真实调用必须显式传
  `--env-file .env.evaluation`，或预先设置 `credential_env` 指向的进程环境变量。
- run manifest 记录 profile、provider ID、Ragas provider、adapter、wire API、规范化 base URL、model、judge tier、
  runtime 参数和 credential env 名称；绝不记录密钥值或 env 文件内容。日志只能报告 key 是否存在。
- `.env.evaluation` 是本地必要秘密，保留但不提交；`.env.evaluation.example` 是可提交模板；运行产物继续进入
  `.local/`。评测关闭不需要删除 TOML/env，也不改变 Agent 启动行为。

### 4.2 collect 侧对象

`dataset.py` 定义严格 Pydantic/TypedDict（具体实现沿用项目现有 Pydantic 风格）：

- `CaseInput`：`case_id`、`question_zh`；只从 `id` 和 `input.question_zh` 投影，拒绝空值和重复 ID。
- `CorpusDocument`：manifest 的 PDF 路径、paper ID、SHA-256；只在隔离导入前由 corpus loader 读取，不能传给
  单 case Agent prompt。
- `RunManifest`：run ID、协议版本、数据集/corpus hash、Git revision、Agent/Ragas 评审模型指纹、端口、
  隔离路径、case filter、超时、重试和并发参数、开始/结束时间、失败摘要；禁止写入 API key。
- `CollectedCase`：case/question、conversation/turn/attempt ID、Gateway 终态、`outcome`、`research_status`、
  `assistant_content`、公开 citations/answer blocks、耗时、失败 envelope、checkpoint digest/revision、
  `retrieved_contexts` 和 `retrieved_context_ids`。不允许出现 gold 字段或 gold 文本。

每条 case 记录都包含 `record_status`：`completed`、`agent_failure`、`evidence_unavailable` 或
`collection_error`；不要将异常伪装为 `completed`。

### 4.3 score 侧对象

- `GoldCase`：只在 score 阶段读取完整 `gold`，包括 `answerability`、`reference_answer_zh`、claims 和 evidence
  sets。
- `ScoreInputs`：统一持有 `user_input`、`response`、`reference`、`retrieved_contexts`；scorer 根据各指标合同只
  选择允许的参数调用 `ascore(...)`，不把它作为四项指标共享的无差别 kwargs。
- `gold_evidence_contexts`：按 gold evidence set 和 evidence 原顺序保留 quote、paper、page、evidence type 和
  supports-claims，仅用于审计、分层和人工排查，不传入四项 Ragas metric。
- `MetricValue`：`value`（数值）或 `status`=`not_applicable|score_error|agent_failure`，并保留 Ragas reason/trace
  （provider 提供时）。
- `ScoredCase`：采集事实、gold 审计投影、逐指标值、正确拒答、citation locator 命中、评分耗时和错误分类。

多个 evidence set 全部按 gold 原结构和原顺序保留，不合并、不去重，也不按 Agent 结果挑选最有利 set。首版四项
指标统一使用 `reference_answer_zh`，因此不存在 evidence-set 评分归并。

## 5. 纵向实施切片

### S0：评测骨架、数据校验和空运行

**目标**：在没有 Ragas、Agent 或 PageIndex 进程的情况下证明数据合同和 CLI 入口可用。

**实施任务**：

1. 创建 `evaluation/` 包和 `python -m evaluation.cli` 入口，子命令为 `preflight`、`collect`、`score`、`run`；
   只有 `preflight` 和 `score` lazy import Ragas。
2. 实现 `config/ragas-evaluation.toml` 的严格 profile 解析、`--profile` 选择、非秘密 override 优先级和显式
   `--env-file` 加载；启动前拒绝 TOML 内秘密值、未知字段和协议组合错误。
3. 实现数据集 schema 校验、manifest/corpus hash 校验、case ID 过滤和输入投影。
4. 实现 run identity：默认 `ragas-<UTC timestamp>-<random suffix>`，禁止覆盖既有 run 目录。
5. 将所有输出默认定向到 `.local/artifacts/ragas/<run_id>/`，运行时状态定向到 `.local/runtime/ragas/<run_id>/`，
   临时服务 workspace 定向到 `.local/scratch/ragas/<run_id>/`。
6. 写 `--dry-run`：输出 case 数、10 个 corpus 文件、hash、隔离路径和脱敏后的选中 profile，但不启动服务、不调用模型。

**验收证据**：

- `pytest tests/evaluation/test_dataset_contract.py` 通过，验证 115/97/18、manifest hash、重复 ID 和空问题。
- `pytest tests/evaluation/test_config.py` 通过，验证 profile 选择、优先级、env 不覆盖进程环境、秘密字段拒绝、
  协议组合拒绝和 manifest 脱敏。
- dry-run 只输出 `case_id/question_zh` 投影，捕获对象中不存在 `gold/reference_answer/claims/quote_en`。
- 默认 Agent 模块 import 后 `ragas` 不在 `sys.modules`；默认 `uv run --frozen --no-sync pytest tests/` 不受影响。

**依赖/回滚**：无外部依赖；失败时删除新增 `evaluation/` 和本切片测试即可，不触碰现有代码和本地数据。

### S1：隔离运行编排和 Gateway 采集主路径

**目标**：真实调用现有 Gateway，完成一条 case，并保证全量 corpus scope 与生产环境隔离。

**实施任务**：

1. `isolation.py` 选择空闲 localhost 端口并创建受限目录；启动 PageIndex backend 和 Agent Gateway 子进程。
2. 生成 run-specific Agent TOML（从 `config/agent.toml` 读取，只覆写 `storage.sqlite_path` 和
   `pageindex.base_url`），生成仅含隔离路径的 Agent eval env（`PAGEINDEX_WORKSPACE`、`PAGEINDEX_SESSION_DB`、
   `PAGEINDEX_AGENT_CONFIG`）。评测 provider TOML/env 不注入 Agent 子进程，避免评审 key 或评审 profile 进入被测
   Agent 上下文。
3. 通过 PageIndex HTTP 上传 manifest 声明的 10 篇 PDF，校验每个响应 revision；一次 run 只导入一次，并保存
   `paper_id -> doc_id/revision` 映射。
4. `gateway_client.py` 依次执行：创建 conversation、PUT 全量 scope、POST question、轮询 GET turn 直到
   `completed`/`error`/明确失败终态；所有请求设 connect/read/overall timeout。
5. Agent case 串行执行；上一条未进入稳定终态时不启动下一条。command ID 由 run/case 派生并记录，避免重试
   误创建重复 turn。
6. 支持 `--case-id`/`--case-id-file`/显式 `--limit` 过滤，过滤条件写入 manifest；不根据 gold 属性调整超时、scope、
   预算或重试。

**验收证据**：

- 假 Gateway 测试捕获的 POST body 只有 question 和 command ID，scope 始终为 10 个文档；不同 case 的
  conversation ID 不相同。
- 真实单 case 产出完整 turn/attempt/status/timing 记录；超时形成 `agent_failure`，不保存为成功。
- 进程退出后默认 `.local/runtime/agent/agent.db`、默认 `workspace/` 和默认 session DB hash 不变。

**依赖/回滚**：依赖 S0；若外部服务无法启动，保留明确 `unknown`/`collection_error` 产物，停止该 run，不修改
  默认配置。孤立子进程必须由 context manager 清理，禁止删除用户已有 workspace。

### S2：完成态 checkpoint 与真实 Observation 投影

**目标**：从完成 Attempt 的同一 checkpoint 读取 Ragas 所需 context，排除导航和占位状态。

**实施任务**：

1. `checkpoint_projection.py` 打开隔离 Agent SQLite 为只读，按 `attempt_id` 读取最新 checkpoint；校验 checkpoint
   schema、digest、turn/attempt 归属、revision fingerprint 和 `ResearchCheckpointState`。
2. 从 `state.observations` 保留创建顺序。仅接受 `markdown_lines`、`pdf_page`、`visual_finding`。
3. 文本 Observation 保留原文（只做无损换行规范化）；visual finding 保留 finding 文本、父 observation locator、
   `visual_finding_text` 标记；排除 `rendered_page`、`asset` 占位正文、`search_result_set`、`pageindex`、Handle、
   locator、tree summary、continuation 和模型判断。
4. 输出 `retrieved_contexts`（文本列表）和 `retrieved_context_ids`，附带 source kind/ref、document revision、
   observation ID 审计信息。
5. checkpoint 缺失、digest/attempt/revision 不合法或没有可验证 Observation 时返回
   `evidence_unavailable`，绝不回退到 citation preview、PDF 或 gold。

**验收证据**：

- 使用临时 SQLite 和真实 serializer 构造 checkpoint，断言顺序、类型过滤、visual parent locator 和无损文本。
- 针对 digest、schema、attempt mismatch、revision mismatch、空 Observation 的测试都得到可定位错误。
- 同一 case 的 context ID 能与 checkpoint 中 Observation ID 一一对应。

**依赖/回滚**：依赖 S1 产生的 attempt；不修改 checkpoint serializer。若发现现有 checkpoint 不足以提供 Observation，
停止并请求“是否变更 checkpoint 合同”的人工判断，不预建新 API。

### S3：OpenCode Go preflight 和 Ragas 0.4.3 评分适配

**目标**：对不可变采集产物运行真实 Ragas 指标，评分失败可独立重试。

**实施任务**：

1. 增加 evaluation dependency group 并锁定 `ragas==0.4.3`、`anthropic>=0.39,<1`、
   `langchain-community>=0.3.20,<0.4`（ragas 0.4.3 导入 `langchain_community.chat_models.vertexai`，0.4.x 已移除
   该模块）；使用 `uv sync --group evaluation` 更新 `uv.lock`，默认 `uv sync --dev` 不安装该组。`openai` 已是
   项目依赖。
2. `evaluator_provider.py` 只在 `preflight`/`score` 加载 Ragas，读取已解析 profile 和其 `credential_env`；默认
   base URL 为 `https://opencode.ai/zen/go/v1`。`budget-smoke` 模型为 `deepseek-v4-flash`，正式 `baseline` 默认
   模型为 `deepseek-v4-pro`。wire 协议按 `wire_api=auto` 从模型名推断（规则见 4.1）；未收录模型且未显式指定
   `wire_api` 时 preflight 明确报错。
3. preflight 先做静态校验，再按解析后的协议创建 SDK client 并包装 Instructor（chat/responses 走
   `AsyncOpenAI` + `instructor.from_openai`，messages 走 `AsyncAnthropic` + `instructor.from_anthropic`），对最小
   Pydantic response model 发一次真实结构化请求；校验认证、模型 ID、超时和结构化返回。preflight 失败时
   `run` 在采集前退出，`collect` 仍可独立运行但不能声称可评分。
4. `scorer.py` 内部 lazy import 0.4.3 collections-based metrics；`evaluation/llms.py` 实现协议感知的
   `RagasProtocolLLM(InstructorBaseRagasLLM)` 子类（`build_protocol_llm`），统一走 Instructor v2 的
   `.create(messages=..., response_model=...)` 入口并分发到 chat/responses/messages；`llm_factory` 硬编码
   chat.completions，不满足三协议需求。禁止使用 legacy wrapper，也禁止在 `evaluation.__init__`、Agent bootstrap
   或 Gateway import 时加载 Ragas。
5. 可回答 case 启用并按以下独立合同调用：

   ```python
   await factual_correctness.ascore(response=response, reference=reference)
   await faithfulness.ascore(
       user_input=user_input,
       response=response,
       retrieved_contexts=retrieved_contexts,
   )
   await context_precision.ascore(
       user_input=user_input,
       reference=reference,
       retrieved_contexts=retrieved_contexts,
   )
   await context_recall.ascore(
       user_input=user_input,
       reference=reference,
       retrieved_contexts=retrieved_contexts,
   )
   ```

   `FactualCorrectness` 固定 `mode="f1"`。评审 LLM、metric 参数、端点协议、profile 和并发上限从 CLI/config 注入
   并写入 manifest；首版四项指标不创建 embedding adapter。`MetricResult.value` 只能接受有限的 0..1 数值。
6. 不可回答 case 使用固定拒答 reference（例如“根据当前语料无法确定该问题的答案。”）评估 Factual Correctness；
   Context Precision/Recall 和首版 Faithfulness 固定为 `not_applicable`，不转换为 0。
7. 评分异常、超时、provider rate limit 或结构化解析错误记录为 `score_error`，逐 case 保存异常类型、安全消息、
   重试次数；不对结构化失败做自由文本正则 fallback，也不重新执行 Agent。
8. 评分调用数必须作为成本闸门记录：Factual F1 至少包含双向 claim decomposition/NLI，Faithfulness 包含 statement
   generation/NLI，Context Precision 按 context 数量增加调用。默认 Ragas 并发 2、单指标 retry 2，超过显式预算时
   停止并保留已完成分数。
9. 每个 score run 读取现有 `cases.jsonl` 和 gold，校验 run/dataset hash；只追加/发布新的 score 产物，不覆盖原始采集。

**验收证据**：

- fake evaluator 返回数值/reason/异常三种结果，逐 case 状态分别为 numeric、`score_error`、`not_applicable`。
- score-only 重跑的 spy Gateway 请求数为 0，输入内容来自既有采集 JSONL。
- 四个适用 Ragas 指标均有逐 case 原始值和有效样本数；N/A、Agent failure、score error 不进入均值。

**依赖/回滚**：依赖 S2 和 Ragas 评审 provider；Ragas API 变动只允许在 `scorer.py` adapter 内修复，不扩散到 Agent。
若 provider 不可用，交付状态为 `unknown`，保留采集结果供以后 score 重试。

### S4：报告、恢复和分层诊断

**目标**：长任务可中断续跑，结果可按质量和运行因素定位。

**实施任务**：

1. `report.py` 生成逐 case JSONL、`summary.json` 和人类可读 `report.md`；结果追加发布，使用临时文件 + `os.replace`
   原子写入，恢复时忽略不完整尾记录。
2. 采集恢复：已完成（`completed`）case 跳过；失败与证据不可用 case 在 S7 补漏时重新采集；不得在同一 run
   自动重跑已完成 case。
3. 评分恢复：已有相同协议指纹和样本 hash 的有效分数跳过；缺失/占位/`score_error` 记录在 S7 补漏时重评；
   不触发 Agent。
4. 汇总 macro 仅统计 numeric metric，显示 valid/N/A/score_error/agent_failure 数量；同时报告 completion rate、
   正确/错误拒答率、failure 分类、citation locator 命中、P50/P95 latency。
5. 至少生成 answerability、single/cross-paper、paper ID、evidence type 四类分层；多 evidence type case 可进入多个
   分组，但总 macro 只计一次。
6. 记录代码/数据/模型/协议指纹和参数，报告限制：首版视觉只评估 visual finding 文本，不评估原始图片忠实度。

**验收证据**：

- 人工截断 JSONL 后恢复不会丢失已发布 case，也不会重复发送已完成 case。
- 分层样本计数与 115 条 gold 统计一致；unanswerable retrieval 指标显示 N/A 而非 0。
- P50/P95、失败分类和有效评分样本数能从逐 case 结果重算并一致。

**依赖/回滚**：依赖 S1-S3；报告格式变化提升 `evaluation_protocol_version`，不覆盖旧 run。

### S5：自动化契约测试与默认路径回归

**目标**：在真实付费 smoke 前锁住最容易使结论失真的边界。

**实施任务**：

1. `test_dataset_contract.py`：schema、统计、hash、过滤和输入防泄漏。
2. `test_gateway_collection.py`：HTTP body、全 corpus scope、新 conversation、终态轮询、超时和失败 envelope。
3. `test_checkpoint_projection.py`：serializer 往返、digest/schema/attempt/revision 校验、Observation 过滤和顺序。
4. `test_scoring.py`：四项 metric kwargs 白名单、现代 InstructorLLM adapter、unanswerable N/A、reason/trace、
   score error、score-only retry；断言 gold evidence/locator 不进入 metric kwargs。
5. `test_reporting.py`：macro/分层、多类型归组、恢复去重、追加式发布和 manifest 指纹。
6. `test_evaluator_protocol.py`：wire 协议推断、模型 override 切换协议和静态 preflight 拒绝未知模型。
7. `test_isolation.py`：空闲端口选择、run-specific Agent TOML 覆写和默认生产路径复用拒绝。
8. `test_llms.py`：三协议下 SDK client、Instructor mode 和 request kwargs 的分发契约。
9. `test_default_path_regression.py`：导入 `pageindex_agent.gateway.app`、`pageindex_agent.bootstrap`、
   `index_tree.api.app` 后 Ragas 不在 `sys.modules`；默认 Agent 配置不要求评测环境变量。

**验收证据**：

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"
$env:PYTEST_ADDOPTS = "--basetemp=.local/runtime/pytest/evaluation-contract -p no:cacheprovider"
uv run --frozen --no-sync pytest tests/evaluation -q
uv run --frozen --no-sync pytest tests/pageindex_agent tests/backend -q
uv run --frozen --no-sync ruff check evaluation tests/evaluation
```

**依赖/回滚**：测试只使用 fake Gateway、fake checkpoint、fake scorer/provider；不得调用真实付费模型。

### S6：真实 4-case smoke 与 115-case baseline

**目标**：获得 Spec 定义的真实主路径证据并建立首个可比较 baseline。

**默认 smoke 集**（操作者可显式替换，ID 写入 manifest）：

| Case | 覆盖 |
| --- | --- |
| `Q0001` | 单论文、普通文本证据 |
| `Q0085` | 跨论文、图/文本证据 |
| `Q0103` | 不可回答、正确拒答 |
| `Q0010` | 单论文、公式/文本证据 |

**实施任务**：

1. 先执行一次 `preflight`，确认 OpenCode Go key、Chat Completions 协议、模型 ID 和 Instructor structured output；
   preflight 失败时不启动 4-case Agent 采集。
2. smoke 前记录默认 `workspace/`、默认 Agent SQLite、默认 PageIndex session DB 的文件指纹和目录清单。
3. 执行 `collect --case-id Q0001 --case-id Q0085 --case-id Q0103 --case-id Q0010`，确认 10 文档 scope、真实
   checkpoint Observation 和四个适用指标。
4. smoke 成功后执行完整 `collect` 115 条；Agent 严格串行。
5. 完成采集后停止 Agent/PageIndex 进程，再执行独立 `score`；Ragas 并发默认 2、单指标 provider retry 默认 2。
6. 重新计算报告并与逐 case JSONL 交叉核对；保存命令、版本、模型和失败摘要。
7. 比较前后默认状态指纹；任何改变都标记失败并停止声称“隔离通过”。

**建议命令**：

```powershell
uv sync --frozen --group evaluation
uv run --frozen --group evaluation python -m evaluation.cli preflight `
  --config config/ragas-evaluation.toml `
  --env-file .env.evaluation `
  --profile opencode_go_smoke

uv run --frozen --group evaluation python -m evaluation.cli collect `
  --dataset reference/test/rag_eval_llm_adjudicated_gold_115.json `
  --manifest reference/test/rag_eval_llm_adjudicated_gold_115_manifest.json `
  --corpus-root reference/test/paper `
  --case-id Q0001 --case-id Q0085 --case-id Q0103 --case-id Q0010 `
  --output-root .local/artifacts/ragas

uv run --frozen --group evaluation python -m evaluation.cli score `
  --config config/ragas-evaluation.toml `
  --env-file .env.evaluation `
  --run .local/artifacts/ragas/<run_id> `
  --profile opencode_go_smoke
```

上述 4-case 命令属于 `budget-smoke`。完整 115-case baseline 将 `--evaluator-model` 固定为
`deepseek-v4-pro`；若显式使用 Flash，manifest/report 标记 `judge_tier=budget`，不与 Pro baseline 合并比较。

**执行记录（2026-08-08，run `ragas-20260808T134759Z-6fff4f5d`）**：

- 4/4 case 采集完成（每 case 新会话、严格串行）；语料工作空间复用生效，未重复上传/解析 PDF。
- Ragas 指标（不限制 judge max_tokens 复测）：context_recall 1.0、context_precision 0.8789、
  factual_correctness 0.1975（`mode="f1"`，逐 case 0.0/0.5/0.29/0.0）、faithfulness 0.8498（3/3 有效，0
  score_error）。首测 faithfulness 3/4 报 `IncompleteOutputException`，根因是 judge `max_tokens=2048` 截断
  结构化输出；改为不限制后全部恢复。
- unanswerable 规则：Q0103 未拒答（`correct_refusal=0`，agent 给出了“不必然”式论证答案），按设计记为
  wrong_refusal。
- 结论：链路与隔离成立；正式 baseline 建议用 `deepseek-v4-pro` 复跑。

评测关闭/停止：不启动 `evaluation.cli` 即关闭；运行中按 `Ctrl+C`，由隔离编排器清理子进程并保留已发布结果。
只有显式 `--keep-services` 调试时才保留服务，此时用 run manifest 的 PID 清单停止，不能依赖固定端口或手工删除目录。

完整 baseline 使用同样命令但不带 case filter；它是显式付费操作，不加入默认 pytest 或 CI。

**验收状态**：

- **通过**：4-case smoke 真实完成；适用 Ragas 指标逐 case 可读；unanswerable 规则正确；隔离指纹不变；自动化和
  既有测试通过。
- **部分通过**：采集和至少 Factual Correctness 可用，但真实 Observation 或一个以上 context 指标未成立；报告
  必须明确缩小结论。
- **未知**：外部 provider、凭据、解析器或 corpus 不可用，不能把未运行报告解释为质量结论。
- **失败**：gold 泄漏、scope 被 gold 引导、替代 context 冒充真实 Observation、生产状态被污染或 Ragas 结果被
  过滤/改写。

**2026-08-08 4-case smoke 验收：通过**（4/4 采集、四项指标复测 0 score_error；隔离指纹与既有测试通过；
unanswerable 规则生效但 Q0103 未拒答，属于 agent 拒答策略问题，不影响链路验收）。

### S7：补漏采集与评分（fill）

**目标**：一体化 `run` 中途失败/中断后，重跑同一个 run 只补未完成的题，最终得到全量采集 + 全量评分；
不重跑已完成成功题，不覆盖已成功的答案与有效分数。

**实施任务**：

1. 采集补漏（`collector.py`）：resume 跳过条件从“完整终态”收窄为 `record_status == "completed"`；
   `agent_failure` / `collection_error` / `evidence_unavailable` 与从未跑到的 case 一律重新采集。
   `cases.jsonl` 保持追加式，新记录按 case_id 取最后一条覆盖旧失败记录（旧行保留用于审计）。
2. 评分补漏（`scorer.py`）：非 overwrite 模式由“无分数才评”改为“缺失、占位（`agent_failure` /
   `collection_error` / `evidence_unavailable`）、指标不完整或含 `score_error` 的记录才重评”；
   有效数值/N/A 记录保留。`scores.jsonl` 合并后原子替换（temp + `os.replace`），替换前备份
   `scores.legacy.jsonl`，报告不再出现重复 case 计数。
3. 入口不变：`-Step Full -RunId <同一 run>` 即“preflight + 采集补漏 + 评分补漏”；也可
   `Resume`（只补采集）+ `ScoreOnly`（只补评分）。无需新命令或开关。
4. 测试与文档：collector/scorer 补漏契约测试；spec 采集执行语义与评分恢复小节同步。

**验收证据**：

- 失败/evidence_unavailable/从未采集的 case 重跑同一 run 时重新采集；completed case 不重发。
- 补漏评分只重评占位/错误记录，有效分数文件内容不变；合并后无重复 case，`scores.legacy.jsonl` 备份存在。
- `tests/evaluation`、`tests/pageindex_agent tests/backend`、ruff 全绿。

## 6. CLI 与运行参数合同

运行公共参数：`--run-id`、`--output-root`、`--case-id`（可重复）、`--case-id-file`、`--limit`、
`--case-timeout-seconds`、`--log-root`、`--keep-services`（仅调试时显式开启）。评审相关命令另接受 `--config`
（默认 `config/ragas-evaluation.toml`）、`--profile`（默认取 TOML `active_profile`）和 `--env-file`（默认不加载）。
所有命令禁止 `--api-key`。

`collect` 参数：dataset、manifest、corpus root、Agent/Gateway URL（或 `--launch-isolated`）、服务启动超时、
Agent profile、轮询间隔。默认 `--launch-isolated`，显式传入外部 URL 时必须要求操作者确认非默认路径且仍拒绝
连接默认 DB/workspace。独立 `collect` 不加载评测 TOML、`.env.evaluation` 或 Ragas；组合式 `run` 在 preflight
校验评审 profile 后，仍只向 collect 传递采集参数，不传评审 key。

`preflight` 默认从选中 profile 读取供应商、Ragas provider、adapter、wire API、端点、模型、credential env 和
timeout；允许 `--evaluator-model`、`--base-url`、`--request-timeout-seconds` 作为非秘密 override。它只调用一次最小
结构化 probe，不启动 Agent。

`score` 参数：run 目录、metric 参数 JSON、`--only-case`、`--overwrite-score`（默认 false），以及可选的非秘密
模型/base URL/最大并发/provider retry override。默认使用 run manifest 冻结的 profile fingerprint；override 导致
新的 score protocol fingerprint，不能覆盖或混入旧分数。score 失败返回非零，但保留已生成的逐 case 结果。

`run` 只是按顺序调用 preflight、collect、score；collect 和 score 仍使用不同 loader 权限和不可变产物，不在一个
函数里把 gold 传给 Agent。preflight 必须在启动 Agent 采集前完成。

关闭和恢复：不启动 `evaluation.cli` 即关闭；采集运行中按 `Ctrl+C`，隔离编排器清理子进程并保留已发布结果。
同一个 run 重跑即“补漏”：只跳过 `completed` 的采集记录，失败/证据不可用/未跑到的 case 重新采集，追加到
`cases.jsonl`；score 补漏只重评缺失、占位或含 `score_error` 的记录，其余有效分数保留，合并后原子替换
`scores.jsonl`（替换前备份 `scores.legacy.jsonl`）。score 单独重试不触发 Gateway。仅显式 `--keep-services`
调试时保留服务，停止时使用 run manifest 的 PID 清单。

## 7. 验证命令总表

| 阶段 | 命令 | 证据 |
| --- | --- | --- |
| 静态/契约 | `uv run --frozen --no-sync ruff check evaluation tests/evaluation` | 无 lint 错误 |
| 评测测试 | `uv run --frozen --group evaluation pytest tests/evaluation -q` | 输入、checkpoint、评分、报告合同 |
| 既有回归 | `uv run --frozen --no-sync pytest tests/ -q` | Agent/PageIndex 现有行为未回归 |
| 空运行 | `... evaluation.cli collect --dry-run ...` | case/corpus/hash，无服务调用 |
| 真实 smoke | `... evaluation.cli run --case-id ...` | 4 条逐 case 真实记录和 Ragas 值 |
| 完整 baseline | 同 smoke 命令去掉 filter | 115 条结果、分层报告、失败摘要 |
| 默认状态 | 前后目录/hash 比较脚本 | 默认 workspace/DB/session 未改变 |

统一验证入口（S5 完成后新增或扩展）：`scripts/run_ragas_eval.ps1 -Preflight`、`-Smoke`、`-Full`、`-ScoreOnly`
和 `-Resume`。`-ScoreOnly`/`-Resume` 必须显式给出 run ID；脚本只负责创建 `.local` 路径、设置
`UV_CACHE_DIR/PYTEST_ADDOPTS/PYTHONDONTWRITEBYTECODE` 和调用 Python CLI，不实现评测逻辑。默认没有后台进程，
因此不提供普通 `-Stop`；只有 `--keep-services` 调试模式才按 manifest PID 停止。

## 8. 风险、回滚和停止条件

| 风险 | 影响 | 处置 |
| --- | --- | --- |
| Ragas 0.4.3 API/adapter 不匹配 | score 无法运行 | 只在 scorer adapter 内修复；锁版本和 import contract，不能改 Agent |
| checkpoint 缺 Observation 或 digest 失效 | Faithfulness/context 指标不可信 | 标记 `evidence_unavailable`，禁止 fallback；请求 checkpoint 边界判断 |
| Provider 超时/限流 | 长跑中断或成本增加 | 有界重试、串行 Agent、Ragas 并发 2、追加产物和 score-only resume |
| 默认路径误复用 | 污染日常 Agent | 启动前 canonical path 相等/包含危险路径即拒绝；前后 hash 作为硬验收 |
| Windows 端口/子进程残留 | 后续 run 被阻塞 | context manager、PID/端口登记、退出清理；`--keep-services` 只能调试显式使用 |
| 视觉 finding 被误解为原图事实 | 结论过度解释 | report 标记 `visual_finding_text`，不宣称 multimodal Faithfulness |
| 多 evidence set 被错误挑选 | 审计结果偏向 Agent | 按 gold 原结构和顺序完整保留；四项指标不消费 evidence sets |

每个切片建议独立提交，提交中不得包含 `.local`、日志、数据库、Ragas trace 或 smoke 输出。出现下列情况立即
停止实现并请求确认：需要修改 `docs/backend-api.md` 所描述的公开边界、需要新增 checkpoint 字段/API、需要让
gold 进入 collect、或需要为不可回答 retrieval 指标定义数值替代规则。

## 9. 交付清单

1. 评测代码、CLI、薄 PowerShell wrapper、自动化契约测试和锁定 dependency group。
2. 一份 dry-run 记录、一份 4-case smoke 报告和（外部条件允许时）一份完整 115-case baseline 报告。
3. `run_manifest.json`、逐 case `cases.jsonl`、逐 case `scores.jsonl`、`summary.json`、`report.md`，均位于
   `.local/artifacts/ragas/<run_id>/`。
4. 文档明确真实实现、简化/替代边界、Ragas 版本、模型指纹、失败分类、N/A 口径和视觉限制。
5. 最终报告按通过/部分通过/失败/未知交付；未运行的真实 smoke 不得写成通过，低分不得被过滤。

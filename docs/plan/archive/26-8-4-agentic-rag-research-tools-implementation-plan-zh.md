# Agentic RAG 研究工具与会话上下文实施计划

状态：已确认，待实施

依据：

- 当前基线 Spec：`docs/spec/26-8-4-agentic-rag-research-tools-spec-zh.md`
- PageIndex HTTP 契约：`docs/backend-api.md`
- 上位路线与 MVP 架构：`docs/spec/26-8-1-pageindex-local-conversational-agent-roadmap-spec-zh.md`、
  `docs/spec/26-8-2-pageindex-local-conversational-agent-mvp-architecture-spec-zh.md`

历史计划 `docs/plan/26-8-3-pageindex-agent-prompt-vision-capability-implementation-plan-zh.md`
已完成，但其中的 QueryPlan、固定 bootstrap search、候选池驱动工作流和旧工具结果契约与当前
Spec 冲突。本计划以当前 Spec 为准，兼容部分只复用既有模块边界、引用校验和 PageIndex HTTP。

## 1. 目标与实施原则

本计划把当前 Spec 转换为一组可逐步运行、逐步验证的 Agentic RAG 纵向切片。每完成一个切片，
本地 Demo 仍能启动，失败语义仍然显式，且不会把 substitute 测试结果误报为真实 LLM/RAG 能力。

本次只改 Agent Research 内部的决策、工具、状态和上下文投影：

- PageIndex 继续负责 document identity、revision、navigation、text/page/asset evidence 和
  图片 bytes；不修改 `index_tree/api` 或公开 HTTP DTO。
- UI/Application 继续负责会话、scope、消息和 citation snapshot 持久化。
- LangGraph 继续编排单个 turn，Model Adapter 继续负责 provider wire contract、附件和模型重试。
- 不新增 Objective 实体、planner、memory layer、Claim Ledger、对象存储、并发调度或工具状态机。
- 代码强制 scope、revision、citation、handle、视觉能力和预算；LLM 自主决定搜索、读取、继续或回答。

## 2. 当前基线与完成目标

### 2.1 当前基线

当前研究循环的主要限制：

1. `pageindex_agent/research/graph.py` 先执行 `plan_or_clarify`，随后固定执行 `bootstrap_search`，
   模型无法决定第一步是否需要检索。
2. `contracts.py` 的 `QueryPlan` 和 `Decision(action="tool|answer")` 将问题改写、必需方面和结束语义
   固定在代码流程中；没有 `clarify` 决策。
3. `tools.py` 各工具返回不同字段（candidate IDs、page IDs、images 等），模型需要理解内部候选池，
   不能使用统一的 objective/result 语义。
4. `state.py` 持久地投影 candidate pool/cursor 和已用候选；工具消费后仍可能再次暴露无价值候选。
5. 视觉工具依赖先取得 page/asset ID；明确的单文档“第二页”没有统一的自然坐标入口。
6. 当前 action/no-progress 计数没有覆盖每一次被拒绝的工具尝试，也没有独立的视觉子预算反馈。
7. `application.py` 提供 `RecentTurn`，但研究上下文尚未按 `context_only`、history recall 和当前
   evidence 资格分层。

### 2.2 完成目标

完成后必须满足 Spec 的 ARAG-S1 至 ARAG-S6：模型可自主发起第一步和后续工具；每个工具调用有一个
   信息目标；工具结果统一；候选只是短期导航；handle 只在本轮有效；自然坐标可直接读取；图片由
   PageIndex 提供并仅作为本轮附件；硬预算由代码扣减并反馈；多轮历史可用于指代和回顾，但当前文档
   事实必须重新取证。

## 3. 冻结的目标契约

实施中先建立以下最小合同，避免按工具逐个增加特殊字段。

### 3.1 统一 Decision

```text
Decision
  action: "tool" | "answer" | "clarify"
  tool_calls: list[ToolCall]       # action=tool 时非空，其余为空
  final_answer: FinalAnswer | None # action=answer 时必填
  clarification: Clarification | None # action=clarify 时必填

ToolCall
  call_id: str
  name: str
  arguments: {
    objective: non-empty short string,
    ... tool-specific query/handles/coordinates/count ...
  }
```

`query` 只出现在 `search` 的参数中。没有 `finish` 工具；回答由 `Decision(action="answer")` 完成。
三种 action 的字段由 Pydantic 和 Adapter 双重校验，不能依赖 Prompt 自律。

### 3.2 统一研究结果 envelope

所有研究工具都返回同一形状：

```json
{
  "objective": "确认框架图所在页",
  "status": "progress | no_match | blocked | error",
  "handles": [],
  "observations": [],
  "navigation": [],
  "warnings": [],
  "error": null
}
```

`observations` 只包含本轮登记且可引用的文本/页面/资产证据；`navigation` 只包含候选、tree、guide、
descriptor 和 locator；`handles` 只包含仍有明确后续用途的本轮 opaque handle。LLM 判断目标是否已满足，
代码不添加 `satisfied` 状态。

### 3.3 状态与生命周期

ResearchContext 保留以下运行时状态：

- `RefRegistry`：scope 和 pinned revision；
- `ObservationRegistry`：当前 turn 的去重 observation；
- `HandleRegistry`：handle 到 revision-bound natural ref 的绑定、用途、使用次数和失效状态；
- `AttachmentRegistry`：本轮附件引用、媒体类型、bytes 和对应 observation；
- `BudgetState`：总工具尝试、视觉尝试、no-progress streak、剩余值和 stop reason；
- `recent_context`：由持久消息和 citation locator 生成的确定性最小投影。

候选池不作为长期状态。候选被消费、目标完成或明确失败后从模型上下文移除，只保留已登记 observation；
未消费 handle 也必须受数量和 turn TTL 限制。handle 不跨轮、不持久化，跨轮使用自然坐标重新定位。

### 3.4 AnswerBlock 与历史来源

`AnswerBlock` 扩展为三种来源语义：

- `direct` / `inference`：必须引用当前 turn 的 observation IDs，不能使用历史消息 ID；
- `history_recall`：必须引用本轮 `context_only` 中存在的 `history_message_ids`，不生成 PageIndex citation。

旧回答可以进入最小上下文并用于指代、比较、结论回顾；它不会自动成为当前文档事实的 evidence。当前轮
提出新文档事实时，即使 revision 未变也重新读取 PageIndex。

## 4. 文件影响与责任边界

| 文件/目录 | 计划改动 | 不应承担的职责 |
| --- | --- | --- |
| `pageindex_agent/research/contracts.py` | 删除研究循环对 QueryPlan 的依赖；增加统一 Decision、Clarification、Objective、ToolResult、Handle/预算 DTO；扩展 AnswerBlock 来源字段 | 不放 PageIndex HTTP 细节或最终答案生成逻辑 |
| `pageindex_agent/research/prompts.py` | 合并为统一 research decision prompt；注入问题、最小历史、scope、observations、能力和预算；删掉 planner/bootstrap 说明 | 不执行搜索、不替代代码校验、不泄露隐藏推理 |
| `pageindex_agent/research/state.py` | 增加 handle/attachment/budget registry；重写 `model_context()` 为最小可行动投影；移除 candidate pool 的长期暴露 | 不持久化候选、图片 bytes、provider replay 或长期记忆 |
| `pageindex_agent/research/tools.py` | 将现有 PageIndex endpoint 映射到六项业务工具和统一 envelope；加入 objective、自然坐标、handle、视觉门控和消费失效 | 不决定 sufficiency、不生成答案、不修改 PageIndex |
| `pageindex_agent/research/graph.py` | 以统一 Decision 作为入口；移除 planner/bootstrap；按模型返回顺序串行执行独立调用；处理 answer/clarify/预算收敛 | 不自动插入固定检索顺序或并发依赖图 |
| `pageindex_agent/infrastructure/model_adapter.py` | 让 Adapter 解析新的 Decision/tool schema，保留 provider 重试和 turn 附件生命周期 | 不计入 research budget、不实现检索策略 |
| `pageindex_agent/domain.py` | 仅在现有持久化 DTO 无法表达 `history_message_ids`/citation locator 时增加最小字段；保持消息、turn、citation 语义兼容 | 不保存 observation、handle 或图片 bytes |
| `pageindex_agent/application.py` | 生成/传递受字符和消息边界约束的 recent context 输入；继续保存完整消息和 citation snapshot | 不把完整历史、工具轨迹直接塞入 Prompt |
| `pageindex_agent/config.py`、`bootstrap.py` | 增加总工具/视觉/描述大小等最小配置并校验默认值；装配同一 runtime | 不引入策略注册表或新服务 |
| `tests/pageindex_agent/` | 按切片新增合同、状态、场景、视觉、预算、多轮和 live smoke 测试 | 不把 mock 结果当真实 LLM/RAG 结论 |
| `scripts/`、`.local/` | 仅添加可复用 smoke runner 和运行产物路径；临时输出集中到 `.local/runtime`、`.local/agent-runs` | 不在根目录产生临时缓存或图片 |

PageIndex 后端和 `docs/backend-api.md` 仅作为既有能力边界，不在本计划中修改；如实现发现必须改变公开
endpoint/DTO，按第 10 节停止条件暂停并请求确认。

## 5. 纵向实施切片

每个切片都包含实现、自动化测试、最小运行路径和完成条件。切片完成后先运行该切片测试及统一检查，
再进入下一切片。

### Slice 1：统一 Decision 与自主第一步（ARAG-S1）

**用户路径与目标**：明确文本事实问题由真实 LLM 自己选择 `search`、直接读取、回答或澄清；不再有
   QueryPlan、`standalone_query`、`required_aspects` 或代码 bootstrap search。

**实现任务**：

1. 在 `contracts.py` 建立互斥的 `Decision(action="tool|answer|clarify")` 和新答案合同。
2. 在 `model_adapter.py` 更新 JSON/tool schema 与解析；保留 provider retry 只在 Adapter 内生效。
3. 在 `prompts.py` 编写一份统一 prompt，明确工具何时有用、只能引用 observations、只能在 search
   中改写 query，并注入当前 scope/capabilities/budget。
4. 在 `graph.py` 将初始节点和工具结果后的节点统一为 `decide`，由 action 决定下一步；删除固定搜索和
   finalize 分支中对 QueryPlan 的依赖。
5. 保持现有 citation、scope、revision 和 `insufficient_evidence` 校验。

**测试与证据**：

- 更新 `test_prompt_contract.py`、`test_model_adapter.py`：合同互斥、query 仅随 search、clarify 不
  消耗工具预算、无 QueryPlan/bootstrap 调用。
- 更新 `test_retrieval_scenarios.py`：scripted model 分别选择 search/read/answer/clarify，导航不可引用。
- 真实 smoke：真实 LLM + 真实 PageIndex 对一个明确 Markdown/PDF 事实问题，记录实际 tool trace、当前
  observation 和合法 citation。

**完成条件**：Graph 的第一步完全由模型 Decision 产生；文本主路径可回答或明确证据不足；S1 只有在真实
LLM 和真实 PageIndex smoke 都完成时才可标记 `passed`。

### Slice 2：Objective、统一 envelope 与候选/handle 生命周期（ARAG-S2）

**用户路径与目标**：搜索返回多个候选，模型为一个信息目标消费其中有用部分；确认的信息留下，候选池
   和已消费对象不再污染下一次 Decision。

**实现任务**：

1. `tools.py` 将现有 endpoint 映射为 `search`、`inspect`、`read_text`、`locate_page`、`view_page`、
   `view_asset`，所有输入要求短 `objective`。
2. 每个工具经同一 envelope 构造器返回 `progress/no_match/blocked/error`；把 PageIndex batch partial
   success 转为公开安全 error/warning，而不是让模型解析内部 DTO。
3. 在 `state.py` 增加 `HandleRegistry`：绑定 doc/revision/type/natural ref/created action/TTL/use count；
   消费后失效，未知、跨 turn、跨 scope 和过期 handle 稳定拒绝。
4. 将 candidate pool 限制在当前动作的 `navigation`；删除后续 `model_context` 中的已消费候选和游标状态，
   仅保留尚未使用且有后续用途的 bounded handles。
5. 在 `graph.py` 对同一响应内的多个独立调用按返回顺序串行执行；依赖前一结果的新 handle 统一返回
   blocked，要求下一轮 Decision。

**测试与证据**：

- `test_evidence_guards.py`：objective 校验、统一 envelope、候选/导航不能引用、重复动作和 handle
  lifecycle。
- `test_retrieval_scenarios.py`：多个独立调用保序串行；候选被消费后从上下文消失；同目标无新状态重复
  调用返回 `duplicate_tool_call` 并增加 no-progress。
- scripted model trace + HTTP mock 足以验证 S2/S4 的代码契约，不宣称真实模型选择质量。

**完成条件**：任何工具都不要求模型管理长期候选池；observation 去重且可引用；依赖型调用不会猜测执行。

### Slice 3：自然坐标与直接视觉证据（ARAG-S3）

**用户路径与目标**：用户说“框架图在文档第二页”时，视觉 profile 可直接读取物理页；不先生成 search
   query，不访问 Agent 本地路径，多文档歧义时消歧或澄清。

**实现任务**：

1. 在 `tools.py`/`state.py` 统一解析 `doc_id`、revision、node、physical page、line range、asset ID；
   单文档 scope 下将自然“第二页”解析为 `physical_page=2`，多文档只有唯一确定文档时允许直读。
2. 将自然坐标和 handle 都解析为同一 revision-bound ref，经 `RefRegistry`、observation registry 和
   duplicate guard。
3. 保留 PageIndex `/agent/evidence/pages`、`/assets`、`/rendered-pages` 的 HTTP 能力；Agent 只验证
   `media_type`/base64，将图片放入本轮 `AttachmentRegistry` 和模型请求。
4. `vision=false` 时不暴露视觉工具且执行入口硬拒绝；`vision=true` 时登记 visual observation/citation。
5. 对附件设置数量、单项大小和本轮 TTL；关闭 session 时清空，不写入 Message、日志或 `.local` 之外的
   durable 文件。

**测试与证据**：

- `test_visual_flow.py`：自然页码、asset ID、视觉能力隐藏/拒绝、无视觉 HTTP 请求、附件清理。
- `test_vertical_text.py` 或新增自然坐标场景：单文档直接 page/line 读取；多文档不能猜测。
- 真实 smoke：真实视觉 LLM + 真实 PageIndex rendered-page endpoint，对框架图问题生成 visual
  observation/citation；非视觉 profile 必须为 evidence insufficient。

**完成条件**：S3 的 direct-page 主路径不依赖搜索命中；真实视觉 smoke 通过前才能标记 `passed`，假图片或
capture 只能证明执行契约。

### Slice 4：预算、失败分类与收敛（ARAG-S5）

**用户路径与目标**：模型持续请求无进展、重复或无效动作时，代码硬扣减预算并要求收敛，不无限循环或
   生成固定成功答案。

**实现任务**：

1. 将 `ResearchLimits` 扩展为总工具调用、连续 no-progress 和视觉子预算；transport retries 不计入其中。
2. 在 Graph/ResearchContext 的统一执行入口中，接受工具尝试前先扣减；成功、no_match、blocked、error
   均计数，clarify/answer 不计工具预算。
3. 为 no-progress、budget exhausted、stale revision、PageIndex unavailable、invalid model output
   保留稳定 stop reason；stale revision 直接终止当前 turn，其余错误进入下一 Decision 或不足证据收敛。
4. 每轮 context 注入 `tool_calls_remaining`、`vision_calls_remaining`、`no_progress_streak`、
   `max_no_progress`、`stop_reason`；预算耗尽时禁止新工具并要求 `answer`。
5. 保持 `TurnResult` 的 `answered/insufficient_evidence/clarification_required` 语义，不把工具错误
   伪装为成功答案。

**测试与证据**：

- 新增/更新 `test_research_loop.py`、`test_evidence_guards.py`：所有尝试均扣减、重复和 no_match 增加
  streak、上限阻止新调用、stale revision 直接结束、答案证据不足时正确收敛。
- scripted model 连续发出无效动作的可重复 trace；断言无无界循环、预算状态准确、最终 stop reason 可定位。

**完成条件**：总预算、视觉子预算和 no-progress 均为代码硬约束，Prompt 只能看到状态不能绕过限制。

### Slice 5：最小多轮上下文与历史回顾（ARAG-S6）

**用户路径与目标**：上一轮已有引用回答，下一轮可解析“它/上一项”；旧结论可用于历史回顾，但新文档
   事实必须重新取证，旧 observation ID 不可直接引用。

**实现任务**：

1. 在 `application.py`/repository 现有 recent message 入口上增加确定性 `context_only` 投影：完整消息
   边界选择，按字符预算裁剪，只含必要 user/assistant content、message IDs 和 citation locators。
2. 在 contracts/answer 校验中增加 `history_message_ids`；构造 `history_recall` block 时只允许引用当前
   projection 中的 message IDs，不生成 PageIndex citation。
3. 让历史 citation locator 只作为重新定位线索；新文档 claim 一律通过当前 turn 的 PageIndex 工具登记
   observation，即使 document revision 没变。
4. 明确 Prompt 分区：question、recent_context、scope、research_state、capabilities、budget；不注入
   旧工具轨迹、candidate pool、evidence 正文、provider replay、图片 base64 或隐藏推理。
5. 增加多轮事实与纯回顾的统一 Decision 测试，不新增历史专用 Graph 分支、摘要模型或 memory layer。

**测试与证据**：

- 新增 `test_context_projection.py`（或并入 `test_prompt_contract.py`）：完整消息边界、字符预算、指代
  所需引用定位、旧 observation ID 不可见/不可引用、图片不进入历史。
- `test_retrieval_scenarios.py`：追问新事实会再次调用 PageIndex；纯“上一轮结论”使用
  `history_recall/history_message_ids` 且 RAG 请求数为 0。
- 真实 smoke：一轮真实带引回答后，真实追问一次新文档事实和一次纯历史回顾；分别记录重新取证与零检索
  证据。S6 只有至少一条真实追问 smoke 完成才能标记 `passed`。

**完成条件**：历史结论进入上下文但不获得当前 evidence 资格；引用可帮助定位且不会隐式继承。

### Slice 6：端到端验收、Demo 固化与交付记录

**用户路径与目标**：锁定依赖、示例数据和受控配置下，一条命令完成基础检查、自动化测试和 smoke，输出
   S1-S6 的真实/替代边界和 `passed/partial/failed/unknown` 状态。

**实现任务**：

1. 补齐 `scripts/` 中可复用的本地 smoke runner；所有 traces、provider replay、图片探针和日志写入
   `.local/agent-runs/`、`.local/scratch/` 或 `.local/runtime/`。
2. 检查 `config.py`/`.env.local.example` 的预算、vision profile、PageIndex URL、超时和 API key；不写入
   secrets，不改变锁定依赖。
3. 更新/新增端到端场景 fixture，确保 Demo 每个切片可从现有启动入口重复运行。
4. 形成验收报告（可作为 `.local/agent-runs/...` 运行产物，不要求新增长期报告文件），列出实际 trace、
   citation locator、请求计数、失败原因和不能宣称的结论。

**完成条件**：统一验证命令通过；S1/S3/S6 的真实边界已明确；主路径可启动；临时产物未进入 Git。

## 6. 测试矩阵与证据边界

| 场景 | 自动化替代 | 必须真实运行 | 可以得出的结论 |
| --- | --- | --- | --- |
| S1 文本自主研究 | scripted model + HTTPX MockTransport | 真实 LLM + 真实 PageIndex | 代码未固定第一步，真实模型实际选择工具并引用当前 evidence |
| S2 候选消费 | scripted model + state assertions | 无额外真实要求 | 候选清理、observation 保留、重复收敛规则有效；不证明模型选择质量 |
| S3 视觉页读取 | fake bytes/transport | 真实视觉 LLM + PageIndex image endpoint | 自然页码、附件和 visual citation 真实可用；假图不证明理解质量 |
| S4 handle/坐标/串行 | scripted calls + HTTP mock | PageIndex HTTP contract | scope/revision/生命周期/保序有效；不证明后端索引内容正确 |
| S5 硬预算 | scripted infinite/no-progress model | 无额外真实要求 | 预算和停止由代码强制；不证明模型主动节流 |
| S6 多轮隔离 | scripted two-turn contract | 至少一条真实 follow-up smoke | 历史投影、重新取证和 history recall 语义有效 |

测试重点：工具结果、状态转移、答案引用和预算，而不是 Prompt 字符串存在性。模型质量只能由 live
smoke 支撑，不能用固定答案或 mock 图片替代。

## 7. 运行与验证

### 7.1 日常统一验证命令

在仓库根目录执行，缓存统一放入 `.local/runtime`：

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"
uv sync --frozen --dev
uv run --frozen ruff check pageindex_agent tests/pageindex_agent scripts
uv run --frozen pytest -o cache_dir=.local/runtime/pytest-agent tests/pageindex_agent -m "not live"
```

### 7.2 本地服务和 live smoke

启动 PageIndex/Agent 的现有入口，不新增服务：

```powershell
uv run --frozen uvicorn index_tree.api.app:create_app --factory --host 127.0.0.1 --port 8000
uv run --frozen python examples/backend_agent_client.py /path/to/document.pdf "question"
```

实际 live runner 必须显式标注 profile（text/vision）、PageIndex URL、scope 文档和结果分类；输出只保留
tool trace 摘要、stop reason、citation locator、请求计数和失败原因，不保存完整 prompt、文档正文、
provider replay 或图片 base64。缺少 API key、真实样例或外部服务时，场景标记 `unknown` 或 `partial`，
不得改用 scripted 结果宣称通过。

### 7.3 交付前检查

- 运行 `git diff --check` 和统一验证命令；
- 检查 `git status --short`，只保留代码、测试、Spec/Plan 和可复用脚本；
- 检查 `.local/` 中临时产物可重建且未被错误加入 Git；
- 确认 PageIndex API、SQLite schema、UI 和持久化消息语义没有非必要变化；
- 逐项记录 ARAG-S1 至 S6 的状态和证据。

## 8. 风险、依赖与停止条件

### 8.1 主要风险与处置

| 风险 | 影响 | 处置 |
| --- | --- | --- |
| provider 不支持一次响应多个 tool call 或多模态附件 | S3/S4 无法验证 | 保留 Adapter 兼容层；脚本验证保序/附件合同；真实能力标 `partial/unknown`，不改 Spec |
| PageIndex batch partial success 字段差异 | 工具 envelope 错误 | 以 `docs/backend-api.md` 为准在 HTTP adapter 归一化，保留公开 code/message |
| 现有持久化 DTO 不支持 history IDs | S6 资格校验缺字段 | 优先使用现有 Message IDs；仅增加最小可兼容字段，不保存研究内部状态 |
| 旧测试依赖 QueryPlan/bootstrap | 回归噪音 | 先迁移测试到统一 Decision；与当前 Spec 冲突的断言删除，不保留兼容死路径 |
| live 外部条件不稳定 | 结论不可复现 | 固定依赖和运行参数；保存最小 trace；按状态分类，不降低真实验收门槛 |

### 8.2 必须暂停并确认的变化

实施中遇到以下情况必须停在当前切片并请求确认：

- 需要修改 PageIndex 公开 endpoint、DTO、索引或 revision 语义；
- 需要把 observation、候选、图片 bytes、历史 evidence 或模型摘要持久化为长期事实；
- 需要引入向量数据库、对象存储、后台 worker、并发依赖图、planner、memory layer 或领域工作流；
- 需要改变 `answered/insufficient_evidence/clarification_required`、citation 或预算硬约束；
- 真实 provider 的能力不足以满足 S1/S3/S6，且替代方案会改变验收结论；
- 为修复旧测试而恢复与当前 Spec 冲突的 QueryPlan、bootstrap 或候选池语义。

## 9. 交付定义

本计划实施完成的判定不是“所有文件改完”，而是：

1. Slice 1-6 的完成条件全部满足，且每项有可复现测试或 live 证据；
2. ARAG-S1、S3、S6 的真实运行边界已按 `passed/partial/failed/unknown` 记录；
3. 统一验证命令通过，主 Demo 可从锁定依赖和现有入口启动；
4. 当前轮 evidence、历史 recall、handle、附件、scope/revision 和预算规则均通过自动化测试；
5. 未新增 PageIndex API 或无必要工程层，临时 Agent 输出集中在 `.local/`；
6. 任何未验证的真实模型能力都明确列为限制，不能由 scripted/mock 结果替代。

实施顺序固定为 Slice 1 → Slice 2 → Slice 3 → Slice 4 → Slice 5 → Slice 6。若某切片触发停止条件，
保留已通过切片的可运行状态，并先更新 Spec/取得确认后再继续。

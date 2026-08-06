# 研究预算与终态提交闭环执行计划

状态：通过

日期：2026-08-06

实施结论：切片 A、B、C、D 已完成，聚焦验证和完整回归均通过。

验收记录：

- Ruff：`uv run --frozen ruff check pageindex_agent tests` 通过；
- 聚焦回归：67 passed，覆盖预算、Ledger、终态提交、证据/视觉、统一 Responses、Provider adapter 和 prompt contract；
- 完整回归：`uv run --frozen pytest tests/`，222 passed；
- ASIL 受控两页 PDF 流程通过，回答引用第 2 页并包含视觉 finding；预算耗尽、终态修复和澄清误用路径均有测试覆盖；
- Application 对 `invalid_terminal_submission`、`context_limit` 进行失败持久化，并保留 `retryable=false`；
- 未修改 `docs/backend-api.md`、PageIndex HTTP contract、数据库、workspace、`.env.local` 或 `.venv`；
- 真实 Provider smoke：`unknown`，本次未配置或运行外部 Provider；受控 scripted session 仅证明 Agent 状态机和契约，不替代真实模型自主决策验收。

对应 Spec：

- `.scratch/research-budget-terminal-closure/spec.md`

上游 Ledger Spec：

- `.scratch/research-ledger-closure/spec.md`
- `docs/spec/26-8-5-research-agent-function-loop-evidence-spec-zh.md`

稳定后端边界：

- `docs/backend-api.md`

## 1. 计划定位与执行门禁

本计划只处理以下剩余问题：

1. 研究预算只限制高成本证据获取动作；
2. 预算耗尽后仍能修订 Ledger 并提交终态；
3. `submit_answer` 失败后的有限协议修复和错误映射；
4. Provider 临时错误与协议错误的重试区分；
5. ASIL 第 2 页视觉回答和回归验收。

本计划不重复实施 flat Research Ledger、`completion_basis`、证据引用、`context_only` 或
PageIndex 边界的基础迁移。已有工作区改动必须保留；不修改 `.env.local`、`.venv`、workspace、
SQLite 数据库、受控文档和未知用户材料。

交付规则：

- 每个切片完成后，Research Agent 主路径仍可运行；
- 所有测试缓存、日志和临时输出写入 `.local/runtime/` 或 `.local/scratch/`；
- 不新增 PageIndex endpoint、第二套 Agent 状态库、Planner 或固定答案替代实现；
- 发现需要改变 Spec 已确认的用户行为、PageIndex 边界、Disposition 词汇或证据语义时暂停并请求确认；
- 所有完成结论必须附自动化测试或受控运行证据，不能仅以代码存在作为通过。

当前基线：工作区已有 Ledger 相关未提交修改；前一轮完整测试为 `214 passed`。本计划新增验收
场景尚未覆盖，不能把基线通过视为本计划完成。

## 2. 依赖与纵向切片

```text
切片 A：预算内核与计费分类
          ↓
切片 B：finalization 与终态提交状态机
          ↓
切片 C：Provider 重试策略
          ↓
切片 D：ASIL 主路径、回归与全量验收
```

切片 A、B 是主风险路径，必须按顺序完成。切片 C 依赖 B 确定错误分类后实施。切片 D 只能在
A-C 的聚焦测试稳定后进行，避免用 ASIL 固定输出掩盖协议错误。

## 3. 切片 A：预算内核与计费分类

### 3.1 目标

建立一个唯一的高成本证据预算，并让 legacy/function loop 在外部研究调用前使用相同的准入规则。
额度耗尽后阻止新的证据获取，但不阻止终态控制。

### 3.2 实施任务

1. 在 `BudgetState` 中以 `max_evidence_actions` 和 `evidence_actions_used` 表达唯一预算；增加
   已计费逻辑操作键集合。
2. 固定计费集合：`search`、`read_text`、`view_page`、`view_asset`。
3. 固定非计费集合：`inspect`、`continue_result`、`locate_page`、`manage_research_ledger`、
   `record_visual_findings`、`submit_answer`、`request_clarification`。
4. `try_consume(action, logical_operation_key)` 在外部调用前执行：
   - 非计费动作直接放行；
   - 新的高成本逻辑键有额度时预留一次；
   - 已预留的同键重试放行但不重复扣减；
   - 新键无额度时返回 `budget_exhausted`，不调用 PageIndex。
5. 以 `ResearchTools` 现有动作规范化逻辑生成稳定操作键，排除 `call_id`、Provider request ID
   和其他传输元数据；改变 query、locator、page、line range 或 asset 后产生新键。
6. 让 `BudgetState.record()` 只根据高成本计数设置 `budget_exhausted`；低成本动作不能触发该原因。
   `no_progress_limit` 仍独立生效，避免低成本控制操作无限循环。
7. 保留 `ResearchLimits.max_actions/max_tool_calls` 作为兼容配置入口；`max_visual_actions/max_vision_calls`
   可以继续解析，但不再作为独立准入条件或第二个计数器。
8. 将 model context 的预算投影改为一个剩余证据额度字段；同步 Budget DTO、Prompt fixture 和
   Provider schema 版本，避免模型继续误解为存在视觉子预算。
9. Formal `_execute_function_call()` 和 legacy 工具执行路径都必须经过同一预算准入点；同一 native
   response 内的多个高成本调用也必须逐个检查，不能在达到边界后继续执行后续调用。

### 3.3 完成条件

- 所有计费/非计费动作的预算矩阵测试通过；
- 同一逻辑操作重试只增加一次计数，改变逻辑目标会增加一次计数；
- 达到额度后新的高成本调用没有触发 PageIndex；
- Ledger 创建、Ledger 修订、视觉发现和终态提交仍可执行；
- Formal 与 legacy loop 对相同动作序列产生一致的预算状态和 stop reason；
- 聚焦测试命令通过：

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"
$env:PYTEST_ADDOPTS = "--basetemp=.local/runtime/pytest-budget"
uv run --frozen pytest tests/pageindex_agent/test_evidence_guards.py tests/pageindex_agent/test_research_loop.py tests/pageindex_agent/test_unified_responses.py
```

## 4. 切片 B：finalization 与终态提交状态机

### 4.1 目标

让预算边界进入可修复的终态阶段，而不是由系统猜测研究结论或把内部提交错误转换为澄清。

### 4.2 实施任务

1. 修改 `ModelTurnSession.next_step()` 的 finalization 工具目录：移除所有高成本获取工具，保留
   `manage_research_ledger`、有待处理视觉来源时的 `record_visual_findings` 和 `submit_answer`。
2. 更新 finalization prompt：禁止新的证据获取，但明确允许修订/关闭 Ledger 和提交答案；要求模型
   为每个已声明项目填写 `lifecycle`、`disposition`、`completion_basis`、`evidence_ids`、`missing`。
3. Formal loop 在进入 finalization 后仍接收 Ledger control output，并在 Ledger 修订后继续请求下一步
   submit；不能因为 `must_finalize` 把非 answer 决策强行替换成确定性答案。
4. Legacy loop 保留同一终态语义：预算边界时可执行低成本 Ledger control，最终答案必须进入统一
   `_finalize_submission`。
5. 在 turn-local ControlState 或等价状态中记录：
   - 是否已进入 finalization；
   - 终态提交拒绝次数；
   - 是否已发生终态提交失败。
6. `submit_answer` 失败时返回结构化 function output，保留安全错误码、修复提示和尝试次数；最多
   允许两次终态修复。失败原因可以是 `item_still_open`、`ledger_item_coverage_mismatch`、
   `completion_basis_required`、`invalid_evidence_reference` 或 `invalid_terminal_submission`。
7. 终态提交失败后收到 `request_clarification` 时，不得返回 `clarification_required`；应返回
   `invalid_terminal_submission` 结构化错误并计入修复次数。修复耗尽后抛出不可重试的
   `invalid_terminal_submission`，由 Application 持久化为失败 turn。
8. 删除预算路径上的自动 `_boundary_final_answer()` 结论猜测。模型可被调用时必须由模型显式关闭
   项目；硬上下文限制或 Provider 失败导致模型无法 finalization 时，返回 `context_limit`、
   `provider_unavailable` 或 `model_unavailable`，不制造成功的 `insufficient`/`blocked` Ledger。
9. 工具错误保留来源 call 和受影响 `research_item_ids` 的安全关联；不能因全局 `tool_errors` 把
   所有开放项目统一标记为 `blocked`。
10. 保持现有 `_finalize_submission()` 作为唯一终态守卫：检查 Ledger 存在、项目全覆盖、终态
    lifecycle、completion basis、evidence 合法性和代码推导状态；不新增第二套终态校验器。
11. 终态错误事件写入现有 replay/observability，只记录 code、call ID、项目 ID 和尝试次数，不记录
    原始模型推理、Provider replay 或图片 bytes。

### 4.3 完成条件

- 额度耗尽后，脚本模型可以先 revise Ledger，再成功 `submit_answer`；
- 提交开放项目得到结构化错误，模型修复后能够成功结束；
- 提交失败后调用澄清不会生成 `clarification_required`；
- 两次修复仍失败时 Application 返回 `invalid_terminal_submission` 且 `retryable=false`；
- 硬上下文限制不会生成系统猜测的正常答案；
- Formal 与 legacy loop 对终态提交、错误和结果状态一致；
- 相关测试覆盖 `complete`、`partial`、`insufficient`、`blocked` 和协议失败。

验证入口：

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"
$env:PYTEST_ADDOPTS = "--basetemp=.local/runtime/pytest-finalization"
uv run --frozen pytest tests/pageindex_agent/test_research_ledger.py tests/pageindex_agent/test_research_loop.py tests/pageindex_agent/test_unified_responses.py tests/pageindex_agent/test_evidence_guards.py
```

## 5. 切片 C：Provider 重试策略

### 5.1 目标

把临时网络/Provider 故障、协议错误和研究工具结果分开处理，且不让 transport 重试消耗研究证据
预算。

### 5.2 实施任务

1. 在模型 transport 中引入明确的 `max_retries=5` 语义：首次请求不计入重试，最多再发 5 次。
   退避时间固定为 `1、2、4、8、16` 秒。
2. 为兼容现有 `retry_attempts` 构造参数和 `model_retry_attempts` 配置建立单向映射；新语义必须
   在配置注释、回调和测试中明确，不能同时存在两个含义不同的字段。
3. 暂时错误分类包括超时、连接异常、HTTP 408/409/429 和 HTTP 5xx；Provider 返回的 Schema、
   function-call、能力或非重试 4xx 错误不得走五次网络式重试。
4. 保留现有 `retry_callback` 和 observability 入口，但报告 retry number、总重试数和安全分类；
   不把 Provider 请求次数写入 Research evidence budget。
5. 协议格式修复使用独立上限：普通 function-call 协议错误最多一次格式修复；终态提交错误遵循
   切片 B 的最多两次修复；协议修复次数不能重置终态修复上限。
6. 不在 PageIndex HTTP client 之外再叠加第二套无界网络重试。PageIndex 已有的 `retryable` 工具错误
   继续交给 Agent 按逻辑操作键处理。
7. 更新 Provider prompt/schema 版本和配置默认值，确保旧缓存不会复用只允许高成本工具的旧目录。

### 5.3 完成条件

- Fake Provider client 验证五次 retry wait 序列为 `1,2,4,8,16`；
- 瞬时错误耗尽后映射为可重试的 `provider_unavailable`；
- 协议错误、能力错误和非重试 4xx 不发生网络式重试；
- transport 重试期间 evidence budget 不增加；
- OpenAI/compatible Provider 的 retry callback、工具目录和 prompt/schema 版本一致。

验证入口：

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"
$env:PYTEST_ADDOPTS = "--basetemp=.local/runtime/pytest-retry"
uv run --frozen pytest tests/pageindex_agent/test_model_adapter.py tests/pageindex_agent/test_unified_responses.py tests/pageindex_agent/test_pageindex_http.py
```

## 6. 切片 D：ASIL 主路径与回归验收

### 6.1 目标

验证本次修改能在真实证据链上回答“ASIL 的框架图在第几页，它画了什么内容？”，并证明错误路径
不会伪装为澄清。

### 6.2 实施任务

1. 在现有 visual-flow/research-runner 测试切入点加入可重复的两页 PDF fixture，或接入受控的 ASIL
   文档；fixture 必须在第 2 页有 Fig. 1 和可验证的框架内容。
2. 使用 scripted native-function session 验证真实 Agent 证据链：Ledger create、定位/读取第 2 页、
   `view_page`、`record_visual_findings`、Ledger revise、`submit_answer`。
3. 断言最终回答：
   - `outcome == answered`；
   - citation 的 `physical_page == 2`；
   - answer block 包含视觉 finding 对框架内容的描述；
   - 不出现 `clarification_required`；
   - evidence ID 来自当前 turn 的合法 Observation。
4. 增加预算耗尽版本的 ASIL 流程：在读取证据后耗尽高成本额度，仍能完成 Ledger revise 和提交。
5. 增加失败版本：提交开放 Ledger 后发送澄清调用，最终必须是结构化终态失败而不是澄清结果。
6. 外部真实 Provider smoke 单独记录为 `passed`、`partial`、`failed` 或 `unknown`；scripted session
   只能证明 Agent 契约和状态机，不能证明真实模型的自主决策质量。

### 6.3 完成条件

- ASIL 受控 fixture 主路径通过并产生页 2 citation 和视觉描述；
- 预算矩阵、终态错误、Provider retry、Ledger/evidence/visual 既有回归全部通过；
- 不存在固定答案、跳过 PageIndex 或绕过 visual finding 的测试替代；
- 未运行真实 Provider 时明确记录对应 smoke 为 `unknown`，不标记为通过。

## 7. 统一验证与运行环境

### 7.1 聚焦验证

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"
$env:PYTEST_ADDOPTS = "--basetemp=.local/runtime/pytest-research-budget-full"
uv run --frozen pytest tests/pageindex_agent/test_research_ledger.py tests/pageindex_agent/test_research_loop.py tests/pageindex_agent/test_unified_responses.py tests/pageindex_agent/test_evidence_guards.py tests/pageindex_agent/test_visual_flow.py tests/pageindex_agent/test_model_adapter.py tests/pageindex_agent/test_prompt_contract.py
```

### 7.2 完整回归

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"
$env:PYTEST_ADDOPTS = "--basetemp=.local/runtime/research-budget-full"
uv run --frozen pytest tests/
```

### 7.3 受控服务 smoke

如需验证真实 PageIndex HTTP 和本地 Agent 组合路径，使用锁定依赖和 localhost：

```powershell
$env:PAGEINDEX_WORKSPACE = "workspace"
uv run --frozen uvicorn index_tree.api.app:create_app --factory --host 127.0.0.1 --port 8000
```

运行时数据、日志和临时 PDF 放在 `.local/scratch/` 或 `.local/runtime/`；不把密钥、真实用户数据、
图片 bytes 或服务数据库加入 Git。真实 Provider smoke 必须由环境变量提供凭据，并单独报告为外部
依赖结果。

### 7.4 交付审计

完成前检查：

1. `git status --short` 只包含既有用户改动和本计划明确产生的代码/测试/文档；
2. `.local/runtime/`、`.local/scratch/` 之外没有本计划的缓存、日志、图片或临时文件；
3. 没有修改 `docs/backend-api.md` 或 PageIndex HTTP contract；
4. 聚焦和完整测试均通过，或每个失败项有明确的既有基线分类；
5. 真实 Provider 未运行时，验收报告明确列为 `unknown`，不能以 scripted test 替代；
6. 只有所有切片完成条件同时满足时，计划状态才从“待实施/实施中”变为“通过”。

## 8. 回滚与暂停条件

- 本计划主要修改 turn-local state、模型目录、transport retry 和测试，不需要数据库迁移；
- 若预算字段或 Provider schema 迁移破坏已有调用，保留兼容别名并暂停，而不是静默改变外部合同；
- 若发现必须修改 PageIndex API、改变 evidence 资格、引入 Planner/固定页面覆盖或修改用户验收结论，
  立即暂停并请求确认；
- 不使用 destructive Git 操作，不删除已有测试、数据库、workspace 或未知材料；
- 若 formal 已迁移而 legacy 仍绕过统一终态校验，计划不得标记通过。

## 9. 计划完成标准

1. 一个高成本证据预算统一覆盖文本和视觉获取，低成本动作不扣额度；
2. 预算耗尽后模型仍能修订 Ledger、记录待处理视觉发现并提交答案；
3. `submit_answer` 失败最多修复两次，失败后稳定返回 `invalid_terminal_submission`，不再伪装澄清；
4. 系统不替模型猜测项目终态，硬上下文边界不生成伪造的正常结论；
5. Provider 临时错误最多五次重试并使用 `1,2,4,8,16` 退避，协议错误不走网络式重试；
6. ASIL 主路径真实经过当前-turn evidence 和 visual-finding 合同，回答引用第 2 页并描述图示内容；
7. Formal/legacy runner、两个 Provider adapter、Ledger/evidence/visual 回归测试语义一致；
8. 聚焦测试和完整 `tests/` 通过，工作区无计划生成的临时污染，所有未验证 external smoke 明确标记。

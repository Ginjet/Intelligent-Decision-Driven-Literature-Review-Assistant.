# 研究断点恢复与统一继续操作实施计划

> 日期：2026-08-07
>
> 依据：[研究断点恢复与统一继续操作规格](../spec/research-checkpoint-recovery-spec-zh.md)
>
> 方法：按 `roadmap-to-demo` 准则，以可运行、可验证的纵向切片推进

## 1. 计划目标

本计划要把现有“停止后重跑整轮、失败后新建 Turn”的实现，改造成真正的同一 Turn 多 Attempt 断点恢复：研究状态在稳定边界写入 SQLite；用户停止或执行失败后，系统创建新 Attempt，从最新有效 checkpoint 恢复语义状态，并让新的模型会话继续决策。

术语约定：前端按钮和公开文案使用“停止”，因为该操作会结束当前执行 Attempt；SQLite 内部仍使用 `paused` 作为可恢复停止态，以兼容断点恢复模型。只有 `running` Attempt 占用研究执行权。停止后可以继续、重写、删除会话、修改研究范围和修改文档，不应再触发 `active_turn_conflict`；旧线程返回的迟到结果必须因失去 Attempt 所有权而被丢弃。

最终必须能够证明以下结论：

1. 停止立即生效，不等待正在进行的模型或工具请求返回。
2. 已提交的 Ledger、Observation、证据、预算和逻辑操作键不会因恢复而丢失或重复。
3. 继续或恢复总是在同一 Turn 下创建递增的新 Attempt，不复活旧 Attempt。
4. checkpoint 不进入模型上下文；新 Attempt 使用原模型快照和新的 provider session，由模型基于正常研究语义决定下一步。
5. 终态校验会把全部结构化子错误返回给当前模型；修复耗尽后仍可从 finalization checkpoint 继续。
6. 左侧研究过程、右侧 Trace 和 SSE 使用同一份公开事件及同一事件 ID。
7. 至少一个正式支持的真实模型完成“取得证据、中断、新 session 恢复、继续决策、合法终态”的受控 smoke。

自动化主路径通过但真实模型 smoke 因外部服务不可用而无法判断时，只能报告“部分成功”，不能把 scripted model 的结果表述为完整成功。

## 2. 冻结边界

### 2.1 产品行为

- `Turn` 始终表示同一个用户问题；首次执行和每次继续或恢复分别创建 `Attempt 001`、`Attempt 002` 等。
- 运行中显示“停止”；停止后显示“继续”；可恢复错误显示“从断点处恢复”。停止和错误恢复调用同一个恢复命令，但文案按公开状态区分。
- checkpoint 无效时不显示恢复操作；不自动从头重跑，也不降级成旧的 retry 流程。
- 本次不提供“重新研究”、历史 checkpoint 选择、研究分支或同一 Turn 内切换模型。
- 重写仍创建新 Turn，并保持现有公共历史隐藏语义。
- 用户在前端切换模型仍只影响下一个新 Turn；恢复使用原 Turn 冻结的模型快照。
- 停止请求期间允许前端显示临时“正在停止”，但数据库不增加 `stopping` 状态。

### 2.2 架构边界

- PageIndex 继续只负责 identity、navigation、evidence、revision 和页面渲染；不把 Agent checkpoint、Attempt 或答案状态写入 PageIndex。
- 不修改 PageIndex 公共 API，不使用 `.local/runtime/sessions.sqlite3` 驱动 Agent 恢复。
- checkpoint 是完整、有界的系统状态快照，不是事件溯源；公开 Trace 不能替代 checkpoint。
- 不持久化 provider 原生 replay、旧 `call_id`、隐藏推理、完整请求响应、原始图片、完整 PDF、密钥或认证头。
- 不引入任务队列、租约、心跳、分布式 worker、远程日志系统或通用持久化框架。
- 不要求底层 HTTP 真正取消。停止事务提交后，旧执行只需失去写入资格，迟到结果在进程内被丢弃。

### 2.3 系统与模型职责

| 能力 | 系统负责 | 必须由 LLM 负责 |
| --- | --- | --- |
| 状态恢复 | 序列化、校验、持久化、恢复 Ledger、证据、预算和去重键 | 不参与读取或解释 checkpoint |
| 恢复后的下一步 | 构造正常语义上下文和恢复尾部，创建新 session | 根据已有研究状态重新决定检索、阅读、收敛或提交答案 |
| 停止和竞态 | 原子状态转换、写入资格检查、迟到结果丢弃 | 无需等待或确认停止 |
| 终态校验 | 执行严格 Schema、Ledger、scope、revision、证据和引用校验，并返回全部错误 | 根据结构化错误修正提交内容 |
| 自然语言推断 | 校验证据资格和 `claim_type`，不枚举措辞 | 生成符合语境的推断表达 |
| 可恢复性 | 检查 checkpoint、协议、模型快照、revision、容量和依赖条件 | 恢复后完成语义研究，不充当系统兼容性裁判 |
| 诊断 | 记录脱敏事件、usage、状态和完整代码栈 | 不输出隐藏推理，也不生成系统诊断事实 |

## 3. 当前实现基线与缺口

| 区域 | 可复用基线 | 当前缺口 |
| --- | --- | --- |
| 研究状态 | `ResearchContext` 已集中持有 Ledger、Observation、Handle、continuation、预算和控制状态 | 状态仅在内存；没有严格 snapshot DTO 和 restore 路径 |
| checkpoint 完整性 | `pageindex_agent/infrastructure/checkpoint_store.py` 已有版本、revision 和摘要校验 | 只被低层单元测试使用，没有生产保存、读取或恢复调用 |
| SQLite | 已有 `attempts`、`checkpoints`、`interaction_trace_events` 表 | 没有 checkpoint 仓储方法；Attempt 无序号和来源链；运行状态不具备 CAS 事务 |
| Runner | `ResearchTurnRunner.run()` 每次创建新模型 session | `_run_function_loop()` 每次重新创建 `ResearchContext`；`pending_outputs`、replay 游标和修复计数只在内存 |
| 预算与幂等 | `BudgetState` 已保存证据动作数、逻辑操作键、无进展状态和停止原因 | 状态未持久化；恢复会重新开始整轮 |
| Gateway | 已有后台线程、命令回执、SSE 和 Trace | `_attempt_id()` 固定 `_001`；pause 是协作式轮询；resume 复活原 Attempt 并重跑整轮 |
| 前端 | 已有停止、继续、重写操作和动态 SSE | Attempt ID 硬编码 `_001`；失败显示“新尝试”；无法表达 checkpoint 可恢复性 |
| 终态错误 | 当前 Attempt 可收到一个工具错误输出 | Pydantic 子错误被字符串化，校验阶段和字段路径丢失；最终统一成 `invalid_terminal_submission` |
| Trace | 一次 `EventStore.append()` 会给 SSE 和 Trace 写入相同事件 ID | checkpoint/Attempt 状态与事件不在同一事务；历史研究过程仍使用独立 `progress_events_json` 投影 |
| 日志 | provider 重试已有安全分类日志 | Gateway 泛化异常未记录 traceback；统一验证脚本没有阶段化失败日志合同 |
| 验证 | 已有 Python 测试、前端类型检查/构建、Playwright 功能脚本和统一 PowerShell 入口 | 没有真实 SQLite 重开恢复、并发 resume、迟到结果隔离和真实模型恢复 smoke |

现有 `ObservationRegistry`、`Observation` 和 `ResearchContext` 是实际接线对象。实施时必须序列化这些真实对象，不能假设尚未接入主流程的另一套 Evidence Ledger 已经可以直接复用。

## 4. 目标执行流程

一次正常研究和后续恢复按以下流程运行：

1. 新问题在一个 SQLite 事务中创建 Turn、`Attempt 001`、模型快照和初始 checkpoint。
2. Gateway 启动 `Attempt 001`；Runner 创建模型 session，并从初始 snapshot 构造 `ResearchContext`。
3. 每次预算预留、工具结果提交、Ledger 修订或终态拒绝到达稳定边界时，Runner 通过窄回调请求保存 checkpoint。
4. 仓储在同一事务中更新 Attempt 的 checkpoint 引用、最新 checkpoint 和必要的公开事件；提交后 EventStore 才向 SSE 订阅者广播该事件。
5. 用户点击停止时，仓储对当前活动 Attempt 执行 `running -> paused` 条件更新。事务先提交即立即成功，旧线程随即失去所有持久写入和公开事件发布资格。
6. 迟到模型或工具结果只在内部诊断中记录脱敏 `late_result_discarded` 元数据，不保存正文，也不增加公开 Trace。
7. 用户点击“继续”或“从断点处恢复”时，系统验证来源 Attempt 的最新 checkpoint；验证失败时不创建新 Attempt。
8. 验证成功后，同一 Turn 创建递增的新 Attempt，复制原模型快照，恢复严格状态，创建新的 provider session，并由 LLM 从当前研究语义继续决策。

## 5. 目标代码合同

### 5.1 严格研究快照

新增 `pageindex_agent/research/checkpoint.py`，只负责研究语义快照，不负责数据库。建议提供：

- `ResearchCheckpointState`：严格 Pydantic 根对象，`extra="forbid"`；
- `snapshot_context(context, metadata)`：从当前真实 `ResearchContext` 生成有界快照；
- `restore_context(request, snapshot, recovery)`：恢复并重新执行全部 Pydantic 与业务不变量；
- `research_protocol_fingerprint(...)`：对稳定 Prompt 版本、按固定顺序排列的工具目录和严格工具 Schema 做规范化哈希；
- `RecoveryContext`：只包含恢复原因、上一条安全结构化错误和新 Attempt 身份。

快照聚合必须覆盖：

- Turn、冻结 scope、文档 revision、模型 profile、provider、能力和推理档位；
- Research Ledger 当前版本、条目状态、修订事件和声明条目集合；
- citation 合格的 Observation、有界文本或视觉 finding、内容哈希、EvidenceLink 和 revision-bound source ref；
- 有效的 ResultSet、Handle、continuation、引用注册表、ID 计数器和去重身份；
- `BudgetState`、已计费逻辑操作键、无进展状态、上下文预算和 finalization 控制状态；
- 最近一次安全结构化错误和公开事件高水位。

明确排除：

- `AttachmentRegistry` 中的 base64 字节；
- `pending_outputs`、未开始的并行调用、旧 `call_id` 和 provider replay；
- 未校验的模型响应或工具结果；
- API key、认证头、原始异常附带载荷和隐藏推理。

终态修复次数属于 Attempt 局部状态。checkpoint 可记录来源 Attempt 的诊断计数，但恢复到新 Attempt 时计数从零开始；finalization 模式、最近错误、证据和 Ledger 不重置。

`pageindex_agent/infrastructure/checkpoint_store.py` 继续负责外层版本、来源 Attempt、revision 指纹和摘要校验。研究层快照和基础设施完整性封装不合并成一个泛化存储模块。

### 5.2 Attempt 与仓储事务

扩展 `Attempt` 和 `attempts` 表：

- `attempt_number`：同一 Turn 内从 1 递增；
- `source_attempt_id`：恢复来源，首次执行为空；
- `resume_reason`：`initial`、`manual_continue`、`error_recovery` 或 `startup_recovery`；
- `protocol_fingerprint`：恢复兼容性判断；
- 保留现有 `profile_snapshot_json`、`checkpoint_ref` 和错误字段。

增加唯一约束：

- `(turn_id, attempt_number)` 唯一；
- 同一来源 Attempt 最多创建一个直接恢复 Attempt；
- 同一 Turn 同时最多一个 `running` Attempt。

现有数据库使用幂等 schema migration 增加字段和索引，不删除用户会话。旧 Turn 没有 Attempt 时只保留历史读取兼容，不补造可恢复 checkpoint，也不把旧失败记录伪装成可恢复。

在 `ConversationRepository` port 和 `SQLiteConversationRepository` 中增加窄方法：

- `begin_turn_with_attempt(...)`：原子创建 Turn、首个 Attempt 和初始 checkpoint；
- `get_attempt()`、`latest_attempt()`、`list_attempts()`；
- `load_latest_checkpoint()`；
- `commit_stable_checkpoint()`：条件校验活动 Attempt 后覆盖该 Attempt 的最新 checkpoint；
- `pause_attempt()`：`running -> paused` CAS，并提交规范公开事件；
- `create_recovery_attempt()`：校验来源链和活动约束后创建下一 Attempt；
- `finish_attempt()`：提交 completed/error/interrupted 与最后 checkpoint；
- `mark_running_attempts_interrupted()`：启动恢复遗留运行状态；
- `append_public_event()`、`list_turn_events()`：统一公开事件来源。

所有会改变用户可见执行状态的事务，同时写入 Attempt 状态、checkpoint 引用和对应公开事件。方法返回已提交的事件对象，Gateway 在事务外广播。Turn 的公开状态由最新 Attempt 和 checkpoint 校验结果派生，恢复资格不得依赖可漂移的第二份状态。

### 5.3 Runner 执行端口

`ResearchTurnRunner` 不直接依赖仓储。通过一个小型执行 hooks 对象接收：

- `commit_checkpoint(boundary, state)`：稳定边界提交；
- `assert_attempt_active(stage)`：模型、工具、进度或终态结果写入前确认所有权；
- `record_internal_event(kind, safe_metadata)`：记录不公开的迟到结果和异常诊断。

`run()` 增加 restored snapshot、恢复原因和 hooks 参数。正式函数循环按以下边界调用 hooks：

1. 初始上下文建立后；
2. 外部证据调用的逻辑操作键和预算预留后、请求发出前；
3. 外部结果返回后、持久状态和公开事件写入前；
4. 工具结果、Observation、EvidenceLink、Handle、continuation 或 Ledger 完整提交后；
5. finalization 进入、终态拒绝和安全结构化错误更新后；
6. 合法终态或分类失败提交前。

停止后旧线程可以继续占用内存直到请求返回，但所有 checkpoint、公开事件、进度投影和终态写入必须先通过 Attempt 所有权检查。失去所有权时抛出内部控制异常并安静结束，不把迟到正文带入日志。

恢复时 `configure_turn()` 仍接收正常的 `context.model_context()`。新的动态尾部只描述恢复原因、上一条安全错误和下一步协议约束；不得传入 checkpoint ID、摘要、数据库字段、事件序号、旧 `call_id` 或 provider replay。

### 5.4 模型快照与 session 创建

`AgentApplicationService.execute_turn()` 改为显式执行 `attempt_id`，并按该 Attempt 的 profile snapshot 创建 Runner/session。建议在 `bootstrap.py` 提供 `runner_factory(profile_snapshot)`，保留测试注入现有固定 Runner 的能力。

恢复前系统只做轻量、无语义的必要检查：

- profile snapshot 能映射到当前受支持适配器；
- 对应凭据存在；
- PageIndex 健康且 frozen revision 仍可访问；
- checkpoint、协议指纹、scope、revision 和上下文容量有效。

不额外发送一个与研究无关的 LLM 探针。创建新 Attempt 后的第一次 `next_step()` 同时是实际 provider 可用性验证和恢复后的下一项研究决策；若 provider 仍不可用，新 Attempt 分类失败，但来源 checkpoint 继续保留，可再次从最新失败 Attempt 恢复。

### 5.5 Gateway、API 与前端 DTO

保留现有 pause/resume 路径，移除前端对 retry 的依赖：

- `POST /api/v1/turns/{turn_id}/attempts/{attempt_id}/pause`
- `POST /api/v1/turns/{turn_id}/attempts/{attempt_id}/resume`
- `POST /api/v1/turns/{turn_id}/rewrite`

`resume` 同时接受合法 paused、error 和 interrupted 来源 Attempt。服务端根据来源状态确定 `resume_reason`；重复 command ID 返回同一结果，并发恢复最多创建一个新 Attempt。

Turn DTO 增加一个服务端派生的执行视图：

```json
{
  "attemptId": "attempt_turn_x_002",
  "attemptNumber": 2,
  "publicStatus": "recoverable_error",
  "primaryAction": "resume_from_checkpoint",
  "checkpointAvailable": true
}
```

`publicStatus` 只允许：`running`、`paused`、`recoverable_error`、`unrecoverable_error`、`completed`。`primaryAction` 只允许：`pause`、`continue`、`resume_from_checkpoint` 或 `null`。前端只负责映射中文文案，不自行猜测恢复资格。

前端不再构造 `attempt_${turnId}_001`，而是始终使用 API 返回的最新 Attempt ID。点击操作后立即显示请求中状态；resume 成功返回新 Attempt ID 后，立刻切换 SSE 订阅和活动状态。

### 5.6 统一事件与日志

`interaction_trace_events` 成为公开研究过程的唯一持久事件来源。现有 `sse_events` 表可为数据库兼容保留，但新代码不再把它作为另一份事实：

- 仓储事务写入 canonical event；
- `EventStore` 在提交后只广播已提交事件；
- replay 和 Trace API 从 canonical event 读取；
- Turn 历史中的研究过程由同一事件投影，不再以 `progress_events_json` 生成无 ID 的平行记录；
- Trace API 聚合同一 Turn 的全部 Attempt，并按 Attempt 序号和事件序号稳定排序。

内部诊断事件和公开事件明确分开。`late_result_discarded` 只记录 Attempt、调用类型、安全调用标识和丢弃原因，不进入公开 Trace，不保存结果正文。

新增轻量本地诊断模块，使用 Python `logging` 和有界轮转文件：

- Gateway、Application、Runner 未处理异常记录完整 traceback、文件和行号；
- API、公开 Trace 和 SSE 只返回脱敏错误码与安全文案；
- 日志格式化前移除配置中的真实密钥、Authorization 值和测试注入密钥；
- 日志默认写入 `.local/runtime/logs/`，不新增远程采集依赖。

## 6. 纵向切片总览

| 切片 | 可演示结论 | 依赖 | 完成后应用状态 |
| --- | --- | --- | --- |
| S1 可序列化研究状态探针 | 真实 Runner 状态可以保存、恢复，并生成语义等价的下一次模型输入 | 无 | 现有功能保持可运行，恢复能力由确定性探针证明 |
| S2 SQLite checkpoint 与多 Attempt | checkpoint 真实写入、关闭数据库后重开；同一 Turn 可创建递增 Attempt | S1 | 正常研究路径继续工作，后端具备恢复事实来源 |
| S3 立即停止与统一恢复 | 停止立即生效；继续/错误恢复从 checkpoint 创建新 Attempt；前端提供正确按钮 | S2 | 用户可完成停止、继续和从错误断点恢复 |
| S4 终态修复、统一 Trace 与日志 | 模型看到全部终态子错误；左右事件一一对应；开发日志保留脱敏 traceback | S3 | 故障可诊断，终态中断可继续修复 |
| S5 统一验收与真实模型 smoke | 自动化、定向故障和真实模型恢复证据形成统一结论 | S1-S4 | 可以按成功、部分成功、失败或未知交付 |

## 7. 切片 S1：可序列化研究状态纵向探针

### 7.1 用户场景和演示结论

场景：研究已经创建 Ledger、读取文档并登记 Observation。进程内在稳定边界保存状态，关闭原模型 session，使用新 session 恢复；新 session 看到相同研究语义，不重复已完成读取，并形成合法答案。

本片只证明最危险的技术假设：当前 `ResearchContext` 能完整、严格、有界地往返。它不声称已具备跨进程或前端恢复。

### 7.2 实施任务

修改：

- `pageindex_agent/research/state.py`
- `pageindex_agent/research/graph.py`
- `pageindex_agent/research/contracts.py`
- `pageindex_agent/model_contracts.py`
- `pageindex_agent/ports.py`

新增：

- `pageindex_agent/research/checkpoint.py`
- `tests/pageindex_agent/test_research_checkpoint.py`

任务：

1. 为当前真实 Registry 和状态对象定义明确的 snapshot/restore 转换，不直接序列化 `__dict__`。
2. 对所有列表、文本、ResultSet、Handle 和 continuation 复用现有上限；为快照整体增加可配置但固定默认的字节上限。
3. 保存必要 ID 计数器和去重集合，避免恢复后生成冲突 ID。
4. 排除 attachment 字节、provider replay 和待执行队列；视觉证据只保存稳定 source ref 和已登记 finding。
5. 把 Attempt 局部的协议修复计数与语义 finalization 状态分开。
6. 让 Runner 能接收 restored context 和恢复尾部，但先使用内存 checkpoint sink。
7. 建立协议指纹纯函数和固定顺序，动态问题、历史和研究状态不得进入指纹。

### 7.3 自动化验证

- snapshot -> JSON -> restore -> snapshot 严格相等；只允许来源/目标 Attempt 身份和恢复原因按合同变化。
- 恢复前后 `context.model_context()` 的研究语义等价。
- 捕获恢复后第一次模型输入，确认没有 checkpoint、摘要、数据库字段、旧 `call_id` 和 provider replay。
- Ledger、Observation、EvidenceLink、Handle、continuation、预算、逻辑操作键、无进展和 finalization 分别往返。
- base64 图片、密钥样本和超长未界定文本不能进入快照。
- scripted model 在恢复后不会重复已完成逻辑操作，能够继续提交答案。
- 快照损坏、缺字段、未知字段、超限和不变量错误全部被拒绝。

建议命令：

```powershell
uv run --frozen --no-sync pytest tests/pageindex_agent/test_research_checkpoint.py tests/pageindex_agent/test_research_budget_terminal.py tests/pageindex_agent/test_research_ledger.py -q
```

### 7.4 人工 smoke

运行一个确定性 Markdown 研究场景，打印脱敏的 snapshot 字段名、大小、恢复前后预算和 Observation 数量。不得打印 Observation 全文或附件字节。

### 7.5 退出条件与提交点

- 新 session 能在不使用旧 replay 的情况下继续研究。
- 快照遗漏任一会导致重复计费、证据丢失或错误 finalization 的状态时，不进入 S2。
- 应用现有正常研究测试继续通过。

建议提交：`实现可序列化研究检查点状态`

## 8. 切片 S2：真实 checkpoint 与同一 Turn 多 Attempt

### 8.1 用户场景和演示结论

场景：研究完成一个稳定证据步骤后关闭 Agent 数据库，再重新打开。系统能读取最新 checkpoint，验证摘要、协议和 revision，并在同一 Turn 创建 `Attempt 002`。

本片证明真实 SQLite 持久化和 Attempt 链，不包含最终前端操作。

### 8.2 实施任务

修改：

- `pageindex_agent/domain.py`
- `pageindex_agent/ports.py`
- `pageindex_agent/infrastructure/sqlite_repository.py`
- `pageindex_agent/infrastructure/checkpoint_store.py`
- `pageindex_agent/application.py`
- `pageindex_agent/bootstrap.py`
- `pageindex_agent/infrastructure/model_adapter.py`
- `tests/pageindex_agent/test_checkpoint_store.py`
- `tests/pageindex_agent/test_sqlite_repository.py`

新增：

- `tests/pageindex_agent/test_recovery_lifecycle.py`

任务：

1. 添加 Attempt 序号、来源、恢复原因和协议指纹迁移；为新数据库更新 SCHEMA。
2. 将首个 Attempt 和初始 checkpoint 的创建移到应用/仓储事务，不再由 Gateway 先建 Turn 再补 Attempt。
3. 实现每个 Attempt 只保留一个最新 checkpoint 的覆盖写入；Attempt 结束后保留最后快照。
4. `commit_stable_checkpoint()` 同时检查 Attempt 仍是活动执行，防止失去所有权的线程覆盖新状态。
5. `create_recovery_attempt()` 使用事务和唯一约束分配下一个序号，复制原模型快照，不读取当前前端模型选择。
6. `execute_turn()` 改为 `execute_attempt(turn_id, attempt_id, ...)`，按 Attempt profile snapshot 创建 session。
7. 启动时先把所有遗留 `running` Attempt 标记为 `interrupted`，再对外提供 bootstrap 状态。
8. 保持旧历史可读，但不为旧记录制造 checkpoint 或恢复资格。

### 8.3 自动化验证

- 使用真实临时 SQLite 文件写入 checkpoint，关闭 repository，重新打开后完整恢复。
- 同一 Turn 的 Attempt 序号严格递增，旧 Attempt 状态和 checkpoint 不被覆盖。
- 两个线程并发创建恢复 Attempt，最多一个成功。
- checkpoint 摘要损坏、Schema 不符、协议指纹不符、scope/revision 变化、模型快照不符和容量超限均在创建新 Attempt 前失败。
- 初次正常完成路径仍只创建一个 Turn 和一个 Attempt。
- Gateway 重启后遗留 `running` Attempt 变为 `interrupted`，completed/paused/error 不变化。
- 当前直接调用 Application 的测试和 smoke 也会创建合法 Attempt，不依赖 Gateway 补数据。

建议命令：

```powershell
uv run --frozen --no-sync pytest tests/pageindex_agent/test_checkpoint_store.py tests/pageindex_agent/test_sqlite_repository.py tests/pageindex_agent/test_recovery_lifecycle.py -q
```

### 8.4 人工 smoke

使用本地确定性数据启动一次研究，在出现 checkpoint 后停止进程并重启。通过 API 查看同一 Turn 的 `Attempt 001=interrupted`，执行后端恢复命令后得到 `Attempt 002=running`。

### 8.5 退出条件与提交点

- 真实数据库重开后恢复，不允许用内存对象或固定 fixture 冒充。
- 恢复读取失败时不创建 Attempt，也不改变来源 Attempt。
- 所有 session 均按 Attempt 模型快照创建。

建议提交：`持久化研究检查点和多次尝试`

## 9. 切片 S3：立即停止、迟到结果隔离与统一恢复入口

### 9.1 用户场景和演示结论

场景一：LLM 请求进行中点击停止，API 立即返回已停止；请求稍后返回也不改变页面和公开 Trace。点击“继续”后在同一 Turn 创建新 Attempt 并接着研究。

场景二：provider、PageIndex 或研究协议错误中断后，页面显示“从断点处恢复”。依赖恢复后点击按钮，从最新 checkpoint 继续，不重新执行已完成研究。

### 9.2 后端实施任务

修改：

- `pageindex_agent/gateway/app.py`
- `pageindex_agent/gateway/dto.py`
- `pageindex_agent/gateway/events.py`
- `pageindex_agent/gateway/commands.py`
- `pageindex_agent/application.py`
- `pageindex_agent/research/graph.py`
- `pageindex_agent/research/tools.py`
- `tests/pageindex_agent/test_gateway.py`
- `tests/pageindex_agent/test_recovery_lifecycle.py`

任务：

1. 删除固定 `_attempt_id(turn_id) -> _001` 假设，所有读取、SSE、Trace 和命令均查真实 Attempt。
2. stop（兼容现有 pause 路由）命令直接执行 SQLite CAS 事务并返回停止结果，不等待 Runner 抛出 `PauseRequested`。
3. 所有 Runner 回调、工具完成点、进度事件和终态提交前检查 Attempt 所有权。
4. 失去所有权后只记录脱敏 `late_result_discarded` 内部事件，丢弃结果正文和未开始调用。
5. resume 命令同时服务手动继续和错误恢复；先完整校验来源 checkpoint，再原子创建新 Attempt。
6. 保留命令回执幂等，并以数据库唯一约束处理不同 command ID 的并发恢复。
7. 预检失败保持来源状态和 checkpoint，不创建空 Attempt。
8. 移除旧 retry 创建新 Turn 的主流程；重写流程保持不变，并且停止态重写不得被全局活动 Turn 检查阻塞。

### 9.3 前端实施任务

修改：

- `pageindex_agent/ui/history_component_frontend/src/lib/api.ts`
- `pageindex_agent/ui/history_component_frontend/src/types.ts`
- `pageindex_agent/ui/history_component_frontend/src/store.ts`
- `pageindex_agent/ui/history_component_frontend/src/main.tsx`
- `pageindex_agent/ui/history_component_frontend/src/styles.css`

任务：

1. 使用 Turn 执行视图中的真实 Attempt ID、公开状态和主操作。
2. `running` 显示“停止”，`paused` 显示“已停止/继续”，`recoverable_error` 显示“从断点处恢复”。
3. `unrecoverable_error` 不显示恢复按钮，但保留安全错误说明和重写入口。
4. 删除“新尝试”按钮，避免与断点恢复重复。
5. stop 请求中显示“正在停止”；resume 请求中按来源显示“正在继续”或“正在恢复”，禁用重复点击。
6. resume 成功后立即清理旧 Attempt 的 live events、切换活动 Attempt 和 SSE，再刷新 Turn/Trace 查询。
7. 页面重载后从 API 恢复最新 Attempt 和活动状态，不依赖内存 store 猜测。

### 9.4 自动化验证

- 用阻塞 scripted session 控制模型请求返回时机，验证 pause 先提交和模型先完成两种顺序。
- 用阻塞 PageIndex fake 控制工具请求返回时机，验证预算预留保留、迟到结果丢弃和恢复后不重复扣费。
- 相同 command ID 重放返回同一 Attempt；两个不同 command ID 并发 resume 最多创建一个 Attempt。
- checkpoint 无效、revision 变化、凭据缺失和 PageIndex 不可用时不创建 Attempt。
- pause API 响应不依赖模型/工具请求结束。
- 前端功能测试检查按钮文案、loading 反馈、SSE 切换和重复点击保护。
- 功能测试捕获浏览器 `pageerror` 和非预期 console error；本片不要求视觉截图。

建议命令：

```powershell
uv run --frozen --no-sync pytest tests/pageindex_agent/test_recovery_lifecycle.py tests/pageindex_agent/test_gateway.py -q
```

```powershell
npm run typecheck
npm run build
```

### 9.5 人工 smoke

在浏览器中分别于“模型调用中”和“页面读取中”点击停止，确认按钮立即变为“继续”；等待原请求完成，页面仍保持已停止。点击继续后确认同一问题下出现新 Attempt，已获得证据和预算不回退。停止后提交重写、删除会话和修改范围也必须成功，不得出现 `active_turn_conflict`。

### 9.6 退出条件与提交点

- 停止事务提交后，不得再出现旧 Attempt 的公开 evidence、answer、complete 或 error 事件。
- 继续和错误恢复均创建新 Attempt，不复活旧 Attempt。
- 页面不再出现“新尝试”或硬编码 `_001`。

建议提交：`实现立即停止和断点继续`

## 10. 切片 S4：终态修复、统一 Trace 与开发日志

### 10.1 用户场景和演示结论

场景：模型提交的最终答案同时违反多个字段和业务约束。当前模型一次收到所有安全子错误；若本 Attempt 修复耗尽，页面显示“从断点处恢复”。恢复后新 session 保留证据和 finalization 语义，并继续修复答案。

开发者同时能在本地日志看到原始代码调用栈，而用户和公开 Trace 只看到安全错误。

### 10.2 终态和 Schema 实施任务

修改：

- `pageindex_agent/research/graph.py`
- `pageindex_agent/research/contracts.py`
- `pageindex_agent/research/tools.py`
- `pageindex_agent/infrastructure/model_adapter.py`
- `pageindex_agent/infrastructure/openai_transport.py`
- `tests/pageindex_agent/test_research_budget_terminal.py`
- `tests/pageindex_agent/test_prompt_contract.py`
- `tests/pageindex_agent/test_unified_responses.py`

任务：

1. 把 Pydantic `ValidationError` 转成稳定最小对象：`code`、`stage`、`errors[{type,path,message}]`。
2. 一次返回全部独立子错误，禁用 `input`、`ctx`、URL 和原始模型载荷等不安全字段。
3. 为 Ledger、证据、scope、revision 和终态映射错误补充明确 `stage` 和字段路径。
4. 最新结构化终态错误和 finalization 状态进入稳定 checkpoint；新 Attempt 的修复次数归零。
5. 删除 `graph.py` 中 inference 文本必须包含 `may/might/可能/推断` 等固定关键词的检查。
6. 保留 `claim_type`、证据资格、Ledger、scope、revision 和引用约束，不由系统改写模型自然语言。
7. 遍历全部模型函数 Schema，验证根节点均为严格 `object`，嵌套对象关闭未声明字段并显式定义 required、nullable 和 enum。

### 10.3 Trace 和日志实施任务

修改：

- `pageindex_agent/infrastructure/sqlite_repository.py`
- `pageindex_agent/gateway/events.py`
- `pageindex_agent/gateway/app.py`
- `pageindex_agent/application.py`
- `pageindex_agent/trace.py`
- `scripts/start_agent_workspace.ps1`
- `scripts/verify_agent_workspace_browser.py`

新增：

- `pageindex_agent/diagnostics.py`

任务：

1. 将公开 progress、模型调用、工具调用、证据、checkpoint、状态、错误和终态统一写入 canonical event。
2. 左侧研究过程和右侧 Trace 直接消费同一事件投影，并保留事件 ID。
3. Trace API 跨 Attempt 返回同一 Turn 的完整事件链；SSE 仍订阅当前 Attempt。
4. checkpoint 提交后、SSE 广播前崩溃时，重连客户端能从数据库读取已提交事件。
5. Gateway、Application 和 Runner 的未知异常使用脱敏 traceback 日志，不再无日志吞掉 `except Exception`。
6. 配置有界本地日志文件；记录安全的 turn/attempt/event ID、异常类型、文件行号和栈，不记录密钥、隐藏推理或完整 provider 载荷。
7. 浏览器运行错误只由功能测试捕获，不新增前端遥测或远程上报。

### 10.4 自动化验证

- 一个 `submit_answer` 同时制造多个 Pydantic 错误，断言模型收到全部类型、路径和安全说明。
- 终态业务错误和 Schema 错误使用一致外层结构，但保留各自错误码和阶段。
- 修复耗尽后 checkpoint 包含 finalization 和最近安全错误；新 Attempt 修复次数从零开始。
- 多种不含固定关键词但语义合法的 inference 文本通过；无证据 inference 仍失败。
- 遍历所有正式工具 Schema，断言严格根对象合同。
- 左侧和右侧同一动作事件 ID 完全一致，跨 Attempt 顺序稳定。
- 模拟 checkpoint 事务提交后、不广播 SSE 即重启，Trace 和页面状态仍能恢复。
- 注入包含测试密钥的异常，开发日志保留 traceback 和文件行号，但密钥被替换；API/Trace 只有 `internal_error`。

### 10.5 人工 smoke

通过 scripted terminal session 触发一次多错误提交，检查右侧 Trace 能看到“终态提交被拒绝”的安全阶段和错误数量；恢复后继续到合法答案。无需截图，只记录事件 ID、Attempt 链和测试结果。

### 10.6 退出条件与提交点

- 模型不再只收到模糊 `invalid_terminal_submission`。
- 公开事件只有一份持久事实，左右展示可按 ID 一一对应。
- 开发日志可诊断代码级异常且通过脱敏测试。

建议提交：`完善终态错误和统一研究追踪`

## 11. 切片 S5：统一验证与真实模型恢复 smoke

### 11.1 用户场景和演示结论

场景：通过一个统一入口重置最小 fixture，运行静态检查、研究状态、SQLite、Gateway、前端功能和定向故障测试；随后选择一个正式支持的真实模型，通过真实 Agent 路径完成中断和恢复研究。

### 11.2 实施任务

修改：

- `scripts/verify_agent_workspace.ps1`
- `scripts/verify_agent_workspace_browser.py`
- `scripts/agentic_rag_smoke.py`
- `scripts/prepare_agent_demo_data.py`
- `README.md`
- `docs/backend-environment.md`

任务：

1. 为统一验证脚本增加阶段执行器，记录阶段名、实际命令、退出码和完整输出。
2. 确定性 fixture 写入 `.local/scratch/`；pytest、uv、npm、Playwright 和日志进入 `.local/runtime/`；构建产物进入 `.local/artifacts/`。
3. 任一阶段失败立即返回非零状态，同时保留失败阶段日志。
4. 增加恢复功能测试：真实业务 SQLite、真实 API/SSE、真实 Runner、scripted model、确定性 PageIndex transport。
5. 只在四个关键边界做故障注入：停止事务前后、checkpoint 后/SSE 前、终态拒绝后、并发 resume。
6. 扩展真实 smoke 支持在获得证据事件后停止或受控中断，关闭并重建应用，使用新 provider session 恢复并形成合法答案。
7. smoke 记录 profile、模型、Attempt 链、checkpoint 摘要状态、安全 usage、答案状态和引用；不记录密钥、隐藏推理或完整 provider 载荷。
8. 用户文档统一使用中文说明继续、从断点恢复、日志位置和验证命令；Spec 和 Plan 不作为实施后的用户手册重复维护。

### 11.3 统一验证命令

确定性全量验证：

```powershell
powershell -ExecutionPolicy Bypass -File scripts/verify_agent_workspace.ps1 -Reset
```

脚本内部至少串联：

```powershell
uv run --frozen --no-sync ruff check index_tree pageindex_agent pageindex_environment tests
uv run --frozen --no-sync pytest tests/pageindex_agent tests/backend -q
npm run typecheck
npm run build
uv run --frozen --no-sync python scripts/verify_agent_workspace_browser.py --frontend-root .local/artifacts/agent-workspace
```

真实模型恢复 smoke 应作为同一脚本的显式可选阶段，要求调用者提供文档、问题和 profile。建议使用已有 PDF `reference/P06_Structural_Deep_Clustering_Network.pdf`，问题限制为一个可由少量页面证据回答的事实问题；若该本地文件不存在，则由参数传入另一份 PDF，不把测试数据复制到源码目录。

示例接口形态：

```powershell
powershell -ExecutionPolicy Bypass -File scripts/verify_agent_workspace.ps1 -Reset -LiveRecovery -Document reference/P06_Structural_Deep_Clustering_Network.pdf -Profile deepseek-v4-flash
```

具体 profile 名以实施时 `config/agent.toml` 的正式 ID 为准，不在脚本中硬编码模型能力。DeepSeek 无视觉能力时，smoke 只使用文本证据工具；GPT profile 可覆盖 PDF 页面视觉路径，但不作为本功能唯一验收模型。

### 11.4 真实与替代能力声明

| 证据 | 能证明 | 不能证明 |
| --- | --- | --- |
| 快照单元测试 | 字段完整性、边界和不变量 | SQLite 原子性、真实模型理解 |
| 真实 SQLite 集成测试 | 进程重开、Attempt 链、checkpoint 事实 | provider 可用性和语义质量 |
| scripted model Gateway 测试 | API、SSE、竞态、幂等、上下文投影 | 真实 LLM 能否理解恢复后的研究状态 |
| 浏览器功能测试 | 按钮、反馈、重连、事件同步 | 后端状态本身正确，除非同时检查 API/SQLite |
| 真实模型恢复 smoke | 当前正式模型能在新 session 中理解并完成恢复 | 所有模型、所有文档和长期稳定性 |

### 11.5 退出条件与提交点

- 统一确定性验证全绿。
- 四个定向故障边界均有可复现自动化证据。
- 至少一个正式支持模型完成真实恢复 smoke，才能报告完整成功。
- 上游不可用时记录错误分类和“未知”，整体最多报告部分成功。
- 根目录没有新增临时输出，所有未跟踪文件均经过检查。

建议提交：`补齐断点恢复端到端验证`

## 12. Spec 验收场景映射

| Spec 场景 | 主要切片 | 自动化证据 |
| --- | --- | --- |
| 1. 首次研究正常完成 | S2 | 初始 Turn/Attempt 集成测试及既有回归 |
| 2. 模型调用中立即停止 | S3 | 阻塞 session + pause CAS 测试 |
| 3. 工具调用中停止且预算不重复 | S3 | 阻塞 PageIndex transport + 预算断言 |
| 4. 同一 Turn 新 Attempt 继续 | S2、S3 | SQLite Attempt 链 + Gateway resume |
| 5. 临时依赖错误恢复 | S3 | 预检失败不建 Attempt、恢复后成功 |
| 6. Gateway 重启恢复 | S2 | 真实数据库关闭/重开测试 |
| 7. 已完成逻辑操作不重复 | S1、S3 | operation key 与调用计数断言 |
| 8. 多终态错误一次返回 | S4 | 多错误 terminal fixture |
| 9. finalization checkpoint 继续修复 | S1、S4 | 修复耗尽后新 Attempt 测试 |
| 10. 不兼容 checkpoint 拒绝 | S1、S2 | 参数化资格校验测试 |
| 11. 幂等和并发 resume | S2、S3 | command replay + 并发事务测试 |
| 12. 左右 Trace 和 SSE 同步 | S4 | 同事件 ID、断线 replay 测试 |
| 13. checkpoint 不进入 LLM 输入 | S1、S2 | 捕获新 session 首次输入 |
| 14. 移除固定 inference 关键词 | S4 | 多表达参数化终态测试 |
| 15. 真实模型恢复 | S5 | 脱敏 live smoke 记录 |
| 16. 构建和运行时完整日志 | S4、S5 | 确定性失败探针和密钥脱敏测试 |

## 13. 实施顺序与阶段提交

严格按 S1 -> S2 -> S3 -> S4 -> S5 推进。每片必须在独立提交前满足本片退出条件，不能把所有改动堆到最后一次提交。

建议提交顺序：

1. `实现可序列化研究检查点状态`
2. `持久化研究检查点和多次尝试`
3. `实现立即停止和断点继续`
4. `完善终态错误和统一研究追踪`
5. `补齐断点恢复端到端验证`

提交前只暂存本片相关文件。当前工作树已有用户修改和手动归档，不回滚、不覆盖，也不把无关改动混入上述提交。

## 14. 风险与停止条件

### 14.1 最高风险

1. **快照遗漏真实状态**：会导致恢复后重复计费、证据丢失或错误终态。S1 必须先证明完整往返。
2. **状态和事件跨连接提交**：会导致页面与 checkpoint 不一致。S2/S4 必须把 canonical event 写入同一仓储事务，广播放在提交后。
3. **停止后的隐式写入**：工具或日志回调可能绕过 Gateway。S3 必须覆盖所有持久写入和公开事件出口。
4. **模型快照无法重建 session**：当前 Application 持有单一 Runner。S2 必须先完成按快照创建 session，再开放恢复 API。
5. **checkpoint 体积失控**：Observation、ResultSet 或视觉数据可能膨胀。S1 必须建立字段和总字节上限，并排除附件。
6. **结构化错误泄漏原始输入**：Pydantic 默认错误可能包含 input/context。S4 必须只映射白名单字段。
7. **旧数据迁移误判可恢复**：旧 Turn 没有可信 checkpoint。迁移只保证可读，不补造恢复资格。

### 14.2 必须停止并重新评估的情况

- 无法在不保存 provider replay 或原始图片的前提下恢复关键研究语义；
- snapshot 在合理上限内无法容纳当前一次正常研究；
- 原模型快照不能在现有配置中稳定重建 session，需要改变“同一 Turn 不切模型”的产品合同；
- 需要修改 PageIndex 公共 API 或把 Agent 状态写入 PageIndex 才能继续；
- 正式 provider 无法接受严格 object 工具 Schema，需要放宽已确认协议；
- 为实现停止必须引入任务队列、分布式租约或底层强制取消。

以上情况会改变已确认 Spec 或显著扩大工程范围，不能在实现中自行假设。

## 15. 完成定义

只有同时满足以下条件，实施才算完成：

- 研究状态由严格、有界、版本化的快照真实往返；
- SQLite 保留每个 Attempt 的最后稳定 checkpoint，进程重启后可恢复；
- 同一 Turn 支持递增 Attempt，旧 Attempt 和事件链保留；
- 停止立即生效，迟到结果无法写入状态或公开 Trace；
- 继续和错误恢复均从最新 checkpoint 创建新 Attempt，不从头重跑；
- 恢复使用原模型快照、新 provider session 和正常语义上下文；
- 终态校验返回全部最小结构化错误，所有模型函数 Schema 根为严格 object；
- 固定 inference 关键词检查已移除，其他证据和边界校验不回退；
- 左侧研究过程、右侧 Trace 和 SSE 使用同一公开事件 ID；
- 开发日志保留脱敏完整 traceback，API 和公开事件不泄漏敏感数据；
- 前端按钮、即时反馈、刷新恢复、幂等和并发行为通过功能测试；
- 统一验证命令通过，输出和缓存均位于既有 `.local/` 分类目录；
- 至少一个正式支持的真实模型完成恢复 smoke；
- 既有研究、证据、引用、模型选择、重写和 PageIndex API 回归继续通过。

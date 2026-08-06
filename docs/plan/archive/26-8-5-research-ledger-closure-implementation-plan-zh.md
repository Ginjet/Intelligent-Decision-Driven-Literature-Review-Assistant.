# Research Ledger 闭环实施计划

状态：待实施

日期：2026-08-05

对应 Spec：

- `.scratch/research-ledger-closure/spec.md`

稳定后端边界：

- `docs/backend-api.md`

## 1. 计划定位与交付规则

本计划只覆盖 Research Ledger 闭环、项目终态、`completion_basis`、上下文直答和最终状态推导。
它是 Agent 侧协议升级，不修改 PageIndex HTTP API、搜索算法、文档解析器或 Backend 的 identity、
navigation、evidence、scope 和 revision 语义。

本计划采用一个连续实施单元。内部阶段用于依赖排序、逐步验证和恢复，不代表可以单独交付的功能。
只有所有代码、协议、测试和验收场景同时通过，计划才算完成。任一核心场景仍为失败、未知或绕过
账本闭环，计划保持未完成。

实施期间必须：

- 保留工作区中已有的用户改动，特别是研究工具和检索场景测试中的未提交修改；
- 不修改或删除用户的 `.env.local`、`.venv`、workspace、SQLite 数据库、受控文档和未知材料；
- 所有 pytest、uv 缓存、日志和临时运行数据写入 `.local/runtime/`；
- 正式 Plan、代码和持续维护测试属于 durable assets，保持在既有目录；
- 不创建新的根目录临时目录、第二套 trace 数据库或未声明的生成文件。

## 2. 目标与非目标

### 2.1 目标

完成后，每个 turn 必须具备以下行为：

1. 在终态提交前存在 Research Ledger；账本可以只有一个项目，简单问题不强制创建多步计划。
2. 账本是平面的，项目类型只有 `user_constraint` 和 `research_item`；两者使用同一套闭合字段，
   不建立父子任务树，也不要求系统判断任务与约束之间的语义依赖。
3. 用户约束保留 `source_text` 和 `normalized_requirement`；研究任务由 LLM 自主生成。
4. 每个曾在本 turn 中声明的账本项目都有唯一 disposition、`completion_basis` 和终态 lifecycle。
5. disposition 支持 `supported`、`conflicted`、`insufficient`、`blocked`，证据、缺失信息和闭合
   原因职责分离。
6. `no_match` 在仍有预算时不是终态；只有检索额度耗尽、工具错误或上下文限制才允许闭合受限项目。
7. 简单项目可以使用当前问题或公开历史上下文直接完成；文档事实不能使用模型记忆替代当前证据。
8. `context_only`、历史回顾、文本证据和视觉发现各自遵守不同引用规则。
9. 最终状态由代码根据全部项目 disposition 推导，模型填写的状态只作为待校验输入。
10. 正式 function loop 与兼容 legacy loop 使用同一个账本状态和最终化校验器。
11. `manage_research_ledger` 支持新增、调整、拆分、合并和替换平级项目；修订记录只做审计，不
    参与任务完成推导，也不能静默删除旧项目。
12. 现有 PageIndex 证据校验和 `view_page -> record_visual_findings -> visual_finding` 链不回归。

### 2.2 非目标

- 不新增 Planner、QueryPlan、多 Agent、确定性语义任务解析或固定检索顺序；
- 不建立用户约束与研究任务的父子关系、任务依赖图或语义覆盖推理器；
- 不实现独立页面覆盖服务或新增 PageIndex 页面验证 endpoint；
- 不改变 PageIndex search、tree、evidence、reranker、scope、revision 或 citation 合同；
- 不引入新的产品级账本项目数、账本版本数或检索额度；
- 不把 `no_match`、模型记忆、历史答案或导航摘要直接当作文档证据；
- 不让账本成为 chain-of-thought、reasoning token、图片 bytes 或 provider 原始 replay 的存储；
- 不重做会话 UI、Agent 数据库 retention、Provider 选择和 Backend Chat 工作负载。

## 3. 当前基线与差距

| 区域 | 当前基线 | 本计划目标 |
| --- | --- | --- |
| 项目模型 | `ResearchItem` 只有问题、优先级、证据要求和 `supersedes`；`ResearchChecklist` 可选且要求 2-8 项 | 平面 `LedgerItem` 同时承载用户约束和研究任务；允许单项目；每个项目有闭合字段 |
| 账本状态 | `ControlState` 只保存当前 checklist 和历史快照 | `ControlState` 保存平面账本、版本、修订事件和项目闭合状态 |
| 模型上下文 | `ResearchContext.model_context()` 只投影 checklist | 投影当前账本、追加事件、开放项目、闭合依据和剩余预算 |
| 工具 | `manage_research_checklist` 只接受 2-8 个研究项 | `manage_research_ledger` 接受两类项目，不设置产品级项目/版本上限 |
| 最终化 | `_finalize_submission` 仅在 checklist 存在时检查 required 项 | 账本存在、项目覆盖、字段完整、证据合法和状态推导统一校验 |
| 提交 DTO | disposition 无 `completion_basis`，无 `blocked`；`research_item_dispositions` 最多 8 项 | disposition 增加 `completion_basis`、`blocked`，提交覆盖账本全部项目，移除产品级 8 项限制 |
| 答案块 | `direct`、`inference`、`history_recall` | 增加 `context_only`，严格区分上下文直答与文档事实 |
| 预算边界 | context limit 可直接返回 insufficient，绕过项目闭合 | 边界统一进入受控最终化；可生成逐项受限闭合或明确的边界失败事件 |
| 兼容路径 | `_run_function_loop` 与 `_run_legacy` 使用不同终止语义 | 两条路径共享账本和最终化校验器，避免旧路径绕过合同 |
| Prompt/Schema | 文案仍将 checklist 描述为可选覆盖清单 | 明确强制账本、平面项目、全部终态、完成依据和 context-only |

## 4. 不变的核心不变量

实现过程中所有阶段都必须保持以下不变量：

### 4.1 账本不变量

- 每个 `item_id` 在一个 turn 内唯一，修订不得重用不同语义的旧 ID；
- 账本中项目只分为 `user_constraint` 和 `research_item`；用户约束原文不可被规范化文本替代；
- 每个已声明项目最终都必须有 disposition 和非空 `completion_basis`；
- 账本修订只能新增或更新平级项目状态，旧项目不能从历史中静默消失；
- 修订审计事件是可选的 provenance，不是执行依赖或完成度推理输入；
- 账本项目数和版本数没有产品级上限，仍受上下文、请求体和现有过程边界约束。

### 4.2 终态不变量

- `pending` 或 `in_progress` 项目存在时，`complete`、`partial`、`insufficient` 都不能提交；
- `supported`/`conflicted` 的文档项目必须引用合法当前 Observation；
- `insufficient` 必须有 `missing`，且只能来自额度耗尽或上下文限制等证据不足边界；
- `blocked` 必须有 `missing`，并记录工具、scope、revision、Provider 或上下文失败；
- `no_match` 且仍有预算时，项目保持开放，不能直接形成受限答案；
- `context_only` 只能用于不声称文档事实的答案块；
- `complete`、`partial`、`insufficient` 由代码推导，不由模型标签决定。

### 4.3 证据不变量

- search、inspect、locate、descriptor、tree guide、result set 和 handle 仍然只是导航；
- 文本 Observation 才能支持文本文档结论；
- 原始视觉来源必须经过 `record_visual_findings` 形成 `visual_finding` 才能支持视觉结论；
- evidence ID 必须来自当前 turn 的 Observation registry，不能跨 turn、伪造或引用导航 ID；
- PageIndex 页面访问顺序由 LLM 自主决定，系统只验证结果和证据资格。

## 5. 目标数据合同

### 5.1 平面账本项目

在研究状态中引入统一的 `LedgerItem` 概念。字段职责如下：

```text
LedgerItem:
  item_id
  kind: user_constraint | research_item
  requirement
  source_text: user_constraint 必填
  normalized_requirement: user_constraint 必填
  research_question: research_item 必填
  evidence_requirement: research_item 必填
  lifecycle: pending | in_progress | terminal
  disposition: supported | conflicted | insufficient | blocked
  evidence_ids
  missing
  completion_basis: 非空
```

字段规则：

- `requirement` 是对当前项目的短描述；用户约束的完整原文额外保存在 `source_text`；
- `research_question` 和 `evidence_requirement` 只对研究任务必填，不让系统预设任务拆分；
- `lifecycle=terminal` 时必须有 disposition 和 `completion_basis`；提交时不允许开放项目；
- `evidence_ids` 说明使用了哪些证据；`missing` 说明缺少什么；`completion_basis` 说明为什么闭合；
- 研究项目的修订 provenance 可放在账本 revision event 中，不增加任务依赖字段。

### 5.2 账本与修订事件

```text
ResearchLedger:
  ledger_id
  version
  items: LedgerItem[]
  revision_events: LedgerRevisionEvent[]

LedgerRevisionEvent:
  event_id
  version
  operation: create | add | revise | split | merge | replace
  affected_item_ids
  replacement_item_ids: optional
  note: short audit explanation
```

修订事件只回答“发生了什么调整”，不回答“某任务是否完成某约束”。拆分、合并和替换产生独立
平面项目，旧项目保留并照常闭合；状态聚合不遍历事件关系。

### 5.3 提交 disposition

保留现有提交字段名 `research_item_dispositions`，但把语义扩展为覆盖两类账本项目，以减少协议迁移。
其项目元素为：

```text
ItemDisposition:
  item_id
  disposition: supported | conflicted | insufficient | blocked
  completion_basis: non-empty short explanation
  evidence_ids: current-turn observation IDs; empty only for permitted context-only completion
  missing: required for insufficient and blocked
```

提交校验要求：

- 每个账本项目恰好一个 disposition；不能缺少、重复或引入未知 ID；
- `supported` 和 `conflicted` 的文档结论必须有合法 evidence ID；
- `insufficient`/`blocked` 的 `missing` 必须说明边界或失败；
- `completion_basis` 必须简短、事实化，不得暴露隐藏推理；
- 最终状态按全部项目的 disposition 推导：全部有效为 `complete`，有效与受限混合为 `partial`，
  全部受限为 `insufficient`。

### 5.4 答案块与上下文直答

将答案块 claim type 扩展为：

```text
direct | inference | history_recall | context_only
```

- `direct`/`inference`：文档事实必须有当前 Observation evidence ID；
- `history_recall`：只允许公开历史消息 ID，不允许 PageIndex evidence ID；
- `context_only`：不携带 evidence ID 或伪造文档引用，只能回答由当前问题或公开上下文直接支持的
  非文档事实；
- 任何声称论文、页面、图、表、行或资产内容的答案仍属于文档结论，不能使用 `context_only`。

### 5.5 版本与兼容合同

- 更新 Agent tool schema 和 prompt 版本，确保 provider adapter 的 prompt cache key 失效一次；
- `manage_research_checklist` 不再作为正式工具暴露；测试 fixture 和模型 catalog 统一迁移到
  `manage_research_ledger`；
- `research_item_dispositions` 字段名暂不重命名，但必须在 Schema description 中说明覆盖约束和任务；
- 不改变 Backend API 和已有 PageIndex Ref/Observation 结构；
- 不把账本写入 `agent.db`，除非后续另有持久化设计确认；当前只进入 turn-local replay/progress。

## 6. 依赖图与实施阶段

```text
阶段 0 基线与门禁
        |
        v
阶段 1 contracts / schemas
        |
        v
阶段 2 state / ledger replay
        |
        v
阶段 3 ledger tool / catalog
        |
        +--------------------+
        v                    v
阶段 4 finalization      阶段 5 prompts / provider versions
        |                    |
        +---------+----------+
                  v
阶段 6 focused tests and fixture migration
                  |
                  v
阶段 7 full verification and acceptance
```

### 阶段 0：基线、工作区和硬门禁

目的：建立可比较基线，避免把用户已有改动或无关失败误判为本计划结果。

工作项：

1. 记录 `git status --short`，确认既有 `tools.py` 和检索场景测试改动不被覆盖。
2. 检查 `docs/backend-api.md`，确认本计划不需要修改后端边界。
3. 检查现有计划/Spec 是否有冲突；本计划只覆盖研究账本闭环，不接管更大范围的 Provider 原子计划。
4. 使用独立 runtime 路径运行基线：

   ```powershell
   $env:PYTHONDONTWRITEBYTECODE = "1"
   $env:UV_CACHE_DIR = ".local/runtime/uv-cache"
   $env:PYTEST_ADDOPTS = "--basetemp=.local/runtime/pytest-research-ledger-baseline"
   uv run --frozen pytest tests/pageindex_agent/
   ```

5. 记录失败分类：既有失败、与账本相关失败、环境/依赖失败；不在此阶段修复无关问题。

退出条件：工作区状态已记录，基线结果已保存到本地运行记录，范围没有未确认冲突。

### 阶段 1：Contracts 与 Schema

目的：先固定单一数据合同，避免 Pydantic DTO、手写 function schema 和 prompt 说明漂移。

代码工作项：

1. 在研究 contracts 中定义平面 `LedgerItem` 输入/输出模型、账本 revision event 和 disposition 模型。
2. 将 `ResearchItemDisposition` 扩展 `completion_basis` 和 `blocked`，保留 `evidence_ids`、`missing`
   及严格未知字段拒绝。
3. 将 `AnswerBlock.claim_type` 增加 `context_only`，实现四种 claim type 的互斥字段校验。
4. 扩展 `SubmitAnswerArguments`：提交必须携带 disposition 列表；移除产品级 `maxItems=8`，保留
   通用输入大小防护；状态标签仍由最终化重新推导。
5. 定义 `ManageResearchLedgerArguments`，动作只有 `create|revise`，items 同时接受用户约束和研究任务，
   可带修订审计事件。
6. 为 `research_item_dispositions` 增加 Schema description，说明其覆盖所有账本项目。
7. 同步 Graph 中手写 `_submit_schema`；禁止只修改 Pydantic 而忘记 function schema。
8. 更新协议版本、prompt 版本和 tool schema 版本，使模型适配器缓存按版本失效。

测试工作项：

- Pydantic 模型字段、枚举、未知字段、重复 ID、空 `completion_basis`、`blocked` 缺失信息测试；
- 四种 claim type 的 evidence/history/context 字段互斥测试；
- 手写 function schema 与 Pydantic required/properties 对齐测试；
- 单项目账本、同时包含用户约束和研究任务的 Schema 测试。

退出条件：contracts、Graph Schema 和测试对同一份字段合同达成一致，旧的 2-8 项限制不再作为产品
语义存在。

### 阶段 2：State、Ledger Registry 与 Replay

目的：把账本变成 turn-local 的一等状态，并进入模型上下文和现有 replay。

代码工作项：

1. 在研究 state 中加入 ledger registry，保存：
   - 当前项目按 ID 的平面集合；
   - 本 turn 已声明过的全部项目 ID；
   - 当前 ledger version；
   - revision event history；
   - 每个项目的 lifecycle、disposition、证据、missing 和 completion basis。
2. 扩展 `ControlState`，以 ledger 替代 checklist 作为强制控制状态；保留 `must_finalize` 和
   `stop_reason` 的既有预算语义。
3. 实现 create/revise 的结构校验：版本单调递增、ID 唯一、旧项目不静默丢失、修订事件字段合法。
4. 在 `ResearchContext.model_context()` 的 `research_state` 中投影：
   - ledger 当前快照；
   - 最近账本修订事件；
   - 未闭合项目；
   - 当前项目闭合状态和预算；
   - 既有 observations、handles、evidence_links 和 tool_errors。
5. 账本事件写入现有 `ReplayLog`，但不把隐藏推理、原始图片或完整 provider replay 放入业务结果。
6. 将旧 checklist 投影迁移为兼容字段或一次性过渡别名，避免旧 prompt/context fixture 直接崩溃；正式
   contract 只暴露 ledger。
7. 为 state 增加统一的 `derive_research_status` 纯函数，输入全部项目 disposition，输出三种状态。

测试工作项：

- create/revise/version monotonicity/duplicate ID/silent deletion 测试；
- 账本上下文投影只包含结构化字段，不包含隐藏推理测试；
- replay 事件顺序、项目完整性和 turn-local 生命周期测试；
- 状态推导表格测试，覆盖全有效、混合受限、全受限和空账本。

退出条件：任何后续工具或 Graph 代码只依赖 Ledger Registry，不再直接读取 checklist 作为完成依据。

### 阶段 3：`manage_research_ledger` 工具与工具目录

目的：让 LLM 可以自主创建、修订和审计平面项目，同时保持控制操作边界。

代码工作项：

1. 将工具实现从 `manage_research_checklist` 迁移为 `manage_research_ledger`，正式工具目录只暴露新名称。
2. `create`：允许一个或多个项目；同时接受 `user_constraint` 和 `research_item`；约束保存原文和
   规范化要求；研究任务保存问题和证据要求。
3. `revise`：允许新增、调整、拆分、合并、替换平级研究任务；旧 ID 和修订事件保留；相同结构修订
   继续返回 `duplicate_without_progress`。
4. 修订事件只做 audit/provenance，不建立研究依赖，不在工具层推断某研究任务满足哪个约束。
5. 移除现有 `minItems=2`、`maxItems=8` 的产品级语义；只保留通用请求体、字符串长度和上下文安全限制。
6. 同步 `ResearchTools.schemas()`、`ResearchTools.execute()`、formal 工具 catalog 和 Graph 的控制
   工具白名单；旧名称应被结构化拒绝或进入协议修复，不继续执行旧 checklist 语义。
7. 保留 `research_item_ids` 到 Observation 的 EvidenceLinked 机制，但它只记录工具结果与项目的显式
   关联，不改变平面项目模型。
8. 控制操作仍与研究工具、终态提交互斥；单个模型响应中不能同时出现 ledger control 和 submit。

测试工作项：

- 单项目简单问题 create；
- 用户约束与研究任务混合 create；
- revise/split/merge/replace 的旧 ID 保留和事件顺序；
- 相同修订、未知 ID、删除旧项目、错误版本和旧工具名称拒绝；
- 控制操作独占和工具目录名称测试。

退出条件：模型可以创建一项简单账本，也可以自由扩展平面研究任务；任何已声明项目都无法从状态中
静默消失。

### 阶段 4：Graph 最终化与边界闭合

目的：把所有终态约束集中到一个校验器，正式和 legacy 路径不得出现不同语义。

代码工作项：

1. 重写 `_finalize_submission` 为唯一最终化守卫：
   - 检查 ledger 存在且非空；
   - 检查本 turn 曾声明的所有项目恰好有一个 disposition；
   - 检查 lifecycle 不含 `pending`/`in_progress`；
   - 检查每项 `completion_basis`；
   - 检查 `supported`/`conflicted` 的 evidence ID、Observation 类型和 scope/revision；
   - 检查 `insufficient`/`blocked` 的 missing 与边界依据；
   - 检查 context-only、history-recall、文档答案块的引用合同；
   - 调用统一状态推导并拒绝不匹配的模型状态。
2. 将现有 `context.control.checklist` required 检查替换为 Ledger Registry 全项目检查，不再以“没有
   checklist”作为跳过校验的条件。
3. 更新 `_submit_schema`、终态调用白名单和 `manage_research_ledger`/`submit_answer` 独占逻辑。
4. 将 `_run_function_loop` 与 `_run_legacy` 都接入同一 `_finalize_submission` 和状态推导 helper；
   legacy 只保留传输形式差异，不保留旧的可选清单完成语义。
5. `no_match` 且预算仍有剩余时，工具结果只增加状态/无进展，不闭合项目；Graph 继续让模型决定下一步。
6. 预算耗尽、工具失败或上下文限制时进入受控 finalization：
   - 若模型还能接收 finalization prompt，要求它为全部开放项目提供 `insufficient`/`blocked`、missing
     和 completion basis；
   - 若上下文硬限制导致无法继续调用模型，使用 deterministic boundary closure 记录 stop reason 和
     每项受限原因，不返回绕过账本的正常 `complete/partial`；
   - 没有账本就无法形成正常终态答案，应返回结构化边界失败并进入 observability，而不是默默生成
     无账本回答。
7. 修改 `_context_limit_result`，不能直接构造绕过项目校验的 insufficient 结果。
8. 保留视觉页面来源和 `visual_finding` 的证据资格校验；completion basis 不能替代 evidence chain。
9. 统一公开 TurnResult 的 `research_status`、outcome、limitations、missing aspects 和 stop reason，
   不让模型标签与代码推导分叉。

测试工作项：

- 无 ledger、缺 disposition、重复/未知 ID、缺 completion basis、开放项目提交拒绝；
- complete/partial/insufficient 状态推导和标签不匹配拒绝；
- no-match-with-budget 保持开放；额度、工具错误、context limit 的受限闭合；
- formal/legacy 两条路径使用同一最终化结果；
- 视觉页面未形成 visual finding 时不能完成视觉项目；
- evidence ID 跨 turn、导航引用、stale revision 和 scope violation 拒绝。

退出条件：不存在任何可通过 `partial`、缺少 checklist、context limit shortcut 或 legacy 路径绕过
全部项目闭合的出口。

### 阶段 5：Prompt、Provider Schema 与版本迁移

目的：让模型收到的规则与代码守卫完全一致，并保证 Provider cache/catalog 不使用旧合同。

代码工作项：

1. 更新 research prompt：
   - 每轮必须维护平面 Research Ledger；
   - 同时记录用户约束和研究任务；
   - 可以自主拆分、合并和修订，但不能删除已声明项目；
   - 每个项目都必须终态并填写 `completion_basis`；
   - `no_match` 不是终态；
   - 明确 `evidence_ids`、`missing`、`completion_basis` 的职责；
   - 明确 `context_only` 不能声称文档事实；
   - 不暴露隐藏思维。
2. 更新 finalization prompt：要求仅提交终态账本和完整 disposition，不调用研究工具，不以 partial
   绕过开放项目。
3. 更新 `ModelProfile.prompt_version` 和 `tool_schema_version`；确认 adapter cache key 纳入版本。
4. 更新 formal provider catalog、模型适配器配置和 prompt contract fixture；两家 Provider 使用同一
   provider-neutral 账本语义。
5. 对旧 structured output 走正常 repair/reject，不能默默把旧 checklist 或缺失字段当作新账本。

测试工作项：

- Prompt 必含强制账本、全部项目终态、completion basis、no-match 和 context-only 规则；
- 两个 Provider 的工具 catalog、required 字段和 enum 完全一致；
- prompt/schema 版本变更导致缓存 key 变化；
- 旧输出缺字段时得到结构化修复/拒绝，而不是正常完成。

退出条件：模型上下文、工具 Schema、提交 Schema 和代码最终化守卫对同一字段和状态机没有分歧。

### 阶段 6：测试、Fixture 和回归迁移

目的：把 Spec 中的每个场景落实到现有最高测试切入点，避免新增第二套测试框架。

优先扩展现有测试模块：

- `tests/pageindex_agent/test_unified_responses.py`：formal session、提交 Schema、嵌套 Schema、上下文
  边界、Provider catalog；
- `tests/pageindex_agent/test_research_loop.py`：legacy runner、序列工具、history recall、no-progress；
- `tests/pageindex_agent/test_evidence_guards.py`：evidence、history、视觉来源门禁；
- `tests/pageindex_agent/test_visual_flow.py`：页面读取、视觉预算和 visual finding；
- `tests/pageindex_agent/test_prompt_contract.py`：prompt 投影和指令合同；
- 必要时在同一测试目录新增 `test_research_ledger.py`，只覆盖账本状态机和状态推导，不复制 runner harness。

测试矩阵：

| 场景 | 预期 | 主要切入点 |
| --- | --- | --- |
| 简单上下文问题 | 一个项目、无 PageIndex 调用、`context_only` 完成 | contracts + formal runner |
| 历史回顾 | 仅 history message ID，不能用文档证据代替 | answer validation |
| 文档事实无证据 | 即使 completion basis 写上下文也拒绝 | contracts + finalization |
| 第 1-3 页缺第 3 页 | 约束/任务未闭合，不能 complete 或 partial | scripted runner |
| 第 3 页已读取 | 有合法 page Observation；视觉结论还需 visual finding | visual flow |
| 多项目全部有效 | `complete` | state aggregation |
| 有效 + insufficient/blocked | `partial` | finalization |
| 全部 insufficient/blocked | `insufficient` | finalization |
| 仍有 no-match 且有预算 | 项目保持开放，提交拒绝 | runner budget |
| 额度耗尽 | 所有开放项目受控闭合，状态正确 | boundary finalization |
| 工具错误 | 项目 `blocked`，不伪装为证据不足或 complete | tool + runner |
| 缺 completion basis | 提交拒绝，可修复后重试 | contracts + runner |
| 拆分/合并/替换 | 平面项目和旧 ID 保留，审计事件有序 | ledger tool/state |
| 视觉页面未 finding | 不能作为 citation 或 supported | evidence guards |
| formal/legacy | 结果和终态规则一致 | both runners |

Fixture 迁移规则：

- 现有 `submit_answer` scripted output 统一先创建最小账本；
- 旧 checklist fixture 改为 `manage_research_ledger`，不得继续依赖 2-8 项默认值；
- 保留无关测试的行为和断言，不因为协议迁移扩大测试范围；
- 所有临时探针和失败输出写入 `.local/scratch/` 或 `.local/runtime/`，通过后清理。

退出条件：聚焦账本测试稳定通过，既有证据、视觉、检索、history 和 Provider contract 测试无语义回归。

### 阶段 7：完整验证与验收

目的：验证本计划没有只在单元测试中成立，并确认工作区交付卫生。

日常聚焦验证：

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"
$env:PYTEST_ADDOPTS = "--basetemp=.local/runtime/pytest-research-ledger"
uv run --frozen pytest tests/pageindex_agent/test_unified_responses.py tests/pageindex_agent/test_research_loop.py tests/pageindex_agent/test_evidence_guards.py tests/pageindex_agent/test_visual_flow.py tests/pageindex_agent/test_prompt_contract.py
```

完整自动化验证：

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"
$env:PYTEST_ADDOPTS = "--basetemp=.local/runtime/pytest-research-ledger-full"
uv run --frozen pytest tests/
```

验收检查：

1. 所有账本项目均进入终态，且每项有 completion basis；
2. 没有 `effective_item`、旧 checklist 可选出口或 legacy bypass 语义残留；
3. `no_match`、预算耗尽、工具错误、context limit 的状态与用户可见结果一致；
4. 视觉证据仍必须经过 visual finding；
5. PageIndex HTTP contract 和 Backend Chat 测试无回归；
6. prompt/schema 版本、工具目录和两家 Provider 合同一致；
7. `.local/runtime/` 以外没有本计划生成的缓存、日志、图片或临时结果；
8. `git status --short` 只显示既有用户改动和本计划明确新增的正式文档/代码/测试文件；
9. 未运行真实 Provider smoke 时明确记录为未执行，不把网络缺失标记为通过。

## 7. 错误语义与暂停条件

### 7.1 需要稳定测试的错误

至少覆盖以下错误或现有等价错误码：

```text
invalid_model_output
invalid_terminal_submission
ledger_required
ledger_item_coverage_mismatch
completion_basis_required
item_still_open
invalid_item_disposition
invalid_ledger_revision
context_only_document_claim
invalid_evidence_reference
scope_violation
stale_revision
no_progress_limit
context_limit
tool_call_limit
pageindex_unavailable
```

具体错误码应优先复用现有公开错误合同；只有确实需要区分客户端修复动作时才新增稳定 code。错误
details 可以包含项目 ID、缺失字段和 stop reason，但不得包含路径、文档正文、凭据或隐藏推理。

### 7.2 必须暂停并请求确认

遇到下列变化时暂停，不通过降低验收标准继续：

- 需要修改 PageIndex HTTP contract 或让 Backend 保存 Agent 账本状态；
- 需要引入约束-任务语义关系、Planner、QueryPlan 或固定页面覆盖系统；
- 需要把导航、caption、原始视觉来源或模型记忆升级为 evidence；
- 需要改变四种 disposition、三种研究状态或 `no_match` 边界；
- 需要在同一 turn 切换 Provider/model 或把账本写入 `agent.db`；
- 官方模型能力变化导致 provider-neutral Schema 无法继续成立；
- 发现现有用户数据库、workspace 或未提交改动必须迁移/删除才能完成。

## 8. 回滚与兼容策略

- 本功能主要使用 turn-local state、replay 和内存 DTO，不需要业务数据库迁移；
- 若阶段 1-3 发现 Schema 不能兼容，保留独立未合并修改，回退到现有 checklist 实现，不触碰用户数据；
- 不使用 destructive git 操作；不删除旧测试、旧数据库或权限受限目录；
- 协议版本升级后，旧模型输出只能走 repair/reject，不静默按旧 checklist 解释；
- 若正式路径已迁移而 legacy 路径仍未迁移，暂停交付，不允许只发布 formal 一半；
- 所有可恢复的中间结果写入 `.local/agent-runs/` 或 `.local/runtime/`，完成后清理 disposable probe。

## 9. 计划完成标准

以下条件必须全部满足：

1. 平面账本同时承载 `user_constraint` 和 `research_item`，不引入父子或约束依赖图；
2. 每个 turn 的每个账本项目都有 disposition、`completion_basis` 和 terminal lifecycle；
3. `manage_research_ledger` 可以创建至少一个项目并保留修订审计；
4. `research_item_dispositions` 覆盖所有项目，旧的 2-8 项产品限制已移除；
5. `no_match` 在有预算时不能提交，硬边界能形成受控闭合；
6. `complete`/`partial`/`insufficient` 由全部项目统一推导；
7. `context_only`、history recall、文档证据和视觉 finding 合同全部通过；
8. formal 和 legacy runner 共享同一最终化守卫；
9. 聚焦测试与完整 `tests/` 全部通过，或每个未通过项有明确的无关基线分类；
10. 工作区只留下有意新增的 Plan、代码、测试和既有用户改动，所有临时产物在 `.local/`；
11. 没有未确认的核心范围变化，Plan 状态才能标记为 `passed`。

在第 9 节全部通过前，本计划状态保持“待实施”或“实施中”，不得以某一个内部阶段完成代替整份
计划完成。

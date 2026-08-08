---
labels:
  - ready-for-agent
---

# 大 Agent 自主 Ledger、证据链与终态闭环 Spec

状态：`ready-for-agent`

适用范围：本地 PageIndex 大 Agent 从当前问题理解、可选 Ledger 管理、PageIndex 研究、证据引用到本轮终态输出的完整业务流程。

## Problem Statement（问题陈述）

当前大 Agent 把语义判断、研究控制和确定性安全校验混在同一套终态协议中，导致系统一方面要求每轮都创建并重复提交完整 Research Ledger，另一方面又用文本关键词推断回答是否声称文档事实。合法的模型自主判断可能因为出现“论文”“文档”“表”“行”等字词而被拒绝；不同终态错误又会被归一为 `invalid_terminal_submission`，使 UI 无法说明真实失败原因。

现有 Ledger 同时使用 `lifecycle`、`disposition`、`completion_basis`、`missing` 和终态副本描述同一项目状态。模型需要反复重传整张 Ledger、版本和审计信息，容易产生覆盖不一致。与此同时，PageIndex 工具与研究项目的关联并未在所有工具上统一执行，代码对“证据是否充分”“何时允许不足结论”等语义问题施加了无法可靠泛化的硬规则。

本次 Demo 需要验证：大 Agent 能自主决定直接回答或创建 Ledger，系统只约束可确定验证的状态、来源、作用域、版本和引用完整性；一旦 Ledger 创建，所有项目必须进入明确终态后才能提交最终答案，但项目不要求全部成功。

## Solution（解决方案）

### 1. 核心职责边界

- 大 Agent 负责理解用户意图、决定是否研究、决定何时创建 Ledger、拆分项目、选择工具、判断证据语义是否充分、关闭项目并生成最终答案。
- 上下文解析器只负责当前问题解析、指代和纠正、活动文档范围、前序轮次和必须向用户确认的歧义；它不输出固定的“必须检索”或“允许自行判断”模式。
- Agent 代码负责 Ledger 状态一致性、工具准入、Observation 身份、任务关联、scope/revision、引用资格、citation 生成和终态结构校验。
- PageIndex 继续只负责文档身份、导航和证据读取，不接收 Ledger，不判断充分性，不生成答案。
- 最终阅读者可以结合答案、citation、限制和 Ledger trace 判断研究是否充分合理。系统保证引用真实和来源透明，不保证 LLM 永远正确分类文档事实。

### 2. 端到端业务流程

```mermaid
flowchart TD
    U["用户提交问题"] --> C["上下文解析：问题、指代、活动文档、歧义"]
    C --> A["大 Agent 自主判断下一步"]
    A -->|"需要澄清"| Q["request_clarification"]
    A -->|"无需任务跟踪"| D["直接 submit_answer"]
    A -->|"需要跟踪约束或研究"| LC["创建 Ledger"]

    LC --> LR{"Ledger 中是否存在 evidence_task"}
    LR -->|"否，仅 response_requirement"| RC["Agent 处理并关闭回答约束"]
    LR -->|"是"| RT["按开放 evidence_task 调用 PageIndex 工具"]
    RT --> N["导航结果：不可引用"]
    N --> E["读取文本、页面或视觉结果"]
    E --> O["系统创建并登记 Observation"]
    O --> LU["Agent 更新任务 status、resolution、reason、evidence_ids"]
    LU --> LR

    RC --> CL{"所有 Ledger 项是否为合法终态"}
    LR -->|"全部任务已关闭"| CL
    CL -->|"否"| A
    CL -->|"是"| S["submit_answer：answer_blocks + limitations"]
    D --> V["确定性终态校验"]
    S --> V

    V -->|"通过"| G["系统生成 citations 并持久化答案与 Ledger 版本"]
    V -->|"失败且少于 3 次"| A
    V -->|"第 3 次仍失败"| X["Turn 进入 error，返回三次结构化错误"]
```

### 3. Ledger 定位与管理方式

Ledger 是由系统托管、由大 Agent 通过受限工具管理的 turn-local 任务表。它不是固定执行计划，也不是所有回答的强制前置步骤。

- 没有 Ledger 时，大 Agent 可以直接使用 `model_judgment`、`history_recall` 或有效的 `history_evidence` 回答。
- 大 Agent 可以为了持续跟踪硬约束而创建只有 `response_requirement` 的 Ledger；建立 Ledger 不代表必须检索。
- 调用任何新的 PageIndex 研究工具前，必须已经存在至少一个开放的 `evidence_task`。
- 一旦 Ledger 创建，最终答案提交前所有项目都必须进入合法终态；澄清、暂停、可恢复错误和 checkpoint 不属于最终答案，不受该门禁阻止。
- Ledger 的 `ledger_id`、`item_id`、版本、时间和审计事件由系统生成并维护。
- 大 Agent 使用增量 `create`、`add`、`update` 操作，不重传完整旧 Ledger、版本或审计事件。
- 项目的 `kind` 和原始 `requirement/question` 创建后不可变；不再需要的项目关闭为 `cancelled` 并填写原因。替代项目通过独立 `add` 创建。
- 不允许模型删除项目、改写系统身份、伪造版本或修改审计记录。

### 4. Ledger 项目合同

Ledger 只包含两类项目：

| 项目类型 | 作用 | 模型填写的主要内容 |
| --- | --- | --- |
| `response_requirement` | 跟踪最终答案必须处理的用户硬约束 | `requirement`、`status`、`resolution`、`reason` |
| `evidence_task` | 跟踪需要通过 PageIndex 获取或核对证据的问题 | `question`、`status`、`resolution`、`reason`、`evidence_ids` |

控制状态采用固定枚举，具体语义由模型写入自由文本 `resolution` 和 `reason`：

```mermaid
stateDiagram-v2
    state "response_requirement" as RR {
        [*] --> open
        open --> satisfied
        open --> unsatisfied
        open --> cancelled
        satisfied --> [*]
        unsatisfied --> [*]
        cancelled --> [*]
    }

    state "evidence_task" as ET {
        [*] --> open
        open --> supported
        open --> conflicted
        open --> insufficient
        open --> blocked
        open --> cancelled
        supported --> [*]
        conflicted --> [*]
        insufficient --> [*]
        blocked --> [*]
        cancelled --> [*]
    }
```

确定性校验规则：

- 所有终态都要求非空 `resolution`；`unsatisfied`、`insufficient`、`blocked` 和 `cancelled` 还要求非空 `reason`。
- `evidence_task` 的 `supported` 或 `conflicted` 必须关联至少一项真实、有效、属于该任务的当前 Observation 或作用域内历史 citation。
- `insufficient` 和 `blocked` 允许没有 evidence；系统不要求先达到预算或工具失败边界，大 Agent 可以自主判断停止。
- `response_requirement` 的 `satisfied/unsatisfied` 是大 Agent 的语义声明；系统不解析最终自然语言来证明约束是否满足。
- 系统不判断 evidence 是否真的支持结论、不判断多个 evidence 是否语义冲突、不判断研究是否已经充分。
- `cancelled` 对整体研究完成度保持中性，但必须保留在 Ledger 快照和诊断记录中。

### 5. 研究工具与证据链

所有新的 PageIndex 研究调用必须携带一个或多个开放的 `evidence_task_ids`。工具调用表达了 Agent 的研究意图，系统只要求该动作可追踪，不判断它是否必要。

```mermaid
flowchart LR
    T["开放 evidence_task"] --> P["PageIndex 研究调用"]
    P --> NAV["搜索、树、描述、定位：navigation"]
    NAV --> READ["read_text / view_page / view_asset"]
    READ --> OBS["系统 Observation"]
    OBS --> LINK["EvidenceLink：observation ↔ evidence_task"]
    LINK --> CLOSE["Agent 关闭 evidence_task"]
    OBS --> AB["answer block 引用 evidence_ids"]
    AB --> CIT["系统生成 citation"]
```

- 搜索命中、树摘要、描述、Handle、locator 和结果集只是导航，不能成为答案证据。
- 可引用 Observation 只能来自受支持的文本读取、页面证据或已固化视觉发现。
- 系统验证 Observation 存在、来源类型合格、与任务已关联、文档在冻结 scope 内且 revision 有效。
- 同一 Observation 可以关联多个 evidence task，但每个关联必须显式登记。
- LLM 只提交 Observation ID 或历史引用身份；最终 citation ID、引用快照、去重和文本标记由系统生成。

### 6. 最终答案合同

删除混合了推理方式和来源的 `claim_type`，不再使用 `direct/inference/context_only` 关键词规则。每个 answer block 只声明一种来源：

| `source` | 必填来源字段 | 禁止字段 |
| --- | --- | --- |
| `current_evidence` | 当前轮 `evidence_ids` | history message/citation refs |
| `history_evidence` | 作用域内历史 citation refs | 当前 evidence IDs、history message IDs |
| `history_recall` | 当前公开历史中的 message IDs | evidence IDs、history citation refs |
| `model_judgment` | 无 | 所有 evidence/history refs |

终态模型只提交 `answer_blocks` 和 `limitations`。它不再提交 `research_status`、Ledger dispositions、`completion_basis`、`missing_aspects` 覆盖表或 `ledger_item_ids`。系统可以通过 `evidence_id -> Observation -> EvidenceLink -> evidence_task` 自动追踪证据答案，无需模型重复映射任务。

当 Ledger 存在时，系统从当前冻结 Ledger 版本推导结果：

- 所有非取消项目均为成功终态时，结果为 `complete`。
- 同时存在可回答结果和 `insufficient/blocked/unsatisfied` 时，结果为 `partial`。
- 没有可回答结果但所有项目都已明确终态时，结果为 `insufficient`。
- `conflicted` 是已处理的有效研究结果，不自动等于失败；模型应在答案中说明冲突。
- 不论聚合结果为何，只要 Ledger 全终态，模型都可以根据 Ledger 生成有信息量的最终答复；系统不得用固定“证据不足”文案覆盖模型答案。
- 没有 Ledger 的合法直接答案按 `complete` 处理。

### 7. 终态校验、修复和错误呈现

`submit_answer` 是大 Agent 尝试结束本轮的唯一回答终态。系统按下列顺序做确定性校验：

1. Ledger 不存在，或存在且所有项目均为合法终态；
2. answer block Schema 合法；
3. `source` 与来源字段组合合法；
4. evidence/history 身份真实、可用、在 scope 内且 revision 有效；
5. citations 可以由系统生成。

每次被拒绝的 `submit_answer` 计一次终态尝试。研究工具或 Ledger 更新失败不计终态尝试。失败后只要尚未达到硬研究边界，大 Agent 可以继续研究、修改 Ledger 或修复答案；达到硬边界后仍可关闭项目和整理已有结果，但不能获取新证据。

第三次 `submit_answer` 仍未通过时，整个 Turn 进入 `error`，Ledger 项不得因此被改写成 `error`。业务 API/UI 返回三次按顺序排列的结构化错误，包括稳定 code、stage、字段路径和相关 item/evidence IDs。不得再次把所有原因覆盖为一个通用 `invalid_terminal_submission`。

本地内部日志和诊断 trace 保存三次原始终态提交、原始校验错误、异常和调用栈，便于个人本地排障。正常会话 UI/API 只展示结构化业务错误；两者都不得主动记录 API key、认证头或环境凭据。

### 8. 终态时序

```mermaid
sequenceDiagram
    participant M as 大 Agent / LLM
    participant R as ResearchTurnRunner
    participant L as Ledger Store
    participant E as Evidence Registry
    participant UI as Gateway / UI

    M->>R: submit_answer(answer_blocks, limitations)
    R->>L: 读取当前 Ledger 版本并检查全终态
    R->>E: 校验 Observation、历史引用、scope 和 revision
    alt 校验通过
        E-->>R: 生成 citation snapshots
        R-->>UI: completed + answer + citations + 聚合结果
    else 第 1 或第 2 次失败
        R-->>M: 结构化终态错误
        M->>R: 更新 Ledger、继续研究或重新 submit_answer
    else 第 3 次失败
        R-->>UI: failed/error + 三次结构化错误
        R-->>R: 本地日志保留原始诊断
    end
```

## User Stories（用户故事）

1. 作为用户，我希望可以明确要求“大 Agent 自己判断”，从而无需为合法模型判断强制读取文档。
2. 作为用户，我希望文档事实旁的 citation 一定来自真实 PageIndex 证据，从而可以复查答案。
3. 作为用户，我希望没有 citation 的模型判断被明确保存为 `model_judgment`，从而知道它不是文档证据。
4. 作为用户，我希望多部分问题的每个硬约束都有可追踪处理结果，从而不会在长研究过程中被静默遗忘。
5. 作为用户，我希望证据不足、工具阻塞、证据冲突和完整回答被准确区分，从而理解答案限制。
6. 作为用户，我希望部分任务失败时仍能收到已有有效结果，而不是只得到固定错误文案。
7. 作为用户，我希望合法回答不会因为出现“论文”“文档”“表”“行”等词而被误拒绝。
8. 作为用户，我希望连续终态失败时 UI 展示每次具体原因，从而可以快速排障或重试。
9. 作为大 Agent，我希望首次决策可以直接回答、请求澄清或创建 Ledger，而不需要额外意图分类调用。
10. 作为大 Agent，我希望只为复杂约束或研究创建 Ledger，从而避免简单问题的固定往返和协议负担。
11. 作为大 Agent，我希望可以创建只有 `response_requirement` 的 Ledger，从而跟踪硬约束而不被迫检索。
12. 作为大 Agent，我希望可以先登记约束、再按需要增加 evidence task，从而根据最新理解自主规划。
13. 作为大 Agent，我希望通过增量操作管理 Ledger，从而无需重复提交整张表和系统版本字段。
14. 作为大 Agent，我希望可以用 `cancelled + reason` 关闭错误拆分或不再需要的项目，从而保留审计且不篡改原义。
15. 作为大 Agent，我希望每次 PageIndex 研究动作都关联开放 evidence task，从而让研究轨迹具有明确目的。
16. 作为大 Agent，我希望同一 Observation 可以支持多个 evidence task，从而避免重复读取相同来源。
17. 作为大 Agent，我希望自主判断证据是否充分、冲突或不足，从而不受无法泛化的代码语义规则阻塞。
18. 作为大 Agent，我希望在终态被拒绝后可以继续研究或修复 Ledger，从而完成可修复的任务。
19. 作为大 Agent，我希望最多获得三次明确终态修复机会，从而兼顾可恢复性和有界执行。
20. 作为维护者，我希望固定状态只承担控制流职责、自由文本承担业务语义，从而保持协议简单可扩展。
21. 作为维护者，我希望项目身份、版本和审计由系统维护，从而防止模型重传造成状态漂移。
22. 作为维护者，我希望删除重复的 Ledger disposition 终态副本，从而让 Ledger 成为唯一研究状态来源。
23. 作为维护者，我希望终态失败保留全部三次结构化原因，从而无需从通用错误反推根因。
24. 作为维护者，我希望本地诊断保存原始模型提交和异常栈，从而适合个人本地产品排障。
25. 作为 PageIndex 维护者，我希望后端继续只提供身份、导航和证据，从而不承担 Agent 任务状态或答案生成。
26. 作为测试维护者，我希望通过同一个大 Agent 单轮入口验证直接回答、约束 Ledger 和证据 Ledger 三条路径，从而减少测试缝隙。

## Implementation Decisions（实现决策）

1. 保留现有单一大 Agent 原生 function-call 循环，不新增 Planner、语义分类器、第二审查模型或子 Agent。
2. 最高实现与测试边界是完整的大 Agent 单轮：输入冻结问题/范围，运行真实状态机和 Ledger/Evidence 组件，观察 TurnResult、持久化消息、citations、failure 和 trace。
3. 上下文解析器继续作为独立前置能力，但只解析会话焦点，不产生研究模式。
4. Ledger 管理工具改为系统托管的增量 `create/add/update` 合同；工具结果返回权威 ID、版本和当前状态。
5. Ledger 使用 `response_requirement` 与 `evidence_task` 两种判别类型，并使用本 Spec 定义的固定状态枚举。
6. 原始 requirement/question 和项目类型不可变；删除和原地改义均不支持，`cancelled` 是带原因的通用中性终态。
7. 所有 PageIndex 研究工具统一接受 `evidence_task_ids` Agent 元数据；该元数据不进入 PageIndex HTTP body。
8. Observation 保持不可变；EvidenceLink 负责连接 Observation、evidence task 和来源调用。
9. AnswerBlock 统一使用四种 `source`，持久化和终态使用同一词汇，不再把 `direct/inference` 映射为另一套来源字段。
10. 终态提交不重复 Ledger 内容；聚合状态和引用链由系统从当前 Ledger/Evidence 状态推导。
11. 终态三次尝试是 `submit_answer` 边界计数，不与 Provider 重试、研究预算或工具失败混用。
12. Turn 的 `error` 与 Ledger 项目的 `blocked/insufficient/unsatisfied` 分离；前者是 Agent 执行失败，后者是合法业务终态。
13. 公开 failure 增加有界终态错误数组；内部本地诊断保留原始内容，但凭据继续排除。
14. 既有 PageIndex HTTP 合同、引用身份、视觉发现链、检索策略、provider transport 和 checkpoint 所有权不因本 Spec 改变。
15. 已完成会话和 citation 的读取兼容性必须保持；旧运行中 checkpoint/Ledger 的迁移策略由实现计划明确，不得静默伪造新状态。

## Testing Decisions（测试决策）

### 1. 主要测试缝隙

主要测试缝隙是完整的大 Agent 单轮函数循环，配合真实 Ledger/Evidence 状态、真实 SQLite 持久化、scripted model 和确定性 PageIndex transport。测试优先断言公开行为和持久结果，不断言内部函数调用顺序。

Gateway 生命周期测试作为最高外部缝隙，验证 UI/API 可观察的 turn status、outcome、message、citation、failure attempts 和 trace。更低层合同测试只用于覆盖状态枚举、不可变字段、工具准入、引用资格和聚合算法。

### 2. 核心验收场景

1. 用户要求大 Agent 自主判断；模型不创建 Ledger，以 `model_judgment` 直接回答，包含“论文/文档/表/行”等字词仍成功。
2. 模型创建只有 response requirement 的 Ledger，不调用 PageIndex，所有约束终态后正常回答。
3. 模型创建 evidence task 后才能调用 PageIndex；无任务调用收到可修复 `evidence_task_required`。
4. 每个 search/inspect/read/view/visual finding 调用都保存 task link；PageIndex 请求体不包含 Agent task ID。
5. 导航信息不能进入 evidence IDs；合法文本或视觉 Observation 可以生成 citation。
6. `supported/conflicted` 使用不存在、错误类型、未关联、越界或 stale revision evidence 时被拒绝。
7. `insufficient/blocked/cancelled` 在 reason 完整时可以自主关闭，不要求预算先耗尽。
8. response requirement 的语义满足由 scripted model 声明，代码只校验状态与必填字段。
9. Ledger 中同时包含成功、证据不足和未满足约束时，所有项目终态后生成 `partial` 和有信息量答案。
10. 所有 evidence task 均无可回答结果但已终态时，生成 `insufficient`，不覆盖模型整理的限制说明。
11. 项目原始内容不可更新；取消后可新增独立替代项目，旧项目及审计仍可读取。
12. 最终 answer blocks 不携带 Ledger item IDs，系统仍可通过 evidence links 追踪 citation 到任务。
13. 三次终态提交分别触发不同错误时，前两次返回模型修复，第三次 Turn 进入 error。
14. 最终 failure 按顺序包含三次结构化错误；应用层和 UI 不再覆盖成单一通用原因。
15. 本地诊断包含三次原始提交和完整异常栈；正常 API/UI 不泄露凭据或任意内部对象。
16. 既有历史 evidence、history recall、视觉发现、scope/revision、暂停/恢复和重写路径不回归。

### 3. 真实运行与验证结论

- 自动化测试可以使用 scripted model，不能以固定成功结果绕过真实状态机、Ledger、Evidence 或 SQLite。
- 至少使用一个正式支持的大模型完成三条受控 smoke：无 Ledger 直接判断、仅约束 Ledger、带 evidence task 的真实 PageIndex 证据回答。
- 真实模型 smoke 不可用时，确定性自动化仍可通过，但“模型能稳定遵循简化协议”的结论记为未知，整体最多为部分成功。
- 验证命令必须把缓存、数据库和日志定向到既有 `.local` 目录，并在失败时返回非零退出码和具体阶段。

### 4. 验收语义

- **成功**：三条主路径、确定性校验、citation、三次终态错误和 gateway 可观察结果全部真实通过，且至少一个正式模型完成 smoke。
- **部分成功**：自动化主路径通过，但真实模型 smoke 不可用，或旧 checkpoint 兼容仍未验证。
- **失败**：合法模型判断仍被文本规则误拒、无 evidence task 可以研究、伪造引用通过、开放 Ledger 可以提交答案、有效终态被固定文案覆盖，或具体终态原因仍被丢失。
- **未知**：外部模型或 PageIndex 环境不可用，无法对对应真实能力形成证据。

## Out of Scope（范围外）

- 枚举所有用户意图或建立确定性的“是否必须检索”分类器。
- 保证 LLM 永不把文档事实错误标成 `model_judgment`。
- 第二个 LLM 语义审查器、模型投票、Planner 或多 Agent 编排。
- 由代码判断 evidence 是否语义充分、是否真正冲突或是否正确满足回答约束。
- 修改 PageIndex 后端的搜索、解析、identity、navigation、evidence 或 revision 公共合同。
- 让 LLM 直接生成 citation ID、引用快照或 PageIndex Ref。
- 任意删除 Ledger 项、原地修改项目含义或通用数据库表操作接口。
- 生产级远程日志、权限、告警、分布式执行、性能优化或大规模 Ledger 分页。
- 本次 Spec 之外的前端视觉重做、Provider 协议重构或 checkpoint 跨版本迁移实现。

## Further Notes（补充说明）

### 1. 与既有规格的关系

本 Spec 替代既有研究函数循环、Research Ledger 和研究预算/终态规格中与“强制每轮 Ledger、Ledger 重复终态副本、`claim_type` 文本拦截、终态错误归一化”冲突的部分。既有 PageIndex 证据边界、视觉发现、provider、checkpoint/recovery 和 workspace 行为在不冲突时继续有效。

### 2. Demo 简化边界

- 固定状态是控制协议，不是业务语义穷举；新业务结论写入 `resolution/reason`，不扩展状态枚举。
- 系统托管 Ledger 的目标是避免身份和版本漂移，不建设通用任务数据库或事件溯源平台。
- 三次终态修复保持当前可理解边界；本次不引入错误指纹、动态重置或额外 Agent 步骤预算。
- 达到本 Spec 的三条主路径和核心验收条件后停止扩展，不为未来子 Agent、跨 turn Ledger 或生产部署预建接口。

### 3. 实施前必须再次请求人工判断的变化

- 需要恢复强制每轮 Ledger，或禁止无 Ledger 直接回答；
- 需要让系统承担 evidence 语义充分性或用户约束语义验证；
- 需要改变 PageIndex 公共边界或把 Agent task ID 发送给 PageIndex；
- 需要让第三次终态失败自动重开新 Turn、自动换模型或自动从头研究；
- 需要丢弃现有完成会话、citations 或 checkpoint，而不是提供明确兼容/失效策略。

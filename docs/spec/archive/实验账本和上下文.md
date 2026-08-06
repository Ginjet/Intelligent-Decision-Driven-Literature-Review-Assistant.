---
labels:
  - ready-for-agent
---

# 研究账本闭环与基于上下文的完成

## 问题陈述

用户要求 Agent 根据论文第 1-3 页完成研究，但当前 Agent 可能只读取第 1、2 页，然后以
`partial` 提交答案并结束本轮。未读取的第 3 页和未回答的研究方面不会被系统识别为未完成，
用户也无法知道哪些约束被覆盖、哪些只是模型自行选择的研究内容。

根因是研究目标没有进入可追踪状态，研究清单是可选的，最终提交只校验答案块和已经创建的
required 项，且没有统一的完成依据。`partial` 因此成为模型提前退出的出口。当前 disposition
缺少 `completion_basis`，也没有明确表示“当前问题或公开历史已经足够，无需检索”的完成方式。

这会产生三类风险：

- 用户约束可能被静默忽略，例如页码范围、指定文档或比较对象；
- 模型声明过的研究项目可能在修订或回答时消失，导致答案覆盖不可审计；
- 结论状态可能与实际研究状态不一致，尤其是还有 `pending` 或 `in_progress` 项目时仍然结束。

## 解决方案

每轮 Agent 强制维护一份 Research Ledger。账本同时记录从用户原文提取的
`user_constraint` 和由 LLM 自主拆分、合并、替换的 `research_item`。LLM 负责理解问题、规划
和探索；系统负责保留约束、保留修订审计、闭合所有项目、验证字段完整性、校验证据合法性，
并从项目终态统一推导最终研究状态。

账本不规定固定查询、工具或页面访问顺序。简单问题可以只依据当前问题或公开历史完成；此时
完成依据必须说明上下文来源，且不能用模型自身记忆替代论文证据。涉及文档事实的结论仍必须
引用本轮合法 Observation。视觉页面仍遵循 `view_page -> record_visual_findings -> visual_finding`
的证据链。

提交答案前必须满足：账本存在；所有项目均有终态 disposition；每个项目都有非空
`completion_basis`；没有 `pending` 或 `in_progress`；引用的 evidence ID 均真实存在且类型合法。
只有检索额度耗尽、工具错误或上下文限制等明确边界，才可把尚未获得结论的项目闭合为
`insufficient` 或 `blocked`。`partial` 不再绕过项目闭合，而是所有项目已闭合后的聚合结果。

最终研究状态由代码推导：所有项目均得到有效结论时为 `complete`；至少一个项目得到有效
结论且另有项目为 `insufficient` 或 `blocked` 时为 `partial`；没有项目得到有效结论时为
`insufficient`。模型提交的状态必须与推导结果一致。

## 用户故事

1. 作为文档问题用户，我希望页码范围被保存为账本中的用户约束，避免 Agent 静默遗漏指定页面。
2. 作为文档问题用户，我希望保留每条约束的原文，便于审计“根据论文第 1-3 页”的实际解释。
3. 作为文档问题用户，我希望原文旁边有规范化要求，便于追踪覆盖情况，同时不要求系统预先理解问题语义。
4. 作为文档问题用户，我希望指定文档、比较对象和回答方面都被记录为用户约束，避免研究过程中偏离范围。
5. 作为多方面问题用户，我希望每个独立回答方面都成为研究任务，避免遗漏某一方面后提前结束。
6. 作为简单问题用户，我希望 Agent 在当前问题或公开会话上下文足够时直接回答，避免不必要的检索。
7. 作为文档事实问题用户，我希望上下文直答不能替代论文证据，确保文档结论有可靠依据。
8. 作为 Agent，我希望简单问题只创建必要数量的账本项目，避免强制固定的多步研究计划。
9. 作为 Agent，我希望复杂问题可以自主创建更多研究任务，自行决定哪些方面需要分别调查。
10. 作为 Agent，我希望可以针对每个研究任务自主选择搜索、导航、文本、页面、资产或不检索。
11. 作为 Agent，我希望在获得新证据、用户范围变化或能力失败后修订账本，以适应新的研究情况。
12. 作为 Agent，我希望可以把一个宽泛任务调整为多个独立任务，同时保留原任务的修订记录。
13. 作为 Agent，我希望可以合并重复任务，避免重复工作和相互矛盾的闭合记录。
14. 作为 Agent，我希望替换或调整任务时保留修订审计信息，避免已声明的任务从账本中消失。
15. 作为用户，我希望无法回答的项目以 `insufficient` 诚实闭合，而不是被隐藏。
16. 作为用户，我希望工具或范围失败以 `blocked` 闭合，从而区别于证据不足。
17. 作为用户，我希望矛盾证据以 `conflicted` 表示，避免 Agent 强行给出错误的正面或负面结论。
18. 作为 Agent，我希望 `evidence_ids` 记录使用了哪些观察结果，使证据与任务闭合原因可以分别审计。
19. 作为 Agent，我希望 `missing` 说明当前缺少什么，使部分或不足结论能够解释限制。
20. 作为 Agent，我希望 `completion_basis` 简短说明项目为何进入当前终态，将其作为轻量自检而非隐藏思维。
21. 作为用户，我希望缺少 `completion_basis` 的提交被拒绝，确保每个结果都有可审查的闭合原因。
22. 作为用户，我希望仍有 `pending` 或 `in_progress` 项目时任何终态提交都被拒绝，避免 `partial` 成为提前退出通道。
23. 作为用户，我希望最终状态由项目结果统一推导，避免模型在存在不足或阻塞项目时声称 `complete`。
24. 作为用户，我希望所有项目闭合后才能收到部分答案，使 `partial` 表示已闭合结论中存在限制，而不是 Agent 中途停止。
25. 作为用户，我希望全部项目都受限时报告 `insufficient`，避免没有有效结论的结果被包装成有用的部分研究。
26. 作为 Agent，我希望 evidence ID 经过当前 turn 的 Observation registry 校验，避免伪造、过期或仅导航 ID 被引用。
27. 作为用户，我希望视觉页面在形成视觉发现前不能作为引用依据，避免把原始图片误当成结构化证据。
28. 作为 Agent，我希望页码约束可以通过任意合法工具策略满足，系统不强制固定页面顺序但仍要求约束闭合。
29. 作为 Agent，我希望沿用现有动作、无进展、上下文和视觉预算，账本本身不增加任意项目数或版本数限制。
30. 作为 Provider 集成者，我希望两个模型 Provider 使用相同的账本和 disposition 合同，避免研究语义分叉。
31. 作为维护者，我希望提示词和工具 Schema 明确闭合规则，使无效模型行为在最终化前得到纠正。
32. 作为维护者，我希望账本及其修订在现有 turn replay 和调试投影中可见，便于诊断闭合失败而不暴露隐藏思维。
33. 作为维护者，我希望保留现有后端 identity、navigation、evidence、scope 和 revision 合同，确保这是 Agent 侧协议升级。
34. 作为测试作者，我希望用确定性的假模型覆盖每种闭合结果，避免依赖网络访问或 API key。

## 实施决策

### 1. 所有权与边界

- Research Agent 负责账本状态、项目语义、完成决策、证据充分性入口和最终答案生成。
- PageIndex 仍然只是 identity、navigation 和 evidence 服务。它不解析用户问题、不创建账本项目、
  不判断覆盖情况，也不推导 `complete`/`partial`/`insufficient`。
- 不新增替代性 facade。现有 research runner、工具分发器、状态投影、model adapter 和 application
  turn result 继续作为集成切入点。
- 不新增 PageIndex HTTP endpoint，也不改变搜索策略、树遍历策略或页面访问顺序。

### 2. 强制 Research Ledger

- 每轮必须创建账本，`submit_answer` 在账本不存在时必须失败。简单问题可以只有一个账本项目，
  不要求语义上的最少两个项目。
- 账本项目是平级记录，只有两种类型：`user_constraint` 和 `research_item`。研究任务不属于
  用户约束的子节点，系统不建立父子任务树，也不要求系统判断某个任务是否“完成了”某个约束。
- 每个项目都有稳定 ID、项目类型、要求文本、生命周期、disposition 和闭合依据。用户约束和
  研究任务使用同一套闭合字段。
- `user_constraint` 必须保存用户原文 `source_text` 和简短的 `normalized_requirement`，不能只保留
  规范化结果。
- `research_item` 由 LLM 自主生成，保存研究问题和证据要求。系统不预先规定问题的语义拆分。
- 研究任务可以被新增、调整、拆分、合并或替换；这些动作只改变平级项目集合，不改变项目之间的
  任务依赖。旧项目仍保留在本轮账本历史中，不能静默删除。最终化必须检查本 turn 中曾声明的
  所有项目，而不只是最后一次快照中的项目。
- 账本是 turn-local 的 append-only 版本投影。修订产生新版本并保留旧版本，账本事件可进入现有
  model context 和调试 replay，但不保存隐藏思维。

概念上的平面项目结构为：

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
  completion_basis: 必填
```

项目调整关系不是任务完成机制，只是防止静默删除的审计信息。若需要说明某次调整，可在
append-only 的修订事件中记录 `supersedes`、`delegated`、`merged` 等操作及受影响的项目 ID；
这些关系不参与项目状态推导，也不让任何项目免除终态校验。

### 3. 账本管理合同

- 将可选清单语义替换为名为 `manage_research_ledger` 的强制账本管理控制操作。操作支持 `create`
  和 `revise`，并返回当前平面项目集合、版本号及 append-only 修订事件。
- 创建操作同时接受用户约束和 LLM 研究任务。模型负责从用户原文提取约束，代码只校验字段形状、
  ID 唯一性和版本完整性。
- 修订可以新增、调整、拆分、合并或替换平级研究任务。修订必须保留旧项目 ID 和修订事件；它不
  能通过删除旧项目来表示任务完成。
- `supersedes`、`delegated` 和 `merged` 只作为可选修订审计信息，不建立研究任务之间的执行依赖，
  也不改变用户约束与研究任务同级的事实。
- 修订应由新观察结果、用户范围变化或明确的能力/证据阻塞触发。仅改变查询词、游标或继续读取
  不属于账本修订。
- 不设置产品级项目数或版本数上限。现有工具调用、token、无进展、上下文和视觉预算仍是过程边界；
  通用请求大小校验可以继续保护传输层。
- 模型可以在同一 turn 中先修订账本再执行研究，但现有函数循环仍要求控制操作和终态提交不能在
  同一个模型响应中同时出现。

账本控制操作的最小输入形状为：

```text
ManageResearchLedgerArguments:
  objective
  action: create | revise
  items: LedgerItemInput[]
  audit_events: optional revision events
```

`submit_answer.research_item_dispositions` 保留现有字段名以减少协议迁移，但其语义扩展为覆盖账本
中的全部项目类型，而不只是 `research_item`。

### 4. Disposition 与 completion_basis

账本中的每个 `user_constraint` 和 `research_item` 都必须由一个 disposition 闭合。disposition 合同为：

```text
ItemDisposition:
  item_id
  disposition: supported | conflicted | insufficient | blocked
  completion_basis: 非空的简短说明
  evidence_ids: 使用的 Observation ID；上下文直答时可以为空
  missing: 缺少信息的简短说明；insufficient/blocked 时必填
```

- `evidence_ids` 记录使用了哪些证据，不能代替项目为何完成的说明。
- `missing` 记录缺少的证据或能力，不能代替闭合原因。
- `completion_basis` 是简短的事实说明，例如“第 3 页已读取并完成图表视觉发现”，或“用户问题是
  历史回顾，引用的公开消息存在”。它不能要求或暴露隐藏模型推理。
- 对文档结论而言，`supported` 和 `conflicted` 通常至少需要一个合法 evidence ID。
- `insufficient` 要求非空 `missing`，且只有 Agent 到达明确边界（例如检索额度耗尽或上下文限制）时
  才允许使用。`no_match` 本身不是终态；只要仍有
  预算且没有明确阻塞，项目必须保持开放并继续研究。
- `blocked` 要求非空 `missing`，说明工具、scope、revision、Provider 或上下文失败。若存在失败码，
  需要在结构化状态中保留。
- 提交中的项目 ID 必须覆盖账本中的每个项目且不得重复；未知项目 ID、其他 turn 的 evidence ID 和
  仅导航 ID 都必须被拒绝。

### 5. 基于上下文直接完成

- 如果答案已经由当前用户问题或本轮提供的公开会话上下文充分推出，简单项目可以不调用
  PageIndex 直接闭合。
- `completion_basis` 必须明确写出上下文来源。“模型知道这个事实”或同义的记忆声明无效。
- 上下文直答使用明确的 `context_only` claim type，不携带 PageIndex evidence ID，也不能伪造文档
  引用。历史回顾继续使用公开历史消息 ID。
- 如果答案块声称文档、论文、页面、行、图或资产中的事实，它仍然是文档结论，即使历史上下文中
  出现过相同内容，也必须引用本轮证据。
- 上下文充分只是项目闭合方式，不能用来把未读取的文档约束标记为已满足。

### 6. 终态提交校验

最终化切入点在构造公开 turn 结果前执行全部检查：

1. 当前 Research Ledger 存在且至少包含一个项目。
2. 账本中的每个项目都有且只有一个 disposition；修订事件只能补充审计信息，不能替代项目闭合。
3. 没有任何项目仍处于 `pending` 或 `in_progress`。
4. 每个闭合记录都有非空 `completion_basis`。
5. `supported`/`conflicted` 文档 disposition 和答案块只能引用真实、合法的 Observation。
6. `insufficient`/`blocked` 项目必须说明缺少的信息或阻塞原因。
7. `partial` 包含从已闭合不足/阻塞项目推导出的用户可见 missing aspects 或 limitations；项目开放时
   不能使用 `partial` 提交。
8. 提交的 `research_status` 必须等于根据账本中全部项目 disposition 推导出的状态。

无效提交向模型返回结构化的 `invalid_terminal_submission` 错误，并在预算允许时继续本轮。模型可以
修复账本或 disposition。若硬边界强制进入最终化，runner 仍使用受限的最终化提示词和同一套完整性
检查；开放项目只能在明确依据下闭合为 `insufficient` 或 `blocked`。

### 7. 状态推导

runner 根据全部账本项目的 disposition 计算状态，不信任模型直接填写的标签：

- `complete`：每个项目都是 `supported` 或 `conflicted`，并具有合法证据或明确允许的上下文依据。
- `partial`：至少一个项目是 `supported` 或 `conflicted`，同时至少一个项目是 `insufficient` 或
  `blocked`。
- `insufficient`：没有项目获得有效结论，所有项目都是 `insufficient` 或 `blocked`。

公开答案、进度事件和持久化 turn outcome 都使用推导出的研究状态。模型在存在受限项目时声称
`complete`，或在存在开放项目时声称 `partial`，都会被拒绝。

### 8. 证据与视觉规则

- 现有 scope、revision、Observation identity、证据类型和引用校验继续有效。
- search、inspect、locate、descriptor、tree guide 和 result set 仍然只是导航材料。
- 文本读取创建文本 Observation。渲染页面或提取资产只创建原始视觉来源，不能单独成为可引用的
  视觉发现。
- 视觉结论只有在 `record_visual_findings` 创建与原始来源关联的 `visual_finding` Observation 后
  才能引用；来源页面必须在当前 turn 中被查看。
- 只有存在对应页面 Observation 时，`completion_basis` 才能说明“第 3 页已读取”；它不能替代
  文档结论所需的 evidence ID 或视觉发现链。
- 不新增独立的页面覆盖验证器。“第 1-3 页”作为平面账本中的用户约束保存，由 Agent 自主选择
  满足方式，最终化只检查项目终态和证据合法性。

### 9. Prompt 与工具 Schema 更新

- 工具描述明确账本是强制的，账本同时包含用户约束和研究任务，已声明的项目不能静默消失。
- 提示词说明 LLM 负责拆分和工具选择，可以修订平面项目集合，但提交前必须闭合每个项目。
- 提示词区分 `evidence_ids`、`missing` 和 `completion_basis`，并解释不检索的上下文直答，不鼓励
  暴露隐藏思维。
- `manage_research_ledger` Schema 支持新增、调整、拆分、合并和替换平级项目；修订审计信息可记录受影响的旧 ID
  和新 ID，但不表达执行依赖。
- disposition Schema 加入 `completion_basis` 和 `blocked`，保留证据校验与严格的未知字段拒绝。
- 两个 Provider adapter 使用同一套 provider-neutral Schema 和提示词语义。

### 10. 持久化、兼容性与可观测性

- 账本快照、修订事件、闭合记录、校验失败和推导状态都是 turn-local 研究事实，通过现有 replay/
  progress 可观测路径输出。
- 持久化业务结果继续保存用户可见答案、limitations、missing aspects 和 citations，不新增第二套
  推理数据库。
- 现有答案和证据合同只增加强制账本闭合字段及明确的 `context_only` claim type。缺少新字段的旧
  模型输出由正常结构化输出修复流程修复或拒绝。
- 账本功能不写入 PageIndex 状态、workspace 文件、搜索索引或源文件路径。

## 测试决策

测试只验证研究 runner 切入点上可观察到的模型/工具协议行为。使用假模型会话和假 PageIndex
research view，必要时 mock LLM completion；不依赖网络、Provider 凭据或真实 PDF 解析，除非已有
fixture 专门覆盖视觉证据 adapter。

必须补充以下测试：

1. 简单问题创建一个项目的平面账本，并在不调用检索的情况下基于上下文完成。
2. 历史回顾问题使用公开历史消息 ID 完成，并拒绝伪造的记忆证据。
3. 文档事实没有 evidence ID 时，即使 `completion_basis` 提到上下文也必须拒绝。
4. 没有账本的 turn 不能提交 `complete`、`partial` 或 `insufficient`。
5. 账本中存在开放项目时，任何终态提交都被拒绝，包括 `partial`。
6. 任一项目缺少 `completion_basis` 时提交被拒绝，并可以在下一次模型动作中修复。
7. 重复、未知、过期、仅导航和跨 turn 的 evidence ID 都被拒绝。
8. `supported`、`conflicted`、`insufficient` 和 `blocked` 分别执行各自的字段约束。
9. 请求第 1-3 页时没有第 3 页 Observation 不能完成；读取第 3 页后，视觉结论还必须形成
   visual finding 才能完成。
10. 预算耗尽后，未解决项目只能闭合为 `insufficient` 或 `blocked`；只有另有有效结论时才推导为
    `partial`。
11. PageIndex 或工具错误可以形成有边界的 `blocked` 项目，不能伪装成 `complete`。
12. 全部项目受限时推导 `insufficient`，有效和受限项目混合时推导 `partial`，全部有效时推导
    `complete`，不采信模型直接填写的标签。
13. 账本创建、修订、新增、调整、拆分、合并和替换都保留旧版本与审计事件，静默删除被拒绝。
14. `no_match` 且仍有预算时项目保持开放，不能借此提交；只有额度、工具错误或上下文边界才能
    闭合受限项目。
15. `context_only` 和历史回顾答案块遵守不同的引用规则。
16. 未执行 `record_visual_findings` 的视觉页面不能支持引用，也不能把视觉研究项目标记为
    `supported`。
17. 工具和提交 Schema 暴露必填字段、拒绝未知字段，并向两个 Provider 提供一致合同。
18. Prompt 合同测试包含强制账本、全部项目终态、`completion_basis` 和不暴露隐藏推理的要求。
19. 现有搜索、证据、revision 和视觉回归测试在不改 PageIndex API 的前提下继续通过。
20. replay/progress 投影包含账本修订和闭合事件，但业务结果不保存隐藏推理或原始图片 bytes。

测试应沿用现有 research-loop、unified-response、evidence-guard、prompt-contract 和 visual-flow
测试切入点，不新增第二套测试框架或独立覆盖验证子系统。

## 范围外

- 确定性语义解析器、预先定义所有研究任务，或固定页面/工具顺序。
- 独立页面覆盖服务、页面清单校验器、Planner 模型、多 Agent 协调器或答案生成 facade。
- 新增 PageIndex endpoint、搜索算法、检索额度或证据类型。
- 除通用传输和上下文安全边界外，新增产品级账本项目数或版本数上限。
- 使用 LLM 记忆、未声明假设或历史答案替代当前文档证据。
- 暴露 chain-of-thought、隐藏推理、Provider 内部 reasoning token 或 workspace 路径。
- 改变 PageIndex ref、revision pinning、scope isolation、citation snapshot 或视觉来源校验语义。
- 要求所有研究任务都必须正向支持；`conflicted`、`insufficient` 和 `blocked` 都是合法闭合结果。
- 重做会话 UI、后端 HTTP DTO、持久化保留策略或 Provider 选择策略。

## 补充说明

这份 spec 是 Agent 侧的闭合升级，用于收紧当前可选清单实现。第一阶段必须同时落地平面账本、
disposition 合同和最终化校验；只有修改提示词和 Schema 而没有最终化守卫，原有提前退出问题仍会
存在。

实现必须保留工作区中已有的用户改动，并使用现有本地 runtime 路径保存测试缓存和 replay 产物。
验证应包含聚焦研究测试、完整 pageindex-agent 测试套件，以及最终未跟踪文件审计，确保唯一新增
产物是这份 spec。

只有第 1-3 页回归、上下文直答、全部项目终态校验、状态推导、平面账本修订审计、
`completion_basis` 校验、预算/错误闭合和视觉发现证据链全部通过，才能验收。

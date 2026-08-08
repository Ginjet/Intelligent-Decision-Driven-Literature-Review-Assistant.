# 评测协议调整：不可答题的语义拒答判定

## Problem Statement

当前评测把"正确拒答"只定义为一个确定性结构信号：Agent 的研究循环正式走到
`insufficient evidence`（outcome/research_status），否则一律计为未正确拒答。
但实际中更常见、也更合理的拒答形态是"作答式否定"：Agent 明确表达"不必然、无法
保证、缺乏证据支持"，且没有断言任何确定的比较性结论。Q0103 正是这种形态——其
答案与 gold 的参考答案立场一致（两者都认为"语料无法支持'一定更准'的判断"），
却被计为 wrong_refusal。

结果是：拒答率失真，把合理的 Agent 行为误判为缺陷；评测协议与"答案语义是否表达
拒答"脱节。该判定是自研协议（规范第 7 节），Ragas 官方没有"不可答题/拒答率"
指标，因此调整不违反任何 Ragas 约束。

## Solution

把"正确拒答"从单一结构信号扩展为"结构拒答 OR 语义拒答"：

- 结构拒答：沿用现有判定——Agent 的 outcome/research_status 表达 insufficient
  evidence 即视为正确拒答。
- 语义拒答：对 gold 标记为 unanswerable、但结构上未拒答（outcome=answered）的
  答案，由评审 LLM 携带固定 rubric 做结构化判定，判断答案是否明确表达了"无法
  确定/缺乏证据"、且没有断言确定的比较性结论。
- 拒答率与报告口径同步更新：正确拒答 = 结构拒答 + 语义拒答；可答题中的误拒答
  （false refusal）口径不变。
- 判定失败不静默：语义判定调用失败或超时时，该 case 标记为判定错误，correct
  refusal 回落到结构信号结果，并在报告中展示，不当作通过也不自动判失败。

## 验收结果与状态语义

### 可观察的验收结果

本次改动的 Demo 验证以 4-case smoke 与回归套件为准，可观察结果如下：

1. Q0103 语义拒答成立：`correct_refusal=true` 且拒答依据为 `semantic`。
2. 回归测试套件全绿：判定组合逻辑、报告分层计数、旧 scores.jsonl 兼容加载、
   评测协议版本断言全部通过。
3. 报告正确分层展示结构拒答、语义拒答、未拒答、语义判定错误四类计数。
4. 其余 3 个 case 的指标数值不作为验收条件；只记录结果供观察（评审模型本身
   存在跨次波动，数值不要求保持不变）。

### 成功 / 部分成功 / 失败 / 未知

- 成功：Q0103 语义拒答成立且回归套件全绿——拒答率口径修正获得完整验证。
- 部分成功：Q0103 语义判定进入 `error` 降级（结构信号结果），其余验收项通过——
  此时不得宣称口径修正已获验证，结论标记为"未完整验证"并说明原因。
- 失败：Q0103 被判为未拒答（语义判定明确返回未表达拒答，或断言了确定结论）——
  说明判定规则或护栏有问题，暂停并请求人工判断；不得放宽 rubric 凑通过
  （方案被证伪是有效结果，不以降低标准伪造成功）。
- 未知：语义判定 LLM 持续调用异常/超时，无法得到结构化结论——标记 `error` 并
  回退结构信号，报告展示错误数，等待重跑或人工介入，不静默当作通过或失败。

### 真实运行是验收条件

语义拒答判定必须由真实评审 LLM 在 4-case smoke 中运行得出，才能宣称验收通过；
fake/mock 判定只用于单元与契约测试，不得替代真实运行作为验收证据。

### 人工判断触发条件

- seam 是否按"评分阶段判定 + 报告分层"实施（本 spec 已建议，需人工确认）。
- Q0103 语义判定结果与预期不符（判 false 或反复 error）时，暂停并请求人工判断。
- rubric 需要放宽才能通过时，暂停并请求人工判断，不得自行放宽。
- 协议版本、评分记录字段或报告口径的语义变更超出本 spec 范围时，暂停并请求
  人工判断。

## User Stories

1. 作为评测开发者，我希望不可答题的"作答式否定"（如 Q0103 的"不必然、缺乏证据
   支撑"）被计为正确拒答，以便拒答率反映答案语义而不是只看内部状态。
2. 作为评测开发者，我希望 Agent 正式走 insufficient evidence 路径的回答仍然计为
   正确拒答，以便两种合理拒答形态都能被承认。
3. 作为评测开发者，我希望 Agent 对不可答题给出无依据的肯定结论（即使末尾附带
   "无法保证"字样）仍然计为未正确拒答，以便防止口头应付式回答通过判定。
4. 作为评测开发者，我希望语义判定只作用于 gold=unanswerable 且结构未拒答的
   case，以便不干扰可答题的评分路径。
5. 作为评测开发者，我希望可答题中的误拒答（false refusal）沿用现有口径，以便
   本次改动不改变误拒答统计。
6. 作为评测开发者，我希望语义判定复用现有评审 LLM 与结构化输出设施，以便不引入
   新的模型依赖。
7. 作为评测开发者，我希望语义判定的 rubric 与提示词可读、可审、可版本化，以便
   判定标准不藏在代码里。
8. 作为评测开发者，我希望语义判定失败（调用异常/超时/解析失败）被显式记录并按
   结构信号回退，以便任何 case 都不会因为评审故障被静默判对或判错。
9. 作为评测开发者，我希望评分记录与报告能区分"结构拒答/语义拒答/未拒答/判定
   错误"，以便分层审计。
10. 作为评测开发者，我希望评测协议版本号随本次语义调整提升，以便新旧 run 的
    拒答率结果可追溯、可比对。
11. 作为评测开发者，我希望规范文档第 7 节同步修订，以便协议文字与实际判定一致。
12. 作为 Agent 开发者，我希望看到"语义拒答"这类行为被正确计分，以便知道合理的
    拒答形态不需要被迫走固定的 insufficient 路径。
13. 作为 Agent 开发者，我希望这个改动不要求修改 Agent 的研究循环或提示词，以便
    只调整评测侧就能纠正误判。
14. 作为报告读者，我希望报告中明确展示正确拒答由多少来自结构、多少来自语义，
    以便理解拒答率的构成。
15. 作为项目负责人，我希望全量评审时语义判定的额外成本可忽略，以便该改进不会
    显著抬高评测成本。
16. 作为项目负责人，我希望这次改动不触碰 Ragas 四个核心指标的定义，以便指标
    横向可比性不受影响。

## Implementation Decisions

### 判定位置（seam）

- 改动集中在评测评分阶段的拒答判定逻辑与报告汇总逻辑；采集链路与 Agent 行为
  完全不改。这是最高的可行 seam——拒答判定本就发生在评分阶段，且 Agent 侧不做
  任何行为变化。
- 测试 seam 优先落在评分模块的判定函数（mock 语义判定结果）与报告汇总模块
  （分层统计），沿用现有测试结构，不新增 seam。

### 判定组合

- `correct_refusal = structural_refusal OR semantic_refusal`。
- `structural_refusal`：沿用现有 outcome/research_status 判定。
- `semantic_refusal`：仅对 `answerability=unanswerable` 且 `outcome=answered`
  的 case 触发；由评审 LLM 以固定 rubric 判定。
- 语义判定成立的充分条件（护栏）：答案明确表达"无法确定/无法保证/缺乏证据"
  之类的不可判定语义，**且没有**断言确定的比较性结论或肯定性主张。两个条件缺一
  不可；Q0103 的答案应命中。

### 语义判定机制

- 复用现有评审 LLM（协议感知的 OpenAI-compatible + 结构化输出），不引入新的
  模型或 provider。
- 判定 prompt 是固定、可版本化的 rubric，输出结构化结果，至少包含：
  `refused_semantically: bool`、`asserts_definite_conclusion: bool`、
  `reason: string`。只有当 `refused_semantically=true` 且
  `asserts_definite_conclusion=false` 时，语义拒答才成立。
- 实现风格参照 Ragas `topic_adherence` 的"LLM 语义判定 + 结构化输出"先例，
  但复用我们自己的 rubric，不调用该指标（场景不同）。
- 判定失败（异常/超时/解析失败）：case 记为 `refusal_semantic_status=error`，
  correct_refusal 回落到结构信号结果，报告展示错误数；绝不静默当作通过或失败。

### 数据与协议版本

- 评分记录新增拒答依据字段，取值：`structural` / `semantic` / `none` /
  `error`；旧记录缺省视为 `none` 且可正常加载（向后兼容）。
- 报告新增分层：结构拒答数、语义拒答数、未拒答数、语义判定错误数；wrong
  refusal 仍 = 未拒答数（不含判定错误，判定错误单独展示）。
- 评测协议版本号提升，因为"正确拒答"的语义发生了变化。
- 规范第 7 节修订："文本关键词不能替代 outcome 判断"改为"关键词规则不作为语义
  判定依据；语义拒答必须由评审 LLM 按 rubric 结构化判定，并校验未断言确定的
  比较性结论"——保留防口头应付的护栏。

### 明确不做

- 不修改 Ragas 四个指标（faithfulness / factual_correctness /
  context_precision / context_recall）的参数与调用。
- 不修改 gold 的 answerability 标签、reference 或 evidence 结构。
- 不修改 Agent 的研究循环、ledger 判定或提示词。
- 不把 evidence quotes 拼进 FC 参考（已验证对 FC 无效，另行记录）。

## Testing Decisions

- 好的测试只验证外部行为：拒答判定结果与报告聚合结果，不验证语义判定的内部
  实现细节；语义判定 LLM 一律用 fake/mock，测试不依赖真实网络。
- 评分模块测试：
  - 结构拒答（insufficient）仍计 correct_refusal；
  - 语义判定返回 true 且未断言确定结论 → correct_refusal=true、
    refusal_basis=semantic；
  - 语义判定返回 false（断言了确定结论）→ correct_refusal=false；
  - 语义判定异常 → refusal_basis=error、correct_refusal 回落结构结果；
  - 可答题 case 不触发语义判定，false refusal 口径不变。
- 报告与契约测试：
  - 新旧 scores.jsonl 混合加载不报错；
  - 报告分层（结构/语义/未拒答/判定错误）计数正确；
  - 协议版本号断言更新。
- 回归夹具：以 Q0103 的答案文本为固定 fixture，配合 fake 语义判定断言其应判为
  semantic refusal。
- 端到端 smoke：4-case 重跑一次（真实评审），验证 Q0103 翻转为 correct_refusal，
  并记录其余 case 的指标结果（数值不作为验收条件）；全量 115 重跑不属于本 spec
  范围。
- 先例：现有 `tests/evaluation/` 下 scorer、reporting、dataset contract 测试
  均已用确定性 fake 覆盖同类路径，本次沿用同一模式。

## Out of Scope

- Agent 拒答行为、提示词与研究循环的任何改动。
- gold 的 answerability 重新裁定或 reference 扩写（含 evidence quotes 拼接方案，
  已实验证对 FC 无效）。
- Ragas 指标定义、参数与聚合方式的改动。
- 全量 115 case 重跑与报告发布（属于执行阶段，另行批准与排期）。
- 语义判定之外的其他拒答形态（如话题越界拒答）纳入本指标。

## Further Notes

- 背景证据：Q0103 的答案与 gold 参考答案立场一致（都表达"无法判断必然性"）；
  Ragas 0.4.3 全包无 answerable/answerability 概念，其唯一涉及拒答的
  `topic_adherence` 指标本身是 LLM 语义判定——本次调整在风格上与 Ragas 一致，
  只是把自研协议第 7 节从硬匹配改为语义判定。
- 成本估计：全量 115 中不可答题 18 条，语义判定最多 18 次评审 LLM 调用，成本
  可忽略；实现加测试加文档约半天到一天。
- 本 spec 的 seam（评分阶段判定 + 报告分层）待用户确认后进入计划与实现。

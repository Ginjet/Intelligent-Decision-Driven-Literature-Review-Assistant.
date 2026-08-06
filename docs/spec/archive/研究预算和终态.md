---
labels:
  - ready-for-agent
---

# 研究预算与终态提交闭环

## Problem Statement

在真实文档研究中，Agent 可能已经获得了回答所需的证据，却因为研究预算把所有工具调用
混在一起计费而无法提交结果。例如用户询问“ASIL 的框架图在第几页，它画了什么内容？”时，
Agent 已经定位到第 2 页的 Fig. 1，并获得文本或视觉证据，但 Ledger 仍处于 `pending` 或
`in_progress`。达到调用上限后，系统禁止继续调用 Ledger 管理工具，`submit_answer` 因开放项目
而失败；随后系统又接受 `request_clarification`，把内部协议失败错误地呈现为用户问题不清楚。

当前问题不是 PageIndex 的 `object` Schema，也不是 PageIndex 上游请求未完成，而是 Agent 侧的
预算分类、终态工具目录、提交错误状态机和重试语义不一致：

- `search`、`read_text`、`view_page`、`view_asset` 等真正获取外部证据的动作，与 Ledger 控制、
  导航和终态提交共享同一计数，但没有共享正确的计费规则；
- Formal function loop 在终态阶段不能修订 Ledger，终态提示又禁止所有工具调用；
- `submit_answer` 被拒绝后没有锁定终态修复状态，澄清调用可以绕过提交错误；
- Provider 临时错误、协议格式错误和研究结论不足没有清晰分层；
- 现有测试覆盖 Ledger 字段和证据校验，但没有证明预算耗尽后仍可正常关闭 Ledger，也没有覆盖
  ASIL 主路径和提交失败后的错误映射。

## Solution

为 Agent turn 建立一个可观测、可重复的研究闭环：预算只限制获取新证据的高成本动作，所有低成本
控制和终态操作不消耗研究额度；额度耗尽后进入受控 finalization，模型仍可以修订 Ledger 并提交
答案，但不能再获取新的外部证据。

模型仍负责研究语义和终态判断，必须明确提交每个 Ledger 项目的 `lifecycle`、`disposition`、
`completion_basis`、`evidence_ids` 和 `missing`。代码只做结构、覆盖、证据、scope/revision、
状态推导和错误边界校验，不根据“读过几页”、工具错误总数或是否存在 Observation 自行猜测项目
是否完成。

终态流程遵循以下行为：

```text
research
  ├─ 高成本动作仍有额度 ──> 获取证据
  ├─ 高成本额度耗尽 ─────> finalization
  └─ 低成本控制动作 ─────> 继续维护状态但不增加证据额度

finalization
  ├─ manage_research_ledger / record_visual_findings
  ├─ submit_answer 成功 ──> answered 或 insufficient_evidence
  └─ submit_answer 失败 ──> 最多两次协议修复
                              ├─ 修复成功 ──> 正常终态
                              └─ 仍失败 ───> invalid_terminal_submission
```

## User Stories

1. As a document question user, I want the Agent to answer the ASIL figure question after it has found the evidence, so that a research budget boundary does not hide a valid result.
2. As a document question user, I want the answer to identify physical page 2 when the framework figure is on that page, so that page numbering is explicit and verifiable.
3. As a document question user, I want the answer to describe what the figure shows, so that locating the page alone is not treated as a complete answer.
4. As a document question user, I want a valid PageIndex citation for the page or visual finding, so that the answer can be checked against the source.
5. As a document question user, I do not want an internal submission failure to be presented as a request for clarification, so that I can distinguish a bad system run from an ambiguous question.
6. As a document question user, I want a real protocol failure to be reported explicitly, so that retrying the turn is meaningful.
7. As a document question user, I want evidence insufficiency to be distinguished from a tool or service failure, so that limitations are accurately explained.
8. As an Agent, I want Ledger creation and revision to remain possible after evidence budget exhaustion, so that every declared project can reach a terminal lifecycle.
9. As an Agent, I want `submit_answer` to remain available after evidence budget exhaustion, so that acquired evidence can still be returned.
10. As an Agent, I want new `search`, `read_text`, `view_page`, and `view_asset` calls blocked after the high-cost budget is exhausted, so that the turn remains bounded.
11. As an Agent, I want `inspect`, `continue_result`, and `locate_page` to be non-billing actions, so that navigation overhead does not consume evidence capacity.
12. As an Agent, I want `manage_research_ledger` and `record_visual_findings` to be non-billing actions, so that control state and already-fetched visual sources can be finalized.
13. As an Agent, I want `submit_answer` and `request_clarification` to be non-billing actions, so that terminal decisions are never prevented by the research budget.
14. As an Agent, I want the same logical high-cost operation retried without double charging the evidence budget, so that transient failures do not consume multiple research slots.
15. As an Agent, I want a changed query or changed locator to count as a new logical operation, so that budget accounting still limits genuinely new research.
16. As an Agent, I want a structured error after an invalid terminal submission, so that I can repair the Ledger or disposition fields instead of guessing from prose.
17. As an Agent, I want at most two terminal repair attempts, so that malformed output cannot create an unbounded loop.
18. As an Agent, I want a clarification call rejected after a failed terminal submission, so that clarification cannot bypass the finalization contract.
19. As an Agent, I want temporary Provider and network failures retried with bounded exponential backoff, so that transient outages do not immediately fail a valid research turn.
20. As an Agent, I want protocol and Schema errors excluded from network-style retries, so that malformed output is repaired as a protocol issue rather than retried five times.
21. As a model Provider integrator, I want OpenAI and compatible Providers to receive the same finalization tool catalog and error semantics, so that research behavior does not vary by adapter.
22. As a model Provider integrator, I want Provider retries to be separate from research evidence budget accounting, so that transport attempts do not appear as research actions.
23. As a maintainer, I want one canonical high-cost budget counter, so that visual and text acquisition cannot drift into separate quota rules.
24. As a maintainer, I want legacy configuration names to remain readable without enforcing a second visual quota, so that existing environments do not silently change their research boundary.
25. As a maintainer, I want terminal failure events recorded without raw model reasoning or image bytes, so that debugging remains useful without exposing sensitive internals.
26. As a maintainer, I want hard context exhaustion to fail explicitly when the model can no longer finalize, so that the system does not fabricate an `insufficient` or `blocked` conclusion.
27. As a maintainer, I want tool failures associated with the affected research items, so that one failed action does not close unrelated Ledger projects.
28. As a tester, I want deterministic scripted-model tests for budget classification, so that these rules do not depend on network access or API keys.
29. As a tester, I want a deterministic test for budget exhaustion followed by Ledger closure and answer submission, so that the original deadlock cannot regress.
30. As a tester, I want a deterministic test for invalid submission followed by clarification, so that the forbidden `clarification_required` fallback is permanently covered.
31. As a tester, I want retry tests to assert both retry count and sleep sequence, so that an off-by-one retry policy cannot pass silently.
32. As a tester, I want the ASIL scenario to run through the real evidence and visual-finding contract, so that a fixed answer string cannot masquerade as a successful research path.

## Implementation Decisions

1. **Ownership and boundary**

   The Research Agent owns the turn-local budget, Ledger lifecycle, finalization state, Provider retry
   classification, and public result mapping. PageIndex remains an identity, navigation, and evidence
   service. This Spec does not modify PageIndex HTTP endpoints, search semantics, parser behavior, or
   document revision rules.

2. **One canonical evidence budget**

   The Agent has one canonical counter for evidence-acquisition attempts. The billing set is exactly:
   `search`, `read_text`, `view_page`, and `view_asset`. The non-billing set is exactly:
   `inspect`, `continue_result`, `locate_page`, `manage_research_ledger`, `record_visual_findings`,
   `submit_answer`, and `request_clarification`.

   Existing `max_actions`/`max_tool_calls` configuration remains the compatibility entry point for the
   canonical budget. Existing visual-limit names may remain readable for compatibility, but they must not
   create a second counter or reject a call independently. Model context exposes one remaining evidence
   budget; deprecated visual fields are not used for admission decisions.

3. **Logical operation accounting**

   A high-cost attempt receives a stable logical operation key derived from the normalized action and its
   revision-bound target/query, excluding provider request IDs and model call IDs. A retry with the same key
   is allowed without another budget charge. A changed query, locator, document, page, line range, or asset
   creates a new key and consumes a new slot. The budget reservation happens before the external research
   call; success, no-match, blocked, and retryable failure all represent one attempted logical operation.

4. **Finalization catalog**

   Once the evidence budget or no-progress boundary is reached, the model catalog must remove all high-cost
   acquisition tools while retaining `manage_research_ledger`, `record_visual_findings` for already-fetched
   visual sources, and `submit_answer`. `request_clarification` remains a genuine early-turn terminal option,
   but it cannot be accepted after a terminal submission has been rejected.

   Finalization is a state transition, not an automatic answer. The model must explicitly revise open Ledger
   items to terminal states and submit the complete disposition set. Control calls remain exclusive within a
   model response.

5. **Terminal submission repair**

   `submit_answer` validation failures return a structured function output containing a stable error code,
   safe message, and repair attempt number. The runner allows at most two terminal repair attempts. A
   subsequent `request_clarification` is treated as another invalid terminal submission while repair is
   active. If repair still fails, the runner records `invalid_terminal_submission` in replay and returns a
   non-retryable public failure; it never returns `clarification_required` for this path.

6. **Model responsibility for semantic completion**

   The model must supply `lifecycle`, `disposition`, `completion_basis`, `evidence_ids`, and `missing` for
   every declared Ledger item. Code verifies field shape, item coverage, terminal lifecycle, evidence
   identity, scope/revision, and derived research status. Code does not infer completion from observation
   counts, page numbers, tool success, or a global error list.

   `insufficient` means the model explicitly records missing verifiable information at a permitted research
   boundary. `blocked` means the model explicitly records a tool, service, scope, revision, Provider, or
   context failure. A model/provider failure that prevents any finalization request is returned as a public
   failure (`provider_unavailable`, `model_unavailable`, or `context_limit`) rather than fabricated Ledger
   state.

7. **Failure attribution**

   Tool errors retain the originating call and declared `research_item_ids` in safe structured state. A
   failure is not applied to every open item. The model decides which affected items become `blocked` and
   must provide a non-empty `missing` and `completion_basis`.

8. **Provider retry policy**

   A temporary Provider or network error gets one initial request plus at most five retries, with waits of
   `1`, `2`, `4`, `8`, and `16` seconds. The retry policy applies to recognized transient transport classes,
   HTTP 408/409/429, and HTTP 5xx. Protocol/schema errors, unsupported capabilities, invalid model output,
   and non-retryable 4xx errors do not receive network-style retries.

   Protocol repair has its own small bound and does not consume evidence budget. Provider transport retries
   do not consume evidence budget or create new research operations. Retry callbacks and observability
   events report logical retry number, total retry limit, and safe error classification only.

9. **Context hard limit**

   If the hard model context limit prevents another finalization request, the runner returns an explicit
   context failure and preserves the open turn as failed. It does not manufacture a successful
   `insufficient_evidence` result or mutate open Ledger items on the model's behalf.

10. **ASIL acceptance path**

    The acceptance path uses a reproducible two-page PDF fixture or controlled ASIL document, a scripted
    model session, and the existing PageIndex research view. It must exercise page/visual evidence, the
    `record_visual_findings` chain, Ledger closure, and `submit_answer`. The answer must cite physical page
    2 and describe the framework contents from the resulting observation; a fixed hard-coded answer is not
    an acceptable substitute.

11. **Compatibility and versions**

    The provider-neutral tool catalog, finalization prompt, and budget projection are versioned together.
    Prompt and tool schema versions are bumped when the finalization catalog or budget fields change, so
    provider prompt caches cannot reuse the old contract. Existing PageIndex and public Agent error codes
    remain stable; `invalid_terminal_submission` is the stable protocol failure code.

## Testing Decisions

1. Tests verify externally observable runner behavior, returned structured tool outputs, public failures,
   citations, budget context, and replay events. They do not assert private helper call order unless that
   order is part of the tool protocol.
2. The highest existing seam is the research runner with a scripted native-function session and a fake
   PageIndex research view. This seam covers budget admission, finalization catalog, Ledger revision,
   terminal submission, evidence qualification, and public result mapping without network access.
3. Budget tests cover every billing and non-billing action, the exact boundary, multiple calls in one native
   response, duplicate logical operation keys, changed operation keys, no-progress interaction, and the
   fact that finalization controls remain usable after exhaustion.
4. Terminal tests cover an open-item rejection, missing completion basis, invalid evidence, status mismatch,
   correction within two attempts, clarification after rejection, and final `invalid_terminal_submission`.
5. Context-limit tests verify that the model is not called after the hard limit and that no deterministic
   Ledger disposition or successful insufficient answer is fabricated.
6. Retry tests use a fake Provider client and injectable sleep or a mocked clock. They assert transient
   classification, five retry waits (`1,2,4,8,16`), non-retry for protocol errors, exhausted failure
   mapping, and the absence of evidence-budget increments during transport retries.
7. Provider contract tests assert that OpenAI and compatible sessions expose the same finalization catalog,
   required fields, error envelope, prompt version, and tool schema version.
8. ASIL visual regression tests use the existing visual-flow seam plus a reproducible two-page document. They
   assert physical page 2, a visual-finding Observation, a cited answer block, and the absence of
   `clarification_required`. A real external LLM smoke is recorded separately as `passed`, `partial`,
   `failed`, or `unknown`; a scripted test cannot claim real model decision quality.
9. Existing Ledger, evidence-guard, unified-response, model-adapter, retrieval, and visual-flow tests are
   extended rather than replaced. The full repository test command remains the final regression gate.
10. Current baseline evidence before this Spec is 214 passing tests; the new acceptance cases are required
    before this feature can be marked passed.

## Out of Scope

- Changing PageIndex HTTP endpoints, identity/ref formats, revision pinning, scope isolation, search ranking,
  parser behavior, reranking, or visual asset extraction.
- Reopening the already-defined flat Research Ledger field contract, disposition vocabulary, or evidence
  citation rules except where needed to carry safe failure attribution.
- Adding a Planner, QueryPlan, fixed page traversal, semantic sufficiency classifier, deterministic answer
  generator, or second Agent facade.
- Persisting Ledger state, raw Provider replay, hidden reasoning, image bytes, or tool trajectories in the
  business Agent database.
- Adding a second visual budget, product-level Ledger quota, distributed worker, background retry queue, or
  production-grade rate limiter.
- Redesigning the Streamlit/UI experience, user-facing clarification wording, or conversation retention.
- Treating a synthetic fixture or scripted model as proof of real Provider reasoning quality.
- Automatically retrying all PageIndex calls in a second network loop when the existing retryable tool error
  contract already returns control to the Agent.
- Changing the accepted conclusion for the ASIL question or lowering citation and evidence requirements to
  make a Demo pass.

## Further Notes

This Spec is a narrow follow-up to the existing local Spec at `.scratch/research-ledger-closure/spec.md`.
That Spec remains authoritative for flat Ledger structure, completion fields, evidence identity, and
PageIndex boundaries. This document supersedes only the remaining budget, finalization, retry, and regression
behavior described here.

The local issue-tracker publication path is `.scratch/research-budget-terminal-closure/spec.md`. No source
code, PageIndex API documentation, user data, workspace data, or existing Spec is modified by publishing this
document. The implementation must preserve the current dirty worktree and route disposable test output to
`.local/runtime/`.

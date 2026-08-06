# ReAct Agent 多工具串行执行规范

状态：已完成（2026-08-01）

验收状态：已按对应实施计划完成。独立验收确认 49 项 targeted Agent 测试、150 项
全量测试和 Ruff 检查通过；未引入工具并发、PageIndex API 变更或真实模型/GPU 测试
依赖。

## Problem Statement

`examples/react_agent` 当前要求每个 ReAct 工具轮恰好包含一个工具调用。这个限制由
prompt、Chat Completions 请求参数和 orchestrator 校验共同实施。

实际使用中，兼容 OpenAI tool-calling 协议的模型仍可能在一次响应中返回多个
`tool_calls`。当前 Agent 会把这种响应判为 schema error，丢弃这些本来可能有效的调用，
然后额外请求模型修复。该行为带来以下问题：

- 已经完整生成的合法工具参数不能被使用；
- 增加一次模型往返、token 消耗和失败机会；
- provider 即使忽略 `parallel_tool_calls=false`，Agent 也无法稳健接收结果；
- “模型一次返回多个调用”被错误地等同于“本地同时执行多个调用”；
- 已经提供列表参数的 batch 工具仍可能被拆成多个模型调用；
- 工具结果、action limit、no-progress 和 replay 没有多调用语义。

RTX 2060 实验已经证明 embedding 与 reranker 可以连续完成当前检索任务，但现有
PageIndex workspace 锁没有为 endpoint 并发带来吞吐收益。任务完成优先于显存余量，
但没有数据支持在 Agent 中引入并行 worker、GPU 并发搜索或并发 state 写入。

本规范要解决的是模型协议不匹配，不是实现工具并发。

## Solution

ReAct Agent 允许一个工具轮返回一个或多个工具调用。所有调用由 orchestrator 按模型
返回顺序在当前线程中逐个执行，任何时刻最多只有一个工具正在执行。

模型应直接使用现有工具的列表参数形成 batch：

- 多个 NodeRef 合并到一个 `get_node_descriptors` 调用；
- 多个 NodeRef 合并到一个 `read_node_text` 调用；
- 多个 PageRef 合并到一个 `view_pages` 调用；
- 多个 AssetRef 合并到一个 `view_assets` 调用。

第一版不自动合并多个独立 tool call。若模型仍返回多个同名调用，Agent 按原顺序串行
执行，并为每个原始 `call_id` 返回独立结果。这样避免拆分 partial success、视觉附件和
observation ID 时引入新的映射协议。

一个多调用工具轮的处理顺序为：

1. 校验整个 ModelTurn 的结构、call ID 唯一性和剩余 action 配额；
2. 把模型输出的全部 function call 记录到 replay；
3. 按返回顺序逐个执行调用并更新同一个 AgentRunState；
4. 收集每个调用的 observation，不因单个调用失败取消其他调用；
5. 按原 call 顺序追加全部 function output；
6. 所有 function output 完成后，再按原顺序追加视觉附件；
7. 更新 action/no-progress 限制并进入下一次模型决策或 forced finalization。

模型仍不得在一个 turn 中同时返回工具调用和最终答案。模型也不得让一个调用消费同一
turn 中另一个调用尚未返回的 pool ID、Ref 或 observation ID。

## User Stories

1. 作为 Agent 使用者，我希望模型一次返回多个合法工具调用时 Agent 能继续完成任务，
   以便不因 provider 行为差异浪费一次模型修复。
2. 作为 Agent 使用者，我希望多工具支持不自动增加本机 GPU 并发，以便当前硬件继续
   使用已经验证可工作的检索路径。
3. 作为 Agent 使用者，我希望一个调用失败时同一轮其他独立调用仍能执行，以便局部
   参数错误不会丢弃全部工作。
4. 作为 Agent 使用者，我希望每个调用都得到与其 call ID 对应的结果，以便模型能够
   正确理解哪个工具成功或失败。
5. 作为 Agent 使用者，我希望工具严格按照模型返回顺序执行，以便相同输入产生确定的
   state、trace 和 replay。
6. 作为 Agent 使用者，我希望多调用仍受总 action limit 约束，以便模型不能绕过运行
   预算。
7. 作为 Agent 使用者，我希望多调用仍受 no-progress limit 约束，以便无效循环最终会
   停止。
8. 作为 Agent 使用者，我希望工具调用与最终答案继续互斥，以便模型不能在观察结果前
   提交未经验证的答案。
9. 作为 Agent 使用者，我希望最终答案仍只能引用本次实际读取或查看的 observation ID，
   以便多调用不会放宽 citation contract。
10. 作为 Agent 使用者，我希望同一轮的视觉工具结果保持正确图片顺序，以便 VLM 能把
    图片与 observation ID 对应起来。
11. 作为 Agent 使用者，我希望单工具模型继续按原行为工作，以便现有 provider 和测试
    不需要升级。
12. 作为 Agent 使用者，我希望模型优先把多个 NodeRef 放入一个 descriptor batch，
    以便减少 HTTP 和 workspace 锁排队开销。
13. 作为 Agent 使用者，我希望模型优先把多个 NodeRef 放入一个 evidence batch，以便
    PageIndex 能保留输入顺序和逐项错误。
14. 作为 Agent 使用者，我希望模型优先把多个 PageRef 放入一个页面 batch，以便避免
    重复渲染请求开销。
15. 作为 Agent 使用者，我希望模型优先把多个 AssetRef 放入一个 asset batch，以便
    避免重复 I/O 请求。
16. 作为 Agent 使用者，我希望多个 search 调用仍然串行，以便 embedding 与 reranker
    不会同时执行。
17. 作为 Agent 使用者，我希望同一 CandidatePool 的多次扩展保持顺序，以便 pool cursor
    不会发生竞争。
18. 作为 Agent 使用者，我希望 stale revision 按调用顺序失效 Ref，以便后续调用看到的
    state 与 trace 一致。
19. 作为 Agent 使用者，我希望同一轮后续调用不能读取尚未返回给模型的新 Ref，以便
    模型不会依赖猜测的工具输出。
20. 作为模型适配器维护者，我希望 Chat Completions 响应中的多个 function call 都能被
    解析，以便适配器不丢失 provider 输出。
21. 作为模型适配器维护者，我希望重复 call ID 在执行前被拒绝，以便 replay 不出现
    无法区分的 tool result。
22. 作为模型适配器维护者，我希望所有 tool output 位于下一条普通用户消息之前，以便
    多调用 replay 满足 Chat Completions 消息顺序要求。
23. 作为 orchestrator 维护者，我希望每个调用继续获得独立 step，以便 HTTP trace、
    tool trace 和 action count 可直接关联。
24. 作为 orchestrator 维护者，我希望多调用执行复用现有 ToolExecutor，以便不复制工具
    参数验证和错误归一化逻辑。
25. 作为 orchestrator 维护者，我希望多调用不创建线程或 task group，以便
    AgentRunState 保持当前单线程可变对象模型。
26. 作为 orchestrator 维护者，我希望一个调用的 contract error 被转换成独立
    ToolObservation，以便剩余调用仍能执行并进入 replay。
27. 作为测试维护者，我希望在 orchestrator seam 验证完整多调用行为，以便测试关注
    外部执行顺序和最终 state，而不是私有 helper。
28. 作为测试维护者，我希望模型适配器测试验证请求参数、解析和 replay 编码，以便
    provider wire contract 的回归能被直接发现。
29. 作为测试维护者，我希望 deterministic tests 不访问真实模型、Ollama 或网络，
    以便日常测试稳定快速。
30. 作为项目维护者，我希望 PageIndex HTTP API 和 workspace 锁保持不变，以便本功能
    只影响调用 Agent。
31. 作为项目维护者，我希望第一版不自动合并多个 call ID，以便避免新增结果拆分和
    observation 重映射协议。
32. 作为项目维护者，我希望未来真正并行执行需要独立规范和实验，以便这次协议修复
    不隐式扩大为并发架构改造。

## Implementation Decisions

### 1. 责任边界

- PageIndex 继续只负责 identity、navigation 和 evidence。
- ReAct Agent 继续负责问题状态、工具选择、证据充分性和最终答案。
- 多调用接收、执行顺序、action budget、replay 和错误隔离属于 orchestrator。
- ToolExecutor 继续负责单个调用的参数验证、HTTP 调用、state 更新和 trace。
- 不向 PageIndex 增加多工具 endpoint 或 Agent state。

### 2. ModelTurn 协议

- `ModelTurn.tool_calls` 继续使用有序 tuple，不引入新的 response schema。
- 合法工具轮包含一个或多个 tool calls，并且不包含 final answer。
- 合法答案轮不包含 tool call，并且包含一个 final answer。
- 一个 turn 同时包含 tool calls 和 final answer 继续视为 model schema error。
- 同一 turn 内的 `call_id` 必须非空且唯一。
- 工具调用数量不得超过当前 run 剩余的 action 配额。
- 结构错误继续使用现有的一次 repair 机制；repair 后仍不合法则 run 失败。

### 3. Chat Completions 能力

- 工具决策请求允许 provider 返回多个 tool calls。
- wire-level `parallel_tool_calls` 只表达“模型可生成多个调用”，不表示本地并发执行。
- 适配器继续接受 provider 返回的一个或多个 function call，并保持原始顺序。
- query planning、answer repair 和 forced finalization 继续禁止工具调用。
- 单工具响应的解析和 replay 形状保持兼容。

### 4. Prompt 行为

- 移除“每个工具轮恰好一个调用”的硬限制。
- 允许模型返回一个或多个互相独立、基于当前 replay 已知数据的调用。
- 明确说明 Agent 会串行执行，模型不得假设执行重叠。
- 明确要求 batch-capable 工具使用其列表参数，而不是拆成多个同名调用。
- 同一 turn 的调用不得消费 sibling call 将产生的新 pool ID、Ref 或 observation ID。
- search subquery 继续只用于已识别的证据缺口，不应把全部可选 subquery 一次执行。
- final answer 与 tool calls 继续互斥。

### 5. 串行执行语义

- orchestrator 在当前线程中按 `tool_calls` 顺序调用 ToolExecutor。
- 第一版不使用线程、async task、process、semaphore、resource lane 或 worker pool。
- 每个 tool call 独立增加一次 `agent_action_count` 并获得唯一 step。
- 每个调用使用执行前后 progress snapshot 和 action fingerprint 更新 no-progress 状态。
- 整组调用全部得到结果后才检查 forced-finalization 条件。
- 在接受一组调用前验证其数量不超过剩余 action 配额，因此执行中不会越过上限。
- 后续调用看到前序调用已经确定写入的 AgentRunState；执行结果仍不会在组内重新交给
  模型决策。

### 6. Batch 策略

- `get_node_descriptors`、`read_node_text`、`view_pages` 和 `view_assets` 的列表参数是
  第一版唯一 batch 入口。
- 模型直接构造 batch；orchestrator 不合并或拆分原始 call。
- 多个同名调用不会触发 schema repair，仍按 call 顺序串行执行。
- 每个原始 call ID 始终获得一个独立 output。
- 现有 PageIndex ordered batch 和 partial-success contract 保持不变。
- 自动 call coalescing 只有在后续数据证明必要时才单独设计。

### 7. 错误与状态

- 单个调用的参数、HTTP、transport 或 stale-revision 错误继续归一化为该调用的
  ToolObservation。
- 一个调用失败不取消同组尚未执行的调用。
- stale revision 对 RefRegistry 的失效按原始调用顺序立即生效。
- 后续调用若因此引用失效 Ref，将获得自己的 tool contract error。
- 不回滚已经成功的前序调用，也不引入跨调用事务。
- CandidatePool、RefRegistry、ObservationRegistry、CitationRegistry 和 assessment
  继续只由当前线程修改。
- latest evidence assessment 继续按调用顺序更新，最后一个提供 assessment 的调用获胜。

### 8. Replay 与视觉附件

- 模型 turn 的全部 function call 必须先以原顺序进入 replay。
- 所有调用执行完成后，按同一顺序追加每个 function call output。
- 每个 output 使用其原始 call ID，不合并为一个匿名结果。
- function output 继续排除图片 base64。
- 多调用中所有 function output 必须先于任何新的普通 user message。
- 视觉附件在全部 function output 之后按 call 顺序追加。
- 视觉附件说明必须保留 observation ID；多个调用的附件不得改变图片与 observation
  的顺序对应关系。
- trace 继续不得记录图片 base64、API key 或隐藏 reasoning。

### 9. 计数和终止

- `agent_action_count` 继续表示实际执行的 tool call 数，而不是模型 turn 数。
- repeated-action fingerprint 继续按单个调用计算。
- no-progress 继续按单个调用顺序更新，但只在整组结果写入 replay 后决定是否终止。
- 如果组内后续调用产生进度，no-progress count 按现有规则重置。
- action limit 不因一个 turn 包含多个调用而增加。
- forced finalization 继续只能使用已经进入 replay 的 observation。

### 10. 可观察性与兼容性

- 每个调用继续产生独立 tool started/completed/failed trace event 和 step。
- 第一版不要求新的 group trace schema；同一 model turn 可由连续 call ID 和 step 还原。
- 单工具 turn 的 trace、state、replay 和答案行为保持不变。
- HTTP API、Ref schema、ToolObservation schema、FinalAnswer schema 和 citation 规则不变。
- runtime 配置不增加并发上限或 GPU 参数。

## Testing Decisions

最高测试 seam 是 orchestrator 的完整 ReAct tool turn：给定包含多个 ToolCall 的
ModelTurn，验证调用顺序、独立结果、state、计数、replay 和最终答案。该 seam 复用现有
scripted model、scripted tools 和 trace fixture，不新增测试专用调度接口。

模型适配器是第二个必要 seam，只验证 Chat Completions 请求和响应边界：

- 工具请求允许多个 tool calls；
- 两个或更多 function call 按响应顺序解析；
- 重放时一个 assistant tool-call message 后跟全部对应 tool outputs；
- 视觉附件只出现在全部 tool outputs 之后；
- 单工具和 final-answer 解析保持兼容。

orchestrator 行为测试覆盖：

- 两个合法调用按顺序执行且不触发 repair；
- 每个调用获得独立 step、action count 和 function output；
- 第一个调用失败时第二个调用仍执行；
- 中间调用无进度、后续调用有进度时 no-progress 正确重置；
- 多个连续无进度调用在整组 replay 完整后 forced finalize；
- 重复 call ID 在执行前进入一次 repair；
- 调用数超过剩余 action 配额时在执行前进入一次 repair；
- 多个 search 调用保持串行调用顺序；
- stale revision 影响后续调用时结果确定；
- 单工具 turn 保持现有行为；
- 多调用最终答案仍只能引用已注册 observation ID。

prompt 测试覆盖：

- 允许多个独立调用；
- 明确本地串行执行；
- 明确四个 batch-capable 工具使用列表参数；
- 明确禁止同轮 sibling-result 依赖；
- 保留 navigation 不是 evidence、citation 和 final-answer 约束。

HTTP 集成测试使用 deterministic scripted model 和本地 TestClient，至少覆盖一个多调用
turn 经过真实 ToolExecutor 和 PageIndex client seam。测试不得访问远程模型、Ollama 或
外部网络。

测试只断言外部可观察行为，不断言私有 helper 调用次数、内部循环形状或未来可重构的
方法名称。

## Out of Scope

- 不并行执行任何 Agent 工具。
- 不实现线程池、async task group、process pool 或 resource semaphore。
- 不允许两个 embedding/reranker search 同时推理。
- 不缩小或移除 PageIndex workspace/search 锁。
- 不为 AgentRunState 增加锁、不可变 patch、事务或并发 merge。
- 不自动合并多个原始 tool call。
- 不拆分一个合并调用的结果并重新映射到多个 call ID。
- 不新增 PageIndex batch endpoint。
- 不改变现有 ordered batch 和 partial-success contract。
- 不实现 sibling tool call 的动态依赖图或结果插值。
- 不让模型在同一 turn 看到前一个 sibling call 的结果后再改变后续参数。
- 不改变 reranker、embedding、candidate count、batch size 或 device 配置。
- 不使用显存余量作为本功能的通过条件。
- 不重复 RTX 2060 硬件实验；实现仍是严格串行，不改变后端资源重叠。
- 不修改最终答案、observation 或 citation 的公开 schema。
- 不把 Agent state 或最终答案职责移入 PageIndex backend。

## Further Notes

### 与硬件实验的关系

本规范建立在 2026-08-01 的工具并发实验之上。实验确认当前模型组合可以连续完成
20 次完整搜索，同时确认现有 endpoint 并发没有可用吞吐收益。因此第一版只放宽模型
输出协议，不放宽执行并发。

显存最低余量是观测数据，不是本规范的通过门槛。只要工具执行不发生 OOM、进程崩溃、
HTTP 失败或任务无法完成，当前模型设备策略保持不变。

### 为什么不自动合并 call

现有列表参数已经让模型可以直接请求 batch。Agent 自动把多个 call 合并后，还必须：

- 保留每个原始 call ID 的独立 output；
- 按输入区间拆分 ordered batch 结果；
- 处理每个子区间的 partial success；
- 拆分图片和 observation ID；
- 定义不同 decision summary 与 evidence assessment 的合并规则；
- 决定 action count 和 trace 如何映射。

这些成本超过本次修复 provider 多调用兼容性的目标。第一版先记录实际模型行为，再决定
是否值得增加 coalescing。

### 完成标准

本规范完成必须同时满足：

1. 合法多调用 turn 不再触发单工具 schema repair。
2. 所有工具按模型顺序严格串行执行。
3. 每个 call ID 获得且只获得一个 function output。
4. 单个调用失败不取消其他调用。
5. action、no-progress、repeat 和 forced-finalization 语义确定。
6. 多视觉调用的 replay 消息顺序符合模型 wire contract。
7. 现有四个列表型工具继续承担 batch，不新增自动 coalescing。
8. 单工具、citation、observation 和 final-answer 行为不回归。
9. PageIndex HTTP API、搜索锁和模型资源配置不变。
10. targeted tests、Agent MVP tests 和全量 tests 通过。

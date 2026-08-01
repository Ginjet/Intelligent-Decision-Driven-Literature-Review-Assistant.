# ReAct Agent 多工具串行执行实施计划

状态：已完成（2026-08-01）

执行记录（2026-08-01）：阶段 0-6 已完成；targeted Agent 回归 37 passed，
全量测试 150 passed，Ruff 检查通过。未引入本地并发执行、后端 API 变更或真实模型/GPU
依赖；pytest 使用 `.local/runtime/` 路径，现有缓存目录权限警告不影响测试结果。

独立验收记录（2026-08-01）：逐项核对 model wire capability、multi-call turn 校验、
严格串行执行、部分失败、action/no-progress、forced finalization 和视觉 replay 顺序；
扩展 targeted 回归 49 passed，全量测试 150 passed，Ruff 检查通过。完成状态保留。

## 1. 计划定位

本计划对应：

`docs/spec/26-8-1-react-agent-multi-tool-serial-execution-spec-zh.md`

本计划把 ReAct Agent 从“每个工具轮只能接受一个 tool call”调整为“每个工具轮可以
接受一个或多个 tool call，但始终按顺序串行执行”。

这是一项 Agent 协议兼容性改造，不是 PageIndex 后端并发改造。实施后：

- 模型一次返回多个合法工具调用时不再触发单工具 repair；
- orchestrator 按模型顺序逐个调用现有 ToolExecutor；
- 每个调用继续独立计数、trace、更新 state 并返回 function output；
- 现有列表参数继续作为 batch 入口；
- 不创建线程、async task、worker pool 或并发 state merge；
- PageIndex HTTP API、workspace 锁、embedding 和 reranker 配置保持不变。

## 2. 已确认决策

以下决策已经通过讨论和 RTX 2060 实验确认：

1. embedding 与 reranker 在当前配置下可以连续完成 20 次完整搜索。
2. 任务是否成功完成是硬件判定重点，显存余量不作为本功能的通过阈值。
3. 当前 PageIndex endpoint 并发没有证明 wall-time 或吞吐收益。
4. 两个 `search_documents` 不同时执行，GPU-heavy search 实际并发保持 1。
5. 当前阶段允许模型一次返回多个工具调用，但本地严格串行执行。
6. `get_node_descriptors`、`read_node_text`、`view_pages` 和 `view_assets`
   使用现有列表参数形成 batch。
7. 第一版不自动合并多个原始 tool call。
8. 每个原始 call ID 必须获得独立 function output。
9. AgentRunState 继续在单线程中按调用顺序修改，不增加 patch/merge 协议。
10. PageIndex 继续只负责 identity、navigation 和 evidence；Agent 继续拥有任务状态、
    sufficiency 和 final answer。

## 3. 当前实现基线

### 3.1 模型适配器已经能解析多个调用

`examples/react_agent/model_client.py` 中：

- `ModelTurn.tool_calls` 已经是有序 `tuple[ToolCall, ...]`；
- Chat Completions message parser 会遍历 response 中的全部 `tool_calls`；
- `_tool_calls()` 会把全部 function call 转为 ToolCall tuple；
- `_decide()` 在存在 calls 时会原样返回全部 calls；
- replay 编码可以把连续 function-call item 组合成一个 assistant tool-call message。

因此不需要修改 ToolCall 或 ModelTurn schema。

当前请求固定发送 `parallel_tool_calls=false`。这个 wire 参数只影响模型是否可以生成
多个调用，不控制 Agent 本地是否并行执行。

### 3.2 orchestrator 是主要限制点

`examples/react_agent/orchestrator.py` 中：

- `_validate_turn()` 只接受恰好一个 tool call 或一个 final answer；
- 多个调用会进入现有的一次 `repair_turn()`；
- `_run_react()` 固定读取 `turn.tool_calls[0]`；
- action、progress snapshot、fingerprint、tool result 和 limit check 都围绕一个 call。

主要实施 seam 是一个完整 ReAct tool turn，而不是 ToolExecutor 内部。

### 3.3 ToolExecutor 已经提供单调用所需语义

`examples/react_agent/tools.py` 已经负责：

- 按工具 schema 验证参数；
- 调用 PageIndex client；
- 把 HTTP、transport 和 contract error 归一化为 ToolObservation；
- 更新 RefRegistry、CandidatePool、ObservationRegistry 和 assessment；
- 为每个工具记录 started/completed/failed trace；
- 保持 ordered batch 与 partial-success 结果。

多调用实施应复用 `ToolExecutor.execute()`，不拆分 handler，也不增加 worker API。

### 3.4 当前 batch 能力

| Agent 工具 | 参数形状 | 第一版策略 |
| --- | --- | --- |
| `get_node_descriptors` | `node_refs[]` | 模型合并成一个 batch call |
| `read_node_text` | `node_refs[]` | 模型合并成一个 batch call |
| `view_pages` | `page_refs[]` | 模型合并成一个 batch call |
| `view_assets` | `asset_refs[]` | 模型合并成一个 batch call |
| `search_documents` | 单 query | 多个 call 严格串行 |
| `inspect_more_candidates` | 单 pool | 多个 call 严格串行 |
| `get_document_tree` | 单 document | 多个 call 严格串行 |
| `get_node_guide` | 单 node | 多个 call 严格串行 |
| `explore_page_window` | 单 anchor | 多个 call 严格串行 |
| `list_documents` | 单 cursor page | 多个 call 严格串行 |

### 3.5 replay 的关键约束

Chat Completions 中，一个 assistant message 如果声明多个 tool calls，必须先收到这些
call 对应的 tool result，随后才能出现新的普通 user/assistant message。

当前单调用 `append_tool_result()` 会立即追加 function output，并在存在图片时紧接着
追加一条 user image message。若直接在多调用循环中复用，会形成：

```text
assistant(tool A, tool B)
tool output A
user image A
tool output B
```

这个顺序不适用于多调用。目标顺序必须是：

```text
assistant(tool A, tool B)
tool output A
tool output B
user images A/B
```

因此多调用结果写入必须作为独立实施阶段处理。

## 4. 实施不变量

所有阶段必须同时保持：

1. 任意时刻最多执行一个 Agent tool。
2. 工具执行顺序等于 ModelTurn 中的 call 顺序。
3. 每个 call ID 非空、同 turn 唯一，并得到一个对应 output。
4. 一个调用失败不取消同组其他调用。
5. tool calls 与 final answer 不得同 turn 出现。
6. `agent_action_count` 表示实际 tool call 数，不表示 model turn 数。
7. action limit 不能被一个多调用 turn 越过。
8. no-progress 由逐调用结果更新，但只能在整组 replay 完整后触发终止。
9. function output 不包含图片 base64。
10. 全部 function outputs 必须先于视觉附件进入 replay。
11. 现有 observation、citation、revision 和 final-answer contract 不放宽。
12. PageIndex HTTP API、后端锁和模型资源配置不变化。

## 5. 阶段 0：建立回归基线

### 5.1 工作项

1. 运行当前 model-client、orchestrator、prompt 和 HTTP integration targeted tests。
2. 记录当前多调用测试确实进入一次 repair，而不是执行调用。
3. 记录单调用 action count、no-progress、forced-finalize 和 replay 行为。
4. 确认测试使用 scripted model/transport，不访问远程模型、Ollama 或网络。
5. 将 uv、pytest 和 Ruff 缓存放入 `.local/runtime/`。

### 5.2 基线命令

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"
uv run --frozen pytest -o cache_dir=.local/runtime/pytest-cache `
  tests/agent_mvp/test_model_client.py `
  tests/agent_mvp/test_orchestrator.py `
  tests/agent_mvp/test_prompts.py `
  tests/agent_mvp/test_http_integration.py
```

### 5.3 退出条件

- targeted baseline 结果已记录；
- 当前已知失败仅来自本计划有意改变的多调用 contract；
- 没有启动真实后端或加载 GPU 模型；
- 没有在根目录产生新日志、cache 或临时 fixture。

## 6. 阶段 1：模型协议与 prompt

### 6.1 Chat Completions 请求

修改 `examples/react_agent/model_client.py`：

1. 工具决策请求允许 provider 返回多个 tool calls。
2. 将 `parallel_tool_calls` 设为允许多调用的 capability。
3. 保留 query planner、answer repair 和 forced finalization 的无工具行为。
4. 保留 response 中 function-call 顺序。
5. 不增加运行时并发配置；wire capability 与本地执行策略分离。

`parallel_tool_calls=true` 在这里不得被解释为并行执行。它只允许模型在一个 response
中返回多个 call；实际执行仍由 orchestrator 串行完成。

### 6.2 ReAct prompt

修改 `examples/react_agent/prompts.py`：

- 允许工具轮返回一个或多个调用；
- 说明 Agent 会按返回顺序串行执行；
- 要求所有 sibling calls 只能使用当前 replay 已知的 Ref、pool 和 observation；
- 禁止一个 call 使用同轮 sibling call 尚未产生的结果；
- 要求四个 batch-capable 工具使用列表参数；
- 不鼓励把同名 batch 拆成多个 calls；
- search subquery 继续只在明确 evidence gap 时使用；
- 保留 navigation 不是 evidence、visual inspection、assessment、citation 和 final-answer
  全部现有规则。

### 6.3 模型适配器测试

修改 `tests/agent_mvp/test_model_client.py`，覆盖：

1. 带 tools 的请求允许 multiple tool calls；
2. 一个 response 中两个 function call 按顺序解析；
3. 每个 call 的 name、call ID 和 arguments 完整保留；
4. function calls 与 final text 同时出现仍被拒绝；
5. 单 function call 和 final answer 行为保持兼容；
6. provider 返回 malformed call 时继续产生 ModelSchemaError。

修改 `tests/agent_mvp/test_prompts.py`：

- 替换“exactly one tool call”断言；
- 断言 prompt 包含 serial execution、independent calls、batch list 和 sibling dependency
  约束；
- 保留 evidence/citation 相关断言。

### 6.4 退出条件

- 模型适配器可解析一个或多个 tool calls；
- wire 请求不再与允许多调用的 prompt 冲突；
- prompt 没有暗示本地并发执行；
- model-client 和 prompt tests 通过。

## 7. 阶段 2：ModelTurn 整组校验

### 7.1 校验接口

修改 orchestrator 的 turn validation，使其接收当前剩余 action 数。行为定义为：

```text
remaining_actions = max_agent_actions - agent_action_count

valid tool turn:
  len(tool_calls) >= 1
  final_answer is None
  call IDs are unique
  len(tool_calls) <= remaining_actions

valid answer turn:
  len(tool_calls) == 0
  final_answer is not None
```

继续拒绝：

- `tool_calls` 不是 tuple；
- 空 turn；
- tools 与 answer 混合；
- 重复 call ID；
- 调用数超过剩余 action 配额。

### 7.2 repair 行为

- 整组结构校验发生在 model output 写入正式 replay 之前。
- 首次校验失败继续使用现有一次 `repair_turn()`。
- repair prompt 应包含具体错误，例如 duplicate call ID 或 remaining action 数。
- repaired turn 使用同一剩余配额重新校验。
- repair 仍失败时保持当前 model-schema-error 终止语义。
- 未通过整组校验时不得执行其中任何调用。

### 7.3 为什么不在此阶段自动检查依赖

第一版不构建 tool dependency graph，也不解析一个 call 是否会产生另一个 call 使用的
Ref。prompt 负责要求 sibling calls 只使用当前 replay 已知输入；实际工具仍使用
RefRegistry 和 CandidatePool 进行运行时验证。

orchestrator 不会：

- 把前一个结果插值到后一个 call 的 arguments；
- 猜测缺失 Ref；
- 重写模型返回的 call order；
- 因为调用同名而自动合并 arguments。

未知或失效 Ref 由对应 call 返回独立 tool contract error。

### 7.4 校验测试

在 `tests/agent_mvp/test_orchestrator.py` 覆盖：

- 两个不同 call ID 的 tool turn 被接受；
- 重复 call ID 在执行前触发一次 repair；
- 两个 calls 加 final answer 被拒绝；
- calls 数等于 remaining actions 时通过；
- calls 数超过 remaining actions 时触发一次 repair；
- repaired multi-call turn 可以继续执行；
- repair 仍非法时保留原始和 repair error details。

### 7.5 退出条件

- 合法多调用 turn 不再被单工具规则拒绝；
- 所有 group-level 错误在执行前完成处理；
- action 配额无法被一次 model turn 绕过；
- 现有一次 repair contract 保持不变。

## 8. 阶段 3：严格串行执行

### 8.1 提取 turn 执行流程

将当前 `_run_react()` 中的单调用逻辑整理为一个清晰的多调用循环或私有 helper。
不新增公共 scheduler 类型。

对 `turn.tool_calls` 中每个 call 依次执行：

1. `agent_action_count += 1`；
2. 使用新的 action count 作为 step；
3. 读取执行前 progress snapshot；
4. 计算 action fingerprint 和 repeated-action 状态；
5. 调用现有 `ToolExecutor.execute()`；
6. 将抛出的 TypeError/ValueError 转为该 call 的 contract-error observation；
7. 读取执行后 progress snapshot；
8. 按现有规则更新 no-progress count；
9. 保存 `(call, observation)`，暂不立即进入下一次模型决策。

整个循环不得创建 Future、Thread、Task、Executor 或并发 HTTP 请求。

### 8.2 action 语义

- 每个实际执行的 tool call 计为一个 action。
- 多调用 model turn 不计额外 action。
- 组内每个调用获得连续且唯一的 step。
- HTTP trace 继续使用对应 step。
- 因整组校验失败而未执行的 calls 不计 action。

### 8.3 no-progress 语义

- 每个调用继续独立比较执行前后 progress snapshot。
- repeated action 即使 state 变化也不计 progress，与当前行为一致。
- progress 调用将 no-progress count 归零。
- no-progress 调用将计数加一。
- 不在组内中途 forced finalize，因为此前模型已经声明的所有 call ID 都必须获得 output。
- 整组执行和 replay 写入完成后再检查 no-progress limit。

这意味着组内前两个调用无进度、第三个调用产生进度时，最终 no-progress count 为 0；
该行为与逐调用串行执行一致。

### 8.4 错误隔离

- ToolExecutor 已归一化的 tool error 直接作为该 call observation。
- ToolExecutor 入口抛出的 TypeError/ValueError 使用现有 fallback 形状转换。
- 一个 call 失败后继续执行下一 call。
- 前序成功 state 不回滚。
- stale revision 失效立即生效，后续调用使用更新后的 registry。
- 不为 transport error 自动重试整个 group。

### 8.5 执行测试

在 `tests/agent_mvp/test_orchestrator.py` 使用现有 ScriptedModel/ScriptedTools 覆盖：

1. 两个 calls 按 tuple 顺序执行；
2. `agent_action_count == 2` 且 steps 为 1、2；
3. 两个 search calls 没有执行重叠；
4. 第一 call contract error、第二 call 成功；
5. 第一 call 成功、第二 call 无进度；
6. 前序无进度、末项有进度时计数归零；
7. 全组无进度时结果写入后 forced finalize；
8. repeated fingerprint 按 call 计算；
9. stale ref 的顺序影响可复现；
10. 单调用测试不需要改变外部期望。

测试应断言调用顺序、结果、state、计数和 trace，不断言私有 helper 名称。

### 8.6 退出条件

- 所有 multi-call 工具严格串行；
- 部分失败不会取消剩余 calls；
- state、step、action 和 no-progress 结果确定；
- 不存在并发 AgentRunState 写入；
- orchestrator targeted tests 通过。

## 9. 阶段 4：批量写入 replay 与视觉附件

### 9.1 新的 adapter 能力

为模型适配器增加“追加一组工具结果”的能力。输入保持原 call 顺序，每项至少包含：

- call ID；
- JSON-compatible payload；
- 零个或多个 ImageInput。

建议行为：

1. 依次校验并追加全部 `function_call_output`；
2. function output payload 继续拒绝任何 `data_base64`；
3. 收集全部图片并保留 call 顺序、call 内图片顺序；
4. 所有 function outputs 追加完成后，再追加视觉 user message；
5. 视觉说明列出 observation ID；必要时保留 call ID 到 observation ID 的映射；
6. 单调用 `append_tool_result()` 可作为一项 batch 的兼容包装继续保留。

orchestrator 优先调用 group append 能力。deterministic scripted model 应实现同样的最小
replay contract，避免测试依赖生产 adapter 的内部 helper。

### 9.2 output 顺序

给定 calls A、B、C，正式 replay 顺序必须是：

```text
function_call A
function_call B
function_call C
function_call_output A
function_call_output B
function_call_output C
optional visual user message(s)
```

不得出现：

- output 顺序与 call 顺序不一致；
- 某个 call 没有 output；
- 一个匿名 output 同时代表多个 call；
- output A 后插入 user image，再出现 output B；
- 图片 base64 写入 function output 或 trace。

### 9.3 视觉映射

- 图片按 call 顺序和每个 ToolObservation 内的原顺序追加。
- 每个图片继续携带其 observation ID。
- 用户可见说明只描述观察附件与 ID，不泄漏隐藏 reasoning。
- 最终答案验证继续只接受 ObservationRegistry 中实际存在的 ID。
- 多个 calls 返回相同 observation 时继续使用 ObservationRegistry 的去重结果。

### 9.4 replay 测试

在 `tests/agent_mvp/test_model_client.py` 覆盖：

- 两个非视觉 outputs 位于同一 assistant multi-call 后并保持顺序；
- 第一个 call 有图、第二个无图时两个 outputs 都先于图片 message；
- 两个 calls 都有图片时 call 顺序和 observation ID 顺序稳定；
- output payload 中出现 base64 时被拒绝；
- duplicate observation 不产生错误 ID；
- 单调用 image replay 保持现有外部形状或语义等价形状。

在 orchestrator 测试中覆盖：

- 一个 multi-call turn 的所有 call IDs 都出现在下一次 model input；
- 每个 call ID 恰好一个 output；
- tool error 也作为对应 call 的 output；
- forced finalization 发生前 group replay 已完整。

### 9.5 退出条件

- 多调用 replay 满足 Chat Completions tool-result 顺序；
- visual attachments 不会分隔同组 tool outputs；
- call ID、observation ID 和图片顺序可确定回放；
- model-client replay tests 通过。

## 10. 阶段 5：batch-first 行为验证

### 10.1 第一版不做 automatic coalescing

不要添加以下能力：

- 按 tool name 对 calls 分组；
- 拼接多个 calls 的 refs；
- 合并 decision summary 或 evidence assessment；
- 把一个 batch response 拆回多个 call outputs；
- 为 deduped refs 重新分配 observation ID；
- 改写 action count 或 trace 映射。

多调用中的同名 calls 继续串行执行。该选择保证原始 call ID 和结果一一对应。

### 10.2 prompt batch 检查

使用 deterministic prompt tests 和可选本地 scripted examples 验证模型说明明确要求：

- `get_node_descriptors(node_refs=[...])`；
- `read_node_text(node_refs=[...])`；
- `view_pages(page_refs=[...])`；
- `view_assets(asset_refs=[...])`。

不依赖真实模型是否百分之百遵守。模型拆分时 Agent 仍能串行完成任务。

### 10.3 ToolExecutor 回归

运行现有工具 catalog 和 evidence tests，确认：

- ordered batch 输入顺序不变；
- per-item error 不被隐藏；
- stale revision 失效规则不变；
- observation 去重不变；
- visual metadata 与 image attachment 不变。

### 10.4 退出条件

- 现有 batch-capable 工具 contract 没有改变；
- 模型拆分同名 calls 时任务仍能通过串行执行完成；
- 没有新增 call coalescing 代码或 schema。

## 11. 阶段 6：HTTP 集成与完整回归

### 11.1 HTTP 集成测试

扩展 `tests/agent_mvp/test_http_integration.py`，使用 scripted model 和现有本地 HTTP
test seam 覆盖至少一个完整 run：

1. 模型在一个 turn 返回两个基于已有 Ref 的工具调用；
2. 两个调用经过真实 ToolExecutor 和 PageIndex client boundary；
3. 调用严格串行并各自返回 output；
4. state 中注册的 observations 与 replay 一致；
5. final answer 只引用实际 observation ID；
6. run 不触发 multi-call schema repair。

若视觉集成 fixture 成本过高，视觉消息顺序留在 model-client 单元测试；HTTP 集成只验证
非视觉多调用和 citation contract。

### 11.2 targeted 回归

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"
uv run --frozen pytest -o cache_dir=.local/runtime/pytest-cache `
  tests/agent_mvp/test_model_client.py `
  tests/agent_mvp/test_orchestrator.py `
  tests/agent_mvp/test_prompts.py `
  tests/agent_mvp/test_tools_catalog.py `
  tests/agent_mvp/test_tools_evidence.py `
  tests/agent_mvp/test_http_integration.py
```

### 11.3 全量回归

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"
uv run --frozen pytest -o cache_dir=.local/runtime/pytest-cache tests/
```

若仓库配置 Ruff，再运行：

```powershell
$env:RUFF_CACHE_DIR = ".local/runtime/ruff-cache"
uv run --frozen ruff check examples/react_agent tests/agent_mvp
```

### 11.4 不需要硬件回归

本计划不并行执行工具，不改变 PageIndex endpoint、搜索锁、embedding、reranker、batch
size、candidate count 或 device。确定性测试通过后不需要重新运行 RTX 2060 模型驻留
实验。

只有实施中实际引入执行重叠或模型配置变化时，才必须停止并另立硬件实验。

### 11.5 退出条件

- targeted Agent tests 全部通过；
- 全量 tests 通过；
- lint 检查通过或明确记录已有问题；
- 没有网络、Ollama 或 GPU 测试依赖；
- 没有修改 PageIndex API contract。

## 12. 文件级实施清单

### 12.1 必须修改

- `examples/react_agent/prompts.py`
  - 允许独立多调用；
  - 声明严格串行和 batch-first 规则。
- `examples/react_agent/model_client.py`
  - 允许 wire-level multiple tool calls；
  - 增加 group tool-result replay；
  - 保留单调用兼容接口。
- `examples/react_agent/orchestrator.py`
  - 接受合法多调用 turn；
  - 校验 call ID 和剩余 action；
  - 严格串行执行全部 calls；
  - 统一写入 group results 后检查终止条件。
- `tests/agent_mvp/test_prompts.py`
  - 更新 prompt contract。
- `tests/agent_mvp/test_model_client.py`
  - 覆盖 multi-call wire 与 replay。
- `tests/agent_mvp/test_orchestrator.py`
  - 把旧的 invalid-multi-call 回归替换为执行语义，并补充错误、计数和限制测试。
- `tests/agent_mvp/test_http_integration.py`
  - 增加完整 multi-call run。

### 12.2 预计无需修改

- `examples/react_agent/contracts.py`
- `examples/react_agent/state.py`
- `examples/react_agent/tools.py`
- `examples/react_agent/pageindex_client.py`
- `index_tree/api/`
- `index_tree/services/`
- `index_tree/infrastructure/`
- `docs/backend-api.md`
- `pageindex.toml`

若实施中发现必须修改这些文件，应先证明现有 seam 无法满足规范，再更新 spec/plan，
不得静默扩大范围。

## 13. 风险与防护

### 13.1 provider 参数名暗示并发

风险：`parallel_tool_calls=true` 容易被误解为本地并行执行。

防护：在代码注释和测试中明确该参数只允许模型生成多个 calls；orchestrator 不含并发
primitive，并用顺序测试证明执行不重叠。

### 13.2 多调用越过 action limit

风险：模型在剩余配额不足时一次返回大量 calls。

防护：执行前校验整组数量不超过 remaining actions；失败进入现有一次 repair，任何 call
都不执行。

### 13.3 组内中途 forced finalize 破坏 replay

风险：no-progress threshold 在第一个 call 后达到，但 assistant message 还声明其他 calls。

防护：执行完整组、补齐每个 output 后才检查终止条件。

### 13.4 图片消息分隔 tool outputs

风险：复用单调用 append 接口导致 user image 出现在未完成的 tool outputs 之间。

防护：模型适配器提供 group append；全部 outputs 先写，图片后写；添加精确 replay-order
测试。

### 13.5 单个错误阻断整个组

风险：一个参数错误抛出到多调用循环外层。

防护：每个 call 单独捕获并生成 error observation；仅 group-level schema error 可以阻止
整组执行。

### 13.6 自动 batch 扩大范围

风险：实施 Agent 为追求 batch 自动合并 calls，引入 result splitting 和 ID mapping。

防护：第一版明确禁止 automatic coalescing；batch 只来自工具现有列表参数。

### 13.7 assessment 顺序覆盖

风险：同组多个 calls 提供不同 evidence assessment，最后一个覆盖前一个。

防护：保持当前逐调用顺序语义并在 prompt 中要求 sibling evidence calls 基于同一已知
状态；不引入 assessment merge。增加顺序测试或在 trace 中验证最后写入值。

### 13.8 stale revision 影响后续调用

风险：前序调用使 Ref 失效，后续调用失败。

防护：这是严格串行的预期行为；每个调用返回独立错误，不回滚前序 state，也不猜测新
revision。

## 14. 工作区规则

- spec、plan、源码和确定性回归测试是 durable assets，保留在现有正式目录。
- pytest、uv 和 Ruff cache 放入 `.local/runtime/`。
- 一次性 replay dump 或 provider probe 放入 `.local/scratch/`，任务结束时删除。
- 若需要保存可复现实验报告，放入 `.local/artifacts/`。
- 不修改或清理 `.env`、`.venv/`、`.codegraph/`、`workspace/` 和未知用户文件。
- 不创建 `.scratch/`、根级 results、tmp 或其他新临时目录。
- 完成前检查所有 untracked 路径并报告与本任务无关的既有修改。

## 15. 建议实施顺序

严格按以下顺序推进：

1. 运行并记录阶段 0 baseline。
2. 更新 prompt 和 wire capability，完成 model-client/prompt tests。
3. 放宽 ModelTurn 校验并完成 group validation tests。
4. 实现严格串行 tool-call loop，完成 action/no-progress/error tests。
5. 实现 group replay append，完成视觉顺序 tests。
6. 验证 batch-capable 工具没有被改造或自动合并。
7. 增加一个最高 seam 的 HTTP integration multi-call run。
8. 运行 targeted tests、全量 tests 和 lint。
9. 检查 Git 状态、根目录和 `.local/` 临时产物。
10. 仅在所有退出条件满足后把 spec/plan 状态更新为已完成。

## 16. 总体完成条件

只有以下条件全部满足，实施才算完成：

1. 模型一次返回一个或多个合法 tool calls 都能被解析。
2. 合法 multi-call turn 不触发单工具 repair。
3. tool calls 始终按返回顺序严格串行执行。
4. 每个 call ID 唯一且恰好获得一个 output。
5. 一个 call 失败不会取消其他 calls。
6. 每个 call 独立增加 action count 并获得 step。
7. multi-call 无法绕过 action limit。
8. no-progress 和 forced finalization 只在完整 group replay 后决定。
9. 全部 tool outputs 位于任何视觉 user message 之前。
10. 图片、observation ID 和 call 顺序可确定回放。
11. 现有列表参数继续提供 batch，未加入 automatic coalescing。
12. AgentRunState 仍只有串行写入，没有 worker、锁或 patch merge。
13. 单工具、partial success、stale revision、citation 和 final answer 行为不回归。
14. PageIndex API、workspace/search 锁和模型资源配置不变。
15. targeted tests、全量 tests 和 lint 均通过或已有问题被明确记录。
16. 没有真实模型、网络、Ollama 或 GPU 测试依赖。
17. 没有遗留一次性 probe、临时日志或根级生成目录。

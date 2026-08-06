# OpenAI/DeepSeek 统一 Responses 模型适配规范

状态：修订草案，Provider 边界已确认，待分阶段实施

日期：2026-08-05

适用范围：正式本地研究 Agent 的模型适配、单 turn provider session 和验证流程

上位规范：

- `docs/spec/26-8-2-pageindex-local-conversational-agent-mvp-architecture-spec-zh.md`
- `docs/spec/26-8-4-agentic-rag-research-tools-spec-zh.md`

配套规范：

- `docs/spec/26-8-5-research-agent-function-loop-evidence-spec-zh.md`

相关稳定边界：`docs/backend-api.md`

## 1. 文档定位

本文定义正式研究 Agent 同时支持 OpenAI GPT 和 DeepSeek 时的统一模型协议与验证契约。
目标不是让两家供应商接收逐字节相同的请求，也不是屏蔽真实能力差异，而是：

1. 让 Research Graph、工具、证据、预算和答案合同只依赖一个模型语义边界；
2. 让两家供应商使用同一条 Responses 主流程；
3. 把必须不同的参数限制在 provider capability policy 内；
4. 在不牺牲证据安全的前提下，保留各模型能够带来实际质量或效率收益的能力；
5. 用可重复的自动化和真实运行证据区分协议兼容、模型质量和代理兼容。

本文对上位架构规范中“Model Adapter 与 Responses/Chat 取舍”作窄范围更新：`pageindex_agent`
正式 Demo 不再把 Chat Completions 作为必须维护和验收的第二条主路径。该决定不迁移或删除
`index_tree` Backend 用于文档解析、建树或 enrichment 的 Chat Completions 调用；Backend LLM
属于独立工作负载，需另行评审。PageIndex HTTP contract 和持久化边界保持不变；模型函数循环、
研究清单、检索结果集、证据账本、视觉证据固化和最终化合同由配套 Research Loop Spec 定义。

如本文与上位规范的 Responses/Chat 决策冲突，以本文为准。研究业务合同与本文冲突时，以配套
Research Loop Spec 为准；provider wire、replay、缓存、usage 和生命周期仍以本文为准。

## 2. Problem Statement

OpenAI 和 DeepSeek 都提供 Responses API，但二者只在核心请求形状上兼容：

- OpenAI Responses 支持服务端状态、`previous_response_id`、持久 reasoning、显式缓存、
  图片和多种内置工具；
- DeepSeek Responses 当前是无状态兼容接口，不支持图片、`previous_response_id`、
  `store`、显式缓存参数或多数 OpenAI 内置工具；
- 两者的 reasoning effort 取值和默认值不同；
- DeepSeek 会静默忽略部分不支持参数，单次请求成功不能证明能力真正生效；
- OpenAI Chat 与 DeepSeek Chat 的 Structured Outputs 和 strict tool 细节并不等价。

当前适配器虽然能向两家发送基本 Responses 请求，但仍存在以下验证风险：

- 每次研究决策重新构造 user JSON，没有完整回放 reasoning、function call 和 function output；
- Research 执行工具后没有以 provider-neutral 的 `call_id + ToolResult` 合同把精确结果交回
  ModelTurnSession；
- 未显式限制输出 token，也未把 provider 的 completed、incomplete 和 failed 状态纳入合同；
- 没有请求级和 turn 级输入 token 边界，append-only replay 可能重复累积完整 state；
- reasoning effort 留空后，两家会使用不同默认值；
- usage 只保留总量，无法观察 reasoning、缓存命中和缓存写入成本；
- 动态 budget 位于 prompt 前部，不利于前缀缓存；
- 名为 OpenAI 的 profile 可以指向第三方兼容代理，导致官方 OpenAI 验收结论失真；
- 通用 Chat serializer 无法同时保证 OpenAI 和 DeepSeek Chat 请求正确。
- 现有 `sessions.sqlite3` 已保存 Backend 原始调试时间线，但 Agent 模型请求、reasoning、模型步骤、
  function replay 和统一语义事件尚未进入同一调试链路。

因此，本 Spec 要验证的核心假设是：能否以 Responses 为唯一主 wire API，通过一个共同合同和
少量显式 capability 差异，同时获得可靠的工具循环、结构化答案、可观测成本以及尽可能一致的
研究质量。

## 3. Goal and Non-goals

### 3.1 目标

- `gpt-5.6-luna` 和 `deepseek-v4-flash` 使用同一条 Research 和 Responses 主流程；
- provider SDK 对象、response item 和参数差异不进入 Research、Application、UI 或业务 `agent.db`；
- 工具循环通过 provider-neutral 结果交接正确关联 `function_call` 与 `function_call_output`；
- reasoning items 在同一 turn 内按 provider 规则回放，不能因统一适配而丢失；
- 函数工具、严格参数 schema、多调用顺序、视觉门控和最终引用规则保持确定；
- 所有请求具有显式输出边界、推理档位、timeout 和有限重试；
- 请求级和 turn 级输入 token 有软/硬边界，不用固定总工具次数代替真实资源预算；
- status、request ID、token、reasoning 和缓存 usage 进入安全的运行观测；
- Agent 原始模型调用、模型步骤、replay 和 ToolResult 进入既有 `sessions.sqlite3` 调试时间线；
- 官方 OpenAI、官方 DeepSeek 和第三方 OpenAI-compatible 代理使用不同验收结论；
- 两家 provider 的真实 smoke 使用同一问题集和结果判定标准。

### 3.2 非目标

- 不保证不同模型生成相同文本、工具轨迹、token 数或延迟；
- 不为所有 OpenAI-compatible 供应商建立通用插件框架；
- 不启用 OpenAI file search、web search、code interpreter、MCP、computer use 或
  programmatic tool calling；
- 不把 OpenAI built-in tools 替代为 PageIndex evidence；
- 不为 DeepSeek 增加虚假的图片能力；
- 不在同一 turn 内切换 provider，也不在 Responses 失败后透明降级到 Chat；
- 不把 provider reasoning、完整 response items、图片或工具 replay 写入业务 `agent.db`、公开 UI、
  公开 DTO 或版本库；开发阶段允许按第 8 节写入现有本地 `sessions.sqlite3` 调试库；
- 不改变 PageIndex API、citation contract 或 SQLite 公开事实；Research 工具产品契约的变更只由
  配套 Research Loop Spec 定义；
- 不迁移或删除 `index_tree` Backend 的 Chat Completions LLM 路径；
- 不新建第二套 Agent trace 文件格式或调试数据库；
- 不建设动态模型路由、负载均衡、多模型投票、生产计费平台或分布式 tracing；
- 不把第三方代理 smoke 当作官方 OpenAI smoke。

## 4. 必须保留的系统边界

### 4.1 PageIndex 与 Agent

PageIndex 继续只负责文档 identity、revision、navigation 和 evidence。模型 provider 的状态、
推理、工具回放、缓存和重试全部属于调用 Agent。

模型能力差异不得改变以下规则：

- search、descriptor、tree、caption 和 visual summary 仍然只是导航；
- 文档事实只能引用当前 turn 已登记的 observation；
- scope、revision、handle 生命周期、预算和 citation 校验由代码强制；
- provider 不能直接访问 PageIndex workspace 或私有 Python 实现；
- provider 内置检索不能产生 PageIndex citation。

### 4.2 模块依赖

Research 只依赖 provider-neutral 的模型语义操作，不感知 Responses SDK 类型、base URL、
reasoning item 或缓存字段。Infrastructure 负责把统一请求投影为 provider 请求，并把 provider
响应归一化为统一结果。

Research 执行一批需要继续模型循环的 function calls 后，必须按原始顺序向 turn-local model session
交付有序结果。每项至少包含 `call_id`、tool name、执行状态和通过 ToolResult 合同校验的完整输出。
Infrastructure 只负责把这些语义结果编码成 provider `function_call_output` item，不得从压缩后的
research state 反推或猜测工具结果。被重复检查、依赖检查、资源或能力门控拒绝的调用也必须得到
一个确定性的 ToolResult，并保持原 `call_id`；只有真实工具执行本身可以被跳过。

合法 `submit_answer` 或 `request_clarification` 是终止动作：本地校验成功后直接结束 turn，不再构造
function output，也不再向 provider 发起下一次请求。终止动作校验失败时仍必须按原 `call_id` 返回
结构化 ToolResult，允许同一 provider 在现有收敛边界内修正。

每个 turn 继续创建私有的 turn-local model session。该 session 可以在内存中持有本轮 replay 所需的
provider items，但必须满足：

- provider item 不进入 Graph State、Application DTO、业务 `agent.db`、进度事件或普通日志；
- 不跨 provider 使用；
- 不跨进程恢复；
- turn 结束或失败时释放；
- 普通日志只允许记录安全 usage、状态、request ID 和错误投影；
- 既有 `sessions.sqlite3` 开发调试库可以按第 8 节保存原始 Agent/provider 事件，但只能作为被动
  调试记录，不能成为业务状态、恢复输入或模型上下文来源。

同一 turn 同时维护两种用途不同的记录：turn-local provider replay 原样保留该 provider 要求的
reasoning/function items，用于下一次 wire 请求；provider-neutral 语义事件日志记录 function call、
ToolResult、证据和控制状态，用于 Research 状态、校验和调试。两者不能互相替代，也不能在 turn
中途转换为另一 provider 的 replay。

### 4.3 单一 active profile

应用启动时选择 active profile，并在创建 turn 时冻结 provider 和模型。一个 turn 内所有初始请求、
工具后续请求、结构化修复和 finalization 必须使用同一 provider、模型和 wire API。

provider 失败不能自动重发给另一 provider，因为这会改变推理状态、能力、成本和数据处理边界，
也可能重复执行外部工具。同 provider 的有界 transport 重试耗尽后，当前 turn 以 provider failure
结束；用户或上层应用只能在明确切换 profile 后创建新 turn。不得迁移失败 turn 的 provider replay、
reasoning 或运行时证据来伪装成同一 turn 的续跑；若未来需要研究检查点恢复，必须另行设计。

### 4.4 业务持久化与开发调试

现有两个 SQLite 继续承担不同职责：

- `.local/runtime/agent/agent.db` 保存会话、turn、消息、公开进度、结果和 citation；
- `.local/runtime/sessions.sqlite3` 保存 Backend 与 Agent 的原始开发调试时间线。

本 Spec 只扩展既有 session observability 的事件覆盖，不创建新的 trace 子系统。两库之间不得复制
业务职责：调试库不驱动 Graph、不恢复 turn、不改变证据资格；业务库不保存 provider reasoning、
完整 request/response、图片或 function replay。

## 5. 统一 Responses 业务合同

### 5.1 共同请求能力

正式主路径只依赖两家当前共同支持的 Responses 能力：

- `model`；
- `instructions`；
- 文本 `input` message/items；
- `function` tools；
- `tool_choice=required`、`auto` 或禁止工具的 provider 投影；
- function tool 参数的 strict JSON Schema；
- `reasoning.effort` 的 provider 映射；
- `max_output_tokens`；
- 非流式完整响应；
- 有序的一个或多个 function calls。

共同语义默认不使用服务端 response 状态，但 wire payload 按 provider allowlist 投影：

- OpenAI 必须发送 `store=false`，真正禁用 response 存储；
- DeepSeek 不发送其不支持的 `store`，并且不得依赖服务端保存状态；
- 不能以 DeepSeek 会静默忽略 `store=false` 为理由发送未声明参数并把成功请求当作能力验证。

共同合同不使用 `previous_response_id`、Conversation API、background mode、服务端 truncation、
OpenAI built-in tools 或 provider 特有缓存参数。provider 特有增强只能由 capability policy 添加，
Research 不得直接判断供应商名称。

### 5.2 Turn-local item replay

Responses 工具循环采用本地、append-only 的 item replay，而不是把每次调用视为完全独立的新
问题，也不依赖服务端 response ID。

一次决策后若模型返回工具调用，session 必须保留当前应用 turn 内相关的完整输出：

1. provider 返回的 reasoning items；
2. provider 返回的 function call items；
3. Agent 交付的每个非终止调用或被拒绝调用的 `call_id + ToolResult` 对应的 function call output
   items；
4. 必要时追加的有界 research state 增量、no-progress 状态或 token budget 投影；
5. 视觉 profile 下，在全部 function outputs 之后追加、且只供下一模型步骤形成结构化 finding 的
   一次性图片输入。

provider 返回的 `response.output` 必须作为一个有序块原样保留；需要继续模型循环时，function
outputs 再按原 call 顺序追加。每个 function output 使用对应的 `call_id`。模型一次返回多个独立
调用时，Agent 仍按既有规范串行执行；同一响应中依赖 sibling 输出的调用继续被拒绝，并为该 call
生成确定性的 `dependency_requires_next_decision` output。合法终止调用只保留在调试时间线和最终
结果中，不会创建一个无人消费的 function output。

存在下一次模型决策时：

- 全部 function outputs 必须先加入 replay；
- 任何新的普通 message 或图片必须位于全部 function outputs 之后；
- 工具结果只包含通过既有 ToolResult 合同验证的安全内容，不包含图片 base64；
- 更新后的上下文只追加状态增量，不能重复追加完整 research state snapshot，也不能重写稳定前缀；
- 不相关或不受 provider 支持的 item 由 capability policy 过滤，但不能丢失该 provider 明确要求的
  reasoning/function linkage。

一次性图片是常规 append-only 输入投影的显式例外：图片只在模型需要查看它并调用
`record_visual_findings` 的请求中发送。finding 成功固化后，后续常规模型请求不再发送原始图片、
base64 或图片 URL，而是追加派生 finding、source_ref 和对应 function linkage；provider 返回的合法
reasoning/function items 仍按其 replay 合同保留。该行为是经过证据固化的输入替换，不得扩展为删除
文本证据、function output 或其他受保护 replay。

OpenAI 在 `store=false` 下需要回放其返回的全部 replay-safe output items，包括适用时的加密
reasoning item。`gpt-5.6-luna` 在该 turn-local session 中显式使用
`reasoning.context=all_turns`，并检查 response 中的 effective context；这里的 all turns 只指当前
应用 turn 内的本地 replay，session 结束后不再作为模型上下文跨应用 turn 保存或复用；第 8 节的
被动调试记录不受此限制。DeepSeek 不发送其不支持的 `reasoning.context`，只回放其支持的明文
reasoning content，不伪造 summary 或
`encrypted_content`。

### 5.3 Function-call action protocol

正式研究循环以原生 function calls 表达全部明确动作。研究工具、控制工具、`submit_answer` 和
`request_clarification` 都使用 strict function 参数 schema，并同时经过：

1. provider 的 function schema 约束；
2. provider-neutral DTO 校验；
3. 同响应调用独立性、控制/终止动作互斥校验；
4. scope、evidence、history 和 citation 业务校验。

provider 声称 strict 成功不能替代本地校验。拒绝、截断、空输出、schema 不匹配、未知工具或普通
assistant 文本不得进入工具执行或持久化结果。提供方支持时使用 `tool_choice=required`；无法可靠
强制时，由 adapter 进行协议错误投影和有界修复，但 Research 不再解析结构化 `Decision` 作为第二条
业务主路径。具体工具集合和终止合同由配套 Research Loop Spec 定义。

### 5.4 Prompt 稳定前缀

每个研究 turn 的模型输入应把稳定内容放在动态内容之前：

1. 稳定 instructions 和安全规则；
2. 工具目录与输出 schema；
3. 冻结 scope/revision、capabilities，以及自会话开始以来顺序不变的完整公开 user/assistant 历史，
   当前问题位于其末尾；
4. 当前应用 turn 内 append-only 的 response/tool replay；
5. 仅在状态真正变化时追加的控制状态、no-progress、token budget、stop reason，以及一次性临时图片。

完整公开历史不包含前一应用 turn 的 provider reasoning、内部工具 replay、候选池或调试事件。当前
阶段不使用“最近 N 条”窗口，不滚动裁剪、不摘要也不压缩历史。若新 turn 的完整公开历史已经无法在
当前模型实际上下文窗口内为问题和输出保留必要空间，则拒绝创建该 turn，并返回
`context_capacity_exhausted`；不能依赖 provider truncation。未来压缩只能在 turn 边界生成不可变摘要
检查点并开启新的上下文纪元，不得每轮重算摘要；该能力不属于当前实施范围。

序列化只能为确定性服务，不能因为全局 key 排序把每轮变化的 budget 移到稳定问题和 scope 之前。
同一语义状态必须得到稳定的序列化顺序。每轮不得再次序列化并追加全部历史 observations、handles、
检索结果集或 budget snapshot；必要状态使用配套 Research Loop Spec 定义的增量事件和受控投影。
固定工具和 schema 的顺序、文案、字段顺序与空值处理必须稳定；时间戳、request/turn ID、缓存统计和
每轮变化的 budget 不得进入稳定前缀。

## 6. Provider Capability Policy

### 6.1 能力矩阵

2026-08-05 的目标能力如下：

| 能力 | OpenAI `gpt-5.6-luna` | DeepSeek `deepseek-v4-flash` | 共同主路径 |
| --- | --- | --- | --- |
| Responses | 支持 | 支持 | 必须 |
| strict JSON Schema | 支持 | 支持 | 必须 |
| function tools | 支持 | 支持 | 必须 |
| 多 function calls | 支持 | 始终允许 | 必须接收，串行执行 |
| 图片输入 | 支持 | 不支持 | capability gate |
| 服务端 state/response ID | 支持 | 不支持 | 不使用 |
| `store` | 发送 `false` | 不支持，省略 | 无服务端状态，本地 replay |
| reasoning replay | 支持 reasoning items | 支持有限明文 reasoning | provider 内部处理 |
| `reasoning.context` | 显式 `all_turns` | 不支持，省略 | turn-local replay |
| 显式 prompt cache | 支持 | 不支持，自动缓存 | provider 增强 |
| 安全/用户隔离标识 | `safety_identifier` | `user` | provider 增强 |
| 内置工具 | 多种 | 仅部分 | 当前禁用 |
| streaming | 支持 | 支持 | 非本 Spec 必需 |

capability 必须由已知 profile 明确声明并在启动时交叉校验，不能只依赖 provider 静默忽略参数。
配置与已知模型能力冲突时启动失败，而不是运行到视觉读取或工具调用时才发现。

### 6.2 官方 provider 与兼容代理

`provider=openai` 只表示 OpenAI 官方 API 语义，其验收请求必须发往
`https://api.openai.com/v1`。
非官方 base URL 即使使用 OpenAI SDK 和官方模型名称，也必须标记为 `openai-compatible` 或等价的
明确代理身份。

兼容代理必须独立验证：

- endpoint 和鉴权；
- Responses request shape；
- strict JSON Schema；
- function calls 和 item replay；
- 图片输入；
- reasoning effort；
- status、usage 和 request ID；
- 不支持参数是报错还是静默忽略。

代理 smoke 只能证明该代理在当时的兼容性，不能证明 OpenAI 官方 API，也不能永久固化为模型能力。

`provider=deepseek` 必须使用 `https://api.deepseek.com` 才能计入官方 DeepSeek 验收。未来
其他 DeepSeek-compatible 代理遵循同样分类。

### 6.3 Reasoning 语义档位

Research 不直接传递 provider 原始 effort 字符串，而是表达操作所需的语义档位：

| 语义档位 | 用途 | OpenAI 基线 | DeepSeek 基线 |
| --- | --- | --- | --- |
| `fast` | 常规工具选择、格式修复 | `low` | `low` |
| `balanced` | 最终综合、一般复杂判断 | `medium` | `high` |
| `deep` | 经评测证明需要的困难任务 | `high` | `max` |

默认行为：

- 常规模型步骤和协议修复使用 `fast`；
- finalization 使用 `balanced`；
- `deep` 只能在代表性评测证明质量收益后由 profile 明确启用；
- `none`、`xhigh` 等 provider 特有取值不属于共同语义档位，可作为经验证的 provider 覆盖项；
- 不允许 effort 为空并依赖两家不同的默认值。

映射可以在后续评测中调整，但调整必须保留语义档位、记录质量/延迟/token 证据，并更新本 Spec
或验收记录，不能在 transport 中隐式变化。

OpenAI 的 persisted reasoning context 与 effort 是两个独立维度。`gpt-5.6-luna` 每次请求必须显式
发送 `reasoning.context=all_turns`；DeepSeek capability policy 必须删除该字段。不得因为两家都
能接受 `reasoning.effort`，就假定它们也共享 reasoning context 参数。

### 6.4 视觉能力

视觉继续采用既有静态 capability gate：

- OpenAI GPT-5.6 Luna profile 可以暴露 `view_page` 和 `view_asset`；
- DeepSeek V4 Flash profile 不暴露、不接受也不执行视觉工具；
- DeepSeek 收到必须查看图片的问题时按配套 Research Loop Spec 形成 `partial` 或 `insufficient`，
  不能把 caption 当作视觉证据；
- 统一 transport 不得向 DeepSeek 发送 `input_image` 并接受其占位文本作为成功；
- 若未来要求两家都完成视觉问题，必须另行确认独立 VLM 或支持视觉的 DeepSeek 模型，不属于本
  Spec 的兼容层工作。

### 6.5 缓存与身份参数

缓存只采用一套 provider-neutral 业务策略：确定性稳定前缀、完整公开历史、turn 内 append-only
replay 和动态尾部。Research 与 Application 不实现 OpenAI/DeepSeek 两套上下文算法；provider
adapter 只负责以下 wire 增强和 usage 字段投影：

- OpenAI GPT-5.6 可以在全局工具/schema 稳定段末尾，以及完整公开历史和当前问题末尾设置显式
  cache breakpoint，并使用稳定的 `prompt_cache_key`；默认 implicit breakpoint 与 explicit-only
  模式的选择必须结合 cache write、cache read、延迟和代表性多步 turn 判断；
- DeepSeek 使用服务端自动上下文缓存，不发送其不支持的显式缓存参数；
- `prompt_cache_key` 表达稳定的 model/prompt/tool/capability 版本族，不包含用户问题、文档名、turn ID、
  request ID 或时间戳；高流量时可使用对 session 稳定的无身份分片；
- 两家都必须记录可获得的缓存命中、未命中和写入 token，并统一投影为可空的 cache read/write/miss
  usage；缓存命中率按命中 input tokens 占总 input tokens 的比例计算，不能只统计“发生过命中”的
  请求数量；
- 有稳定、隐私保护的本地用户标识时，OpenAI 使用 `safety_identifier`，DeepSeek 使用其支持的
  `user` 隔离字段；不得发送邮箱、用户名、文档名或其他直接个人信息；
- 单用户 Demo 暂无稳定匿名用户标识时可以省略身份增强，但验收记录必须注明。

## 7. 输出、错误与资源边界

### 7.1 统一响应投影

模型 transport 的统一结果至少包含：

- `status`：completed、incomplete 或 failed；
- 可用文本和已解析结构化对象；
- 有序 tool calls；
- turn-local replay items；
- request ID；
- 输入、输出、总 token；
- 可获得的 reasoning token；
- 可获得的 cache read、cache write、cache miss token；
- 安全错误分类和是否可重试。

Research 只消费有效 function calls、provider 状态和 provider-neutral 错误投影。usage、request ID
和 provider status 进入运行观测，但不得被模型用来改变证据资格。

### 7.2 Provider 响应状态

这里的 completed、incomplete 和 failed 只表示单次 provider 响应状态，不等同于 Application 的
turn 生命周期状态、公开 outcome 或 Research Loop Spec 的 `complete | partial | insufficient`
研究完成度。不同状态轴必须分别记录和投影，不能复用一个 `status` 字段后靠上下文猜测。

只有 completed 且包含结构完整、合同允许的 function calls 的响应可以推进研究或提交终止动作。

- incomplete 必须保留公开原因，例如达到输出上限或内容过滤，并按无效模型输出或明确 provider
  限制处理；
- failed 必须映射为 provider failure；
- provider refusal、content filter 和取消状态必须形成明确的非成功结果，不能被空对象或 repair
  覆盖；
- Chat 风格 `finish_reason` 不属于统一主路径，但兼容扩展若存在必须等价映射；
- 部分 JSON、部分 function arguments、空 content 或只有 reasoning 没有可执行输出都不能被当作
  成功；
- 因输出上限导致的确定性截断不能用相同参数盲目重试。

### 7.3 输出与输入 token 边界

每类模型操作都必须配置非空、正数且不超过 provider 模型限制的 `max_output_tokens`。具体数值由
后续 Plan 根据 schema 大小和代表性 smoke 确定，但正式运行不得保持无界默认值。

正式 Agent 保留单请求和单 turn 两类 token 边界，但不再把 192K/256K 写成所有模型共用的请求
限制。单请求边界由当前冻结 model profile 的实际上下文窗口动态计算：

| 边界 | 初始值 | 行为 |
| --- | --- | --- |
| 单请求继续研究边界 | `context_window - max_output_tokens - 协议余量 - finalization 余量` | 不再接受新的探索性工具调用，进入 finalization |
| 单请求输入硬边界 | `context_window - max_output_tokens - 协议余量` | 不发送该模型请求，以 `context_limit` 收敛 |
| 单 turn 累计输入软上限 | 900K tokens | 不再接受新的探索性工具调用，进入 finalization |
| 单 turn 累计输入硬上限 | 1M tokens | 停止模型调用，以 `context_limit` 收敛 |
| 无法准确预估的图片 | 每张预留 8K input tokens | 只计入发送该图片的一次性视觉请求 |

单请求动态边界不是压缩阈值，也不限制完整公开历史在可用窗口内自然增长。任何 profile 的官方硬
限制始终优先；协议余量和 finalization 余量由后续 Plan 根据 schema、最大工具结果、输出配置和
代表性 smoke 确定。当前阶段不实现压缩；新 turn 在请求前投影已超过输入硬边界时返回
`context_capacity_exhausted`。单 turn 900K/1M 是独立的防循环运行边界，即使每个单请求仍能放入
模型窗口也必须生效。

请求前使用 provider-aware estimator 或保守估算检查单请求边界；请求完成后使用 provider 返回的
`usage.input_tokens` 更新真实累计值。缓存命中 token 仍属于上下文和累计输入，不因价格较低而从
边界中扣除。

达到软上限时，Agent 必须保留一次 finalization 所需余量。达到硬上限且尚无合法终止结果时，
由代码产生 `research_status=insufficient`，并把 `context_limit` 作为 limitation/stop reason；不能继续
发送必然超限的请求，也不能把该结果伪装为模型回答。

reasoning、function calls、对应 outputs 和当前 answer 所依赖的 items 是受保护 replay。除已完成
结构化固化的一次性图片外，不能通过静默删除、乱序、provider truncation 或只保留压缩 state 的方式
把请求塞进限制；应优先避免重复完整 state、只追加增量，并在安全边界前提前收敛。

### 7.4 Timeout 与重试

timeout 和重试继续有界：

- 认证、余额、参数和 schema 错误不重试；
- 限流、明确的临时服务错误和 transport 中断可以重试；
- 退避应包含 jitter，并在 provider 提供时尊重 `Retry-After`；
- retry 只发生在尚未接受可用模型响应、也未开始执行该响应工具的阶段；
- retry 保持同一 provider、模型和输入，但模型生成不是幂等操作，可能产生不同输出和重复计费；
- 已开始执行工具后不得通过重试模型响应重复执行已完成工具；
- retry 次数、等待时间和可能的重复 provider 请求进入运行观测。

### 7.5 研究循环与工具资源

本 Spec 不再使用整个 turn 的 `max_actions`、`max_tool_calls`、`max_visual_actions` 或
`max_vision_calls` 作为正式停止条件，也不向模型发送 `tool_calls_remaining` 或
`vision_calls_remaining`。持续获得有效证据的研究由 token 软/硬边界决定何时收敛，不因达到任意
固定动作数而失败。

以下边界继续保留，因为它们处理的是不同风险：

- 一个模型响应最多执行前三个相互独立的研究 function calls；
- 超出三个的 calls 不执行，但必须按原顺序生成 `tool_call_limit` ToolResult/output，保留 call ID；
- 多调用仍保序串行执行，不能在同一响应中消费 sibling 新产生的 handle；
- 研究清单、视觉发现、最终答案和澄清等控制/终止工具必须单独出现，不与研究调用混合；
- 连续无进展默认三次后进入 finalization；
- 相同 objective、工具、输入 identity 和无新状态的重复调用立即拒绝；
- 每个工具的 batch items、handle 数量/生命周期、附件数量/字节和 HTTP timeout 继续有界；
- 图片资源由附件和 token 边界控制，不再另设整个 turn 的视觉调用次数。

DeepSeek 的 `parallel_tool_calls` 始终开启，且会忽略该参数的传入值；OpenAI 的
`max_tool_calls` 只限制 built-in tools，而本 Spec 禁用 built-in tools。因此单响应的
三个-call 边界必须由本地合同执行，不能依赖 provider 参数。

### 7.6 Usage 与成本判断

每个模型请求和完整 turn 必须能够汇总：

- input/output/total tokens；
- turn 累计 input/output tokens 及软/硬边界状态；
- reasoning tokens；
- cache read/hit tokens；
- cache write 或 miss tokens；
- provider 请求次数和重试次数；
- 模型 wall-clock latency；
- 工具调用数量。

Demo 不要求建立计费数据库或价格计算器。usage 可以只在当前运行 trace 或验收记录中存在，但不能
被适配器读取后直接丢弃。任何“缓存更省”“某 provider 更快”或“低 effort 不降质”的结论都必须
来自这些数据和代表性任务结果。

## 8. 安全、开发调试与数据处理

开发阶段需要能够完整定位一次 Agent turn 中发生了什么。本 Spec 复用 README 已定义的
`.local/runtime/sessions.sqlite3` 原始 Session Observability，不设计第二套 trace 文件或模式。

既有 Backend 时间线扩展后，使用同一 session/turn/request correlation 保存：

- Agent Graph 阶段、模型步骤、协议 repair 和 stop reason；
- 发送给 OpenAI/DeepSeek 的完整逻辑请求和收到的原始 response items；
- OpenAI encrypted reasoning、DeepSeek 明文 reasoning 和 effective reasoning context；
- function calls、call IDs、ToolResult、function outputs 和完整 replay 顺序；
- PageIndex 工具输入、Backend HTTP 时间线、错误、重试、usage 和延迟；
- 调试所需的 research state 投影、文档片段和图片信息。

该调试库按原始内容保存，不做业务内容脱敏，可能包含用户问题、文档正文、Prompt、模型回答、
reasoning、Token、图片或用户自行放入内容中的其他敏感信息。因此：

- API key、Authorization、Cookie 和 transport 鉴权 header 永远不能由系统写入事件 payload；
- `sessions.sqlite3`、`agent.db`、`.env.local`、图片和其他本地运行状态不得进入 Git 或公网；
- `PAGEINDEX_SESSION_DB` 继续控制调试库位置；
- `PAGEINDEX_DEBUG_SESSIONS=true` 继续只控制 `/debug/sessions` 查询入口；
- 除非用户明确要求重置，不自动删除、截断或轮转现有调试数据；
- 调试写入失败必须形成明确开发诊断，不能静默宣称已记录完整 turn；
- 调试事件是被动观察，不作为 Graph checkpoint、turn 恢复、模型上下文或证据来源。

`agent.db` 继续只保存业务会话、消息、公开进度、结果和 citations。普通控制台日志、UI、公开 DTO
和 provider error 仍只暴露安全 code、message、status、request ID 与聚合 usage，不显示原始
reasoning 或完整 payload。

共同无服务端状态语义保持不变：OpenAI 使用 `store=false`，DeepSeek 省略 `store`。若未来启用
server-side state、Conversations API 或跨应用 turn persisted reasoning，必须先确认 provider 数据
保留和删除语义。

## 9. Demo 验收场景

### URP-S1：共同文本研究主路径

对同一份真实文档和具有已知正确事实/证据定位的明确问题，分别使用官方 `gpt-5.6-luna` 与官方
`deepseek-v4-flash`。两次运行都必须经过同一 Research Graph 和 PageIndex 工具，产生通过本地
合同校验、与预期事实一致且引用合格 evidence 的答案。

对这个已确认可回答的问题，返回 `partial` 或 `insufficient` 不算通过。验收重点是事实正确、scope、
evidence、citation 和完成状态，不要求工具次数、研究轨迹或回答文本相同。

### URP-S2：原生 Responses 工具 replay

模型返回至少两个独立研究 function calls。Agent 保留 reasoning/function items，按顺序串行执行
工具，为每个 call ID 生成一个 output，并把全部 outputs 加入下一请求。下一次模型决策能够基于
结果形成后续调用或最终答案。另行验证成功终止调用不会产生 function output 或额外 provider 请求。

OpenAI 和 DeepSeek capture test 必须证明各自收到合法 replay；两个官方 provider 都必须分别通过
至少一次真实多步工具 replay，证明下一请求能够消费对应 outputs 并继续调用或形成最终答案。

### URP-S3：结构化答案与截断

使用已知样例分别验证合法 `submit_answer`、合法 `request_clarification`、`complete | partial |
insufficient` 研究完成度、真实证据不足、无效 schema 和输出截断。
只有完整合法结果可以进入公开 TurnResult；可回答样例不能以证据不足通过，截断和 provider
failure 不得经 repair 伪装成成功答案。

### URP-S4：推理档位与输出边界

同类模型步骤和 finalization 在两家请求中使用明确且受支持的 effort 映射，并具有显式
`max_output_tokens`。OpenAI 显式使用并验证 `reasoning.context=all_turns`，DeepSeek 请求不包含
该字段。配置不支持的 effort、模型或视觉组合在启动或请求前失败，不能依赖 DeepSeek 静默忽略。

### URP-S5：缓存与 usage 可见性

两家 provider 使用同一完整公开历史、稳定前缀和 append-only replay 投影，动态 state 和 budget
位于后缀；adapter 只增加各自支持的缓存参数。验收记录展示每个 provider 能提供的 input、output、
reasoning 和 cache usage；无法提供的字段显式为空，而不是伪造为零。

OpenAI 显式 cache 只有在代表性调用证明净成本或延迟收益后才能标记 passed；DeepSeek 自动缓存
只根据实际 hit/miss 字段判断。两者都按命中 input tokens 比例报告缓存命中率，并验证工具/schema
顺序、完整公开历史和旧 replay 的序列化没有在相邻请求间变化。

### URP-S6：视觉能力不对称

使用真实图片证据问题：OpenAI 视觉 profile 接收真实页面或资产，先登记原始视觉来源，再通过
结构化视觉发现形成可引用 evidence；图片只进入形成 finding 所需的一次请求，后续上下文只保留
finding 和 source_ref。DeepSeek profile 不暴露视觉工具并返回部分完成或证据不足。两者都不得引用
未查看图片或 caption 作为视觉事实。

该场景验证统一业务合同允许显式 capability 差异，不把“相同结果”作为兼容标准。

### URP-S7：官方端点与兼容代理隔离

官方 OpenAI smoke、官方 DeepSeek smoke 和可选代理 smoke 分开记录。代理即使全部通过，也只标记
`openai-compatible`，不能替代官方 OpenAI 结果。代理缺少 usage、reasoning replay、图片或 strict
schema 时，profile 必须关闭对应 capability 或判定不兼容。

### URP-S8：Token 边界与工具循环

scripted/capture 场景逐步增加 replay：达到当前 model profile 动态计算的单请求继续研究边界，或
达到 900K turn 累计软上限时，不再接受新的探索性工具调用并进入 finalization；预计超过当前模型
单请求输入硬边界或 1M turn 累计硬上限时，不发送模型请求，以 `context_limit` 明确收敛。整个过程
不得丢失受保护 reasoning/function linkage，缓存命中 token 仍计入 turn 累计输入。

同一模型响应返回超过三个独立研究 calls 时只执行前三个，其余 calls 获得 `tool_call_limit` outputs；
连续无进展、重复调用、batch、attachment 和 timeout 边界继续独立生效。验收配置和模型上下文中
不存在整个 turn 的 tool/vision remaining 计数。

### URP-S9：完整开发调试时间线

一次真实或受控 Agent turn 在既有 `sessions.sqlite3` 中能够按 session/turn 顺序查询 Agent 模型步骤、
provider request/response、reasoning、function replay、ToolResult、Backend HTTP、usage、重试和错误。
`agent.db` 不包含这些原始 provider 数据，调试 payload 不包含 API key 或鉴权 header；关闭
`PAGEINDEX_DEBUG_SESSIONS` 只关闭查询入口，不把调试库误当成业务状态。

## 10. 测试与真实运行证据

### 10.1 自动化合同测试

必须覆盖：

- 两家 Responses 请求的共同字段和 provider 特有 allowlist；
- function tools、控制工具和终止工具的 strict schema 投影；
- 单个和多个 function calls 的解析、顺序和 call ID；
- reasoning/function/output items 的 turn-local replay；
- 存在下一次模型决策时，全部 function outputs 位于任何新 message 或图片之前；成功终止调用不生成
  output 或额外请求；
- DeepSeek profile 不发送图片、server state、OpenAI cache 或 safety 参数；
- OpenAI profile 的 store、reasoning、图片和可选 cache/safety 参数；
- 两家共享完整公开历史和确定性前缀投影，不使用最近 N 条窗口；前一 turn 内部 replay 不进入新
  turn；
- 视觉 finding 固化后的下一常规请求不再包含原始图片输入，但保留合法 reasoning/function linkage；
- effort 语义映射和不支持取值拒绝；
- completed、incomplete、failed、空输出和截断；
- usage、reasoning/cache token 和 request ID 归一化；
- retryable 与 non-retryable 错误、jitter/Retry-After 行为；
- 非官方 endpoint 不能被归类为官方 provider；
- 单 turn 的 provider/model 不可变；同 provider 重试耗尽后 turn 失败，不透明 fallback 到 Chat、
  另一模型或新 turn；
- provider replay 不进入 `agent.db`、Graph State、普通日志或公开 DTO；
- provider-neutral 的 `call_id + ToolResult` 交接、function output 顺序和重复/缺失 call ID 拒绝；
- OpenAI 显式发送 `reasoning.context=all_turns`，DeepSeek 请求省略该字段；
- 当前 model profile 动态单请求边界、`context_capacity_exhausted`、turn 累计 900K/1M 边界，以及
  硬边界前的 `context_limit` 收敛；
- 不把整个 turn 的 tool/vision remaining 或总工具调用数作为正式预算；
- Agent/provider/replay 调试事件写入现有 `sessions.sqlite3`，而不是 `agent.db` 或新增 trace
  数据库；
- 既有 scope、revision、budget、observation 和 citation 测试不回归。

自动化测试使用 fake SDK response、capture client、scripted model 和 mock PageIndex，不访问公网或真实
API key。测试断言公开行为和 provider wire contract，不锁定私有 helper 或内部容器形状。

### 10.2 真实 smoke

至少需要：

1. 官方 OpenAI GPT-5.6 Luna 文本工具回合；
2. 官方 DeepSeek V4 Flash 文本工具回合；
3. OpenAI 真实图片证据回合；
4. 两家使用同一文档问题集的最终答案与 citation 校验；
5. 两家 usage、latency、tool calls 和 stop reason 记录；
6. 可选第三方代理的独立兼容 smoke。

真实 smoke 必须调用真实 provider 和真实 PageIndex，但使用受控样例文档。API key、完整 prompt、
reasoning 和文档正文不得进入版本库；现有 `sessions.sqlite3` 仍按第 8 节保留完整开发调试时间线。
除该本地调试库外，版本库中的验收记录只保留安全摘要和聚合 usage。

### 10.3 结果分类

- `passed`：自动化合同通过，目标官方 provider 的真实 smoke 完成，核心行为和数据证据满足；
- `partial`：共同流程可运行，但某项可选 capability 未验证，例如 OpenAI 显式缓存或代理图片；
- `failed`：协议错误、工具 replay 断裂、引用越界、provider 被误分类或主路径不能完成；
- `unknown`：缺少 API key、provider 不可用或真实样例不足，不能据此宣称兼容或质量结论。

OpenAI passed 与 DeepSeek passed 分别判断；一方通过不能替代另一方。统一主路径只有在两家共同核心
场景都通过时才能标记 passed。

## 11. Chat Completions 处置

Chat Completions 不属于 `pageindex_agent` 正式研究路径的主路径、必需 profile 或完成标准。本 Spec
只允许删除或隔离该研究路径中的 Chat adapter；不得把它继续作为 Responses 的透明 fallback，也不得
继续以一个通用 serializer 宣称同时兼容 OpenAI 和 DeepSeek。

`index_tree` Backend 现有的 Chat LLM 调用不在本 Spec 范围内，不迁移、不删除，也不因本 Spec 的
Responses 统一而改变其既有 API 或行为。

只有出现以下已确认需求之一时，才重新设计和验收 Chat adapter：

- 必须使用不支持 Responses 的目标模型；
- 目标供应商只提供 Chat Completions；
- 已有外部客户端必须保持 Chat wire contract；
- 真实评测证明目标模型的 Chat 路径对当前任务有不可替代收益。

重新引入时必须按 provider 分别定义 Structured Outputs、tool strict、reasoning replay、图片、
finish reason 和 usage，不与 Responses session 混用，也不作为同一 turn 的自动 fallback。

## 12. 允许简化与不可替代能力

| 能力 | 正式 Demo 要求 | 自动化允许替代 | 不得宣称 |
| --- | --- | --- | --- |
| Responses wire contract | 两家官方 provider 真实调用 | capture/fake SDK | fake 不能证明官方兼容 |
| 工具 replay | 两家官方 provider 都完成真实多步工具回合 | scripted tools/model | 单请求或单 provider 不能证明共同 replay |
| Structured Outputs | 两家真实合法输出 | schema fixture | 本地 Pydantic 不能证明 provider strict |
| 文本研究质量 | 同一真实问题集运行 | scripted model 验证编排 | scripted 不能证明模型质量 |
| OpenAI 视觉 | 真实图片和真实模型 | 假图片验证编码 | capture 不能证明图片理解 |
| DeepSeek 视觉降级 | 真实 profile 门控 | 配置/工具目录测试 | caption 不能冒充视觉 |
| 缓存收益 | 真实 usage 数据 | 请求形状测试 | 不能从 prompt 相似推断命中 |
| 代理兼容 | 代理 live smoke | capture 请求 | 不能等同官方 OpenAI |

## 13. Out of Scope

- DeepSeek V4 Pro 或尚未确认支持 Responses 的模型；
- OpenAI Sol/Terra/Luna 的自动路由；
- 根据问题动态选择 provider；
- 同一回答调用两家模型并投票；
- server-side Conversations、跨应用 turn response ID 或把 reasoning state 作为模型上下文持久复用；
- streaming UI 和增量 JSON 解析；
- background response、WebSocket Responses 或 Realtime API；
- OpenAI explicit cache 的生产级成本策略；
- 公开会话历史摘要、压缩和上下文纪元的具体实现；
- 多用户身份、权限和租户计费；
- provider 价格表和实时余额；
- 工具并行执行、线程池或 async task group；
- 第二套 RAG、第二套 citation 规则或 provider 内置文件检索；
- `index_tree` Backend Chat LLM 的迁移、删除或 Responses 化；
- 新建第二套 Agent trace 数据库、文件格式或独立 retention 系统；
- 调试数据自动清理、截断、轮转或生产级 retention 策略；
- 为统一接口牺牲 scope、revision、evidence、budget 或失败可见性。

## 14. 需要人工确认的变化

以下变化会改变本 Spec 的关键决定，实施或 Plan 阶段不得自行引入：

- 保留 Chat Completions 为正式必需路径；
- 使用 DeepSeek V4 Pro 或其他未通过 Responses 能力验证的模型；
- 把第三方代理视为官方 OpenAI；
- 在同一 turn 中自动切换 provider 或 fallback；
- 将 `store` 改为 true，使用 `previous_response_id` 或 Conversations API；
- 将 provider reasoning、response items 或完整 prompt/response 写入 `agent.db`、公开 UI、公开 DTO、
  跨应用 turn、外部服务或新增持久化系统；允许在现有本地 `sessions.sqlite3` 开发调试库中完整记录，
  但若扩大到上述范围仍需人工确认；
- 为 DeepSeek 增加独立 VLM、OCR 替代或视觉模型路由；
- 启用 OpenAI built-in tools、programmatic tool calling 或 multi-agent；
- 改变 reasoning 语义档位或让 provider 使用隐式默认值；
- 改变 PageIndex/Agent 边界、工具产品契约或 citation 资格；
- 将模型输出文本相同作为跨 provider 兼容标准。

## 15. 工作区与交付卫生

- 本 Spec、后续 Plan、持续维护测试和可复用验证脚本进入既有 `docs/`、`tests/`、`scripts/`；
- provider capture、真实 smoke 输出、usage 明细和 Agent replay 统一进入 README 已定义的
  `.local/runtime/sessions.sqlite3` 调试库；其他临时探针才使用 `.local/scratch/`，可复用构建产物才
  使用 `.local/artifacts/`；
- API key、`.env.local`、SQLite、图片、完整模型输入输出和第三方代理凭据不得进入 Git；
- 不新增根目录临时文件、结果目录或嵌套仓库；
- 真实 smoke 和开发调试原始时间线按 README 约定保留，除非用户明确要求重置；不得因验收结束
  自动删除原始响应；
- 交付前检查所有未跟踪路径和权限受限 leftovers，不触碰未知用户材料。

## 16. 完成标准

本 Spec 对应实现只有在以下条件全部满足时可标记完成：

1. 正式 Agent 只有一条 Responses 主流程，Research/Application 不感知 provider wire 类型；
2. OpenAI GPT-5.6 Luna 与 DeepSeek V4 Flash 通过各自官方 endpoint 的共同文本研究 smoke；
3. provider-neutral `call_id + ToolResult` 交接正确，turn-local replay 保留必要 reasoning、function
   calls 和全部需要继续循环的 function outputs，call ID 与顺序正确；
4. OpenAI 显式使用 `reasoning.context=all_turns`，DeepSeek 请求省略该字段；
5. 多工具仍保序串行执行；存在下一次模型决策时，视觉附件仍位于全部 function outputs 之后且只在
   生成 finding 的一次请求中出现；成功终止调用不产生额外 output；
6. Function schema、本地 DTO、证据和 citation 四层校验均生效；
7. effort 和 max output 显式、合法、有界，不依赖 provider 默认或静默忽略；
8. 完整公开历史和确定性前缀投影生效，不使用滚动窗口；动态单请求边界和 turn 900K/1M 边界生效，
   且不使用整个 turn 的工具次数作为正式预算；
9. completed、incomplete、failed、截断和 provider 错误可区分；
10. usage 至少保留 token 总量、reasoning 和可获得的缓存明细，不再被 transport 丢弃；
11. OpenAI 视觉成功、DeepSeek 视觉能力关闭，两者都遵守同一证据合同；
12. 官方 provider 与兼容代理的配置和验收结论明确分离；
13. OpenAI 和 DeepSeek 都完成真实多步工具 replay，且已知可回答问题得到正确 evidence；
14. Agent/provider/replay 完整开发调试时间线进入现有 `sessions.sqlite3`，`agent.db` 不包含原始
    provider payload；
15. Chat 不作为 `pageindex_agent` 必需运行或验收路径，也不存在 Responses 到 Chat 的透明 fallback；
16. 既有 PageIndex API 不回归，配套 Research Loop Spec 定义的 scope、revision、研究状态、证据和
    citation 合同全部通过；
17. 自动化验证、真实 smoke 和结果分类均有与能力边界匹配的安全证据；
18. 仓库只新增有持续价值的 Spec、测试、代码和脚本，临时 provider 数据保留在 `.local/`。

## 17. 官方依据快照

本文基于 2026-08-05 可访问的官方文档：

- OpenAI：Responses 是新项目推荐 API；Responses 使用 typed items、`text.format`、function
  call/output 和可选 server-side state；
- OpenAI：推理模型执行函数调用时应回放相关 reasoning、function call 和 function output items；
- OpenAI：Responses reasoning 支持 `reasoning.context`，`all_turns` 可显式保留当前响应所需的全部
  reasoning context；本 Spec 对 GPT-5.6 Luna 固定使用该值；
- OpenAI：GPT-5.6 Luna 支持 Responses、Chat、Structured Outputs、function calling、图片和
  prompt caching；
- OpenAI：GPT-5.6 使用新的 prompt cache breakpoint 语义，cache write 与 cache read 必须通过
  usage 观察；
- DeepSeek：Responses 当前支持 V4 Flash，接口无状态，不支持图片、`previous_response_id`、
  `store`、显式 prompt cache 和多数 OpenAI built-in tools；
- DeepSeek：Responses 支持 function call/output、有限 reasoning items、JSON Schema 和自动上下文
  缓存；`parallel_tool_calls` 始终开启且忽略请求参数，`store`、`previous_response_id` 和图片
  不受支持。

可复查来源：

- [OpenAI：Migrate to the Responses API](https://developers.openai.com/api/docs/guides/migrate-to-responses)
- [OpenAI：GPT-5.6 Luna](https://developers.openai.com/api/docs/models/gpt-5.6-luna)
- [OpenAI：Keeping reasoning items in context](https://developers.openai.com/api/docs/guides/reasoning#keeping-reasoning-items-in-context)
- [OpenAI：API deployment checklist](https://developers.openai.com/api/docs/guides/deployment-checklist#use-reasoningencrypted_content)
- [OpenAI：Reasoning models](https://developers.openai.com/api/docs/guides/reasoning)
- [OpenAI：Prompt caching](https://developers.openai.com/api/docs/guides/prompt-caching#caching-behavior-changes-when-migrating-to-gpt-56)
- [OpenAI：Safety identifiers](https://developers.openai.com/api/docs/guides/safety-checks#implementing-safety-identifiers-for-individual-users)
- [DeepSeek：使用 Responses API](https://api-docs.deepseek.com/zh-cn/guides/responses_api)
- [DeepSeek：思考模式](https://api-docs.deepseek.com/zh-cn/guides/thinking_mode)
- [DeepSeek：Tool Calls](https://api-docs.deepseek.com/zh-cn/guides/tool_calls)
- [DeepSeek：上下文硬盘缓存](https://api-docs.deepseek.com/zh-cn/guides/kv_cache)
- [DeepSeek：API 定价](https://api-docs.deepseek.com/zh-cn/quick_start/pricing)

供应商文档和模型能力可能变化。后续 Plan 或实施若发现官方能力已变化，应先判断是否影响共同
合同；涉及目标模型、状态策略、视觉或 Chat 路径的变化必须回到第 14 节人工确认。

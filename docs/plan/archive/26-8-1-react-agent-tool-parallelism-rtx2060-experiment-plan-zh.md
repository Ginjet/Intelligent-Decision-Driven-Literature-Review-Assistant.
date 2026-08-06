# ReAct Agent 工具并行与 RTX 2060 资源调度实验计划

状态：阶段 0-4 已完成，阶段 5 暂缓（2026-08-01）

## 1. 计划定位

本计划用于回答两个相互关联但不能混为一谈的问题：

1. 在 RTX 2060 6GB 上，当前 embedding 与 reranker 是否能够稳定共存；
2. 在单个问题的一次 ReAct 运行中，哪些 PageIndex 工具调用可以并行，哪些必须按
   依赖或资源约束串行。

结论必须来自真实硬件和真实语料实验，不能仅根据模型参数量、一次
`nvidia-smi` 快照或理论显存估算得出。Ollama 量化、CPU/GPU offload、PyTorch
延迟加载、CUDA allocator 缓存、batch 峰值和 Windows WDDM 共享显存都可能改变
实际结果。

本计划先测量，再实施。第一阶段不修改 Agent 调度逻辑、HTTP API、搜索锁或模型
配置。只有实验结果满足退出条件后，才进入并行调度实现阶段。

## 2. 已确认的决策

以下决策已经与使用者确认：

1. 只优化一个问题内部的工具并行，不支持多个问题或多个 Agent run 并发。
2. 实验保留日常桌面程序，但排除前台游戏；游戏只作为可选压力场景。
3. 使用当前 `workspace/` 中的三篇 PDF 和现有索引作为真实测试语料。
4. 模型共存安全判定为：
   - 连续完成 20 次完整搜索；
   - 无 CUDA OOM、进程崩溃或 HTTP 失败；
   - embedding 与 reranker 不发生反复卸载和重新加载；
5. 20 次搜索按以下模式分配：
   - `auto` 10 次；
   - `fusion` 5 次；
   - `bm25` 5 次。
6. 性能只记录原始数据，不预设“提升 20%”之类的通过阈值，也不在第一版实现
   运行时 P95 自适应控制。
7. 第一阶段结束后关闭本次启动的后端，并卸载本次实验加载的 Ollama 模型。

## 3. 当前硬件与配置基线

### 3.1 硬件基线

设备为 NVIDIA GeForce RTX 2060，显存总量 6144MB。

关闭前台游戏、保留日常后台程序后，已进行 10 次静置采样：

| 指标 | 实测范围 |
| --- | --- |
| 已用显存 | 2865-2868MB |
| 可用显存 | 3078-3081MB |
| GPU 利用率 | 1%-3% |
| Ollama 驻留模型 | 无 |


### 3.2 搜索模型配置

当前 `pageindex.toml` 配置为：

| 组件 | 当前配置 |
| --- | --- |
| Embedding provider | Ollama |
| Embedding model | `qwen3-embedding:0.6b` |
| Embedding dimensions | 1024 |
| Embedding batch size | 16 |
| FAISS device | CPU |
| Reranker provider | Hugging Face |
| Reranker model | `Qwen/Qwen3-Reranker-0.6B` |
| Reranker device | `auto`，当前由 runtime 固定传入 |
| Reranker dtype | `auto` |
| Reranker batch size | 4 |
| Reranker max length | 1024 tokens |
| Reranker candidates | 40 |
| Reranker required | true |
| Default degraded search | false |

FAISS 当前在 CPU 上运行。正常 `auto` 搜索的本地 GPU 风险主要来自查询 embedding
和 reranker，而不是 FAISS 相似度搜索。

### 3.3 真实语料

当前 workspace 包含三篇已索引 PDF：

- Structural Deep Clustering Network（SDCN）；
- Deep Embedded Clustering（DEC）；
- Augmented Structural Information Learning（ASIL）。

这三篇论文覆盖精确术语、一般语义检索、多文档比较、长章节和 PDF 页面证据，适合
作为第一阶段真实基准。当前索引文件合计约 4MB，不需要重新上传或重建。

## 4. 当前实现约束

### 4.1 Agent 当前强制单工具调用

当前单工具行为由三处共同保证：

1. `examples/react_agent/prompts.py` 要求工具轮恰好返回一个工具调用；
2. `examples/react_agent/model_client.py` 向 Chat Completions 发送
   `parallel_tool_calls=false`；
3. `examples/react_agent/orchestrator.py` 校验每个 ReAct turn 只能包含一个工具调用，
   多调用会进入一次模型修复流程。

因此，模型即使忽略 provider hint 并生成多个调用，当前 Agent 也不会执行这些调用。

### 4.2 搜索当前实际上被串行化

`CandidateRuntimeProvider.search()` 在整个搜索期间持有 workspace 的
`write_lock`。`RetrievalService.search()` 也使用同一把可重入锁保护搜索与 revision
一致性。

这意味着：

- 两个并发 `/agent/search` 请求当前不能真正同时进入 embedding 和 reranker；
- 直接允许模型并行调用多个 `search_documents` 不会自动获得 GPU 并行收益；
- 请求可能在 HTTP 或线程池层并发到达，但会在 workspace 锁处排队；
- 是否缩小搜索锁范围是独立的后端设计问题，不能作为第一阶段实验的前置修改。

### 4.3 AgentRunState 当前不支持并发写入

`AgentRunState` 中的候选池、RefRegistry、ObservationRegistry、CitationRegistry、
`observed_nodes` 和计数器都是普通可变对象，没有线程安全或事务合并协议。

并行实现不得让多个 worker 直接写同一个 state。推荐的数据流为：

1. 在调度线程中校验输入 Ref 和依赖；
2. worker 只执行 HTTP/CPU/I/O 操作并返回不可变结果或 state patch；
3. 所有 worker 完成后，在调度线程中按原始 tool-call 顺序确定性合并；
4. 再统一更新 replay、进度计数和 trace。

## 5. 工具资源与依赖分类

下表是实验前的分类假设，不是最终并行白名单。

| Agent 工具 | 主要操作 | 主要资源 | 前置依赖 | 现有批处理 | 初始并行假设 |
| --- | --- | --- | --- | --- | --- |
| `list_documents` | list + document descriptors | 磁盘/CPU | 无 | descriptors 支持 batch | 通常只调用一次，不与 bootstrap search 重复 |
| `search_documents` | search + node descriptors | embedding、reranker、CPU | query | 单 query；descriptor batch | GPU lane 候选，第一版预期上限 1 |
| `inspect_more_candidates` | 本地 pool + descriptors | CPU/HTTP | 已知 pool | 一次取多个 hit | 不同 pool 可能并行，同一 pool 必须串行 |
| `get_node_descriptors` | descriptor batch | 磁盘/CPU | 已注册 NodeRef | 是 | 优先合并为一个 batch |
| `get_document_tree` | tree projection | 磁盘/CPU | 已注册 DocumentRef | 单文档 | 不同文档可能并行 |
| `get_node_guide` | parent/node/children | 磁盘/CPU | 已注册 NodeRef | 单节点 | 无祖先依赖的节点可能并行 |
| `read_node_text` | evidence refs + lines/pages | 磁盘/CPU | 已注册 NodeRef | 是 | 优先合并为一个 batch |
| `explore_page_window` | descriptor + PageRef 生成 | 磁盘/CPU | 已注册 PageRef | 单 anchor | 不同文档 anchor 可能并行 |
| `view_pages` | PDF page render + base64 | CPU/磁盘/内存 | 已注册 PageRef | 是 | CPU 重任务，需单独限流实验 |
| `view_assets` | asset read + base64 | 磁盘/内存 | 已注册 AssetRef | 是 | 优先 batch；可与轻量 metadata read 并行测试 |

`view_pages` 和 `view_assets` 返回的图片会在下一次远程模型调用时作为 VLM 输入；这
部分不会使用本机 PageIndex 的 embedding 或 reranker GPU，但页面渲染和 base64 会
增加 CPU、内存和 replay 体积。

## 6. 并行前必须遵守的语义规则

### 6.1 批处理优先于并行请求

当多个调用使用同一个工具且后端已提供 batch API 时，应先合并参数并发出一个 batch
请求，而不是创建多个并发 HTTP 请求。例如：

- 多个 NodeRef 合并到一次 `read_node_text`；
- 多个 PageRef 合并到一次 `view_pages`；
- 多个 AssetRef 合并到一次 `view_assets`；
- 多个 NodeRef 合并到一次 `get_node_descriptors`。

批处理能减少 HTTP、trace 和 state merge 开销，也更容易保持输入顺序与 partial
success 语义。

### 6.2 同一轮不得存在未满足的数据依赖

一个 tool call 不得消费同一轮另一个 tool call 尚未产生的 pool ID、DocumentRef、
NodeRef、PageRef、AssetRef 或 observation ID。

以下组合必须串行：

- `search_documents` 后立即使用其新 NodeRef 的 `read_node_text`；
- `read_node_text` 后立即使用其新 PageRef 的 `view_pages`；
- `read_node_text` 后立即使用其新 AssetRef 的 `view_assets`；
- `get_document_tree` 后立即使用其新 node ID 的 `get_node_guide`；
- 同一 CandidatePool 上的多个 `inspect_more_candidates`。

如果模型在同一轮产生上述调用，调度器应拒绝该组合并请求模型修复，不能通过猜测
执行顺序静默串行。

### 6.3 独立调用才进入同一并行组

第一版只考虑以下独立组合：

- 已知不同 DocumentRef 的 tree reads；
- 已知不同 NodeRef 的 node guides；
- 不同候选池的 candidate expansion；
- 已知 Ref 的 evidence batch 与无依赖 metadata read；
- 一个 GPU 搜索与一个不依赖其结果的轻量 I/O read；
- 已知不同文档页面或资产的视觉读取。

是否真正并行仍由实验数据和 resource lane 限制决定。

## 7. 实验输出与工作区规则

本计划是需要保留并提交的正式文档。所有实验中间产物必须放在 `.local/`：

```text
.local/
|-- runtime/
|   `-- react-agent-parallel-tools/
|       |-- backend.log
|       |-- sampler.log
|       `-- pid.json
|-- scratch/
|   `-- react-agent-parallel-tools/
|       `-- disposable benchmark probes
`-- artifacts/
    `-- react-agent-parallel-tools/
        `-- 2026-08-01/
            |-- environment.json
            |-- residency.csv
            |-- serial-searches.jsonl
            |-- endpoint-concurrency.jsonl
            |-- gpu-samples.csv
            `-- REPORT.md
```

要求：

- 设置 `PYTHONDONTWRITEBYTECODE=1`；
- uv、pytest 和 Ruff 缓存统一放入 `.local/runtime/`；
- 不在仓库根目录创建临时脚本、CSV、日志或结果目录；
- 不修改或清理 `.env`、`.venv/`、`.codegraph/`、`workspace/` 和未知用户文件；
- 实验 probe 完成后删除 `.local/scratch/` 中对应目录；
- 可复现的报告保留在 `.local/artifacts/`，原始模型和下载缓存不复制进去。

## 8. 阶段 0：环境与可复现性检查

### 8.1 工作项

1. 记录 GPU、驱动、Python、PyTorch、Transformers、Ollama 和模型版本。
2. 确认游戏进程未运行，日常后台程序保持不变。
3. 确认 Ollama 没有预先驻留其他模型。
4. 确认 8000 端口未被其他后端占用；若占用，使用其他本机端口。
5. 记录 workspace corpus token、三篇文档 revision 和索引大小。
6. 在 30 秒静置窗口中以固定间隔采样显存和 GPU 利用率，建立正式 baseline。

### 8.2 退出条件

- 环境记录完整；
- baseline 采样期间没有前台 GPU 负载尖峰；
- 未改变 workspace 内容或 revision；
- 没有在根目录产生实验文件。

## 9. 阶段 1：模型驻留与单组件峰值

### 9.1 测量矩阵

按固定顺序测量：

| 场景 | Embedding | Reranker | 目的 |
| --- | --- | --- | --- |
| A | 未加载 | 未加载 | 桌面基线 |
| B | 已加载并预热 | 未加载 | Ollama 单模型驻留和查询峰值 |
| C | 未加载 | 已加载并预热 | HF reranker 单模型驻留和 Top-40 峰值 |
| D | 已加载并预热 | 已加载并预热 | 双模型空闲共存 |
| E | 执行完整搜索 | 执行完整搜索 | 双模型真实联合峰值 |

每个场景都记录：

- GPU used/free memory 的稳定值、最大值和最小值；
- GPU utilization；
- Ollama `PROCESSOR`、context 和模型驻留状态；
- 后端进程 RSS；
- reranker `resource_metrics()`；
- warm-up 时间和实际请求时间；
- 是否发生 CPU offload、模型卸载、重新加载或错误。

### 9.2 注意事项

- 模型成功加载一次不等于通过；必须执行达到当前 batch 和 candidate 配置的推理。
- 不能用 PyTorch allocator 的 reserved memory 直接代替 `nvidia-smi` 设备级峰值。
- 也不能只看 `nvidia-smi`；需要同时记录模型自身的 device、dtype 和资源诊断。
- 每次场景切换必须确认前一场景的模型是否真的卸载，不能假设进程退出即立刻释放。

### 9.3 退出条件

- A-E 五个场景均有完整数据；
- 能区分模型权重驻留、推理激活峰值和外部桌面波动；
- 没有根据单个瞬时样本提前下结论。

## 10. 阶段 2：20 次串行完整搜索

### 10.1 固定查询集合

查询应覆盖三篇文档并保持可重复，建议固定为：

1. `How does SDCN use the delivery operator and dual self-supervision?`
2. `How does Deep Embedded Clustering optimize cluster assignments with KL divergence?`
3. `How does ASIL avoid requiring a predefined number of clusters?`
4. `Compare how SDCN and ASIL incorporate graph structural information.`
5. `What role does Lorentz tree contrastive learning play in ASIL?`

每个模式按固定顺序轮换这些查询，避免某个模式只得到容易或困难查询。所有请求使用
相同 levels、doc scope、BM25 union 和 degradation 设置。

### 10.2 请求约束

- `levels=["document", "section", "node"]`；
- `bm25_union_top_k=0`；
- `allow_degraded=false`；
- 保持 `visible_top_k=10`、reranker candidates 40、batch size 4；
- 不在该阶段调整模型、batch、max length 或 candidate 数；
- 每次请求必须读取实际 `mode_used`、warnings 和 diagnostics。

### 10.3 每次请求记录

- 请求序号、query、requested mode 和 `mode_used`；
- HTTP status、公开 error code 和 warnings；
- document/node candidate 数；
- reranker requested/used、candidate count、reranked count；
- 请求 wall time；
- 请求窗口内显存最大值、最小余量和 GPU 利用率峰值；
- Ollama 模型是否仍驻留、processor 是否变化；
- 后端日志中的模型加载、卸载、fallback 和 OOM 事件。

### 10.4 安全通过条件

以下条件必须全部满足：

1. 20 次请求全部完成且返回符合 contract 的结果；
2. 没有 OOM、进程崩溃或模型初始化错误；
3. embedding 与 reranker 没有在连续请求间反复卸载和加载；
4. `allow_degraded=false` 下没有 reranker degradation；

耗时数据在此阶段不决定通过或失败，只进入报告。

## 11. 阶段 3：后端并发事实测量

阶段 3 只在阶段 2 通过后执行。它不修改现有锁，而是测量现有行为。

### 11.1 搜索锁验证

同时提交两个 `/agent/search` 请求，记录：

- 两个请求的开始、进入搜索、rerank 和结束时间；
- wall time 是否接近串行总和；
- GPU kernel 是否存在重叠；
- workspace write lock 等待时间；
- 显存峰值是否高于串行场景。

预期是请求在当前 write lock 上串行，但必须用 trace 和时间线证明。

### 11.2 非搜索 endpoint 组合

使用已注册、同 revision 的 Ref 测试：

1. 两个不同文档的 `document_tree`；
2. 两个无祖先依赖的 `node_guide`；
3. 多个节点的 evidence read：单 batch 与多个并发请求对照；
4. `search` 与一个独立 parsed-page read；
5. `rendered-pages` 与轻量 descriptor read；
6. 两组 rendered-page read；
7. 两组 asset read。

每组先串行、后并发，并记录 wall time、CPU、内存、GPU、错误和结果一致性。此阶段
不设置固定性能门槛，只判断是否存在实际重叠、资源风险或 contract 差异。

### 11.3 批处理对照

对于支持 batch 的 endpoint，必须比较：

- 一个 N-item batch；
- N 个串行单项请求；
- N 个并发单项请求。

若 batch 已提供相同或更好的耗时和更低的资源峰值，Agent 应选择 batch，而不是开放
该类同工具并行调用。

## 12. 阶段 4：根据数据形成静态调度决策

第一版不实现基于 P95 或显存遥测的自适应调度器。实验完成后生成静态 resource lane
和 dependency allowlist。

### 12.1 模型共存决策树

若阶段 2 通过：

- embedding 与 reranker 保持当前设备策略；
- GPU-heavy search lane 初始并发上限设为 1；
- 不因“模型能够共存”而自动允许两个搜索同时推理；
- 先保留当前搜索锁，再单独评估缩小锁范围的必要性。

若阶段 2 因峰值余量不足失败，按以下顺序复测：

1. reranker batch size 从 4 降为 2；
2. reranker batch size 从 2 降为 1；
3. 增加显式 reranker device 配置并测试 CPU；
4. 检查 Ollama 实际 CPU/GPU offload，而不是假设 embedding 全驻 GPU；
5. 只有前述方案仍失败，才考虑量化、缩短 max length 或减少 candidates。

其中 batch size 调整不改变候选集合和排序模型，优先级高于会改变召回或重排质量的
`max_length`、candidate count 和禁用 reranker。

### 12.2 工具 lane 候选

最终数值由阶段 3 决定，初始结构为：

| Lane | 工具候选 | 约束 |
| --- | --- | --- |
| `gpu_search` | `search_documents` | semaphore，初始上限 1 |
| `cpu_render` | `view_pages` | 独立 semaphore，防止页面渲染抢占 CPU/内存 |
| `io_evidence` | `read_node_text`、`view_assets` | 优先 batch，再决定并发上限 |
| `metadata` | descriptors、tree、guide、page window | 仅独立 Ref，可受总体 turn cap 限制 |
| `local_pool` | `inspect_more_candidates` | 同一 pool 串行，不同 pool 才可并行 |

同一并行组可以跨 lane 执行，但必须同时满足：

- 没有数据依赖；
- 不写同一 state 子结构；
- 不超过各 lane semaphore；
- 总调用数不超过实验后确定的 per-turn cap；
- 任一调用失败时仍能生成每个 call_id 对应的独立结果。

## 13. 阶段 5：Agent 并行调度实现

只有阶段 4 的决策记录完成后才实施。

### 13.1 模型协议

- 将 `parallel_tool_calls` 从固定 false 改为由 Agent capability 控制；
- 更新 prompt，允许一个工具轮返回一个或多个互相独立的调用；
- 仍禁止 final answer 与 tool calls 同轮出现；
- 对超出 cap、存在依赖或未知工具的组合执行一次结构化 repair；
- 不向模型暴露 GPU 显存数字或内部锁实现，只暴露可理解的工具并行规则。

### 13.2 调度器

- 为工具声明 resource lane、batch key、读写 state 范围和依赖 Ref 类型；
- 在执行前完成 dependency validation 和同类 batch coalescing；
- 使用有界 executor 或 task group 执行允许的调用；
- worker 不直接修改 `AgentRunState`；
- 主线程按原 tool-call 顺序合并 state patch；
- 每个 call_id 都追加独立 function result，不能把多个调用压成一个无法回放的结果；
- trace 记录 group ID、排队时间、执行时间、lane 和合并结果。

### 13.3 错误语义

- 一个工具失败不取消已经完成的独立工具；
- stale revision 必须在主线程统一失效对应文档 Ref；
- 同一文档出现 stale revision 时，取消该组内尚未开始的同文档调用；
- transport error 保留 retryable 标记；
- state patch 合并失败视为 Agent contract error，不能留下半合并状态；
- no-progress 以整个并行组前后的 snapshot 判断，而不是按 worker 完成顺序判断。

## 14. 测试计划

### 14.1 单元测试

至少覆盖：

- 单工具行为保持兼容；
- 多个独立工具进入允许的并行组；
- 同轮生产并消费新 Ref 被拒绝；
- 同一 CandidatePool 的重复扩展被拒绝或合并；
- batch coalescing 保持输入顺序与 partial success；
- resource semaphore 生效；
- worker 不直接修改 state；
- state patch 按 call order 确定性合并；
- 一个调用失败、另一个成功的结果可独立回放；
- stale revision 的组内取消与 Ref 清理；
- 并行组只增加一次 Agent action，或采用经确认的新计数语义；
- no-progress 和 forced finalize 在多调用场景中仍正确；
- trace 不包含 base64、API key 或隐藏 reasoning。

### 14.2 HTTP 集成测试

使用 scripted model 和 TestClient 覆盖：

- 两个 metadata 工具并行；
- evidence batch 优先于多个同类调用；
- search 与独立 evidence read 的组合；
- 两个 search 调用进入 GPU lane 排队；
- rendered page 与 descriptor 组合；
- 多调用答案最终仍只能引用本次实际 observation ID。

测试不得访问真实模型、Ollama 或网络。

### 14.3 硬件回归

真实 RTX 2060 benchmark 与 deterministic tests 分离。硬件数据保留在
`.local/artifacts/`，不把机器特定阈值写入普通单元测试。

## 15. 风险与防护

### 15.1 显存平均值掩盖瞬时峰值

防护：提高采样频率，同时读取 reranker metrics、Ollama 状态和错误日志。最终使用
最小 free memory，而不是平均 free memory 判定 512MB 余量。

### 15.2 WDDM 无法可靠归因到进程

防护：采用场景差分、固定启动顺序和模型自身 diagnostics，不依赖单一 process memory
字段。

### 15.3 模型自动卸载导致假性成功

防护：每次请求间检查 `ollama ps`、模型加载时间和后端 reranker identity。若模型在
20 次循环中被卸载再加载，即使没有 OOM 也判定失败。

### 15.4 并行调用破坏引用身份

防护：所有 Ref 继续绑定 `document_revision`；worker 返回 patch，主线程完成 revision
和 registry 校验；最终 CitationRegistry 规则不放宽。

### 15.5 并行工具只是增加 HTTP 开销

防护：所有支持 batch 的工具先做 batch 对照。没有实际执行重叠或 batch 已更优的工具
不进入并行白名单。

### 15.6 缩小搜索锁破坏 mutation 一致性

防护：第一阶段不改锁。若后续需要缩小锁范围，必须另立设计，证明 runtime snapshot、
corpus token、模型生命周期和文档发布仍保持原子一致性。

## 16. 阶段交付物

阶段 0-3 完成后，`REPORT.md` 至少包含：

1. 环境与配置指纹；
2. 五个模型驻留场景的稳定值和峰值；
3. 20 次搜索逐次结果；
4. 512MB 安全线判定；
5. 模型是否发生卸载、offload 或降级；
6. 每组 endpoint 串行、batch、并发时间线；
7. 推荐 resource lanes 和具体 semaphore 数值；
8. 推荐并行白名单、串行黑名单和原因；
9. 是否需要 reranker batch 调整或显式 device 配置；
10. 是否值得进入阶段 5 实现。

## 17. 总体完成条件

只有以下条件全部满足，计划才能标记完成：

- 模型共存结论由真实 20 次搜索和峰值数据支持；
- embedding、reranker 和外部桌面负载可以分别归因；
- 每个 Agent 工具都有资源分类、依赖规则和 batch 策略；
- 并行白名单来自 endpoint 实验，不来自主观判断；
- GPU、CPU render、I/O 和 metadata 有独立有界 lane；
- Agent state 不被 worker 并发写入；
- 引用、revision、partial success 和 trace contract 没有放宽；
- deterministic tests 与真实硬件 benchmark 均通过各自退出条件；
- 实验中间文件全部位于 `.local/`，根目录没有新增临时产物；
- 最终报告明确说明哪些工具并行、并发上限、降级策略和硬件依据。

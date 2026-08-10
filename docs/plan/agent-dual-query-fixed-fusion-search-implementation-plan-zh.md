---
labels:
  - ready-for-review
  - roadmap-to-demo
---

# Agent 双查询固定 Fusion 检索实施计划

> 日期：2026-08-09
>
> 依据：[Agent 双查询固定 Fusion 检索 Spec](../spec/agent-dual-query-fixed-fusion-search-spec-zh.md)
>
> 当前状态：待确认。本文只定义实施顺序、合同、测试和真实验收证据，不包含代码改动。

## 1. 计划目标

本计划以最小改动打通一条新的 Agent 检索主路径：主研究模型在同一次 `search` 工具调用中分别生成
`bm25_query` 与 `semantic_query`，PageIndex 的 Agent-facing 搜索接口固定执行 BM25 + semantic 两路召回、
RRF fusion 和 reranker，Agent 只接收最终排序后的导航候选。

目标调用链为：

```text
主研究 LLM
  -> search(objective, bm25_query, semantic_query, doc_ids, evidence_task_ids)
  -> ResearchTools 完成参数、scope 和重复搜索校验
  -> PageIndexHTTPClient
  -> POST /agent/search(bm25_query, semantic_query, levels, doc_ids)
  -> RetrievalService 固定 mode=fusion、rerank=true、allow_degraded=false
  -> CandidateSearchRuntime
       BM25    <- bm25_query
       dense   <- semantic_query
       RRF     <- 两路候选排名
       rerank  <- semantic_query + fusion 节点候选
  -> document_hits + reranked node_hits
  -> Agent 读取证据并生成带引用答案
```

本功能只有同时取得以下证据才算完成：

1. 确定性自动化测试证明两条查询进入正确通道、fusion 排名真实生效、失败时不回退。
2. 完整 Ruff、后端/Agent pytest、前端 typecheck/build 和既有浏览器回归全部通过。
3. 使用仓库当前 `config/agent.toml` 活动 profile、当前 `config/backend.toml`、真实 PageIndex 后端、真实
   embedding、真实 BM25、当前本地 reranker 和生产 React build，从浏览器 DOM 完成一次上传、选 scope、
   提问、研究、证据读取、答案和引用预览。
4. 真实运行的后端 trace 证明该 DOM 研究发出的请求包含两条非空且可区分的查询，响应使用
   `fusion_rerank`，并实际记录 `bm25` 与 `semantic` 两个通道。

真实模型、凭据、embedding 或 reranker 不可用时，结果只能报告为 `未知`，不能用 fake、直接 HTTP 提交、
固定响应或降低断言代替通过。

## 2. 已确认且不可变的边界

### 2.1 查询合同

- Agent `search` 同时生成 `bm25_query` 与 `semantic_query`，不新增独立 query planner、rewrite 模型或额外
  LLM 调用。
- 两个字段都是必填字符串。去除首尾空白后长度必须为 1 至 1000，不允许 `null` 或缺省。
- 两条查询允许相同。工具说明鼓励按通道特点生成互补表达，但系统不强制制造差异。
- `bm25_query` 保持字符串形状，不改成关键词数组；后端继续拥有 tokenizer、归一化、查询词频与 BM25
  计分语义。
- 不对 BM25 query token 去重，不增加 analyzer 后必须非空的额外校验，不增加显式词项权重。
- `semantic_query` 同时用于 dense retrieval 与 reranker。
- `objective`、nullable `doc_ids`、`evidence_task_ids`、冻结 scope 和 revision 语义保持不变。

### 2.2 Agent-facing HTTP 合同

- `POST /agent/search` 只接受 `bm25_query`、`semantic_query`、`levels` 和可选 `doc_ids`。
- 旧字段 `query`、`mode`、`bm25_union_top_k`、`allow_degraded` 从该请求模型中删除，额外字段由严格 schema
  拒绝。
- 不提供旧请求兼容，不把旧 `query` 自动复制到两路，也不保留迁移窗口。
- `levels`、`doc_ids` 的现有默认值、唯一性、活动文档和 revision 校验保持不变。
- 响应 DTO 不新增两路原始候选、排名、分数、数量或 overlap 统计。

### 2.3 后端执行合同

- Agent-facing `RetrievalService` 固定请求底层 `fusion`，调用方不再选择 `auto`、`bm25`、`semantic`、BM25
  union 或降级路径。
- 底层 `CandidateSearchRuntime` 保留现有单查询调用、`auto`、`bm25`、`semantic`、`fusion`、BM25 union 和
  可配置能力；本次只增加可选的 BM25 专用查询参数。
- BM25 只接收 `bm25_query`，dense 和 reranker 只接收 `semantic_query`。
- RRF、候选数、`visible_top_k`、稳定排序和 reranker candidates 继续使用当前后端配置，本次不调参。
- Agent-facing 路径固定不允许降级。BM25、dense 或当前启用的 reranker 初始化/执行失败时整个请求失败。
- 通道成功执行但零命中是合法结果；两路都零命中时返回成功的空候选。
- 当前配置下成功响应必须满足 `mode_used == "fusion_rerank"`，且 `diagnostics.channels` 同时包含
  `bm25` 与 `semantic`。
- 后端 `config/backend.toml` 中 RRF、reranker 和底层降级配置保留，不删除后端的可配置能力。

### 2.4 Agent 状态与可见性

- Agent 只消费最终 `document_hits` 与 rerank 后 `node_hits`；它不需要判断两路候选是否重复，也不接收
  分通道内部信息。
- 保留 `document_hits`、完整节点候选池、handle、continuation 和后续证据读取流程。
- 搜索结果集身份包含规范化查询对、冻结 scope 指纹和规范化有效 `doc_ids`。
- 只有查询对与有效文档集合都相同才属于重复搜索；修改任一路查询都创建新结果集。
- 新 checkpoint 必须保存查询对。旧单查询测试 checkpoint 不迁移、不恢复，也不保留兼容代码。
- 旧会话均为无价值测试数据，不做数据库或 checkpoint 数据迁移脚本。

### 2.5 非目标

- 不修改 BM25 tokenizer、索引格式、embedding 模型、FAISS、reranker 模型或文档解析。
- 不比较或调优 fusion 算法，不增加权重、top-k、fallback 或检索设置 UI。
- 不改变树导航、证据身份、引用、视觉工具、研究充分性和最终答案职责。
- 不把 PageIndex 变成答案服务，也不把 Agent 会话状态移入后端。
- 不以 Ragas 或真实数据集质量分数提升作为本次完成门槛。

## 3. 当前基线与目标改动面

### 3.1 当前主路径

```text
SearchArguments.query
  -> ResearchTools.search(query)
  -> PageIndexResearchView.search(query, doc_ids)
  -> PageIndexHTTPClient 发送 query + mode=auto + allow_degraded
  -> SearchRequestSchema / SearchRequest
  -> RetrievalService
  -> CandidateSearchRuntime.search(query)
       BM25、dense、reranker 共用 query
```

当前 `SearchResultSet` 只保存 `query`；`ResearchContext.find_result_set` 与 `create_result_set` 只用该单查询、
scope 指纹和有效文档集合生成重复搜索键。`CHECKPOINT_SCHEMA_VERSION` 当前为 `3`。

当前 `scripts/verify_agent_workspace_browser.py` 使用 `DemoManagement` 与 `DemoRunner`，适合稳定验证 React/Gateway
DOM 回归，但不会启动真实 PageIndex、真实检索器或真实研究模型，不能作为本功能的真实验收证据。

### 3.2 目标文件与职责

| 区域 | 主要文件 | 目标职责 |
| --- | --- | --- |
| Agent 工具合同 | `pageindex_agent/research/contracts.py`、`tools.py`、`prompts.py` | 暴露并校验两条查询，指导模型生成互补表达 |
| Agent 状态 | `pageindex_agent/research/state.py`、`checkpoint.py` | 以查询对保存、去重、投影和恢复搜索结果集 |
| Agent 端口/适配器 | `pageindex_agent/ports.py`、`infrastructure/pageindex_http.py` | 原样传递两条查询，不选择检索模式 |
| Agent 装配/配置 | `pageindex_agent/config.py`、`domain.py`、`application.py`、`bootstrap.py`、`config/agent.toml` | 删除无用的 Agent 侧 `allow_degraded_search` |
| 后端 API | `index_tree/api/schemas.py`、`agent_routes.py`、`domain/candidates.py` | 发布严格的新 Agent-facing 请求合同 |
| 后端服务 | `index_tree/services/retrieval_service.py` | 固定 fusion、禁止请求降级、校验完整成功路径 |
| 检索运行时 | `index_tree/infrastructure/search/candidate_pool.py` | 增加可选 lexical query，保留全部既有底层能力 |
| 文档/示例 | `docs/backend-api.md`、`examples/backend_agent_client.py` | 只展示新的稳定 HTTP 合同 |
| 自动化测试 | `tests/backend/`、`tests/pageindex_agent/` | 验证合同、通道、fusion、状态、checkpoint 和失败边界 |
| 真实验收 | `evaluation/isolation.py`、`scripts/verify_agent_workspace.ps1`、新 live browser runner | 隔离启动真实服务并从 DOM 完成研究 |

未跟踪的 `config/agent.toml.bak-opencode` 与 `docs/experiences/` 不属于改动范围，实施时不得修改、删除或加入提交。

## 4. 目标合同与数据形状

### 4.1 Agent 工具参数

`SearchArguments` 的目标业务形状为：

```python
class SearchArguments(ResearchToolArguments):
    bm25_query: str       # strip 后 1..1000
    semantic_query: str   # strip 后 1..1000
    doc_ids: list[str] | None = None
```

`ResearchToolArguments` 已有的 `objective` 和 `evidence_task_ids` 继续继承。工具 JSON schema 必须：

- 在 `required` 中包含 `objective`、`bm25_query`、`semantic_query`、`doc_ids`、`evidence_task_ids`；
- 对两个查询声明 `type=string`、`minLength=1`、`maxLength=1000`；
- 不再出现 `query`；
- 在描述中明确 BM25 查询适合术语、实体、缩写、编号和原文短语；
- 明确 semantic 查询应保留问题目标、关系和限制条件，并用于向量检索与重排；
- 说明两条查询可以相同，但应在有真实差异时互补，不得为了形式差异丢失语义。

公共 DTO 使用 Pydantic `mode="before"` 字段校验先去除首尾空白，再执行长度限制。只做字符串 trim，不做
Unicode 规范化、分词或 token 级校验。

### 4.2 Agent 到 PageIndex 端口

`PageIndexResearchView.search` 与 `PageIndexHTTPClient.search` 的目标签名等价于：

```python
def search(
    self,
    bm25_query: str,
    semantic_query: str,
    doc_ids: Sequence[str],
) -> Mapping[str, Any]: ...
```

客户端请求体固定为：

```json
{
  "bm25_query": "RAVEN-731 emergency rollback written approval",
  "semantic_query": "Who must provide which approval before an emergency production rollback?",
  "levels": ["document", "section", "node"],
  "doc_ids": ["doc_01"]
}
```

客户端不发送 `mode`、`bm25_union_top_k` 或 `allow_degraded`，构造函数也不再接收
`allow_degraded_search`。

### 4.3 后端请求与运行时

`SearchRequestSchema` 和领域 `SearchRequest` 使用两条规范化查询替换单 `query` 与调用方策略字段。
`CandidateSearchRuntime.search` 保持现有 `query` 为 semantic/默认查询，并新增一个关键字参数：

```python
search(
    query=semantic_query,
    bm25_query=bm25_query,
    mode="fusion",
    rerank=True,
    bm25_union_top_k=0,
    allow_degraded=False,
    levels=levels,
    doc_ids=doc_ids,
)
```

底层运行时处理规则：

- `bm25_query is None` 时 lexical 通道继续使用 `query`，保证现有内部调用兼容；
- 显式提供 `bm25_query` 时只替换 lexical 输入；
- semantic 通道、reranker 输入和内部响应的主 query 语义继续来自 `query`；
- 不把 `bm25_query` 加入 Agent-facing 响应，也不把它拼接进 semantic query；
- `bm25`/`semantic` 单路模式和 BM25 union 继续按原逻辑工作。

`RetrievalService` 负责固定 Agent-facing 策略。服务不得从请求读取模式或降级选项，并应把不满足以下后置条件
的“成功”视为服务错误：

- `mode_used == "fusion_rerank"`；
- `diagnostics.channels` 同时含 `bm25` 与 `semantic`；
- 没有单路 fallback 或 reranker degraded warning。

零候选不违反后置条件；reranker 在空候选时无需调用。

### 4.4 搜索结果集与 checkpoint

`SearchResultSet` 目标字段：

```python
class SearchResultSet(FrozenStateModel):
    search_result_set_id: str
    source_call_id: str
    bm25_query: str
    semantic_query: str
    scope_fingerprint: str
    effective_document_ids: list[str]
    ...  # 既有 document/node hits、分页和 warning 字段保持不变
```

重复搜索键固定为以下规范化值的稳定序列化/哈希：

```text
[
  bm25_query.strip().casefold(),
  semantic_query.strip().casefold(),
  scope_fingerprint,
  sorted(unique(effective_document_ids))
]
```

只在结果集身份层做上述字符串规范化；实际发给 PageIndex 和保存在审计上下文中的查询保留 trim 后原始大小写。
`result_set_context()` 同时投影两条查询，不再投影含义模糊的单 `query`。

checkpoint 实施要求：

- `CHECKPOINT_SCHEMA_VERSION` 从 `3` 升为 `4`；
- v4 序列化的每个搜索结果集必须包含两条查询；
- 恢复 v4 后重复搜索键、候选顺序、handle、continuation 位置保持一致；
- schema v3 和缺少任一路查询的快照直接返回 `unsupported research checkpoint schema` 或严格验证错误；
- 不增加 `query -> bm25_query/semantic_query` 的迁移函数；
- 工具 schema 版本从 `research-tools.v5` 升级，Prompt 如修改则同步升级 prompt 版本，使 protocol fingerprint
  能阻止错误恢复。

## 5. 实施切片

### 5.1 S1：扩展底层双查询 Fusion 能力，保持现有运行时兼容

#### 目标

先在不改变公开 Agent HTTP 合同的情况下，让 `CandidateSearchRuntime` 能对同一次 fusion 分别使用 lexical 与
semantic 查询，尽早验证本方案最核心的通道布线和排序假设。该切片完成后现有应用仍可按旧合同运行。

#### 实施步骤

1. 修改 `index_tree/infrastructure/search/candidate_pool.py`：
   - 为 `CandidateSearchRuntime.search` 增加可选 `bm25_query`；
   - 在入口分别得到 trim 后的 `semantic_query` 与 `lexical_query`；
   - BM25/union 只使用 `lexical_query`；
   - dense 与 reranker 继续使用 `semantic_query`；
   - 保持所有现有 mode、候选池、RRF、排序、warning 和诊断结构不变。
2. 不修改 backend TOML 或检索器构造流程。
3. 新增确定性 runtime 测试替代对象，分别记录 lexical、dense、reranker 收到的查询。

#### 必需测试

- 未传 `bm25_query` 的所有现有调用继续三处共用单 `query`，旧行为不变。
- 传入不同查询时，BM25 收到 lexical query，dense 与 reranker 收到 semantic query。
- 两路各有独有候选且有重叠候选时，最终顺序可由现有 RRF 规则复算。
- `bm25`、`semantic`、`auto` 和 BM25 union 现有模式不因新参数回归。
- BM25 一路零命中、semantic 一路零命中、两路都零命中均符合现有 fusion 成功语义。
- 通道抛错时仍产生显式 `CandidateSearchError`，不被新参数吞掉。

#### 完成条件与证据

- 新增 focused backend test 全部通过。
- 现有后端测试通过。
- diff 只扩展底层参数和使用点，不删除任何底层 mode 或配置分支。

### 5.2 S2：原子切换 Agent-facing HTTP、Agent 工具和状态合同

#### 目标

在一个可运行切片内同时切换后端公开请求、Agent HTTP 客户端、工具 schema、结果集和 checkpoint，避免出现
Agent 与后端长期不兼容的中间状态。

#### 实施步骤

1. 后端合同：
   - 在 `index_tree/api/schemas.py` 用 `bm25_query`、`semantic_query` 替换旧搜索字段；
   - 在 `index_tree/domain/candidates.py` 同步领域请求；
   - 在 `index_tree/api/agent_routes.py` 映射新 DTO，不保留旧字段兼容；
   - 保持严格 extra-forbid 与现有错误包装。
2. 后端服务：
   - 在 `index_tree/services/retrieval_service.py` 固定 `mode="fusion"`、`rerank=True`、
     `bm25_union_top_k=0`、`allow_degraded=False`；
   - 将 `semantic_query` 作为底层主 query，将 `bm25_query` 作为 lexical override；
   - 移除 `_reranker_state` 对请求级 `allow_degraded` 的依赖；
   - 校验成功路径的 mode 与 channel 后置条件，保留零命中成功。
3. Agent 工具和 Prompt：
   - 在 `pageindex_agent/research/contracts.py` 增加两条严格字段校验；
   - 在 `pageindex_agent/research/tools.py` 更新 JSON schema、描述、解析、重复检测和 `view.search` 调用；
   - 在 `pageindex_agent/research/prompts.py` 补充一次调用内生成两种表达的简短规则；
   - 更新 tool/prompt 版本，避免旧协议 checkpoint 被误恢复。
4. Agent 端口和 HTTP 适配器：
   - 修改 `pageindex_agent/ports.py` 搜索签名；
   - 修改 `pageindex_agent/infrastructure/pageindex_http.py` 的签名和请求体；
   - 删除 HTTP 客户端的 `allow_degraded_search` 构造参数与成员。
5. Agent 状态：
   - 在 `pageindex_agent/research/state.py` 用查询对替换 `SearchResultSet.query`；
   - 修改 `find_result_set`、`create_result_set`、replay event 和 `result_set_context`；
   - 保持 document matches、node candidates、handle 与 continuation 逻辑不变。
6. checkpoint：
   - 在 `pageindex_agent/research/checkpoint.py` 升级 schema 至 v4；
   - 严格序列化/恢复查询对；
   - 不迁移 v3 单查询结果集。
7. Agent 配置清理：
   - 从 `pageindex_agent/config.py`、`domain.py`、`application.py`、`bootstrap.py` 和
     `config/agent.toml` 删除 `allow_degraded_search`；
   - 不修改 `config/backend.toml`；
   - 不触碰未跟踪备份配置。

#### 必需测试

##### 后端 API 与服务

- 新请求在 HTTP 边界 trim 两条查询并传入 service。
- 缺少任一查询、空白、超过 1000 字符、非字符串或 `null` 返回 `invalid_request`。
- 旧 `query`、`mode`、`bm25_union_top_k`、`allow_degraded` 任一出现都被 extra-forbid 拒绝。
- `levels` 与 `doc_ids` 的默认、重复、空集合、未知文档和 stale revision 行为不变。
- service 总是用 `fusion`，BM25 与 dense 接收正确查询，reranker 接收 semantic query。
- BM25、dense、reranker 的未初始化与执行失败分别返回稳定公开错误，不产生单路成功。
- 一路零命中仍成功，两路零命中返回空 `document_hits`/`node_hits`。
- 成功结果为 `fusion_rerank`，channels 同时包含两路；响应无分通道候选或统计。

##### Agent 工具与 HTTP 适配器

- 工具 schema 只含新查询字段，不含旧 `query`。
- 工具模型 trim 后执行 1..1000 长度限制，两条相同查询合法。
- `PageIndexHTTPClient` 发送精确的新 JSON 形状且不发送策略字段。
- scope 全量与合法子集继续工作；scope 外、空或重复 `doc_ids` 仍失败。
- 后端返回的最终 `document_hits` 与 `node_hits` 顺序原样进入 Agent 结果集。
- Agent 上下文只显示最终候选，不出现 raw channel hits、scores、counts 或 overlap。

##### 去重、分页与恢复

- 相同规范化查询对 + 相同 scope/doc 集合命中现有结果集并返回 `duplicate_without_progress`。
- 只改变 `bm25_query`、只改变 `semantic_query` 或改变有效文档集合都会创建新结果集。
- 大小写和首尾空白只影响重复身份，不改变审计中保存的 trim 后查询。
- continuation 只分页已保存候选，不重新调用后端。
- v4 checkpoint 往返保留查询对、重复键、候选顺序、handle 和 continuation 游标。
- v3 checkpoint 与缺字段 v4 checkpoint 明确失败，不把单 query 复制到两路。
- 新研究 turn 的 protocol fingerprint 使用新的 tool/prompt 版本。

#### 完成条件与证据

- Agent 工具到 `/agent/search` 的确定性纵向测试通过。
- 后端与 Agent focused tests 全部通过。
- 使用本地 fake 通道时可以复算并断言真实 fusion 排名，而不只检查 `mode_used` 字符串。
- 应用在新合同下可以启动，OpenAPI 只显示新请求形状。

### 5.3 S3：同步文档、示例与统一回归入口

#### 目标

消除仓库中对旧 Agent-facing 搜索合同的剩余引用，并把确定性回归纳入现有统一验证。

#### 实施步骤

1. 更新 `docs/backend-api.md`：
   - 检索请求示例改为双查询；
   - 明确 fixed fusion、semantic reranker、失败不降级和零命中语义；
   - 删除 Agent-facing BM25 union 与显式降级请求说明；
   - 说明底层后端仍保留相关内部能力，稳定 HTTP 合同不再暴露。
2. 更新 `examples/backend_agent_client.py`，要求调用者明确提供两条查询或在示例层构造清晰的双查询参数；
   不在后端客户端中静默复制。
3. 更新所有测试 fixture、fake PageIndex view 和快照，响应成功 mode 使用 `fusion_rerank`，但不新增 Agent
   不需要的 channel 数据。
4. 更新 `scripts/verify_agent_workspace.ps1` 的测试范围，确保新增 backend/Agent tests 被现有命令覆盖。
5. 搜索并消除生产代码、正式文档和受版本控制示例中的旧请求字段；不处理未跟踪备份文件。

#### 必需回归

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"
$env:RUF_CACHE_DIR = ".local/runtime/ruff-cache"
$env:PYTEST_ADDOPTS = "--basetemp=.local/runtime/pytest/dual-query-fusion -p no:cacheprovider"

uv run --frozen --no-sync ruff check index_tree pageindex_agent pageindex_environment tests
uv run --frozen --no-sync pytest tests/backend tests/pageindex_agent -q
```

前端与既有 deterministic browser 回归：

```powershell
pwsh -File .\scripts\verify_agent_workspace.ps1 -Reset
```

这里的既有 browser stage 仍然是 fake runner，只用于保护 UI、Gateway、SSE、暂停/恢复、引用面板和响应式布局；
不得把它记录为真实检索验收。

#### 完成条件与证据

- Ruff、全部 backend/Agent pytest、前端 typecheck/build 和既有 deterministic browser 全部通过。
- `docs/backend-api.md`、OpenAPI 和示例请求形状一致。
- 受版本控制文件中不再有 Agent-facing 旧字段用法；后端底层能力与配置引用除外。

### 5.4 S4：使用当前真实配置执行生产前端 DOM 完整研究

#### 目标

从最终用户可操作的最高接缝证明：当前活动研究模型能够生成查询对，真实 PageIndex 后端按两条查询执行
fixed fusion，Agent 能继续读取证据并在生产 React UI 中完成带引用答案。

#### 5.4.1 验收 runner 设计

新增 `scripts/verify_agent_dual_query_fusion_browser.py`，并通过
`scripts/verify_agent_workspace.ps1 -LiveResearchBrowser` 纳入统一验证。它与现有 fake browser runner 分离，
文件名、日志和报告均明确包含 `live`/`dual-query-fusion`，防止证据混淆。

runner 必须：

- 使用 `evaluation/isolation.py::IsolatedServices` 启动真实 backend 与 gateway；
- 对隔离 helper 做最小通用化：允许指定 `.local` 目录 namespace、生产 frontend root、是否启用 debug session；
  Ragas 现有调用使用默认值，行为不变；
- 复制当前 `config/agent.toml`，只覆盖隔离所必需的 PageIndex URL、Agent SQLite、workspace、session DB 和
  frontend build 路径；
- 不覆盖 `active_profile`，因此实际使用当前 `opencode-deepseek-v4-flash` 或运行时当前配置值；
- 继承 `.env.local`/进程中该 profile 声明的真实 credential，不打印密钥；
- 使用当前 `config/backend.toml`，真实初始化 embedding、BM25 与
  `Qwen/Qwen3-Reranker-0.6B`；
- 选择空闲 localhost 端口，不终止用户已有的 8000/8501 服务；
- 无论成功、失败、超时或 Playwright 异常都在 `finally` 中关闭浏览器和两个服务进程。

建议目录：

```text
.local/scratch/agent-dual-query-fusion/<run_id>/
  workspace/
  agent.db
  sessions.sqlite3
  fixture.md
  agent.toml

.local/runtime/agent-dual-query-fusion/<run_id>/
  backend.log
  gateway.log
  pid_registry.json

.local/artifacts/agent-dual-query-fusion/<run_id>/
  report.json
  final-answer.png
  citation-preview.png
  failure.png                 # 仅失败时
```

报告只保存经过清理的状态、查询长度/值、mode、channels、引用 locator、端口、配置 profile 名称和产物路径。
不得复制 API key、Authorization header、完整模型请求、无关会话内容或索引正文。原始 backend session DB 保留在
忽略的 scratch 目录，不能提交。

#### 5.4.2 受控文档与问题

新增一份小型、确定性的 Markdown fixture，例如
`tests/fixtures/agent_dual_query_fusion_research.md`。文档应包含：

- 唯一标识符 `RAVEN-731`；
- 与标识符同段的明确事实，例如“紧急生产回滚前，release manager 必须取得 compliance lead 的书面批准”；
- 至少两个语义相近但答案不同的干扰段落；
- 清晰标题与行边界，使 PageIndex 能创建多个 section/node 候选并生成 Markdown 行引用。

浏览器提交的问题固定为：

```text
根据 RAVEN-731，在紧急生产回滚前，谁必须取得谁的哪种批准？
```

该场景同时给模型精确标识符和完整语义目标，预期 BM25 查询保留 `RAVEN-731` 等词项，semantic query 保留完整
关系问题。两条查询允许相同是产品合同，但本次真实证明必须观察到非空且可区分的字符串；若活动模型在该场景仍
生成相同字符串，只能判为 `部分通过`，因为运行没有证明双输入实际走了不同内容。

#### 5.4.3 DOM 操作步骤

除启动、trace 审计和进程清理外，所有用户操作与公开结果检查必须通过 Playwright DOM 完成：

1. 打开隔离 gateway 的生产 React 页面，等待 `.empty-workspace`。
2. 通过 `.empty-workspace .primary-button` 创建/进入会话。
3. 通过 `input[type="file"]` 上传 fixture；不得调用 `/documents` 或 Gateway upload API 代替。
4. 等待文档行出现并确认上传完成。
5. 点击 `.scope-button`，通过 `.scope-option input[type="checkbox"]` 选中刚上传文档。
6. 确认页面显示 `1 个文档已纳入范围`。
7. 在 `textarea[aria-label="研究问题"]` 填入固定问题并用 UI 支持的键盘操作提交。
8. 等待 `.turn-chapter .progress-strip` 和真实 SSE 进度。
9. 等待 Trace 中出现 `search`，随后出现 `read_text` 或等价真实证据读取动作。
10. 等待 `.answer-body` 渲染非空答案并进入 completed 状态。
11. 断言答案同时包含 release manager、compliance lead 和书面批准三项事实语义。
12. 断言至少有一个 `.citation-button`，点击该引用。
13. 等待 `.source-preview`，断言文档名、当前 revision、合法行范围和引用正文包含目标事实。
14. 截取最终答案与引用预览截图。

禁止使用直接 HTTP 创建会话、设置 scope、提交 turn、轮询完成或读取 citation preview 来替代上述 DOM 步骤。

#### 5.4.4 浏览器公开断言

- 无未允许的 console error、page error、request failure 或 HTTP 4xx/5xx。
- 真实 SSE 进度可见，turn 最终完成，不处于 paused/failed/interrupted。
- `.answer-body` 非空且与 fixture 事实一致，不接受只复述问题或无证据猜测。
- Trace 至少含一次 `search` 和一次产生可引用观察的 evidence read。
- 至少一个 citation 属于当前上传文档，`availability == current`。
- citation preview 通过 DOM 打开，并显示正确 Markdown 行文本。
- 页面没有因长时间研究、Trace 或引用面板出现阻断性 DOM 错误。

#### 5.4.5 后端内部证明

DOM run 完成后，runner 可以只读隔离 backend session trace 或 debug endpoint，定位该 turn 的
`POST /agent/search` 请求和响应。该步骤只用于证明内部合同，不得代替 DOM 用户流程。

必须断言并写入 sanitized report：

- 请求存在且仅使用新字段；
- `bm25_query.strip()` 与 `semantic_query.strip()` 都非空、长度不超过 1000；
- 两条查询在本场景中不相同；
- 请求没有 `query`、`mode`、`bm25_union_top_k`、`allow_degraded`；
- 响应 `mode_used == "fusion_rerank"`；
- `diagnostics.channels` 同时包含 `bm25` 与 `semantic`；
- warnings 中没有 fallback、degraded 或单路成功；
- Agent 最终使用的 citation doc/revision 属于该搜索 scope。

为避免只验证响应标签，自动化合同测试仍负责用记录型通道替代对象证明两条值进入正确实现；真实 DOM run 负责
证明当前完整技术栈在现有配置下实际可用。二者缺一不可。

#### 5.4.6 超时、重试与结果分类

- backend 启动超时建议 300 秒，允许首次加载本地 reranker/embedding；gateway 启动超时 90 秒。
- 单次真实研究超时建议 10 分钟，不增加无界轮询。
- 服务启动可以因瞬时端口占用重新分配一次端口；研究 turn 不自动重放，避免产生重复付费模型调用和混淆 trace。
- 缺少 credential、provider 失败、模型不支持工具、embedding/reranker 缺失或服务持续无法启动：`未知`。
- 请求仍为单 query、模式可由 Agent 选择、任一路静默降级、reranker 用错 query：`失败`。
- 双查询 fixed fusion 成功但模型生成两条相同查询，或答案完成但 citation preview 未通过：`部分通过`。
- 全部 DOM、trace、自动化和统一回归门禁通过：`通过`。

#### 5.4.7 统一真实验收命令

在实现完成后执行：

```powershell
$env:PLAYWRIGHT_BROWSERS_PATH = ".local/runtime/playwright-browsers"
pwsh -File .\scripts\verify_agent_workspace.ps1 -Reset -LiveResearchBrowser
```

`-LiveResearchBrowser` 必须复用该次 frontend build，并在 deterministic browser 后运行新的真实 DOM stage。任何
stage 非零退出都使统一命令失败。没有成功 report 与两张成功截图时，不得宣布功能完成。

## 6. 文件级改动清单

### 6.1 生产代码

- `index_tree/infrastructure/search/candidate_pool.py`
  - 新增可选 `bm25_query`，拆分 lexical/semantic/reranker 输入。
- `index_tree/domain/candidates.py`
  - Agent 搜索领域请求替换为双查询，删除请求级策略字段。
- `index_tree/api/schemas.py`
  - 发布严格双查询 HTTP schema 与 trim/长度校验。
- `index_tree/api/agent_routes.py`
  - 映射新请求字段，保持响应和错误包装。
- `index_tree/services/retrieval_service.py`
  - 固定 fusion/rerank/no-degrade，并校验成功 mode/channels。
- `pageindex_agent/research/contracts.py`
  - `SearchArguments` 使用双查询。
- `pageindex_agent/research/tools.py`
  - 更新工具 schema、描述、解析、重复判断和 PageIndex 调用。
- `pageindex_agent/research/prompts.py`
  - 添加通道查询生成指导。
- `pageindex_agent/research/state.py`
  - 结果集、key、context 和 replay 保存查询对，升级工具/Prompt 版本。
- `pageindex_agent/research/checkpoint.py`
  - schema v4，严格保存/恢复查询对，拒绝 v3。
- `pageindex_agent/ports.py`
  - 更新 PageIndex research port 签名。
- `pageindex_agent/infrastructure/pageindex_http.py`
  - 发送新请求，删除 Agent 侧降级字段。
- `pageindex_agent/config.py`、`domain.py`、`application.py`、`bootstrap.py`
  - 删除无剩余用途的 `allow_degraded_search` 传递链。
- `config/agent.toml`
  - 删除该 Agent 侧 runtime 配置项。

### 6.2 测试与验收基础设施

- `tests/backend/test_dual_query_fusion_search.py`（新增）
  - runtime、service、HTTP 合同和失败/零命中测试。
- `tests/pageindex_agent/test_pageindex_http.py`
  - 新请求序列化与旧字段消失。
- `tests/pageindex_agent/test_scope_result_set_checkpoint.py`
  - 查询对去重、分页、v4 round-trip 与 v3 拒绝。
- `tests/pageindex_agent/test_research_loop.py`
  - 工具调用、结果集与真实 Agent 可见输出更新。
- `tests/pageindex_agent/test_prompt_contract.py`
  - 工具/Prompt 版本和双查询指导。
- `tests/pageindex_agent/test_environment_config.py` 及受影响配置测试
  - 删除 Agent 侧降级选项后的严格配置行为。
- 其余包含 fake `search` 签名或单 `query` fixture 的 Agent tests
  - 机械更新为新端口，不改变测试目标。
- `tests/evaluation/test_isolation.py`
  - 通用 namespace、frontend root、debug session 和清理行为。
- `tests/fixtures/agent_dual_query_fusion_research.md`（新增）
  - 真实 DOM 验收 fixture。
- `scripts/verify_agent_dual_query_fusion_browser.py`（新增）
  - 当前配置、真实服务、生产 build、DOM 完整研究与 trace 审计。
- `scripts/verify_agent_workspace.ps1`
  - 增加 `-LiveResearchBrowser` stage。
- `evaluation/isolation.py`
  - 为 live browser runner 提供最小可复用隔离参数，保持 Ragas 默认行为。

### 6.3 文档与示例

- `docs/backend-api.md`
  - 更新稳定 Agent-facing 合同。
- `examples/backend_agent_client.py`
  - 更新调用参数与请求体。
- 本 Plan 与对应 Spec
  - 实施过程中只在确有已确认决策变化时更新；不能用 Plan 自行改变 Spec。

## 7. 测试矩阵

| 层级 | 场景 | 关键断言 | 替代/真实边界 |
| --- | --- | --- | --- |
| DTO | 两条合法、相同、空白、超长、错误类型 | trim 后 1..1000；相同合法 | 纯确定性 |
| HTTP | 新字段与旧额外字段 | 新字段通过，旧字段全部拒绝 | FastAPI test client |
| Runtime | 不同 lexical/semantic 输入 | BM25、dense、reranker 收到正确值 | 记录型通道替代 |
| Fusion | 独有 + 重叠候选 | 排名按现有 RRF 可复算 | 确定性候选 |
| Failure | BM25/dense/reranker 各自失败 | 整体失败，无 fallback/degrade | 故障注入替代 |
| Empty | 单路/双路零命中 | 合法成功，空结果不误判故障 | 确定性候选 |
| Agent port | 请求序列化 | 不发送 mode/union/degrade | MockTransport |
| Scope | null/子集/非法 doc_ids | 权限与 revision 语义不变 | 现有 fake PageIndex |
| Result set | 查询对去重 | 任一路改变即新结果集 | 纯状态测试 |
| Checkpoint | v4 round-trip、v3 拒绝 | 查询对、分页、handle 可复现 | SQLite/checkpoint fake |
| Response | Agent 可见上下文 | 只含最终 document/node 候选 | 现有 research loop fake |
| Docs/OpenAPI | 请求形状 | 只展示双查询 fixed fusion | 快照/结构检查 |
| UI 回归 | 现有 workspace browser | React/Gateway/SSE/引用布局无回归 | DemoRunner，非真实检索 |
| Live DOM | 上传到引用预览完整研究 | 当前 profile + 真实检索 + fusion_rerank | 全部真实 |
| Live trace | 后端请求/响应审计 | 双查询可区分、两通道、无降级 | 真实 session trace |

## 8. 实施顺序与提交建议

按以下顺序开发，每一步保持工作区可验证：

1. S1：底层 optional BM25 query + deterministic runtime tests。
2. S2：在同一工作阶段原子修改后端 HTTP、Agent client/tool/state/checkpoint，并立即跑 focused tests。
3. S3：更新全部 fixtures、配置、文档、示例，跑完整 deterministic verification。
4. S4：增加隔离 live runner，先用 preflight 验证配置/凭据，再执行一次真实 DOM 研究。
5. 审核 sanitized report、截图、backend/gateway logs 和 Git status；清理 disposable scratch，保留验收产物。

如需分提交，建议按可独立理解的行为提交：

1. `feat: support channel-specific fusion queries`
2. `feat: switch agent search to dual-query fixed fusion`
3. `test: add live DOM dual-query fusion verification`
4. `docs: publish dual-query fixed fusion contract`

不要求为了提交拆分制造长期不可运行的中间 commit；S2 可以作为一个原子提交。

## 9. 风险与停止条件

### 9.1 主要风险

- 活动模型可能机械复制两条查询。合同允许，但会降低真实 Demo 对双查询价值的证明强度。
- 首次加载 Hugging Face reranker 或 embedding 可能耗时，且本地模型缓存/GPU 状态会影响启动。
- strict HTTP 破坏性变更会使任何遗漏的旧客户端立即失败，因此必须全仓库检查正式调用点。
- checkpoint schema 升级会使旧测试会话不可恢复；这是已确认行为，测试不能重新引入迁移。
- debug session 保存原始内容；验收报告必须脱敏，数据库只能留在 Git 忽略的 `.local/scratch`。
- live runner 若复用默认端口或默认 Agent DB 会污染用户现有环境，因此隔离和清理是硬要求。

### 9.2 必须暂停并请求判断的情况

- 实现需要删除底层 `auto`/单路/BM25 union/降级能力，而不是只固定 Agent-facing service。
- 当前 runtime 无法在不改变 RRF、候选池或 reranker 语义的情况下接受双查询。
- PageIndex 必须暴露分通道候选给 Agent 才能继续工作。
- 当前活动模型不支持一次工具调用输出两个必填查询，且需要新增 planner/rewrite LLM。
- 真实 DOM 主路径必须改成直接 API 提交、fake model 或 fake PageIndex 才能运行。
- 需要修改已确认的查询必填、失败不降级、旧 checkpoint 不兼容或完成门禁。

这些情况都涉及已确认边界，不能在实现中自行降级或扩展范围。

## 10. 完成定义与交付记录

### 通过

- S1-S4 全部完成；
- 自动化证明两条查询分别进入正确通道并进行真实 RRF fusion；
- HTTP/Agent/checkpoint 合同完整切换且旧字段被拒绝；
- 完整 deterministic verification 通过；
- 当前真实配置的生产前端 DOM 研究通过，答案、引用预览和 sanitized trace 证据齐全；
- `report.json` 记录 `fusion_rerank`、两个通道、不同的非空查询且无降级 warning。

### 部分通过

- 自动化和 fixed fusion 主路径通过，但真实模型生成相同查询，或 DOM 答案/引用预览有一项未完成。
- 必须明确缺失证据，不能声称已证明完整真实使用场景。

### 失败

- 两路仍共用错误查询；Agent 仍能选择模式；通道/reranker 失败后静默返回低质量结果；checkpoint 丢失查询对；
  或真实响应并非 `fusion_rerank`。

### 未知

- 当前 credential、provider、embedding、reranker 或本地服务基础设施持续不可用，无法执行真实技术栈。
- 必须保留失败日志和 preflight 结论，不得用替代实现宣布成功。

最终实施报告至少列出：

- 实际修改文件；
- focused 与完整验证命令及退出状态；
- live run ID、当前 active profile、隔离端口和产物目录；
- sanitized 双查询、`mode_used`、channels、warning 摘要；
- 答案与 citation locator 摘要；
- `通过`、`部分通过`、`失败` 或 `未知` 结论；
- 未解决限制和未提交的用户文件。

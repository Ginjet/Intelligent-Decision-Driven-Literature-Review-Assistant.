# PageIndex 后端 HTTP 接口

该接口提供同步文档管理，以及面向 Agent 的检索、导航和证据读取能力。它是文档身份与
证据服务：调用方 Agent 负责保存任务状态、判断证据是否充分、选择树检索策略并生成最终答案。

后端**不提供**答案生成端点。检索不支持 `tree` 模式；有效模式为 `auto`、`semantic`、
`bm25` 和 `fusion`。

本文档定义 Agent 与后端之间的稳定集成边界。客户端只需依赖 HTTP 接口、JSON 请求与响应
结构、绑定文档版本的引用，以及下文说明的状态和错误语义。仓库中的正式 Agent 界面由
`pageindex_agent` 单独实现，不属于后端契约。其他 Agent 可以使用自己的配置、模型协议、
状态表示、引用格式和传输客户端。

## Agent 集成契约

后端提供身份、候选导航和证据访问能力。调用方 Agent 仍负责问题状态、检索策略、证据充分性、
可选的视觉模型调用、答案生成和最终引用策略。

最小文档问答流程如下：

1. 使用用户查询调用 `POST /agent/search`。返回的文档和节点命中仅作为导航候选，不能视为
   证据正文。
2. 按需调用描述或树端点，选择并细化绑定文档版本的 `NodeRef`。这些响应同样属于导航数据。
3. 对选定节点调用 `POST /agent/evidence/refs`，取得具体的行、页或资产引用。
4. 根据文档类型和任务需要，通过 `/agent/evidence/lines`、`/agent/evidence/pages`、
   `/agent/evidence/assets` 或 `/agent/evidence/rendered-pages` 读取实际证据。
5. 维护 Agent 自有状态，判断观察结果是否充分，并生成答案或继续导航。只有 Agent 能决定任务
   何时完成。
6. 如果响应报告 `stale_revision`，丢弃受影响的旧引用，重新读取当前 `DocumentRef` 或执行检索，
   再构造新的引用。

`GET /agent/documents`、文档描述、树根节点、节点向导、完整树读取、页面渲染和提取资产都属于
可选能力。新的 Agent 可以采用更精简或不同的导航策略，同时遵守相同的引用和证据规则。
批量端点保持输入顺序，并为每一项暴露独立错误；客户端既可使用批量请求，也可逐项请求。

后端不要求特定 LLM、提示词格式、工具注册表、会话重放格式、研究轨迹格式或 Agent 调度器，
也不要求调用方串行或并行执行请求。是否批处理、并行、重试或限制工作量，属于调用方的资源与
一致性策略；后端契约只规定每个 HTTP 请求的行为及文档化的批量语义。

## 启动本地服务

安装锁定环境、选择持久化工作区，然后启动 FastAPI 工厂：

```powershell
uv sync --frozen
$env:PAGEINDEX_WORKSPACE = "workspace"
uv run uvicorn index_tree.api.app:create_app --factory --host 127.0.0.1 --port 8000
```

`PAGEINDEX_WORKSPACE` 未设置或为空时默认为 `workspace`。后端从 `config/backend.toml`
和选定的 `.env.local` 读取配置，进程环境变量覆盖 dotenv 文件。服务为该工作区创建一个
共享运行时，并在关闭时释放它。

应用在接受请求前会预检已配置的重排器。当 `PAGEINDEX_RERANKER_REQUIRED=true` 时，模型或
运行时初始化失败会中止启动，原始失败信息会记录在服务日志中。除非前方已经部署身份验证和
TLS 层，否则应始终绑定到 `127.0.0.1`；该本地接口本身不实现身份验证。对外暴露服务前请阅读
仓库的[安全策略](../SECURITY.md)。

下文使用的基础地址为 `http://127.0.0.1:8000`。交互式 OpenAPI 文档位于 `/docs`，
接口模式位于 `/openapi.json`。

## 身份与文档版本规则

每次读取都使用不可变引用。常见引用结构如下：

```json
{
  "doc_id": "doc_01",
  "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
}
```

```json
{
  "doc_id": "doc_01",
  "node_id": "0001",
  "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
}
```

页面引用增加 `physical_page`；Markdown 行范围引用增加 `start_line` 和 `end_line`；
提取资产引用增加稳定的 `asset_id`。

更新文档时会保留 `doc_id`，但可能发布新的 `document_revision`。此前文档版本中的所有
`NodeRef`、`PageRef`、`LineRangeRef` 和 `ExtractedAssetRef` 随即过期。使用过期引用的
顶层请求返回 HTTP `409` 和错误码 `stale_revision`。不要把新文档版本直接复制进旧引用；
应重新列举当前 `DocumentRef` 或重新检索，再派生新的证据引用。

重新上传字节完全相同的内容会返回 `changed: false`，并保留当前文档版本。

## 端点概览

### 管理端点

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| `POST` | `/documents` | 添加 PDF 或 Markdown 文档 |
| `PUT` | `/documents/{doc_id}` | 在保持文档 ID 不变的前提下替换当前内容 |
| `DELETE` | `/documents/{doc_id}` | 删除文档及其派生索引 |
| `GET` | `/documents` | 列举管理描述 |

### Agent 端点

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| `POST` | `/agent/search` | 获取排序后的文档与节点身份 |
| `GET` | `/agent/documents` | 列举当前 `DocumentRef` |
| `POST` | `/agent/documents/descriptors` | 将 `DocumentRef` 解析为描述 |
| `POST` | `/agent/nodes/descriptors` | 将 `NodeRef` 解析为安全摘要和直接视觉定位信息 |
| `POST` | `/agent/tree/roots` | 列举一份文档的根节点 ID |
| `POST` | `/agent/tree/node-guide` | 读取一跳范围内的父节点、当前节点和子节点摘要 |
| `POST` | `/agent/tree` | 仅在符合 token 预算时读取完整树 |
| `POST` | `/agent/evidence/refs` | 将 `NodeRef` 解析为页、资产或行引用 |
| `POST` | `/agent/evidence/lines` | 读取 Markdown 行范围 |
| `POST` | `/agent/evidence/pages` | 读取解析后的 PDF 页面证据 |
| `POST` | `/agent/evidence/assets` | 以 base64 读取提取的 PDF 资产 |
| `POST` | `/agent/evidence/rendered-pages` | 将 PDF 页面渲染为 base64 PNG |
| `GET` | `/agent/documents/{doc_id}/source` | 读取绑定文档版本的原始 PDF 字节 |

两个文档列表端点有意采用不同语义：`/documents` 返回供操作者使用的描述，
`/agent/documents` 只返回供 Agent 工作流使用的版本化 `DocumentRef`。

## 本地会话可观测性

后端在启动服务时所用项目目录下的 `.local/runtime/sessions.sqlite3` 中尽力记录事件时间线。
该数据库属于本地运行状态，并被 Git 忽略。默认情况下，每个 HTTP 请求都会获得自动生成的
会话 ID。若要把多次 Agent 请求关联到同一会话，应在每次请求中发送相同的
`X-PageIndex-Session-ID`，并可为每个轮次附带 `X-PageIndex-Turn-ID`。后端会在响应头中
返回生成或接收的会话 ID 和请求 ID。

时间线保存原始请求体、响应体、请求路径、状态码、耗时、错误详情和内部事件。JSON 与文本正文
直接保存在事件 JSON 中，二进制正文以 base64 保存。后端解析器的 LLM 事件会保存完整的模型
输入消息、提示词、重试信息和响应。为满足个人本地调试需要，这些内容有意不做脱敏，因此数据库
可能快速增长，并可能包含凭据或私有内容。

该文件与正式 Agent 的会话数据库 `.local/runtime/agent/agent.db` 相互独立。后者保存会话、
轮次、消息、进度、结果和引用，其路径由 `config/agent.toml` 中的 `[storage].sqlite_path` 配置。

仅在本地调试时，才应在启动服务前设置 `PAGEINDEX_DEBUG_SESSIONS=true`。这会启用以下只读端点：

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| `GET` | `/debug/sessions` | 列举最近的会话 |
| `GET` | `/debug/sessions/{session_id}` | 读取一条会话时间线 |

启用这些端点时必须保持服务绑定到 localhost。可以通过 `PAGEINDEX_SESSION_DB` 指定自定义
数据库路径；不再需要已捕获内容时，应手动删除数据库。

## 文档管理

上传使用 `multipart/form-data`，必须包含 `file` 字段，可选包含 `mode` 字段。
`mode` 默认为 `auto`，也可设为 `pdf` 或 `md`。文件名必须以 `.pdf`、`.md`
或 `.markdown` 结尾，显式指定的模式必须与文件名匹配。

添加文档：

```powershell
curl.exe -sS -X POST http://127.0.0.1:8000/documents `
  -F "file=@/path/to/example.md" `
  -F "mode=auto"
```

添加成功时返回 HTTP `201`：

```json
{
  "action": "add",
  "doc_id": "doc_01",
  "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  "document_type": "md",
  "doc_name": "example.md",
  "changed": true,
  "previous_revision": null
}
```

在不改变 `doc_id` 的前提下替换当前内容：

```powershell
curl.exe -sS -X PUT http://127.0.0.1:8000/documents/doc_01 `
  -F "file=@/path/to/replacement.md" `
  -F "mode=md"
```

使用可选的十进制游标和正整数限制值列举描述：

```powershell
curl.exe -sS "http://127.0.0.1:8000/documents?limit=50"
```

```json
{
  "documents": [
    {
      "doc_id": "doc_01",
      "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "document_type": "md",
      "doc_name": "example.md",
      "doc_description": "示例文档",
      "line_count": 120
    }
  ],
  "next_cursor": null
}
```

删除当前文档：

```powershell
curl.exe -sS -X DELETE http://127.0.0.1:8000/documents/doc_01
```

文档变更操作均为同步执行。成功响应表示文档、目录和派生索引已一同发布；
准备过程失败时，不会暴露只更新了一部分的文档。

## 检索

`POST /agent/search` 接受以下请求：

```json
{
  "query": "哪些条款规定了报告期限？",
  "levels": ["document", "section", "node"],
  "doc_ids": ["doc_01"],
  "mode": "auto",
  "bm25_union_top_k": 0,
  "allow_degraded": false
}
```

`query` 为必填项。除 `doc_ids` 默认包含所有当前文档外，其他字段默认值如上所示。
`levels` 和 `doc_ids` 不得包含重复值。

响应包含排序后的身份，而不是证据正文或答案：

```json
{
  "mode_used": "semantic_rerank",
  "visible_top_k": 10,
  "candidate_pool_size": 1,
  "document_hits": [
    {
      "doc_id": "doc_01",
      "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "match_level": "document",
      "rank": 1
    }
  ],
  "node_hits": [
    {
      "doc_id": "doc_01",
      "node_id": "0001",
      "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "match_level": "section",
      "rank": 1,
      "retrieval_rank": 3,
      "reranker_score": 0.91
    }
  ],
  "warnings": [],
  "diagnostics": {
    "requested_levels": ["document", "section", "node"],
    "channels": ["semantic"],
    "bm25_union": {
      "requested_top_k": 0,
      "used": false,
      "semantic_pool_preserved": true
    },
    "reranker": {
      "requested": true,
      "used": true
    }
  }
}
```

`visible_top_k` 是建议首先读取的证据候选前缀。`node_hits` 包含完整的安全候选池，
因此 Agent 无需重新检索，即可将阅读范围从前 10 项扩展到 15 项、30 项或完整候选池。
必须始终读取响应中的 `mode_used`、`warnings` 和诊断信息，不能根据请求模式推断实际执行路径。

### BM25 并集

`bm25_union_top_k` 用于控制常规 `auto` 或 `semantic` 检索的候选扩展：

- `0` 保留健康的语义 K40 候选池，不执行 BM25 并集。
- `N > 0` 追加不在语义 K40 中的 BM25 Top-N 节点，按 `NodeRef` 去重，
  保留所有语义候选，并对完整并集重新排序。
- 正数值要求 `levels` 中包含 `section` 或 `node`，且不能与 `bm25` 或 `fusion` 模式同时使用。
- 当 `auto` 模式中语义检索不可用时，该选项不会禁用已配置的 BM25 回退。

并集检索请求示例：

```json
{
  "query": "终止通知期限",
  "levels": ["section", "node"],
  "mode": "auto",
  "bm25_union_top_k": 15,
  "allow_degraded": false
}
```

### 显式降级

重排器属于常规质量路径。当它不可用时，`allow_degraded: false` 会返回服务错误，
而不会静默返回质量较低的排序。只有在调用方接受原始候选顺序时，才应设置
`allow_degraded: true`：

```json
{
  "query": "终止通知期限",
  "levels": ["section", "node"],
  "mode": "auto",
  "bm25_union_top_k": 0,
  "allow_degraded": true
}
```

降级成功时，`mode_used` 会使用 `semantic_degraded` 或 `bm25_fallback_degraded`
等值，并包含重排器警告。允许降级不会把任意检索失败转换为成功。

## 发现与导航

列举当前引用：

```http
GET /agent/documents?limit=50
```

```json
{
  "documents": [
    {
      "doc_id": "doc_01",
      "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    }
  ],
  "next_cursor": null
}
```

按请求顺序解析文档描述：

```http
POST /agent/documents/descriptors
Content-Type: application/json
```

```json
{
  "document_refs": [
    {
      "doc_id": "doc_01",
      "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    }
  ]
}
```

解析节点描述时，使用相同结构调用 `POST /agent/nodes/descriptors`，将引用放入
`node_refs` 字段，并在每个引用中增加 `node_id`。当节点直接拥有解析器提取的视觉内容时，
它的描述还会包含紧凑的 `visual_items`。每项包含稳定的视觉 ID、类型、物理页码、图注或表格标题，
以及可选的提取资产 ID。这些只是供 Agent 检查的候选定位信息，不是证据或引用。

列举根节点：

```json
{
  "document_ref": {
    "doc_id": "doc_01",
    "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
  },
  "cursor": null,
  "limit": 50
}
```

将该请求体发送到 `POST /agent/tree/roots`，响应会返回 `root_node_ids`。对任意感兴趣的
节点，可将 `NodeRef` 与可选的子节点游标和限制值发送到 `POST /agent/tree/node-guide`：

```json
{
  "node_ref": {
    "doc_id": "doc_01",
    "node_id": "0004",
    "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
  },
  "cursor": null,
  "limit": 50
}
```

响应是一次原子读取，包含直接父节点、当前节点和当前页的直接子节点：

```json
{
  "doc_id": "doc_01",
  "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  "parent": {
    "node_id": "0001",
    "summary": "父节点文本摘要",
    "visual_summary": "父节点视觉摘要"
  },
  "node": {
    "node_id": "0004",
    "summary": "当前节点文本摘要"
  },
  "children": [
    {
      "node_id": "0005",
      "summary": "子节点文本摘要"
    }
  ],
  "next_cursor": null
}
```

每个向导项都精确包含 `node_id`、`summary`，并在有数据时包含 `visual_summary`。
缺失的文本摘要返回 `""`，缺失的视觉摘要则省略该字段。文档身份只出现在顶层。根节点使用
`parent: null`，叶节点使用 `children: []`。

分页只作用于 `children`；每一页都会返回 `parent` 和 `node`。游标超出子节点列表时，
请求仍会成功，但返回空列表和 `next_cursor: null`。非十进制字符串游标返回
`invalid_cursor`，非正整数限制值返回 `invalid_limit`，输入类型错误返回 `invalid_request`。

若要向上移动，可根据顶层身份和 `parent.node_id` 构造新的、绑定文档版本的 `NodeRef`。
对该父节点读取向导后，可看到包含兄弟节点在内的所有直接子节点。选择继续跟随哪种关系，
仍是调用方 Agent 的责任。

`POST /agent/tree` 是一个受预算限制的便捷读取端点：

```json
{
  "document_ref": {
    "doc_id": "doc_01",
    "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
  },
  "token_budget": 4000
}
```

当整棵树符合预算时，响应包含 `requires_navigation: false` 和 `tree`。当它超出预算时，
响应包含 `requires_navigation: true` 和 `estimated_tokens`，省略 `tree`，并提供 `root_nodes`。
每个根节点项都包含选择导航路径所需的 `node_id`、标题、摘要和 `has_children`，文档身份仍位于响应顶层。
使用该身份和选定的根 `node_id` 构造 `NodeRef`，然后通过节点向导继续导航。
后端永远不会代替 Agent 执行树检索策略。

## 证据读取

首先通过 `POST /agent/evidence/refs` 解析选定的 `NodeRef`：

```json
{
  "node_refs": [
    {
      "doc_id": "doc_01",
      "node_id": "0001",
      "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    }
  ]
}
```

Markdown 节点返回 `line_range`。使用 `POST /agent/evidence/lines` 读取一个或多个行范围：

```json
{
  "line_range_refs": [
    {
      "doc_id": "doc_01",
      "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "start_line": 20,
      "end_line": 45
    }
  ]
}
```

PDF 节点返回 `page_refs` 和 `extracted_asset_refs`。使用 `POST /agent/evidence/pages`
读取解析后的页面；`include` 接受 `text`、`blocks` 和 `assets` 中不重复的子集：

```json
{
  "page_refs": [
    {
      "doc_id": "doc_01",
      "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "physical_page": 3
    }
  ],
  "include": ["text", "blocks", "assets"]
}
```

使用 `POST /agent/evidence/assets` 读取提取资产的字节：

```json
{
  "asset_refs": [
    {
      "doc_id": "doc_01",
      "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "asset_id": "asset-0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    }
  ]
}
```

成功结果包含 `media_type`、安全元数据和 `data_base64`，永远不会暴露源路径。若要为 Agent
控制的 VLM 工作流取得视觉页面，将 `PageRef` 发送到 `POST /agent/evidence/rendered-pages`：

```json
{
  "page_refs": [
    {
      "doc_id": "doc_01",
      "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "physical_page": 3
    }
  ]
}
```

渲染页面使用固定的 `png@200dpi` 配置生成 PNG，并在 `data_base64` 中返回图像字节。
是否调用 VLM、检查相邻页面，或把某条观察接受为最终证据，仍由 Agent 决定。

在浏览器或文档查看器集成中，可将当前文档版本放入查询字符串，以读取原始 PDF：

```http
GET /agent/documents/doc_01/source?document_revision=sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
```

响应类型为 `application/pdf`，并使用内联处置方式。返回任何字节前，都会根据当前工作区
校验文档 ID 和版本；过期引用或非 PDF 引用会被拒绝。

## 批量部分成功

描述和证据端点都是有序批量接口。只要批量请求本身有效，顶层 HTTP 状态就是 `200`，
即使其中某些引用失败。每条结果都带有从零开始的原始 `input_index`，并且只包含 `value`
或 `error` 之一：
下方 `message` 只作为人类可读说明；客户端应使用稳定的 `code` 判断错误，不应解析 `message`。

```json
{
  "results": [
    {
      "input_index": 0,
      "value": {
        "doc_id": "doc_01",
        "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
        "document_type": "md",
        "doc_name": "example.md",
        "doc_description": "示例文档",
        "line_count": 120
      }
    },
    {
      "input_index": 1,
      "error": {
        "code": "stale_revision",
        "message": "引用与当前文档版本不匹配。",
        "details": {
          "doc_id": "doc_02",
          "input_index": 1
        }
      }
    }
  ]
}
```

应独立处理每一项。格式错误的请求或后端契约失败仍会产生顶层非 `200` 错误。

## 状态码与错误

| 状态码 | 含义 |
| --- | --- |
| `200` | 读取、更新、删除、检索成功，或批量请求有效 |
| `201` | 文档已添加并发布 |
| `404` | 请求的文档、节点、行、页、资产或渲染结果不可用 |
| `409` | 提供的身份与当前状态冲突，常见于 `stale_revision` |
| `422` | JSON、多部分输入、引用、分页、token 预算或检索选项无效 |
| `500` | 发生内部失败，或后端服务违反了响应契约 |
| `503` | 所需的解析器、索引、检索通道、重排器或服务不可用 |

顶层错误始终使用以下安全包装结构：

```json
{
  "error": {
    "code": "stale_revision",
    "message": "引用与当前文档版本不匹配。",
    "details": {
      "doc_id": "doc_01",
      "requested_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "current_revision": "sha256:abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789"
    }
  }
}
```

错误消息和详情通过公开允许列表投影，不会暴露工作区路径、源文本、凭据或任意服务诊断。
检索响应的 `warnings` 和批量结果中每项的 `error` 使用相同的错误体结构，但不会改变原本
成功的顶层状态。

## 标准库客户端示例

[`examples/backend_agent_client.py`](../examples/backend_agent_client.py) 只使用 Python 标准库，并且只通过 HTTP
与后端通信。服务运行后，可执行：

```powershell
uv run python examples/backend_agent_client.py `
  /path/to/document.pdf `
  "报告中的年度业绩是什么？" `
  --allow-degraded
```

使用 `--bm25-union-top-k 15` 可测试并集检索。已配置且必须使用重排器时，应省略
`--allow-degraded`。

# Native PDF 正文图片挂载一致性改造计划

状态：已完成

本计划对应的旧版 page-range 挂载一致性方案已被新的 PDFium/Flash/MinerU
execution plan 取代。新的实施范围和步骤见：
docs/plan/26-7-31-native-pdfium-visual-attachment-execution-plan-zh.md

## 1. 计划定位

本计划是前一版 native visual attachment 方案完成后的后续计划，专门处理
“图片已经提取并进入 visual/asset/page-block 记录，但没有挂到正文节点”这一
类问题。

前一版计划已完成的能力不在本计划中重复实现：

- PyMuPDF image block 提取；
- 图片 bbox 规范化和重复 block 去重；
- native 页面 crop 和 `png@200dpi` 资产生成；
- caption 关联；
- 稳定 asset ID、资产 staging 和 manifest 发布；
- native image parsed block；
- 页面、节点和 extracted-asset evidence 的现有 contract 贯通。

本计划只处理页码契约、树节点归属、无 owner 图片的保留语义和相关回归验证。

## 2. 问题与目标

### 2.1 用户可见问题

数字 PDF 中的正文图片已经可以被 native parser 提取，但在下游导航中可能出现：

- 图片在 `visual_index` 中存在，却没有出现在正文节点的 `visual_refs`；
- 节点 evidence 没有返回图片对应的 `ExtractedAssetRef`；
- 使用 `page_idx`、`page` 或节点 `start_index/end_index` 时发生基准错位；
- 节点边界页上的图片被挂到错误节点或被遗漏；
- 没有正文节点 owner 的图片被误当成解析失败而丢弃。

### 2.2 本计划目标

1. 确保正文图片使用统一物理页语义挂载到覆盖该页的最深正文节点。
2. 保证 `visual_index`、`parsed_assets` 和 `parsed_blocks` 与节点挂载结果可追溯。
3. 保证无节点 owner 的图片不被删除，并继续支持页面级 evidence。
4. 通过边界和 contract 测试证明图片挂载不会出现 0-based/1-based 偏移。
5. 保持 MinerU 的直接 block owner 和既有行为不变。
6. 不修改公开 HTTP schema，不新增 parser-specific Agent workflow。

### 2.3 非目标

- 不要求树覆盖 PDF 的所有物理页。
- 不为封面、前言、空白页或其他非正文页面新增 synthetic root。
- 不实现独立的正文页分类器。
- 不使用 `page ± 1`、扩大范围或相邻节点猜测来掩盖 range 错误。
- 不修改 Flash 内部建树、标题检测或页面分析算法。
- 不重复实现前一版已完成的图片提取、裁剪、caption 或资产发布能力。
- 不改变 MinerU 的解析、树层级、direct block owner 或资产行为。

## 3. 已确认的行为契约

### 3.1 页码语义

同一文档内必须遵守以下约定：

| 字段 | 语义 | 基准 |
| --- | --- | --- |
| `visual.page` | 图片所在物理页 | 1-based |
| `physical_page` | 对外页面引用页 | 1-based |
| `start_index` | 节点起始物理页 | 1-based，闭区间 |
| `end_index` | 节点结束物理页 | 1-based，闭区间 |
| `visual.page_idx` | PyMuPDF/数组索引 | 0-based，仅内部使用 |

节点归属判断必须等价于：

```text
start_index <= visual.page <= end_index
```

`page_idx` 不得参与节点归属比较，也不得直接写入对外 `PageRef`。

### 3.2 正文范围

本计划把现有树节点范围作为正文范围的确定性近似。图片所在页被至少一个
正文节点覆盖时，图片应挂到最深覆盖节点；图片所在页没有任何节点覆盖时，
图片被视为无 owner。

无 owner 不等于图片无效。无 owner 图片必须继续保留在：

- 文档级 `visual_index`；
- 文档级 `parsed_assets`；
- 对应页的 `parsed_blocks`。

无 owner 图片不进入任何节点的 `visual_refs`，但页面 evidence 仍应能够返回
其 image block 和 asset ref；在资产可用时，extracted-asset evidence 仍应能
根据 asset ID 读取 PNG。

### 3.3 归属优先级

- MinerU visual 如果已经有确定的 direct block owner，继续使用 direct owner。
- native visual 没有 parser-specific block owner 时，使用现有 page fallback。
- page fallback 选择覆盖 visual 物理页的最深节点。
- 多个兄弟节点发生边界重叠时，不通过补偿逻辑解决；应由树范围生成或测试
  暴露问题。

## 4. 当前实现基线

实施前先确认以下现状，不重复实现已存在的能力：

1. native parser 已返回 `visual_index`、`parsed_assets` 和 `parsed_blocks`。
2. native visual 已通过 `page_idx + 1` 生成 `visual.page`。
3. native parser 已使用解析页数限制 PyMuPDF visual 遍历。
4. `attach_visual_evidence()` 已支持 direct owner 和 page fallback。
5. `find_deepest_covering_node()` 已按闭区间寻找最深覆盖节点。
6. `get_node_evidence_refs()` 已从节点 `visual_refs` 生成 asset refs。
7. `get_parsed_pages()` 已从页面 parsed blocks 和 parsed assets 生成 page-level
   asset refs。
8. `get_extracted_assets()` 已按 asset ID读取已发布资产。

若实施前检查确认这些能力已满足契约，则只补充必要的测试和最小边界修正，
不得为了增加抽象而重写现有链路。

## 5. 实施阶段

### 阶段一：建立可验证的页码和挂载基线

目标：用测试把当前页码契约固定下来。

工作项：

1. 检查 native visual 生成点，确认第 1 页的 `visual.page == 1`、
   `visual.page_idx == 0`。
2. 检查树挂载点，确认比较使用 `visual.page`，而不是 `visual.page_idx`。
3. 检查节点证据生成点，确认 `range(start, end + 1)` 与闭区间契约一致。
4. 检查页面渲染和 `PageRef` 使用 1-based 物理页，不把 `page_idx` 泄漏到 API。
5. 为节点的起始页和结束页分别增加 visual attach 测试。

完成标准：

- 1-based/0-based 转换只有在明确的 parser/array 边界发生；
- 起始页和结束页上的正文图片均能找到 owner；
- 现有 public ref shape 不变。

### 阶段二：确认 native 正文节点挂载路径

目标：确保 native visual 在 tree 构建后确实进入现有 page fallback。

工作项：

1. 使用确定性 native tree fixture，建立包含根节点、子节点和明确页范围的树。
2. 创建位于根节点独有页、子节点页、子节点边界页的 visual records。
3. 调用现有 `attach_visual_evidence()` 或其当前 native wrapper，不创建新的
   parser-specific 挂载器。
4. 验证 visual 挂载到最深覆盖节点，而不是仅挂到根节点。
5. 验证同一 visual ID 在一次挂载中只出现一次。
6. 验证 compact `visual_refs` 只暴露约定字段，不暴露 parser 临时路径或内部
   `page_idx`。

如果测试失败，按以下顺序定位：

1. visual page 是否由 `page_idx + 1` 生成；
2. tree range 是否使用相同物理页基准；
3. native route 是否在 tree 构建完成后调用挂载；
4. `find_deepest_covering_node()` 是否正确处理嵌套节点；
5. 最后才考虑修改实现，不得先添加页码补偿。

完成标准：

- 所有被正文节点覆盖的 native visual 都有且只有一个 node owner；
- owner 是最深覆盖节点；
- 节点 evidence 能返回该 visual 对应的 asset ref。

### 阶段三：保留无 owner visual

目标：区分“非正文或未被树覆盖”与“图片提取失败”。

工作项：

1. 创建一张位于无节点覆盖页的 visual，并保留有效 `asset_id`、bbox 和 page。
2. 验证挂载过程不从 `visual_index` 删除该 visual。
3. 验证挂载过程不从 `parsed_assets` 删除该 asset metadata。
4. 验证对应 image parsed block 仍存在且包含 page、bbox、caption 和 asset ID。
5. 验证该 visual 不出现在任何节点的 `visual_refs`。
6. 通过页面 evidence 查询该页，确认仍能返回 image block 和 asset ref。
7. 通过 extracted-asset evidence 查询可用 asset，确认仍能读取 PNG。
8. 验证没有 staging 或资产生成失败时，locator 仍保留，asset 状态仍明确为
   unavailable。

完成标准：

- 无 owner visual 不会被静默删除；
- 页面级 evidence 仍可发现该图片；
- 节点级 evidence 不会伪造错误归属。

### 阶段四：校验正文挂载与全局记录的一致性

目标：防止 visual 在不同证据层次之间发生不可追溯的丢失。

工作项：

1. 对每个 visual ID建立预期集合。
2. 收集所有节点的 `visual_refs`，验证每个节点引用的 visual ID都来自全局
   `visual_index`。
3. 收集所有 image parsed blocks，验证其 visual page和 asset ID与全局记录一致。
4. 验证 available asset 的 asset ID同时存在于 `parsed_assets`、manifest 和可读
   文件中。
5. 验证 unavailable asset 不会生成虚假的可读文件。
6. 对有 owner 和无 owner 两类 visual 分别断言，不把无 owner 当成测试失败。
7. 对重复 visual ID、重复 asset ID和重复 parsed block做显式断言。

完成标准：

- 有 owner 的 visual 可从 node evidence 继续追到 asset evidence；
- 无 owner 的 visual 可从 page evidence 继续追到 asset evidence；
- 没有 visual 只存在于某一层而无法追溯到其它层的情况。

### 阶段五：保持 MinerU 行为不变

目标：native 挂载修正不能改变 MinerU 的 direct block owner 和现有输出。

工作项：

1. 使用现有 MinerU fixture 验证 direct visual owner 优先于 page fallback。
2. 验证 MinerU 已有 `visual_refs` 字段、asset refs、节点范围和 evidence 结果
   不发生变化。
3. 验证 native 代码不会读取或修改 MinerU parser-specific block metadata。
4. 验证 MinerU tree builder、asset manifest 和 checkpoint 行为不改变。

完成标准：

- 既有 MinerU 测试全部通过；
- MinerU 的 direct owner 计数不下降；
- 没有新增 parser 类型分支或公开 schema 变化。

### 阶段六：HTTP contract 验证

目标：从 Agent 实际使用的 HTTP seam 验证挂载遗漏已经被解决。

工作项：

1. 通过 `/documents` 上传确定性数字 PDF。
2. 通过 `/agent/evidence/refs` 查询正文节点，确认返回对应 page refs 和
   extracted asset refs。
3. 通过 `/agent/evidence/pages` 查询正文图片所在页，确认返回 image block、
   caption、bbox 和 asset ref。
4. 通过 `/agent/evidence/assets` 读取 asset，确认 media type 为 `image/png`，
   返回内容可解码，且不泄露源路径。
5. 查询无 owner 图片所在页，确认页面 evidence仍可发现其 asset ref，但节点
   evidence 不会把它归到任意正文节点。
6. 验证 revision 不一致、未知 asset ID和不可用 asset仍返回现有稳定错误 code。

完成标准：

- 正文图片的完整链路为 `NodeRef -> PageRef/AssetRef -> evidence`；
- 无 owner 图片的完整链路为 `PageRef -> image block/AssetRef -> evidence`；
- 公开 request/response shape和错误 code不变。

### 阶段七：参考 PDF 评估与结果清理

目标：用真实数字 PDF验证 page-range 行为，不把一次 fixture 通过误认为所有
文档都正确。

工作项：

1. 对 `reference/` 中可用的数字 PDF运行 native parser。
2. 记录总页数、visual 总数、有 owner 数、无 owner 数、asset 可用数和失败数。
3. 记录每个代表性 visual 的物理页、bbox、owner node ID和 caption。
4. 选择至少一个具有前言/封面、正文标题和多层章节的 PDF，检查正文图片的
   挂载结果。
5. 将评估结果和必要的 preview 写入 `.local/artifacts/native-visual-evaluation/`。
6. 评估结束后删除临时 PNG、日志和探针文件，只保留可复现、明确需要的结果。
7. 检查 Git 状态，确认没有新的根目录临时输出、缓存或未经计划的文件。

完成标准：

- 评估报告区分正文 owner 缺失和非正文无 owner；
- 已知 native 限制仍记录为限制，而不是误报为挂载 bug；
- `.local/` 下的输出符合仓库 workspace hygiene 约定。

## 6. 代码变更边界

### 6.1 允许修改

- native parser 的页码字段和必要的边界校验；
- native tree 入口到现有 visual attachment 的最小接线；
- 现有 native visual attachment tests和 HTTP contract tests；
- 与本计划直接相关的 parser diagnostics或测试 fixture。

### 6.2 优先复用

- 现有 `attach_visual_evidence()`；
- 现有 `find_deepest_covering_node()`；
- 现有 `visual_index`、`parsed_assets`、`parsed_blocks`数据结构；
- 现有 PageRef、NodeRef、ExtractedAssetRef；
- 现有 EvidenceService页面、节点和资产读取方法；
- 现有资产 staging、manifest和安全路径校验。

### 6.3 禁止扩大

- 不修改公开 API schema；
- 不新增 VisualService 或新的全局 visual registry；
- 不新增跨 parser 的兼容 facade；
- 不调整 Flash 或 MinerU 的树算法来强行覆盖全部物理页；
- 不修改现有 MinerU资产和 visual direct-owner路径；
- 不将无 owner visual从全局文档数据中删除。

## 7. 测试矩阵

| 场景 | 预期 tree 结果 | 预期全局记录 | 预期 evidence |
| --- | --- | --- | --- |
| 正文根节点页 | 挂到根节点 | visual、asset、block均保留 | node/page/asset均可追溯 |
| 正文子节点内部页 | 挂到最深子节点 | visual、asset、block均保留 | node/page/asset均可追溯 |
| 正文节点起始页 | 挂到对应节点 | visual、asset、block均保留 | 不发生前一页偏移 |
| 正文节点结束页 | 挂到对应节点 | visual、asset、block均保留 | 不发生后一页偏移 |
| 无节点覆盖页 | 不挂任何节点 | visual、asset、block均保留 | page/asset可追溯，node不伪造 |
| 重复 page+bbox | 只保留一个 visual | 只保留一个 asset/block | 不重复返回 |
| 无 staging | 不影响 visual挂载 | asset标记 unavailable | locator保留，读取返回稳定错误 |
| crop失败 | 不影响 visual挂载 | asset标记失败 | 页面渲染仍可作为 fallback |
| MinerU direct owner | 保持 direct owner | 不改变 MinerU记录 | 既有 evidence不变 |

## 8. 验证命令

验证时统一把缓存和临时运行产物放在 `.local/runtime/`，把评估结果放在
`.local/artifacts/`：

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"
uv run --frozen pytest tests/backend/test_native_visual_attachments.py
uv run --frozen pytest tests/agent_mvp/test_http_integration.py
uv run --frozen pytest tests/
```

HTTP 验证使用仓库现有 backend 启动命令和 `examples/` client，不直接读取 parser
临时目录，不把 API key或运行日志写入 Git 跟踪路径。

## 9. 风险与处理

| 风险 | 影响 | 处理 |
| --- | --- | --- |
| visual误用`page_idx` | 正文图片整体偏移一页 | 固定页码契约，增加第1页和节点边界测试 |
| 树范围实际存在缺口 | 正文图片没有 owner | 保留全局记录，测试定位 tree producer，不做±1补偿 |
| 首个标题晚于第1页 | 封面/前言图片无 owner | 按正文范围策略接受，保留页面级 evidence |
| 无 owner被误判为提取失败 | 图片在下游完全消失 | 验证 visual/asset/block保留集合 |
| direct owner和page fallback顺序改变 | MinerU挂载回归 | 保留 direct owner优先并运行 MinerU测试 |
| asset ID依赖临时路径 | revision间资产身份漂移 | 复用稳定 namespace和source reference |
| 测试只覆盖人工构造根节点 | 真实 tree仍可能漏挂 | 加入嵌套节点、边界页和reference PDF评估 |
| 评估产物污染仓库 | workspace变脏 | 统一输出到 `.local/`并在收尾清理 |

## 10. 交付清单

- [ ] 页码契约测试完成，证明 `page` 与节点闭区间使用同一基准。
- [ ] 正文根节点、子节点和边界页 visual 挂载测试完成。
- [ ] 无 owner visual 保留测试完成。
- [ ] 页面、节点和资产 evidence contract 测试完成。
- [ ] MinerU 回归测试通过。
- [ ] native 全量 backend 测试通过。
- [ ] reference PDF评估完成，结果写入 `.local/artifacts/`。
- [ ] 公开 schema、错误 code和已有 MinerU行为确认未变化。
- [ ] Git 状态和根目录输出检查完成。

## 11. 完成判定

当且仅当以下条件全部满足，才将本计划状态改为“已完成”：

1. 正文范围内的 native visual 均能挂到唯一的最深覆盖节点。
2. 无 owner visual仍保留在文档级 visual、asset和page-block记录中。
3. 节点级和页面级 evidence均能按设计追溯到对应资产或明确 unavailable状态。
4. 0-based/1-based和闭区间边界测试通过。
5. MinerU行为和现有公开 contract无回归。
6. 评估产物、缓存和临时文件符合 workspace hygiene要求。

# Native PDF Visual Attachment 改造计划

状态：已完成

本计划对应的 native 图片提取、裁剪资产、caption 关联、parsed blocks、资产
manifest 和 evidence contract 贯通工作已经完成。后续的正文节点挂载一致性和
page-range 回归工作见新的中文 plan。

## 1. 目标

依据 `docs/spec/26-7-31-native-visual-attachment-spec.md`，为 native PDF
解析路径增加确定性的图片定位、裁剪资产和 caption 关联能力，并复用现有
PageIndex tree、visual evidence、parsed blocks、asset manifest 和 Agent
evidence contract。

改造完成后，native PDF 与 MinerU PDF 在下游使用方式上保持一致：Agent 不
需要根据 parser 类型增加分支；native 仅作为低成本、CPU-only 的视觉提取
路径，无法识别的矢量图、文本表格和扫描内容继续通过整页渲染交给调用方的
VLM。

## 2. 当前实现与差距

- `index_tree/infrastructure/parsing/pdf_backend.py` 的
  `parse_native_pdf_pages()` 当前只执行 PyPDF2 文本提取，`visual_index` 和
  `parsed_assets` 为空。
- `parse_pdf_pages()` 已读取 `parsed_asset_staging`，但 native 分支尚未向下
  传递。
- `index_tree/infrastructure/assets.py` 已提供稳定 asset ID、资产 staging、
  unavailable metadata、manifest 写入和 staging 发布事务，可直接复用。
- `index_tree/infrastructure/parsing/pdf_tree.py` 已统一调用
  `enrich_tree_with_visual_evidence()`，native 不需要修改 Flash 内部实现。
- `EvidenceService` 已支持 `parsed_blocks`、`parsed_assets`、`visual_refs`、
  page evidence 和 extracted asset evidence。
- PyMuPDF 已存在于运行时依赖中，不需要新增依赖。

## 3. 设计边界

### 保持不变

- 不修改 `index_tree/flash` 内部实现。
- 不改变 MinerU 的解析、资产和 tree 行为。
- 不新增 parser-specific Agent API 或 evidence API。
- 不将任务状态、充分性判断、树搜索策略或最终答案下沉到 backend。
- 不使用 LLM、OCR 或 GPU。

### 统一数据流

```text
parse_pdf_pages(parsed_asset_staging)
    -> parse_native_pdf_pages(..., asset_staging)
    -> PyPDF2 page text + PyMuPDF image blocks
    -> bbox 校验、去重、caption 关联、200dpi 页面裁剪
    -> visual_index / parsed_blocks / parsed_assets
    -> page_index_flash + enrich_tree_with_visual_evidence
    -> 现有 page/node/asset evidence contract
```

## 4. 实施阶段

### 阶段一：贯通 native asset staging

修改 `index_tree/infrastructure/parsing/pdf_backend.py`：

1. 将 `parse_native_pdf_pages(doc, model=None)` 扩展为接收
   `asset_staging=None`。
2. 在 `parse_pdf_pages()` 的 native 分支传递
   `kwargs.get("parsed_asset_staging")`。
3. 保留现有 PyPDF2 文本提取和页面 token 计算行为。
4. 为 native parser metadata 增加内部诊断：
   - `native_visual_extracted_count`
   - `native_visual_deduplicated_count`
   - `native_asset_available_count`
   - `native_asset_unavailable_count`
   - `native_visual_extraction_ms`

### 阶段二：实现 PyMuPDF 图片 block 提取

在 `pdf_backend.py` 增加内部 helper，不修改 Flash：

1. 使用同一个 PDF 输入打开 PyMuPDF 文档，兼容路径和 `BytesIO`。
2. 读取每页 image blocks 及其显示坐标 `bbox`。
3. 复用现有 bbox 规范化规则，保留合法的四数字列表，过滤越界、反向和
   非数值坐标。
4. 以 `page + normalized_bbox` 去重，按物理页和出现顺序生成稳定 visual
   order。
5. 使用页面 clip 在固定 `png@200dpi` profile 下渲染 crop，而不是直接复制
   PDF 原始 image object，以保留 mask、overlay、transform 和 compositing
   效果。
6. 所有临时 PNG 写入 parser 临时目录的 `_a` 子目录。

### 阶段三：实现 deterministic caption 关联

1. 仅从同页 PDF text layer 提取文本行及其 bbox。
2. 识别 `Figure`、`Fig.`、`Table`、`图`、`表` 等前缀。
3. 候选 caption 按以下顺序选择：
   - 图片下方最近的候选；
   - 图片上方最近的候选；
   - 有水平重叠或位于同一文本栏的候选。
4. 对同一文本栏中相邻且属于同一段落的行进行合并。
5. 找不到 caption 时返回空字符串。
6. 不改变 embedded table image 的 native 类型，仍输出 `type="image"`。

### 阶段四：生成 visual 和 asset records

每个去重后的 native image 生成兼容 MinerU shape 的 visual record：

- `visual_id`
- `type: "image"`
- `page`、`page_idx`
- `bbox`
- `caption`
- `footnote: ""`
- `text: ""`
- `table_body: ""`
- `latex: ""`
- `source_backend: "native"`
- `img_path`（仅 parser 内部使用，不暴露给 API）
- `needs_vlm: true`
- `search_text`
- `warnings`

资产处理复用 `index_tree/infrastructure/assets.py`：

1. 使用不依赖临时路径的 native source reference 调用
   `stable_asset_id()`；禁止将临时目录绝对路径放入 ID 输入。
2. 配置 staging 时调用 `stage_asset()`，随后写 manifest 并通过
   `publish_asset_staging()` 发布。
3. 未配置 staging 时返回 `asset_staging_not_configured` 的 unavailable
   metadata，但保留 visual locator。
4. 渲染或复制失败时返回安全的 unavailable asset record，并保留 visual
   locator。
5. 解析失败不能向 caller-owned staging 写入部分 native assets。

### 阶段五：扩展 native parsed blocks

保留现有每页文本 block，不改变其字段和顺序语义。每个 image 增加一个
parsed block：

- `page`
- deterministic `block_id`
- `content_type: "image"`
- `text`：caption 或空字符串
- `bbox`
- `asset_id`：存在 asset record 时写入

该 block 必须能被现有 `/agent/evidence/pages` 的 `include=["blocks"]` 返回。

### 阶段六：接入现有 tree 和 evidence 路径

1. 继续由 `page_index_flash()` 构建 native tree。
2. 继续调用 `enrich_tree_with_visual_evidence()`，按 physical page 将 visual
   挂载到最深覆盖节点。
3. 使用现有 compact `visual_refs` 字段：`visual_id`、`type`、`page`、
   `caption`、`bbox` 和可选 `asset_id`。
4. 不在下游代码中根据 `parser_info.parser` 或 `tree_builder` 分支读取
   visuals。
5. 核对 revision、page ref、asset ref 与当前文档版本一致。

### 阶段七：测试

新增 `tests/backend/test_native_visual_attachments.py`，使用确定性生成的
数字 PDF，覆盖：

- 一个嵌入图片和图片下方 caption；
- 同一 page/bbox 的重复 image block 去重；
- 无图片页面；
- page number 和 bbox 保留；
- visual record 字段和唯一性；
- staged PNG 存在、media type 正确、manifest entry 完整；
- 未配置 staging 时的 unavailable metadata；
- crop/render 失败时 locator 保留；
- parsed image block 及稳定 block ID；
- native Flash tree 的 visual attachment；
- `get_node_evidence_refs()` 返回 extracted asset refs；
- `/agent/evidence/pages` 返回 text、blocks 和 asset refs；
- `/agent/evidence/assets` 能读取 staged PNG；
- MinerU 现有行为不变。

必要时补充 `tests/agent_mvp/test_http_integration.py` 的端到端断言，但不
修改公开 schema。

### 阶段八：reference PDF 评估

对 `reference/` 中现有数字 PDF 执行 native parser，输出到：

```text
.local/artifacts/native-visual-evaluation/
```

记录：

- 原始 image block 数；
- 去重后的 visual 数；
- available/unavailable asset 数；
- 页面坐标和代表性 crop preview；
- native visual extraction elapsed time。

评估报告明确记录已知限制：矢量-only figures、文本/矢量表格、扫描页和
未暴露为 embedded image block 的视觉内容不会出现在 native `visual_index`，
但仍可通过 `/agent/evidence/rendered-pages` 获取整页 PNG。

## 5. 兼容性不变量

实现必须满足：

1. 单文档内 `visual_id` 唯一。
2. visual page 始终在文档页数范围内。
3. bbox 为合法四数字列表，或明确省略。
4. available asset 具有合法 `asset_id`、manifest entry 和可读文件。
5. attached visual 使用现有 `visual_refs` shape。
6. node evidence 同时返回 page refs 和有效 extracted asset refs。
7. parsed page evidence 继续支持 text、blocks、assets include 选项。
8. native tree 可与 MinerU 在标题、层级、node ID 和 page range 上不同，但
   所有引用必须属于当前 native revision。

## 6. 风险与处理

| 风险 | 处理方式 |
| --- | --- |
| PDF 坐标系或 bbox 异常 | 统一规范化、校验和过滤，测试边界值 |
| PyMuPDF block 重复 | 使用 page + normalized bbox 去重 |
| caption 误匹配 | 限制在同页，并按位置、重叠和 prefix 排序 |
| crop 或 staging 中途失败 | 使用临时 `_a` 目录，失败时发布 unavailable metadata |
| asset ID 受临时路径影响 | 使用固定 native namespace 或稳定 source hash，不使用 temp path |
| native 识别能力低于 MinerU | 不伪装成 table/chart/equation，保留整页渲染 fallback |
| 下游出现 parser 分支 | 以现有 visual/evidence contract 测试防止回归 |

## 7. 完成标准

- native 数字 PDF 可以产生可定位的 image visual records。
- 可配置 staging 时能得到可读 PNG 和合法 manifest。
- 无 staging 或单个资产失败时，解析仍返回 locator 和安全 unavailable record。
- native visual 能挂载到 Flash tree，并通过现有 node/page/asset evidence API
  被读取。
- 全程 CPU-only、无 LLM 调用。
- MinerU 行为不变，现有测试通过。
- reference PDF 评估结果和已知限制已记录在 `.local/artifacts`。

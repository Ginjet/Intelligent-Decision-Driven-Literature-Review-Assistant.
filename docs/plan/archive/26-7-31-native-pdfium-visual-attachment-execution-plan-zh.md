# Native PDFium 图片挂载与 Flash/MinerU owner 一致性执行计划

状态：已完成（2026-07-31）

实施记录：PDFium native extraction、Form XObject 变换合成、Flash heading
anchor transport、Flash/MinerU range containment、fallback diagnostics 和
reference evaluation 已完成。最终评估结果见
`.local/artifacts/native-visual-evaluation/native-pdfium-tree-2026-07-31/REPORT.md`。

## 1. 计划定位

本计划依据以下已确认的设计：

- Native 图片坐标相关链路统一使用 PDFium；
- Flash 标题识别继续作为 native 的标题语义来源；
- MinerU 保留现有 direct owner 机制；
- 父节点页码范围必须覆盖全部后代节点；
- 图片无法精确归属兄弟节点时，挂到共同父节点；
- 无 node owner 的图片继续保留在文档级 visual、asset 和 page block 记录中；
- 不改变现有 HTTP schema、PageRef、ExtractedAssetRef 和下游 Agent 工作流。

本计划是新的实施计划，不覆盖已经完成的前一版 native visual attachment 工作。
前一版文档只作为历史设计和已完成能力的记录；本计划专门处理：

1. native 图片坐标源从 PyMuPDF 迁移到 PDFium；
2. Flash 标题锚点从内部建树过程传递到 native visual attachment；
3. Flash 和 MinerU 的父子页码范围不变量；
4. native page fallback 与 MinerU 无 direct owner fallback；
5. P07 和 reference visual corpus 的回归验证。

## 2. 目标与完成标准

### 2.1 目标

完成后应满足：

1. Flash 标题和 native 图片 bbox 使用同一 PDFium 坐标模型。
2. Native 图片能够按 Flash 标题锚点进行同页和跨页的确定性候选判断。
3. MinerU visual 在有 direct owner 时继续使用原有 direct owner，不经过页码猜测。
4. MinerU 无 direct owner visual 使用修复后的共享 page fallback。
5. Flash 和 MinerU 的父节点范围都覆盖全部子节点范围。
6. 同页多个兄弟节点无法区分时，图片不会被任意挂到第一个兄弟节点。
7. 无 owner 图片不会从 visual_index、parsed_assets 或 parsed_blocks 中消失。
8. HTTP evidence 和 search sidecar 的公开 contract 不变。

### 2.2 完成判定

只有以下条件全部满足，计划才能标记为已完成：

- native visual 提取不再依赖 PyMuPDF 的页面坐标；
- PDFium native extraction 的图片数量、bbox、caption、asset 可用性通过测试；
- Flash 标题锚点可以稳定映射到最终 node_id；
- Flash 和 MinerU 的父子范围校验通过；
- direct owner、Flash heading fallback、unique page fallback、common ancestor
  fallback 和 unattached 状态可区分；
- P07 第 7 页的图片不再因父节点提前结束而全部无 owner；
- MinerU direct owner 行为没有回归；
- 节点、页面和 asset evidence contract 没有回归；
- 全量 backend 测试、reference PDF evaluation 和工作区清理完成。

## 3. 当前基线与问题定位

### 3.1 Native 当前路径

当前 native PDF 路径由以下部分组成：

- 页面正文和 token count 仍由既有 page text 实现提供；
- 非 MinerU tree builder 使用 PageIndex Flash；
- native visual extraction 使用 PyMuPDF 打开同一 PDF；
- PyMuPDF 返回 image block、文本行和 bbox；
- 图片由页面 crop 生成 PNG asset；
- 页面 tree 生成后使用 legacy page-range attachment；
- native visual 的 page 使用 1-based，内部 page_idx 使用 0-based。

已知问题：

- Flash 使用 PDFium，native visual 使用 PyMuPDF；
- Flash 的标题候选有页面内位置，但 structure 输出后只保留 title 和页码范围；
- Flash parent range 可能短于 child range；
- page-only fallback 在同页多个兄弟节点时无法判断精确 owner；
- 当前 find_deepest_covering_node 在父节点不覆盖页面时会提前停止。

### 3.2 MinerU 当前路径

当前 MinerU 路径由以下部分组成：

- MinerU content list v2 被转换为有 page、order、content type、bbox 和 asset ID
  的 MinerUBlock；
- visual 和 MinerUBlock 通过 asset ID，或 page、content type、bbox 的唯一匹配
  关联；
- MinerU 按 content block order 识别标题分区；
- 当前标题之后、下一个标题之前的普通 block 被分配到当前标题；
- node direct_block_ids 保存每个节点的直接 block；
- visual_owner_node_ids 根据 direct block 中的 visual_id 生成；
- attach_visual_evidence 优先使用 direct owner；
- 没有 direct owner 时才使用共享 page fallback。

已知问题：

- MinerU direct owner 本身不依赖 page range，通常可以绕过范围冲突；
- MinerU serialize 目前主要根据直接 block 的最后页生成 end_index，没有向上汇总
  子节点的最大 end_index；
- 该问题仍会影响 MinerU 无 direct owner visual 的 fallback 和父节点页面 evidence。

### 3.3 P07 现象

P07 当前报告显示：

- 视觉资产已经提取；
- 资产可用性和 visual/asset ID 关联正常；
- 第 7 页的多个 body visual 没有 covering node；
- Flash parent range 在子节点范围之前结束；
- 多个兄弟节点都可能覆盖第 7 页，page-only 规则无法完成精确分配。

P07 是本次实施的强制回归样本，不以“总图片数不变”作为唯一成功标准，还必须
检查 owner mode 和 node 分布。

## 4. 不变的公共契约

### 4.1 页码契约

| 字段 | 语义 | 基准 |
| --- | --- | --- |
| visual.page | 图片所在物理页 | 1-based |
| physical_page | 对外页面引用 | 1-based |
| start_index | 节点起始物理页 | 1-based |
| end_index | 节点结束物理页 | 1-based |
| visual.page_idx | PDFium/数组内部索引 | 0-based |

节点范围是闭区间，归属判断必须使用：

start_index <= visual.page <= end_index

不得使用 page_idx 参与节点归属，不得通过 page +/- 1 掩盖基准错误。

### 4.2 visual 和 asset 字段

Native visual 继续保留：

- visual_id；
- type；
- page；
- page_idx；
- bbox；
- caption；
- source_backend；
- asset_id；
- needs_vlm；
- warnings；
- 既有兼容字段。

节点 visual_refs 继续只暴露清洗后的稳定字段，不暴露：

- parser 临时路径；
- 内部 page_idx；
- Flash heading anchor；
- MinerU block_id；
- 不稳定的对象地址。

### 4.3 evidence contract

不修改以下公开行为：

- NodeRef、PageRef、ExtractedAssetRef 的字段和 revision 语义；
- node descriptors 中 compact visual items 的形状；
- node evidence 由 node.visual_refs 生成资产引用；
- page evidence 由 parsed_blocks 和 parsed_assets 发现页面视觉；
- asset evidence 按 asset ID 返回 PNG 或 unavailable 状态；
- rendered page evidence 的现有 PNG@200dpi 输出；
- search sidecar 对 visual caption 和 visual_refs 的读取方式。

## 5. 实施策略总览

实施顺序固定为：

1. 建立基线和工作区检查；
2. 建立 PDFium 坐标适配和 native extraction seam；
3. 迁移 native 图片对象、caption 和 crop；
4. 保存 Flash heading anchor；
5. 修复 Flash/MinerU parent range；
6. 扩展 attachment 选择和共同父节点回退；
7. 接通 diagnostics 和下游 contract；
8. 运行 unit、integration、HTTP 和 reference evaluation；
9. 更新文档状态并清理本地产物。

每个阶段都必须先通过该阶段的退出条件，才能进入下一阶段。

## 6. 阶段 0：基线、工作区和依赖检查

### 6.1 工作项

- 检查当前 git status，保留用户已有修改。
- 确认 .codegraph 存在并使用 CodeGraph 读取涉及符号。
- 确认 pypdfium2 已在锁定环境中可用，不新增外部运行时依赖。
- 检查现有 native visual、MinerU tree 和 evidence 测试。
- 建立当前 P07 evaluation 基线。
- 将 uv、pytest、评估产物和临时运行状态统一放到 .local/runtime、
  .local/artifacts 或 .local/scratch。

### 6.2 基线命令

PowerShell：

    $env:PYTHONDONTWRITEBYTECODE='1'
    $env:UV_CACHE_DIR='.local/runtime/uv-cache'
    uv run --frozen pytest tests/backend/test_native_visual_attachments.py

如该测试文件包含与本次无关的失败，先记录失败清单，不修改无关行为。

P07 基线应保存到：

    .local/artifacts/native-visual-evaluation/native-tree-2026-07-31-baseline/

### 6.3 退出条件

- 已记录基线测试结果；
- 已记录当前 P07 的 visual、asset、owner 和 unattached 数；
- 已确认现有工作区中的用户修改；
- pypdfium2 API 可导入并能打开 reference PDF；
- 没有因为基线检查创建根目录临时文件。

## 7. 阶段 1：建立 PDFium 坐标与视觉对象适配层

### 7.1 实施边界

修改 native visual parsing 所属模块，优先复用当前 pdf_backend 的局部 helper。
只有当同一组转换被 Flash anchor 和 native visual 同时使用时，才抽取为共享的
内部 PDFium coordinate helper。

不在本阶段迁移：

- page text/token count；
- 整页 evidence renderer；
- MinerU parser；
- HTTP response schema。

### 7.2 坐标决策

建立一个明确的内部 canonical bbox contract：

- 页面坐标属于当前 PDF 的物理页面；
- bbox 为有限的四个数；
- left <= right；
- top <= bottom；
- bbox 不得超出页面有效范围；
- 对 PDFium 原始 left/bottom/right/top 表示，统一在适配层转换；
- Flash heading anchor 和 native visual 必须经过同一个 canonical conversion。

坐标适配层必须显式处理：

- page width/height；
- CropBox 或有效页面 bbox；
- PDF rotation；
- PDFium 的页面坐标方向；
- 旋转后 bbox 的边界重排。

即使同一个 PDFium 引擎同时生成标题和图片，也不能依赖隐式方向假设；应通过
固定 fixture 验证转换结果。

### 7.3 测试先行

先增加以下确定性测试：

- upright page 的图片和标题 bbox；
- 90、180、270 度页面；
- 非默认 CropBox；
- 图片贴近页面边界；
- bbox 需要上下坐标转换的页面；
- 旋转后 bbox 仍满足 canonical contract。

### 7.4 退出条件

- canonical bbox contract 有独立测试；
- Flash 和 native 的坐标可以在同一 fixture 中直接比较；
- 非法、反向、越界和非有限 bbox 会被拒绝或标记 unavailable；
- 没有把 PyMuPDF 坐标转换逻辑复制到新代码中。

## 8. 阶段 2：native 图片提取迁移到 PDFium

### 8.1 页面和图片对象

将 native visual extraction 从 PyMuPDF 页面字典迁移为 PDFium 页面对象遍历：

- 用 PDFium 打开 path 或 bytes；
- 按物理页遍历；
- 枚举页面 image object；
- 获取 image object bounds 和必要的变换信息；
- 转换为 canonical bbox；
- 使用物理页加 canonical bbox 去重；
- 保留原有 visual 顺序和 stable asset ID 输入。

实现时必须确认：

- 页面 image object 的类型识别；
- form object 或嵌套对象是否需要递归；
- 同一显示图片被多个 PDF object 表示时的去重；
- 图片 mask、透明度和 transform 是否会影响裁剪结果；
- visual 顺序是否稳定。

### 8.2 caption

caption 仍然是确定性文本层提取，不调用 LLM、OCR 或 VLM。

优先使用 PDFium text page 或 text object：

- 获取同页文字内容和矩形；
- 过滤空文本和 header/footer 等非正文候选；
- 使用图片 bbox 判断上下位置和横向/栏位关系；
- 保持现有 caption 候选优先级；
- 对相邻 caption 行保持既有合并语义；
- 没有候选时返回空 caption。

标题识别不在此阶段实现。caption 逻辑只负责图片说明文字，Flash title anchor
由阶段 3 提供。

### 8.3 crop 和 asset staging

为保持当前 native asset 语义，优先使用 PDFium 页面区域渲染生成裁剪 PNG，而
不是直接导出原始 image stream：

- 应用图片 transform；
- 保留 mask 和页面合成效果；
- 保持当前 crop DPI 和 PNG 输出契约；
- 在 attempt staging 中写入；
- 写 manifest 后再 publish；
- crop 失败时保留 visual locator 和 unavailable metadata。

### 8.4 parsed blocks

继续为每个 visual 生成一个 image parsed block：

- page 使用 1-based；
- block 携带 canonical bbox；
- text 使用 caption；
- available 时携带 asset_id；
- block 顺序保持确定性。

不改变现有 page text block 生成方式。

### 8.5 退出条件

- native 图片不再从 PyMuPDF 页面对象读取；
- P07 和最小 fixture 的图片数量不下降；
- visual、parsed block 和 asset 的 page/bbox 一致；
- asset crop 在普通页和旋转页都可读取；
- no staging、crop failure 和 duplicate image 的既有语义通过测试；
- native 输出的 public field shape 不变。

## 9. 阶段 3：保存 Flash heading anchor

### 9.1 目标

Flash 已经拥有标题语义和页面布局信息，但当前 tree serialization 只返回：

- title；
- node_id；
- start_index；
- end_index；
- text；
- nodes。

需要在内部保留每个最终节点对应的 heading anchor，供 native visual attachment
使用，但不能污染公开 structure。

### 9.2 anchor 内容

每个内部 anchor 至少包含：

- node_id；
- physical page；
- canonical bbox；
- Flash page-local order；
- depth；
- parent node_id；
- 标题文本的稳定引用或副本；
- anchor source 是否为真实 Flash title。

不保存：

- 临时对象地址；
- PDF 文件路径；
- parser 临时目录；
- 不稳定的 Python object repr。

### 9.3 传递方式

采用内部 tree build result 或等价的 transient metadata 传递方式：

- Flash public structure 继续保持既有字段；
- pdf_tree 的 PageIndex Flash 分支同时取得 structure 和 heading anchors；
- visual attachment 使用 anchors；
- format_structure 前移除所有 transient metadata；
- public result、checkpoint 和 HTTP contract 不保存 heading anchors。

如果现有 checkpoint 只适用于 MinerU Flash，则不扩展 checkpoint schema 来保存
native heading anchors；native 每次解析重新构建即可。

### 9.4 退出条件

- 同一 title 在 Flash tree 和 anchor map 中有稳定 node_id；
- anchor 的 page/bbox 与 native PDFium visual 使用同一 canonical 坐标；
- public structure 没有出现内部 anchor 字段；
- native route 能把 anchor map 传给 attachment；
- 非 native route 不被迫依赖 Flash anchor。

## 10. 阶段 4：修复 Flash 和 MinerU 树范围

### 10.1 共享不变量

对所有 PDF tree builder 执行以下校验：

- start_index >= 1；
- end_index >= start_index；
- parent.start_index <= child.start_index；
- parent.end_index >= child.end_index；
- parent end 覆盖所有 descendant end；
- 页码都不超过 page_count；
- 范围仍使用 1-based 闭区间。

校验失败时应产生明确内部错误或 diagnostics，不由 visual attachment 静默扩大
范围。

### 10.2 Flash range 修复

在 Flash outline serialization 后执行自底向上的范围收敛：

- 保留叶子节点现有 heading boundary 语义；
- 先得到每个 child 的最终 end_index；
- parent.end_index 至少取自身 end_index 与所有 child end_index 的最大值；
- parent start_index 仍取自身标题物理页；
- 不通过 synthetic root 或 page +/- 1 扩大无关节点。

同时增加 parent-child range validation，避免后续 find_deepest_covering_node 因
父节点提前结束而停止递归。

### 10.3 MinerU range 修复

在 MinerU serialize 的递归过程中：

- 节点自身 end_index 继续由直接内容 block 的最后页推导；
- 递归序列化 children 后，parent end_index 更新为自身范围和 child 最大 end
  的最大值；
- direct block ownership 不改变；
- title 分区和 block order 不改变；
- single-node fallback 保持现有行为，并验证其直接 block 范围。

该修复只扩展父节点 coverage，不把 visual 重新分配给不同 direct owner。

### 10.4 退出条件

- P07 Flash parent 0014 的范围能够覆盖 child 的第 7 页；
- MinerU 构造的 parent/child fixture 通过 containment 校验；
- 叶子节点 direct owner 和 title 分区没有变化；
- parent 页面 evidence 不再因为子节点范围被截断；
- range failure 有明确测试和 diagnostics。

## 11. 阶段 5：实现共享图片挂载策略

### 11.1 attachment API

在现有 attachment seam 上增加可选的 native heading anchor context，不新增
parser-specific public API。

需要保持：

- owner_node_ids 可选；
- page_count 可选；
- 旧调用方没有 anchors 时继续按兼容 page fallback；
- public visual_refs 不暴露内部 attachment mode；
- attach 结果继续返回 structure 和 diagnostics。

### 11.2 owner 优先级

固定顺序：

1. direct owner；
2. native Flash heading anchor fallback；
3. unique deepest page fallback；
4. common ancestor fallback；
5. unattached。

MinerU 的 direct owner 必须在第 1 步结束，不允许被后面的 page 或 heading 规则
覆盖。

### 11.3 MinerU direct owner

保持当前机制：

- MinerUBlock 按 block order 分区；
- 通过 asset ID 关联 visual；
- asset ID 缺失时，仅使用 page、content type、bbox 的唯一匹配；
- direct block IDs 映射到最终 node ID；
- visual_id 映射到 direct owner node_id；
- 重复 visual ownership 直接报错；
- direct owner 存在时不使用 page range。

需要新增测试证明：

- visual direct owner 即使 parent range 之前结束，也仍然挂到 direct owner；
- direct owner 不被 page fallback 覆盖；
- asset/bbox 关联失败时才进入共享 fallback；
- 无 direct owner 的 visual 仍然保留全局记录。

### 11.4 Native Flash heading fallback

对没有 direct owner 的 native visual：

1. 生成覆盖 visual.page 的候选节点；
2. 过滤无有效 heading anchor 的节点；
3. 同页时保留标题 bbox 位于图片上方的候选；
4. 在同页候选中选择图片上方最近的 Flash 标题；
5. 跨页时选择当前候选章节范围内最近的前置标题；
6. 如果多个候选的 anchor 顺序或 bbox 不能唯一确定，进入共同父节点回退；
7. 如果 anchor 不可用，则进入 unique deepest/page fallback。

“最近标题”只能在 Flash 已确认的标题集合内计算，不得把普通正文行、caption、
页眉或页脚当作标题。

### 11.5 unique page fallback

当没有 direct owner 或可用 heading anchor 时：

- 找到所有 start_index <= page <= end_index 的候选；
- 如果只有一个最深候选，挂到该节点；
- 如果多个兄弟节点同时覆盖，不能选择遍历顺序的第一个；
- 计算候选节点共同父节点；
- 如果没有共同父节点，则视为 unattached。

### 11.6 common ancestor fallback

共同父节点回退必须：

- 保持 visual page 和 bbox；
- 记录 attachment mode；
- 增加 ambiguity diagnostics；
- 不把图片复制到多个兄弟节点；
- 不修改候选兄弟节点的范围；
- 不改变全局 visual_index 和 parsed_assets。

### 11.7 unattached

没有 node owner 时：

- 不写入任何 node.visual_refs；
- 不删除 visual_index entry；
- 不删除 parsed asset；
- 不删除 parsed block；
- 页面 evidence 仍可发现该图片；
- diagnostics 记录 unattached 原因。

## 12. 阶段 6：diagnostics 与下游兼容

### 12.1 diagnostics

在现有 diagnostics 基础上增加可区分的内部计数：

- direct_visual_ref_count；
- heading_anchor_visual_ref_count；
- page_fallback_visual_ref_count；
- common_ancestor_visual_ref_count；
- unattached_visual_ref_count；
- ambiguous_page_visual_ref_count；
- invalid_range_count；
- range_containment_correction_count。

保留已有字段含义，新增字段只作为 parser_info 或内部 evaluation 信息，不改变
HTTP response schema。

### 12.2 node aggregation

确认 visual aggregation 语义：

- visual_ref_count 统计节点直接 visual 和后代 visual；
- visual_pages 聚合直接 visual 和后代 visual 的物理页；
- direct visual summary 只使用节点直接拥有的 refs；
- ancestor coverage summary 不伪造 direct ownership；
- common ancestor fallback 属于该节点 direct ref，但 diagnostics 标识其歧义来源。

### 12.3 sidecar 和 evidence

验证：

- search sidecar 对 caption 为空的 visual 不崩溃；
- node visual_refs 仍能生成 asset refs；
- parent node expanded range 能返回包含后代页的 PageRefs；
- page evidence 能返回无 owner visual 的 image block 和 asset refs；
- unavailable asset 不被误判为 visual 不存在；
- 不向下游暴露 PDFium object、MinerU block 或 Flash anchor。

## 13. 阶段 7：测试实施矩阵

### 13.1 单元和纯逻辑测试

| 测试主题 | 重点 |
| --- | --- |
| PDFium bbox normalization | 坐标方向、页面旋转、CropBox、边界和非法值 |
| PDFium image enumeration | 图片对象、重复对象、对象顺序和嵌套对象 |
| PDFium crop | transform、mask、PNG 输出、失败保留 locator |
| caption extraction | 上方、下方、同栏、缺失 caption |
| Flash anchor transport | node_id、page、bbox、order、public field cleanup |
| Flash range containment | parent end 覆盖 child end |
| MinerU range containment | parent end 覆盖 child end |
| MinerU visual link | asset ID、唯一 page/type/bbox 匹配、关联失败 |
| MinerU direct owner | block partition 到 visual_id 到 node_id |
| duplicate ownership | 同一 visual 多 owner 报错 |
| common ancestor | 多兄弟候选回退到共同父节点 |
| unattached retention | visual、asset、parsed block 不丢失 |

### 13.2 集成测试

使用完整 parser result seam，覆盖：

- native 单图 PDF；
- native 多图同页 PDF；
- native 图片上方 caption；
- native 图片没有 caption；
- native 图片位于节点起始页；
- native 图片位于节点结束页；
- native 图片位于多个兄弟范围重叠页；
- native 旋转页；
- MinerU visual 有 direct owner；
- MinerU visual 无 direct owner；
- MinerU asset link 失败；
- MinerU parent range 包含 child；
- P07 reference PDF。

### 13.3 HTTP contract 测试

通过现有 backend API 验证：

- node descriptors visual_items；
- node evidence refs；
- parsed pages include blocks/assets；
- extracted assets；
- rendered pages；
- stale revision；
- batch partial success；
- unavailable asset。

HTTP 测试只验证公开行为，不验证内部 attachment mode 或 PDFium 对象。

### 13.4 回归命令

PowerShell：

    $env:PYTHONDONTWRITEBYTECODE='1'
    $env:UV_CACHE_DIR='.local/runtime/uv-cache'
    uv run --frozen pytest tests/backend/test_native_visual_attachments.py

MinerU 和 tree 相关测试：

    $env:PYTHONDONTWRITEBYTECODE='1'
    $env:UV_CACHE_DIR='.local/runtime/uv-cache'
    uv run --frozen pytest tests/ -k "mineru or visual or tree"

全量测试：

    $env:PYTHONDONTWRITEBYTECODE='1'
    $env:UV_CACHE_DIR='.local/runtime/uv-cache'
    uv run --frozen pytest tests/

如需要运行 lint 或格式检查，输出必须仍位于 .local/runtime，不在仓库根目录
生成缓存。

## 14. 阶段 8：reference PDF evaluation

### 14.1 输出位置

所有评估输出写入：

    .local/artifacts/native-visual-evaluation/native-pdfium-tree-2026-07-31/

至少包含：

- REPORT.md；
- summary.json；
- 运行参数；
- parser_info diagnostics；
- 每文档 visual owner 明细；
- P07 前后对比数据。

### 14.2 指标

每个 PDF 记录：

- page_count；
- native visual extracted count；
- deduplicated visual count；
- asset available/unavailable count；
- direct owner count；
- Flash heading fallback count；
- unique page fallback count；
- common ancestor fallback count；
- unattached count；
- invalid range count；
- parent containment correction count；
- 每个 physical page 的 visual 数；
- 每个 node 的 direct visual 数；
- 视觉 ID和资产 ID是否一一对应。

### 14.3 P07 验收

P07 必须检查：

- 第 7 页的 6 张图片仍全部存在；
- 6 张图片都有 page、bbox、visual_id 和 asset_id；
- 不再因为父节点 0014 的旧范围提前结束而全部 unowned；
- 如果 Flash 标题锚点可以区分，挂到对应章节节点；
- 如果不能区分，挂到共同父节点并有 ambiguity diagnostics；
- 不把图片任意挂到第一个兄弟节点；
- parent page evidence 覆盖实际 child pages；
- 报告明确展示 owner mode。

成功标准不是强制所有图片都挂到叶子节点，而是：

1. 图片不丢失；
2. 有证据支持的情况下尽量具体；
3. 无法判定时保守回退；
4. 结果可诊断和可追溯。

## 15. 阶段 9：文档、状态和工作区收尾

### 15.1 文档更新

实施完成后更新：

- 本 execution plan 状态；
- 新 spec 状态；
- 旧 spec/plan 的 superseded 或 completed 说明；
- 如 public contract 发生任何变化，必须同步 docs/backend-api.md；
- 如无 public contract 变化，在 plan 中明确记录未修改原因。

本次实现未改变 HTTP schema、PageRef、ExtractedAssetRef、evidence response
或 search sidecar contract，因此无需修改 `docs/backend-api.md`。

### 15.2 工作区清理

- 删除可重建的临时 scratch；
- 保留最终 reference evaluation artifacts；
- 清理 pytest、uv 和临时服务器状态之外的根目录输出；
- 检查未跟踪文件，区分 durable docs、tests、artifacts 和临时文件；
- 不删除 .env、.venv、.codegraph、reference 数据或未知用户文件；
- 最终报告 git status。

### 15.3 最终交付清单

- [x] PDFium native extraction 完成。
- [x] Flash heading anchor transport 完成。
- [x] Flash parent range containment 完成。
- [x] MinerU parent range containment 完成。
- [x] MinerU direct owner 行为保持不变。
- [x] Native heading fallback 完成。
- [x] Common ancestor fallback 完成。
- [x] Unattached visual retention 完成。
- [x] Diagnostics 完成。
- [x] Native visual 单元和集成测试通过。
- [x] MinerU direct owner 和 fallback 测试通过。
- [x] HTTP evidence contract 测试通过。
- [x] P07 evaluation 通过。
- [x] reference corpus evaluation 完成。
- [x] 文档状态和 workspace hygiene 完成。

## 16. 风险与处理

### 16.1 PDFium object enumeration 与旧 PyMuPDF 数量不同

处理：

- 先在 P07 和最小 fixture 上对比对象类型、bbox 和数量；
- 明确是否需要递归 form object；
- 用页面加 canonical bbox 去重；
- 不为了匹配旧数量而静默丢弃合法视觉对象；
- 将差异记录在 diagnostics。

### 16.2 PDFium bbox 方向或旋转错误

处理：

- 所有坐标进入 canonical adapter；
- 使用 upright、90、180、270 度 fixture；
- 比较 Flash heading anchor 和 image bbox；
- crop 输出与 bbox 一起验证；
- 发现不一致时阻断后续 attachment 阶段。

### 16.3 Flash 内部 metadata 污染公开 structure

处理：

- anchor 只存在于内部 build result 或显式 context；
- 在 format_structure 前清理；
- 增加 public structure 字段白名单测试；
- 不把 anchor 写入 HTTP response 或不兼容 checkpoint。

### 16.4 MinerU direct owner 回归

处理：

- 保留 owner_node_ids 作为 attachment 第一优先级；
- 直接增加“parent range 不完整但 direct owner 仍正确”的测试；
- direct owner 映射重复时 fail fast；
- 不让 common ancestor fallback 覆盖已有 direct owner。

### 16.5 共同父节点过于粗粒度

处理：

- 只在 Flash anchor、页内位置和 page range 都无法唯一判定时回退；
- 记录 ambiguity diagnostics；
- 保留 visual bbox、caption 和 page，允许 Agent 读取页面 evidence；
- 不用未经验证的最近兄弟规则换取表面精度。

### 16.6 page evidence 行为变化

处理：

- parent range 扩展属于修复范围，但必须有 node evidence 回归测试；
- 子节点 direct visual 不复制到 parent.visual_refs；
- parent visual summary 继续区分 direct refs 和 descendant coverage；
- 对外只观察 PageRef 集合和 asset refs，不暴露内部计算过程。

### 16.7 性能退化

处理：

- PDFium document 只在 native visual extraction 生命周期内打开；
- 避免每个 visual 重复打开 PDF；
- 预先建立 node、anchor、parent path 索引；
- 记录 extraction、crop、attachment 分阶段耗时；
- 使用 reference corpus 比较总解析时间和峰值内存。

## 17. 回滚与分阶段提交建议

实施建议按以下逻辑边界提交，方便定位和回滚：

1. PDFium coordinate helper 和测试；
2. native visual extraction PDFium migration；
3. Flash heading anchor transport；
4. Flash/MinerU range containment；
5. attachment fallback 和 common ancestor；
6. diagnostics、HTTP contract tests 和 evaluation tooling。

每个提交都应通过相关测试。若 PDFium migration 出现无法兼容的图片对象行为，
可以先回滚第 2 个提交，不影响已完成的 range contract 和 MinerU direct owner
测试；若 heading anchor transport 有问题，可以临时回退到 unique page fallback，
但不能回退为任意选择第一个兄弟节点。

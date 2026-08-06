# Native PDFium 图片挂载与 Flash 标题锚点规范

状态：已完成（2026-07-31）

实施状态：本规范已按对应 execution plan 落地；公开 HTTP、PageRef、资产和
evidence contract 保持不变。

## 问题陈述

当前 native PDF 路径已经可以提取图片、生成资产并写入文档级 visual
索引，但图片与树节点之间仍存在挂载不一致：

- 图片使用的坐标来自 PyMuPDF，而树标题和页面布局来自 Flash 使用的 PDFium，
  两套 PDF 引擎可能对坐标原点、页面旋转、裁剪框和变换矩阵采用不同表示；
- Flash 已经识别了标题及其页面内位置，但公开树结构只保留标题文本和页码范围，
  图片挂载阶段无法复用这些标题锚点；
- 节点页码范围由 DFS 顺序推导时，父节点可能没有覆盖其子节点的结束页；
- 同一物理页可能同时落在多个兄弟节点的范围内，仅靠 page number 无法判断
  图片应归属哪个叶子节点；
- 图片没有精确节点 owner 时，如果直接从节点结果删除，页面级 visual、资产和
  parsed block 也会失去可追溯性。

P07 的问题集中体现了这些缺陷：第 7 页上的图片已被 native 提取并生成资产，
但树范围和页级挂载策略无法给出稳定的正文节点归属。

本规范的目标不是让 native 和 MinerU 生成完全相同的树，而是让同一份 native
文档中的标题锚点、图片位置、节点范围和 evidence 引用具有一致且可解释的语义。

## 解决方案

统一使用 PDFium 作为 Flash 标题布局和 native 图片位置的坐标来源。

Flash 继续负责标题识别和树结构生成，并在内部保留每个标题对应的页面、边界框、
布局顺序和父子关系。native 图片提取改为使用 PDFium 枚举页面图片对象、获取
图片边界框、读取同页文本位置并完成页面区域裁剪。

图片挂载时采用以下优先级：

1. 已有确定 block owner 的 visual 使用 direct owner；
2. 没有 direct owner 的 visual 使用节点页范围和 Flash 标题锚点寻找候选节点；
3. 同页能够确认图片位于某个标题之后且位于后续标题之前时，挂到该标题对应
   的节点；
4. 图片跨页时，选择当前候选章节范围内最近的前置 Flash 标题；
5. 多个兄弟节点仍无法区分时，挂到候选节点的共同父节点；
6. 没有任何正文节点覆盖时，保留为文档级 visual、asset 和页面 image block，
   不挂到相邻节点，不制造 synthetic root。

节点范围必须满足父节点覆盖全部后代节点。所有页面比较统一使用 1-based、
闭区间物理页语义。内部数组索引可以继续使用 0-based，但不得参与节点归属判断。

本方案只统一坐标相关的解析链路。正文 page text 和 token count 继续沿用现有
稳定实现，整页 evidence 渲染也保持现有输出契约。

## 用户故事

1. 作为调用 PageIndex 的 Agent，我希望 native PDF 图片和 Flash 标题使用同一个
   PDF 坐标系统，以便图片位置与标题位置可以直接比较。
2. 作为调用 PageIndex 的 Agent，我希望图片保留稳定的物理页码，以便能够通过
   页面 evidence 定位图片。
3. 作为调用 PageIndex 的 Agent，我希望图片保留页面内边界框，以便视觉证据能够
   精确描述图片在页面中的位置。
4. 作为调用 PageIndex 的 Agent，我希望 native 图片资产由页面视觉区域渲染生成，
   以便图片包含页面上的变换、遮罩和合成效果。
5. 作为调用 PageIndex 的 Agent，我希望图片资产的格式、分辨率和已有 native
   行为保持一致，以便下游 VLM 不需要根据解析器分支处理。
6. 作为调用 PageIndex 的 Agent，我希望图片继续拥有稳定 visual ID 和 asset ID，
   以便在文档 revision 内可靠地追踪同一图片。
7. 作为调用 PageIndex 的 Agent，我希望图片 caption 能够从同页 PDF 文本层中
   确定性提取，以便搜索和视觉判断拥有必要上下文。
8. 作为调用 PageIndex 的 Agent，我希望没有 caption 的图片仍然被保留，以便文本
   层缺失不会导致视觉证据被丢弃。
9. 作为调用 PageIndex 的 Agent，我希望 Flash 已经识别的标题位置能够被图片挂载
   逻辑复用，以便不需要 native 再次猜测哪些文字是标题。
10. 作为调用 PageIndex 的 Agent，我希望同页图片优先归属到图片上方最近的有效
    Flash 标题，以便同一页多个章节时获得更具体的节点归属。
11. 作为调用 PageIndex 的 Agent，我希望跨页图片归属到当前章节范围内最近的前置
    标题，以便章节起始页和延续页都能获得合理 owner。
12. 作为调用 PageIndex 的 Agent，我希望无法可靠区分多个兄弟节点时图片挂到共同
    父节点，以便系统不把不确定的归属伪装成确定的叶子节点。
13. 作为调用 PageIndex 的 Agent，我希望没有正文节点覆盖的图片仍保留在文档级
    visual_index 中，以便不会因为树归属失败而丢失图片。
14. 作为调用 PageIndex 的 Agent，我希望没有节点 owner 的图片仍保留在
    parsed_assets 和 parsed_blocks 中，以便可以通过页面 evidence 和 asset
    evidence 继续读取。
15. 作为调用 PageIndex 的 Agent，我希望节点 evidence 只暴露实际挂载到节点的
    图片资产，以便节点证据不会错误地包含整页或兄弟节点的图片。
16. 作为调用 PageIndex 的 Agent，我希望页面 evidence 能够返回该页的图片 block
    和资产引用，以便处理没有节点 owner 的视觉内容。
17. 作为调用 PageIndex 的 Agent，我希望 extracted-asset evidence 能够按 asset
    ID 读取可用图片，而不暴露 parser 临时路径。
18. 作为调用 PageIndex 的 Agent，我希望资产生成失败时仍能看到 visual locator
    和明确的 unavailable 状态，以便区分图片不存在和资产读取失败。
19. 作为调用 PageIndex 的 Agent，我希望节点的 visual reference 继续包含 visual
    ID、类型、物理页、caption、bbox 和可选 asset ID，以便下游接口保持稳定。
20. 作为调用 PageIndex 的 Agent，我希望内部 page_idx 不泄漏到 PageRef 或节点
    归属逻辑，以便 0-based 和 1-based 语义不会混用。
21. 作为调用 PageIndex 的 Agent，我希望节点起始页和结束页上的图片都能被正确
    处理，以便闭区间边界不会造成遗漏。
22. 作为调用 PageIndex 的 Agent，我希望嵌套节点中的图片挂载到最具体且有证据
    支持的节点，以便章节导航可以缩小到有效范围。
23. 作为调用 PageIndex 的 Agent，我希望树的父节点范围覆盖所有子节点，以便
    页面 fallback 不会在父节点检查阶段提前停止。
24. 作为调用 PageIndex 的 Agent，我希望同页多个兄弟节点发生范围重叠时系统能
    明确降级到共同父节点，以便挂载结果具有可解释的置信度。
25. 作为后端维护者，我希望 Flash 标题位置只作为内部挂载锚点，不进入公开树
    schema，以便下游 contract 不因内部算法增强而变化。
26. 作为后端维护者，我希望 PDFium 图片提取使用确定性页内顺序和 bbox 去重，
    以便重复图片对象不会产生重复 visual 和重复资产。
27. 作为后端维护者，我希望 native 图片提取不依赖 LLM、OCR 或 GPU，以便在
    native fallback 场景中保持可运行和可测试。
28. 作为后端维护者，我希望 native 图片挂载不改变 MinerU 已有 direct owner
    行为，以便两条解析路径可以共用下游 evidence contract。
29. 作为后端维护者，我希望 page text 和 token count 的既有行为保持稳定，以便
    本次视觉挂载修复不会改变树文本输入和摘要输入。
30. 作为后端维护者，我希望整页 evidence 的 PNG 输出契约保持不变，以便调用方
    不需要因为图片挂载改造更新视觉读取流程。
31. 作为后端维护者，我希望 parser diagnostics 能够区分 direct owner、标题锚点
    fallback、共同父节点 fallback 和无 owner，以便后续评估挂载质量。
32. 作为后端维护者，我希望 reference PDF 评估能记录提取数、挂载数、歧义数和
    无 owner 数，以便判断改造是否真正解决 P07 类问题。
33. 作为后端维护者，我希望图片挂载失败不会静默删除文档级记录，以便所有图片
    都可以沿 visual、page block 和 asset manifest 追溯。
34. 作为项目维护者，我希望本次改造只触及坐标相关解析、树范围和挂载逻辑，以便
    控制对下游服务和公共 API 的影响范围。

## 实现决策

### 1. 坐标源与解析边界

- Flash 和 native visual extraction 都使用 PDFium 读取同一份 PDF。
- native 图片枚举使用 PDFium 页面对象，而不是继续依赖 PyMuPDF 的页面字典。
- native 图片位置使用 PDFium 图片对象的页面边界框。
- native 图片裁剪使用 PDFium 页面区域渲染，保持当前“按页面视觉结果生成
  图片资产”的语义。
- caption 候选使用 PDFium 文本对象或文本页矩形；标题语义不由 native 重新识别，
  而由 Flash 的标题候选提供。
- PDFium 的底层文本接口不负责完整 layout analysis。标题分类、标题层级和标题
  顺序继续由 Flash 负责。
- 由于 Flash 和图片来自同一 PDFium 坐标模型，不再引入 PyMuPDF/PDFium 之间的
  坐标原点、页面旋转和页面缩放转换层；仍需对旋转页、裁剪框和页面尺寸做回归验证。

### 2. Flash 标题锚点

- Flash 内部标题候选保留标题文本、物理页码、页面内边界框、布局顺序、节点深度
  和父节点关系。
- 这些信息作为挂载阶段的 transient metadata 或内部映射传递给 visual attachment。
- 公开结构仍只返回现有树字段，不新增 parser-specific 标题坐标字段。
- 标题锚点必须与最终 node ID 有稳定映射；如果 node ID 在树输出阶段生成，则
  挂载映射必须在 node ID 生成后建立。
- 标题锚点不能依赖临时文件路径、对象内存地址或不可复现的遍历副作用。

### 3. 页码语义

统一采用以下字段语义：

| 字段 | 语义 | 基准 |
| --- | --- | --- |
| visual.page | 图片所在物理页 | 1-based |
| physical_page | 对外页面引用 | 1-based |
| start_index | 节点起始物理页 | 1-based，闭区间 |
| end_index | 节点结束物理页 | 1-based，闭区间 |
| visual.page_idx | PDFium/数组内部索引 | 0-based，仅内部使用 |

- 节点归属只能使用 visual.page 与 start_index/end_index 比较。
- page_idx 只能在 PDFium 页面数组或内部页遍历边界转换时使用。
- 不使用 page +/- 1 纠正潜在错误。
- 不因为一页同时被多个节点范围覆盖而扩大范围或创建额外根节点。

### 4. 树范围不变量

- 每个节点的 end_index 不得小于 start_index。
- 每个父节点的 start_index 不得晚于其后代的最早起始页。
- 每个父节点的 end_index 必须不小于所有后代的最大 end_index。
- 兄弟节点可以在边界页重叠，但重叠必须能够被 attachment diagnostics 识别。
- 范围生成应以树层级和后代范围为基础，而不是只根据 DFS 下一项的起始页截断
  父节点。
- 范围不变量需要在树生成后通过确定性校验暴露，而不是由挂载逻辑隐式修正。

### 5. 图片 owner 选择

挂载流程固定为：

1. 清理节点上本次运行生成的视觉字段，避免重复挂载。
2. 优先使用解析器已经提供的 direct owner。
3. 对没有 direct owner 的 visual，筛选其物理页被节点范围覆盖的候选节点。
4. 在 native 路径中，优先使用 Flash 标题锚点进行页内定位：
   - 标题位于图片上方；
   - 标题与图片在同一页面；
   - 标题是当前候选章节范围内最近的有效前置标题。
5. 在 MinerU 路径中，不重新计算 direct owner，不使用 Flash 标题锚点替代
   MinerU 的 block 归属。MinerU direct owner 来自 content block 的标题分区：
   按 MinerU block order 遍历，当前标题之后、下一个标题之前的非标题 block
   归入当前标题对应的节点。
6. 如果页内标题位置不足以唯一判定，则使用页级候选的最深节点。
7. 如果多个兄弟节点仍同时满足条件，则计算候选节点共同父节点并挂到该父节点。
8. 如果没有任何候选节点，则不写入节点 visual_refs，但保留文档级 visual、asset
   和页面 block。

“最近标题”只允许使用 Flash 已确认的标题锚点，不允许把图片上方任意正文行
当作标题。页内几何位置用于消除已识别标题之间的歧义，不重新承担标题识别职责。

### 6. MinerU direct owner 契约

- MinerUBlock 的 direct owner 由内容 block 分区结果决定，而不是由 visual.page、
  节点页范围或 visual bbox 重新推断。
- visual 与 MinerUBlock 的关联优先使用 asset ID；当 block 没有 asset ID 时，
  只有在 page、content type 和 bbox 组合能够唯一匹配 parsed block 的情况下，
  才允许补充关联。
- 关联得到 visual ID 后，使用该 MinerUBlock 所在标题分区的 node ID 作为
  direct owner。
- direct owner 的映射必须是一对一的；同一 visual ID 被多个节点声明时应报告
  错误，不得静默选择一个节点。
- direct owner 是最高置信度的挂载结果，必须优先于任何 page fallback。
- 本次不修改 MinerU 的标题分区、block order 或 direct block ownership 机制。
- MinerU 没有 direct owner 的 visual 才进入共享 page fallback；该 fallback
  遵守统一的父子范围不变量和共同父节点回退规则。
- MinerU 不使用 Flash 标题锚点替代已有 direct owner，因为 MinerU 已经在同一
  内容列表中提供了 block order、标题分区和 block bbox。

### 7. 歧义与诊断

- direct owner、标题锚点 fallback、页级唯一 fallback、共同父节点 fallback 和
  unattached 应在内部 diagnostics 中可区分。
- 共同父节点 fallback 代表“有页面和树范围证据，但无法精确到兄弟节点”，
  不代表图片属于该父节点正文中的确定位置。
- unattached 代表没有正文节点覆盖物理页，不应被解释为图片提取失败。
- diagnostics 不进入必须稳定的公开 HTTP schema；如现有 parser_info 已承载诊断，
  可继续使用现有内部 diagnostics 传递方式。

### 8. visual、asset 和 parsed block contract

- 每个有效 native visual 继续包含稳定 visual ID、类型、1-based page、bbox、caption
  和可选 asset ID。
- native 图片类型继续为 image，不伪装成结构化 table、formula 或 MinerU visual type。
- 每个 native visual 继续对应一个页面 image parsed block；block 携带 page、bbox、
  caption 和可选 asset ID。
- parsed_assets 继续保存稳定 asset ID、物理页、bbox、可用状态和相对资产信息。
- asset staging 继续采用临时 attempt staging、manifest 和发布语义。
- crop 或 staging 失败时保留 visual locator 和 unavailable metadata。
- 无 owner visual 不进入节点 visual_refs，但继续保留在文档级 visual_index、
  parsed_assets 和 parsed_blocks。

### 9. 下游和公共接口

- 不新增 parser-specific Agent endpoint。
- 不改变 DocumentRef、NodeRef、PageRef、ExtractedAssetRef 或现有 evidence
  request/response schema。
- 节点 descriptors 继续只显示节点直接拥有的 compact visual items。
- 节点 evidence 继续从 node.visual_refs 产生 page refs 和 extracted asset refs。
- 页面 evidence 继续从 parsed_blocks 和 parsed_assets 发现该页视觉资产。
- search sidecar 可以继续消费节点 visual_refs 中的 caption 和页码，但不得假设
  visual_refs 一定存在，也不得假设所有图片都有可读 asset。
- 下游不得依赖 attachment_mode 或内部 Flash 标题锚点；这些字段如继续存在，
  只能作为内部 diagnostics 或兼容性字段。

### 10. 解析器范围

- 本次只迁移 native visual extraction 和其坐标相关 caption/crop 逻辑到 PDFium。
- 现有 page text/token count 实现保持不变，以避免改变树文本、摘要和 page text
  的既有行为。
- 现有整页 evidence renderer 保持不变，以避免改变固定 PNG@200dpi 的输出像素和
  读取契约。
- MinerU 解析、MinerU direct block owner、MinerU asset 和既有 evidence 行为保持
  不变。

## 测试决策

测试应验证外部可观察行为和跨模块契约，不测试私有函数调用次数、临时目录名称
或具体 PDFium 对象的内部生命周期。

### 主要测试 seam

优先使用完整 native parser result seam，验证一次解析输出中的 structure、
visual_index、parsed_blocks、parsed_assets 和 diagnostics 是否一致。对于 owner
选择这种需要可控树结构的逻辑，使用现有 attachment seam 构造确定性标题锚点和
视觉记录。最后通过既有 HTTP evidence seam 验证下游 contract。

### PDFium native extraction

- 数字 PDF 中的图片对象数量与 visual 数量一致。
- 图片 visual 的 page 使用 1-based，page_idx 只在内部使用。
- 图片 bbox 有效、有限、方向正确，并与 PDFium 页面坐标一致。
- 图片资产按页面区域渲染，能够保留图片变换、遮罩和合成效果。
- 同页同 bbox 的重复对象不会重复生成 visual 或 asset。
- caption 位于图片上方、下方和缺失时，结果符合既有 caption contract。
- 旋转页面、非默认 CropBox、不同页面尺寸和边界图片能够稳定处理。
- staging 未配置、crop 失败和资产发布失败时，visual locator 仍然保留。
- 资产 ID 不依赖临时目录或绝对路径。

### Flash heading anchor

- Flash 标题候选包含稳定的页码、bbox、布局顺序和节点映射。
- 公开 structure 不暴露内部标题锚点。
- 同一标题锚点在树输出和 visual attachment 阶段能够映射到同一 node ID。
- 标题在同页多个章节中可以按 Flash 标题位置区分。
- 标题坐标与 PDFium 图片 bbox 使用同一页面坐标语义。

### Tree range invariants

- 父节点范围覆盖所有子节点范围。
- 节点 start_index/end_index 使用 1-based 闭区间。
- 起始页、结束页和嵌套节点边界均可通过校验。
- 同页多个兄弟节点的范围重叠会产生可识别诊断，而不是静默选择第一个节点。

### Attachment behavior

- direct owner 优先于所有 page fallback。
- MinerU visual 通过 direct block partition 获得 owner 时，不依赖节点页范围。
- MinerU asset ID 关联失败或没有唯一 page/content type/bbox 匹配时，visual
  进入共享 fallback，而不是被静默丢弃。
- 同页且图片位于标题下方时，能够选择对应 Flash 标题节点。
- 跨页图片能够选择当前候选章节范围内最近的前置标题。
- 多个兄弟节点无法区分时，图片挂到共同父节点。
- 唯一覆盖节点时挂到最深节点。
- 没有覆盖节点时，visual、asset 和 parsed block 保留，但任何节点都没有该 visual_ref。
- 同一 visual ID 一次挂载只出现一次。
- 节点 visual_ref 保留 page、bbox、caption 和 asset ID，不泄漏 page_idx 或临时路径。
- MinerU 同一 visual ID 被多个 direct block 声明时，解析过程报告重复 ownership
  错误。

### Reference PDF evaluation

至少对 P07 和已有 native visual evaluation corpus 运行回归评估，记录：

- native visual 提取总数；
- asset 可用数；
- direct owner 数；
- Flash heading fallback 数；
- page fallback 数；
- common ancestor fallback 数；
- unattached 数；
- 每页和每个 node 的 visual 分布；
- P07 第 7 页图片是否从完全无 owner 变为可追溯的节点或共同父节点归属。

评估产物统一写入本地 artifacts 区域，不作为公开运行时数据，不提交临时缓存和
渲染中间文件。

### Downstream contract

- 节点 descriptors 的 visual_items 字段结构不变。
- 节点 evidence 继续生成合法 PageRef 和 ExtractedAssetRef。
- 页面 evidence 能返回无 owner 图片对应的 image block 和 asset ref。
- extracted asset evidence 能读取可用 PNG，并在不可用时返回明确状态。
- search sidecar 对有 caption 和无 caption 的 visual 均不崩溃。
- MinerU 相关测试和现有 HTTP backend contract 测试不回归。

## 非目标

- 不要求 native tree 与 MinerU tree 在标题、层级、node ID 或范围上完全一致。
- 不要求每个 PDF 物理页都有正文节点覆盖。
- 不实现封面、前言、空白页或正文页的独立分类器。
- 不使用 page +/- 1、扩大范围或 synthetic root 掩盖树范围错误。
- 不把同页多个兄弟节点中的第一个候选当作默认正确 owner。
- 不让 native 通过正文行样式重新识别标题。
- 不让 MinerU 通过页面范围或 Flash 标题锚点重算已有 direct owner。
- 不从矢量绘制命令推断图表、表格或公式边界。
- 不对扫描页执行 OCR。
- 不把 native 图片识别为结构化表格、图表、公式或 MinerU 等价视觉类型。
- 不生成结构化 table_body、公式 LaTeX 或复杂版面语义。
- 不迁移现有 PyPDF2 page text/token count 逻辑。
- 不迁移现有整页 evidence 的 PyMuPDF renderer。
- 不新增 parser-specific Agent workflow、视觉查询接口或 API schema 分支。
- 不把任务状态、树搜索、充分性判断、VLM 决策或最终答案下沉到 PageIndex。
- 不引入 LLM、OCR、GPU 或新的外部运行时依赖。

## 补充说明

### 与上一版方案的关系

上一版方案已经覆盖 native visual、图片裁剪资产、caption、parsed blocks、资产
manifest 和现有 evidence contract。本规范不重复定义这些能力的基础形式，而是
在保留兼容性的前提下替换坐标来源，并增加 Flash 标题锚点和树范围修复。

### P07 的预期行为

P07 第 7 页的图片不应再因为父节点范围提前结束而完全找不到候选节点。修复范围
不变量后，系统先使用 Flash 标题锚点尝试定位到更具体的节点；若 5.2 和 5.3
等兄弟节点仍无法仅凭页内位置确定，则挂到共同父节点，并通过 diagnostics 标记
这是歧义回退，而不是把图片错误地归给某个兄弟节点。

### 完成标准

本规范实施完成必须同时满足：

1. Flash 标题和 native visual 的坐标相关判断使用 PDFium。
2. 父节点范围覆盖全部后代节点。
3. direct owner、标题锚点 fallback、共同父节点 fallback 和 unattached 语义
   可区分。
4. 正文范围内的图片都能挂到有证据支持的最具体节点，或在歧义时挂到共同父节点。
5. 无 owner 图片继续保留在 visual、asset 和 page block 记录中。
6. 节点、页面和资产 evidence contract 不变。
7. P07 和 reference corpus 的图片提取、资产可用性和挂载结果通过回归评估。
8. MinerU、PyPDF2 page text/token count、整页 evidence renderer 和 HTTP schema
   没有非目标范围内的回归。

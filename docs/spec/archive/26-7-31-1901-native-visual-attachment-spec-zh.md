# Native PDF 图片挂载规范

状态：已完成

本规范对应的 native visual、图片资产、parsed block、caption 和 evidence
contract 工作已完成。后续的 PDFium 坐标统一、Flash 标题锚点和 MinerU 范围
一致性工作由新的 native PDFium spec 与 execution plan 管理。

## 问题陈述

当前 PDF 后端已经有页面、树节点、视觉引用和解析资产等多个证据层次，
但 native PDF 路径对嵌入图片的支持不完整，容易出现以下问题：

- PDF 中存在嵌入图片，但 native 解析结果没有稳定的图片定位信息；
- 图片的内部 0-based 页索引与对外 1-based 物理页码混用，导致图片与树节点
  的页范围比较不一致；
- 图片已经被解析或暂存，但没有挂到对应正文节点，Agent 通过节点证据时看不到
  图片资产；
- 一张图片的提取记录、页面 block、树节点引用和资产 manifest 之间缺少稳定的
  关联；
- 图片挂载失败时，如果直接丢弃记录，页面级 evidence 和 VLM fallback 也会失去
  该图片。

本问题不要求 native tree 与 MinerU tree 在标题、层级、节点 ID 或章节范围上
完全一致。需要解决的是同一文档内部的页码语义、图片记录和现有 evidence contract
之间的一致性。

## 解决方案

扩展 native PDF 解析路径，使其能够从数字 PDF 中生成确定性的图片 visual、
页面 image block 和可读取的 PNG asset，并复用现有 PageIndex tree 与 evidence
流程。

图片提取使用同一 PDF 的 PyMuPDF 页面视图读取 image block 和显示坐标，使用
固定的 `png@200dpi` 页面裁剪生成资产。图片通过其 1-based 物理页码寻找覆盖该页
的最深正文节点，并加入该节点的 `visual_refs`。

页码约定统一为：

- `physical_page`、`visual.page`、`start_index`、`end_index` 使用 1-based；
- `start_index` 和 `end_index` 表示闭区间；
- `page_idx` 只用于解析器内部数组或 PyMuPDF 0-based 索引，不参与节点归属比较。

树不需要覆盖 PDF 的所有物理页面。封面、前言、空白页或没有被正文树识别的页面
上的图片可以没有节点 owner。此类图片不得被删除，仍保留在文档级
`visual_index`、`parsed_assets` 和 `parsed_blocks` 中，并可通过页面级 evidence
发现。只有找到正文节点 owner 的图片才进入 `node.visual_refs`。

## 用户故事

1. 作为调用 PageIndex 的 Agent，我希望 native PDF 能返回稳定的图片定位信息，
   以便在需要时准确定位图片所在的物理页和坐标。
2. 作为调用 PageIndex 的 Agent，我希望图片页码使用统一的物理页语义，以便不会
   因 0-based 和 1-based 混用而把图片挂到错误章节或漏掉图片。
3. 作为调用 PageIndex 的 Agent，我希望正文中的图片自动挂到覆盖该页的最深节点，
   以便通过节点导航获取与章节相关的视觉证据。
4. 作为调用 PageIndex 的 Agent，我希望节点上的视觉引用包含图片 ID、类型、页码、
   bbox、caption 和可选 asset ID，以便在不读取 parser 内部路径的情况下继续检索。
5. 作为调用 PageIndex 的 Agent，我希望同一页的图片能够通过现有页面 evidence
   读取，以便即使图片没有正文节点 owner，也不会失去页面级视觉证据。
6. 作为调用 PageIndex 的 Agent，我希望通过节点 evidence 获取正文节点关联的
   `PageRef` 和 `ExtractedAssetRef`，以便按已有流程读取页面文本和图片资产。
7. 作为调用 PageIndex 的 Agent，我希望通过页面 evidence 发现图片 asset ID，
   以便处理没有节点 owner 的图片或没有命中章节检索的图片。
8. 作为调用 PageIndex 的 Agent，我希望通过 extracted-asset evidence 读取 PNG，
   以便将图片交给后续 VLM 或其他视觉处理组件。
9. 作为调用 PageIndex 的 Agent，我希望图片裁剪包含 PDF 页面上的 mask、overlay、
   transform 和 compositing 效果，以便获得实际显示结果而不是未合成的原始图片对象。
10. 作为调用 PageIndex 的 Agent，我希望图片 ID 在不同 staging 根目录下保持稳定，
    以便文档版本不因本地临时路径变化而产生不同的图片身份。
11. 作为调用 PageIndex 的 Agent，我希望同一页、同一 bbox 的重复 image block 只
    产生一个 visual 和一个 asset，以便避免重复证据和重复资产。
12. 作为调用 PageIndex 的 Agent，我希望图片 caption 能从同页 PDF text layer
    中确定性提取，以便视觉证据包含可搜索的上下文。
13. 作为调用 PageIndex 的 Agent，我希望 caption 提取不依赖 LLM、OCR 或 GPU，
    以便 native fallback 在没有外部模型服务时仍然可用。
14. 作为调用 PageIndex 的 Agent，我希望没有 caption 的图片仍然保留 visual，
    以便图片不会因为文本层缺失而被误判为无效。
15. 作为调用 PageIndex 的 Agent，我希望嵌入式表格图片保持 `type="image"`，
    以便 native parser 不伪装成 MinerU 的结构化表格能力。
16. 作为调用 PageIndex 的 Agent，我希望 native parser 无法识别的矢量图、文本表格、
    扫描页或非嵌入视觉内容仍可通过整页渲染 evidence 处理，以便视觉能力有可靠的
    fallback。
17. 作为调用 PageIndex 的 Agent，我希望没有配置 asset staging 时仍能获得 visual
    locator 和明确的 unavailable metadata，以便能够区分“图片不存在”和“资产暂未
    配置或生成失败”。
18. 作为调用 PageIndex 的 Agent，我希望单个图片裁剪或 staging 失败不会删除其
    visual locator，以便仍能通过页面渲染获取完整页面。
19. 作为调用 PageIndex 的 Agent，我希望 native 和 MinerU 共用同一套下游 visual、
    page、node 和 asset evidence contract，以便调用方不需要根据 parser 类型分支。
20. 作为后端维护者，我希望 native 图片功能不修改 Flash 内部建树逻辑，以便降低
    对现有 tree 行为的回归风险。
21. 作为后端维护者，我希望图片挂载只依赖现有节点页范围和物理页码，不通过
    `page ± 1` 之类的补偿隐藏索引错误，以便页码问题能够被测试和诊断发现。
22. 作为后端维护者，我希望没有节点 owner 的 visual 被保留而不是静默删除，以便
    解析结果中的 visual、页面 block 和资产清单保持可追溯。
23. 作为后端维护者，我希望 native 解析能记录提取数、去重数、可用资产数、不可用
    资产数和耗时，以便评估解析质量和性能。
24. 作为后端维护者，我希望资产发布具有临时 staging 和 manifest 事务语义，以便
    解析失败时 caller-owned 资产目录不会留下部分 native 资产。

## 实现决策

- 图片提取属于 native PDF parsing boundary，不修改 Flash 内部实现。
- native parser 继续使用现有 PyPDF2 页面文本和 token 计算，同时使用 PyMuPDF
  读取 image block、显示 bbox 和 text-layer line bbox。
- bbox 必须是有限的四数字坐标，不能反向、越界或包含非法值；非法 bbox 的 visual
  locator 不进入有效图片记录。
- 去重键为物理页码加规范化 bbox；保留顺序按物理页和页面出现顺序确定。
- 图片 crop 使用固定 `png@200dpi` profile，并从显示页面裁剪，不直接复制 PDF 原始
  image object。
- caption 只使用同页 text layer，候选优先级为图片下方、图片上方、水平重叠或同一
  文本栏；相邻且属于同一 caption 的文本行可以合并。
- caption 前缀识别覆盖 `Figure`、`Fig.`、`Table`、`图` 和 `表` 等形式；没有候选
  时使用空字符串。
- native visual 使用现有兼容 MinerU 的记录形状，图片类型固定为 `image`，不填充
  native 无法提供的结构化 `table_body`、`latex` 等能力。
- asset ID 使用稳定的 native source namespace、物理页码、视觉顺序、内容类型和
  bbox 生成，不把临时目录或绝对路径纳入身份输入。
- 有 asset staging 时，图片先写入临时 attempt staging，再写 manifest 并发布到
  caller-owned staging；没有 staging 时写入 unavailable metadata。
- 单个 crop 或 staging 失败时，资产记录标记为 unavailable，并保留 visual locator
  和安全的失败原因。
- 现有 native 文本 parsed block 保持顺序语义；每个图片增加一个确定性的 image
  parsed block，并在可用时携带 `asset_id`。
- visual 挂载使用现有的最深页范围匹配逻辑。覆盖判断采用
  `start_index <= visual.page <= end_index`。
- 正文范围以现有 tree 节点为准，不新增独立的正文页分类器。
- 不要求树覆盖所有 PDF 物理页；无 owner 的 visual 不视为解析失败，也不挂到相邻
  节点或 synthetic root。
- 无 owner 的 visual、asset 和 page block 继续保留在文档级结果中；节点 evidence
  只返回实际挂在该节点上的 visual asset refs，页面 evidence 仍可返回该页的 image
  block 和 asset refs。
- 不新增 parser-specific Agent API，不改变已有 request/response schema，也不让
  下游根据 parser 类型读取 visual。
- MinerU 的直接 block owner 和现有行为保持不变；本规范只要求 native 路径遵守相同
  的下游 evidence contract。
- native 路径保持 CPU-only，不调用 LLM、OCR 或 GPU。

## 测试决策

测试应验证外部可观察行为和跨模块 contract，不测试临时目录名称、私有 helper
调用次数或具体实现细节。

测试 seam 按以下优先级使用：

1. native parser result seam：验证 visual、asset、parsed block、bbox、页码、caption
   和诊断 metadata。
2. tree attachment seam：使用确定性的页面树和视觉记录，验证正文图片挂到最深节点，
   节点边界页不发生 off-by-one，重复 visual 不重复挂载，无 owner visual 不被删除。
3. HTTP evidence seam：通过现有页面、节点和资产 evidence contract，验证页面 block、
   page refs、node asset refs、asset bytes 和 unavailable 状态。

测试场景至少包括：

- 数字 PDF 中有一张嵌入图片和图片下方 caption；
- caption 位于图片上方；
- caption 缺失；
- 同一页和同一 bbox 的重复 image block；
- 没有图片的页面；
- 图片位于正文节点的起始页和结束页；
- 图片位于嵌套节点覆盖的页面，并挂到最深覆盖节点；
- 图片位于没有正文节点 owner 的页面，确认 visual、asset、parsed block 仍保留，
  但不会出现在任何节点的 `visual_refs`；
- `page_idx=0` 对应 `physical_page=1`，并验证不会发生页码偏移；
- 非法、越界、反向或非有限 bbox；
- staging 根目录变化时 asset ID 和相对路径稳定；
- 未配置 staging 时返回 unavailable metadata；
- crop 失败时 locator 保留且 caller-owned staging 不发布失败资产；
- native 解析失败时不向 caller-owned staging 发布部分资产；
- `/agent/evidence/pages` 返回 image block 和 asset refs；
- `/agent/evidence/refs` 对有 owner 的节点返回 page refs 和 extracted asset refs；
- `/agent/evidence/assets` 能读取可用 PNG，并不暴露源文件路径；
- MinerU 既有 visual、tree 和 evidence 行为不回归。

测试应使用确定性生成的数字 PDF 和 mock/fixture 数据，不依赖 LLM、网络、OCR、
GPU 或外部 MinerU 服务。对现有 reference PDF 的评估输出放在本地 artifacts 区域，
不作为运行时数据或公开 API 的一部分。

## 非目标

- 不要求 native tree 与 MinerU tree 结构、标题、节点 ID 或页面范围完全相同。
- 不要求所有 PDF 物理页都有正文节点覆盖。
- 不实现封面、前言、空白页或正文页的独立分类算法。
- 不使用 page ± 1、扩大范围或 synthetic root 来掩盖 tree page-range 错误。
- 不从矢量绘图命令推断图表边界。
- 不对扫描页执行 OCR。
- 不把 native 图片识别为结构化表格、图表、公式或候选 visual type。
- 不生成结构化 `table_body`、公式 LaTeX 或 MinerU 等价的复杂布局结果。
- 不新增 parser-specific Agent workflow、visual 查询 API 或 schema 分支。
- 不修改 Flash 内部的页面分析、标题检测或树构建算法。
- 不将任务状态、树搜索策略、充分性判断或最终答案下沉到 PageIndex backend。
- 不引入 LLM、GPU 或新的外部运行时依赖。

## 补充说明

当前的“挂载遗漏”需要区分两种情况：

1. 正文图片已经提取，但因页码基准或闭区间解释不一致而没有挂到节点。这属于本
   规范要解决的问题；统一物理页语义并覆盖节点边界测试后，正文图片应能进入正确
   的最深节点。
2. 图片位于封面、前言、空白页或没有正文节点的页面。这不再被视为节点挂载失败，
   但图片仍保留在文档级 visual、asset 和 page block 记录中，并通过页面级 evidence
   提供访问路径。

本规范的完成标准是：native 数字 PDF 能产生稳定、可追溯的图片 visual 和资产；
正文图片能通过现有树和节点 evidence 访问；无 owner 图片不会被静默丢弃；无法由
native 识别的视觉内容仍能通过整页渲染交给调用方的 VLM；MinerU 既有行为不变。

# Native PDF 图片保守节点归属规范

状态：已完成（2026-07-31）

实施状态：本规范已按对应 execution plan 落地；Flash heading-anchor owner 已移除，
PDFium extraction、range containment、MinerU direct owner 和公开 evidence contract
保持不变。

## 问题陈述

上一阶段已经完成 PDFium native 图片提取、Flash 标题锚点、Flash/MinerU
父子范围修复、visual attachment diagnostics 和 reference PDF evaluation。
图片提取遗漏和父节点范围提前结束的问题已经解决。

但 P07 的实际结果表明，“图片上方最近的 Flash 标题”不能稳定代表图片的语义
章节：

- 学术论文中的 figure 和 table 可能被排版系统浮动到所属章节标题之前；
- 同一物理页可能同时包含上一章节正文、下一章节标题和多个浮动图片；
- 图片物理位置与正文引用位置可能不同；
- 多栏布局会使几何上的上方、下方和最近距离不等同于阅读顺序；
- 仅靠标题 bbox、图片 bbox 和页码，可能得到确定但错误的叶子节点 owner。

P07 第 7 页的 Figure 5 图片面板位于 5.2 标题之前，但正文在 5.2 中解释
Figure 5。现有 heading-anchor owner 规则因此把 Figure 5 稳定地挂到了 5.1。
该结果解决了“没有 owner”，但没有解决“语义 owner 正确”。

要精确恢复浮动图片的语义归属，需要额外处理 caption group、figure/table
编号、正文引用、跨栏阅读顺序或版面语义。这超出了本项目当前对 native parser
的成本和复杂度要求。

本规范选择保守归属：不强求 native visual 精确挂到语义叶子章节。当页码范围
无法唯一确定一个最深节点时，挂到候选节点的最近共同父节点；没有共同节点时，
只保留文档级 visual 和页面级 evidence。

## 解决方案

移除 Flash heading-anchor owner 选择路径。Flash 标题 bbox、标题顺序和图片 bbox
不再用于决定 visual owner。

图片挂载采用以下确定性优先级：

1. 解析器已经提供 direct owner 时，使用 direct owner；
2. 没有 direct owner 时，找出覆盖 visual 物理页的全部节点；
3. 如果只有一个最深候选节点，挂到该节点；
4. 如果存在多个同深度兄弟候选，挂到它们的最近共同父节点；
5. 如果多个候选没有共同节点，例如分别属于多个 root，则不挂到任何节点；
6. 无节点 owner 的 visual 继续保留在 visual_index、parsed_assets 和
   parsed_blocks 中，并可通过页面 evidence 和 asset evidence 读取。

祖先节点与唯一子节点同时覆盖页面不属于歧义。此时选择更深的子节点。
只有多个无法互相包含的最深候选节点才触发共同父节点回退。

MinerU direct owner 保持最高优先级。MinerU 只有在 visual 没有 direct owner
时才进入上述共享 fallback。

PDFium native extraction、caption 提取、图片 crop、稳定 asset ID、范围修复和
现有下游 evidence contract 全部保留。

## 用户故事

1. 作为调用 PageIndex 的 Agent，我希望图片不会被确定性地挂到错误叶子章节，
   以便节点导航不会制造虚假的语义归属。
2. 作为调用 PageIndex 的 Agent，我希望页面只命中一个最深节点时图片继续挂到
   该节点，以便没有歧义的页面保持具体导航能力。
3. 作为调用 PageIndex 的 Agent，我希望页面同时命中多个兄弟节点时图片挂到最近
   共同父节点，以便保留章节级相关性而不猜测具体子章节。
4. 作为调用 PageIndex 的 Agent，我希望只有父节点和一个子节点同时覆盖页面时
   图片挂到子节点，以便正常的层级 coverage 不被错误视为歧义。
5. 作为调用 PageIndex 的 Agent，我希望多个 root 节点重叠且没有共同节点时图片
   保留在文档级结果中，以便系统不会任意选择一个 root。
6. 作为调用 PageIndex 的 Agent，我希望无 node owner 图片仍能通过页面 evidence
   发现，以便保守归属不会造成视觉证据丢失。
7. 作为调用 PageIndex 的 Agent，我希望无 node owner 图片的 asset 仍可读取，
   以便后续 VLM 能够检查图片。
8. 作为调用 PageIndex 的 Agent，我希望节点 visual_refs 继续包含 visual ID、
   类型、物理页、caption、bbox 和可选 asset ID，以便下游 contract 不变化。
9. 作为调用 PageIndex 的 Agent，我希望 common ancestor visual 保留原始 page
   和 bbox，以便仍能回到准确物理位置。
10. 作为调用 PageIndex 的 Agent，我希望 MinerU 已有 direct owner 不被保守
    fallback 降级，以便 MinerU block-level 归属能力得到保留。
11. 作为调用 PageIndex 的 Agent，我希望 native visual 不再依赖标题与图片的
    几何距离确定 owner，以便浮动 figure 不会被误挂到前一章节。
12. 作为调用 PageIndex 的 Agent，我希望多栏 PDF 不需要伪造单一阅读顺序，
    以便 native fallback 保持可解释。
13. 作为调用 PageIndex 的 Agent，我希望 parent range 继续覆盖全部 child，
    以便节点页面 evidence 和 fallback 候选完整。
14. 作为调用 PageIndex 的 Agent，我希望 node visual summary 能显示共同父节点
    拥有的 visual，以便搜索和导航可以发现较粗粒度视觉证据。
15. 作为调用 PageIndex 的 Agent，我希望视觉证据不被复制到多个兄弟节点，
    以便避免重复命中和互相冲突的 owner。
16. 作为调用 PageIndex 的 Agent，我希望同一 visual ID 一次解析只挂载一次，
    以便 visual、asset 和 node 引用保持一一对应。
17. 作为后端维护者，我希望 owner 选择只依赖 direct owner、树结构和页码范围，
    以便算法容易测试和解释。
18. 作为后端维护者，我希望移除只为 visual owner 服务的 Flash heading-anchor
    metadata，以便减少内部接口和坐标数据流。
19. 作为后端维护者，我希望保留 PDFium native visual extraction，以便图片
    枚举、caption 和 crop 继续使用已经验证的实现。
20. 作为后端维护者，我希望保留 Flash 和 MinerU range containment 修复，
    以便父子节点范围不再违反树不变量。
21. 作为后端维护者，我希望 diagnostics 能区分 direct owner、唯一页 fallback、
    common ancestor fallback 和 unattached，以便评估归属质量。
22. 作为后端维护者，我希望 diagnostics 不再报告 heading-anchor owner，
    以便评估结果反映新的实际算法。
23. 作为后端维护者，我希望 P07 回归检查节点分布，而不仅检查 owner 总数，
    以便发现“全部有 owner 但挂错节点”的问题。
24. 作为后端维护者，我希望既有 HTTP 和 search contract 不变化，以便本次内部
    简化不要求调用方升级。
25. 作为后端维护者，我希望无共同父节点的 visual 不触发 synthetic root，
    以便树结构不因视觉 fallback 改变。
26. 作为项目维护者，我希望不实现 caption-reference 语义链接，以便改动规模与
    native parser 的定位相符。
27. 作为项目维护者，我希望新策略可以通过人工树 fixture 完整验证，以便测试
    不依赖复杂真实 PDF 才能发现边界错误。
28. 作为项目维护者，我希望 reference evaluation 记录 common ancestor 和
    document-level fallback，以便保守策略的代价可见。

## 实现决策

### 1. 已完成能力保持不变

- Native visual extraction 继续使用 PDFium。
- PDFium 图片对象枚举、Form XObject 变换、canonical bbox、caption 和页面 crop
  行为保持不变。
- visual_index、parsed_assets、parsed_blocks 和资产 manifest 行为保持不变。
- stable asset ID 和 transactional staging 行为保持不变。
- Flash 和 MinerU 的 parent range containment 修复保持不变。
- 页码继续使用 1-based 物理页和闭区间节点范围。
- page_idx 继续仅作为 0-based 内部索引。

### 2. 移除 Flash heading-anchor owner

- 删除 visual attachment 对 heading anchor 列表的输入。
- 删除根据标题 bbox、图片 bbox、标题页码和标题顺序选择 owner 的逻辑。
- 删除只为 visual owner 传递的 Flash heading-anchor metadata。
- 删除 heading-anchor owner 的 attachment mode 和计数。
- 删除 Flash heading anchor count 等只服务于该 owner 路径的 diagnostics。
- Flash 标题检测和 tree construction 本身继续保留；本规范不移除 Flash 建树。
- PDFium geometry 继续服务 native visual extraction，不因 heading anchor
  移除而回退到 PyMuPDF。

### 3. direct owner

- direct owner 是最高优先级。
- MinerU direct owner 继续由 content block 标题分区和 visual-block 关联生成。
- direct owner 存在时不执行 page fallback 或 common ancestor fallback。
- 同一 visual ID 被多个 direct owner 声明时继续视为错误。
- 本规范不修改 MinerU block order、title partition 或 asset linking。

### 4. page candidate

- 候选节点必须具有有效 node ID、start_index 和 end_index。
- 候选节点必须满足 start_index <= visual.page <= end_index。
- 候选搜索不得因为父节点本身不覆盖页面而提前停止遍历；range containment
  应保证合法树中父节点覆盖 child。
- 对候选按树深度分组，只保留最大深度的候选用于 owner 决策。
- 更浅的 ancestor 候选不参与兄弟歧义计数。

### 5. 唯一最深节点

- 最大深度只有一个候选时，将 visual 挂到该节点。
- 即使该节点的 ancestor 也覆盖页面，结果仍然是唯一最深节点。
- 该模式记为 page fallback 或 unique page fallback。
- 该模式不读取 visual bbox、caption 或标题位置。

### 6. 最近共同父节点

- 最大深度存在多个候选时，计算这些候选 node ID 的最近共同父节点。
- 最近共同父节点必须是公开 tree 中真实存在的节点。
- visual 只挂到一次最近共同父节点，不复制到候选 children。
- 该结果代表保守导航归属，不宣称 visual 属于父节点中的某个具体子章节。
- common ancestor visual 保留完整 visual locator 和 asset reference。
- diagnostics 记录 common ancestor fallback 和 ambiguous page。

### 7. 没有共同节点

- 多个最深候选属于不同 root 且没有共同 node 时，不选择任意 root。
- 不创建 synthetic document root。
- visual 不进入任何 node.visual_refs。
- visual 继续保留在文档级 visual_index、parsed_assets 和 parsed_blocks。
- 页面 evidence 和 asset evidence 继续提供访问路径。
- diagnostics 将该情况记录为 ambiguous 和 unattached。

### 8. attachment diagnostics

保留或提供以下内部计数：

- direct_visual_ref_count；
- page_fallback_visual_ref_count；
- unique_page_fallback_visual_ref_count；
- common_ancestor_visual_ref_count；
- ambiguous_page_visual_ref_count；
- unattached_visual_ref_count；
- invalid_range_count；
- range_containment_correction_count。

移除：

- heading_anchor_visual_ref_count；
- flash_heading_anchor_count；
- heading-anchor attachment mode；
- 仅用于标题锚点 owner 的内部 metadata。

diagnostics 可以继续进入 parser_info 或本地 evaluation，但不是新的稳定 HTTP
contract。

### 9. 节点聚合

- common ancestor fallback 写入该父节点的直接 visual_refs。
- visual_ref_count 和 visual_pages 继续聚合该节点及 descendants。
- visual_summary 可以描述父节点直接持有的 visual locator。
- children 不继承或复制父节点的 common ancestor visual_refs。
- search sidecar 继续读取最终 node.visual_refs，不需要知道 owner 决策过程。

### 10. 公共接口

- 不新增或删除 Agent endpoint。
- 不改变 DocumentRef、NodeRef、PageRef 或 ExtractedAssetRef。
- 不改变 node descriptors 中 visual item 的字段。
- 不改变 parsed page、asset 或 rendered page evidence。
- 不向公开 structure 添加 ambiguity、heading anchor 或 parent path 字段。
- attachment mode 在公开结构序列化前继续移除。

## 测试决策

测试以 attachment seam 为主要行为边界，使用确定性树和 visual fixture 验证 owner
选择。完整 native parser result 和 HTTP evidence 作为集成与 contract seam。

测试只验证外部可观察结果和 diagnostics，不测试私有 helper 调用次数。

### Attachment 测试

- direct owner 在页面存在多个候选时仍然获胜。
- 页面只有一个 root/leaf 候选时挂到该节点。
- parent 和唯一 child 同时覆盖时挂到 child。
- 多个同深度 sibling 候选时挂到最近共同父节点。
- 三个或更多 sibling 候选时仍只挂一次共同父节点。
- 候选位于不同 subtree、但存在共同祖先时挂到最近共同祖先。
- 多个 root 候选没有共同 node 时保持 unattached。
- 没有任何 covering node 时保持 unattached。
- 同一 visual ID 重复输入时只挂载一次。
- 无效 page、node range 或 node ID 有明确处理。
- attachment 不读取或要求 visual bbox。
- attachment 不接收或产生 heading-anchor owner。

### Range 测试

- Flash parent end 覆盖所有 descendant end。
- MinerU parent end 覆盖所有 descendant end。
- sibling boundary-page overlap 允许存在。
- range containment 不会把 child visual 复制到 parent。
- invalid range diagnostics 保持可用。

### MinerU 测试

- MinerU direct owner 保持原节点。
- MinerU direct owner 不受 sibling page overlap 影响。
- MinerU visual 没有 direct owner 时进入共享 fallback。
- MinerU 多 root fallback 没有共同节点时保留全局 visual。
- duplicate direct ownership 继续报错。

### Native parser 测试

- PDFium 图片提取数量不回归。
- visual、asset 和 parsed block 一一对应。
- caption、bbox、crop 和 asset availability 不回归。
- native 不再生成或传递 Flash heading-anchor owner metadata。
- parser_info 不再出现 heading-anchor owner 计数。
- common ancestor 和 unattached diagnostics 正确。

### P07 回归

P07 必须验证：

- 9 个 visual 和 9 个可用 asset 继续保留；
- 第 7 页 6 个 visual 不再全部挂到 5.1；
- 第 7 页多个最深 sibling 候选统一回退到 5. Discussion；
- 第 7 页结果记录为 common ancestor fallback；
- 不声称 Figure 4 或 Figure 5 已精确归属到 5.1、5.2 或 5.3；
- 页面 evidence 仍能读取全部 visual 和 asset；
- parent range correction 和 invalid range 指标保持正确；
- evaluation report 展示 visual owner node ID 和 node title，而不只展示 owner 数量。

对于其他边界页：

- 有唯一最深节点时保持具体 owner；
- 多 root 重叠且没有共同节点时允许 unattached，但必须保留全局记录；
- evaluation 必须把该结果列为保守 document-level fallback，而不是提取失败。

### HTTP 和下游测试

- node descriptors 只返回最终 owner 节点的 visual items。
- common ancestor 节点 evidence 返回对应 asset refs。
- unattached visual 仍可通过 page evidence 和 asset evidence 读取。
- search sidecar 在 common ancestor 或无 owner 情况下不崩溃。
- 公开 response 不出现 heading anchor 或 attachment mode。
- MinerU 和 native 使用同一 evidence contract。

## 非目标

- 不实现 figure/table caption 编号与正文引用的语义链接。
- 不根据 Fig. 5、Figure 5、Table 3 等引用推断章节 owner。
- 不恢复学术排版系统的 float placement 语义。
- 不实现跨栏或跨页阅读顺序推断。
- 不使用 LLM、VLM 或 OCR 判断 visual 的语义章节。
- 不要求 native visual 精确挂到 leaf node。
- 不用标题 bbox、图片 bbox 或几何距离解决 sibling overlap。
- 不改变 MinerU direct owner。
- 不移除 PDFium native visual extraction。
- 不回退到 PyMuPDF native visual 坐标。
- 不撤销 Flash 或 MinerU range containment 修复。
- 不消除合法 sibling boundary overlap。
- 不创建 synthetic root。
- 不删除无 owner visual、asset 或 parsed block。
- 不修改公开 HTTP schema。
- 不改变 Agent 的树搜索、VLM 决策或最终答案职责。

## 补充说明

### 与上一阶段的关系

上一阶段的 PDFium migration 和 heading-anchor owner 实现视为已完成基线。本规范
不是对上一阶段未完成工作的补充，而是基于真实 reference evaluation 得出的后续
策略调整。

保留上一阶段中已经证明有效的部分：

- PDFium 图片提取；
- canonical bbox；
- Form XObject transform composition；
- caption 和 crop；
- asset staging；
- parent range containment；
- global visual retention；
- downstream evidence contract。

只替换 owner selection：

- 从“Flash heading anchor 优先”改为“direct owner 优先，随后 unique deepest
  或 nearest common ancestor”。

### 精度取舍

common ancestor fallback 是有意降低节点精度。它避免错误叶子归属，但会使节点
检索结果更粗。

调用方仍可通过：

- visual.page；
- visual.bbox；
- caption；
- parsed page blocks；
- rendered page；
- extracted asset；

进一步检查视觉内容。是否调用 VLM、读取相邻页面或判断语义归属仍由调用 Agent
负责。

### 完成标准

本规范完成必须同时满足：

1. Flash heading-anchor owner 路径被移除。
2. PDFium native extraction 和 range containment 保持通过。
3. MinerU direct owner 保持最高优先级。
4. 唯一最深节点正常挂载。
5. sibling overlap 挂到最近共同父节点。
6. 多 root 无共同节点时保留文档级 visual。
7. P07 第 7 页不再错误挂到 5.1。
8. diagnostics 和 evaluation 能区分 unique、common ancestor 和 unattached。
9. 公开 HTTP、search 和 evidence contract 不变。
10. targeted tests、全量 tests 和 reference evaluation 通过。

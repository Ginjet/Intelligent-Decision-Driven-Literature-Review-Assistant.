# Native PDF 图片保守节点归属执行计划

状态：已完成（2026-07-31）

实施记录：已移除 Flash heading-anchor owner metadata，保留 range diagnostics，
并将 attachment 简化为 direct owner、unique page、common ancestor 和
document-level retention。新的 reference report 见
`.local/artifacts/native-visual-evaluation/native-common-ancestor-tree-2026-07-31/REPORT.md`。

## 1. 计划定位

本计划对应：

docs/spec/26-7-31-native-visual-common-ancestor-attachment-spec-zh.md

上一阶段已经实现并完成验收的能力包括：

- PDFium native visual extraction；
- PDFium Form XObject transform composition；
- canonical bbox；
- native caption、crop、asset staging 和 manifest；
- Flash heading-anchor owner；
- Flash/MinerU parent range containment；
- visual attachment diagnostics；
- P06、P07 和 ASIL reference evaluation。

本计划不重新实现这些基础能力。它是一次 owner selection 简化：

1. 删除 Flash heading-anchor owner 路径；
2. 保留 MinerU direct owner；
3. 没有 direct owner 时只使用 page range 和 tree hierarchy；
4. 唯一最深节点继续挂载；
5. 多个最深兄弟候选挂到最近共同父节点；
6. 没有共同节点时保留为文档级 visual；
7. 更新 diagnostics、测试和 reference evaluation。

## 2. 变更目标

### 2.1 用户可见结果

- 不再把浮动 figure 根据“图片上方最近标题”错误挂到前一章节。
- Native visual 在没有歧义时仍可挂到具体节点。
- Native visual 在 sibling overlap 时挂到共同父节点。
- 多 root overlap 没有共同节点时不伪造 owner。
- 无 node owner visual 仍可通过 page evidence 和 asset evidence 读取。
- MinerU direct owner 不变。
- HTTP 和 Agent evidence contract 不变。

### 2.2 工程目标

- 删除只为 visual owner 服务的 Flash heading-anchor metadata。
- 删除 heading bbox 与 image bbox 的 owner 比较算法。
- 减少 page_index_flash 与 pdf_tree 之间的私有 metadata。
- 保留 range containment correction 和 invalid range diagnostics。
- 保留 PDFium geometry 对 native visual extraction 的作用。
- 用一个共享 page fallback 实现 native 和 MinerU 无 direct owner 场景。

### 2.3 完成标准

以下条件全部满足后才能标记为已完成：

1. visual attachment 不再接收 heading_anchors。
2. 代码中不再存在 heading-anchor owner selector。
3. Flash 不再为 visual owner 生成或传递 heading anchors。
4. range containment correction 和 diagnostics 继续工作。
5. MinerU direct owner 测试通过。
6. 唯一最深节点、共同父节点和无共同节点行为通过测试。
7. P07 第 7 页 visual 不再挂到 5.1。
8. P07 第 7 页 visual 挂到 5. Discussion。
9. P07 多 root overlap visual 保留为文档级记录。
10. targeted tests、全量 tests 和 reference evaluation 通过。

## 3. 当前实现基线

### 3.1 Flash heading-anchor 数据流

当前实现包含：

- page_index_flash 的私有 include anchors 参数；
- Flash extract_toc 的 include anchors 参数；
- outline_to_dict_tree 的 return heading anchors 参数；
- outline serialization 期间保存 heading、parent 和 depth；
- Flash main 将 heading raw bbox 转换为 canonical bbox；
- Flash result 返回私有 heading anchor 列表；
- pdf_tree 读取 heading anchor 列表并传给 visual attachment；
- parser_info 记录 Flash heading anchor count。

这些内容只为 native visual owner 提供标题位置。新策略不再使用标题位置，因此
应删除。

### 3.2 Attachment 当前流程

当前 attach_visual_evidence 的优先级是：

1. direct owner；
2. heading-anchor owner；
3. unique page fallback；
4. common ancestor fallback；
5. unattached。

新流程应改为：

1. direct owner；
2. unique page fallback；
3. common ancestor fallback；
4. unattached。

### 3.3 必须保留的范围修复

Flash outline serialization 已增加：

- child range 自底向上向 parent 传播；
- range containment correction count；
- invalid range validation。

MinerU tree serialization也已增加：

- child end_index 向 parent 传播；
- range diagnostics；
- direct owner 不受范围扩展影响。

这些改动不属于 heading-anchor owner，应完整保留。

### 3.4 必须保留的 PDFium 能力

Native visual extraction 已迁移到 PDFium，并依赖共享 geometry helper：

- 页面 view box 和 rotation；
- PDFium bbox 到 canonical bbox 的转换；
- Form XObject transform；
- image object 去重；
- 页面区域 crop。

删除 Flash anchor 后，共享 geometry helper 仍由 native extraction 使用，不得
删除或回退到 PyMuPDF。

## 4. 最终 owner 算法

### 4.1 输入

Attachment 只需要：

- structure；
- visual_index；
- page_count；
- 可选 owner_node_ids；
- 是否输出 extended diagnostics。

不再需要：

- heading_anchors；
- heading bbox；
- heading order；
- heading depth metadata；
- image 与 heading 的几何距离。

### 4.2 节点索引

一次遍历 structure，建立：

- node_by_id；
- parent_by_id；
- node depth；
- node record 列表。

每个候选节点必须有：

- 有效 node_id；
- 正整数 start_index；
- 不小于 start_index 的 end_index；
- 不超过 page_count 的 end_index。

### 4.3 direct owner

对每个 visual：

1. 清洗 visual ref；
2. 检查 visual ID 是否重复；
3. 查找 owner_node_ids 中的 direct owner；
4. direct owner node ID 存在于 structure 时直接挂载；
5. direct owner 不执行 page fallback；
6. direct owner mode 和计数保持不变。

MinerU direct owner 继续使用该路径。

### 4.4 page candidates

没有 direct owner 时：

1. 找出所有 start_index <= visual.page <= end_index 的节点；
2. 没有候选时标记 unattached；
3. 计算候选最大 depth；
4. 只保留最大 depth 的候选；
5. 更浅 ancestor 不参与 sibling ambiguity。

### 4.5 唯一最深节点

最大 depth 只有一个候选时：

- visual 挂到该节点；
- mode 为 page fallback；
- page fallback count 增加；
- unique page fallback count 增加；
- ambiguous count 不增加。

该规则覆盖：

- 单一 root；
- parent 和唯一 child 同时覆盖；
- 多层 ancestor 与一个 leaf 同时覆盖。

### 4.6 多个最深候选

最大 depth 有多个候选时：

1. 根据 parent_by_id 构造每个候选的 ancestor path；
2. 查找所有候选共有的最近 node；
3. 有最近共同父节点时挂到该节点；
4. mode 为 common ancestor；
5. common ancestor count 增加；
6. ambiguous page count 增加；
7. visual 只挂一次，不复制到 children。

### 4.7 没有共同节点

多个最深候选属于不同 root 时，可能没有共同 node：

- 不选择第一个候选；
- 不选择标题最近的候选；
- 不创建 synthetic root；
- visual 不进入任何 node.visual_refs；
- ambiguous page count 增加；
- unattached count 增加；
- visual、asset 和 page block 保持不变。

文档级 visual_index 在这里承担虚拟 document owner 的作用，但不新增公开
document visual_refs 字段。

## 5. 阶段 0：基线与工作区检查

### 5.1 工作项

- 检查 git status，保留现有实现和用户修改。
- 使用 CodeGraph 确认 heading-anchor owner 的完整调用路径。
- 记录当前 targeted tests 和 reference evaluation。
- 保存当前 P07 owner 分布：
  - page 4：1 visual；
  - page 6：2 visuals；
  - page 7：6 visuals；
  - 当前 9 visuals 均由 heading anchor owner。
- 确认 .local/artifacts 中的评估产物被 Git 忽略。

### 5.2 基线命令

PowerShell：

    $env:PYTHONDONTWRITEBYTECODE='1'
    $env:UV_CACHE_DIR='.local/runtime/uv-cache'
    uv run --frozen pytest tests/backend/test_native_pdfium_geometry.py tests/backend/test_visual_attachment_fallbacks.py tests/backend/test_native_visual_attachments.py -q --basetemp .local/runtime/pytest-tmp-common-ancestor-baseline

### 5.3 退出条件

- 当前 tests 通过或已记录既有失败；
- 当前 P07 report 可读取；
- heading-anchor symbols 和调用方清单已确定；
- 没有修改代码。

## 6. 阶段 1：拆除 Flash heading-anchor metadata

### 6.1 Flash public API

涉及：

- index_tree/flash/api.py；
- page_index_flash。

工作项：

- 删除私有 include anchors 参数；
- page_index_flash 不再请求 heading anchors；
- 保持默认返回 doc_name、doc_title 和 structure；
- 如 range diagnostics 仍需要私有通道，将参数改为 diagnostics-only，而不是
  保留 anchors 命名和行为；
- 保持已有 mock 和测试对 page_index_flash 单参数调用兼容。

### 6.2 Flash pipeline

涉及：

- index_tree/flash/main.py；
- extract_toc。

工作项：

- 删除 heading_anchors 列表；
- 删除 raw heading bbox 到 canonical bbox 的转换；
- 删除只为 anchors 引入的 geometry import；
- 删除私有 heading anchor result；
- 保留 structure；
- 保留 range diagnostics；
- page_meta 继续服务 Flash 自身页面处理，不因为删除 anchor 而误删。

### 6.3 Outline serialization

涉及：

- index_tree/flash/outline_assembly/assembly.py；
- outline_to_dict_tree。

删除：

- return heading anchors 参数；
- anchor_records；
- heading raw bbox；
- heading order/depth/parent anchor serialization；
- heading anchor tuple return。

保留：

- 原始 title/tree serialization；
- DFS page boundary；
- heading appears at page top 逻辑；
- parent range propagation；
- invalid range validation；
- range containment correction count。

为了保留 diagnostics，可选择：

1. 使用 return_diagnostics 私有参数，返回 structure 和 diagnostics；或
2. 新增内部 diagnostics-only wrapper。

推荐方案是 return_diagnostics 私有参数，因为改动最小，且不会把 diagnostics
写入公开 structure。

### 6.4 验证

- 搜索代码中不再有 heading_anchors 或 raw heading anchor 结果；
- page_index_flash 默认返回 shape 不变；
- Flash range correction 测试继续通过；
- Flash main 不再依赖 canonical bbox 做 visual owner。

## 7. 阶段 2：简化 pdf_tree 集成

### 7.1 Flash 调用

涉及：

- index_tree/infrastructure/parsing/pdf_tree.py；
- native PageIndex Flash branch。

工作项：

- 将 run Flash helper 从 include anchors 改为 diagnostics-only；
- 删除 raw_heading_anchors；
- 删除 flash_heading_anchors；
- 删除 parser_info flash heading anchor count；
- 保留 range_diagnostics 合并；
- 保留 tree_builder 和 doc_title。

### 7.2 Native attachment

Native Flash branch 调用 attach_visual_evidence 时：

- 不传 heading_anchors；
- 继续传 structure、visual_index 和 page_count；
- 继续打开 extended diagnostics；
- 继续把 attachment diagnostics 合并到 parser_info；
- 继续避免覆盖 tree builder 已经提供的 range diagnostics；
- 继续在公开 structure 前清理 attachment mode。

### 7.3 MinerU attachment

MinerU branch：

- 继续传 owner_node_ids；
- 不传 heading anchors；
- 继续 extended diagnostics；
- 继续清理 attachment mode；
- 不修改 checkpoint schema；
- 不修改 direct owner construction。

### 7.4 退出条件

- pdf_tree 不再定义或读取 Flash heading anchors；
- parser_info 不再出现 flash heading anchor count；
- native 与 MinerU 都通过同一个 page fallback；
- range diagnostics 仍存在。

## 8. 阶段 3：简化 visual attachment

### 8.1 imports 与接口

涉及：

- index_tree/infrastructure/parsing/visuals.py。

删除：

- 不再使用的 Sequence import；
- 只为 heading bbox 验证使用的 math import；
- heading_anchors 参数；
- heading-anchor docstring；
- anchors_by_node 索引。

保留：

- Mapping；
- node walking；
- covering nodes；
- common ancestor；
- page fallback；
- clear attachment modes；
- visual aggregation。

### 8.2 删除 heading owner helper

完整删除：

- heading fallback owner helper；
- same-page heading distance；
- previous-page heading order；
- horizontal gap；
- heading anchor ambiguity；
- heading-anchor attachment mode。

### 8.3 主循环

主循环调整为：

1. direct owner；
2. covering candidates；
3. page fallback owner；
4. ambiguous diagnostics；
5. common ancestor 或 unattached；
6. visual ref append；
7. diagnostics；
8. aggregate。

### 8.4 diagnostics

删除：

- heading_anchor_visual_ref_count。

保留：

- direct_visual_ref_count；
- page_fallback_visual_ref_count；
- unique_page_fallback_visual_ref_count；
- common_ancestor_visual_ref_count；
- ambiguous_page_visual_ref_count；
- unattached_visual_ref_count；
- invalid_range_count；
- range_containment_correction_count。

page_fallback_visual_ref_count 的语义保持为唯一 page fallback，不把 common
ancestor 重复计入。report 应分别展示两者。

### 8.5 find deepest helper

find_deepest_covering_node 可以继续：

- 唯一最深节点时返回 node；
- 多个最深候选时返回 None。

Attachment 主路径使用 page fallback owner，以便多候选时可以返回共同父节点。

### 8.6 退出条件

- visuals.py 中无 heading owner 逻辑；
- attachment API 不接受 heading anchors；
- common ancestor 和 unattached 行为可独立测试；
- direct owner 优先级不变；
- public visual_refs 不含 attachment mode。

## 9. 阶段 4：测试改造

### 9.1 删除旧测试

删除或重写只证明以下行为的测试：

- 图片选择同页上方最近标题；
- heading anchor owner count；
- Flash heading anchor metadata 传递；
- parser_info flash heading anchor count。

不要删除：

- PDFium geometry；
- PDFium image extraction；
- range containment；
- MinerU direct owner；
- common ancestor；
- global visual retention；
- HTTP evidence contract。

### 9.2 Attachment 测试矩阵

在 tests/backend/test_visual_attachment_fallbacks.py 覆盖：

| 场景 | 预期 |
| --- | --- |
| direct owner + 多个 page candidates | direct owner |
| root + 唯一 child | child |
| 多层 ancestor + 唯一 leaf | leaf |
| 两个 sibling | common parent |
| 三个 sibling | common parent |
| 两个 subtree leaf | 最近共同祖先 |
| 两个 root | unattached |
| 无 covering node | unattached |
| duplicate visual ID | 只挂一次 |
| invalid range | invalid diagnostics |

每个测试同时检查：

- visual_refs 所在节点；
- siblings 不含重复 refs；
- diagnostics；
- attachment mode 在内部存在时正确；
- clear attachment modes 后不公开。

### 9.3 MinerU 测试

保留并扩展：

- direct owner 在 parent range 修复前后保持同一 node；
- direct owner 胜过 sibling ambiguity；
- missing direct owner 进入 common ancestor；
- multiple root 无共同节点时保留 global visual；
- duplicate visual ownership 报错；
- MinerU parent containment correction 不回归。

### 9.4 Native parser 测试

更新 tests/backend/test_native_visual_attachments.py：

- mock page_index_flash 不再需要 include anchors；
- native branch 不再读取 heading anchors；
- parser_info 不含 heading anchor count；
- unique page fallback 仍挂载；
- common ancestor visual 仍生成 node asset refs；
- unattached visual 仍生成 page asset refs；
- PDFium extraction 和 asset staging 测试不变。

### 9.5 Geometry 测试

tests/backend/test_native_pdfium_geometry.py 保持：

- upright；
- rotation；
- CropBox；
- Form XObject；
- canonical bbox；
- crop available。

只删除与 Flash heading anchor canonical bbox 直接相关、且不再有其他用途的断言。

## 10. 阶段 5：P07 和 reference evaluation

### 10.1 新输出目录

输出到：

    .local/artifacts/native-visual-evaluation/native-common-ancestor-tree-2026-07-31/

不要覆盖已完成的 PDFium heading-anchor evaluation。

### 10.2 新报告列

报告至少包含：

| 字段 | 含义 |
| --- | --- |
| Direct owner | MinerU 等 block-level owner |
| Unique page | 唯一最深节点 |
| Common ancestor | sibling ambiguity 回退 |
| Document-level | 无共同 node，保留全局 |
| Unattached | node.visual_refs 中无 owner |
| Invalid ranges | 非法节点范围 |
| Range corrections | parent containment 修正 |

删除 Heading owner 列。

### 10.3 P07 预期

P07 第 7 页：

- v0004-v0009 共 6 个 visual；
- 最深候选为 5.1、5.2 和 5.3；
- 最近共同父节点为 0014 / 5. Discussion；
- 6 个 visual 全部挂到 0014；
- common ancestor count 至少增加 6；
- 5.1、5.2、5.3 不直接拥有这 6 个 visual；
- 不再报告 heading owner。

P07 第 6 页：

- 需要重新检查最大深度候选；
- 如果候选跨 4. Experiments 与 5. Discussion 两个 root，tree 中没有共同 node；
- visual 应保持 document-level/unattached；
- visual_index、asset 和 page block 必须继续存在；
- report 必须明确这是保守 fallback，不是提取失败。

P07 第 4 页：

- 如果只有一个最深候选，继续挂到该节点；
- report 记录 unique page。

### 10.4 其他 reference PDF

P06 和 ASIL：

- visual/asset 数量不得下降；
- owner 数量允许因保守策略减少；
- common ancestor 或 document-level 数量必须可见；
- 不以“全部 visual 有 node owner”作为成功条件；
- 人工抽查至少一个 sibling overlap 页面；
- 资产文件与 manifest 保持一一对应。

### 10.5 报告验收

报告必须同时展示：

- visual ID；
- page；
- caption；
- owner mode；
- owner node ID；
- owner node title；
- 无 owner 原因。

不能只用 owner count 证明正确性。

## 11. 阶段 6：HTTP 和下游验证

### 11.1 Node descriptors

- common ancestor visual 出现在共同父节点 visual_items；
- children 不出现该 visual；
- document-level visual 不出现在任意 node descriptor；
- visual item shape 不变。

### 11.2 Node evidence

- common ancestor NodeRef 返回 visual asset refs；
- unique node fallback 返回 visual asset refs；
- document-level visual 不通过错误 NodeRef 返回；
- parent range page refs 继续覆盖 children。

### 11.3 Page evidence

- 所有 visual 都可以按 physical page 发现；
- document-level visual 仍返回 image block 和 asset ref；
- unavailable asset 仍有稳定错误；
- rendered page evidence 不变。

### 11.4 Search sidecar

- common ancestor visual caption 可进入父节点 visual text；
- children 不重复索引；
- document-level visual 只影响文档级 visual count，不伪造 node hit；
- visual_refs 缺失时不崩溃。

## 12. 验证命令

### 12.1 Targeted tests

PowerShell：

    $env:PYTHONDONTWRITEBYTECODE='1'
    $env:UV_CACHE_DIR='.local/runtime/uv-cache'
    uv run --frozen pytest tests/backend/test_visual_attachment_fallbacks.py tests/backend/test_native_visual_attachments.py tests/backend/test_native_pdfium_geometry.py -q --basetemp .local/runtime/pytest-tmp-common-ancestor-targeted

### 12.2 MinerU 和 tree tests

    $env:PYTHONDONTWRITEBYTECODE='1'
    $env:UV_CACHE_DIR='.local/runtime/uv-cache'
    uv run --frozen pytest tests/ -k "mineru or visual or tree" --basetemp .local/runtime/pytest-tmp-common-ancestor-tree

### 12.3 全量 tests

    $env:PYTHONDONTWRITEBYTECODE='1'
    $env:UV_CACHE_DIR='.local/runtime/uv-cache'
    uv run --frozen pytest tests/ --basetemp .local/runtime/pytest-tmp-common-ancestor-full

每次使用新的 basetemp，避免 Windows 全局临时目录权限问题。

### 12.4 静态检查

- git diff --check；
- 搜索 heading_anchors；
- 搜索 heading_anchor_visual_ref_count；
- 搜索 flash_heading_anchor_count；
- 搜索 heading-anchor attachment mode；
- 检查 page_index_flash public return shape。

## 13. 实施文件清单

### 13.1 预计修改

- index_tree/flash/api.py
  - 删除 anchors 私有参数，保留 diagnostics-only 能力。
- index_tree/flash/main.py
  - 删除 anchor 生成和 geometry 转换。
- index_tree/flash/outline_assembly/assembly.py
  - 删除 anchor serialization，保留 range propagation/diagnostics。
- index_tree/infrastructure/parsing/pdf_tree.py
  - 删除 anchor 读取和传递。
- index_tree/infrastructure/parsing/visuals.py
  - 删除 heading owner，保留 direct/page/common ancestor。
- tests/backend/test_visual_attachment_fallbacks.py
  - 替换 heading owner 测试。
- tests/backend/test_native_visual_attachments.py
  - 更新 native integration 和 diagnostics。
- tests/backend/test_native_pdfium_geometry.py
  - 仅在存在 anchor-specific 断言时调整。

### 13.2 明确不修改

- index_tree/pdfium_geometry.py 的 native extraction contract；
- native image enumeration 和 crop；
- assets staging 和 manifest；
- MinerU block linking 和 direct owner；
- public API schemas；
- EvidenceService public contract；
- rendered page implementation；
- PyPDF2 page text/token count。

## 14. 风险与处理

### 14.1 Node owner 数量下降

这是预期结果，不是回归。

处理：

- report 区分 common ancestor 和 document-level；
- 页面 evidence 保证 visual 可访问；
- 不再用 unattached count 必须为 0 作为验收标准。

### 14.2 P07 第 6 页变为 document-level

原因：

- 页面可能同时被两个 root 的最深 descendants 覆盖；
- tree 没有共同 node；
- 策略禁止 synthetic root 和任意选择。

处理：

- 保留 visual/asset/page block；
- report 明确无共同 ancestor；
- 通过 page evidence 访问；
- 不恢复 heading heuristic。

### 14.3 删除 anchors 时误删 range diagnostics

处理：

- 将 outline diagnostics 和 anchor result 分离；
- 先增加 diagnostics-only 测试；
- 保留 range correction count；
- P07 验证 correction count 和 invalid count。

### 14.4 删除 Flash geometry import 时误伤 native PDFium

处理：

- 只删除 Flash main 中 anchor-specific import；
- 保留共享 geometry module；
- 保留 pdf_backend 的 native geometry 调用；
- 运行 geometry 和 Form XObject tests。

### 14.5 common ancestor 被当作语义 owner

处理：

- diagnostics 明确 mode；
- spec 说明它是保守导航归属；
- report 展示 mode；
- 不向 children 复制；
- Agent 仍可读取 page、caption、bbox 和 asset。

### 14.6 旧缓存或 checkpoint 含 anchors

Native Flash 不使用 MinerU checkpoint。若本地 evaluation 或缓存保留旧 parser_info：

- 使用新的 artifact 输出目录；
- 不混用旧 summary；
- 不要求兼容旧的内部 heading-anchor diagnostics；
- document revision 由当前解析结果重新生成。

## 15. 提交与回滚顺序

建议按以下逻辑分组：

1. 删除 Flash anchor metadata，保留 range diagnostics；
2. 简化 attachment 和 pdf_tree；
3. 更新 tests；
4. 更新 evaluation/report；
5. 更新 spec/plan 状态。

每组修改后运行对应 targeted tests。

回滚时：

- 可以单独回滚 attachment 简化；
- 不回滚 PDFium extraction；
- 不回滚 Flash/MinerU range containment；
- 不回滚 MinerU direct owner；
- 不覆盖已完成的旧 reference artifacts。

## 16. 交付清单

- [x] Flash heading-anchor owner metadata 已删除。
- [x] heading owner selector 已删除。
- [x] attachment API 不再接收 heading anchors。
- [x] page_index_flash public shape 保持不变。
- [x] range diagnostics 保留。
- [x] PDFium native extraction 保留。
- [x] MinerU direct owner 保留。
- [x] unique deepest fallback 通过。
- [x] common ancestor fallback 通过。
- [x] multiple root document-level fallback 通过。
- [x] global visual/asset/block retention 通过。
- [x] P07 page 7 挂到 5. Discussion。
- [x] P07 page 6 保守结果有明确报告。
- [x] P06/ASIL visual 和 asset 数量不回归。
- [x] HTTP evidence contract 通过。
- [x] search sidecar 通过。
- [x] targeted tests 通过。
- [x] 全量 tests 通过。
- [x] 新 reference evaluation 完成。
- [x] git diff --check 通过。
- [x] 临时 basetemp 和 scratch 已清理。

## 17. 完成后文档状态

实施完成后：

- 将本 plan 状态改为已完成；
- 将对应 common-ancestor spec 状态改为已完成；
- 保留上一阶段 PDFium spec/plan 的已完成状态；
- 在本 plan 中记录最终测试命令和结果；
- 在本 plan 中记录新的 report 路径；
- 不修改 docs/backend-api.md，除非实现意外改变公开 contract。

最终验证：targeted tests `40 passed`，MinerU/tree 子集 `36 passed`，全量 tests
`141 passed`（使用短 basetemp；计划中的长 basetemp 会触发既有 Windows 路径长度
测试失败）。`git diff --check`、heading-anchor 搜索和新的 P07/reference
evaluation 均已完成。公开 HTTP、search 和 evidence contract 未改变，因此未修改
`docs/backend-api.md`。

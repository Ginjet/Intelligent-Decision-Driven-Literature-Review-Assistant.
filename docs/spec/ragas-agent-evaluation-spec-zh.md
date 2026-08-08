# Ragas Agent 评测接入规范

状态：已确认（OpenCode Go 接入修订，2026-08-08）

适用范围：使用 `reference/test` 中的版本化测试集，对现有 PageIndex Agent 进行隔离、可复现的端到端 RAG 评测

稳定边界：`docs/backend-api.md`、现有 Agent Gateway 合同、现有 Attempt checkpoint 合同

## Problem Statement

当前 PageIndex Agent 已能围绕冻结的文档范围执行检索、证据读取、研究判断和答案生成，但项目缺少一条
稳定的离线评测路径，无法用统一指标回答以下问题：

- Agent 的回答是否覆盖参考答案中的事实；
- Agent 的回答是否得到本轮实际读取证据的支持；
- Agent 实际读取的证据是否精确且覆盖回答所需信息；
- Agent 面对语料无法支持的问题时，是否能够诚实拒答；
- 单论文、跨论文、文本、表格、图片和公式问题之间是否存在明显质量差异；
- Agent 或 Ragas 评审失败时，结果是否可定位、可恢复且不会污染日常工作区。

`reference/test` 已提供 115 条 LLM-adjudicated gold 用例，其中 97 条可回答、18 条不可回答，覆盖 10 篇
论文、92 条单论文问题和 23 条跨论文问题。该测试集明确要求系统被测端只能接收
`test_cases[].input.question_zh`；参考答案、claims、evidence、manifest 和定位信息不得进入 Agent 上下文。

直接把 Ragas 引入 Agent 运行路径，或为了评测改变 Prompt、研究循环、`TurnResult`、PageIndex API，都会让
评测设施反向影响被测对象，降低结果可信度并带来现有功能回归风险。只使用最终答案和 citation 页码又不足以
运行 Ragas 的 Faithfulness、Context Precision 和 Context Recall，因为这些指标需要 Agent 实际读取的证据
正文。因此需要一条与生产行为隔离、但能在完成态取得真实 Observation 的评测路径。

## Solution

提供一个独立的离线 Ragas 评测工具，以“已完成 Attempt”作为唯一逻辑测试接缝：

1. 采集阶段通过现有 Agent Gateway 创建会话、设置完整语料范围、提交问题并读取 Turn 终态。
2. 采集阶段使用同一 `attempt_id`，从该次隔离运行的最终 checkpoint 中只读提取 Agent 本轮实际创建的
   Observation 文本和 revision-bound 来源定位。
3. 采集阶段只读取测试用例的 ID 和 `question_zh`，不得加载或传递 gold 内容。
4. 评分阶段在采集完成后独立加载 gold，构造统一评分记录，并按 Ragas 0.4.3 collections 指标各自的参数合同
   调用评分器。
5. 可回答用例使用 Ragas 的 Factual Correctness、Faithfulness、Context Precision 和 Context Recall。
6. 不可回答用例使用适用的 Ragas 回答正确性指标，并单独报告确定性的正确拒答结果；不适用的检索指标记为
   `not_applicable`，不得以 0 分代替。
7. 每次评测使用独立 PageIndex workspace、Agent 数据库、session 数据库、端口和输出目录，不读取或修改日常
   Agent 状态。
8. Ragas 评分失败可以独立重试，不得因此重新运行 Agent 或改变已采集回答。

### 评测数据流

```mermaid
flowchart LR
    subgraph SOURCE["只读评测输入"]
        DATASET["gold dataset<br/>115 cases"]
        MANIFEST["corpus manifest<br/>文件身份与 SHA-256"]
        PDFS["reference/test/paper<br/>10 篇 PDF"]
    end

    subgraph COLLECT["collect 阶段：不得加载 gold 内容"]
        INPUT_LOADER["受限 Case Loader<br/>只输出 case_id + question_zh"]
        CORPUS_LOADER["Corpus Loader<br/>只校验并导入 10 篇 PDF"]
        ISOLATION["隔离运行环境<br/>workspace / Agent DB / session DB / ports"]
        PAGEINDEX["隔离 PageIndex Backend"]
        GATEWAY["现有 Agent Gateway"]
        CONVERSATION["每个 case 新建 Conversation"]
        SCOPE["设置全量 10 文档 scope"]
        TURN["提交 question_zh<br/>串行执行 Turn"]
        TERMINAL["轮询稳定终态<br/>completed / failure / timeout"]
        SQLITE["隔离 Agent SQLite"]
        CHECKPOINT["同一 attempt_id 的<br/>最终 completed checkpoint"]
        OBSERVATIONS["Observation Projection<br/>保留创建顺序和真实正文"]
        CASES["不可变采集产物 cases.jsonl<br/>question / response / contexts / status"]
    end

    subgraph SCORE["score 阶段：采集结束后才加载 gold"]
        GOLD_LOADER["Gold Loader<br/>answerability / reference answer<br/>claims / evidence / locators"]
        FIELDS["统一评分字段<br/>user_input = question_zh<br/>response = assistant_content<br/>reference = reference_answer_zh<br/>retrieved_contexts = Observation texts"]
        FC["FactualCorrectness<br/>response + reference"]
        FAITH["Faithfulness<br/>user_input + response<br/>+ retrieved_contexts"]
        CP["ContextPrecision<br/>user_input + reference<br/>+ ordered retrieved_contexts"]
        CR["ContextRecall<br/>user_input + reference<br/>+ retrieved_contexts"]
        ABSTAIN["不可回答判定<br/>公开 outcome/research_status<br/>检索指标 = not_applicable"]
        AUDIT["审计/分组元数据<br/>gold quotes / paper / page / evidence type<br/>Observation IDs / source refs"]
        REPORT["逐 case scores.jsonl<br/>summary.json / report.md"]
    end

    DATASET -->|"仅投影 id 和 question_zh"| INPUT_LOADER
    MANIFEST --> CORPUS_LOADER
    PDFS --> CORPUS_LOADER
    CORPUS_LOADER --> ISOLATION
    ISOLATION --> PAGEINDEX
    ISOLATION --> GATEWAY
    PAGEINDEX -->|"DocumentRef + revision"| SCOPE
    GATEWAY --> CONVERSATION
    CONVERSATION --> SCOPE
    INPUT_LOADER -->|"唯一 case 内容"| TURN
    SCOPE --> TURN
    TURN --> TERMINAL
    TERMINAL --> SQLITE
    SQLITE --> CHECKPOINT
    CHECKPOINT --> OBSERVATIONS
    TERMINAL --> CASES
    OBSERVATIONS -->|"retrieved_contexts"| CASES

    DATASET -->|"collect 完成后读取完整 gold"| GOLD_LOADER
    CASES --> FIELDS
    GOLD_LOADER -->|"reference"| FIELDS
    FIELDS --> FC
    FIELDS --> FAITH
    FIELDS --> CP
    FIELDS --> CR
    CASES -->|"outcome / research_status"| ABSTAIN
    GOLD_LOADER -->|"answerability"| ABSTAIN
    GOLD_LOADER -->|"gold evidence 仅供审计"| AUDIT
    OBSERVATIONS -->|"IDs / refs 仅供审计"| AUDIT
    FC --> REPORT
    FAITH --> REPORT
    CP --> REPORT
    CR --> REPORT
    ABSTAIN --> REPORT
    AUDIT --> REPORT

    FORBIDDEN["禁止路径<br/>reference answer / claims / gold quotes / locators<br/>不得进入 Agent 或改变 scope"]
    GOLD_LOADER -.-> FORBIDDEN

    classDef forbidden fill:#fff1f1,stroke:#c62828,color:#7f0000;
    class FORBIDDEN forbidden;
```

四项首版 Ragas 指标不直接消费 gold evidence quotes 或 `reference_contexts`。gold evidence 只用于结果审计、
paper/evidence-type 分层和人工排查；真正传给 Context Precision/Recall 的 reference 是
`gold.reference_answer_zh`。

评测工具是 Agent 的调用方和离线观察者，不属于 `pageindex_agent`、`index_tree` 或 PageIndex 后端的正式
运行职责。生产默认路径不加载 Ragas，不新增公开评测 API，也不改变 Agent 的回答行为。

## User Stories

1. 作为 Agent 开发者，我希望用版本化 gold 测试集运行真实 Agent，以便获得可重复比较的质量基线。
2. 作为 Agent 开发者，我希望评测输入严格限于 `question_zh`，以便避免参考答案或证据定位泄漏造成虚高分数。
3. 作为 Agent 开发者，我希望每条用例使用全量 10 篇论文作为候选范围，以便评测真实文档选择能力，而不是由
   gold 替 Agent 预选论文。
4. 作为 Agent 开发者，我希望每条用例使用独立的新会话，以便历史回答不会污染单轮基准结果。
5. 作为 Agent 开发者，我希望采集阶段调用现有 Gateway，而不是绕过应用服务直接运行内部研究函数，以便验证
   用户实际使用的端到端路径。
6. 作为评测维护者，我希望取得 Agent 实际读取的 Observation 正文，以便 Faithfulness 和 Context 指标基于
   真实证据，而不是 citation 页码或 gold 证据的替代品。
7. 作为评测维护者，我希望 Observation 保持创建顺序，以便 Context Precision 能反映证据排序和选择效率。
8. 作为评测维护者，我希望导航候选、树摘要和 locator 不被计作 retrieved context，以便指标只评估正式证据读取。
9. 作为评测维护者，我希望视觉 finding 与其原始页面定位一并保留并显式标记，以便文本评审不会被误解为原始
   图像评审。
10. 作为 Agent 开发者，我希望同时看到回答事实正确性和证据忠实度，以便区分“答案错误”和“答案正确但证据
    不支持”两类问题。
11. 作为 Agent 开发者，我希望同时看到 Context Precision 和 Context Recall，以便区分读取了太多无关证据和
    漏读关键证据两类检索问题。
12. 作为 Agent 开发者，我希望不可回答用例单独统计正确拒答，以便不会把拒答能力混入可回答问题平均分。
13. 作为 Agent 开发者，我希望按单论文、跨论文、证据类型和论文分组查看结果，以便快速定位能力短板。
14. 作为 Agent 开发者，我希望 Agent 执行失败与 Ragas 评分失败分开记录，以便基础设施错误不会被伪装成 0 分。
15. 作为 Agent 开发者，我希望 Ragas 评分失败后只重试评分，以便避免非确定性的 Agent 重跑改变基线样本。
16. 作为评测维护者，我希望每条结果以追加式记录保存，以便长时间运行中断后可以从尚未完成的 case 继续。
17. 作为评测维护者，我希望每次运行记录数据集、代码、配置和模型指纹，以便不同结果可以追溯和比较。
18. 作为评测维护者，我希望评测 LLM 与被测 Agent 模型分别配置，以便清楚区分生成模型和评审模型。
19. 作为项目维护者，我希望评测依赖不进入 Agent 的默认运行路径，以便日常安装、启动和生产行为保持不变。
20. 作为项目维护者，我希望所有评测状态和生成结果位于统一的本地输出区域，以便仓库根目录不积累运行产物。
21. 作为项目维护者，我希望评测不删除、替换或重建未知 workspace 数据，以便失败或误配置不会造成数据损失。
22. 作为项目维护者，我希望有一个低成本的分层 smoke 集，以便在完整 115 条付费运行前验证采集、证据映射和
    Ragas 评分主路径。
23. 作为项目维护者，我希望完整评测保持串行 Agent 执行和有界 Ragas 并发，以便遵守现有单活跃 Turn 约束并
    控制评审成本。
24. 作为项目维护者，我希望低指标结果也被视为有效评测结论，以便实现不会通过降低验收标准或过滤差结果制造
    “成功”。

## Implementation Decisions

### 1. 评测边界

- 评测采用离线黑盒模式，不在用户界面或生产请求中提供评测开关。
- 唯一逻辑测试接缝是持久化的已完成 Attempt。Gateway 负责产生真实 Turn，Attempt checkpoint 负责提供该
  Turn 的真实研究上下文；二者必须通过同一个 `turn_id` 和 `attempt_id` 关联。
- 系统被测部分包括 Agent Gateway、Agent 应用服务、研究循环、PageIndex HTTP 客户端和真实 PageIndex 后端。
- Ragas scorer、gold loader 和报告生成器不属于系统被测部分。
- 不改变 `TurnResult`、Message、CitationSnapshot、Prompt、工具 schema、PageIndex HTTP contract 或研究预算。
- 不新增 evaluator-only HTTP endpoint。若未来 checkpoint 合同无法提供完整 Observation，再单独提出边界变更，
  不在本规范中预建扩展接口。

### 2. 数据集合同和防泄漏

- 权威数据集为 `rag_eval_llm_adjudicated_gold_115`，运行前必须校验其 schema、case ID 唯一性和 manifest 指纹。
- corpus 使用测试集声明的 10 篇 PDF，上传时必须校验文件存在和内容指纹。
- 采集器只能解析 case ID 和 `input.question_zh`。采集进程不得加载 `gold`、manifest 中的答案属性、相关论文、
  页码、quote 或 claims。
- scorer 在采集进程结束后才加载 gold。采集产物不得包含未由 Agent 产生的 gold 内容。
- 每个 case 创建新 conversation，并把全部 10 个当前 DocumentRef 放入 scope。
- 不得根据 `scope`、`answerability`、`paper_id`、relevant page 或 evidence locator 改变 Agent 输入、scope、预算、
  超时或重试策略。
- 用例可以按 ID 过滤以支持 smoke 和调试，但过滤条件必须由操作者显式给出并记录在 run manifest 中。

### 3. 采集执行语义

- 语料在一次 run 内只导入一次；所有 case 共享同一只读 corpus revision 集，但不共享 conversation history。
- Agent case 串行执行，以遵守现有“同一 Gateway 同时只有一个活跃 Turn”的约束。
- 每条采集记录至少包含 case ID、问题、turn ID、attempt ID、Turn 状态、outcome、research status、回答文本、
  citations、answer blocks、开始时间、结束时间、耗时和公开失败信息。
- Turn 只有进入稳定完成、失败或其他已定义终态后才可写入最终 case 记录。超时必须形成显式失败，不得保存为
  表面成功。
- 每条 case 结果采用追加式、原子发布。恢复/补漏运行时只跳过 `record_status=completed` 的 case；
  失败（`agent_failure`/`collection_error`）与证据不可用（`evidence_unavailable`）的 case 会被重新采集，
  新记录追加到 `cases.jsonl`，消费端按 case_id 取最后一条，旧失败记录保留用于审计。
- 同一 run 中不得自动重跑已完成 case；已完成答案永不因补漏被覆盖。需要彻底重采已完成 case 时必须创建
  新的 run identity，以保留原始回答。

### 4. Retrieved Context 构造

- `retrieved_contexts` 必须来自该 Attempt 最终 `completed` checkpoint 中的 ObservationRegistry，而不是 gold、
  PageIndex 调试时间线、citation preview 或重新读取 PDF 后生成的文本。
- 保留 Observation 首次创建顺序，不按 citation、gold 相关度或评测结果重新排序。
- 文本证据 Observation 原文不做摘要、翻译或语义改写；仅允许为序列化执行无损的换行规范化。
- `markdown_lines` 和 `pdf_page` Observation 可以直接进入 retrieved contexts。
- `visual_finding` 使用 Agent 已记录的结构化 finding 文本，并保留其父页面或资产定位以及
  `visual_finding_text` 标记。
- `rendered_page`、`asset` 等只有占位文本或二进制附件的父 Observation 不直接作为文本 context；它们只为
  visual finding 提供来源定位。
- 搜索结果、DocumentRef、NodeRef、树摘要、locator、Handle、continuation、模型判断和历史消息不得进入
  retrieved contexts。
- Observation 的 `source_ref`、document revision、source kind 和 observation ID 必须保留在审计元数据中。
- 若最终 checkpoint 缺失、摘要校验失败、attempt 不匹配或没有可验证 Observation，采集结果必须显式标记证据
  不可用；不得回退到 gold evidence 或引用页全文并继续宣称为真实 retrieved contexts。

### 5. Reference 和 Gold Evidence 审计构造

- 对可回答用例，`reference` 使用 `gold.reference_answer_zh`。
- evaluator 内部的 `gold_evidence_contexts` 按 gold evidence set 和 evidence 原顺序使用 `quote_en`，并保留
  paper、physical page、evidence type 和 supports-claims 元数据用于审计和分层。
- `gold_evidence_contexts` 不是首版四项 collections 指标的输入，不得作为 `retrieved_contexts`，也不得传给
  Agent 或用于改变 scope、预算和 Observation 顺序。
- 存在多个 evidence set 时，每个 set 都必须完整保留用于审计；不得按 Agent 结果选择最有利 set。首版四项
  指标均使用统一 `reference_answer_zh`，不需要 evidence-set 评分归并。
- 对不可回答用例，参考回答使用标准拒答文本；closest context 和 why-unanswerable 仅供评分和审计，不作为应被
  完整召回的 retrieved contexts。

### 6. Ragas 指标合同

- Ragas 版本在实现时锁定为 `0.4.3`，并使用 collections-based API，不使用已弃用 legacy API。
- collections 指标必须使用 Ragas 的现代 `InstructorBaseRagasLLM`；实现通过
  `evaluation/llms.build_protocol_llm` 构造协议感知子类（`RagasProtocolLLM`），因为 `llm_factory` 硬编码
  `chat.completions`，无法覆盖 Responses/Messages 协议。不得使用 collections API 明确拒绝的 legacy LLM wrapper。
- 可回答用例的核心指标为：
  - Factual Correctness，模式为 F1，用于衡量回答 claims 相对参考答案的事实 precision 与 recall；
  - Faithfulness，用于衡量回答 claims 是否由实际 retrieved contexts 支持；
  - Context Precision，用于衡量按 Observation 创建顺序排列的 retrieved contexts 是否优先包含相关证据；
  - Context Recall，用于衡量参考答案 claims 是否能由 retrieved contexts 覆盖。
- 四项指标的参数合同固定如下：

  | 指标 | Ragas 0.4.3 collections 参数 |
  | --- | --- |
  | Factual Correctness | `response`、`reference` |
  | Faithfulness | `user_input`、`response`、`retrieved_contexts` |
  | Context Precision | `user_input`、`reference`、按创建顺序的 `retrieved_contexts` |
  | Context Recall | `user_input`、`reference`、`retrieved_contexts` |

- `retrieved_contexts` 必须是非空 `list[str]`。可回答 case 缺少有效 Observation 时记为
  `evidence_unavailable`，不得向 Ragas 传空列表并把异常或 NaN 转换为 0。
- `retrieved_context_ids`、source refs、gold evidence quotes 和 `gold_evidence_contexts` 只属于审计元数据，不是
  上述四项指标参数。
- 首版四项 collections 指标均只需要评审 LLM，不需要 embedding 模型；未来新增依赖 embedding 的指标时，
  必须提升评测协议版本并单独记录 embedding 配置。
- 核心指标必须保留逐 case 原始数值和 Ragas 返回的 reason/trace（若该指标公开提供），不能只保存平均值。
- 不可回答用例至少使用 Factual Correctness 评估生成回答与标准拒答的一致性。Context Precision 和 Context
  Recall 为 `not_applicable`；不得把空 reference evidence 当作空列表后计算 0 分。
- 不可回答用例的 Faithfulness 仅在实现验证其语义不会把“语料缺少证据”的诚实声明系统性误判后才能启用；
  首个 Demo 中默认记为 `not_applicable`。
- 指标调用异常、超时或解析失败记为 `score_error`。`score_error`、`not_applicable` 和 Agent case failure 均不得
  转换成数值 0。
- 汇总均值只统计拥有有效数值的 case，并同时报告有效样本数、N/A 数、评分失败数和 Agent 失败数。
- Ragas 指标是质量主结果。完成率、正确拒答率、引用 locator 命中、时延和成本是解释性运行指标，不得冒充
  Ragas 分数。

### 7. 不可回答判定

- 正确拒答 = 结构拒答 OR 语义拒答。
- 结构拒答：gold `answerability=unanswerable` 且 Agent 的公开 outcome/research status 表达 insufficient
  evidence（`outcome ∈ {insufficient_evidence, None}` 或 `research_status == "insufficient"`）。
- 语义拒答：结构未拒答（`outcome=answered`）时，由评审 LLM 按固定、可版本化的 rubric 做结构化判定
  （`refused_semantically` 与 `asserts_definite_conclusion`），只有当答案明确表达“无法确定 / 无法保证 /
  缺乏证据支持”等不可判定语义、且未断言确定的比较性结论或肯定性主张时才成立；两个条件缺一不可。
- 关键词规则不作为语义判定依据：只在文本中出现“不确定”“无法判断”等词语，不能替代正式 outcome 判断，
  也不能单独成立语义拒答；语义拒答必须由评审 LLM 按 rubric 结构化判定，并校验未断言确定的比较性结论。
- 语义判定失败（异常/超时/解析失败）时，该 case 标记为判定错误（`refusal_basis=error`），correct refusal
  回落到结构信号结果，报告展示错误数；不得静默判为通过或失败。
- 评分记录区分 `structural` / `semantic` / `none` / `error` 四类拒答依据；旧记录缺省按 `none` 计入，
  报告显示协议版本以区分新旧口径。
- Agent 对不可回答问题给出无依据的肯定答案时，必须计为未正确拒答，即使回答在语言上接近 closest context。
- 可回答用例被 Agent 标记为 insufficient evidence 时，保留其 Ragas 适用指标结果，同时在运行指标中记录错误
  拒答，不能从可回答汇总中删除。

### 8. 汇总和分层报告

- 报告必须包含逐 case 结果和整个 run 的 macro 汇总。
- 至少按 answerability、single-paper/cross-paper、paper ID 和 gold evidence type 分层。
- 一个 case 同时包含多个 evidence type 时可以进入多个类型分组，但总样本 macro 只能计一次。
- 报告必须显示 Agent completion rate、正确拒答率、错误拒答率、Agent failure 分类、Ragas score error 分类、
  P50/P95 case 延迟和实际评分样本数。
- 首个稳定完整 run 用于建立 baseline，不预设任意质量阈值。后续回归阈值必须基于至少一个可复现 baseline 和
  已观察到的运行方差另行确认。
- 低分、部分失败或无法得出结论均是有效结果，不得过滤或重写。

### 9. 评审模型和确定性

- 被测 Agent 模型配置与 Ragas 评审模型配置相互独立，二者均在 run manifest 中冻结。
- scorer 不得复用被测 Agent 的 conversation、tool state 或回答缓存。
- Ragas 支持的采样随机性应设为稳定值；无法完全固定的 provider 行为必须记录为残余方差。
- scorer 并发必须有明确上限，并遵守 provider rate limit。提高评分并发不得改变样本内容或聚合顺序。
- 评审 prompt、metric 参数、评审模型和 Ragas 版本变化会创建新的评测协议版本，不能与旧协议结果直接
  混合比较。

#### 9.1 OpenCode Go 评审模型接入结论

本规范按 2026-08-08 的 OpenCode Go 官方文档和 Go 模型目录核实，结论如下：

- Ragas 0.4.3 collections 指标要求现代 `InstructorBaseRagasLLM`。`ragas.llms.llm_factory` 硬编码
  `chat.completions`，因此本实现提供协议感知子类 `RagasProtocolLLM`（`evaluation/llms.build_protocol_llm`），
  统一走 Instructor v2 的 `.create(messages=..., response_model=...)` 入口并分发到 chat/responses/messages；
  collections 会拒绝已弃用的 LangChain/LlamaIndex wrapper。
- 首版实现三条 wire 协议，全部走 Instructor 结构化适配：`chat_completions` 与 `responses` 使用 `AsyncOpenAI` +
  `instructor.from_openai`（Mode.JSON / Mode.RESPONSES_TOOLS），`messages` 使用 `AsyncAnthropic` +
  `instructor.from_anthropic`（Mode.JSON，Go 网关拒绝 `tool_choice`）。
- Ragas 的 OpenAI `InstructorLLM` 调用 `client.chat.completions.create(...)`，因此最短、最稳定的接入是
  OpenAI-compatible Chat Completions 客户端，而不是把 OpenCode CLI 当作评测接口。
- OpenCode Go 的以下模型官方声明走
  `https://opencode.ai/zen/go/v1/chat/completions`，可以进入首版适配范围：
  `grok-4.5`、`glm-5.2`、`glm-5.1`、`kimi-k3`、`kimi-k2.7-code`、`kimi-k2.6`、
  `deepseek-v4-pro`、`deepseek-v4-flash`、`mimo-v2.5`、`mimo-v2.5-pro`、`hy3`。
- 直接 API 请求的 `model` 使用裸 ID，例如 `deepseek-v4-flash`；`opencode-go/deepseek-v4-flash` 是 OpenCode
  配置中的 provider/model 表示，不传给 OpenAI Python client。
- `gpt-5.6-luna` 官方只列在 `/v1/responses`；`minimax-*` 和 `qwen3.*` 官方列在 `/v1/messages`。
  这两类已由协议感知 adapter 纳入首版（responses / messages），每个真实 run 前仍必须通过对应协议的独立
  结构化 preflight；协议推断错误会被 preflight 明确拒绝，避免把协议错误伪装成评分结果。
- 评审模型必须能完成 Ragas 所需的 Pydantic 结构化输出。OpenCode Go 文档确认了端点和 API key，但没有对每个
  模型承诺 Instructor JSON mode；因此真实 run 前必须执行一次带 key 的结构化输出 preflight，失败即停止评分。

首版定义六个 profile：`opencode_go_smoke`（`deepseek-v4-flash`，`judge_tier=budget-smoke`）、
`opencode_go_baseline`（`deepseek-v4-pro`，`baseline`）、`opencode_go_responses`（`gpt-5.6-luna`）、
`opencode_go_messages`（`qwen3.7-max`）、`opencode_go_mimo`（`mimo-v2.5-pro`）和 `openai_reference`
（`gpt-4o-mini`，显式 `wire_api=chat_completions`）。若操作者明确选择 Flash 跑完整集，报告必须标记
`judge_tier=budget`，不能与 Pro baseline 直接混合比较。`glm-5.1` 或 `kimi-k2.6` 可作为显式替换；不允许根据
单个 case 的结果自动换模型。Go 的 5 小时、周和月额度会随模型和官方策略变化，完整评测必须作为付费操作并在
OpenCode console 监控用量。

评测器的最小构造合同（示意代码，真实实现放在 `evaluation.scorer`，不进入生产 import graph）：

```python
from evaluation.llms import build_protocol_llm

judge_llm = build_protocol_llm(
    protocol="chat_completions",   # 或 responses / messages，按 profile 解析
    model="deepseek-v4-pro",
    api_key=api_key,               # 来自 credential_env，绝不来自 TOML
    base_url="https://opencode.ai/zen/go/v1",
    temperature=0.0,
    max_tokens=2048,
    request_timeout_seconds=120,
)
```

评分器必须实例化 collections 类并把同一个 `judge_llm` 注入每个指标。preflight 必须依次检查 API key、base URL、
模型 ID，以及用同一个协议感知 judge LLM 对一个极小 Pydantic probe 执行 `agenerate`。正式评分还必须检查返回的
`MetricResult.value` 是有限的 0..1 数值。preflight 不通过时 run 状态为 `unknown`，不得启动 115-case Agent 采集，
也不得回退到自由文本正则解析。

#### 9.2 评测旁路的启动和关闭

评测旁路不是常驻服务，也不在 Agent Gateway 中注册开关；它是按需启动的一次性 CLI 进程。这样“关闭”就是默认
状态，不需要向生产 Agent 增加环境变量或分支：

- 不需要评测时，按原命令启动 Agent；不要运行 `evaluation.cli`，也不要安装 evaluation dependency group。
  Agent 不加载 Ragas，行为和启动方式保持原样。
- 需要评测时，显式执行 `preflight`，再执行 `collect` 和 `score`；`run` 只是这三步的顺序封装。
- 正在采集时按 `Ctrl+C` 停止即可。隔离子进程由 context manager 清理，已完成 case 和 checkpoint 保留，后续用
  同一个 run 继续；不得用任务管理器强杀后声称 run 已正常结束。
- 评分阶段不需要 Agent/PageIndex 进程；停止评分不会影响 Agent。已有 `cases.jsonl` 可以在恢复或换评审模型后
  单独 `score`，不重新消耗 Agent 调用。评分补漏只重评缺失、占位（`agent_failure`/`collection_error`/
  `evidence_unavailable`）、指标不完整或含 `score_error` 的记录；有效数值/N/A 记录保留。`scores.jsonl`
  合并后原子替换（temp + `os.replace`），替换前备份 `scores.legacy.jsonl`，报告中同一 case 不重复计数。
- 只有显式传入调试参数 `--keep-services` 时才允许保留隔离服务；此时关闭使用该 run 的 PID 清单执行停止，默认
  不提供“常驻评测服务”。

评测启用的唯一事实是命令是否被调用以及 run manifest 是否存在；没有隐式后台评测、定时任务或生产请求旁路。

### 10. 隔离、产物和安全

- 每次 run 使用独立的 PageIndex workspace、Agent SQLite、session SQLite 和服务端口。
- 评测器不得连接默认日常 Agent 数据库或默认项目 workspace；启动前必须检测并拒绝危险的重用路径。
- 评测生成的 runtime、缓存、日志和数据库进入统一的本地 runtime 区；可复现报告和 JSONL 进入统一的本地
  artifacts 区。不得在仓库根目录创建临时结果目录。
- 原始测试 PDF、gold、manifest、`.env`、虚拟环境和未知用户数据保持只读，不执行自动清理。
- API key 只从选定环境读取，不进入 run manifest、日志、Ragas trace 或 case 产物。
- Ragas 匿名遥测在评测命令中默认关闭。
- run manifest 至少记录：run ID、开始/结束时间、Git revision、数据集和 corpus 哈希、Agent 配置指纹、
  PageIndex 配置指纹、被测模型、评审模型、Ragas 版本、metric 参数、case filter 和失败摘要。只有实际启用
  embedding 指标时才记录 embedding 模型。

### 11. 依赖和运行入口

- Ragas 是评测专用依赖，不进入 Agent 的正式 dependencies 或服务启动 import graph。
- 评测入口提供 `collect` 和 `score` 两个独立动作；允许提供一个顺序调用两者的便捷动作，但不能合并两阶段的
  数据访问权限。
- `collect` 能在没有 Ragas 和 gold loader 的进程上下文中运行。
- `score` 只消费不可变的采集产物；它不需要 Agent、PageIndex 或 corpus 服务保持运行。
- 评测入口必须支持显式 case 过滤、每 case 超时、评分并发上限、输出 run identity 和失败时非零退出码。
- 完整评测是付费且长时间的显式操作，不作为默认单元测试或每次普通提交的自动步骤。

## Testing Decisions

### 1. 测试原则

- 自动化测试优先验证最高层可观察行为：输入隔离、Gateway 请求、完成态采集、Ragas metric 参数映射、适用性规则和
  报告聚合；不锁定私有函数调用顺序。
- 只有 checkpoint Observation 投影需要针对持久化合同做窄范围契约测试，因为该数据直接决定 Ragas 检索指标
  的真实性。
- 单元和契约测试不得调用真实付费 LLM。Agent HTTP、Ragas scorer 和评审 LLM 使用确定性替代对象。
- 真实 4-case smoke 和完整 115-case baseline 属于显式验证，不混入普通 `pytest`。

### 2. 数据集与防泄漏测试

- 验证数据集 schema、115 个唯一 case ID、97/18 answerability 分布和 corpus 数量。
- 使用捕获请求的假 Gateway 验证 Agent 收到的用户内容严格等于 `question_zh`。
- 验证每个 conversation scope 包含全量 corpus DocumentRef，且不受 gold paper/page 影响。
- 验证采集产物不包含 reference answer、claims、gold quote、why-unanswerable 或 closest context。
- 验证每个 case 使用新的 conversation，前一个 case 的 history 不进入后一个 case。

### 3. 完成态与 Observation 测试

- 用临时 SQLite 和真实 checkpoint serializer 构造完成 Attempt，验证只读取匹配 attempt 的最终 checkpoint。
- 验证 checkpoint digest、schema、attempt ID 或 revision fingerprint 不合法时显式失败。
- 验证 Observation 创建顺序保持不变。
- 验证文本 Observation 被无损映射，导航状态和占位视觉父 Observation 被排除。
- 验证 visual finding 文本保留父 locator 和类型标记。
- 验证没有 Observation 时不会从 citation preview、PDF 或 gold 自动补造 retrieved contexts。

### 4. Ragas 映射与聚合测试

- 验证四项指标分别只接收其参数合同允许的字段；`gold_evidence_contexts`、Observation IDs 和 locators 不进入
  Ragas metric kwargs。
- 验证可回答 case 拥有非空 `user_input`、`response`、`reference` 和 `retrieved_contexts`；缺失 Observation
  时显式标记 `evidence_unavailable`，不调用 context 指标。
- 验证不可回答样本的 Context Precision、Context Recall 和首版 Faithfulness 为 `not_applicable`。
- 验证 Ragas 返回数值、reason 和评分错误逐 case 保存。
- 验证 N/A、Agent failure 和 score error 不进入数值均值，也不被转成 0。
- 验证恢复评分只消费既有回答，不触发新的 Agent 请求。
- 验证各分层统计样本数、macro 口径和多 evidence-type case 的归组语义。

### 5. 既有测试先例

- Gateway 交互沿用现有 HTTP 契约测试对 conversation、scope、turn 和 failure envelope 的验证方式。
- SQLite 和 checkpoint 投影沿用现有 repository、checkpoint recovery 测试的临时数据库与完整性校验方式。
- LLM-facing 行为沿用现有 `unittest.mock` 和确定性 model adapter 替代方式。
- 环境与 workspace 隔离沿用现有 environment isolation 测试的显式路径和进程环境断言。

### 6. 真实主路径验证

- 首先运行 4-case smoke，至少覆盖：普通文本证据、跨论文证据、不可回答问题、图片或公式证据。
- smoke 必须使用真实 PageIndex、真实 Agent 模型和真实 Ragas 评审模型，产生可审计逐 case 结果。
- smoke 成功后才运行完整 115-case baseline。
- 完整 run 前后验证默认 workspace 和默认 Agent 数据库未发生变化。
- 现有项目测试必须继续通过；评测接入不得改变未启用评测时的 Agent 行为。

### 7. 验收状态

- **通过**：4-case 真实 smoke 完成；四个适用的 Ragas 指标产生逐 case 结果；不可回答适用性正确；隔离路径未
  修改默认状态；自动化契约测试和现有测试通过。
- **部分通过**：采集和至少 Factual Correctness 可运行，但真实 Observation、一个或多个检索指标或隔离验证
  尚未成立。报告必须缩小结论，不能宣称完整 Ragas RAG 评测已接入。
- **失败**：gold 泄漏、scope 由 gold 缩小、retrieved contexts 使用替代数据冒充、评测修改默认 Agent 行为、
  生产状态被污染，或主路径无法产生真实分数。
- **未知**：外部 provider、模型或 corpus 资产不可用导致真实主路径未运行。未知不得报告为通过或低质量结论。

## Out of Scope

- 修改 Agent Prompt、研究工具、研究预算、答案格式或 citation 生成逻辑来提升分数；
- 修改 PageIndex 的 BM25、向量检索、reranker、树结构或解析策略；
- 新增公开评测 API、评测数据库服务、Web Dashboard 或生产监控；
- 让 PageIndex 保存 Agent 任务状态、判断证据充分性或生成答案；
- 使用 gold paper/page 为 Agent 预选 scope 或引导搜索；
- 自动生成、重建或重新 adjudicate `reference/test` gold 数据集；
- 将完整 115-case 付费评测放入默认 CI；
- 在首个 baseline 之前定义发布阻断阈值或合成单一总分；
- 评估 PageIndex 原始 search top-k 的纯 retriever 指标；本规范评估的是 Agent 实际读取的 Observation；
- 使用原始图片输入运行 Ragas multimodal Faithfulness 或 Relevance；首版视觉指标只评估 Agent 记录的
  visual finding 文本；
- 多轮会话、追问、改写、暂停恢复质量和跨 turn 历史引用评测；
- 多 Agent、模型投票、评审模型 ensemble 或人工标注平台；
- 自动删除旧 run、测试 PDF、workspace、数据库或其他本地数据。

## Further Notes

### 1. 核心结论边界

该评测的 `retrieved_contexts` 是“Agent 实际读取并登记为 Observation 的有界证据”，不是 PageIndex 原始搜索
候选，也不是最终答案实际引用的 citation 子集。因此：

- Context Precision/Recall 反映端到端研究过程中的证据选择；
- Citation locator 指标只能作为补充，不能替代 Ragas context 指标；
- 若需要评估纯检索器，应另建直接调用 PageIndex search/evidence 的 benchmark，不应复用本报告名称。

### 2. 视觉指标限制

visual finding 是 Agent/VLM 对原始视觉证据的文本化记录。用它运行文本 Faithfulness 可以回答“最终答案是否被
Agent 记录的视觉结论支持”，不能回答“视觉结论是否忠实于原始图片”。后一个问题需要 Ragas multimodal 指标
或独立 VLM judge，属于后续规范。

### 3. 基线解释

首个完整 run 的目标是证明评测链路真实、隔离、可复现并建立 baseline，不是证明 Agent 已达到某个未经验证的
质量门槛。低分同样完成本规范的评测目标。任何后续阈值必须明确指标版本、分层、容差和最小有效样本数。

### 4. 待实现阶段确认的非产品参数

下列参数不会改变本规范的产品边界，可在实现计划中根据 provider 限制确定并记录：

- 4-case smoke 的具体 case ID；
- Agent 单 case 超时；
- Ragas scorer 并发上限和重试次数；
- 评审 LLM；首版四项指标不配置 embedding 模型；
- run manifest 和逐 case JSONL 的具体字段命名。

### 5. 本次协议核实来源

- OpenCode Go 使用、限额和协议端点：<https://opencode.ai/docs/go/>
- OpenCode provider 与 OpenAI-compatible 配置说明：<https://opencode.ai/docs/providers/>
- OpenCode Go 动态模型目录：<https://opencode.ai/zen/go/v1/models>
- Ragas 0.4.3 `llm_factory`/`InstructorLLM` 源码：
  <https://github.com/vibrantlabsai/ragas/blob/v0.4.3/src/ragas/llms/base.py>
- Ragas 0.4.3 collections metric 源码：
  <https://github.com/vibrantlabsai/ragas/tree/v0.4.3/src/ragas/metrics/collections>

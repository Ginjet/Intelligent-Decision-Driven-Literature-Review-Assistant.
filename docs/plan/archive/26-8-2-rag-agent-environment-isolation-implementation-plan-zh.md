# RAG 与正式 Agent 双环境隔离改造实施计划

状态：已实施（ENV-AC-01 至 ENV-AC-09 通过；ENV-AC-10 部分通过；live 已验证本地 backend、DeepSeek Responses，GPT 上游 502）

主要规范：

- RAG 与正式 Agent 双环境隔离改造规范：../spec/26-8-2-rag-agent-environment-isolation-spec-zh.md
- PageIndex Backend API：../backend-api.md
- PageIndex Backend Environment：../backend-environment.md

## 1. 计划目标

本计划只实施配置来源和启动隔离，不改变 PageIndex API、RAG 算法、workspace
语义、examples/react_agent 的业务行为或 pageindex_agent 的研究边界。

完成后应形成以下可重复运行的状态：

    旧 examples/react_agent
      -> 默认根 .env
      -> 现有旧行为

    新 PageIndex backend/RAG
      -> PAGEINDEX_ENV_FILE=.env.pageindex
      -> 新环境

    新 pageindex_agent
      -> PAGEINDEX_ENV_FILE=.env.pageindex
      -> 新环境
      -> 同一 PageIndex backend/API 和 workspace

所有实现任务都必须能够追溯到：

    ENV-REQ / ENV-R -> ENV-AC -> Plan task -> automated test + subprocess/Demo evidence

## 2. 固定决策

以下决策来自已确认的 Spec，实施中不得自行修改：

- 根目录 .env 继续作为旧 Agent 的默认兼容环境；
- .env.pageindex 是新 backend/RAG 与正式 Agent 的显式环境；
- PAGEINDEX_ENV_FILE 是 bootstrap 选择变量，不放进任意 dotenv 文件；
- 显式文件不存在时失败，禁止回退到根 .env；
- 进程环境可以覆盖选定 dotenv 文件；
- backend、MinerU 子进程和正式 Agent 必须复用同一环境快照；
- pageindex.toml 负责后端/RAG 稳定配置；
- pageindex-agent.toml 负责正式 Agent 稳定配置；
- 新旧 Agent 连接同一 backend/API 和 workspace；
- 不删除或重命名旧 .env，不引入第二套 backend 或 workspace。

## 3. 纵向实施切片与追溯

| 切片 | 用户可观察结果 | Spec 条目 | 验收项 | 依赖 | 主要证据 |
| --- | --- | --- | --- | --- | --- |
| S0 兼容基线 | 旧 Agent 按原命令仍能启动和读取旧环境 | ENV-R1 | ENV-AC-01、ENV-AC-09 | 当前代码和测试 | 旧配置测试、参考 Agent smoke |
| S1 显式环境加载 | 指定 .env.pageindex 后，backend 和正式 Agent 只读新环境 | ENV-R2 | ENV-AC-02 至 ENV-AC-06 | S0 | loader 单测、互斥哨兵值、缺失文件子进程测试 |
| S2 配置归属收口 | 新环境模板短小，稳定配置只在对应 TOML | ENV-R2、ENV-R4 | ENV-AC-07 | S1 | 模板静态检查、密钥扫描、Git/忽略规则检查 |
| S3 新旧并行启动 | 新旧入口可以在相邻终端运行而不串环境 | ENV-R3 | ENV-AC-06、ENV-AC-08 | S1、S2 | launcher 子进程 smoke、backend workspace/API 对齐检查 |
| S4 可复现验证 | fresh checkout 可按文档执行隔离检查并得到明确结果 | ENV-R4 | ENV-AC-09、ENV-AC-10 | S0 至 S3 | 统一验证脚本、全仓测试、文档审查 |

每个切片完成后必须保持旧 Agent、backend 和正式 Agent 的既有测试可运行；
不批量创建与当前切片无关的配置抽象或生产设施。

## 4. S0：建立兼容基线

### 4.1 任务

ENV-PLAN-001：锁定当前默认行为。

- 记录 backend、examples/react_agent 和 pageindex_agent 在未设置
  PAGEINDEX_ENV_FILE 时的现有默认来源；
- 为 backend workspace、旧 Agent 模型覆盖和正式 Agent credential lookup
  增加互斥哨兵值测试夹具；
- 确认现有 .env、workspace、.local 和未跟踪用户文件不被修改；
- 不把真实密钥写进测试或 fixture。

### 4.2 完成条件

- tests/backend/test_config.py、tests/agent_mvp/test_config.py 和现有
  tests/pageindex_agent/ 全部通过；
- 未设置选择变量时的默认来源由测试明确保护；
- git diff 不包含 .env 内容迁移。

## 5. S1：实现显式环境文件加载

### 5.1 后端/RAG loader

ENV-PLAN-101：增加环境文件选择契约。

- 在后端共享环境加载入口增加显式环境文件参数或等价的 bootstrap 解析；
- 优先从调用方提供的环境映射或进程环境读取 PAGEINDEX_ENV_FILE；
- 显式路径存在时只读取该文件，再叠加进程环境；
- 不存在、不可读、编码错误或 dotenv 解析错误均转成带路径的启动错误；
- 未设置选择变量时继续使用现有配置锚点旁的 .env；
- 解析配置文件路径时使用同一选定环境，不先偷偷读取旧 .env；
- load_settings 的 TOML、环境和显式映射优先级保持现有约定。

ENV-PLAN-102：统一 backend 运行时环境快照。

- workspace 解析、LLM credential lookup、semantic endpoint 和 MinerU 子进程
  环境都通过同一共享 loader；
- MinerU 子进程只接收允许的 MINERU_* 变量和本次选定环境中的值；
- 不改变 PageIndex backend 的公开 API 或 Runtime 所有权；
- 用测试捕获 MinerU 子进程环境，证明旧 .env 的互斥哨兵不会泄漏。

### 5.2 正式 Agent loader

ENV-PLAN-103：让正式 Agent 选择同一环境。

- pageindex_agent 的 loader 支持同一个 PAGEINDEX_ENV_FILE 选择规则；
- 显式环境失败时不回退到根 .env；
- PAGEINDEX_AGENT_CONFIG 仍只负责选择 Agent TOML，不承担 dotenv 选择；
- Agent profile、PageIndex API endpoint、storage 和 runtime 仍从
  pageindex-agent.toml 读取；
- 旧 PAGEINDEX_AGENT_* 覆盖项不自动成为新 Agent 的配置源。

ENV-PLAN-104：固定 credential lookup 的环境快照。

- 解决“加载配置使用新环境，但后续 api_key() 又默认重读旧 .env”的问题；
- 配置加载完成后，Agent bootstrap 和 API Key 解析必须使用同一环境映射；
- 不在 SQLite、Agent trace、异常文本或模型请求日志中保存密钥；
- profile 的 credential_env 只选择变量名，实际值仍只来自选定环境或明确的进程映射。

### 5.3 S1 测试

ENV-PLAN-105：loader 回归测试。

在现有测试模块和正式 Agent 配置测试中覆盖：

- 默认 .env 兼容读取；
- explicit .env.pageindex 读取；
- 新旧 dotenv 中同名变量的选定值；
- 新文件未声明变量不会从旧文件补入；
- 进程环境覆盖 dotenv；
- 显式调用方映射不读取任何文件；
- 缺失、不可读和错误文件失败；
- Agent credential lookup 使用加载时的同一快照；
- backend workspace、embedding endpoint、MinerU env 与 Agent API endpoint 的来源。

### 5.4 S1 完成条件

- ENV-AC-01 至 ENV-AC-06 的自动化证据齐全；
- 旧 Agent 的默认测试不需要改变配置文件；
- 新 backend 和正式 Agent 可在没有真实 provider key 的情况下完成配置隔离测试；
- 未实现任何静默 fallback。

## 6. S2：收口文件与配置所有权

### 6.1 新环境模板

ENV-PLAN-201：添加新环境模板。

创建版本化 .env.pageindex.example，只包含：

- OPENAI_API_KEY、DEEPSEEK_API_KEY、HF_TOKEN 等空密钥占位；
- workspace 路径；
- backend/API/Ollama 地址；
- 按机器需要的 MINERU_* 或 FAISS 设备覆盖。

不把以下内容复制到新模板：

- Embedding、Reranker、BM25 和 routing 全量默认参数；
- Agent model、reasoning、thinking 和 structured output 全量覆盖；
- PAGEINDEX_RETRIEVE_MODEL、OPENAI_API_BASE 等已废弃兼容项；
- 重复的 PAGEINDEX_AGENT_* 赋值。

.env.example 暂时保留为旧兼容模板，并在文档中明确其生命周期。

### 6.2 Git 和忽略规则

ENV-PLAN-202：维护 durable/local 归属。

- .env.pageindex、workspace、SQLite、缓存、日志和 trace 保持忽略；
- .env.pageindex.example 添加为明确的忽略例外；
- pageindex-agent.toml 作为正式 Agent 的 durable 配置纳入版本化资产；
- 新增启动脚本、测试和文档放在既有 scripts、tests、docs 路径；
- 不删除、移动或清理当前未知 untracked 文件；
- 所有验证缓存设置在 .local/runtime/，临时运行空间设置在 .local/scratch/。

### 6.3 文档同步

ENV-PLAN-203：更新运行说明。

同步以下内容：

- README 的配置章节：区分 legacy .env 和新 .env.pageindex；
- backend environment 文档：说明 PAGEINDEX_ENV_FILE、失败语义和进程优先级；
- pageindex_agent 的启动说明：明确使用新模板和 pageindex-agent.toml；
- examples/react_agent README：明确继续使用旧 .env；
- 不在任何文档中出现真实密钥、私有 endpoint credential 或本机绝对路径。

### 6.4 S2 完成条件

- 模板静态检查只允许 allowlist 变量；
- 模板密钥为空，且稳定行为配置没有重复；
- git check-ignore 对本地新环境和 runtime 输出结果正确；
- 文档中的旧、新启动命令与实现一致。

## 7. S3：新旧并行启动

### 7.1 新启动入口

ENV-PLAN-301：实现新 backend launcher。

提供一个可复现的 backend 启动入口，负责：

- 选择 .env.pageindex；
- 保留系统 PATH、Python 和 uv 所需的通用变量；
- 清理或覆盖项目级 legacy 冲突变量；
- 启动现有 index_tree.api.app:create_app；
- 在退出时不把选择变量永久写回调用者 shell。

ENV-PLAN-302：实现正式 Agent launcher。

提供一个正式 Agent/Streamlit 启动入口，负责：

- 选择与 backend 相同的 .env.pageindex；
- 使用 pageindex-agent.toml；
- 将 PAGEINDEX_API_BASE_URL 指向同一个 backend；
- 不从旧 PAGEINDEX_AGENT_* 配置拼接模型 profile；
- 让子进程生命周期内的环境选择可见，退出后可恢复。

ENV-PLAN-303：保护旧入口。

- 旧 Agent 的原命令继续工作；
- 旧入口启动前明确取消 PAGEINDEX_ENV_FILE；
- 不要求旧用户安装新 launcher；
- 不在旧 Agent 中导入新 Agent 包或共享业务 facade。

### 7.2 S3 测试与 Demo

ENV-PLAN-304：双进程隔离 smoke。

使用临时目录中的两份互斥 dotenv：

- 旧文件写入 LEGACY_SENTINEL、旧 API 地址和旧 profile；
- 新文件写入 PAGEINDEX_SENTINEL、新 API 地址和新 workspace；
- 分别启动旧配置检查进程、新 backend 配置检查进程和正式 Agent 配置检查进程；
- 断言每个进程只看到自身选择文件和明确继承的系统变量；
- 断言新旧 Agent 的 API 地址相同，workspace 只由 backend 所有；
- 断言显式新文件缺失时新入口失败，不回退旧文件。

测试不得调用真实 LLM，也不得把固定成功文本当作运行证据；它必须真实启动
配置加载和子进程边界。

### 7.3 S3 完成条件

- 新 backend 和正式 Agent 可以在相邻终端使用同一新环境启动；
- 旧 Agent 在未设置选择变量时仍读取旧环境；
- 双进程 smoke 没有环境串线；
- 失败时能够指出是文件缺失、冲突变量还是 endpoint 不一致。

## 8. S4：统一验证与 Demo 收口

### 8.1 自动化测试

保留并扩展现有测试，不创建按每个内部函数拆分的重复测试：

- tests/backend/test_config.py：backend 选择、优先级和缺失文件；
- tests/backend/test_mineru_subprocess.py：子进程环境；
- tests/agent_mvp/test_config.py：旧 Agent 兼容；
- tests/pageindex_agent/test_environment_config.py：正式 Agent 选择和 credential snapshot；
- tests/test_project_config_comments.py：新模板、秘密为空、allowlist 和
  TOML/template 不重复；
- 一个正式 Agent 下的环境隔离 subprocess 测试模块：双进程和 launcher 契约。

### 8.2 统一验证命令

验证入口必须：

1. 设置 PYTHONDONTWRITEBYTECODE=1；
2. 把 uv、pytest 和运行日志放在 .local/runtime/；
3. 运行 Ruff；
4. 运行环境隔离定向测试；
5. 运行旧 Agent 配置回归；
6. 运行正式 Agent 非 live 测试；
7. 可选地运行全仓测试；
8. 任一步失败返回非零并报告具体阶段。

建议命令集合：

    uv run --frozen --no-sync ruff check index_tree pageindex_agent tests scripts
    uv run --frozen --no-sync pytest -o cache_dir=.local/runtime/pytest-env tests/backend/test_config.py tests/backend/test_mineru_subprocess.py tests/agent_mvp/test_config.py tests/pageindex_agent tests/test_project_config_comments.py
    uv run --frozen --no-sync pytest -o cache_dir=.local/runtime/pytest-full tests

全仓测试不应要求真实 API Key。live provider smoke 仍是独立的可选验证，不能替代
环境隔离结果。

### 8.3 Demo 运行

在本地从 .env.pageindex.example 创建未跟踪的 .env.pageindex，填入实际密钥
和本机 endpoint 后：

1. 用新 backend launcher 启动 PageIndex；
2. 用新 Agent launcher 启动 Streamlit；
3. 用旧命令启动 examples/react_agent 或执行其配置检查；
4. 确认新旧客户端都指向同一 backend/API；
5. 确认 workspace、SQLite、缓存和日志没有进入 Git；
6. 记录每项 ENV-AC 的 passed、partial、failed 或 unknown。

没有 provider credential 时仍可完成配置隔离 Demo，但必须把真实 Agent 回答和
live smoke 标记为 unknown，不能报告为通过。

## 9. 实施影响面

### 9.1 预期修改

- backend 环境加载与配置入口；
- 正式 Agent 环境加载、bootstrap 和 credential lookup；
- backend/MinerU 环境传递处；
- 新环境模板、.gitignore 例外和两个 TOML 的 Git 归属；
- 新旧启动说明与统一验证入口；
- backend、旧 Agent、正式 Agent 和模板测试。

### 9.2 明确不修改

- docs/backend-api.md 中的 HTTP 资源、Ref、revision 和 error contract；
- PageIndex workspace schema、索引格式和搜索算法；
- examples/react_agent 的 orchestrator、tools、trace、模型协议和业务结果；
- pageindex_agent 的 domain、research loop、SQLite 业务语义和 UI 研究流程；
- 现有用户 .env、workspace、数据库、模型缓存和未知本地资料。

### 9.3 依赖方向

    启动入口
      -> 环境选择/进程隔离
      -> backend config loader 或 Agent config loader
      -> 各自已有 composition root

    pageindex_agent
      -> PageIndex 公共 HTTP API
      -> 不依赖 index_tree 私有实现

    examples/react_agent
      -> 现有旧配置和 PageIndex 公共 HTTP API
      -> 不依赖 pageindex_agent

不创建同时管理 Agent 状态、RAG 搜索和答案生成的 replacement facade。

## 10. 风险、回滚与停止条件

### 10.1 风险

- PowerShell 进程环境修改残留，导致下一条命令使用错误选择变量；
- Agent 配置加载与 credential lookup 使用不同环境快照；
- backend 初次解析配置时先读取旧 .env，再读取新文件；
- .env.pageindex.example 逐渐重新膨胀成完整默认配置；
- 旧 .env 中的真实 Key 被复制或打印；
- pageindex-agent.toml 与 pageindex.toml 再次出现同一字段的双重来源。

### 10.2 回滚

- 只回滚代码、模板、脚本和文档改动；
- 保留用户原有 .env、workspace、SQLite、缓存和日志；
- 删除或恢复新 launcher 不应影响旧 Agent 原命令；
- 不使用 git reset --hard 或递归删除用户目录；
- 如发现环境串线，停止 Demo，恢复旧默认 loader，并先修正测试契约。

### 10.3 必须暂停并请求确认

- 需要把旧 .env 改名或删除；
- 需要让两个 Agent 使用不同 workspace；
- 需要改变 backend/Agent 的公开模块边界；
- 需要将 live provider 或公网部署作为本次验收前提；
- 需要通过静默 fallback 掩盖显式环境文件无法加载的问题。

## 11. 交付证据

计划完成时必须交付：

- 双环境隔离 Spec 和本 Plan；
- 新模板与明确的 Git/忽略归属；
- loader、credential snapshot、MinerU env 和旧兼容测试；
- 新旧并行启动或等价 subprocess smoke；
- 统一验证命令的输出摘要；
- 每项 ENV-AC 的最终状态和未验证限制；
- 最终 git status、忽略检查和无秘密扫描结果。

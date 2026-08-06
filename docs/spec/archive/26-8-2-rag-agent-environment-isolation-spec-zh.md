# RAG 与正式 Agent 双环境隔离改造规范

状态：待实施

标签：`ready-for-plan`

上位约束：

- [`docs/backend-api.md`](../backend-api.md)
- [`docs/backend-environment.md`](../backend-environment.md)
- [`docs/spec/26-8-1-pageindex-local-conversational-agent-roadmap-spec-zh.md`](26-8-1-pageindex-local-conversational-agent-roadmap-spec-zh.md)
- [`docs/spec/26-8-2-pageindex-local-conversational-agent-mvp-architecture-spec-zh.md`](26-8-2-pageindex-local-conversational-agent-mvp-architecture-spec-zh.md)

## 1. 文档定位

本文规定 RAG 后端、旧 `examples/react_agent` 和正式
`pageindex_agent` 之间的本地环境配置边界。它是一次配置与启动可靠性改造，
不是新的产品交付，也不改变 PageIndex 的公开 HTTP API、检索算法或 Agent 的
研究职责。

目标是同时满足两个场景：

1. 旧的 `examples/react_agent` 继续按现有方式读取根目录 `.env`，不需要用户迁移
   旧配置即可运行；
2. 新的 RAG 后端和正式 `pageindex_agent` 使用一个干净、显式选择的环境文件，并共享
   同一个 PageIndex backend 与 workspace。

本文只定义可观察的配置契约和 Demo 验收结果，不规定具体类名、函数拆分或启动脚本的
内部实现。

## 2. 已确认需求与不变量

### 2.1 需求

| 编号 | 需求 |
| --- | --- |
| ENV-REQ-01 | 旧 `examples/react_agent` 的默认启动方式和根 `.env` 读取行为保持兼容。 |
| ENV-REQ-02 | RAG 后端和正式 `pageindex_agent` 可以共同使用一个新的干净环境文件。 |
| ENV-REQ-03 | 新环境只承载密钥、机器相关路径、服务地址和硬件相关覆盖项；稳定行为配置放入版本化 TOML。 |
| ENV-REQ-04 | 环境文件选择必须显式、可审计；指定文件不存在时不能悄悄回退到旧环境。 |
| ENV-REQ-05 | 同一进程内的 backend、MinerU 子进程、RAG 服务和正式 Agent 必须使用同一份选定环境快照。 |
| ENV-REQ-06 | 新旧启动入口可以在相邻终端中运行，旧环境变量不能无意覆盖新环境。 |
| ENV-REQ-07 | 密钥不进入 Git、TOML、SQLite、Trace、日志或文档示例。 |
| ENV-REQ-08 | 改造应有独立自动化测试、旧 Agent 回归测试和一个可重复的隔离 Demo。 |

### 2.2 已确认技术假设

- 新旧 Agent 连接同一个 PageIndex backend，并使用同一个 workspace。
- 旧 Agent 仍然是 `examples/react_agent` 下的参考客户端，不吸收正式 Agent 的状态、
  研究循环或模型适配逻辑。
- PageIndex 继续负责 document identity、revision、navigation 和 evidence；Agent
  继续负责会话、研究策略、证据充分性和最终答案。
- `pageindex.toml` 继续作为后端/RAG 的版本化行为配置；`pageindex-agent.toml`
  作为正式 Agent 的版本化行为配置。
- 现有环境优先级继续保持：代码默认值 < TOML < 选定 dotenv 文件 < 进程环境 <
  显式 Python 参数或调用方映射。

如果未来需要让两个 Agent 连接不同的 backend 或 workspace，必须先修改本假设，
不得在实现中偷偷引入第二套运行语义。

## 3. 当前问题

当前存在三个不同的环境读取入口：

- 后端配置加载器默认从项目锚点旁的 `.env` 读取；
- `examples/react_agent` 默认从其配置文件旁的 `.env` 读取；
- `pageindex_agent` 默认从当前工作目录的 `.env` 读取。

因此，根目录 `.env` 中的旧 Agent 覆盖项、RAG 调参、服务地址和密钥会同时影响
多个运行时。当前文件还出现同名 `PAGEINDEX_AGENT_*` 的重复赋值，后出现的值覆盖
先出现的值，导致实际运行 profile 不易审计。

仅增加一个 `.env.pageindex` 文件而不改变环境选择规则不能解决问题，因为现有加载器
仍会先读根 `.env`。仅使用外部工具的 `--env-file` 也不能保证隔离：未在新文件中
声明的旧变量可能仍从项目 `.env` 或继承的进程环境进入运行时。

## 4. 目标运行模型

### 4.1 文件职责

| 文件 | 生命周期 | 允许内容 | Git 归属 |
| --- | --- | --- | --- |
| `.env` | 旧 Agent 的本地兼容环境 | 旧 Agent 仍需的密钥、旧覆盖项和本机地址 | 本地忽略；迁移期不删除 |
| `.env.example` | 旧 Agent 模板 | 旧环境的脱敏说明 | 继续保留，标注兼容用途 |
| `.env.pageindex` | 新 RAG + 正式 Agent 的本地环境 | 新运行时密钥、workspace、backend/API/Ollama 地址、硬件差异 | 本地忽略 |
| `.env.pageindex.example` | 新环境模板 | 允许的变量和空密钥占位 | 版本化 |
| `pageindex.toml` | 后端/RAG 稳定配置 | parser、enrichment、embedding、reranker、BM25、routing 等行为参数 | 版本化 |
| `pageindex-agent.toml` | 正式 Agent 稳定配置 | active profile、模型 profile、runtime、storage、trace 和 PageIndex endpoint 默认值 | 版本化 |
| 进程环境/启动参数 | 一次性部署或调试覆盖 | 临时 endpoint、端口、profile 或诊断开关 | 不写入项目文件 |

`.env.pageindex` 不是 `.env` 的完整复制品。没有明确机器差异的默认值不得重复放入
其中。

### 4.2 运行边界

旧启动入口
  -> 默认兼容规则
  -> 根目录 .env
  -> examples/react_agent

新 backend 启动入口
  -> 显式 PAGEINDEX_ENV_FILE=.env.pageindex
  -> 选定环境快照
  -> PageIndex backend、RAG、MinerU 子进程

新 Agent 启动入口
  -> 显式 PAGEINDEX_ENV_FILE=.env.pageindex
  -> 同一选定环境快照
  -> pageindex_agent
  -> PAGEINDEX_API_BASE_URL 指向同一个 backend

未显式指定环境文件时，旧兼容默认行为保留为读取 `.env`。新启动入口必须显式指定
`.env.pageindex`，不能依赖当前工作目录的偶然选择。

## 5. 环境选择契约

### 5.1 选择变量

`PAGEINDEX_ENV_FILE` 是环境加载器的 bootstrap 变量，由启动入口或进程环境设置，
不应写入任意 dotenv 文件，也不应通过 dotenv 递归决定自身来源。

行为规则：

1. `PAGEINDEX_ENV_FILE` 未设置时，维持现有兼容默认：读取当前配置锚点旁的 `.env`；
2. `PAGEINDEX_ENV_FILE` 设置为相对路径时，以启动工作目录解析；
3. `PAGEINDEX_ENV_FILE` 设置为绝对路径时，直接读取该路径；
4. 显式文件不存在、不可读或格式错误时，启动失败并报告文件路径；
5. 显式文件失败时禁止回退到根 `.env`；
6. dotenv 文件先提供基础值，进程环境再覆盖同名值；
7. 测试或嵌入调用显式提供环境映射时，该映射作为唯一输入，不隐式读取文件；
8. 负责 API Key 的配置对象必须复用加载时的同一环境快照，不能在后续
   `api_key()` 调用中重新读取另一个默认 `.env`。

### 5.2 进程污染防护

新启动入口必须在创建子进程前处理项目级冲突变量，至少覆盖：

- `PAGEINDEX_*` 配置覆盖项；
- `OPENAI_API_KEY`、`DEEPSEEK_API_KEY`、`HF_TOKEN` 等凭据名；
- `MINERU_*` 运行变量；
- `OPENAI_API_BASE` 等旧兼容变量。

处理可以是启动脚本保存并恢复原值，也可以是为子进程构造明确的环境映射。
实现不得为了隔离而清空系统级 PATH、Python、uv 或用户未声明的通用环境变量。

旧启动入口必须明确取消 `PAGEINDEX_ENV_FILE`，避免用户先启动新入口后在同一
PowerShell 会话中运行旧 Agent 时发生环境选择串线。

## 6. 配置所有权

### 6.1 后端/RAG

`pageindex.toml` 负责稳定的后端行为，包括：

- PDF parser 与 MinerU backend 选择；
- enrichment LLM 的模型、协议和生成策略；
- embedding provider、model、dimension、batch、timeout 和 instruction；
- FAISS、BM25、routing、fusion 和 reranker 参数；
- 是否允许降级以及质量相关阈值。

`.env.pageindex` 只在这些值因机器或部署不同而确实变化时覆盖：

- workspace 路径；
- backend/API/Ollama endpoint；
- GPU/CPU 或 MinerU 设备；
- provider 所需的密钥值。

`PAGEINDEX_LLM_API_KEY_ENV`、`embedding_credential_env` 等“密钥变量名”不是密钥，
属于 TOML 的连接配置。

### 6.2 正式 Agent

`pageindex-agent.toml` 负责：

- active profile 和所有模型 profile；
- profile 的 model、base URL、wire API、能力声明和 credential 环境变量名；
- PageIndex API 默认地址与 timeout；
- SQLite 路径、运行上限和 trace 设置。

新环境不应使用旧 `PAGEINDEX_AGENT_MODEL`、`PAGEINDEX_AGENT_THINKING` 等整套覆盖项。
一次性调试覆盖可以通过进程环境或显式启动参数传入，但不得成为新模板的默认配置。

### 6.3 旧 Agent

`examples/react_agent` 的配置读取和旧 `.env` 在本改造中保持兼容。除增加必要的
回归测试外，不把正式 Agent 的配置结构、数据库、研究循环或模型 transport 引入旧 Agent。

## 7. 范围与非目标

### 7.1 范围内

- 显式环境文件选择和失败语义；
- backend、MinerU 子进程和正式 Agent 的环境快照一致性；
- 新旧启动入口的进程隔离；
- 新环境模板和 TOML 所有权；
- 密钥、忽略规则、文档和测试；
- 一个可在本地重复运行的配置隔离 Demo。

### 7.2 非目标

- 不改变 PageIndex HTTP API、workspace schema、Ref identity 或 revision 语义；
- 不改变 BM25、semantic、reranker 或 MinerU 的业务策略；
- 不重构 `examples/react_agent` 为正式 Agent；
- 不在本阶段建设 Secret Manager、容器编排、用户认证或生产部署系统；
- 不删除旧 `.env`、旧模板或旧配置项，除非另行确认迁移完成；
- 不引入多 backend、多 workspace 或多租户隔离；
- 不以 live LLM provider 成功冒充环境隔离已经验证。

## 8. 验证型路线切片

这不是 PageIndex 产品路线的新 Deliverable，而是为现有 MVP 提供配置可靠性的验证路线。

| 条目 | 用户场景 | 验证目标 | 成功结果 | 依赖 | 证据 |
| --- | --- | --- | --- | --- | --- |
| ENV-R1 | 旧用户按原命令启动 `examples/react_agent` | 验证兼容行为未改变 | 旧 Agent 继续读取根 `.env`，旧测试通过 | 当前加载器 | 旧 Agent 配置测试、参考 Agent smoke |
| ENV-R2 | 新用户用 `.env.pageindex` 启动 backend 和正式 Agent | 验证新环境能独立生效 | 两个进程读取同一选定文件，不读取旧配置 | ENV-R1 | 显式选择测试、配置值哨兵测试 |
| ENV-R3 | 新旧入口在相邻终端运行 | 验证进程环境不串线 | 旧入口仍用 `.env`，新入口仍用 `.env.pageindex` | ENV-R2 | 子进程隔离 smoke |
| ENV-R4 | fresh checkout 按文档准备和验证 | 验证配置文件归属、模板和命令可复现 | 模板不含密钥，统一验证命令通过，失败可定位 | ENV-R1 至 R3 | unified verification 输出、文档审查 |

## 9. 验收条件

| 编号 | 验收条件 | 通过证据 |
| --- | --- | --- |
| ENV-AC-01 | 未设置 `PAGEINDEX_ENV_FILE` 时，旧 Agent 的默认配置行为与当前一致。 | 现有 `tests/agent_mvp` 配置测试和旧入口 smoke 通过。 |
| ENV-AC-02 | 设置 `PAGEINDEX_ENV_FILE=.env.pageindex` 时，backend 和正式 Agent 读取新文件中的哨兵值。 | 新增的 backend/Agent 配置测试分别断言 endpoint、workspace、profile 和 credential 环境变量名。 |
| ENV-AC-03 | 新文件不声明的旧配置项不会从项目 `.env` 自动补入。 | 使用互斥哨兵值的隔离测试通过。 |
| ENV-AC-04 | 显式环境文件缺失或不可读时启动失败，错误指向该文件且无旧环境回退。 | 缺失文件测试和一次真实子进程启动测试通过。 |
| ENV-AC-05 | backend、MinerU 子进程和正式 Agent 在同一次启动中使用同一环境快照。 | backend workspace、MinerU 环境捕获和 Agent API key 解析测试通过。 |
| ENV-AC-06 | 进程环境仍可有意覆盖选定 dotenv 文件，但旧启动入口不会继承新入口的选择变量。 | precedence 测试和新旧 launcher 隔离 smoke 通过。 |
| ENV-AC-07 | `.env.pageindex.example` 只含允许的非秘密覆盖项和空密钥占位；稳定算法参数不重复出现。 | 模板静态检查通过，真实密钥扫描无命中。 |
| ENV-AC-08 | 新旧 Agent 可以同时指向同一 backend/API，且 workspace 所有权仍属于 backend。 | 双进程配置 smoke 通过；不产生第二套 workspace 或 RAG 实现。 |
| ENV-AC-09 | 改造不破坏现有 backend、旧 Agent 和正式 Agent 测试。 | 定向测试、Agent 测试和全仓测试均通过。 |
| ENV-AC-10 | fresh checkout 可以按文档完成准备、启动和隔离验证。 | 统一验证命令返回成功；所有未验证项明确报告为 partial、failed 或 unknown。 |

### 9.1 结果定义

- `passed`：主路径实际运行，相关自动化测试和隔离证据齐全；
- `partial`：核心配置逻辑通过，但某个真实启动、平台或人工步骤未完成；
- `failed`：出现环境串线、静默回退、密钥泄漏或兼容性回归；
- `unknown`：没有足够证据判断，不能按成功处理。

### 9.2 需要重新请求判断的变化

出现下列情况时必须暂停，不得在 Plan 执行中自行决策：

- 需要改变同一 backend/workspace 的已确认假设；
- 需要删除或重命名旧 `.env`，导致旧 Agent 不再原命令可运行；
- 需要改变 `pageindex.toml` 或 `pageindex-agent.toml` 的公共配置语义；
- 需要让正式 Agent 直接导入 backend 私有模块；
- 需要把 live provider、真实用户数据或公网部署纳入本 Demo；
- 显式环境文件无法在当前启动技术中可靠传递，只能依赖静默 fallback。

## 10. 安全与工作区约束

- `.env`、`.env.pageindex`、workspace、SQLite、模型缓存、日志和 Agent trace 均为本地状态，
  不进入 Git；
- `.env.example` 和 `.env.pageindex.example` 只能保留空密钥；
- 不把真实 Key 复制到新文件；当前旧 `.env` 若含真实 Key，应先轮换再迁移；
- 新增的模板、TOML、启动脚本、测试和文档属于可复现资产，应进入已建立的 Git 路径；
- 不删除、移动或覆盖现有 `.env`、workspace 或未知本地资料；
- 验证缓存、日志和临时环境放在 `.local/runtime/` 或 `.local/scratch/`。

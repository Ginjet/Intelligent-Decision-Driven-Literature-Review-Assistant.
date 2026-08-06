# RAG 与正式 Agent 双环境隔离改造验收记录

日期：2026-08-02

结论：环境隔离实现和自动化验证已完成。ENV-AC-01 至 ENV-AC-09 通过；
ENV-AC-10 因未在独立 fresh checkout 中重放而为 partial。当前 live 验证已覆盖
文档上传、Ollama embedding、本地 reranker 和 DeepSeek Responses Agent；GPT
Responses 请求由上游返回 Cloudflare 502，不能归因于本地 Responses 适配器。

## 1. 验收矩阵

| 编号 | 状态 | 证据与限制 |
| --- | --- | --- |
| ENV-AC-01 | passed | 未设置选择变量的旧 Agent 配置进程只读取相邻根环境；`tests/agent_mvp` 84 项通过。 |
| ENV-AC-02 | passed | backend 与正式 Agent 的配置测试及 subprocess probe 均读取显式 `.env.pageindex` 哨兵、endpoint、workspace、profile 和 credential 名称。 |
| ENV-AC-03 | passed | 互斥哨兵测试证明显式新文件不会从旧 `.env` 补入未声明的项目变量。 |
| ENV-AC-04 | passed | 缺失、不可读或语法错误的显式文件均失败且不 fallback；两个新 launcher 的缺失文件进程均返回非零。 |
| ENV-AC-05 | passed | Runtime、API lifespan、document parser、MinerU 子进程和正式 Agent credential 均使用同一捕获快照。 |
| ENV-AC-06 | passed | 进程环境优先级、冲突变量清理、旧入口取消 selector，以及旧/新配置子进程隔离均有自动化证据。 |
| ENV-AC-07 | passed | `.env.pageindex.example` allowlist、空密钥和 TOML 去重静态检查通过；排除本地秘密文件后的仓库扫描无真实密钥命中。 |
| ENV-AC-08 | passed | 三进程配置 smoke 证明旧 Agent 与正式 Agent 使用同一 backend API，只有 backend 环境拥有 workspace；没有新增第二套 RAG/workspace。 |
| ENV-AC-09 | passed | 定向 Ruff、环境测试、旧 Agent 回归和全仓测试均通过。 |
| ENV-AC-10 | partial | 统一验证脚本与文档命令通过；live 验证已完成本地 backend 上传/检索和 DeepSeek Responses Agent，但尚未在独立 fresh checkout 中重放，GPT 上游仍返回 502。 |

## 2. 主要实现结果

- 根 `.env` 和 `examples/react_agent` 保持 legacy 默认行为。
- 新 backend/RAG 与正式 `pageindex_agent` 由进程级 `PAGEINDEX_ENV_FILE`
  显式选择 `.env.pageindex`；显式文件失败时不会静默回退。
- 显式 Python 映射是完整快照，不读取 dotenv；进程环境只在首次快照构建时覆盖
  选定文件。
- backend factory 只加载一次环境，并把同一快照传给 workspace、Runtime、parser、
  MinerU 和 lifespan 内的 lazy 资源。
- 正式 Agent 的 endpoint 和 credential 从同一捕获快照解析；后续文件或进程变化
  不会改变本次配置对象。
- 新 backend、正式 Agent 和 legacy Agent 分别有独立 launcher，launcher 不永久修改
  调用者 shell。

## 3. 验证摘要

执行并通过：

```powershell
pwsh -NoProfile -File scripts/verify_agent_demo.ps1
pwsh -NoProfile -File scripts/verify_agent_demo.ps1 -Full
uv --cache-dir .local/runtime/uv-cache build --out-dir .local/artifacts/environment-isolation
```

记录结果：

- 定向环境/正式 Agent 测试：56 passed；
- legacy Agent 回归：84 passed；
- 全仓测试：193 passed；
- Ruff：目标改动范围全部通过；
- wheel 与 sdist：构建成功，包含 `pageindex_environment`、正式 Agent、配置和
  sdist 环境模板/启动脚本；
- PowerShell launcher：语法检查通过；
- Markdown 文档上传：HTTP 201，约 5.6 秒；空 enrichment model 不再触发无效
  LLM 重试；
- backend `/agent/search`：HTTP 200，约 9.7 秒，Ollama semantic 与固定 revision
  的 Hugging Face reranker 均实际启用；
- `deepseek-v4-flash` Responses planning：约 9.7 秒成功；完整 Agent 回合返回
  合法 `TurnResult`；
- `gpt-responses` planning：上游返回 Cloudflare `502 origin_bad_gateway`，
  本地 adapter 已完成请求构造，待供应商恢复后重试。

## 4. Workspace 与安全审计

- durable/versioned：环境加载包、正式 Agent、模板、启动/验证脚本、测试、Spec、
  Plan、本文档和依赖声明；
- local/ignored：`.env`、未来的 `.env.pageindex`、`.venv`、workspace、SQLite、
  cache、trace 和 `.local` 构建/测试输出；
- generated/reproducible：`.local/artifacts/environment-isolation` 中的 wheel/sdist；
- preserved unknown/pre-existing：根 `.pytest_cache`、`.ruff_cache` 和当前 workspace，
  未经确认不删除；
- permission-protected：`.local/runtime/pytest-full` 可被测试使用，但 Windows 拒绝
  pytest 写入其 `v/cache/nodeids`，也拒绝 ACL 枚举；测试不受影响，目录未强制处理；
- secret policy：未读取或输出本地密钥值，未把 `.env` 或实际 `.env.pageindex`
  纳入 Git，版本化模板中的密钥保持空值。

## 5. 后续验证

后续验证仍需在独立 fresh checkout 重放，并在 GPT 上游恢复后重试对应 Profile；
不改变本次已经固定的环境选择和 workspace 所有权契约。

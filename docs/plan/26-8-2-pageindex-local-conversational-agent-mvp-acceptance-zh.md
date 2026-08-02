# PageIndex 本地研究对话 Agent MVP 验收记录

日期：2026-08-02

状态：`partial`

本记录只报告已经运行的证据，不把 scripted model、MockTransport 或 AppTest
当作真实 provider/PageIndex/UI smoke 的替代。

| AC | 状态 | 自动化证据 | live/UI 证据 | 限制 |
| --- | --- | --- | --- | --- |
| AC-01 | partial | `tests/pageindex_agent/test_workspace_flow.py`; `test_streamlit_smoke.py` | 未完成桌面/窄视口人工 smoke | AppTest 只覆盖首屏 |
| AC-02 | passed | `test_research_loop.py::test_recent_context_contains_only_completed_turns` | 未运行真实 provider | scripted model 只证明上下文编排 |
| AC-03 | partial | `test_vertical_text.py::test_submit_turn_persists_text_answer_and_evidence_citation` | GPT 文本 smoke 返回 `provider_unavailable`；DeepSeek 兼容文本 smoke 同样未形成回答 | 真实 backend 已启动并使用合成 Markdown；provider 探针确认当前凭据返回 401 |
| AC-04 | partial | `test_model_adapter.py`; `test_visual_flow.py` | GPT 视觉未运行；DeepSeek 文本已探针但凭据无效 | capture 不能证明模型实际使用视觉 |
| AC-05 | passed | `test_evidence_guards.py`; vertical citation assertions | 未运行真实 provider | 核心 evidence guard 已自动化 |
| AC-06 | passed | `test_evidence_guards.py::test_scope_and_revision_are_pinned` | 未运行真实 revision mutation smoke | 使用合成 revision |
| AC-07 | passed | `test_workspace_flow.py::test_interrupted_turn_retries_as_new_turn` | 未做真实进程重启人工检查 | SQLite 集成行为已覆盖 |
| AC-08 | passed | `test_workspace_flow.py` 删除和 offline history 测试 | 未运行真实 backend offline 场景 | HTTP offline 由 MockManagement 表达 |
| AC-09 | passed | `test_architecture.py`; 18 项垂直测试组装 | 无 | 正式包未导入 backend/reference |
| AC-10 | partial | visual result/attachment assertions；public failure assertions | 未完成终端/UI 人工审查 | 未做完整日志捕获矩阵 |
| AC-11 | passed | `test_vertical_text.py`; Graph action/no-progress implementation | 无 | 未做严格 wall-clock smoke，按 MVP 约束不实现 |
| AC-12 | partial | `scripts/verify_agent_demo.ps1 -Full`；171 项全仓测试通过；`uv sync --frozen --dev` 成功 | fresh checkout、三条完整 live smoke 未完成 | GPT/DeepSeek provider 均被凭据或上游端点阻塞 |

## 已运行命令

```text
uv run --frozen --no-sync ruff check pageindex_agent tests/pageindex_agent scripts
  passed
uv run --frozen --no-sync pytest -o cache_dir=.local/runtime/pytest-agent tests/pageindex_agent -q
  18 passed
uv run --frozen --no-sync pytest -o cache_dir=.local/runtime/pytest-reference tests/agent_mvp -q
  84 passed
uv lock --refresh
  resolved 171 packages
pwsh -NoProfile -File scripts/verify_agent_demo.ps1 -Full
  passed: 18 Agent tests, 84 reference tests, 171 full tests
```

## 未运行项目

- 真实 PageIndex + GPT Responses 视觉 smoke；
- 真实 PageIndex + DeepSeek V4 Flash Responses 文本 smoke；
- Chat compatibility live smoke；
- Streamlit 桌面和窄视口人工检查；
- `scripts/verify_agent_demo.ps1 -Full` 的 fresh checkout 运行；当前运行使用现有 checkout。

## Live Smoke 记录

| 场景 | profile | 结果 | 公开记录 |
| --- | --- | --- | --- |
| PageIndex + GPT Responses 文本 | `gpt-responses` | failed | 上传合成 Markdown 后提交问题，turn 保存 `provider_unavailable`，未保存回答正文或 provider payload |
| PageIndex + GPT Responses 视觉 | `gpt-responses` | unknown | 未运行 |
| PageIndex + DeepSeek 文本 | `deepseek-v4-flash` 等价 Chat profile | failed | 端到端 turn 保存 `provider_unavailable`；最小 provider probe 返回 HTTP 401 `invalid_request_error` |
| Chat compatibility | `chat-compatibility` | partial | wire contract capture 通过；旧 `tkapi.pw/v1` probe 返回 HTTP 502 |

### Provider 阻塞诊断

本次复用 `.env` 第 63-95 行中的 `OPENAI_API_KEY`，未打印或复制密钥内容。该值在
`https://api.deepseek.com` 返回 HTTP 401，在 `https://api.openai.com/v1` 返回
HTTP 401；旧兼容端点 `https://tkapi.pw/v1` 返回 HTTP 502。需要有效且与目标
`base_url` 匹配的凭据后，才能继续 GPT 文本、GPT 视觉和 DeepSeek 三条 live smoke。

因此本次交付不能整体标记为 `passed`。未实现 Deliverable B/C，也未改变
PageIndex backend 公开 API 或职责边界。

## Workspace 收口

- durable source、tests、scripts、配置、lockfile 和验收文档留在既定 Git 路径；
- wheel/sdist 验证产物保留在 `.local/artifacts/agent-mvp/`；
- live smoke 的 PageIndex workspace、样例输入和安全 stderr/stdout 位于 `.local/scratch/`
  与 `.local/runtime/pageindex-live/`，均不在 Git 中；
- 本次尝试删除可重建 scratch 输出时被执行环境安全策略拦截，未删除用户已有内容；这些路径可由
  `scripts/prepare_agent_demo_data.py` 重建并应在后续人工清理窗口删除。

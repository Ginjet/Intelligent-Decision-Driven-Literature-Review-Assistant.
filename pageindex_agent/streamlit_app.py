"""Streamlit entry point for the local research workspace."""

from __future__ import annotations

from collections.abc import Callable, Mapping, MutableMapping, Sequence
from contextlib import nullcontext
from html import escape
import json

import streamlit as st

from pageindex_agent.application import AgentApplicationService
from pageindex_agent.bootstrap import build_application
from pageindex_agent.config import ConfigError
from pageindex_agent.domain import PublicFailure, TurnRecord, TurnResult, TurnSummary
from pageindex_agent.ports import ProgressEvent
from pageindex_agent.ui import history_component


_APP_TITLE = "PageIndex Research"
_WORKSPACE_TAGLINE = "本地证据研究工作台"
_HISTORY_WINDOW_SIZE = 10
_HISTORY_WINDOW_SHIFT = 5
_HISTORY_CONTAINER_HEIGHT = 720
_HISTORY_LOAD_PREVIOUS_LABEL = "加载更早的对话"
_HISTORY_LOAD_NEXT_LABEL = "加载更新的对话"
_ACTIVE_CONVERSATION_KEY = "pageindex-active-conversation-id"

_PROGRESS_LABELS = {
    "planning": "正在理解问题并制定研究计划",
    "searching": "正在搜索相关文档",
    "reading": "正在读取和核对证据",
    "finalizing": "正在整理带引用的答案",
    "completed": "研究完成",
}


def _inject_styles() -> None:
    """Keep the Streamlit shell quiet so the research content stays primary."""
    st.markdown(
        """
        <style>
        :root {
            color-scheme: light;
            --pi-canvas: #f5f7f6;
            --pi-panel: #ffffff;
            --pi-sidebar: #edf2f0;
            --pi-line: #d8e1dd;
            --pi-ink: #17231f;
            --pi-muted: #4b5b54;
            --pi-accent: #0f766e;
            --pi-accent-soft: #e3f1ed;
            --pi-warn: #7a4508;
            --pi-info-bg: #eaf3fb;
            --pi-info-line: #b9d4eb;
            --pi-info-ink: #17436b;
            --pi-danger-bg: #fff1ef;
            --pi-danger-ink: #8f342d;

            /* Keep Streamlit's own semantic variables on the same light theme. */
            --background-color: var(--pi-canvas);
            --secondary-background-color: var(--pi-sidebar);
            --text-color: var(--pi-ink);
            --primary-color: var(--pi-accent);
        }

        html,
        body {
            background: var(--pi-canvas);
            color: var(--pi-ink);
        }

        [data-testid="stAppViewContainer"] {
            --background-color: var(--pi-canvas);
            --secondary-background-color: var(--pi-panel);
            --text-color: var(--pi-ink);
            --primary-color: var(--pi-accent);
            background: var(--pi-canvas);
            color: var(--pi-ink);
        }

        [data-testid="stAppViewContainer"] > section {
            background: var(--pi-canvas);
            color: var(--pi-ink);
        }

        body,
        [data-testid="stSidebar"] {
            color-scheme: light;
            color: var(--pi-ink);
        }

        [data-testid="stAppViewContainer"] p,
        [data-testid="stAppViewContainer"] label,
        [data-testid="stAppViewContainer"] [data-testid="stMarkdownContainer"],
        [data-testid="stSidebar"] p,
        [data-testid="stSidebar"] label,
        [data-testid="stSidebar"] [data-testid="stMarkdownContainer"] {
            color: var(--pi-ink);
        }

        [data-testid="stAppViewContainer"] :is(h1, h2, h3, h4, h5, h6, li, dt, dd, legend, summary),
        [data-testid="stSidebar"] :is(h1, h2, h3, h4, h5, h6, li, dt, dd, legend, summary) {
            color: var(--pi-ink);
        }

        [data-testid="stAppViewContainer"] [data-testid="stMarkdownContainer"]
            :is(h1, h2, h3, h4, h5, h6, p, li, blockquote, th, td),
        [data-testid="stSidebar"] [data-testid="stMarkdownContainer"]
            :is(h1, h2, h3, h4, h5, h6, p, li, blockquote, th, td) {
            color: var(--pi-ink);
        }

        [data-testid="stCaptionContainer"],
        [data-testid="stCaptionContainer"] *,
        .stCaption,
        .stCaption * {
            color: var(--pi-muted);
        }

        [data-testid="stAppViewContainer"] input,
        [data-testid="stAppViewContainer"] textarea,
        [data-testid="stSidebar"] input,
        [data-testid="stSidebar"] textarea {
            background: var(--pi-panel);
            border-color: var(--pi-line);
            color: var(--pi-ink);
            caret-color: var(--pi-accent);
        }

        [data-baseweb="input"] > div,
        [data-baseweb="textarea"] > div,
        [data-baseweb="select"] > div {
            background: var(--pi-panel);
            border-color: var(--pi-line);
            color: var(--pi-ink);
        }

        [data-baseweb="select"] input,
        [data-baseweb="select"] [role="combobox"],
        [data-baseweb="input"] input,
        [data-baseweb="textarea"] textarea {
            color: var(--pi-ink);
        }

        [role="listbox"],
        [role="option"] {
            background: var(--pi-panel);
            color: var(--pi-ink);
        }

        [role="option"][aria-selected="true"] {
            background: var(--pi-accent-soft);
            color: var(--pi-ink);
        }

        [data-testid="stAppViewContainer"] input::placeholder,
        [data-testid="stAppViewContainer"] textarea::placeholder,
        [data-testid="stSidebar"] input::placeholder,
        [data-testid="stSidebar"] textarea::placeholder {
            color: var(--pi-muted);
            opacity: 1;
        }

        [data-testid="stHeader"] {
            background: transparent;
        }

        [data-testid="stSidebar"] {
            --background-color: var(--pi-sidebar);
            --secondary-background-color: var(--pi-panel);
            --text-color: var(--pi-ink);
            --primary-color: var(--pi-accent);
            background: var(--pi-sidebar);
            border-right: 1px solid var(--pi-line);
        }

        [data-testid="stSidebar"] > div:first-child {
            background: var(--pi-sidebar);
        }

        [data-testid="stSidebar"] .block-container {
            padding-top: 1.6rem;
            padding-bottom: 2rem;
        }

        .block-container {
            max-width: none;
            padding: 1.5rem clamp(1rem, 2vw, 2rem) 5rem;
        }

        .pi-brand {
            color: var(--pi-ink);
            font-size: 1.05rem;
            font-weight: 700;
            line-height: 1.25;
        }

        .pi-brand-subtitle,
        .pi-kicker,
        .pi-section-label {
            color: var(--pi-muted);
            font-size: 0.72rem;
            font-weight: 650;
            line-height: 1.3;
        }

        .pi-brand-subtitle {
            margin-top: 0.25rem;
        }

        .pi-kicker {
            color: var(--pi-accent);
            margin-bottom: 0.25rem;
            text-transform: uppercase;
        }

        .pi-section-label {
            color: var(--pi-ink);
            font-size: 0.82rem;
            margin: 1.2rem 0 0.45rem;
        }

        .pi-scope {
            background: var(--pi-panel);
            border: 1px solid var(--pi-line);
            border-left: 3px solid var(--pi-accent);
            border-radius: 8px;
            margin: 0.25rem 0 1.3rem;
            padding: 0.8rem 1rem;
        }

        .pi-scope-label {
            color: var(--pi-muted);
            font-size: 0.75rem;
            font-weight: 650;
            margin-bottom: 0.45rem;
        }

        .pi-scope-docs {
            color: var(--pi-ink);
            font-size: 0.88rem;
            line-height: 1.55;
        }

        [class*="st-key-history-window-"] {
            border: 1px solid var(--pi-line);
            border-radius: 8px;
            padding: 0.35rem 0.7rem;
        }

        [class*="st-key-history-timeline-"] {
            position: sticky;
            top: 1rem;
        }

        [class*="st-key-history-timeline-"] .stButton {
            display: flex;
            justify-content: center;
            margin: 0.24rem 0;
        }

        [class*="st-key-history-timeline-"] .stButton > button {
            border-radius: 999px;
            min-height: 2.1rem;
            min-width: 2.35rem;
            padding: 0.15rem 0.35rem;
        }

        .pi-timeline-node {
            align-items: center;
            border: 1px solid var(--pi-line);
            border-radius: 999px;
            color: var(--pi-muted);
            display: flex;
            font-size: 0.84rem;
            font-weight: 650;
            justify-content: center;
            margin: 0.24rem auto;
            min-height: 2.1rem;
            min-width: 2.35rem;
            text-decoration: none;
            width: fit-content;
        }

        .pi-timeline-node:hover,
        .pi-timeline-node:focus-visible {
            border-color: var(--pi-accent);
            color: var(--pi-accent);
            outline: 2px solid var(--pi-accent-soft);
            outline-offset: 2px;
        }

        .pi-history-heading {
            color: var(--pi-muted);
            font-size: 0.76rem;
            font-weight: 650;
            margin: 0.25rem 0 0.45rem;
        }

        .pi-turn-anchor {
            height: 0;
            scroll-margin: 1rem;
        }

        [data-testid="stChatMessage"] {
            background: var(--pi-panel);
            border: 1px solid var(--pi-line);
            border-radius: 8px;
            color: var(--pi-ink);
            margin: 0.8rem 0;
            padding: 0.85rem 1rem;
        }

        [data-testid="stChatMessage"] [data-testid="stMarkdownContainer"]
            :is(h1, h2, h3, h4, h5, h6, p, li, blockquote, th, td) {
            color: var(--pi-ink);
        }

        [data-testid="stChatInput"] {
            background: var(--pi-panel);
            border: 1px solid var(--pi-line);
            border-radius: 8px;
            color: var(--pi-ink);
        }

        [data-testid="stChatInput"] > div,
        [data-testid="stChatInput"] [data-baseweb="textarea"] > div {
            background: var(--pi-panel);
            color: var(--pi-ink);
        }

        [data-testid="stChatInput"] textarea {
            background: transparent;
            color: var(--pi-ink);
        }

        [data-testid="stExpander"] {
            background: var(--pi-panel);
            border: 1px solid var(--pi-line);
            border-radius: 8px;
            color: var(--pi-ink);
        }

        [data-testid="stExpander"] summary,
        [data-testid="stExpander"] summary *,
        [data-testid="stExpander"] [data-testid="stMarkdownContainer"],
        [data-testid="stExpander"] [data-testid="stMarkdownContainer"] * {
            color: var(--pi-ink);
        }

        [data-testid="stAlert"] {
            background: var(--pi-info-bg);
            border: 1px solid var(--pi-info-line);
            color: var(--pi-info-ink);
        }

        [data-testid="stAlert"] [data-testid="stMarkdownContainer"],
        [data-testid="stAlert"] [data-testid="stMarkdownContainer"] * {
            color: var(--pi-info-ink);
        }

        .stButton > button {
            background: var(--pi-panel);
            border: 1px solid var(--pi-line);
            border-radius: 6px;
            color: var(--pi-ink);
            font-weight: 600;
            min-height: 2.35rem;
        }

        .stButton > button *,
        [data-testid="stBaseButton-secondary"] *,
        [data-testid="stBaseButton-primary"] * {
            color: inherit;
        }

        .stButton > button:hover,
        .stButton > button:focus-visible,
        [data-testid="stBaseButton-secondary"]:hover,
        [data-testid="stBaseButton-secondary"]:focus-visible {
            background: #f3f8f6;
            border-color: var(--pi-accent);
            color: var(--pi-ink);
        }

        [data-testid="stBaseButton-primary"] {
            background: var(--pi-accent);
            border-color: var(--pi-accent);
            color: #ffffff;
        }

        [data-testid="stBaseButton-primary"]:hover,
        [data-testid="stBaseButton-primary"]:focus-visible {
            background: #0b625c;
            border-color: #0b625c;
            color: #ffffff;
        }

        [data-testid="stAppViewContainer"] a,
        [data-testid="stSidebar"] a {
            color: var(--pi-accent);
        }

        hr {
            border-color: var(--pi-line);
            opacity: 1;
        }

        :where(a, button, input, textarea, [role="combobox"], summary):focus-visible {
            outline: 2px solid var(--pi-accent);
            outline-offset: 2px;
        }

        h1 {
            color: var(--pi-ink);
            letter-spacing: 0;
            overflow-wrap: anywhere;
        }

        h2,
        h3,
        h4,
        h5,
        h6 {
            color: var(--pi-ink);
            overflow-wrap: anywhere;
        }

        [data-testid="stSidebar"] small {
            color: var(--pi-muted);
        }

        @media (max-width: 700px) {
            .block-container {
                padding: 1.4rem 1rem 6rem;
            }

            [data-testid="stChatMessage"] {
                padding: 0.7rem 0.75rem;
            }
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def _progress_label(stage: str) -> str:
    return _PROGRESS_LABELS.get(stage, "正在处理研究请求")


def _retry_attempt_numbers(turns: Sequence[TurnRecord | TurnSummary]) -> dict[str, int]:
    attempts: dict[str, int] = {}
    for turn in turns:
        parent_attempt = attempts.get(turn.retry_of_turn_id or "", 0)
        attempts[turn.turn_id] = parent_attempt + 1
    return attempts


def _history_offset_key(conversation_id: str) -> str:
    return f"history-offset:{conversation_id}"


def _history_scroll_key(conversation_id: str) -> str:
    return f"history-scroll-target:{conversation_id}"


def _history_session_state() -> object:
    return getattr(st, "session_state", {})


def _claim_retry_event(
    conversation_id: str,
    turn_id: str,
    state: MutableMapping[str, object] | None = None,
) -> bool:
    """Consume one component retry event per parent turn and session."""

    target = state if state is not None else _history_session_state()
    key = f"history-retry-event:{conversation_id}:{turn_id}"
    getter = getattr(target, "get", None)
    if callable(getter) and getter(key) is True:
        return False
    try:
        target[key] = True  # type: ignore[index]
    except (AttributeError, TypeError):
        return True
    return True


def _history_window_state(
    application: AgentApplicationService,
    conversation_id: str,
) -> tuple[list[TurnSummary], int]:
    summaries = application.turn_summaries(conversation_id)
    max_start = max(0, len(summaries) - _HISTORY_WINDOW_SIZE)
    session_state = _history_session_state()
    stored = session_state.get(_history_offset_key(conversation_id))
    start = stored if isinstance(stored, int) else max_start
    return summaries, min(max(0, start), max_start)


def _render_html(body: str, *, javascript: bool = False) -> None:
    renderer = getattr(st, "html", None)
    if callable(renderer):
        renderer(body, width="stretch", unsafe_allow_javascript=javascript)
        return
    markdown = getattr(st, "markdown", None)
    if callable(markdown):
        markdown(body, unsafe_allow_html=True)


def _turn_tooltip(summary: TurnSummary) -> str:
    question = " ".join(summary.question.split()) or "问题内容不可用"
    if len(question) > 120:
        question = question[:117].rstrip() + "..."
    status = {
        "running": "进行中",
        "completed": "已完成",
        "failed": "研究失败",
        "interrupted": "已中断",
    }[summary.status]
    return f"第 {summary.turn_number} 轮 · {status}\n{question}"


def _focus_history_turn(
    conversation_id: str,
    summaries: Sequence[TurnSummary],
    turn_number: int,
) -> None:
    if not summaries:
        return
    max_start = max(0, len(summaries) - _HISTORY_WINDOW_SIZE)
    start = min(
        max(0, turn_number - 1 - _HISTORY_WINDOW_SIZE // 2),
        max_start,
    )
    session_state = _history_session_state()
    session_state[_history_offset_key(conversation_id)] = start
    session_state[_history_scroll_key(conversation_id)] = summaries[turn_number - 1].turn_id
    if hasattr(st, "rerun"):
        try:
            st.rerun(scope="fragment")
        except TypeError:
            st.rerun()


def _shift_history_window(
    conversation_id: str,
    summaries: Sequence[TurnSummary],
    start: int,
    direction: str,
) -> None:
    if not summaries:
        return
    max_start = max(0, len(summaries) - _HISTORY_WINDOW_SIZE)
    if direction == "previous":
        next_start = max(0, start - _HISTORY_WINDOW_SHIFT)
        restore_index = min(start, len(summaries) - 1)
    else:
        next_start = min(max_start, start + _HISTORY_WINDOW_SHIFT)
        restore_index = min(next_start, len(summaries) - 1)
    if next_start == start:
        return
    session_state = _history_session_state()
    session_state[_history_offset_key(conversation_id)] = next_start
    session_state[_history_scroll_key(conversation_id)] = summaries[restore_index].turn_id
    if hasattr(st, "rerun"):
        try:
            st.rerun(scope="fragment")
        except TypeError:
            st.rerun()


def _run_live_turn(
    operation: Callable[[Callable[[ProgressEvent], None]], TurnResult | PublicFailure],
) -> TurnResult | PublicFailure:
    with st.chat_message("assistant"):
        status = st.status("正在准备研究", expanded=True)
        timeline = st.empty()
        events: list[str] = []

        def progress(event: ProgressEvent) -> None:
            message = event.message
            if not events or events[-1] != message:
                events.append(message)
                timeline.markdown(
                    "\n".join(f"{index}. {item}" for index, item in enumerate(events, 1))
                )
            if event.kind == "complete":
                status.update(label=message, state="complete", expanded=False)
            elif event.kind == "error":
                status.update(label=message, state="error", expanded=True)
            else:
                status.update(label=message, state="running", expanded=True)

        result = operation(progress)
        if isinstance(result, PublicFailure):
            status.update(label="研究失败", state="error", expanded=True)
            st.error(result.public_message)
        else:
            if not events or events[-1] != "研究完成":
                progress(ProgressEvent(kind="complete", message="研究完成"))
            st.markdown(result.assistant_content)
    return result


def _application() -> AgentApplicationService | None:
    application = st.session_state.get("agent_application")
    if application is not None:
        return application
    try:
        application = build_application()
    except ConfigError as exc:
        st.error(str(exc))
        return None
    st.session_state.agent_application = application
    return application


def _selected_conversation(application: AgentApplicationService) -> str | None:
    conversations = application.list_conversations()
    if not conversations:
        return None
    ids = [item.conversation_id for item in conversations]
    display_labels = _conversation_display_labels(conversations)
    selected = st.session_state.get(_ACTIVE_CONVERSATION_KEY, ids[0])
    if selected not in ids:
        selected = ids[0]
    selector_key = f"pageindex-conversation-selector-{selected}"
    widget_selected = st.selectbox(
        "当前会话",
        ids,
        index=ids.index(selected),
        key=selector_key,
        format_func=display_labels.__getitem__,
    )
    selected = widget_selected
    st.session_state[_ACTIVE_CONVERSATION_KEY] = selected
    return selected


def _rename_conversation(
    application: AgentApplicationService,
    conversation_id: str,
    title_key: str,
) -> None:
    title = st.session_state.get(title_key, "")
    if isinstance(title, str) and title.strip():
        application.rename_conversation(conversation_id, title)
        st.session_state[_ACTIVE_CONVERSATION_KEY] = conversation_id


def _conversation_display_labels(conversations: Sequence[object]) -> dict[str, str]:
    titles = {
        item.conversation_id: item.title
        for item in conversations
        if hasattr(item, "conversation_id") and hasattr(item, "title")
    }
    counts: dict[str, int] = {}
    for title in titles.values():
        counts[title] = counts.get(title, 0) + 1
    return {
        conversation_id: (
            title
            if counts[title] == 1
            else f"{title} ({conversation_id})"
        )
        for conversation_id, title in titles.items()
    }


def _render_batch_delete(application: AgentApplicationService) -> None:
    conversations = application.list_conversations()
    if not conversations:
        return
    conversation_ids = [item.conversation_id for item in conversations]
    display_labels = _conversation_display_labels(conversations)
    with st.expander(f"批量删除会话（{len(conversation_ids)}）", expanded=False):
        with st.form(
            key="conversation-batch-delete-form",
            clear_on_submit=False,
        ):
            select_all = st.checkbox(
                f"选择全部会话（{len(conversation_ids)}）",
                key="conversation-batch-delete-select-all",
            )
            selected_ids = (
                list(conversation_ids)
                if select_all
                else st.multiselect(
                    "选择要删除的会话",
                    conversation_ids,
                    format_func=display_labels.__getitem__,
                    key="conversation-batch-delete-selection",
                )
            )
            confirm = st.checkbox(
                "确认删除选中的会话",
                key="conversation-batch-delete-confirm",
            )
            delete_requested = st.form_submit_button(
                "删除选中的会话",
                use_container_width=True,
            )
        if not delete_requested:
            return
        if not selected_ids:
            st.warning("请先选择要删除的会话。")
            return
        if not confirm:
            st.warning("请先勾选确认删除选中的会话。")
            return
        application.delete_conversations(selected_ids)
        if st.session_state.get(_ACTIVE_CONVERSATION_KEY) in selected_ids:
            st.session_state.pop(_ACTIVE_CONVERSATION_KEY, None)
        for conversation_id in selected_ids:
            st.session_state.pop(
                f"pageindex-conversation-selector-{conversation_id}",
                None,
            )
            st.session_state.pop(
                f"pageindex-conversation-title-input-{conversation_id}",
                None,
            )
            st.session_state.pop(
                f"confirm-conversation-delete-{conversation_id}",
                None,
            )
        st.session_state.pop("conversation-batch-delete-select-all", None)
        st.session_state.pop("conversation-batch-delete-selection", None)
        st.session_state.pop("conversation-batch-delete-confirm", None)
        st.rerun()


def _render_sidebar(
    application: AgentApplicationService,
) -> tuple[str | None, list[object]]:
    with st.sidebar:
        st.markdown(
            '<div class="pi-brand">PageIndex Research</div>'
            f'<div class="pi-brand-subtitle">{_WORKSPACE_TAGLINE}</div>',
            unsafe_allow_html=True,
        )
        st.markdown('<div class="pi-section-label">会话</div>', unsafe_allow_html=True)
        if st.button("+ 新建会话", use_container_width=True, key="new-conversation"):
            conversation = application.create_conversation("新研究")
            st.session_state[_ACTIVE_CONVERSATION_KEY] = conversation.conversation_id
            st.session_state[
                f"pageindex-conversation-selector-{conversation.conversation_id}"
            ] = conversation.conversation_id
            st.rerun()
        selected = _selected_conversation(application)
        if selected:
            _render_batch_delete(application)
            documents = _render_documents(application, selected)
            with st.expander("会话设置", expanded=False):
                current_title = application.get_conversation(selected).title
                title_key = f"pageindex-conversation-title-input-{selected}"
                with st.form(
                    key=f"conversation-settings-form-{selected}",
                    clear_on_submit=False,
                ):
                    st.text_input(
                        "会话标题",
                        value=current_title,
                        key=title_key,
                    )
                    st.form_submit_button(
                        "保存标题",
                        use_container_width=True,
                        key=f"pageindex-save-conversation-title-{selected}",
                        on_click=_rename_conversation,
                        args=(application, selected, title_key),
                    )
                with st.form(
                    key=f"conversation-delete-form-{selected}",
                    clear_on_submit=False,
                ):
                    confirm = st.checkbox(
                        "确认删除此会话",
                        key=f"confirm-conversation-delete-{selected}",
                    )
                    delete_requested = st.form_submit_button(
                        "删除会话",
                        use_container_width=True,
                    )
                if delete_requested:
                    if not confirm:
                        st.warning("请先勾选确认删除此会话。")
                    else:
                        application.delete_conversation(selected)
                        st.session_state.pop(_ACTIVE_CONVERSATION_KEY, None)
                        st.rerun()
        else:
            st.info("先新建一个会话，再选择研究文档。")
            documents = []
    return selected, documents


def _render_documents(
    application: AgentApplicationService,
    conversation_id: str,
) -> list[object]:
    try:
        documents = application.list_documents()
    except Exception as exc:
        st.warning(f"文档库暂不可用（{type(exc).__name__}）。")
        return []

    st.markdown('<div class="pi-section-label">文档库</div>', unsafe_allow_html=True)
    st.caption(f"共 {len(documents)} 篇文档 · 选择后将限制研究范围")
    labels = {item.doc_id: item.doc_name for item in documents}
    name_counts: dict[str, int] = {}
    for name in labels.values():
        name_counts[name] = name_counts.get(name, 0) + 1
    display_labels = {
        doc_id: name if name_counts[name] == 1 else f"{name} ({doc_id})"
        for doc_id, name in labels.items()
    }
    current_scope = application.get_scope(conversation_id)
    selected = st.multiselect(
        "研究范围",
        list(labels),
        default=[item for item in current_scope if item in labels],
        format_func=display_labels.get,
    )
    if selected != current_scope:
        try:
            application.set_scope(conversation_id, selected)
        except Exception as exc:
            st.error(str(exc))

    with st.expander("导入文档", expanded=False):
        upload = st.file_uploader(
            "PDF 或 Markdown 文件",
            type=["pdf", "md", "markdown"],
            key="upload-file",
        )
        if st.button(
            "上传文档",
            disabled=upload is None,
            use_container_width=True,
            key="upload-document",
        ):
            try:
                assert upload is not None
                application.upload_document(upload.name, upload.getvalue())
                st.rerun()
            except Exception as exc:
                st.error(str(exc))

    if documents:
        with st.expander("管理已有文档", expanded=False):
            selected_doc = st.selectbox(
                "选择文档",
                list(labels),
                format_func=display_labels.get,
                key="managed-document",
            )
            replacement = st.file_uploader(
                "替换文件",
                type=["pdf", "md", "markdown"],
                key="replacement-file",
            )
            if st.button(
                "替换文档",
                disabled=replacement is None,
                use_container_width=True,
                key="replace-document",
            ):
                try:
                    assert replacement is not None
                    application.replace_document(
                        selected_doc,
                        replacement.name,
                        replacement.getvalue(),
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(str(exc))
            confirm = st.checkbox("确认删除此文档", key="confirm-document-delete")
            if st.button(
                "删除文档",
                disabled=not confirm,
                use_container_width=True,
                key="delete-document",
            ):
                try:
                    application.delete_document(selected_doc)
                    st.rerun()
                except Exception as exc:
                    st.error(str(exc))
    return documents


def _render_scope_summary(
    application: AgentApplicationService,
    conversation_id: str,
    documents: list[object],
) -> None:
    document_names = {
        item.doc_id: item.doc_name
        for item in documents
        if hasattr(item, "doc_id") and hasattr(item, "doc_name")
    }
    scope = application.get_scope(conversation_id)
    if not scope:
        st.warning("尚未选择研究文档。请在左侧文档库中设置研究范围。")
        return
    names = [document_names.get(doc_id, doc_id) for doc_id in scope]
    rendered_names = "".join(
        f'<span class="pi-scope-doc">{escape(name)}</span>' for name in names
    )
    st.markdown(
        f'<div class="pi-scope"><div class="pi-scope-label">研究范围 · '
        f'{len(names)} 篇文档</div><div class="pi-scope-docs">{rendered_names}'
        "</div></div>",
        unsafe_allow_html=True,
    )


def _legacy_turn_summaries(
    conversation_id: str,
    turns: Sequence[TurnRecord],
    messages: Sequence[object],
) -> list[TurnSummary]:
    questions = {
        message.turn_id: message.content
        for message in messages
        if getattr(message, "role", None) == "user"
    }
    return [
        TurnSummary(
            turn_id=turn.turn_id,
            conversation_id=conversation_id,
            turn_number=turn.turn_number,
            retry_of_turn_id=turn.retry_of_turn_id,
            status=turn.status,
            outcome=turn.outcome,
            failure=turn.failure,
            question=questions.get(turn.turn_id, ""),
            started_at=turn.started_at,
            finished_at=turn.finished_at,
        )
        for turn in turns
    ]


def _history_scroll_controller(
    top_id: str,
    bottom_id: str,
    conversation_id: str,
    has_previous: bool,
    has_next: bool,
    target_turn_id: str | None,
) -> str:
    return f"""
<script>
(() => {{
  const top = document.getElementById({json.dumps(top_id)});
  const bottom = document.getElementById({json.dumps(bottom_id)});
  const targetId = {json.dumps(target_turn_id)};
  const controllerKey = {json.dumps(f"{conversation_id}:{top_id}:{has_previous}:{has_next}")};

  const findScrollRoot = (node) => {{
    let current = node ? node.parentElement : null;
    while (current) {{
      const style = window.getComputedStyle(current);
      if (/(auto|scroll)/.test(style.overflowY)) return current;
      current = current.parentElement;
    }}
    return document.scrollingElement;
  }};

  const root = findScrollRoot(top || bottom);
  if (root && root.dataset.piHistoryController !== controllerKey) {{
    if (root.piHistoryScrollHandler) {{
      root.removeEventListener("scroll", root.piHistoryScrollHandler);
    }}
    root.dataset.piHistoryController = controllerKey;
    let coolingDown = false;
    const findButton = (label) => Array.from(document.querySelectorAll("button"))
      .find((button) => button.textContent.trim() === label);
    const requestLoad = (label) => {{
      if (coolingDown) return;
      const button = findButton(label);
      if (!button || button.disabled) return;
      coolingDown = true;
      button.click();
      window.setTimeout(() => {{ coolingDown = false; }}, 900);
    }};
    root.piHistoryScrollHandler = () => {{
      const nearTop = root.scrollTop <= 24;
      const nearBottom = root.scrollHeight - root.clientHeight - root.scrollTop <= 24;
      if ({str(has_previous).lower()} && nearTop) requestLoad("{_HISTORY_LOAD_PREVIOUS_LABEL}");
      if ({str(has_next).lower()} && nearBottom) requestLoad("{_HISTORY_LOAD_NEXT_LABEL}");
    }};
    root.addEventListener("scroll", root.piHistoryScrollHandler, {{ passive: true }});
  }}

  if (targetId) {{
    window.setTimeout(() => {{
      const target = Array.from(document.querySelectorAll("[data-pi-turn-id]"))
        .find((item) => item.dataset.piTurnId === targetId);
      if (target) target.scrollIntoView({{ behavior: "auto", block: "center" }});
    }}, 80);
  }}
}})();
</script>
"""


def _render_turn(
    application: AgentApplicationService,
    turn: TurnRecord,
    messages: Sequence[object],
    retry_attempts: dict[str, int],
    retried_turn_ids: set[str],
) -> None:
    turn_id = escape(turn.turn_id, quote=True)
    target_id = escape(f"pi-turn-{turn.turn_id}", quote=True)
    _render_html(
        f'<div id="{target_id}" class="pi-turn-anchor" data-pi-turn-id="{turn_id}" aria-hidden="true"></div>'
        f'<div class="pi-history-heading">第 {turn.turn_number} 轮</div>'
    )
    attempt = retry_attempts.get(turn.turn_id, 1)
    has_retry_child = turn.turn_id in retried_turn_ids
    attempt_container = (
        st.expander(
            f"第 {attempt} 次尝试 · 研究失败",
            expanded=not has_retry_child,
        )
        if turn.status in {"failed", "interrupted"}
        else nullcontext()
    )
    rendered_progress = False
    with attempt_container:
        for message in messages:
            with st.chat_message(message.role):
                if attempt > 1:
                    st.caption(f"第 {attempt} 次尝试")
                st.write(message.content)
                if turn.failure and message.role == "user":
                    st.error(turn.failure.public_message)
                if turn.progress_events and not rendered_progress:
                    show_progress = message.role == "assistant" or (
                        message.role == "user" and turn.status in {"failed", "interrupted"}
                    )
                    if show_progress:
                        with st.expander(
                            f"研究过程（{len(turn.progress_events)} 个阶段）",
                            expanded=False,
                        ):
                            for index, event in enumerate(turn.progress_events, 1):
                                st.write(f"{index}. {event.message}")
                        rendered_progress = True
                if message.citations:
                    with st.expander(f"引用（{len(message.citations)}）", expanded=False):
                        for citation in message.citations:
                            locator = citation.document_name
                            if citation.physical_page is not None:
                                locator += f", page {citation.physical_page}"
                            if citation.start_line is not None:
                                locator += f", lines {citation.start_line}-{citation.end_line}"
                            if citation.asset_id:
                                locator += f", asset {citation.asset_id}"
                            st.caption(f"[{citation.citation_id}] {locator} · {citation.availability}")
                if (
                    turn.status in {"failed", "interrupted"}
                    and message.role == "user"
                    and not has_retry_child
                    and st.button("Retry", key=f"retry-{turn.turn_id}")
                ):
                    result = _run_live_turn(
                        lambda progress: application.retry_turn(
                            turn.turn_id, progress=progress
                        )
                    )
                    if isinstance(result, (TurnResult, PublicFailure)):
                        if hasattr(st, "rerun"):
                            try:
                                st.rerun(scope="fragment")
                            except TypeError:
                                st.rerun()


def _render_history(
    application: AgentApplicationService,
    conversation_id: str,
    *,
    summaries: Sequence[TurnSummary] | None = None,
    start: int = 0,
    document_revisions: Mapping[str, str] | None = None,
) -> None:
    using_window = summaries is not None and callable(getattr(application, "history_window", None))
    if summaries is None:
        if callable(getattr(application, "turn_summaries", None)):
            summaries = application.turn_summaries(conversation_id)
        else:
            turns, messages = application.history(conversation_id)
            summaries = _legacy_turn_summaries(conversation_id, turns, messages)
    summary_values = list(summaries)
    max_start = max(0, len(summary_values) - _HISTORY_WINDOW_SIZE)
    start = min(max(0, start), max_start)
    if using_window:
        if document_revisions is None:
            turns, messages = application.history_window(
                conversation_id,
                start,
                _HISTORY_WINDOW_SIZE,
            )
        else:
            turns, messages = application.history_window(
                conversation_id,
                start,
                _HISTORY_WINDOW_SIZE,
                document_revisions=document_revisions,
            )
    else:
        turns, messages = application.history(conversation_id)
    if not turns:
        if hasattr(st, "info"):
            st.info("这段会话还没有研究记录。")
        return

    by_turn: dict[str, list[object]] = {}
    for message in messages:
        by_turn.setdefault(message.turn_id, []).append(message)
    retry_attempts = _retry_attempt_numbers(summary_values)
    retried_turn_ids = {
        summary.retry_of_turn_id
        for summary in summary_values
        if summary.retry_of_turn_id is not None
    }
    has_previous = start > 0
    has_next = start + len(turns) < len(summary_values)
    target_turn_id = _history_session_state().pop(
        _history_scroll_key(conversation_id),
        None,
    )
    top_id = f"pi-history-top-{conversation_id}"
    bottom_id = f"pi-history-bottom-{conversation_id}"
    container_factory = getattr(st, "container", None)
    history_container = (
        container_factory(
            height=_HISTORY_CONTAINER_HEIGHT,
            border=False,
            key=f"history-window-{conversation_id}",
        )
        if callable(container_factory)
        else nullcontext()
    )
    with history_container:
        if has_previous and st.button(
            _HISTORY_LOAD_PREVIOUS_LABEL,
            key=f"history-load-previous-{conversation_id}",
            use_container_width=True,
        ):
            _shift_history_window(conversation_id, summary_values, start, "previous")
        _render_html(f'<div id="{escape(top_id, quote=True)}"></div>')
        for turn in turns:
            _render_turn(
                application,
                turn,
                by_turn.get(turn.turn_id, []),
                retry_attempts,
                retried_turn_ids,
            )
        _render_html(f'<div id="{escape(bottom_id, quote=True)}"></div>')
        if has_next and st.button(
            _HISTORY_LOAD_NEXT_LABEL,
            key=f"history-load-next-{conversation_id}",
            use_container_width=True,
        ):
            _shift_history_window(conversation_id, summary_values, start, "next")
        _render_html(
            _history_scroll_controller(
                top_id,
                bottom_id,
                conversation_id,
                has_previous,
                has_next,
                target_turn_id if isinstance(target_turn_id, str) else None,
            ),
            javascript=True,
        )


def _render_timeline(
    conversation_id: str,
    summaries: Sequence[TurnSummary],
    start: int,
) -> None:
    st.markdown('<div class="pi-section-label">研究节点</div>', unsafe_allow_html=True)
    st.caption(f"共 {len(summaries)} 轮 · 当前显示 {start + 1}-{min(len(summaries), start + _HISTORY_WINDOW_SIZE)}")
    container_factory = getattr(st, "container", None)
    timeline_container = (
        container_factory(
            height=_HISTORY_CONTAINER_HEIGHT,
            border=False,
            key=f"history-timeline-{conversation_id}",
        )
        if callable(container_factory)
        else nullcontext()
    )
    with timeline_container:
        anchor_nodes: list[str] = []

        def flush_anchor_nodes() -> None:
            if anchor_nodes:
                _render_html("".join(anchor_nodes))
                anchor_nodes.clear()

        for summary in summaries:
            active = start < summary.turn_number <= start + _HISTORY_WINDOW_SIZE
            if active:
                summary_id = escape(summary.turn_id, quote=True)
                tooltip = escape(_turn_tooltip(summary), quote=True)
                anchor_nodes.append(
                    f'<a class="pi-timeline-node" '
                    f'href="#pi-turn-{summary_id}" '
                    f'title="{tooltip}" '
                    f'aria-label="{tooltip}">{summary.turn_number}</a>'
                )
                continue
            flush_anchor_nodes()
            if st.button(
                str(summary.turn_number),
                key=f"history-node-{conversation_id}-{summary.turn_id}",
                help=_turn_tooltip(summary),
                type="secondary",
            ):
                _focus_history_turn(conversation_id, summaries, summary.turn_number)
        flush_anchor_nodes()


def _rerun_history_fragment() -> None:
    rerun = getattr(st, "rerun", None)
    if not callable(rerun):
        return
    try:
        rerun(scope="fragment")
    except TypeError:
        rerun()


def _render_history_component(
    application: AgentApplicationService,
    conversation_id: str,
) -> bool:
    """Render the full-history virtual list when its bundle is available."""

    if not history_component.enabled_by_environment():
        return False
    if not history_component.is_available():
        return False
    if not callable(getattr(application, "history", None)):
        return False

    try:
        turns, messages = application.history(conversation_id)
        payload = history_component.build_payload(conversation_id, turns, messages)
        event = history_component.render(payload)
    except Exception as exc:
        st.warning(f"虚拟历史组件暂不可用，已回退到窗口化历史（{type(exc).__name__}）。")
        return False

    if event is None or event.get("type") != "retry":
        return True

    turn_id = event.get("turnId")
    turn_ids = {turn.turn_id for turn in turns}
    if not isinstance(turn_id, str) or turn_id not in turn_ids:
        st.warning("无法识别要重试的研究轮次。")
        return True
    if not _claim_retry_event(conversation_id, turn_id):
        return True

    result = _run_live_turn(
        lambda progress: application.retry_turn(turn_id, progress=progress)
    )
    if isinstance(result, (TurnResult, PublicFailure)):
        _rerun_history_fragment()
    return True


def _render_history_navigation(
    application: AgentApplicationService,
    conversation_id: str,
    document_revisions: Mapping[str, str] | None = None,
) -> None:
    if _render_history_component(application, conversation_id):
        return
    summaries, history_start = _history_window_state(application, conversation_id)
    history_column, timeline_column = st.columns([6.2, 1.1], gap="large")
    with history_column:
        _render_history(
            application,
            conversation_id,
            summaries=summaries,
            start=history_start,
            document_revisions=document_revisions,
        )
    with timeline_column:
        _render_timeline(conversation_id, summaries, history_start)


_fragment = getattr(st, "fragment", None)
if callable(_fragment):
    _render_history_navigation = _fragment(_render_history_navigation)


def main() -> None:
    st.set_page_config(page_title=_APP_TITLE, layout="wide")
    _inject_styles()
    application = _application()
    if application is None:
        st.stop()
    conversation_id, documents = _render_sidebar(application)
    if conversation_id is None:
        st.markdown('<div class="pi-kicker">PAGEINDEX · RESEARCH</div>', unsafe_allow_html=True)
        st.title(_APP_TITLE)
        st.info("新建一个会话即可开始研究。")
        st.stop()
    st.markdown('<div class="pi-kicker">PAGEINDEX · RESEARCH</div>', unsafe_allow_html=True)
    st.title(application.get_conversation(conversation_id).title)
    st.caption(_WORKSPACE_TAGLINE)
    _render_scope_summary(application, conversation_id, documents)
    st.divider()
    document_revisions = {
        item.doc_id: item.document_revision
        for item in documents
        if hasattr(item, "doc_id") and hasattr(item, "document_revision")
    } or None
    _render_history_navigation(application, conversation_id, document_revisions)
    question = st.chat_input("输入关于所选文档的问题")
    if question:
        with st.chat_message("user"):
            st.write(question)
        result = _run_live_turn(
            lambda progress: application.submit_turn(
                conversation_id, question, progress=progress
            )
        )
        if isinstance(result, (TurnResult, PublicFailure)):
            session_state = _history_session_state()
            session_state[_history_offset_key(conversation_id)] = None
            session_state.pop(_history_scroll_key(conversation_id), None)
            st.rerun()


if __name__ == "__main__":
    main()

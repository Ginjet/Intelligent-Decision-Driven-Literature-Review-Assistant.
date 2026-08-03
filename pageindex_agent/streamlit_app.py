"""Streamlit entry point for the local research workspace."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
from html import escape

import streamlit as st

from pageindex_agent.application import AgentApplicationService
from pageindex_agent.bootstrap import build_application
from pageindex_agent.config import ConfigError
from pageindex_agent.domain import PublicFailure, TurnRecord, TurnResult
from pageindex_agent.ports import ProgressEvent


_APP_TITLE = "PageIndex Research"
_WORKSPACE_TAGLINE = "本地证据研究工作台"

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
            --pi-muted: #64736d;
            --pi-accent: #0f766e;
            --pi-accent-soft: #e3f1ed;
            --pi-warn: #9a5b13;
        }

        [data-testid="stAppViewContainer"] {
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

        [data-testid="stAppViewContainer"] input,
        [data-testid="stAppViewContainer"] textarea,
        [data-testid="stSidebar"] input,
        [data-testid="stSidebar"] textarea {
            color: var(--pi-ink);
            caret-color: var(--pi-accent);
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
            background: var(--pi-sidebar);
            border-right: 1px solid var(--pi-line);
        }

        [data-testid="stSidebar"] .block-container {
            padding-top: 1.6rem;
            padding-bottom: 2rem;
        }

        .block-container {
            max-width: 1160px;
            padding-top: 2.2rem;
            padding-bottom: 7rem;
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

        [data-testid="stChatMessage"] {
            background: var(--pi-panel);
            border: 1px solid var(--pi-line);
            border-radius: 8px;
            margin: 0.8rem 0;
            padding: 0.85rem 1rem;
        }

        [data-testid="stChatInput"] {
            background: var(--pi-panel);
            border: 1px solid var(--pi-line);
            border-radius: 8px;
        }

        [data-testid="stExpander"] {
            background: rgba(255, 255, 255, 0.55);
            border: 1px solid var(--pi-line);
            border-radius: 8px;
        }

        .stButton > button {
            background: var(--pi-panel);
            border-radius: 6px;
            color: var(--pi-ink);
            font-weight: 600;
            min-height: 2.35rem;
        }

        h1 {
            color: var(--pi-ink);
            letter-spacing: 0;
            overflow-wrap: anywhere;
        }

        [data-testid="stSidebar"] .stCaption,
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


def _retry_attempt_numbers(turns: list[TurnRecord]) -> dict[str, int]:
    attempts: dict[str, int] = {}
    for turn in turns:
        parent_attempt = attempts.get(turn.retry_of_turn_id or "", 0)
        attempts[turn.turn_id] = parent_attempt + 1
    return attempts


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
    selected = st.session_state.get("conversation_id", ids[0])
    if selected not in ids:
        selected = ids[0]
    st.session_state.conversation_id = st.selectbox(
        "当前会话",
        ids,
        index=ids.index(selected),
        format_func=lambda value: next(
            item.title for item in conversations if item.conversation_id == value
        ),
    )
    return st.session_state.conversation_id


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
            st.session_state.conversation_id = conversation.conversation_id
            st.rerun()
        selected = _selected_conversation(application)
        if selected:
            with st.expander("会话设置", expanded=False):
                title = application.get_conversation(selected).title
                rename = st.text_input(
                    "会话标题",
                    value=title,
                    key=f"conversation-title-{selected}",
                )
                if st.button(
                    "保存标题",
                    use_container_width=True,
                    key=f"rename-conversation-{selected}",
                ) and rename.strip() != title:
                    application.rename_conversation(selected, rename)
                    st.rerun()
                confirm = st.checkbox(
                    "确认删除此会话",
                    key=f"confirm-conversation-delete-{selected}",
                )
                if st.button(
                    "删除会话",
                    disabled=not confirm,
                    use_container_width=True,
                    key=f"delete-conversation-{selected}",
                ):
                    application.delete_conversation(selected)
                    st.session_state.pop("conversation_id", None)
                    st.rerun()
            documents = _render_documents(application, selected)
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
    current_scope = application.get_scope(conversation_id)
    selected = st.multiselect(
        "研究范围",
        list(labels),
        default=[item for item in current_scope if item in labels],
        format_func=labels.get,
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
                format_func=labels.get,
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


def _render_history(application: AgentApplicationService, conversation_id: str) -> None:
    turns, messages = application.history(conversation_id)
    by_turn = {turn.turn_id: turn for turn in turns}
    retry_attempts = _retry_attempt_numbers(turns)
    retried_turn_ids = {
        turn.retry_of_turn_id
        for turn in turns
        if turn.retry_of_turn_id is not None
    }
    rendered_progress: set[str] = set()
    for message in messages:
        turn = by_turn.get(message.turn_id)
        attempt = retry_attempts.get(message.turn_id, 1)
        has_retry_child = turn is not None and turn.turn_id in retried_turn_ids
        attempt_container = (
            st.expander(
                f"第 {attempt} 次尝试 · 研究失败",
                expanded=not has_retry_child,
            )
            if turn and turn.status in {"failed", "interrupted"}
            else nullcontext()
        )
        with attempt_container:
            with st.chat_message(message.role):
                if attempt > 1:
                    st.caption(f"第 {attempt} 次尝试")
                st.write(message.content)
                if turn and turn.failure and message.role == "user":
                    st.error(turn.failure.public_message)
                if turn and turn.progress_events and turn.turn_id not in rendered_progress:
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
                        rendered_progress.add(turn.turn_id)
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
                    turn
                    and turn.status in {"failed", "interrupted"}
                    and message.role == "user"
                    and not has_retry_child
                ):
                    if st.button("Retry", key=f"retry-{turn.turn_id}"):
                        result = _run_live_turn(
                            lambda progress: application.retry_turn(
                                turn.turn_id, progress=progress
                            )
                        )
                        if isinstance(result, (TurnResult, PublicFailure)):
                            st.rerun()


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
    _render_history(application, conversation_id)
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
            st.rerun()


if __name__ == "__main__":
    main()

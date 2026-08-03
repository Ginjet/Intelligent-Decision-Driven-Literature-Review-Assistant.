"""Streamlit entry point for the local research workspace."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext

import streamlit as st

from pageindex_agent.application import AgentApplicationService
from pageindex_agent.bootstrap import build_application
from pageindex_agent.config import ConfigError
from pageindex_agent.domain import PublicFailure, TurnRecord, TurnResult
from pageindex_agent.ports import ProgressEvent


_PROGRESS_LABELS = {
    "planning": "正在理解问题并制定研究计划",
    "searching": "正在搜索相关文档",
    "reading": "正在读取和核对证据",
    "finalizing": "正在整理带引用的答案",
    "completed": "研究完成",
}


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
        "Conversation", ids, index=ids.index(selected), format_func=lambda value: next(item.title for item in conversations if item.conversation_id == value)
    )
    return st.session_state.conversation_id


def _render_sidebar(application: AgentApplicationService) -> str | None:
    with st.sidebar:
        st.header("Research workspace")
        if st.button("New conversation", use_container_width=True):
            conversation = application.create_conversation()
            st.session_state.conversation_id = conversation.conversation_id
            st.rerun()
        selected = _selected_conversation(application)
        if selected:
            title = application.get_conversation(selected).title
            rename = st.text_input("Conversation title", value=title, key="conversation_title")
            if st.button("Rename", use_container_width=True) and rename.strip() != title:
                application.rename_conversation(selected, rename)
                st.rerun()
            confirm = st.checkbox("Confirm conversation deletion", key="confirm_conversation_delete")
            if st.button("Delete conversation", disabled=not confirm, use_container_width=True):
                application.delete_conversation(selected)
                st.session_state.pop("conversation_id", None)
                st.rerun()
    return selected


def _render_documents(application: AgentApplicationService, conversation_id: str) -> None:
    st.subheader("Documents")
    try:
        documents = application.list_documents()
    except Exception as exc:
        st.warning(f"PageIndex unavailable: {type(exc).__name__}")
        return
    labels = {item.doc_id: f"{item.doc_name} ({item.document_type})" for item in documents}
    current_scope = application.get_scope(conversation_id)
    selected = st.multiselect("Research scope", list(labels), default=[item for item in current_scope if item in labels], format_func=labels.get)
    if selected != current_scope:
        try:
            application.set_scope(conversation_id, selected)
        except Exception as exc:
            st.error(str(exc))
    upload = st.file_uploader("Upload PDF or Markdown", type=["pdf", "md", "markdown"])
    if upload is not None and st.button("Upload document"):
        try:
            application.upload_document(upload.name, upload.getvalue())
            st.rerun()
        except Exception as exc:
            st.error(str(exc))
    if documents:
        selected_doc = st.selectbox("Document to replace or delete", list(labels), format_func=labels.get)
        replacement = st.file_uploader("Replacement file", type=["pdf", "md", "markdown"], key="replacement_file")
        if replacement is not None and st.button("Replace document"):
            try:
                application.replace_document(selected_doc, replacement.name, replacement.getvalue())
                st.rerun()
            except Exception as exc:
                st.error(str(exc))
        confirm = st.checkbox("Confirm document deletion", key="confirm_document_delete")
        if st.button("Delete document", disabled=not confirm):
            try:
                application.delete_document(selected_doc)
                st.rerun()
            except Exception as exc:
                st.error(str(exc))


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
    st.set_page_config(page_title="PageIndex Research", layout="wide")
    application = _application()
    if application is None:
        st.stop()
    conversation_id = _render_sidebar(application)
    if conversation_id is None:
        st.title("PageIndex Research")
        st.info("Create a conversation to begin.")
        st.stop()
    st.title(application.get_conversation(conversation_id).title)
    _render_documents(application, conversation_id)
    st.divider()
    _render_history(application, conversation_id)
    question = st.chat_input("Ask about the selected documents")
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

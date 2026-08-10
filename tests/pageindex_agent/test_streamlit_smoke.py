from __future__ import annotations

from streamlit.testing.v1 import AppTest


def test_retry_component_event_is_consumed_once():
    import pageindex_agent.streamlit_app as streamlit_app

    state = {}

    assert streamlit_app._claim_retry_event("conv_1", "turn_1", state)
    assert not streamlit_app._claim_retry_event("conv_1", "turn_1", state)
    assert streamlit_app._claim_retry_event("conv_1", "turn_2", state)


def test_streamlit_first_screen_is_operational():
    def app_fn():
        import pageindex_agent.streamlit_app as streamlit_app

        class EmptyApplication:
            def list_conversations(self):
                return []

        streamlit_app._application = lambda: EmptyApplication()
        streamlit_app.main()

    app = AppTest.from_function(app_fn).run()

    assert app.title[0].value == "PageIndex Research"
    assert app.info[0].value == "新建一个会话即可开始研究。"


def test_streamlit_sidebar_renames_conversation_with_fresh_snapshots():
    def app_fn():
        import streamlit as st

        import pageindex_agent.streamlit_app as streamlit_app

        class FakeApplication:
            def list_conversations(self):
                title = st.session_state.get("probe_title", "新研究")
                return [
                    type(
                        "ConversationSnapshot",
                        (),
                        {
                            "conversation_id": conversation_id,
                            "title": title if conversation_id == "conv_1" else f"会话 {index}",
                        },
                    )()
                    for index, conversation_id in enumerate(
                        ("conv_1", "conv_2", "conv_3"),
                        1,
                    )
                ]

            def get_conversation(self, conversation_id):
                return next(
                    item
                    for item in self.list_conversations()
                    if item.conversation_id == conversation_id
                )

            def rename_conversation(self, conversation_id, title):
                st.session_state.probe_title = title.strip()
                st.session_state.probe_rename_calls = st.session_state.get(
                    "probe_rename_calls", []
                ) + [(conversation_id, title)]
                return self.get_conversation(conversation_id)

            def list_documents(self):
                return []

            def get_scope(self, conversation_id):
                return []

            def set_scope(self, conversation_id, document_ids):
                return self.get_conversation(conversation_id)

        streamlit_app._render_sidebar(FakeApplication())

    app = AppTest.from_function(app_fn).run()
    app.text_input[0].set_value("前端改名回归").run()
    save_button = next(button for button in app.button if button.label == "保存标题")
    save_button.click().run()

    assert not app.exception
    assert app.session_state.probe_rename_calls == [("conv_1", "前端改名回归")]


def test_streamlit_sidebar_deletes_conversation_after_form_confirmation():
    def app_fn():
        import streamlit as st

        import pageindex_agent.streamlit_app as streamlit_app

        class FakeApplication:
            def list_conversations(self):
                if st.session_state.get("probe_deleted"):
                    return []
                return [
                    type(
                        "ConversationSnapshot",
                        (),
                        {
                            "conversation_id": "conv_1",
                            "title": "待删除会话",
                        },
                    )()
                ]

            def get_conversation(self, conversation_id):
                assert conversation_id == "conv_1"
                return type(
                    "ConversationSnapshot",
                    (),
                    {
                        "conversation_id": "conv_1",
                        "title": "待删除会话",
                    },
                )()

            def list_documents(self):
                return []

            def get_scope(self, conversation_id):
                assert conversation_id == "conv_1"
                return []

            def set_scope(self, conversation_id, document_ids):
                assert conversation_id == "conv_1"
                return self.get_conversation(conversation_id)

            def delete_conversation(self, conversation_id):
                assert conversation_id == "conv_1"
                st.session_state.probe_deleted = True

        streamlit_app._render_sidebar(FakeApplication())

    app = AppTest.from_function(app_fn).run()
    delete_button = next(button for button in app.button if button.label == "删除会话")
    assert not delete_button.disabled

    next(
        checkbox
        for checkbox in app.checkbox
        if checkbox.label == "确认删除此会话"
    ).check().run()
    delete_button = next(button for button in app.button if button.label == "删除会话")
    delete_button.click().run()

    assert not app.exception
    assert app.session_state.probe_deleted is True
    assert app.info[0].value == "先新建一个会话，再选择研究文档。"


def test_streamlit_sidebar_batch_deletes_all_conversations():
    def app_fn():
        import streamlit as st

        import pageindex_agent.streamlit_app as streamlit_app

        class FakeApplication:
            def list_conversations(self):
                return [
                    type(
                        "ConversationSnapshot",
                        (),
                        {
                            "conversation_id": "conv_1",
                            "title": "会话",
                        },
                    )(),
                    type(
                        "ConversationSnapshot",
                        (),
                        {
                            "conversation_id": "conv_2",
                            "title": "会话",
                        },
                    )(),
                ]

            def delete_conversations(self, conversation_ids):
                st.session_state.probe_batch_deleted = list(conversation_ids)

        streamlit_app._render_batch_delete(FakeApplication())

    app = AppTest.from_function(app_fn).run()
    next(checkbox for checkbox in app.checkbox if checkbox.label.startswith("选择全部会话")).check().run()
    next(checkbox for checkbox in app.checkbox if checkbox.label == "确认删除选中的会话").check().run()
    next(button for button in app.button if button.label == "删除选中的会话").click().run()

    assert not app.exception
    assert app.session_state.probe_batch_deleted == ["conv_1", "conv_2"]


def test_live_turn_renders_assistant_status_and_final_answer(monkeypatch):
    import pageindex_agent.streamlit_app as streamlit_app
    from pageindex_agent.domain import TurnResult
    from pageindex_agent.ports import ProgressEvent

    class FakeChatMessage:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    class FakeStatus:
        def __init__(self, label, expanded):
            self.initial = (label, expanded)
            self.updates = []

        def update(self, **kwargs):
            self.updates.append(kwargs)

    class FakeTimeline:
        def __init__(self):
            self.values = []

        def markdown(self, value):
            self.values.append(value)

    class FakeStreamlit:
        def __init__(self):
            self.roles = []
            self.status_value = None
            self.timeline = FakeTimeline()
            self.markdown_values = []

        def chat_message(self, role):
            self.roles.append(role)
            return FakeChatMessage()

        def status(self, label, expanded):
            self.status_value = FakeStatus(label, expanded)
            return self.status_value

        def empty(self):
            return self.timeline

        def markdown(self, value):
            self.markdown_values.append(value)

        def error(self, _value):
            raise AssertionError("the scripted live turn should succeed")

    fake = FakeStreamlit()
    monkeypatch.setattr(streamlit_app, "st", fake)

    def operation(progress):
        progress(ProgressEvent(kind="phase", message="正在理解问题并制定研究计划"))
        progress(ProgressEvent(kind="evidence", message="已读取 2 条可引用证据"))
        return TurnResult(outcome="answered", assistant_content="Answer")

    result = streamlit_app._run_live_turn(operation)

    assert result.outcome == "answered"
    assert fake.roles == ["assistant"]
    assert fake.status_value.initial == ("正在准备研究", True)
    assert [item["label"] for item in fake.status_value.updates] == [
        "正在理解问题并制定研究计划",
        "已读取 2 条可引用证据",
        "研究完成",
    ]
    assert fake.timeline.values[-1].splitlines() == [
        "1. 正在理解问题并制定研究计划",
        "2. 已读取 2 条可引用证据",
        "3. 研究完成",
    ]
    assert fake.markdown_values == ["Answer"]


def test_history_collapses_research_process_and_citations(monkeypatch):
    import pageindex_agent.streamlit_app as streamlit_app
    from pageindex_agent.domain import CitationSnapshot, Message, ProgressRecord, TurnRecord

    revision = "sha256:" + "0" * 64
    turn = TurnRecord(
        turn_id="turn_1",
        conversation_id="conv_1",
        turn_number=1,
        status="completed",
        scope_doc_ids=["doc_1"],
        progress_events=[
            ProgressRecord(kind="phase", message="正在查询"),
            ProgressRecord(kind="evidence", message="已获得视觉证据"),
        ],
        started_at="2026-08-03T00:00:00+00:00",
        finished_at="2026-08-03T00:01:00+00:00",
    )
    citation = CitationSnapshot(
        citation_id="cite_001",
        doc_id="doc_1",
        document_revision=revision,
        document_name="report.pdf",
        source_kind="pdf_page",
        physical_page=2,
        availability="current",
    )
    messages = [
        Message(
            message_id="msg_1",
            turn_id="turn_1",
            role="user",
            content="What is this?",
            created_at="2026-08-03T00:00:00+00:00",
        ),
        Message(
            message_id="msg_2",
            turn_id="turn_1",
            role="assistant",
            content="Answer [cite_001]",
            citations=[citation],
            created_at="2026-08-03T00:01:00+00:00",
        ),
    ]

    class FakeChatMessage:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    class FakeExpander:
        def __init__(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    class FakeStreamlit:
        def __init__(self):
            self.expanders = []
            self.writes = []
            self.captions = []

        def chat_message(self, _role):
            return FakeChatMessage()

        def write(self, value):
            self.writes.append(value)

        def expander(self, label, expanded):
            self.expanders.append((label, expanded))
            return FakeExpander()

        def caption(self, value):
            self.captions.append(value)

    class FakeApplication:
        def history(self, conversation_id):
            assert conversation_id == "conv_1"
            return [turn], messages

    fake = FakeStreamlit()
    monkeypatch.setattr(streamlit_app, "st", fake)

    streamlit_app._render_history(FakeApplication(), "conv_1")

    assert fake.expanders == [("研究过程（2 个阶段）", False), ("引用（1）", False)]
    assert fake.writes == [
        "What is this?",
        "Answer [cite_001]",
        "1. 正在查询",
        "2. 已获得视觉证据",
    ]
    assert fake.captions == ["[cite_001] report.pdf, page 2 · current"]


def test_history_shows_retry_only_for_latest_failed_attempt(monkeypatch):
    import pageindex_agent.streamlit_app as streamlit_app
    from pageindex_agent.domain import Message, ProgressRecord, PublicFailure, TurnRecord

    failure = PublicFailure(
        failure_code="provider_unavailable",
        retryable=True,
        public_message="The model provider is unavailable. The turn can be retried.",
    )
    turns = [
        TurnRecord(
            turn_id="turn_1",
            conversation_id="conv_1",
            turn_number=1,
            status="failed",
            scope_doc_ids=["doc_1"],
            progress_events=[ProgressRecord(kind="phase", message="正在查询")],
            failure=failure,
            started_at="2026-08-03T00:00:00+00:00",
            finished_at="2026-08-03T00:00:01+00:00",
        ),
        TurnRecord(
            turn_id="turn_2",
            conversation_id="conv_1",
            turn_number=2,
            retry_of_turn_id="turn_1",
            status="failed",
            scope_doc_ids=["doc_1"],
            progress_events=[ProgressRecord(kind="phase", message="正在重试模型调用")],
            failure=failure,
            started_at="2026-08-03T00:01:00+00:00",
            finished_at="2026-08-03T00:01:01+00:00",
        ),
    ]
    messages = [
        Message(
            message_id="msg_1",
            turn_id="turn_1",
            role="user",
            content="What is this?",
            created_at="2026-08-03T00:00:00+00:00",
        ),
        Message(
            message_id="msg_2",
            turn_id="turn_2",
            role="user",
            content="What is this?",
            created_at="2026-08-03T00:01:00+00:00",
        ),
    ]

    class FakeChatMessage:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    class FakeExpander:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    class FakeStreamlit:
        def __init__(self):
            self.expanders = []
            self.buttons = []
            self.errors = []

        def expander(self, label, expanded):
            self.expanders.append((label, expanded))
            return FakeExpander()

        def chat_message(self, _role):
            return FakeChatMessage()

        def caption(self, _value):
            pass

        def write(self, _value):
            pass

        def error(self, value):
            self.errors.append(value)

        def button(self, _label, key):
            self.buttons.append(key)
            return False

    class FakeApplication:
        def history(self, conversation_id):
            assert conversation_id == "conv_1"
            return turns, messages

    fake = FakeStreamlit()
    monkeypatch.setattr(streamlit_app, "st", fake)

    streamlit_app._render_history(FakeApplication(), "conv_1")

    assert ("第 1 次尝试 · 研究失败", False) in fake.expanders
    assert ("第 2 次尝试 · 研究失败", True) in fake.expanders
    assert fake.buttons == ["retry-turn_2"]
    assert len(fake.errors) == 2


def test_history_renders_only_the_requested_turn_window(monkeypatch):
    import pageindex_agent.streamlit_app as streamlit_app
    from pageindex_agent.domain import Message, TurnSummary, TurnRecord

    summaries = [
        TurnSummary(
            turn_id=f"turn_{index}",
            conversation_id="conv_1",
            turn_number=index,
            status="completed",
            question=f"Question {index}",
            started_at="2026-08-03T00:00:00+00:00",
            finished_at="2026-08-03T00:01:00+00:00",
        )
        for index in range(1, 13)
    ]
    turns = [
        TurnRecord(
            turn_id=f"turn_{index}",
            conversation_id="conv_1",
            turn_number=index,
            status="completed",
            scope_doc_ids=["doc_1"],
            started_at="2026-08-03T00:00:00+00:00",
            finished_at="2026-08-03T00:01:00+00:00",
        )
        for index in (6, 7)
    ]
    messages = [
        Message(
            message_id=f"msg_{index}_{role}",
            turn_id=f"turn_{index}",
            role=role,
            content=f"{role} {index}",
            created_at="2026-08-03T00:00:00+00:00",
        )
        for index in (6, 7)
        for role in ("user", "assistant")
    ]

    class FakeChatMessage:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    class FakeContainer:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    class FakeStreamlit:
        session_state = {}

        def container(self, **_kwargs):
            return FakeContainer()

        def html(self, *_args, **_kwargs):
            pass

        def button(self, _label, **_kwargs):
            return False

        def chat_message(self, _role):
            return FakeChatMessage()

        def write(self, value):
            self.values.append(value)

        def __init__(self):
            self.values = []

    class FakeApplication:
        def __init__(self):
            self.window_calls = []

        def history_window(self, conversation_id, offset, limit):
            self.window_calls.append((conversation_id, offset, limit))
            return turns, messages

    fake = FakeStreamlit()
    application = FakeApplication()
    monkeypatch.setattr(streamlit_app, "st", fake)

    streamlit_app._render_history(
        application,
        "conv_1",
        summaries=summaries,
        start=2,
    )

    assert application.window_calls == [("conv_1", 2, 10)]
    assert fake.values == ["user 6", "assistant 6", "user 7", "assistant 7"]


def test_history_navigation_renders_latest_window_and_reuses_document_revisions():
    def app_fn():
        import streamlit as st

        import pageindex_agent.streamlit_app as streamlit_app
        from pageindex_agent.domain import Message, TurnRecord, TurnSummary

        summaries = [
            TurnSummary(
                turn_id=f"turn_{index}",
                conversation_id="conv_1",
                turn_number=index,
                status="completed",
                question=f"Question {index}",
                started_at="2026-08-03T00:00:00+00:00",
                finished_at="2026-08-03T00:01:00+00:00",
            )
            for index in range(1, 13)
        ]
        st.session_state.window_calls = st.session_state.get("window_calls", [])
        revision = {"doc_1": "sha256:" + "0" * 64}

        class FakeApplication:
            def turn_summaries(self, conversation_id):
                assert conversation_id == "conv_1"
                return summaries

            def history_window(
                self,
                conversation_id,
                offset,
                limit,
                *,
                document_revisions=None,
            ):
                assert conversation_id == "conv_1"
                st.session_state.window_calls.append(
                    (offset, limit, document_revisions)
                )
                turns = [
                    TurnRecord(
                        turn_id=f"turn_{index}",
                        conversation_id=conversation_id,
                        turn_number=index,
                        status="completed",
                        scope_doc_ids=["doc_1"],
                        started_at="2026-08-03T00:00:00+00:00",
                        finished_at="2026-08-03T00:01:00+00:00",
                    )
                    for index in range(offset + 1, min(offset + limit, 12) + 1)
                ]
                messages = [
                    Message(
                        message_id=f"msg_{index}_{role}",
                        turn_id=f"turn_{index}",
                        role=role,
                        content=f"{role} {index}",
                        created_at="2026-08-03T00:00:00+00:00",
                    )
                    for index in range(offset + 1, min(offset + limit, 12) + 1)
                    for role in ("user", "assistant")
                ]
                return turns, messages

        streamlit_app._render_history_navigation(
            FakeApplication(),
            "conv_1",
            revision,
        )

    from streamlit.testing.v1 import AppTest

    app = AppTest.from_function(app_fn).run()
    assert not app.exception
    assert app.session_state.window_calls == [(2, 10, {"doc_1": "sha256:" + "0" * 64})]


def test_history_focus_updates_offset_and_scroll_target(monkeypatch):
    import pageindex_agent.streamlit_app as streamlit_app
    from pageindex_agent.domain import TurnSummary

    summaries = [
        TurnSummary(
            turn_id=f"turn_{index}",
            conversation_id="conv_1",
            turn_number=index,
            status="completed",
            question=f"Question {index}",
            started_at="2026-08-03T00:00:00+00:00",
            finished_at="2026-08-03T00:01:00+00:00",
        )
        for index in range(1, 13)
    ]

    class FakeStreamlit:
        session_state = {}

    monkeypatch.setattr(streamlit_app, "st", FakeStreamlit())

    streamlit_app._focus_history_turn("conv_1", summaries, 1)

    assert FakeStreamlit.session_state == {
        "history-offset:conv_1": 0,
        "history-scroll-target:conv_1": "turn_1",
    }


def test_timeline_uses_native_anchors_for_loaded_turns(monkeypatch):
    import pageindex_agent.streamlit_app as streamlit_app
    from pageindex_agent.domain import TurnSummary

    summaries = [
        TurnSummary(
            turn_id=f"turn_{index}",
            conversation_id="conv_1",
            turn_number=index,
            status="completed",
            question=f"Question {index}",
            started_at="2026-08-03T00:00:00+00:00",
            finished_at="2026-08-03T00:01:00+00:00",
        )
        for index in range(1, 13)
    ]

    class FakeContainer:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    class FakeStreamlit:
        session_state = {}

        def __init__(self):
            self.html_values = []
            self.buttons = []

        def markdown(self, _value, **_kwargs):
            pass

        def caption(self, _value):
            pass

        def container(self, **_kwargs):
            return FakeContainer()

        def html(self, value, **_kwargs):
            self.html_values.append(value)

        def button(self, label, **kwargs):
            self.buttons.append((label, kwargs))
            return False

    fake = FakeStreamlit()
    monkeypatch.setattr(streamlit_app, "st", fake)

    streamlit_app._render_timeline("conv_1", summaries, start=2)

    rendered = "".join(fake.html_values)
    assert 'href="#pi-turn-turn_3"' in rendered
    assert 'href="#pi-turn-turn_12"' in rendered
    assert [label for label, _kwargs in fake.buttons] == ["1", "2"]
    assert 'href="#pi-turn-turn_1"' not in rendered

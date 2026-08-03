from __future__ import annotations

from streamlit.testing.v1 import AppTest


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
    assert app.info[0].value == "Create a conversation to begin."


def test_live_turn_renders_assistant_status_and_final_answer(monkeypatch):
    import pageindex_agent.streamlit_app as streamlit_app
    from pageindex_agent.domain import TurnResult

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

    class FakeStreamlit:
        def __init__(self):
            self.roles = []
            self.status_value = None
            self.markdown_values = []

        def chat_message(self, role):
            self.roles.append(role)
            return FakeChatMessage()

        def status(self, label, expanded):
            self.status_value = FakeStatus(label, expanded)
            return self.status_value

        def markdown(self, value):
            self.markdown_values.append(value)

        def error(self, _value):
            raise AssertionError("the scripted live turn should succeed")

    fake = FakeStreamlit()
    monkeypatch.setattr(streamlit_app, "st", fake)

    def operation(progress):
        progress("planning")
        progress("reading")
        return TurnResult(outcome="answered", assistant_content="Answer")

    result = streamlit_app._run_live_turn(operation)

    assert result.outcome == "answered"
    assert fake.roles == ["assistant"]
    assert fake.status_value.initial == ("正在准备研究", True)
    assert [item["label"] for item in fake.status_value.updates] == [
        "正在理解问题并制定研究计划",
        "正在读取和核对证据",
        "研究完成",
    ]
    assert fake.markdown_values == ["Answer"]

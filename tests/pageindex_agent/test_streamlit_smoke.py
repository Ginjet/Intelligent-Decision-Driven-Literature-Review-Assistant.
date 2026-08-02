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

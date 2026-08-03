from __future__ import annotations

from datetime import datetime, timezone
import importlib.util
from pathlib import Path
import sys

import pytest


_SCRIPT_PATH = Path(__file__).parents[1] / "scripts" / "capture_agent_ui.py"
_SPEC = importlib.util.spec_from_file_location("capture_agent_ui", _SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
capture_agent_ui = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = capture_agent_ui
_SPEC.loader.exec_module(capture_agent_ui)


def test_parse_viewports_deduplicates_without_reordering():
    viewports = capture_agent_ui.parse_viewports("mobile,desktop,mobile")

    assert [(item.name, item.width, item.height) for item in viewports] == [
        ("mobile", 390, 844),
        ("desktop", 1440, 1100),
    ]


def test_parse_viewports_rejects_unknown_names():
    with pytest.raises(ValueError, match="Unknown viewport"):
        capture_agent_ui.parse_viewports("tablet")


def test_capture_parser_does_not_accept_an_arbitrary_url():
    with pytest.raises(SystemExit):
        capture_agent_ui._parser().parse_args(["--url", "https://example.com"])


def test_capture_parser_defaults_to_local_user_chrome():
    args = capture_agent_ui._parser().parse_args([])

    assert args.browser == "chrome"
    assert args.cdp_url == "http://127.0.0.1:9222"


def test_capture_parser_accepts_isolated_chromium_fallback():
    args = capture_agent_ui._parser().parse_args(["--browser", "chromium"])

    assert args.browser == "chromium"


def test_is_agent_url_rejects_other_pages_and_query_strings():
    assert capture_agent_ui.is_agent_url("http://127.0.0.1:8501")
    assert capture_agent_ui.is_agent_url("http://127.0.0.1:8501/")
    assert not capture_agent_ui.is_agent_url("http://127.0.0.1:8501/?foo=bar")
    assert not capture_agent_ui.is_agent_url("http://127.0.0.1:8502")
    assert not capture_agent_ui.is_agent_url("https://example.com")


def test_capture_scroll_helpers_restore_the_user_position():
    class FakePage:
        def __init__(self):
            self.position = {
                "window": {"x": 0, "y": 120},
                "main": {"x": 0, "y": 640},
            }

        def evaluate(self, expression, argument=None):
            if argument is None:
                if "scrollX" in expression:
                    return self.position
                self.position = {
                    "window": {"x": 0, "y": 0},
                    "main": {"x": 0, "y": 0},
                }
            else:
                self.position = {
                    "window": {"x": argument["window"][0], "y": argument["window"][1]},
                    "main": {"x": argument["main"][0], "y": argument["main"][1]},
                }

    page = FakePage()
    original = capture_agent_ui._get_scroll_position(page)

    capture_agent_ui._scroll_to_top(page)
    assert page.position == {
        "window": {"x": 0, "y": 0},
        "main": {"x": 0, "y": 0},
    }

    capture_agent_ui._restore_scroll_position(page, original)
    assert page.position == {
        "window": {"x": 0, "y": 120},
        "main": {"x": 0, "y": 640},
    }


def test_make_capture_dir_uses_timestamp_and_avoids_collision(tmp_path: Path):
    now = datetime(2026, 8, 3, 12, 30, 45, tzinfo=timezone.utc)

    first = capture_agent_ui.make_capture_dir(tmp_path, now=now)
    second = capture_agent_ui.make_capture_dir(tmp_path, now=now)

    assert first.name == "20260803-123045"
    assert second.name == "20260803-123045-01"

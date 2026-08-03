"""Capture the running Agent UI at stable desktop and mobile viewports."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any


DEFAULT_URL = "http://127.0.0.1:8501"
DEFAULT_BROWSER = "chrome"
DEFAULT_CDP_URL = "http://127.0.0.1:9222"
DEFAULT_OUTPUT_ROOT = Path(".local") / "scratch" / "ui"
AGENT_PAGE_TITLE = "PageIndex Research"
MAIN_SCROLL_CONTAINER_SELECTOR = '[data-testid="stAppScrollToBottomContainer"]'


@dataclass(frozen=True, slots=True)
class Viewport:
    name: str
    width: int
    height: int


AVAILABLE_VIEWPORTS = (
    Viewport("desktop", 1440, 1100),
    Viewport("mobile", 390, 844),
)


def parse_viewports(value: str) -> tuple[Viewport, ...]:
    requested = [item.strip().lower() for item in value.split(",") if item.strip()]
    available = {viewport.name: viewport for viewport in AVAILABLE_VIEWPORTS}
    unknown = [item for item in requested if item not in available]
    if unknown:
        names = ", ".join(viewport.name for viewport in AVAILABLE_VIEWPORTS)
        raise ValueError(f"Unknown viewport(s): {', '.join(unknown)}. Choose from {names}.")
    if not requested:
        raise ValueError("At least one viewport is required.")
    return tuple(available[item] for item in dict.fromkeys(requested))


def make_capture_dir(
    output_root: str | Path = DEFAULT_OUTPUT_ROOT,
    *,
    now: datetime | None = None,
) -> Path:
    root = Path(output_root)
    current = now or datetime.now(timezone.utc)
    stem = current.strftime("%Y%m%d-%H%M%S")
    candidate = root / stem
    suffix = 1
    while candidate.exists():
        candidate = root / f"{stem}-{suffix:02d}"
        suffix += 1
    candidate.mkdir(parents=True, exist_ok=False)
    return candidate


def is_agent_url(url: str) -> bool:
    """Return whether a URL is the exact local Agent page we are allowed to capture."""
    return url in {DEFAULT_URL, f"{DEFAULT_URL}/"}


def validate_cdp_url(value: str) -> str:
    """Keep CDP connections local so this tool cannot inspect a remote browser."""
    from urllib.parse import urlparse

    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in {
        "127.0.0.1",
        "localhost",
        "::1",
    }:
        raise ValueError("CDP URL must point to a local HTTP(S) endpoint.")
    if not parsed.port:
        raise ValueError("CDP URL must include a port, for example http://127.0.0.1:9222.")
    return value.rstrip("/")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Open a running Streamlit Agent and save UI screenshots."
    )
    parser.add_argument(
        "--browser",
        choices=("chrome", "chromium"),
        default=DEFAULT_BROWSER,
        help=(
            "Browser source: connect to the user's Chrome over local CDP by default, "
            "or launch an isolated Chromium browser."
        ),
    )
    parser.add_argument(
        "--cdp-url",
        type=validate_cdp_url,
        default=DEFAULT_CDP_URL,
        help=f"Local Chrome DevTools endpoint (default: {DEFAULT_CDP_URL})",
    )
    parser.add_argument(
        "--viewports",
        type=parse_viewports,
        default=AVAILABLE_VIEWPORTS,
        metavar="NAMES",
        help="Comma-separated viewport names: desktop,mobile",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=30,
        help="Navigation and app readiness timeout (default: 30)",
    )
    parser.add_argument(
        "--wait-seconds",
        type=float,
        default=2,
        help="Additional wait after the Streamlit shell is visible (default: 2)",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="Show the browser window while capturing.",
    )
    return parser


def capture_ui(
    viewports: tuple[Viewport, ...],
    *,
    timeout_seconds: float,
    wait_seconds: float,
    headed: bool,
    browser: str = DEFAULT_BROWSER,
    cdp_url: str = DEFAULT_CDP_URL,
) -> tuple[Path, dict[str, Any]]:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError(
            "Playwright is not installed. Run `uv sync --dev` and "
            "`uv run playwright install chromium` once."
        ) from exc

    if timeout_seconds <= 0 or wait_seconds < 0:
        raise ValueError("Timeout must be positive and wait time cannot be negative.")
    if browser not in {"chrome", "chromium"}:
        raise ValueError("Browser must be chrome or chromium.")
    cdp_url = validate_cdp_url(cdp_url)

    capture_dir = make_capture_dir(DEFAULT_OUTPUT_ROOT)
    captures: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []

    with sync_playwright() as playwright:
        if browser == "chrome":
            connected_browser = _connect_to_chrome(
                playwright,
                cdp_url,
                timeout_seconds=timeout_seconds,
            )
            try:
                page = _find_agent_page(connected_browser)
                original_viewport = page.viewport_size
                original_scroll = _get_scroll_position(page)
                try:
                    for viewport in viewports:
                        try:
                            page.set_viewport_size(
                                {"width": viewport.width, "height": viewport.height}
                            )
                            _scroll_to_top(page)
                            _assert_agent_page(page)
                            page.locator('[data-testid="stAppViewContainer"]').wait_for(
                                state="visible",
                                timeout=int(timeout_seconds * 1000),
                            )
                            page.wait_for_timeout(int(wait_seconds * 1000))
                            _assert_agent_page(page)
                            screenshot_path = capture_dir / (
                                f"{viewport.name}-{viewport.width}x{viewport.height}.png"
                            )
                            page.screenshot(path=str(screenshot_path), full_page=True)
                            captures.append(
                                {
                                    "viewport": viewport.name,
                                    "width": viewport.width,
                                    "height": viewport.height,
                                    "path": screenshot_path.name,
                                }
                            )
                            print(f"Captured {viewport.name}: {screenshot_path}")
                        except Exception as exc:
                            failures.append(
                                {
                                    "viewport": viewport.name,
                                    "error": f"{type(exc).__name__}: {exc}",
                                }
                            )
                            print(f"Failed {viewport.name}: {exc}", file=sys.stderr)
                finally:
                    if original_viewport is not None:
                        page.set_viewport_size(original_viewport)
                    _restore_scroll_position(page, original_scroll)
            finally:
                connected_browser.close()
        else:
            launched_browser = playwright.chromium.launch(headless=not headed)
            try:
                for viewport in viewports:
                    context = launched_browser.new_context(
                        viewport={"width": viewport.width, "height": viewport.height},
                        device_scale_factor=1,
                    )
                    try:
                        page = context.new_page()
                        page.goto(
                            DEFAULT_URL,
                            wait_until="domcontentloaded",
                            timeout=int(timeout_seconds * 1000),
                        )
                        _assert_agent_page(page)
                        page.locator('[data-testid="stAppViewContainer"]').wait_for(
                            state="visible",
                            timeout=int(timeout_seconds * 1000),
                        )
                        page.wait_for_timeout(int(wait_seconds * 1000))
                        _assert_agent_page(page)
                        screenshot_path = capture_dir / (
                            f"{viewport.name}-{viewport.width}x{viewport.height}.png"
                        )
                        page.screenshot(path=str(screenshot_path), full_page=True)
                        captures.append(
                            {
                                "viewport": viewport.name,
                                "width": viewport.width,
                                "height": viewport.height,
                                "path": screenshot_path.name,
                            }
                        )
                        print(f"Captured {viewport.name}: {screenshot_path}")
                    except Exception as exc:
                        failures.append(
                            {
                                "viewport": viewport.name,
                                "error": f"{type(exc).__name__}: {exc}",
                            }
                        )
                        print(f"Failed {viewport.name}: {exc}", file=sys.stderr)
                    finally:
                        context.close()
            finally:
                launched_browser.close()

    metadata: dict[str, Any] = {
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "url": DEFAULT_URL,
        "browser": browser,
        "cdp_url": cdp_url if browser == "chrome" else None,
        "headed": headed,
        "captures": captures,
        "failures": failures,
    }
    (capture_dir / "capture.json").write_text(
        json.dumps(metadata, ensure_ascii=True, indent=2) + "\n",
        encoding="utf-8",
    )
    return capture_dir, metadata


def _connect_to_chrome(playwright: Any, cdp_url: str, *, timeout_seconds: float) -> Any:
    try:
        return playwright.chromium.connect_over_cdp(
            cdp_url,
            timeout=int(timeout_seconds * 1000),
        )
    except Exception as exc:
        raise RuntimeError(
            f"无法连接用户 Chrome 的 CDP 端点 {cdp_url}。请使用远程调试端口启动 Chrome，"
            "并打开 http://127.0.0.1:8501；或改用 --browser chromium。"
        ) from exc


def _find_agent_page(browser: Any) -> Any:
    pages = [
        page
        for context in browser.contexts
        for page in context.pages
        if is_agent_url(page.url)
    ]
    if not pages:
        raise RuntimeError(
            f"未找到已打开的 Agent 页面 {DEFAULT_URL}。请在用户 Chrome 中打开该地址。"
        )
    page = pages[0]
    _assert_agent_page(page)
    return page


def _assert_agent_page(page: Any) -> None:
    if not is_agent_url(page.url):
        raise RuntimeError(
            f"Refusing to capture: only the exact Agent URL {DEFAULT_URL} is allowed."
        )
    if page.title().strip() != AGENT_PAGE_TITLE:
        raise RuntimeError("Refusing to capture: the page is not the PageIndex Agent UI.")


def _get_scroll_position(
    page: Any,
) -> dict[str, tuple[float, float] | None]:
    positions = page.evaluate(
        f"""() => {{
            const main = document.querySelector({MAIN_SCROLL_CONTAINER_SELECTOR!r});
            return {{
                window: {{x: window.scrollX, y: window.scrollY}},
                main: main ? {{x: main.scrollLeft, y: main.scrollTop}} : null,
            }};
        }}"""
    )
    if not isinstance(positions, dict):
        raise RuntimeError("Could not read the Agent page scroll position.")
    return {
        "window": _scroll_coordinates(positions.get("window")),
        "main": _optional_scroll_coordinates(positions.get("main")),
    }


def _scroll_to_top(page: Any) -> None:
    page.evaluate(
        f"""() => {{
            window.scrollTo(0, 0);
            const main = document.querySelector({MAIN_SCROLL_CONTAINER_SELECTOR!r});
            if (main) main.scrollTo(0, 0);
        }}"""
    )


def _restore_scroll_position(page: Any, positions: dict[str, tuple[float, float] | None]) -> None:
    payload = {
        "window": list(positions["window"]),
        "main": list(positions["main"]) if positions["main"] is not None else None,
    }
    page.evaluate(
        f"""(positions) => {{
            window.scrollTo(positions.window[0], positions.window[1]);
            const main = document.querySelector({MAIN_SCROLL_CONTAINER_SELECTOR!r});
            if (main && positions.main) main.scrollTo(positions.main[0], positions.main[1]);
        }}""",
        payload,
    )


def _scroll_coordinates(value: Any) -> tuple[float, float]:
    if not isinstance(value, dict):
        raise RuntimeError("Could not read the Agent page scroll position.")
    try:
        return float(value["x"]), float(value["y"])
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("Could not read the Agent page scroll position.") from exc


def _optional_scroll_coordinates(value: Any) -> tuple[float, float] | None:
    return None if value is None else _scroll_coordinates(value)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        capture_dir, metadata = capture_ui(
            args.viewports,
            timeout_seconds=args.timeout_seconds,
            wait_seconds=args.wait_seconds,
            headed=args.headed,
            browser=args.browser,
            cdp_url=args.cdp_url,
        )
    except Exception as exc:
        print(f"UI capture failed: {exc}", file=sys.stderr)
        return 1
    print(f"Capture directory: {capture_dir}")
    return 0 if not metadata["failures"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

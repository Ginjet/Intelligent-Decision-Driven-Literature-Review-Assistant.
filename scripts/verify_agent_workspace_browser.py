"""Run a deterministic browser smoke test against the built Agent workspace."""

from __future__ import annotations

import argparse
from pathlib import Path
import socket
import threading
import tempfile
import time

from pageindex_agent.application import AgentApplicationService
from pageindex_agent.config import RuntimeConfig
from pageindex_agent.domain import DocumentSummary, TurnResult
from pageindex_agent.gateway.app import create_app
from pageindex_agent.infrastructure.sqlite_repository import SQLiteConversationRepository
from pageindex_agent.ports import ProgressEvent


REVISION = "sha256:" + "a" * 64


class DemoManagement:
    def __init__(self) -> None:
        self.document = DocumentSummary(
            doc_id="doc_demo",
            document_revision=REVISION,
            document_type="md",
            doc_name="research-notes.md",
            doc_description="Deterministic browser fixture",
            line_count=8,
        )
        self.documents = [
            self.document,
            DocumentSummary(
                doc_id="doc_demo_2",
                document_revision=REVISION,
                document_type="md",
                doc_name="unselected-notes.md",
                line_count=4,
            ),
        ]

    def list_documents(self) -> list[DocumentSummary]:
        return list(self.documents)

    def list_document_refs(self) -> list[dict[str, str]]:
        return [{"doc_id": item.doc_id, "document_revision": item.document_revision} for item in self.documents]

    def descriptors(self, refs: list[dict[str, str]]) -> list[DocumentSummary]:
        by_id = {item.doc_id: item for item in self.documents}
        return [by_id[ref["doc_id"]] for ref in refs]

    def delete_document(self, doc_id: str) -> dict[str, str]:
        time.sleep(0.25)
        self.documents = [item for item in self.documents if item.doc_id != doc_id]
        return {"action": "delete", "doc_id": doc_id}

    def upload_document(self, filename: str, content: bytes, mode: str = "auto") -> DocumentSummary:
        time.sleep(0.25)
        document = DocumentSummary(
            doc_id=f"doc_uploaded_{len(self.documents)}",
            document_revision=REVISION,
            document_type="md",
            doc_name=filename,
            line_count=max(1, content.count(b"\n") + 1),
        )
        self.documents.append(document)
        return document

    def close(self) -> None:
        return None


class DemoRunner:
    def __init__(self) -> None:
        self.pause_calls: dict[str, int] = {}

    def run(self, _request, progress=None):
        if _request.question == "Pause fixture":
            count = self.pause_calls.get(_request.turn_id, 0) + 1
            self.pause_calls[_request.turn_id] = count
            if count == 1:
                if progress:
                    progress(ProgressEvent(kind="phase", message="Fixture pause boundary"))
                # The gateway must persist pause before this late model result returns.
                time.sleep(0.9)
                return TurnResult(outcome="answered", assistant_content="Late fixture answer")
            if progress:
                progress(ProgressEvent(kind="phase", message="Fixture recovery phase"))
            return TurnResult(outcome="answered", assistant_content="Recovered fixture answer")
        if progress:
            progress(ProgressEvent(kind="phase", message="Fixture phase"))
            time.sleep(0.2)
            progress(
                ProgressEvent(
                    kind="action",
                    message="正在查找：fixture answer",
                    tool_name="search",
                    objective="fixture answer",
                )
            )
            time.sleep(0.35)
            progress(
                ProgressEvent(
                    kind="evidence",
                    message="已获得 1 条可引用证据",
                    tool_name="read_text",
                    objective="确认 fixture answer",
                    locator={
                        "documents": ["research-notes.md"],
                        "lineRanges": [{"start": 1, "end": 8}],
                        "sourceKinds": ["markdown_lines"],
                    },
                    effect={"new_observations": 1},
                    observation_count=1,
                )
            )
            time.sleep(0.2)
        return TurnResult(outcome="answered", assistant_content="Fixture answer")


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frontend-root", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, default=Path(".local/artifacts/agent-workspace-browser"))
    parser.add_argument("--screenshots", action="store_true", help="write desktop and mobile screenshots")
    return parser


def main() -> int:
    args = _parser().parse_args()
    frontend_root = args.frontend_root.resolve()
    if not (frontend_root / "index.html").is_file():
        raise SystemExit(f"frontend build is missing: {frontend_root}")
    if args.screenshots:
        args.output_root.mkdir(parents=True, exist_ok=True)

    scratch_root = Path(".local/scratch")
    scratch_root.mkdir(parents=True, exist_ok=True)
    fixture_dir = tempfile.TemporaryDirectory(dir=scratch_root)
    repository = SQLiteConversationRepository(Path(fixture_dir.name) / "agent.db")
    service = AgentApplicationService(repository, DemoManagement(), DemoRunner(), RuntimeConfig())
    app = create_app(application=service, frontend_dir=frontend_root)

    import uvicorn

    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    server_thread = threading.Thread(target=server.run, name="agent-browser-fixture", daemon=True)
    server_thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and server_thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        if not server.started:
            raise RuntimeError("fixture gateway did not start")

        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 1000})
            page = context.new_page()
            console_errors: list[str] = []
            page_errors: list[str] = []
            http_errors: list[str] = []
            page.on("dialog", lambda dialog: dialog.accept())
            page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else print(f"browser console [{message.type}]: {message.text}"))
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.on("response", lambda response: http_errors.append(f"{response.status} {response.url}") if response.status >= 400 else None)
            page.on("requestfailed", lambda request: print(f"browser request failed: {request.url} {request.failure}"))
            base_url = f"http://127.0.0.1:{port}/"
            page.goto(base_url, wait_until="domcontentloaded")
            try:
                page.locator(".empty-workspace").wait_for(timeout=10_000)
            except Exception:
                print(f"browser initial text: {page.locator('body').inner_text()}")
                print(f"browser initial html: {page.locator('body').inner_html()}")
                resources = page.evaluate("performance.getEntriesByType('resource').map((entry) => entry.name)")
                scripts = page.evaluate("Array.from(document.scripts).map((script) => script.src)")
                print(f"browser resources: {resources}")
                print(f"browser scripts: {scripts}")
                print(f"browser script type: {page.evaluate('document.scripts[0].type')}")
                print(f"browser ready state: {page.evaluate('document.readyState')}")
                print(f"browser fetch type: {page.evaluate('typeof window.fetch')}")
                script_url = page.evaluate("document.scripts[0].src")
                module_result = page.evaluate("(url) => import(url).catch((error) => String(error))", script_url)
                print(f"browser manual module result: {module_result}")
                raise
            page.locator(".empty-workspace .primary-button").click()
            page.locator(".workspace-header").wait_for()
            page.locator(".scope-button").click()
            page.locator(".scope-option input[type='checkbox']").first.click()
            page.get_by_text("1 个文档已纳入范围").wait_for()
            page.locator("textarea[aria-label='研究问题']").fill("What does the fixture say?")
            page.locator("textarea[aria-label='研究问题']").press("Control+Enter")
            page.locator(".turn-chapter .progress-strip").wait_for(timeout=10_000)
            page.get_by_text("正在查找：fixture answer", exact=True).first.wait_for(timeout=10_000)
            if page.locator(".progress-details").count() != 0:
                raise AssertionError("the live turn rendered a duplicate historical progress panel")
            if page.get_by_text("正在整理来源并校验答案", exact=True).count() != 0:
                raise AssertionError("the live turn rendered the replaced generic progress message")
            if page.locator(".research-surface > .progress-strip").count() != 0:
                raise AssertionError("the live research action was rendered outside its turn chapter")
            page.locator(".trace-content").wait_for(timeout=10_000)
            page.locator(".trace-content").get_by_text("正在查找：fixture answer", exact=True).wait_for(timeout=10_000)
            try:
                page.locator(".answer-body").wait_for(timeout=10_000)
            except Exception:
                print(f"browser post-submit text: {page.locator('body').inner_text()}")
                raise
            if "Fixture answer" not in page.locator(".answer-body").inner_text():
                raise AssertionError("the fixture answer was not rendered")
            page.locator(".progress-details").first.click()
            page.get_by_text("正在查找：fixture answer").first.wait_for()
            page.get_by_text("确认 fixture answer").first.wait_for()
            page.locator(".segmented-control button[role='tab']").filter(has_text="Trace").click()
            page.locator(".trace-content").wait_for(timeout=10_000)
            page.locator(".trace-item").first.wait_for(timeout=10_000)
            page.get_by_text("正在查找：fixture answer", exact=True).first.wait_for(timeout=10_000)

            composer = page.locator("textarea[aria-label='研究问题']")
            composer.fill("Pause fixture")
            composer.press("Control+Enter")
            pause_button = page.get_by_role("button", name="停止", exact=True)
            pause_button.wait_for(timeout=10_000)
            pause_button.click()
            page.get_by_role("button", name="继续", exact=True).wait_for(timeout=10_000)
            page.wait_for_timeout(1_100)
            if page.get_by_text("Late fixture answer", exact=True).count():
                raise AssertionError("a paused Attempt published a late answer")
            page.get_by_role("button", name="继续", exact=True).click()
            page.wait_for_function(
                "() => document.body.innerText.includes('ATTEMPT 002') && "
                "document.body.innerText.includes('研究已完成')",
                timeout=15_000,
            )
            page.reload(wait_until="domcontentloaded")
            page.get_by_text("Recovered fixture answer", exact=True).wait_for(timeout=10_000)
            if page.get_by_text("Late fixture answer", exact=True).count():
                raise AssertionError("a paused Attempt leaked into the recovered trace")

            for index in range(7):
                composer = page.locator("textarea[aria-label='研究问题']")
                expected_turns = index + 2
                if index:
                    page.wait_for_function(
                        "(expected) => document.querySelector('.turn-count')?.textContent?.includes(expected)",
                        arg=f"{expected_turns - 1:02d} TURNS",
                    )
                page.wait_for_function(
                    "() => !document.querySelector(\"textarea[aria-label='研究问题']\")?.disabled"
                )
                composer.fill(f"What does fixture turn {index + 2} say?")
                composer.press("Control+Enter")
                page.wait_for_function(
                    "(expected) => document.querySelector('.turn-count')?.textContent?.includes(expected)",
                    arg=f"{expected_turns:02d} TURNS",
                )
            page.locator(".chapter-stream").wait_for()
            scroll_metrics = page.locator(".chapter-stream").evaluate(
                "element => ({ scrollHeight: element.scrollHeight, clientHeight: element.clientHeight })"
            )
            if scroll_metrics["scrollHeight"] <= scroll_metrics["clientHeight"]:
                raise AssertionError(f"research stream did not become scrollable: {scroll_metrics}")
            stream = page.locator(".chapter-stream")
            before_scroll = stream.evaluate("element => element.scrollTop")
            box = stream.bounding_box()
            if box:
                page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            page.mouse.wheel(0, 900)
            page.wait_for_timeout(250)
            after_scroll = stream.evaluate("element => element.scrollTop")
            if after_scroll <= before_scroll:
                raise AssertionError(
                    f"research stream did not respond to mouse-wheel scrolling: before={before_scroll}, after={after_scroll}, metrics={scroll_metrics}"
                )
            page.locator(".delete-selection-box").nth(1).check()
            page.locator("button[aria-label='删除已选 1 份文档']").click()
            page.get_by_text("正在删除 1 份文档").wait_for()
            page.wait_for_function("() => document.querySelectorAll('.document-row').length === 1")
            page.locator("input[type='file']").set_input_files({"name": "uploaded.md", "mimeType": "text/markdown", "buffer": b"# Uploaded\n"})
            page.get_by_text("正在上传 uploaded.md").wait_for()
            page.wait_for_function("() => document.querySelectorAll('.document-row').length === 2")
            resizer = page.locator("[role='separator'][aria-label='调整检查器宽度']")
            resizer.wait_for()
            initial_width = int(resizer.get_attribute("aria-valuenow") or 0)
            initial_research_width = page.locator(".research-column").evaluate("element => element.clientWidth")
            resize_box = resizer.bounding_box()
            if resize_box is None:
                raise AssertionError("inspector resize handle is not measurable")
            page.mouse.move(resize_box["x"] + resize_box["width"] / 2, resize_box["y"] + 120)
            page.mouse.down()
            page.mouse.move(resize_box["x"] - 80, resize_box["y"] + 120, steps=5)
            page.mouse.up()
            page.wait_for_function(
                "(initial) => Number(document.querySelector('[role=separator]')?.getAttribute('aria-valuenow')) !== initial",
                arg=initial_width,
            )
            resized_width = int(resizer.get_attribute("aria-valuenow") or 0)
            if not 280 <= resized_width <= 960 or resized_width == initial_width:
                raise AssertionError(f"inspector width did not resize within bounds: {initial_width} -> {resized_width}")
            resizer.press("End")
            viewport_width = page.evaluate("window.innerWidth")
            expected_max_width = min(960, max(280, viewport_width - 272 - 520 - 12))
            page.wait_for_function(
                "(expected) => Number(document.querySelector('[role=separator]')?.getAttribute('aria-valuenow')) === expected",
                arg=expected_max_width,
            )
            maximized_width = int(resizer.get_attribute("aria-valuenow") or 0)
            research_width = page.locator(".research-column").evaluate("element => element.clientWidth")
            chapter_width = page.locator(".turn-chapter").last.evaluate("element => element.clientWidth")
            stream_width = page.locator(".chapter-stream").evaluate("element => element.clientWidth")
            composer_width = page.locator(".composer").evaluate("element => element.clientWidth")
            inspector_panel_width = page.locator(".inspector-panel").evaluate("element => element.clientWidth")
            trace_width = page.locator(".trace-content").evaluate("element => element.clientWidth")
            if maximized_width != expected_max_width or research_width >= initial_research_width:
                raise AssertionError(f"workspace columns did not reflow: inspector={maximized_width}, research={initial_research_width}->{research_width}")
            if chapter_width < stream_width - 10 or composer_width < stream_width - 10:
                raise AssertionError(f"research content did not fill its column: chapter={chapter_width}, composer={composer_width}, stream={stream_width}")
            if trace_width < inspector_panel_width - 40:
                raise AssertionError(f"inspector content did not fill its panel: trace={trace_width}, panel={inspector_panel_width}")
            conversation_url = page.url
            if "conversationId=" not in conversation_url:
                raise AssertionError("conversation state was not written to the URL")
            if args.screenshots:
                page.screenshot(path=str(args.output_root / "desktop.png"), full_page=True)

            page.reload(wait_until="domcontentloaded")
            page.locator(".answer-body").first.wait_for()
            if "Fixture answer" not in page.locator(".answer-body").first.inner_text():
                raise AssertionError("URL refresh did not restore the selected conversation")

            page.set_viewport_size({"width": 390, "height": 844})
            page.reload(wait_until="domcontentloaded")
            page.locator(".answer-body").first.wait_for()
            horizontal_overflow = page.evaluate("document.documentElement.scrollWidth > document.documentElement.clientWidth + 1")
            if horizontal_overflow:
                raise AssertionError("mobile workspace has horizontal overflow")
            if args.screenshots:
                page.screenshot(path=str(args.output_root / "mobile.png"), full_page=True)
            expected_model_catalog_errors = [
                item for item in http_errors
                if item.startswith("503 ") and item.endswith("/api/v1/models")
            ]
            unexpected_http_errors = [item for item in http_errors if item not in expected_model_catalog_errors]
            unexpected_console_errors = [
                item for item in console_errors
                if "status of 503" not in item
            ]
            if unexpected_console_errors or page_errors or unexpected_http_errors:
                raise AssertionError(
                    "browser runtime errors: "
                    f"console={unexpected_console_errors!r}, page={page_errors!r}, http={unexpected_http_errors!r}"
                )
            context.close()
            browser.close()
    finally:
        server.should_exit = True
        server_thread.join(timeout=10)
        service.close()
        fixture_dir.cleanup()
    print("browser verification: success")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

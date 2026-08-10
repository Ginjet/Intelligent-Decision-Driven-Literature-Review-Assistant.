"""Live DOM acceptance for the Agent dual-query fixed-fusion search path.

Launches the real PageIndex backend and Agent gateway in an isolated
``.local`` namespace, drives the production React build through upload, scope,
research, evidence read, answer, and citation preview, then audits the backend
session trace for the dual-query fusion contract.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
from typing import Any
from uuid import uuid4

from evaluation.isolation import IsolatedServices
from pageindex_agent.config import load_agent_config


QUESTION = (
    "根据 RAVEN-731，在紧急生产回滚前，谁必须取得谁的哪种批准？"
)
FIXTURE_NAME = "agent_dual_query_fusion_research.md"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _run_id() -> str:
    return f"{_now()}-{uuid4().hex[:8]}"


def _sanitized_report(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return {
            str(key): _sanitized_report(item)
            for key, item in value.items()
            if str(key).casefold()
            not in {"authorization", "api_key", "password", "token", "secret"}
        }
    if isinstance(value, list):
        return [_sanitized_report(item) for item in value]
    return value


def _audit_backend_search(session_db: Path) -> dict[str, Any]:
    if not session_db.is_file():
        return {
            "found": False,
            "message": "backend session database is missing",
        }
    connection = sqlite3.connect(str(session_db))
    try:
        rows = connection.execute(
            """
            SELECT event_id, event_type, status_code, payload_json
            FROM events
            WHERE path = '/agent/search'
            ORDER BY event_id ASC
            """
        ).fetchall()
    finally:
        connection.close()
    if not rows:
        return {
            "found": False,
            "message": "no /agent/search request was recorded",
        }

    request_body = None
    response_body = None
    status_code = None
    for _event_id, event_type, raw_status, payload_json in rows:
        try:
            payload = json.loads(payload_json)
        except (TypeError, json.JSONDecodeError):
            continue
        if event_type == "request.started":
            request = payload.get("request", {})
            if isinstance(request, dict) and isinstance(request.get("body"), dict):
                request_body = request["body"]
        elif event_type == "request.completed" and raw_status == 200:
            response = payload.get("response", {})
            if isinstance(response, dict) and isinstance(response.get("body"), dict):
                response_body = response["body"]
                status_code = raw_status
    if request_body is None or response_body is None:
        return {
            "found": True,
            "message": "search request or response payload is missing",
            "request_body": request_body,
            "response_body": response_body,
        }

    bm25_query = str(request_body.get("bm25_query", "")).strip()
    semantic_query = str(request_body.get("semantic_query", "")).strip()
    channels = response_body.get("diagnostics", {}).get("channels", [])
    warnings = response_body.get("warnings", [])
    return {
        "found": True,
        "request": {
            "keys": sorted(str(key) for key in request_body),
            "bm25_query": bm25_query,
            "semantic_query": semantic_query,
            "bm25_length": len(bm25_query),
            "semantic_length": len(semantic_query),
        },
        "response": {
            "status_code": status_code,
            "mode_used": response_body.get("mode_used"),
            "channels": list(channels) if isinstance(channels, list) else channels,
            "warning_codes": [
                item.get("code")
                for item in warnings
                if isinstance(item, dict) and isinstance(item.get("code"), str)
            ],
        },
    }


def _check_audit(audit: dict[str, Any]) -> tuple[bool, str]:
    if not audit.get("found"):
        return False, str(audit.get("message", "search trace was not found"))
    request = audit.get("request", {})
    response = audit.get("response", {})
    keys = request.get("keys", [])
    if set(keys) != {"bm25_query", "semantic_query", "levels", "doc_ids"}:
        return False, f"search request has unexpected keys: {keys}"
    bm25 = request.get("bm25_query", "")
    semantic = request.get("semantic_query", "")
    if not bm25 or not semantic:
        return False, "search request contains an empty query"
    if len(bm25) > 1000 or len(semantic) > 1000:
        return False, "search request contains an over-long query"
    if bm25 == semantic:
        return False, "live model generated identical bm25_query and semantic_query"
    if response.get("mode_used") != "fusion_rerank":
        return False, f"mode_used is {response.get('mode_used')!r}"
    if set(response.get("channels", [])) != {"bm25", "semantic"}:
        return False, f"channels are {response.get('channels')!r}"
    if response.get("warning_codes"):
        return False, f"search returned warnings: {response.get('warning_codes')}"
    return True, "backend trace matches the dual-query fixed-fusion contract"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--frontend-root",
        type=Path,
        required=True,
        help="production React build directory containing index.html",
    )
    parser.add_argument(
        "--output-root",
        type=Path,
        default=None,
        help="artifact root; defaults to .local/artifacts/agent-dual-query-fusion/<run>",
    )
    parser.add_argument(
        "--run-id",
        default=None,
        help="stable run id for reports and logs",
    )
    parser.add_argument(
        "--research-timeout-seconds",
        type=int,
        default=600,
        help="single-turn DOM research timeout (default: 600)",
    )
    return parser


def _dom_research(
    page,
    fixture_path: Path,
    *,
    frontend_url: str,
    research_timeout_seconds: int,
    screenshot_dir: Path,
) -> dict[str, Any]:
    page.goto(frontend_url, wait_until="domcontentloaded")
    page.locator(".empty-workspace").wait_for(timeout=15_000)
    page.locator(".empty-workspace .primary-button").click()
    page.locator(".workspace-header").wait_for(timeout=15_000)

    page.locator("input[type='file']").set_input_files(str(fixture_path))
    page.wait_for_function(
        "(name) => document.querySelector('.document-row .document-name')"
        "?.textContent?.includes(name)",
        arg=FIXTURE_NAME,
        timeout=60_000,
    )

    page.locator(".scope-button").click()
    checkbox = page.locator(".scope-option input[type='checkbox']").first
    checkbox.wait_for(timeout=10_000)
    checkbox.click()
    page.get_by_text("1 个文档已纳入范围").wait_for(timeout=10_000)

    composer = page.locator("textarea[aria-label='研究问题']")
    composer.fill(QUESTION)
    composer.press("Control+Enter")
    page.locator(".turn-chapter .progress-strip").wait_for(timeout=15_000)

    page.locator(".answer-body").wait_for(timeout=research_timeout_seconds * 1000)
    page.wait_for_function(
        "() => document.querySelector('.answer-body')?.innerText?.trim()?.length > 0",
        timeout=research_timeout_seconds * 1000,
    )
    answer_text = page.locator(".answer-body").inner_text()
    lowered = answer_text.casefold()
    written_ok = (
        "written approval" in lowered
        or ("written" in lowered and ("approval" in lowered or "批准" in answer_text))
        or "书面批准" in answer_text
    )
    missing_facts = [
        fact
        for fact in ("release manager", "compliance lead", "written approval")
        if fact not in lowered and fact != "written approval"
    ]
    if not written_ok:
        missing_facts.append("written approval")
    if missing_facts:
        raise AssertionError(
            f"answer is missing required facts: {missing_facts}; answer={answer_text!r}"
        )

    citation = page.locator(".citation-button").first
    citation.wait_for(timeout=15_000)
    citation_label = citation.get_attribute("aria-label") or ""
    citation_class = citation.get_attribute("class") or ""
    page.screenshot(
        path=str(screenshot_dir / "final-answer.png"),
        full_page=True,
    )
    citation.click()
    page.locator(".source-preview").wait_for(timeout=15_000)
    preview_text = page.locator(".source-preview").inner_text()
    if "written approval" not in preview_text.casefold():
        raise AssertionError(
            "citation preview does not contain the target fact"
        )
    if "citation-current" not in citation_class:
        raise AssertionError(f"citation is not current: {citation_class}")

    page.locator(".source-preview").scroll_into_view_if_needed()
    page.screenshot(
        path=str(screenshot_dir / "citation-preview.png"),
        full_page=True,
    )
    return {
        "answer_text": answer_text[:2000],
        "answer_has_all_facts": True,
        "citation_label": citation_label,
        "citation_availability_current": True,
        "citation_preview_text": preview_text[:2000],
    }


def main() -> int:
    args = _parser().parse_args()
    frontend_root = args.frontend_root.resolve()
    if not (frontend_root / "index.html").is_file():
        print("live runner requires a production frontend build", file=sys.stderr)
        return 2
    fixture = (
        Path(__file__).resolve().parents[1]
        / "tests"
        / "fixtures"
        / FIXTURE_NAME
    )
    if not fixture.is_file():
        print(f"live fixture is missing: {fixture}", file=sys.stderr)
        return 2

    run_id = args.run_id or _run_id()
    status = "unknown"
    report: dict[str, Any] = {
        "run_id": run_id,
        "status": status,
        "profile": None,
        "ports": None,
        "queries": None,
        "mode_used": None,
        "channels": None,
        "citation": None,
        "artifacts": None,
        "errors": [],
    }
    browser = None
    services: IsolatedServices | None = None
    try:
        config = load_agent_config()
        profile = config.profile()
        config.api_key()
        report["profile"] = {
            "active_profile": config.active_profile,
            "model": profile.model,
            "base_url": profile.base_url,
        }

        services = IsolatedServices(
            run_id=run_id,
            namespace="agent-dual-query-fusion",
            backend_start_timeout_seconds=300,
            gateway_start_timeout_seconds=90,
            frontend_root=frontend_root,
            debug_sessions=True,
        ).start()
        artifact_root = (
            args.output_root.resolve()
            if args.output_root is not None
            else services.dirs["artifacts"]
        )
        artifact_root.mkdir(parents=True, exist_ok=True)
        report["ports"] = {
            "backend": services.backend_port,
            "gateway": services.gateway_port,
        }

        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 1000})
            page = context.new_page()
            console_errors: list[str] = []
            page_errors: list[str] = []
            http_errors: list[str] = []
            page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else None)
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.on("response", lambda response: http_errors.append(f"{response.status} {response.url}") if response.status >= 400 else None)

            dom = _dom_research(
                page,
                fixture,
                frontend_url=services.gateway_url + "/",
                research_timeout_seconds=args.research_timeout_seconds,
                screenshot_dir=artifact_root,
            )
            report["citation"] = {
                "label": dom["citation_label"],
                "availability": "current",
            }
            unexpected_http = [
                item
                for item in http_errors
                if not item.startswith("503 ") or not item.endswith("/api/v1/models")
            ]
            if console_errors or page_errors or unexpected_http:
                raise AssertionError(
                    "browser runtime errors: "
                    f"console={console_errors!r}, page={page_errors!r}, "
                    f"http={unexpected_http!r}"
                )
            context.close()

        audit = _audit_backend_search(services.session_db)
        audit_ok, audit_message = _check_audit(audit)
        report["queries"] = {
            "bm25_query": audit.get("request", {}).get("bm25_query"),
            "semantic_query": audit.get("request", {}).get("semantic_query"),
        }
        report["mode_used"] = audit.get("response", {}).get("mode_used")
        report["channels"] = audit.get("response", {}).get("channels")
        report["warning_codes"] = audit.get("response", {}).get("warning_codes")
        report["trace"] = audit
        if not audit_ok:
            status = "partial"
            report["status"] = status
            report["status_note"] = audit_message
        else:
            status = "passed"
            report["status"] = status
            report["status_note"] = (
                "DOM research and backend trace both passed the dual-query "
                "fixed-fusion contract."
            )
    except Exception as exc:
        status = "unknown"
        report["status"] = status
        report["status_note"] = f"live run failed: {exc}"
        report["errors"].append(
            {"type": type(exc).__name__, "message": str(exc)[:1000]}
        )
    finally:
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
        if services is not None:
            services.close()

    if "artifact_root" not in dir():
        artifact_root = (
            Path(__file__).resolve().parents[1]
            / ".local"
            / "artifacts"
            / "agent-dual-query-fusion"
            / run_id
        )
    artifact_root.mkdir(parents=True, exist_ok=True)
    report["artifacts"] = {
        "report": str(artifact_root / "report.json"),
        "final_answer": str(artifact_root / "final-answer.png"),
        "citation_preview": str(artifact_root / "citation-preview.png"),
    }
    (artifact_root / "report.json").write_text(
        json.dumps(_sanitized_report(report), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "status": status,
                "run_id": run_id,
                "report": report["artifacts"]["report"],
            },
            ensure_ascii=False,
        )
    )
    return 0 if status == "passed" else 2 if status == "partial" else 3


if __name__ == "__main__":
    raise SystemExit(main())

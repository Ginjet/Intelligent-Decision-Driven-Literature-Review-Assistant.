"""End-to-end Agent checks over PageIndex's public HTTP surface only."""

from __future__ import annotations

import ast
import copy
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pymupdf
from fastapi.testclient import TestClient

from examples.react_agent.config import RuntimeSettings
from examples.react_agent.contracts import FinalAnswer, QueryPlan, ToolCall
from examples.react_agent.model_client import OpenAIChatModelClient, ModelTurn
from examples.react_agent.orchestrator import AgentOrchestrator
from examples.react_agent.pageindex_client import PageIndexClient, TransportResponse
from examples.react_agent.tools import ToolExecutor
from examples.react_agent.trace import TraceRecorder
from index_tree.api.app import create_app
from index_tree.config import BackendSettings
from index_tree.infrastructure import document_parser as parser_module
from index_tree.runtime import Runtime


class TestClientJsonTransport:
    """Adapt FastAPI's TestClient to the Agent's JSON transport protocol."""

    __test__ = False

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.paths: list[str] = []
        self.requests: list[tuple[str, dict[str, object] | None]] = []
        self.responses: list[tuple[str, dict[str, object]]] = []

    def request(
        self,
        method: str,
        url: str,
        payload: dict[str, object] | None,
        timeout: float,
    ) -> TransportResponse:
        del timeout
        parsed = urlsplit(url)
        path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        self.paths.append(path)
        self.requests.append((path, copy.deepcopy(payload)))
        response = self.client.request(method, path, json=payload)
        decoded = response.json()
        assert isinstance(decoded, dict), response.text
        self.responses.append((path, decoded))
        return TransportResponse(status=response.status_code, payload=decoded)


class ScriptedModel:
    """Deterministic model that still uses the real replay adapter."""

    def __init__(self, plan: QueryPlan, turns: list[ModelTurn]) -> None:
        self.plan = plan
        self.turns = list(turns)
        self.questions: list[str] = []
        self.replay_snapshots: list[list[dict[str, object]]] = []

    def plan_question(self, question: str) -> QueryPlan:
        self.questions.append(question)
        return self.plan

    def repair_plan(self, _question: str, _error: str) -> QueryPlan:
        raise AssertionError("A valid scripted query plan must not need repair")

    def initial_replay(
        self,
        question: str,
        plan: QueryPlan,
        bootstrap,
    ) -> list[dict[str, object]]:
        return [
            {
                "role": "user",
                "content": [
                    {
                        "type": "input_text",
                        "text": json.dumps(
                            {
                                "question": question,
                                "plan": plan.model_dump(),
                                "bootstrap": bootstrap.payload,
                            },
                            ensure_ascii=False,
                            sort_keys=True,
                        ),
                    }
                ],
            }
        ]

    def decide(
        self,
        replay: list[dict[str, object]],
        _tools: list[dict[str, object]],
    ) -> ModelTurn:
        self.replay_snapshots.append(copy.deepcopy(replay))
        if not self.turns:
            raise AssertionError("No scripted model turn remains")
        return self.turns.pop(0)

    def repair_turn(self, *_args: object) -> ModelTurn:
        raise AssertionError("A valid scripted turn must not need repair")

    def repair_answer(self, *_args: object) -> ModelTurn:
        raise AssertionError("A valid scripted answer must not need repair")

    def forced_finalize(self, _replay: list[dict[str, object]]) -> ModelTurn:
        raise AssertionError("The scripted run must finish before its action limits")

    @staticmethod
    def append_model_output(
        replay: list[dict[str, object]],
        output_items: tuple[dict[str, object], ...],
    ) -> None:
        OpenAIChatModelClient.append_model_output(replay, output_items)

    @staticmethod
    def append_tool_result(
        replay: list[dict[str, object]],
        *,
        call_id: str,
        payload: dict[str, object],
        images: list[dict[str, object]],
    ) -> None:
        ScriptedModel.append_tool_results(
            replay,
            [{"call_id": call_id, "payload": payload, "images": images}],
        )

    @staticmethod
    def append_tool_results(
        replay: list[dict[str, object]],
        results: list[dict[str, object]],
    ) -> None:
        OpenAIChatModelClient.append_tool_results(replay, results)


class _OfflineToolExecutor(ToolExecutor):
    """Permit the documented BM25 fallback in an offline no-reranker runtime."""

    def search_documents(self, *args: object, **kwargs: object):
        kwargs["allow_degraded"] = True
        return super().search_documents(*args, **kwargs)


def _offline_settings() -> BackendSettings:
    return BackendSettings(
        model="test-model",
        embedding_provider="none",
        reranker_provider="none",
        reranker_required=False,
    )


def _runtime_settings() -> RuntimeSettings:
    return RuntimeSettings(
        max_agent_actions=6,
        max_no_progress_actions=3,
        candidate_batch_size=5,
    )


def _document_ref(mutation: dict[str, Any]) -> dict[str, object]:
    return {
        "doc_id": mutation["doc_id"],
        "document_revision": mutation["document_revision"],
    }


def _node_ref(
    document_ref: dict[str, object], node_id: str
) -> dict[str, object]:
    return {**document_ref, "node_id": node_id}


def _tool_turn(
    call_id: str,
    name: str,
    arguments: dict[str, object],
) -> ModelTurn:
    return _tool_turn_group(((call_id, name, arguments),))


def _tool_turn_group(
    calls: tuple[tuple[str, str, dict[str, object]], ...],
) -> ModelTurn:
    return ModelTurn(
        tool_calls=tuple(
            ToolCall(call_id=call_id, name=name, arguments=arguments)
            for call_id, name, arguments in calls
        ),
        final_answer=None,
        output_items=tuple(
            {
                "type": "function_call",
                "call_id": call_id,
                "name": name,
                "arguments": json.dumps(
                    arguments,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ),
            }
            for call_id, name, arguments in calls
        ),
        input_tokens=10,
        output_tokens=5,
    )


def _answer_turn(text: str, observation_id: str) -> ModelTurn:
    answer = FinalAnswer.model_validate(
        {
            "status": "answered",
            "answer_blocks": [
                {
                    "text": text,
                    "evidence_ids": [observation_id],
                    "claim_type": "direct",
                }
            ],
            "limitations": [],
            "covered_aspects": ["answer"],
            "missing_aspects": [],
            "unresolved_conflicts": [],
        }
    )
    return ModelTurn(
        tool_calls=(),
        final_answer=answer,
        output_items=(),
        input_tokens=10,
        output_tokens=5,
    )


def _agent(
    client: TestClient,
    tmp_path: Path,
    model: ScriptedModel,
    *,
    vision_enabled: bool,
) -> tuple[AgentOrchestrator, TestClientJsonTransport]:
    trace = TraceRecorder(
        output_dir=tmp_path / "traces",
        console_detail="summary",
        writer=lambda _line: None,
    )
    transport = TestClientJsonTransport(client)
    pageindex = PageIndexClient(
        "http://pageindex.test",
        30,
        transport,
        trace,
    )
    tools = _OfflineToolExecutor(
        pageindex,
        trace,
        candidate_batch_size=5,
        vision_enabled=vision_enabled,
    )
    return AgentOrchestrator(model, tools, trace, _runtime_settings()), transport


def _assert_agent_imports_stay_http_only() -> None:
    package_root = Path(__file__).parents[2] / "examples" / "react_agent"
    forbidden = (
        "index_tree.services",
        "index_tree.runtime",
        "index_tree.infrastructure",
    )
    for source in package_root.glob("*.py"):
        tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
        imports: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.append(node.module)
        assert not any(
            imported == prefix or imported.startswith(f"{prefix}.")
            for imported in imports
            for prefix in forbidden
        ), f"{source.name} crosses the Agent/backend boundary"


def _valid_pdf_bytes() -> bytes:
    document = pymupdf.open()
    try:
        page = document.new_page(width=240, height=180)
        page.insert_text((24, 42), "Quarterly report evidence")
        return document.tobytes()
    finally:
        document.close()


def test_markdown_agent_reads_lines_and_returns_registered_citation(
    tmp_path: Path, monkeypatch
) -> None:
    async def deterministic_markdown_tree(**kwargs: object) -> dict[str, object]:
        source = Path(str(kwargs["md_path"])).read_text(encoding="utf-8")
        return {
            "doc_name": "Operations Guide",
            "doc_description": "Deterministic Agent fixture.",
            "line_count": len(source.splitlines()),
            "structure": [
                {
                    "node_id": "md_root",
                    "title": "Operations Guide",
                    "summary": "Deployment and recovery procedures.",
                    "line_num": 1,
                    "text": source,
                    "nodes": [
                        {
                            "node_id": "md_recovery",
                            "title": "Recovery",
                            "summary": "Rollback procedure.",
                            "line_num": 3,
                            "nodes": [
                                {
                                    "node_id": "md_rollback",
                                    "title": "Rollback step",
                                    "summary": "Safe release rollback step.",
                                    "line_num": 4,
                                    "text": "Rollback the release safely.",
                                }
                            ],
                        }
                    ],
                }
            ],
        }

    monkeypatch.setattr(
        parser_module.markdown_tree,
        "md_to_tree",
        deterministic_markdown_tree,
    )
    # Keep the Lucene staging path short on Windows, matching the backend E2E.
    runtime = Runtime(tmp_path.parent / "md-agent", settings=_offline_settings())
    try:
        with TestClient(create_app(runtime)) as http:
            upload = http.post(
                "/documents",
                files={
                    "file": (
                        "operations.md",
                        b"# Operations Guide\n"
                        b"Deploy the service carefully.\n"
                        b"## Recovery\n"
                        b"Rollback the release safely.\n",
                        "text/markdown",
                    )
                },
                data={"mode": "auto"},
            )
            assert upload.status_code == 201, upload.text
            document_ref = _document_ref(upload.json())
            rollback_ref = _node_ref(document_ref, "md_rollback")
            model = ScriptedModel(
                QueryPlan(
                    standalone_query="rollback release",
                    required_aspects=["answer"],
                    preserved_terms=["rollback"],
                ),
                [
                    _tool_turn_group(
                        (
                            (
                                "call_read_md_a",
                                "read_node_text",
                                {
                                    "node_refs": [rollback_ref],
                                    "decision_summary": "read direct rollback evidence",
                                },
                            ),
                            (
                                "call_read_md_b",
                                "read_node_text",
                                {
                                    "node_refs": [rollback_ref],
                                    "decision_summary": "confirm direct rollback evidence",
                                },
                            ),
                        )
                    ),
                        _answer_turn("Rollback the release safely.", "obs_001"),
                ],
            )
            orchestrator, transport = _agent(
                http,
                tmp_path,
                model,
                vision_enabled=False,
            )

            result = orchestrator.run_question("How should the release be rolled back?")

        citation = result.state.citations.require_evidence("obs_001")[0]
        assert result.answer.status == "answered"
        assert citation.source_kind == "markdown_lines"
        assert (citation.start_line, citation.end_line) == (4, 4)
        assert "/agent/evidence/refs" in transport.paths
        assert "/agent/evidence/lines" in transport.paths
        search_request = next(
            payload for path, payload in transport.requests if path == "/agent/search"
        )
        assert search_request is not None
        assert search_request["allow_degraded"] is True
        assert model.questions == ["How should the release be rolled back?"]
        assert model.turns == []
        _assert_agent_imports_stay_http_only()
    finally:
        runtime.close()


def test_pdf_agent_replays_rendered_page_without_base64_in_trace(
    tmp_path: Path, monkeypatch
) -> None:
    pdf_bytes = _valid_pdf_bytes()

    def deterministic_pdf_tree(
        source_path: str | Path, **_kwargs: object
    ) -> dict[str, object]:
        with pymupdf.open(source_path) as document:
            assert len(document) == 1
            text = document[0].get_text().strip()
        return {
            "doc_name": "quarterly.pdf",
            "doc_description": "Deterministic visual Agent fixture.",
            "structure": [
                {
                    "node_id": "pdf_root",
                    "title": "Quarterly report",
                    "summary": "Evidence on the first physical page.",
                    "start_index": 1,
                    "end_index": 1,
                    "nodes": [
                        {
                            "node_id": "pdf_detail",
                            "title": "Result detail",
                            "summary": "Detailed first-page evidence.",
                            "start_index": 1,
                            "end_index": 1,
                        }
                    ],
                }
            ],
            "pages": [{"page": 1, "content": text}],
            "parser_info": {"parser": "deterministic-test-boundary"},
            "visual_index": [],
            "parsed_blocks": [
                {
                    "page": 1,
                    "block_id": "p0001-b0001",
                    "content_type": "text",
                    "text": text,
                    "bbox": [20.0, 20.0, 220.0, 60.0],
                }
            ],
            "parsed_assets": [],
        }

    monkeypatch.setattr(
        parser_module.pdf_tree,
        "page_index",
        deterministic_pdf_tree,
    )
    runtime = Runtime(tmp_path.parent / "pdf-agent", settings=_offline_settings())
    try:
        with TestClient(create_app(runtime)) as http:
            upload = http.post(
                "/documents",
                files={"file": ("quarterly.pdf", pdf_bytes, "application/pdf")},
                data={"mode": "auto"},
            )
            assert upload.status_code == 201, upload.text
            document_ref = _document_ref(upload.json())
            detail_ref = _node_ref(document_ref, "pdf_detail")
            page_ref = {**document_ref, "physical_page": 1}
            model = ScriptedModel(
                QueryPlan(
                    standalone_query="Quarterly report evidence",
                    required_aspects=["answer"],
                    visual_intent=True,
                ),
                [
                    _tool_turn(
                        "call_read_pdf",
                        "read_node_text",
                        {
                            "node_refs": [detail_ref],
                            "decision_summary": "read the parsed first page",
                        },
                    ),
                    _tool_turn(
                        "call_view_pdf",
                        "view_pages",
                        {
                            "page_refs": [page_ref],
                            "decision_summary": "inspect the rendered first page",
                        },
                    ),
                    _answer_turn("The page reports quarterly evidence.", "obs_002"),
                ],
            )
            orchestrator, transport = _agent(
                http,
                tmp_path,
                model,
                vision_enabled=True,
            )

            result = orchestrator.run_question("What does the quarterly page report?")

        expected_paths = {
            "/agent/evidence/refs",
            "/agent/evidence/pages",
            "/agent/evidence/rendered-pages",
        }
        assert expected_paths.issubset(set(transport.paths))
        assert any(
            "Quarterly report evidence" in str(record.get("text", ""))
            for record in result.state.observations.as_list()
        )
        assert any(
            item.get("type") == "input_image"
            for replay in model.replay_snapshots
            for entry in replay
            for item in (
                entry.get("content", [])
                if isinstance(entry.get("content"), list)
                else []
            )
            if isinstance(item, dict)
        )
        citation = result.state.citations.require_evidence("obs_002")[0]
        assert citation.source_kind == "rendered_page"
        assert citation.physical_page == 1

        rendered_payload = next(
            payload
            for path, payload in transport.responses
            if path == "/agent/evidence/rendered-pages"
        )
        image_base64 = rendered_payload["results"][0]["value"]["data_base64"]
        trace_text = result.trace_path.read_text(encoding="utf-8")
        assert image_base64 not in trace_text
        assert "data_base64" not in trace_text
    finally:
        runtime.close()


def test_pdf_node_descriptor_returns_visual_items_without_contract_error(
    tmp_path: Path, monkeypatch
) -> None:
    asset_id = "asset-" + "a" * 64

    def deterministic_pdf_tree(
        source_path: str | Path, **_kwargs: object
    ) -> dict[str, object]:
        del source_path
        return {
            "doc_name": "visual-fixture.pdf",
            "doc_description": "Deterministic visual descriptor fixture.",
            "structure": [
                {
                    "node_id": "visual_root",
                    "title": "Framework figure",
                    "summary": "Overall method architecture.",
                    "start_index": 1,
                    "end_index": 1,
                    "visual_refs": [{"visual_id": "v0001"}],
                }
            ],
            "pages": [{"page": 1, "content": "Framework figure"}],
            "parser_info": {"parser": "deterministic-test-boundary"},
            "visual_index": [
                {
                    "visual_id": "v0001",
                    "type": "image",
                    "page": 1,
                    "caption": "Overall method architecture.",
                    "asset_id": asset_id,
                }
            ],
            "parsed_blocks": [],
            "parsed_assets": [],
        }

    monkeypatch.setattr(parser_module.pdf_tree, "page_index", deterministic_pdf_tree)
    runtime = Runtime(tmp_path.parent / "visual-descriptor", settings=_offline_settings())
    try:
        with TestClient(create_app(runtime)) as http:
            upload = http.post(
                "/documents",
                files={"file": ("visual-fixture.pdf", _valid_pdf_bytes(), "application/pdf")},
                data={"mode": "auto"},
            )
            assert upload.status_code == 201, upload.text
            document_ref = _document_ref(upload.json())
            response = http.post(
                "/agent/nodes/descriptors",
                json={"node_refs": [_node_ref(document_ref, "visual_root")]},
            )

        assert response.status_code == 200, response.text
        value = response.json()["results"][0]["value"]
        assert value["visual_items"] == [
            {
                "visual_id": "v0001",
                "type": "image",
                "page": 1,
                "caption": "Overall method architecture.",
                "asset_id": asset_id,
            }
        ]
    finally:
        runtime.close()

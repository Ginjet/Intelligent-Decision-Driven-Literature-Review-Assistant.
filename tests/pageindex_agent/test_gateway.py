from __future__ import annotations

import time
from threading import Event

from fastapi.testclient import TestClient

from conftest import REVISION, FakeManagement, FakeResearch, make_repository, make_runtime
from pageindex_agent.application import AgentApplicationService
from pageindex_agent.config import AgentConfig, ModelProfile
from pageindex_agent.domain import AnswerBlockRecord, CitationSnapshot, DocumentSummary, TurnResult
from pageindex_agent.gateway.app import create_app
from pageindex_agent.ports import ProgressEvent


class GatewayRunner:
    def run(self, _request, progress=None):
        if progress:
            progress(ProgressEvent(kind="phase", message="scripted phase"))
            progress(
                ProgressEvent(
                    kind="action",
                    message="正在查找：scripted objective",
                    tool_name="search",
                    objective="scripted objective",
                )
            )
            progress(
                ProgressEvent(
                    kind="evidence",
                    message="已获得 1 条可引用证据",
                    tool_name="read_text",
                    objective="scripted evidence",
                    locator={"documents": ["notes.md"], "lineRanges": [{"start": 2, "end": 4}]},
                    observation_count=1,
                )
            )
        return TurnResult(outcome="answered", assistant_content="Scripted answer")


class PausableRunner:
    def __init__(self):
        self.started = Event()
        self.release = Event()
        self.calls = 0

    def run(self, _request, progress=None):
        self.calls += 1
        if self.calls == 1:
            self.started.set()
            assert self.release.wait(5)
        if progress:
            progress(ProgressEvent(kind="phase", message="scripted phase"))
        return TurnResult(outcome="answered", assistant_content="Resumed answer")


class RetryRunner:
    def __init__(self):
        self.calls = 0

    def run(self, _request, progress=None):
        self.calls += 1
        if self.calls == 1:
            error = RuntimeError("provider is temporarily unavailable")
            error.code = "provider_unavailable"
            error.retryable = True
            raise error
        if progress:
            progress(ProgressEvent(kind="phase", message="retry phase"))
        return TurnResult(outcome="answered", assistant_content="Retry answer")


class InvalidTerminalRunner:
    def run(self, _request, progress=None):
        error = RuntimeError("The model returned an invalid terminal research submission.")
        error.code = "invalid_terminal_submission"
        error.retryable = False
        raise error


class ProvenanceRunner:
    def run(self, _request, progress=None):
        return TurnResult(
            outcome="answered",
            assistant_content="The deadline is 30 June. [cite_001]",
            citations=[
                CitationSnapshot(
                    citation_id="cite_001",
                    doc_id="doc_1",
                    document_revision=REVISION,
                    document_name="notes.md",
                    source_kind="markdown_lines",
                    start_line=2,
                    end_line=4,
                    provenance="history_turn",
                    source_turn_id="turn_prior",
                    source_citation_id="cite_001",
                )
            ],
            answer_blocks=[
                AnswerBlockRecord(
                    text="The deadline is 30 June.",
                    source="history_evidence",
                    citation_ids=["cite_001"],
                )
            ],
        )


def _client(tmp_path, runner=None, management=None):
    repository = make_repository(tmp_path)
    service = AgentApplicationService(
        repository,
        management or FakeManagement(),
        runner or GatewayRunner(),
        make_runtime(),
    )
    service.research_view = FakeResearch()
    return TestClient(create_app(application=service)), repository


def _wait_for_status(client, turn_id, expected):
    last = None
    for _ in range(100):
        last = client.get(f"/api/v1/turns/{turn_id}").json()
        if last.get("status") == expected:
            return last
        time.sleep(0.02)
    raise AssertionError(f"turn did not reach {expected!r}: {last}")


def _model_config(tmp_path) -> AgentConfig:
    return AgentConfig(
        active_profile="gpt-responses",
        storage={"sqlite_path": tmp_path / "model-selection.db"},
        profiles={
            "gpt-responses": ModelProfile(
                provider="openai",
                model="gpt-5.6-luna",
                credential_env="TEST_OPENAI_API_KEY",
                vision=True,
            ),
            "deepseek-v4-flash": ModelProfile(
                provider="deepseek",
                model="deepseek-v4-flash",
                base_url="https://api.deepseek.com",
                credential_env="TEST_DEEPSEEK_API_KEY",
                vision=False,
            ),
        },
    )


def test_model_selection_is_deferred_until_the_next_turn(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_OPENAI_API_KEY", "test-openai-key")
    monkeypatch.setenv("TEST_DEEPSEEK_API_KEY", "test-deepseek-key")
    repository = make_repository(tmp_path)
    management = FakeManagement()
    current_runner = PausableRunner()
    current_service = AgentApplicationService(
        repository,
        management,
        current_runner,
        make_runtime(),
        model_profile=_model_config(tmp_path).profile("gpt-responses"),
    )
    current_service.research_view = FakeResearch()
    config = _model_config(tmp_path)
    replacement = AgentApplicationService(
        repository,
        management,
        GatewayRunner(),
        make_runtime(),
        model_profile=config.profile("deepseek-v4-flash"),
    )
    replacement.research_view = current_service.research_view
    activated: list[str] = []

    def build_replacement(next_config):
        activated.append(next_config.active_profile)
        replacement.model_profile = next_config.profile()
        return replacement

    monkeypatch.setattr("pageindex_agent.bootstrap.build_application", build_replacement)
    app = create_app(application=current_service, config=config)
    client = TestClient(app)
    with client:
        catalog = client.get("/api/v1/models").json()["data"]
        assert catalog["activeProfileId"] == "gpt-responses"
        assert catalog["pendingProfileId"] is None
        assert {
            item["model"]: item["capabilities"]["vision"]
            for item in catalog["items"]
        } == {"gpt-5.6-luna": True, "deepseek-v4-flash": False}

        conversation_id = client.post(
            "/api/v1/conversations", json={"title": "Model switch"}
        ).json()["conversationId"]
        client.put(
            f"/api/v1/conversations/{conversation_id}/scope",
            json={"docIds": ["doc_1"]},
        )
        first = client.post(
            f"/api/v1/conversations/{conversation_id}/turns",
            json={"question": "Use the current model", "commandId": "model_switch_first_001"},
        ).json()
        assert current_runner.started.wait(2)

        scheduled = client.put(
            "/api/v1/models/selection",
            json={"profileId": "deepseek-v4-flash"},
        ).json()
        assert scheduled["status"] == "scheduled"
        assert scheduled["data"]["activeProfileId"] == "gpt-responses"
        assert scheduled["data"]["pendingProfileId"] == "deepseek-v4-flash"
        assert scheduled["data"]["activeTurnId"] == first["turnId"]
        assert app.state.application is current_service
        assert activated == []

        current_runner.release.set()
        _wait_for_status(client, first["turnId"], "completed")
        second = client.post(
            f"/api/v1/conversations/{conversation_id}/turns",
            json={"question": "Use DeepSeek now", "commandId": "model_switch_second_001"},
        ).json()
        _wait_for_status(client, second["turnId"], "completed")

        assert activated == ["deepseek-v4-flash"]
        assert app.state.application is replacement
        assert app.state.config.active_profile == "deepseek-v4-flash"
        assert app.state.pending_profile_id is None
        assert client.get("/api/v1/models").json()["data"]["activeProfileId"] == "deepseek-v4-flash"


def test_gateway_bootstrap_scope_and_idempotent_submit(tmp_path):
    client, repository = _client(tmp_path)
    with client:
        created = client.post("/api/v1/conversations", json={"title": "Gateway test"}).json()
        conversation_id = created["conversationId"]
        assert client.get("/api/v1/bootstrap").json()["status"] == "ready"
        assert client.put(
            f"/api/v1/conversations/{conversation_id}/scope",
            json={"docIds": ["doc_1"]},
        ).json()["data"]["docIds"] == ["doc_1"]

        first = client.post(
            f"/api/v1/conversations/{conversation_id}/turns",
            json={"question": "What is the deadline?", "commandId": "submit_gateway_test_001"},
        ).json()
        duplicate = client.post(
            f"/api/v1/conversations/{conversation_id}/turns",
            json={"question": "A different payload", "commandId": "submit_gateway_test_001"},
        ).json()
        assert duplicate["turnId"] == first["turnId"]

        for _ in range(50):
            turn = client.get(f"/api/v1/turns/{first['turnId']}").json()
            if turn["status"] == "completed":
                break
            time.sleep(0.02)
        assert turn["status"] == "completed"
        events = client.get(
            f"/api/v1/turns/{first['turnId']}/attempts/{first['attemptId']}/events"
        ).text
        assert "event: answer" in events
        assert "event: complete" in events
        assert '"objective": "scripted objective"' in events
        assert '"lineRanges": [{"start": 2, "end": 4}]' in events
    repository.close()


def test_gateway_pdf_citation_embeds_original_revision_bound_source(tmp_path):
    management = FakeManagement()
    management.documents = [
        DocumentSummary(
            doc_id="doc_1",
            document_revision=REVISION,
            document_type="pdf",
            doc_name="paper.pdf",
            page_count=12,
        ),
        DocumentSummary(
            doc_id="doc_2",
            document_revision="sha256:" + "b" * 64,
            document_type="pdf",
            doc_name="second-paper.pdf",
            page_count=4,
        ),
    ]
    repository = make_repository(tmp_path)
    service = AgentApplicationService(
        repository,
        management,
        GatewayRunner(),
        make_runtime(),
    )

    class PdfResearch(FakeResearch):
        def document_source(self, ref):
            self.calls.append("document_source")
            sources = {
                ("doc_1", REVISION): b"%PDF-1.7\noriginal source",
                ("doc_2", "sha256:" + "b" * 64): b"%PDF-1.7\nsecond source",
            }
            return sources[ref["doc_id"], ref["document_revision"]]

    service.research_view = PdfResearch()
    conversation = repository.create_conversation("PDF citation")
    turn = repository.begin_turn(conversation.conversation_id, "Inspect page 8", ["doc_1"])
    repository.complete_turn(
        turn.turn_id,
        TurnResult(
            outcome="answered",
            assistant_content="See [cite_001]",
            citations=[
                CitationSnapshot(
                    citation_id="cite_001",
                    doc_id="doc_1",
                    document_revision=REVISION,
                    document_name="paper.pdf",
                    source_kind="pdf_page",
                    physical_page=8,
                )
            ],
        ),
    )

    client = TestClient(create_app(application=service), raise_server_exceptions=False)
    with client:
        preview = client.get("/api/v1/citations/cite_001/preview")
        assert preview.status_code == 200, preview.text
        source = preview.json()["data"]["source"]
        assert source == {
            "kind": "pdf",
            "mediaType": "application/pdf",
            "url": "/api/v1/documents/doc_1/source?documentRevision=sha256%3A" + "a" * 64,
            "page": 8,
        }

        pdf = client.get(source["url"])
        assert pdf.status_code == 200, pdf.text
        assert pdf.headers["content-type"].startswith("application/pdf")
        assert pdf.content == b"%PDF-1.7\noriginal source"
        second = client.get(
            "/api/v1/documents/doc_2/source",
            params={"documentRevision": "sha256:" + "b" * 64},
        )
        assert second.status_code == 200, second.text
        assert second.content == b"%PDF-1.7\nsecond source"
        assert service.research_view.calls == ["document_source", "document_source"]

        stale = client.get(
            "/api/v1/documents/doc_1/source",
            params={"documentRevision": "sha256:" + "0" * 64},
        )
        assert stale.status_code == 409, stale.text
        assert stale.json()["error"]["code"] == "stale_revision"
    repository.close()


def _two_document_management():
    management = FakeManagement()
    management.documents.append(
        DocumentSummary(
            doc_id="doc_2",
            document_revision=REVISION,
            document_type="md",
            doc_name="second.md",
            line_count=8,
        )
    )
    return management


def test_gateway_batch_delete_documents_deduplicates_and_cleans_scopes(tmp_path):
    management = _two_document_management()
    client, repository = _client(tmp_path, management=management)
    with client:
        conversation_id = client.post("/api/v1/conversations", json={"title": "Batch documents"}).json()["conversationId"]
        client.put(
            f"/api/v1/conversations/{conversation_id}/scope",
            json={"docIds": ["doc_1", "doc_2"]},
        )

        deleted = client.post(
            "/api/v1/documents/batch-delete",
            json={"documentIds": ["doc_1", "doc_1", "doc_2"]},
        )

        assert deleted.status_code == 200
        assert deleted.json()["data"] == {
            "deletedCount": 2,
            "documentIds": ["doc_1", "doc_2"],
        }
        assert management.deleted == ["doc_1", "doc_2"]
        assert repository.get_conversation(conversation_id).scope_doc_ids == []
        assert client.get("/api/v1/documents").json()["data"]["items"] == []

        empty = client.post("/api/v1/documents/batch-delete", json={"documentIds": []})
        assert empty.status_code == 200
        assert empty.json()["data"] == {"deletedCount": 0, "documentIds": []}
    repository.close()


def test_gateway_batch_delete_documents_validates_all_ids_before_mutating(tmp_path):
    management = _two_document_management()
    client, repository = _client(tmp_path, management=management)
    with client:
        conversation_id = client.post("/api/v1/conversations", json={"title": "Atomic batch"}).json()["conversationId"]
        client.put(
            f"/api/v1/conversations/{conversation_id}/scope",
            json={"docIds": ["doc_1", "doc_2"]},
        )

        missing = client.post(
            "/api/v1/documents/batch-delete",
            json={"documentIds": ["doc_1", "missing"]},
        )

        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "unknown_document"
        assert missing.json()["error"]["details"] == {"documentIds": ["missing"]}
        assert management.deleted == []
        assert repository.get_conversation(conversation_id).scope_doc_ids == ["doc_1", "doc_2"]
    repository.close()


def test_gateway_batch_delete_documents_rejects_frozen_scope(tmp_path):
    management = _two_document_management()
    runner = PausableRunner()
    client, repository = _client(tmp_path, runner, management=management)
    with client:
        conversation_id = client.post("/api/v1/conversations", json={"title": "Frozen batch"}).json()["conversationId"]
        client.put(
            f"/api/v1/conversations/{conversation_id}/scope",
            json={"docIds": ["doc_1"]},
        )
        started = client.post(
            f"/api/v1/conversations/{conversation_id}/turns",
            json={"question": "Keep this scope", "commandId": "submit_batch_conflict_001"},
        ).json()
        assert runner.started.wait(1)

        conflict = client.post(
            "/api/v1/documents/batch-delete",
            json={"documentIds": ["doc_1", "doc_2"]},
        )

        assert conflict.status_code == 409
        assert conflict.json()["error"]["code"] == "active_turn_conflict"
        assert management.deleted == []
        runner.release.set()
        _wait_for_status(client, started["turnId"], "completed")
    repository.close()


def test_gateway_pause_returns_immediately_and_resume_creates_successor_attempt(tmp_path):
    runner = PausableRunner()
    client, repository = _client(tmp_path, runner)
    with client:
        created = client.post("/api/v1/conversations", json={"title": "Lifecycle test"}).json()
        conversation_id = created["conversationId"]
        client.put(f"/api/v1/conversations/{conversation_id}/scope", json={"docIds": ["doc_1"]})

        started = client.post(
            f"/api/v1/conversations/{conversation_id}/turns",
            json={"question": "Pause this turn", "commandId": "submit_pause_test_001"},
        ).json()
        assert runner.started.wait(1)
        turn_id = started["turnId"]
        attempt_id = started["attemptId"]

        paused_request = client.post(
            f"/api/v1/turns/{turn_id}/attempts/{attempt_id}/pause",
            json={"commandId": "pause_lifecycle_test_001"},
        ).json()
        assert paused_request["status"] == "paused"
        assert paused_request["attemptId"] == attempt_id
        assert client.get(f"/api/v1/turns/{turn_id}").json()["status"] == "paused"
        runner.release.set()
        _wait_for_status(client, turn_id, "paused")

        before_resume = client.get(f"/api/v1/turns/{turn_id}/attempts/{attempt_id}/events").text
        assert "event: paused" in before_resume
        paused_frames = [frame for frame in before_resume.split("\n\n") if "event: paused" in frame]
        paused_event_id = next(line[4:] for line in paused_frames[-1].splitlines() if line.startswith("id: "))

        resumed = client.post(
            f"/api/v1/turns/{turn_id}/attempts/{attempt_id}/resume",
            json={"commandId": "resume_lifecycle_test_001"},
        ).json()
        assert resumed["turnId"] == turn_id
        assert resumed["attemptId"] != attempt_id
        assert resumed["data"]["attemptNumber"] == 2
        _wait_for_status(client, turn_id, "completed")

        old_attempt_after_resume = client.get(
            f"/api/v1/turns/{turn_id}/attempts/{attempt_id}/events",
            headers={"Last-Event-ID": paused_event_id},
        ).text
        assert "event: complete" not in old_attempt_after_resume
        new_attempt_events = client.get(
            f"/api/v1/turns/{turn_id}/attempts/{resumed['attemptId']}/events"
        ).text
        assert "event: complete" in new_attempt_events
        sse_ids = {line[4:] for line in new_attempt_events.splitlines() if line.startswith("id: ")}
        trace_ids = {
            item["id"]
            for item in client.get(f"/api/v1/turns/{turn_id}/trace").json()["data"]["items"]
            if item["attemptId"] == resumed["attemptId"]
        }
        assert sse_ids <= trace_ids
        execution = client.get(f"/api/v1/turns/{turn_id}").json()["data"]["execution"]
        assert execution["attemptId"] == resumed["attemptId"]
        assert execution["attemptNumber"] == 2
        assert execution["publicStatus"] == "completed"
        assert runner.calls == 2
    repository.close()


def test_gateway_error_recovery_creates_successor_attempt_in_same_turn(tmp_path):
    client, repository = _client(tmp_path, RetryRunner())
    with client:
        conversation_id = client.post("/api/v1/conversations", json={"title": "Retry test"}).json()["conversationId"]
        client.put(f"/api/v1/conversations/{conversation_id}/scope", json={"docIds": ["doc_1"]})
        first = client.post(
            f"/api/v1/conversations/{conversation_id}/turns",
            json={"question": "Retry this turn", "commandId": "submit_retry_test_001"},
        ).json()
        failed = _wait_for_status(client, first["turnId"], "failed")
        assert failed["data"]["failure"]["retryable"] is True

        assert failed["data"]["execution"]["publicStatus"] == "recoverable_error"

        recovered = client.post(
            f"/api/v1/turns/{first['turnId']}/attempts/{first['attemptId']}/retry",
            json={"commandId": "recover_lifecycle_test_001"},
        ).json()
        assert recovered["turnId"] == first["turnId"]
        assert recovered["attemptId"] != first["attemptId"]
        completed = _wait_for_status(client, recovered["turnId"], "completed")
        assert completed["data"]["execution"]["attemptNumber"] == 2
    repository.close()


def test_gateway_invalid_terminal_failure_is_not_checkpoint_recoverable(tmp_path):
    client, repository = _client(tmp_path, InvalidTerminalRunner())
    with client:
        conversation_id = client.post("/api/v1/conversations", json={"title": "Terminal failure"}).json()["conversationId"]
        client.put(f"/api/v1/conversations/{conversation_id}/scope", json={"docIds": ["doc_1"]})
        started = client.post(
            f"/api/v1/conversations/{conversation_id}/turns",
            json={"question": "Submit an invalid terminal answer", "commandId": "submit_invalid_terminal_001"},
        ).json()

        failed = _wait_for_status(client, started["turnId"], "failed")
        assert failed["data"]["failure"] == {
            "failureCode": "invalid_terminal_submission",
            "retryable": False,
            "publicMessage": "The model returned an invalid terminal research submission.",
            "terminalAttempts": [],
        }
        execution = failed["data"]["execution"]
        assert execution["publicStatus"] == "unrecoverable_error"
        assert execution["primaryAction"] is None

        resumed = client.post(
            f"/api/v1/turns/{started['turnId']}/attempts/{started['attemptId']}/resume",
            json={"commandId": "resume_invalid_terminal_001"},
        )
        assert resumed.status_code == 409
        assert resumed.json()["error"]["code"] == "state_conflict"
    repository.close()


def test_gateway_persists_and_exposes_history_evidence_provenance(tmp_path):
    client, repository = _client(tmp_path, ProvenanceRunner())
    with client:
        conversation_id = client.post("/api/v1/conversations", json={"title": "Citation provenance"}).json()["conversationId"]
        client.put(f"/api/v1/conversations/{conversation_id}/scope", json={"docIds": ["doc_1"]})
        started = client.post(
            f"/api/v1/conversations/{conversation_id}/turns",
            json={"question": "Repeat the documented deadline", "commandId": "submit_history_provenance_001"},
        ).json()
        turn = _wait_for_status(client, started["turnId"], "completed")

        assistant = next(item for item in turn["data"]["messages"] if item["role"] == "assistant")
        assert assistant["answerBlocks"] == [
            {
                "text": "The deadline is 30 June.",
                "source": "history_evidence",
                "citationIds": ["cite_001"],
            }
        ]
        assert assistant["citations"] == [
            {
                "citationId": "cite_001",
                "docId": "doc_1",
                "documentRevision": REVISION,
                "documentName": "notes.md",
                "sourceKind": "markdown_lines",
                "nodeId": None,
                "physicalPage": None,
                "startLine": 2,
                "endLine": 4,
                "assetId": None,
                "availability": "current",
                "provenance": "history_turn",
                "sourceTurnId": "turn_prior",
                "sourceCitationId": "cite_001",
            }
        ]
    repository.close()


def test_gateway_rewrite_hides_replaced_turn_from_public_history(tmp_path):
    client, repository = _client(tmp_path)
    with client:
        conversation_id = client.post("/api/v1/conversations", json={"title": "Rewrite test"}).json()["conversationId"]
        client.put(f"/api/v1/conversations/{conversation_id}/scope", json={"docIds": ["doc_1"]})
        first = client.post(
            f"/api/v1/conversations/{conversation_id}/turns",
            json={"question": "Original wording", "commandId": "submit_rewrite_test_001"},
        ).json()
        _wait_for_status(client, first["turnId"], "completed")

        rewritten = client.post(
            f"/api/v1/turns/{first['turnId']}/rewrite",
            json={"question": "More precise wording", "commandId": "rewrite_lifecycle_test_001"},
        ).json()
        _wait_for_status(client, rewritten["turnId"], "completed")

        history = client.get(f"/api/v1/conversations/{conversation_id}/turns").json()
        visible_ids = [item["turnId"] for item in history["data"]["items"]]
        assert first["turnId"] not in visible_ids
        assert rewritten["turnId"] in visible_ids
        replacement = client.get(f"/api/v1/turns/{rewritten['turnId']}").json()
        assert replacement["data"]["retryOfTurnId"] == first["turnId"]
    repository.close()


def test_gateway_rewrite_can_replace_a_stopped_turn(tmp_path):
    runner = PausableRunner()
    client, repository = _client(tmp_path, runner)
    with client:
        conversation_id = client.post("/api/v1/conversations", json={"title": "Stopped rewrite"}).json()["conversationId"]
        client.put(f"/api/v1/conversations/{conversation_id}/scope", json={"docIds": ["doc_1"]})
        first = client.post(
            f"/api/v1/conversations/{conversation_id}/turns",
            json={"question": "Original question", "commandId": "submit_stopped_rewrite_001"},
        ).json()
        assert runner.started.wait(1)

        stopped = client.post(
            f"/api/v1/turns/{first['turnId']}/attempts/{first['attemptId']}/pause",
            json={"commandId": "stop_stopped_rewrite_001"},
        )
        assert stopped.status_code == 200, stopped.text

        rewritten = client.post(
            f"/api/v1/turns/{first['turnId']}/rewrite",
            json={"question": "Rewritten question", "commandId": "rewrite_stopped_rewrite_001"},
        )
        assert rewritten.status_code == 200, rewritten.text
        assert rewritten.json()["turnId"] != first["turnId"]
        _wait_for_status(client, rewritten.json()["turnId"], "completed")
        runner.release.set()
    repository.close()


def test_gateway_stopped_turn_does_not_block_conversation_delete(tmp_path):
    runner = PausableRunner()
    client, repository = _client(tmp_path, runner)
    with client:
        conversation_id = client.post("/api/v1/conversations", json={"title": "Stopped delete"}).json()["conversationId"]
        client.put(f"/api/v1/conversations/{conversation_id}/scope", json={"docIds": ["doc_1"]})
        started = client.post(
            f"/api/v1/conversations/{conversation_id}/turns",
            json={"question": "Stop before deleting", "commandId": "submit_stopped_delete_001"},
        ).json()
        assert runner.started.wait(1)

        stopped = client.post(
            f"/api/v1/turns/{started['turnId']}/attempts/{started['attemptId']}/pause",
            json={"commandId": "stop_stopped_delete_001"},
        )
        assert stopped.status_code == 200, stopped.text

        deleted = client.delete(f"/api/v1/conversations/{conversation_id}")
        assert deleted.status_code == 200, deleted.text
        runner.release.set()
    repository.close()

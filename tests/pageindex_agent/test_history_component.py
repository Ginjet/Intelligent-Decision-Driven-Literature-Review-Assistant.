from pageindex_agent.domain import (
    CitationSnapshot,
    Message,
    ProgressRecord,
    PublicFailure,
    TurnRecord,
)
from pageindex_agent.ui.history_component import build_payload


def test_history_component_payload_contains_complete_turn_snapshot() -> None:
    revision = "sha256:" + "0" * 64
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
        )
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
            turn_id="turn_1",
            role="assistant",
            content="Answer",
            citations=[
                CitationSnapshot(
                    citation_id="cite_001",
                    doc_id="doc_1",
                    document_revision=revision,
                    document_name="report.pdf",
                    source_kind="pdf_page",
                    physical_page=2,
                    availability="current",
                )
            ],
            created_at="2026-08-03T00:00:01+00:00",
        ),
    ]
    payload = build_payload("conv_1", turns, messages)

    assert payload["conversationId"] == "conv_1"
    assert payload["turns"] == [
        {
            "turnId": "turn_1",
            "conversationId": "conv_1",
            "turnNumber": 1,
            "retryOfTurnId": None,
            "status": "failed",
            "outcome": None,
            "failure": {
                "failureCode": "provider_unavailable",
                "retryable": True,
                "publicMessage": "The model provider is unavailable. The turn can be retried.",
            },
            "progressEvents": [{"kind": "phase", "message": "正在查询"}],
            "messages": [
                {
                    "messageId": "msg_1",
                    "turnId": "turn_1",
                    "role": "user",
                    "content": "What is this?",
                    "citations": [],
                },
                {
                    "messageId": "msg_2",
                    "turnId": "turn_1",
                    "role": "assistant",
                    "content": "Answer",
                    "citations": [
                        {
                            "citationId": "cite_001",
                            "documentName": "report.pdf",
                            "physicalPage": 2,
                            "startLine": None,
                            "endLine": None,
                            "assetId": None,
                            "availability": "current",
                        }
                    ],
                },
            ],
        }
    ]

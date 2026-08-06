from __future__ import annotations

from collections.abc import Sequence

from pageindex_agent.config import RuntimeConfig
from pageindex_agent.domain import DocumentSummary
from pageindex_agent.infrastructure.sqlite_repository import SQLiteConversationRepository
from pageindex_agent.research.contracts import AnswerBlock, Decision, FinalAnswer, ToolCall


REVISION = "sha256:" + "a" * 64


class FakeManagement:
    def __init__(self):
        self.documents = [
            DocumentSummary(
                doc_id="doc_1",
                document_revision=REVISION,
                document_type="md",
                doc_name="notes.md",
                line_count=12,
            )
        ]
        self.deleted: list[str] = []

    def list_documents(self) -> list[DocumentSummary]:
        return list(self.documents)

    def list_document_refs(self) -> list[dict[str, str]]:
        return [{"doc_id": item.doc_id, "document_revision": item.document_revision} for item in self.documents]

    def descriptors(self, refs: Sequence[dict[str, str]]) -> list[DocumentSummary]:
        by_id = {item.doc_id: item for item in self.documents}
        return [by_id[ref["doc_id"]] for ref in refs]

    def upload_document(self, filename: str, content: bytes, mode: str = "auto") -> DocumentSummary:
        document = DocumentSummary(
            doc_id=f"doc_{len(self.documents) + 1}",
            document_revision=REVISION,
            document_type="md",
            doc_name=filename,
            line_count=1,
        )
        self.documents.append(document)
        return document

    def replace_document(self, doc_id: str, filename: str, content: bytes, mode: str = "auto") -> DocumentSummary:
        return next(item for item in self.documents if item.doc_id == doc_id)

    def delete_document(self, doc_id: str) -> dict[str, object]:
        if not any(item.doc_id == doc_id for item in self.documents):
            raise KeyError(doc_id)
        self.deleted.append(doc_id)
        self.documents = [item for item in self.documents if item.doc_id != doc_id]
        return {"action": "delete", "doc_id": doc_id}


class FakeResearch:
    def __init__(self):
        self.search_scopes: list[list[str]] = []
        self.calls: list[str] = []

    def list_hit(self, node_id: str = "0001") -> dict[str, str]:
        return {"doc_id": "doc_1", "node_id": node_id, "document_revision": REVISION, "match_level": "node", "rank": 1}

    def search(self, query: str, doc_ids: Sequence[str], *, levels=None, top_k: int = 20):
        self.calls.append("search")
        self.search_scopes.append(list(doc_ids))
        return {"node_hits": [self.list_hit()], "document_hits": [], "warnings": [], "visible_top_k": 1}

    def document_descriptors(self, refs):
        self.calls.append("document_descriptors")
        return []

    def node_descriptors(self, refs):
        self.calls.append("node_descriptors")
        return [{"doc_id": "doc_1", "node_id": "0001", "document_revision": REVISION, "summary": "Relevant notes"} for _ in refs]

    def tree_roots(self, document_ref, *, cursor=None, limit=50):
        return {}

    def node_guide(self, node_ref, *, cursor=None, limit=50):
        return {}

    def document_tree(self, document_ref, token_budget):
        self.calls.append("document_tree")
        return {"requires_navigation": False, "tree": {"title": "Notes"}}

    def evidence_refs(self, node_refs):
        self.calls.append("evidence_refs")
        return [
            {
                "doc_id": "doc_1",
                "node_id": ref["node_id"],
                "document_revision": REVISION,
                "line_range": {
                    "doc_id": "doc_1",
                    "document_revision": REVISION,
                    "start_line": 2,
                    "end_line": 4,
                },
            }
            for ref in node_refs
        ]

    def evidence_lines(self, refs):
        self.calls.append("evidence_lines")
        return [{"line_range_ref": dict(ref), "blocks": [], "text": "The reporting deadline is 30 June."} for ref in refs]

    def parsed_pages(self, refs, include=("text", "blocks", "assets")):
        self.calls.append("parsed_pages")
        return [{"page_ref": dict(ref), "blocks": [], "text": "A chart is on this page.", "asset_refs": []} for ref in refs]

    def rendered_pages(self, refs):
        self.calls.append("rendered_pages")
        return [{"page_ref": dict(ref), "render_profile": "png@200dpi", "media_type": "image/png", "data_base64": "iVBORw0KGgo="} for ref in refs]

    def extracted_assets(self, refs):
        self.calls.append("extracted_assets")
        return [{"asset_ref": dict(ref), "media_type": "image/png", "data_base64": "iVBORw0KGgo="} for ref in refs]


class ScriptedSession:
    vision = False

    def __init__(self):
        self.decisions = 0
        self.closed = False
        self.requests = []

    def decide(self, request, context, *, tools=(), must_finalize=False):
        self.requests.append((request, context))
        self.decisions += 1
        if self.decisions == 1:
            return Decision(
                action="tool",
                tool_calls=[
                    ToolCall(
                        call_id="ledger_1",
                        name="manage_research_ledger",
                        arguments={
                            "objective": "track the answer",
                            "action": "create",
                            "items": [{
                                "item_id": "research_1",
                                "kind": "research_item",
                                "requirement": "find the deadline",
                                "source_text": None,
                                "normalized_requirement": None,
                                "research_question": "What is the deadline?",
                                "evidence_requirement": "current text observation",
                                "lifecycle": "pending",
                                "disposition": None,
                                "evidence_ids": [],
                                "missing": "",
                                "completion_basis": "",
                            }],
                            "audit_events": [],
                        },
                    )
                ],
            )
        if self.decisions == 2:
            return Decision(
                action="tool",
                tool_calls=[
                    ToolCall(
                        call_id="call_1",
                        name="search",
                        arguments={"objective": "find the deadline", "query": request.question},
                    )
                ],
            )
        if self.decisions == 3:
            return Decision(
                action="tool",
                tool_calls=[
                    ToolCall(
                        call_id="call_2",
                        name="read_text",
                        arguments={"objective": "confirm the deadline", "handles": ["h_001"]},
                    )
                ],
            )
        if self.decisions == 4:
            observation = context["research_state"]["observations"][0]
            return Decision(
                action="tool",
                tool_calls=[
                    ToolCall(
                        call_id="ledger_2",
                        name="manage_research_ledger",
                        arguments={
                            "objective": "close the answer",
                            "action": "revise",
                            "items": [{
                                "item_id": "research_1",
                                "kind": "research_item",
                                "requirement": "find the deadline",
                                "source_text": None,
                                "normalized_requirement": None,
                                "research_question": "What is the deadline?",
                                "evidence_requirement": "current text observation",
                                "lifecycle": "terminal",
                                "disposition": "supported",
                                "evidence_ids": [observation["observation_id"]],
                                "missing": "",
                                "completion_basis": "The current text observation answers the research question.",
                            }],
                            "audit_events": [{
                                "event_id": "ledger_event_002",
                                "version": 2,
                                "operation": "revise",
                                "affected_item_ids": ["research_1"],
                                "replacement_item_ids": [],
                                "note": "close after reading evidence",
                            }],
                        },
                    )
                ],
            )
        observation = context["research_state"]["observations"][0]
        return Decision(
            action="answer",
            final_answer=FinalAnswer(
                status="answered",
                research_status="complete",
                answer_blocks=[
                    AnswerBlock(
                        text="The deadline is 30 June.",
                        evidence_ids=[observation["observation_id"]],
                        claim_type="direct",
                    )
                ],
                research_item_dispositions=[{
                    "item_id": "research_1",
                    "disposition": "supported",
                    "completion_basis": "The current text observation answers the research question.",
                    "evidence_ids": [observation["observation_id"]],
                    "missing": "",
                }],
            ),
        )

    def repair_structured_output(self, operation, raw_output):
        raise AssertionError("scripted output should not need repair")

    def close(self):
        self.closed = True


def make_repository(tmp_path):
    return SQLiteConversationRepository(tmp_path / "agent.db")


def make_runtime() -> RuntimeConfig:
    return RuntimeConfig(
        max_recent_turns=4,
        max_recent_chars=4000,
        max_actions=6,
        max_no_progress_actions=2,
        max_visual_actions=2,
        model_timeout_seconds=30,
        model_retry_attempts=3,
        model_retry_backoff_seconds=0,
    )


__all__ = ["FakeManagement", "FakeResearch", "REVISION", "ScriptedSession", "make_repository", "make_runtime"]

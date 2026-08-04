from __future__ import annotations

from collections.abc import Sequence

from pageindex_agent.config import RuntimeConfig
from pageindex_agent.domain import DocumentSummary
from pageindex_agent.infrastructure.sqlite_repository import SQLiteConversationRepository


REVISION = "sha256:" + "a" * 64


class FakeManagement:
    def __init__(self):
        self.documents = [DocumentSummary(doc_id="doc_1", document_revision=REVISION, document_type="md", doc_name="notes.md", line_count=12)]
        self.deleted: list[str] = []

    def list_documents(self) -> list[DocumentSummary]:
        return list(self.documents)

    def list_document_refs(self) -> list[dict[str, str]]:
        return [{"doc_id": item.doc_id, "document_revision": item.document_revision} for item in self.documents]

    def descriptors(self, refs: Sequence[dict[str, str]]) -> list[DocumentSummary]:
        by_id = {item.doc_id: item for item in self.documents}
        return [by_id[ref["doc_id"]] for ref in refs]

    def upload_document(self, filename: str, content: bytes, mode: str = "auto") -> DocumentSummary:
        document = DocumentSummary(doc_id=f"doc_{len(self.documents) + 1}", document_revision=REVISION, document_type="md", doc_name=filename, line_count=1)
        self.documents.append(document)
        return document

    def replace_document(self, doc_id: str, filename: str, content: bytes, mode: str = "auto") -> DocumentSummary:
        return next(item for item in self.documents if item.doc_id == doc_id)

    def delete_document(self, doc_id: str) -> dict[str, object]:
        self.deleted.append(doc_id)
        self.documents = [item for item in self.documents if item.doc_id != doc_id]
        return {"action": "delete", "doc_id": doc_id}


class FakeResearch:
    def __init__(self):
        self.search_scopes: list[list[str]] = []

    def search(self, query: str, doc_ids: Sequence[str], *, levels=None, top_k: int = 20):
        self.search_scopes.append(list(doc_ids))
        return {"node_hits": [{"doc_id": "doc_1", "node_id": "0001", "document_revision": REVISION, "match_level": "node", "rank": 1}], "document_hits": [], "warnings": [], "visible_top_k": 1}

    def document_descriptors(self, refs):
        return []

    def node_descriptors(self, refs):
        return [{"doc_id": "doc_1", "node_id": "0001", "document_revision": REVISION, "summary": "Relevant notes"} for _ in refs]

    def tree_roots(self, document_ref, *, cursor=None, limit=50):
        return {}

    def node_guide(self, node_ref, *, cursor=None, limit=50):
        return {}

    def document_tree(self, document_ref, token_budget):
        return {}

    def evidence_refs(self, node_refs):
        return [{"doc_id": "doc_1", "node_id": "0001", "document_revision": REVISION, "line_range": {"doc_id": "doc_1", "document_revision": REVISION, "start_line": 2, "end_line": 4}} for _ in node_refs]

    def evidence_lines(self, refs):
        return [{"line_range_ref": dict(ref), "blocks": [], "text": "The reporting deadline is 30 June."} for ref in refs]

    def parsed_pages(self, refs, include=("text", "blocks", "assets")):
        return []

    def rendered_pages(self, refs):
        return []

    def extracted_assets(self, refs):
        return []


class ScriptedSession:
    vision = False

    def __init__(self):
        self.decisions = 0
        self.closed = False
        self.requests = []

    def plan_or_clarify(self, request):
        self.requests.append(request)
        from pageindex_agent.research.contracts import QueryPlan

        return QueryPlan(standalone_query=request.question, required_aspects=["deadline"])

    def decide(self, request, context, *, tools=(), must_finalize=False):
        from pageindex_agent.research.contracts import AnswerBlock, Decision, FinalAnswer, ToolCall

        self.decisions += 1
        if self.decisions == 1:
            return Decision(action="tool", tool_calls=[ToolCall(call_id="call_1", name="read_node_evidence", arguments={"candidate_ids": ["cand_001"]})])
        return Decision(action="answer", final_answer=FinalAnswer(status="answered", answer_blocks=[AnswerBlock(text="The deadline is 30 June.", evidence_ids=["obs_001"], claim_type="direct")]))

    def repair_structured_output(self, operation, raw_output):
        raise AssertionError("scripted output should not need repair")

    def close(self):
        self.closed = True


def make_repository(tmp_path):
    return SQLiteConversationRepository(tmp_path / "agent.db")


def make_runtime() -> RuntimeConfig:
    return RuntimeConfig(max_recent_turns=4, max_recent_chars=4000, max_actions=6, max_no_progress_actions=2, model_timeout_seconds=30, model_retry_attempts=3, model_retry_backoff_seconds=0)


__all__ = ["FakeManagement", "FakeResearch", "REVISION", "ScriptedSession", "make_repository", "make_runtime"]

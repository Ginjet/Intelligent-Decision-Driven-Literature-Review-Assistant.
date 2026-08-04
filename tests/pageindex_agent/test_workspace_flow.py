from __future__ import annotations

from pageindex_agent.application import AgentApplicationService
from pageindex_agent.domain import PublicFailure, TurnResult

from conftest import FakeManagement, make_repository, make_runtime


class AnswerRunner:
    def __init__(self):
        self.requests = []

    def run(self, request, progress=None):
        self.requests.append(request)
        return TurnResult(outcome="answered", assistant_content="Answer [cite_001]", citations=[])


def test_interrupted_turn_retries_as_new_turn(tmp_path):
    repository = make_repository(tmp_path)
    management = FakeManagement()
    runner = AnswerRunner()
    application = AgentApplicationService(repository, management, runner, make_runtime())
    conversation = application.create_conversation()
    application.set_scope(conversation.conversation_id, ["doc_1"])
    old = repository.begin_turn(conversation.conversation_id, "old question", ["doc_1"])
    assert application.startup() == 1

    result = application.retry_turn(old.turn_id)

    assert isinstance(result, TurnResult)
    turns, messages = application.history(conversation.conversation_id)
    assert [item.status for item in turns] == ["interrupted", "completed"]
    assert turns[1].retry_of_turn_id == old.turn_id
    assert [item.role for item in messages] == ["user", "user", "assistant"]
    repository.close()


def test_retry_turn_is_idempotent_for_the_same_parent(tmp_path):
    repository = make_repository(tmp_path)
    management = FakeManagement()
    application = AgentApplicationService(
        repository, management, AnswerRunner(), make_runtime()
    )
    conversation = application.create_conversation()
    application.set_scope(conversation.conversation_id, ["doc_1"])
    old = repository.begin_turn(conversation.conversation_id, "old question", ["doc_1"])
    application.startup()

    first = application.retry_turn(old.turn_id)
    duplicate = application.retry_turn(old.turn_id)

    assert isinstance(first, TurnResult)
    assert isinstance(duplicate, PublicFailure)
    assert duplicate.retryable is False
    assert len(repository.list_turns(conversation.conversation_id)) == 2
    repository.close()


def test_document_delete_removes_scope_but_keeps_history_and_marks_citation_deleted(tmp_path):
    repository = make_repository(tmp_path)
    management = FakeManagement()

    class CitationRunner:
        def run(self, request, progress=None):
            from pageindex_agent.domain import CitationSnapshot

            citation = CitationSnapshot(citation_id="cite_001", doc_id="doc_1", document_revision=management.documents[0].document_revision, document_name="notes.md", source_kind="markdown_lines", start_line=1, end_line=2)
            return TurnResult(outcome="answered", assistant_content="Answer [cite_001]", citations=[citation])

    application = AgentApplicationService(repository, management, CitationRunner(), make_runtime())
    conversation = application.create_conversation()
    application.set_scope(conversation.conversation_id, ["doc_1"])
    assert isinstance(application.submit_turn(conversation.conversation_id, "question"), TurnResult)

    application.delete_document("doc_1")

    assert application.get_scope(conversation.conversation_id) == []
    turns, messages = application.history(conversation.conversation_id)
    assert turns[0].status == "completed"
    assert messages[1].citations[0].availability == "deleted"
    repository.close()


def test_history_is_readable_and_unknown_when_pageindex_is_offline(tmp_path):
    repository = make_repository(tmp_path)
    management = FakeManagement()

    class OfflineManagement(FakeManagement):
        def list_document_refs(self):
            raise RuntimeError("offline")

    class CitationRunner:
        def run(self, request, progress=None):
            from pageindex_agent.domain import CitationSnapshot

            citation = CitationSnapshot(citation_id="cite_001", doc_id="doc_1", document_revision=management.documents[0].document_revision, document_name="notes.md", source_kind="markdown_lines", start_line=1, end_line=2)
            return TurnResult(outcome="answered", assistant_content="Answer", citations=[citation])

    application = AgentApplicationService(repository, management, CitationRunner(), make_runtime())
    conversation = application.create_conversation()
    application.set_scope(conversation.conversation_id, ["doc_1"])
    application.submit_turn(conversation.conversation_id, "question")
    offline = OfflineManagement()
    offline.documents = management.documents
    application.management = offline

    _turns, messages = application.history(conversation.conversation_id)

    assert messages[1].content == "Answer"
    assert messages[1].citations[0].availability == "unknown"
    repository.close()

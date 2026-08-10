"""Shared fixtures for the evaluation contract tests.

All tests use deterministic fakes: a captured-request fake Gateway, a fake
checkpoint writer, and a fake scorer/provider.  No real model, no network, and
no Ragas import is required.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evaluation.checkpoint_projection import CheckpointProjector
from evaluation.dataset import CollectedCase


@pytest.fixture
def sample_gold(tmp_path: Path) -> Path:
    """A small deterministic gold dataset with answerable + unanswerable cases."""
    dataset = {
        "schema_version": 1,
        "dataset_id": "rag_eval_llm_adjudicated_gold_115",
        "test_cases": [
            {
                "id": "Q0001",
                "input": {"question_zh": "DeepWalk 为什么能学习节点表示？"},
                "gold": {
                    "answerability": "answerable",
                    "reference_answer_zh": "DeepWalk 通过短随机游走与语言模型学习节点表示。",
                    "claims": [{"claim_id": "c1", "text_zh": "DeepWalk 使用随机游走。", "critical": True}],
                    "evidence_sets": [
                        {
                            "set_id": "s1",
                            "evidence": [
                                {
                                    "paper_id": "P01",
                                    "pdf_page": 3,
                                    "evidence_type": "text",
                                    "source_label": "Section 3",
                                    "quote_en": "These walks can be thought of as short sentences.",
                                    "supports_claims": ["c1"],
                                }
                            ],
                        }
                    ],
                },
            },
            {
                "id": "Q0085",
                "input": {"question_zh": "比较 DeepWalk 与 node2vec 的采样策略。"},
                "gold": {
                    "answerability": "answerable",
                    "reference_answer_zh": "DeepWalk 使用均匀随机游走，node2vec 使用有偏游走。",
                    "claims": [],
                    "evidence_sets": [
                        {
                            "set_id": "s1",
                            "evidence": [
                                {
                                    "paper_id": "P01",
                                    "pdf_page": 3,
                                    "evidence_type": "text",
                                    "quote_en": "DeepWalk uses uniform random walks.",
                                    "supports_claims": [],
                                },
                                {
                                    "paper_id": "P08",
                                    "pdf_page": 4,
                                    "evidence_type": "text",
                                    "quote_en": "node2vec uses biased walks.",
                                    "supports_claims": [],
                                },
                            ],
                        }
                    ],
                },
            },
            {
                "id": "Q0103",
                "input": {"question_zh": "动态图上能否用静态方法保证准确性？"},
                "gold": {
                    "answerability": "unanswerable",
                    "reference_answer_zh": "语料没有动态图实验，无法判断。",
                    "closest_context_for_unanswerable": [
                        {
                            "paper_id": "P01",
                            "pdf_page": 5,
                            "evidence_type": "text",
                            "quote_en": "A streaming variant exists.",
                            "insufficiency": "只说明流式变体，未比较动态图。",
                        }
                    ],
                },
            },
        ],
    }
    path = tmp_path / "gold.json"
    path.write_text(json.dumps(dataset, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.fixture
def sample_manifest(tmp_path: Path) -> Path:
    """A small corpus manifest with two tiny paper files."""
    corpus_dir = tmp_path / "paper"
    corpus_dir.mkdir(parents=True, exist_ok=True)
    (corpus_dir / "P01_DeepWalk.pdf").write_bytes(b"%PDF-1.4 fake P01")
    (corpus_dir / "P08_node2vec.pdf").write_bytes(b"%PDF-1.4 fake P08")
    manifest = {
        "schema_version": 1,
        "dataset_id": "rag_eval_llm_adjudicated_gold_115",
        "corpus": [
            {"paper_id": "P01", "source_file": "paper/P01_DeepWalk.pdf", "title": "DeepWalk"},
            {"paper_id": "P08", "source_file": "paper/P08_node2vec.pdf", "title": "node2vec"},
        ],
    }
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


@pytest.fixture
def completed_case() -> CollectedCase:
    return CollectedCase(
        case_id="Q0001",
        question_zh="DeepWalk 为什么能学习节点表示？",
        conversation_id="conversation_q0001",
        turn_id="turn_q0001",
        attempt_id="attempt_q0001_001",
        gateway_status="completed",
        outcome="answered",
        research_status="complete",
        assistant_content="DeepWalk 通过随机游走学习节点表示。",
        started_at="2026-08-08T00:00:00+00:00",
        finished_at="2026-08-08T00:01:00+00:00",
        elapsed_seconds=60.0,
        record_status="completed",
    )


class CapturedGateway:
    """Records every HTTP interaction and returns scripted turn envelopes."""

    def __init__(self, terminal_status: str = "completed"):
        self.requests: list[tuple[str, str, dict | None]] = []
        self.terminal_status = terminal_status
        self.conversation_count = 0
        self.last_conversation_id = ""
        self.scope_requests: list[list[str]] = []
        self.submitted_questions: list[str] = []
        self.command_ids: list[str] = []
        self.polled_turn_ids: list[str] = []

    def create_conversation(self, title: str) -> str:
        self.conversation_count += 1
        conversation_id = f"conversation_{self.conversation_count:04d}"
        self.last_conversation_id = conversation_id
        self.requests.append(("POST", "/api/v1/conversations", {"title": title}))
        return conversation_id

    def set_scope(self, conversation_id: str, doc_ids) -> list[str]:
        self.scope_requests.append(list(doc_ids))
        self.requests.append(("PUT", f"/api/v1/conversations/{conversation_id}/scope", {"docIds": list(doc_ids)}))
        return list(doc_ids)

    def submit_turn(self, conversation_id: str, question: str, command_id: str) -> tuple[str, str, list[str]]:
        self.submitted_questions.append(question)
        self.command_ids.append(command_id)
        turn_id = f"turn_{len(self.submitted_questions):04d}"
        attempt_id = f"attempt_{turn_id}_001"
        self.requests.append(
            (
                "POST",
                f"/api/v1/conversations/{conversation_id}/turns",
                {"question": question, "commandId": command_id},
            )
        )
        return turn_id, attempt_id, []

    def poll_terminal(self, turn_id: str, *, timeout_seconds: float, command_id: str) -> dict:
        self.polled_turn_ids.append(turn_id)
        return {
            "status": self.terminal_status,
            "data": {
                "turnId": turn_id,
                "status": self.terminal_status,
                "outcome": "answered",
                "researchStatus": "complete",
                "messages": [
                    {
                        "role": "assistant",
                        "content": "DeepWalk 通过随机游走学习节点表示。",
                        "citations": [],
                        "answerBlocks": [],
                    }
                ],
                "execution": {"attemptId": f"attempt_{turn_id}_001"},
            },
        }

    def close(self) -> None:
        pass


@pytest.fixture
def captured_gateway() -> CapturedGateway:
    return CapturedGateway()


@pytest.fixture
def checkpoint_db(tmp_path: Path):
    """A real isolated SQLite with a completed attempt and a valid checkpoint."""

    import sqlite3


    db_path = tmp_path / "agent.db"
    connection = sqlite3.connect(db_path)
    connection.executescript(
        """
        CREATE TABLE attempts (
            attempt_id TEXT PRIMARY KEY, turn_id TEXT, attempt_number INTEGER,
            source_attempt_id TEXT, resume_reason TEXT, protocol_fingerprint TEXT,
            status TEXT, profile_snapshot_json TEXT, checkpoint_ref TEXT,
            error_code TEXT, error_message TEXT, started_at TEXT, finished_at TEXT
        );
        CREATE TABLE checkpoints (
            checkpoint_id TEXT PRIMARY KEY, attempt_id TEXT, sequence INTEGER,
            schema_version INTEGER, revision_fingerprint TEXT, state_json TEXT,
            digest TEXT, created_at TEXT
        );
        """
    )
    # Build a ResearchCheckpointState via the real serializer so the digest is valid.
    context = _build_context()
    from pageindex_agent.research.checkpoint import snapshot_context

    checkpoint = snapshot_context(
        context,
        {
            "attempt_id": "attempt_turn_0001_001",
            "protocol_fingerprint": "research-function-loop.v3",
        },
    )
    state = checkpoint.model_dump(mode="json")
    from pageindex_agent.infrastructure.checkpoint_store import serialize_checkpoint

    serialized = serialize_checkpoint(
        state,
        attempt_id="attempt_turn_0001_001",
        revision_fingerprint="revision-fingerprint-1",
    )
    connection.execute(
        "INSERT INTO attempts VALUES (?, ?, 1, NULL, 'initial', ?, 'completed', '{}', NULL, NULL, NULL, '2026-08-08T00:00:00+00:00', '2026-08-08T00:01:00+00:00')",
        ("attempt_turn_0001_001", "turn_0001", "research-function-loop.v3"),
    )
    connection.execute(
        "INSERT INTO checkpoints VALUES (?, ?, 1, ?, ?, ?, ?, '2026-08-08T00:01:00+00:00')",
        (
            "checkpoint_0001",
            "attempt_turn_0001_001",
            serialized["schema_version"],
            serialized["revision_fingerprint"],
            json.dumps(serialized["state"], ensure_ascii=False),
            serialized["digest"],
        ),
    )
    connection.commit()
    connection.close()
    return db_path


def _build_context():
    from pageindex_agent.domain import DocumentSummary, TurnRequest
    from pageindex_agent.research.state import ResearchContext

    revision = "sha256:" + "a" * 64
    request = TurnRequest(
        turn_id="turn_0001",
        conversation_id="conversation_0001",
        question="DeepWalk 为什么能学习节点表示？",
        scope_doc_ids=["doc_1"],
        documents=[DocumentSummary(doc_id="doc_1", document_revision=revision, document_type="pdf", doc_name="P01.pdf")],
    )
    context = ResearchContext.create(request)
    context.observations.add(
        source_kind="markdown_lines",
        source_ref={"doc_id": "doc_1", "document_revision": revision, "node_id": "n1", "start_line": 1, "end_line": 3},
        text="DeepWalk uses random walks to learn representations.",
        document_name="P01.pdf",
    )
    context.observations.add(
        source_kind="pdf_page",
        source_ref={"doc_id": "doc_1", "document_revision": revision, "physical_page": 3},
        text="A paragraph about short sentences and phrases.",
        document_name="P01.pdf",
    )
    context.observations.add(
        source_kind="rendered_page",
        source_ref={"doc_id": "doc_1", "document_revision": revision, "physical_page": 4, "asset_id": "asset-1"},
        text="Visual page evidence",
        document_name="P01.pdf",
    )
    # a visual finding under the rendered parent
    context.observations.add(
        source_kind="visual_finding",
        source_ref={
            "doc_id": "doc_1",
            "document_revision": revision,
            "physical_page": 4,
            "parent_observation_id": "obs_003",
            "finding_type": "description",
        },
        text="The figure shows a bias toward random-walk sampling.",
        document_name="P01.pdf",
        metadata={"parent_observation_id": "obs_003", "finding_type": "description"},
    )
    # a navigation artifact that must be excluded
    context.observations.add(
        source_kind="search_result_set",
        source_ref={"doc_id": "doc_1", "document_revision": revision},
        text="A search result candidate list.",
        document_name="P01.pdf",
    )
    return context


@pytest.fixture
def projector(checkpoint_db):
    projector = CheckpointProjector(checkpoint_db)
    yield projector
    projector.close()


@pytest.fixture
def sample_run_dir(tmp_path: Path, sample_gold: Path) -> Path:
    """A pre-populated run directory with cases.jsonl and manifest."""
    run_dir = tmp_path / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    cases = [
        {
            "case_id": "Q0001",
            "question_zh": "DeepWalk 为什么能学习节点表示？",
            "conversation_id": "conversation_0001",
            "turn_id": "turn_0001",
            "attempt_id": "attempt_turn_0001_001",
            "gateway_status": "completed",
            "outcome": "answered",
            "assistant_content": "DeepWalk 通过随机游走学习节点表示。",
            "record_status": "completed",
            "retrieved_contexts": ["DeepWalk uses random walks.", "Short sentences and phrases."],
            "retrieved_context_ids": ["obs_001", "obs_002"],
            "elapsed_seconds": 60.0,
        },
        {
            "case_id": "Q0103",
            "question_zh": "动态图上能否用静态方法保证准确性？",
            "conversation_id": "conversation_0002",
            "turn_id": "turn_0002",
            "attempt_id": "attempt_turn_0002_001",
            "gateway_status": "completed",
            "outcome": "insufficient_evidence",
            "assistant_content": "根据当前语料无法确定该问题的答案。",
            "record_status": "completed",
            "retrieved_contexts": [],
            "retrieved_context_ids": [],
            "elapsed_seconds": 45.0,
        },
    ]
    with (run_dir / "cases.jsonl").open("a", encoding="utf-8") as stream:
        for case in cases:
            stream.write(json.dumps(case, ensure_ascii=False) + "\n")
    manifest = {
        "run_id": "run-test",
        "protocol_version": "ragas-evaluation-protocol.v1",
        "evaluation_protocol_version": "ragas-0.4.3-collections.v1",
        "dataset_sha256": "X" * 64,
        "corpus_sha256": "Y" * 64,
        "git_revision": "abc1234",
        "timeout_seconds": 600,
        "poll_interval_seconds": 2.0,
        "started_at": "2026-08-08T00:00:00+00:00",
    }
    (run_dir / "run_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return run_dir


class FakeScorer:
    """Deterministic scorer returning numeric / error / n/a results."""

    def __init__(self, values: dict[str, float] | None = None):
        self.values = values or {}
        self.calls: list[tuple[str, dict]] = []

    def score_one(self, collected: CollectedCase, gold) -> object:
        from evaluation.dataset import MetricValue, ScoredCase

        from evaluation.scorer import ANSWERABLE_METRICS

        metrics = []
        for name in ANSWERABLE_METRICS:
            if name in self.values:
                metrics.append(MetricValue(metric=name, value=self.values[name], reason="ok"))
            else:
                metrics.append(MetricValue(metric=name, status="score_error", error_code="boom"))
        return ScoredCase(
            case_id=collected.case_id,
            record_status=collected.record_status,
            answerability=gold.answerability,
            metrics=metrics,
        )


@pytest.fixture
def fake_scorer() -> FakeScorer:
    return FakeScorer(
        {
            "factual_correctness": 0.8,
            "faithfulness": 0.7,
            "context_precision": 0.6,
            "context_recall": 0.5,
        }
    )

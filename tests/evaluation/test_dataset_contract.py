"""Contract tests for dataset schema, hashing, filtering, and leak isolation."""

from __future__ import annotations

from pathlib import Path

import pytest

from evaluation.dataset import (
    EVALUATION_PROTOCOL_VERSION,
    ScoredCase,
    SemanticRefusalVerdict,
    load_case_inputs,
    load_corpus,
    load_gold,
    sha256_file,
)


def test_dataset_projection_counts_and_hash(sample_gold: Path) -> None:
    cases, digest = load_case_inputs(sample_gold)
    assert len(cases) == 3
    assert {case.case_id for case in cases} == {"Q0001", "Q0085", "Q0103"}
    assert digest == sha256_file(sample_gold)
    # Projected objects carry only id + question_zh.
    payload = cases[0].model_dump(mode="json")
    assert set(payload) == {"case_id", "question_zh"}
    assert "reference" not in payload and "gold" not in payload


def test_empty_question_rejected(sample_gold: Path, tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text(
        '{"test_cases": [{"id": "Q0001", "input": {"question_zh": "  "}}]}',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="empty question"):
        load_case_inputs(path)


def test_duplicate_id_rejected(sample_gold: Path, tmp_path: Path) -> None:
    path = tmp_path / "dup.json"
    path.write_text(
        '{"test_cases": [{"id": "Q0001", "input": {"question_zh": "a"}}, {"id": "Q0001", "input": {"question_zh": "b"}}]}',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="duplicate"):
        load_case_inputs(path)


def test_case_filtering(sample_gold: Path) -> None:
    cases, _ = load_case_inputs(sample_gold, case_ids=["Q0001", "Q0103"])
    assert [case.case_id for case in cases] == ["Q0001", "Q0103"]


def test_case_filtering_by_file(sample_gold: Path, tmp_path: Path) -> None:
    filter_file = tmp_path / "ids.txt"
    filter_file.write_text("Q0085\n# comment\n", encoding="utf-8")
    cases, _ = load_case_inputs(sample_gold, case_id_file=filter_file)
    assert [case.case_id for case in cases] == ["Q0085"]


def test_limit_applies(sample_gold: Path) -> None:
    cases, _ = load_case_inputs(sample_gold, limit=2)
    assert len(cases) == 2


def test_corpus_loading_and_hash(sample_manifest: Path, tmp_path: Path) -> None:
    documents, corpus_hash = load_corpus(sample_manifest, tmp_path)
    assert len(documents) == 2
    assert [doc.paper_id for doc in documents] == ["P01", "P08"]
    assert documents[0].sha256 == sha256_file(tmp_path / "paper" / "P01_DeepWalk.pdf")
    assert len(corpus_hash) == 64


def test_corpus_missing_file_rejected(sample_manifest: Path, tmp_path: Path) -> None:
    (tmp_path / "paper" / "P08_node2vec.pdf").unlink()
    with pytest.raises(ValueError, match="not found"):
        load_corpus(sample_manifest, tmp_path)


def test_gold_loaded_only_for_score(sample_gold: Path) -> None:
    gold = load_gold(sample_gold)
    by_id = {case.case_id: case for case in gold}
    assert by_id["Q0001"].answerable is True
    assert by_id["Q0103"].answerable is False
    assert by_id["Q0001"].reference_answer_zh
    assert by_id["Q0103"].closest_context_for_unanswerable


def test_collect_artifacts_never_contain_gold(sample_run_dir: Path) -> None:
    lines = (sample_run_dir / "cases.jsonl").read_text(encoding="utf-8").splitlines()
    for line in lines:
        record = line.lower()
        assert "reference_answer" not in record
        assert "quote_en" not in record
        assert "evidence_sets" not in record
        assert "supports_claims" not in record


def test_evaluation_protocol_version_is_v2() -> None:
    assert EVALUATION_PROTOCOL_VERSION == "ragas-0.4.3-collections.v2"


def test_semantic_refusal_verdict_rejects_extra_fields() -> None:
    with pytest.raises(ValueError):
        SemanticRefusalVerdict(
            refused_semantically=True,
            asserts_definite_conclusion=False,
            reason="ok",
            extra_field="boom",
        )


def test_scored_case_refusal_fields_default_to_none() -> None:
    case = ScoredCase(case_id="Q0103", record_status="completed")
    assert case.refusal_basis is None
    assert case.refusal_verdict is None
    assert case.refusal_judge_error is None


def test_legacy_v1_scored_record_loads_with_refusal_fields_none(tmp_path: Path) -> None:
    """A v1 scores.jsonl record without the new fields must load unchanged."""
    from evaluation.scorer import _existing_scores

    scores_path = tmp_path / "scores.jsonl"
    scores_path.write_text(
        '{"case_id":"Q0103","record_status":"completed","answerability":"unanswerable","correct_refusal":false,"metrics":[]}\n',
        encoding="utf-8",
    )
    loaded = _existing_scores(scores_path)
    case = loaded["Q0103"]
    assert case.correct_refusal is False
    assert case.refusal_basis is None
    assert case.refusal_verdict is None
    assert case.refusal_judge_error is None

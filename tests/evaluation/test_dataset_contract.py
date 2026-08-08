"""Contract tests for dataset schema, hashing, filtering, and leak isolation."""

from __future__ import annotations

from pathlib import Path

import pytest

from evaluation.dataset import (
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

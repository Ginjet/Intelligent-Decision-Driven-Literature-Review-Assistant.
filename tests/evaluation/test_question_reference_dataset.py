from __future__ import annotations

import copy
import json

import pytest

from evaluation.question_reference.contracts import QuestionReferenceInput
from evaluation.question_reference.dataset import (
    DatasetError,
    PAPER_ALIASES,
    apply_question_changes,
    build_question_reference_inputs,
    deep_diff_question_only,
    load_dataset,
    load_manifest,
)

from question_reference_fixtures import make_dataset, make_manifest, write_fixtures


def test_real_115_inputs_are_complete_and_statistics_match_manifest():
    dataset, _ = load_dataset()
    manifest, _ = load_manifest()
    inputs = build_question_reference_inputs(dataset, manifest)

    assert len(inputs) == 115
    assert [item.case_id for item in inputs] == [case["id"] for case in dataset["test_cases"]]
    assert sum(1 for item in inputs if item.answerability == "answerable") == 97
    assert sum(1 for item in inputs if item.answerability == "unanswerable") == 18
    assert all(item.target_paper_ids for item in inputs)
    assert all(item.target_papers for item in inputs)
    assert all(
        isinstance(item.original_question_zh, str) and item.original_question_zh
        for item in inputs
    )
    assert all(
        context.get("quote_en")
        for item in inputs
        for context in item.evidence_contexts
    )


def test_alias_map_cover_p01_to_p10():
    assert set(PAPER_ALIASES) == {f"P{index:02d}" for index in range(1, 11)}
    assert PAPER_ALIASES["P05"] == ["Normalized Cuts", "Ncut", "归一化割"]
    assert PAPER_ALIASES["P06"] == ["SDCN", "Structural Deep Clustering Network"]
    assert PAPER_ALIASES["P09"] == ["Fast Unfolding", "Louvain", "快速展开算法"]


def test_missing_target_paper_fails_fast(tmp_path):
    dataset_path, manifest_path = write_fixtures(tmp_path, case_count=3)
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    broken = copy.deepcopy(dataset)
    broken["test_cases"][0]["gold"]["evidence_sets"][0]["evidence"][0]["paper_id"] = "P99"

    with pytest.raises(DatasetError, match="unknown paper_id"):
        build_question_reference_inputs(broken, manifest)


def test_missing_quote_fails_fast(tmp_path):
    dataset_path, manifest_path = write_fixtures(tmp_path, case_count=3)
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    broken = copy.deepcopy(dataset)
    broken["test_cases"][0]["gold"]["evidence_sets"][0]["evidence"][0]["quote_en"] = ""

    with pytest.raises(DatasetError, match="without a non-empty quote"):
        build_question_reference_inputs(broken, manifest)


def test_duplicate_case_ids_fail_at_load(tmp_path):
    dataset_path, _ = write_fixtures(tmp_path, case_count=3)
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    dataset["test_cases"].append(copy.deepcopy(dataset["test_cases"][0]))
    dataset_path.write_text(json.dumps(dataset, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(DatasetError, match="unique"):
        load_dataset(dataset_path, expected_case_count=4)


def test_deep_diff_allows_only_question_zh():
    dataset = make_dataset(case_count=3)
    changed = apply_question_changes(dataset, {"Q0001": "新的自包含题干"})

    only_question, expected, forbidden = deep_diff_question_only(dataset, changed)
    assert only_question is True
    assert forbidden == []
    assert expected[0]["path"].endswith("input.question_zh")

    broken = copy.deepcopy(changed)
    broken["test_cases"][0]["gold"]["claims"][0]["text_zh"] = "mutated"
    only_question, _expected, forbidden = deep_diff_question_only(dataset, broken)
    assert only_question is False
    assert any("gold.claims" in path for path in forbidden)


def test_input_contract_validates_paper_order():
    dataset = make_dataset(case_count=3)
    manifest = make_manifest(case_count=3)
    inputs = build_question_reference_inputs(dataset, manifest)
    assert all(isinstance(item, QuestionReferenceInput) for item in inputs)
    assert inputs[0].target_papers[0].paper_id == "P01"

"""Dataset and manifest loading, referent extraction, and publication diff guards."""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .contracts import QuestionReferenceInput


ACTIVE_DATASET_PATH = "reference/test/rag_eval_llm_adjudicated_gold_115.json"
ACTIVE_MANIFEST_PATH = "reference/test/rag_eval_llm_adjudicated_gold_115_manifest.json"
EXPECTED_CASE_COUNT = 115

PAPER_ALIASES: dict[str, list[str]] = {
    "P01": ["DeepWalk"],
    "P02": ["GCN", "图卷积网络"],
    "P03": ["Spectral Clustering Tutorial", "谱聚类教程"],
    "P04": ["AHSCAN"],
    "P05": ["Normalized Cuts", "Ncut", "归一化割"],
    "P06": ["SDCN", "Structural Deep Clustering Network"],
    "P07": ["DEC", "Deep Embedded Clustering"],
    "P08": ["node2vec"],
    "P09": ["Fast Unfolding", "Louvain", "快速展开算法"],
    "P10": ["VGAE", "Variational Graph Auto-Encoder"],
}


class DatasetError(ValueError):
    """Raised when the active eval dataset or manifest violates the contract."""


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def canonical_hash(value: object) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest().upper()


def _read_json(path: str | Path) -> dict[str, Any]:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise DatasetError(f"Could not read JSON file {path}: {exc}") from exc
    if not isinstance(value, Mapping):
        raise DatasetError(f"{path} must contain a JSON object")
    return dict(value)


def load_dataset(
    path: str | Path | None = None,
    *,
    expected_case_count: int = EXPECTED_CASE_COUNT,
) -> tuple[dict[str, Any], str]:
    path = Path(path or ACTIVE_DATASET_PATH)
    data = _read_json(path)
    if data.get("schema_version") != 1:
        raise DatasetError("dataset schema_version must be 1")
    cases = data.get("test_cases")
    if not isinstance(cases, list) or not cases:
        raise DatasetError("dataset must contain a non-empty test_cases list")
    if len(cases) != expected_case_count:
        raise DatasetError(f"dataset must contain exactly {expected_case_count} cases; found {len(cases)}")
    ids = [case.get("id") for case in cases]
    if any(not isinstance(item, str) or not item for item in ids):
        raise DatasetError("every case must have a non-empty string id")
    if len(ids) != len(set(ids)):
        raise DatasetError("case IDs must be unique")
    for case in cases:
        gold = case.get("gold")
        if not isinstance(gold, Mapping) or gold.get("answerability") not in {"answerable", "unanswerable"}:
            raise DatasetError(f"case {case.get('id')} has invalid gold answerability")
    return data, sha256_file(path)


def load_manifest(path: str | Path | None = None) -> tuple[dict[str, Any], str]:
    path = Path(path or ACTIVE_MANIFEST_PATH)
    data = _read_json(path)
    corpus = data.get("corpus")
    if not isinstance(corpus, list) or not corpus:
        raise DatasetError("manifest must contain a non-empty corpus list")
    paper_ids = [item.get("paper_id") for item in corpus]
    if any(not isinstance(item, str) or not item for item in paper_ids):
        raise DatasetError("manifest corpus entries need paper_id")
    if len(paper_ids) != len(set(paper_ids)):
        raise DatasetError("manifest corpus paper_id values must be unique")
    for item in corpus:
        if not isinstance(item.get("title"), str) or not item["title"].strip():
            raise DatasetError(f"manifest corpus {item.get('paper_id')} needs a title")
    return data, sha256_file(path)


def _evidence_items(case: Mapping[str, Any]) -> list[dict[str, Any]]:
    gold = case.get("gold", {})
    if not isinstance(gold, Mapping):
        return []
    if gold.get("answerability") == "unanswerable":
        values = gold.get("closest_context_for_unanswerable", [])
        return [item for item in values if isinstance(item, Mapping)]
    values: list[dict[str, Any]] = []
    for evidence_set in gold.get("evidence_sets", []):
        if not isinstance(evidence_set, Mapping):
            continue
        for item in evidence_set.get("evidence", []):
            if isinstance(item, Mapping):
                values.append(item)
    return values


def _stable_target_paper_ids(
    evidence: Sequence[Mapping[str, Any]],
    manifest: Mapping[str, Any],
) -> list[str]:
    corpus = manifest.get("corpus", [])
    if not isinstance(corpus, list):
        return []
    order = {
        str(item.get("paper_id")): index
        for index, item in enumerate(corpus)
        if isinstance(item, Mapping) and isinstance(item.get("paper_id"), str)
    }
    found = {str(item.get("paper_id")) for item in evidence if isinstance(item.get("paper_id"), str)}
    return sorted(
        (item for item in found if item in order),
        key=lambda paper_id: order[paper_id],
    )


def _paper_references(
    paper_ids: Sequence[str],
    manifest: Mapping[str, Any],
) -> list[dict[str, Any]]:
    by_id = {
        str(item.get("paper_id")): item
        for item in manifest.get("corpus", [])
        if isinstance(item, Mapping)
    }
    values: list[dict[str, Any]] = []
    for paper_id in paper_ids:
        item = by_id.get(paper_id)
        if item is None:
            raise DatasetError(f"unknown paper_id {paper_id} in manifest corpus")
        values.append(
            {
                "paper_id": paper_id,
                "title": str(item.get("title", "")),
                "aliases": list(PAPER_ALIASES.get(paper_id, [])),
            }
        )
    return values


def build_question_reference_inputs(
    dataset: Mapping[str, Any],
    manifest: Mapping[str, Any],
) -> list[QuestionReferenceInput]:
    cases = dataset.get("test_cases", [])
    if not isinstance(cases, list):
        raise DatasetError("dataset must contain test_cases")
    inputs: list[QuestionReferenceInput] = []
    corpus_by_id = {
        str(item.get("paper_id")): item
        for item in manifest.get("corpus", [])
        if isinstance(item, Mapping)
    }
    for case in cases:
        if not isinstance(case, Mapping) or not isinstance(case.get("id"), str):
            raise DatasetError("case must have a string id")
        gold = case.get("gold", {})
        if not isinstance(gold, Mapping):
            raise DatasetError(f"case {case['id']} is missing gold")
        evidence = _evidence_items(case)
        for item in evidence:
            paper_id = item.get("paper_id")
            if not isinstance(paper_id, str) or paper_id not in corpus_by_id:
                raise DatasetError(f"unknown paper_id {paper_id} in case {case['id']}")
        target_ids = _stable_target_paper_ids(evidence, manifest)
        if not target_ids:
            raise DatasetError(f"case {case['id']} has no target paper")
        for item in evidence:
            quote = item.get("quote_en")
            if not isinstance(quote, str) or not quote.strip():
                raise DatasetError(f"case {case['id']} has an evidence item without a non-empty quote")
        evidence_contexts = []
        for item in evidence:
            safe = {
                key: item[key]
                for key in (
                    "paper_id",
                    "section",
                    "source_label",
                    "quote_en",
                    "supports_claims",
                    "pdf_page",
                    "printed_page",
                    "insufficiency",
                )
                if key in item
            }
            evidence_contexts.append(safe)
        inputs.append(
            QuestionReferenceInput(
                case_id=str(case["id"]),
                original_question_zh=str(case.get("input", {}).get("question_zh", "")),
                answerability=str(gold.get("answerability", "")),
                reference_answer_zh=gold.get("reference_answer_zh"),
                claims=list(gold.get("claims", [])) if isinstance(gold.get("claims"), list) else [],
                evidence_contexts=evidence_contexts,
                why_unanswerable=gold.get("why_unanswerable"),
                target_paper_ids=target_ids,
                target_papers=_paper_references(target_ids, manifest),
            )
        )
    return inputs


def dry_run_summary(
    dataset: Mapping[str, Any],
    manifest: Mapping[str, Any],
    inputs: Sequence[QuestionReferenceInput],
) -> dict[str, Any]:
    cases = dataset.get("test_cases", [])
    answerability = {
        "answerable": sum(1 for item in cases if item.get("gold", {}).get("answerability") == "answerable"),
        "unanswerable": sum(1 for item in cases if item.get("gold", {}).get("answerability") == "unanswerable"),
    }
    target_counts: dict[str, int] = {}
    for item in inputs:
        for paper_id in item.target_paper_ids:
            target_counts[paper_id] = target_counts.get(paper_id, 0) + 1
    return {
        "case_count": len(cases),
        "answerability": answerability,
        "target_paper_counts": dict(sorted(target_counts.items())),
        "prompt_character_estimates": {
            "rewrite": sum(len(item.original_question_zh) + sum(len(paper.title) for paper in item.target_papers) for item in inputs),
            "validation": sum(len(item.original_question_zh) for item in inputs),
        },
        "estimated_rewrite_calls": len(inputs),
        "estimated_validation_calls": len(inputs),
        "estimated_upper_bound_calls": len(inputs) * 2 * 3,
    }


def dataset_statistics(dataset: Mapping[str, Any]) -> dict[str, Any]:
    cases = dataset.get("test_cases", [])
    answerability = {
        "answerable": sum(1 for item in cases if item.get("gold", {}).get("answerability") == "answerable"),
        "unanswerable": sum(1 for item in cases if item.get("gold", {}).get("answerability") == "unanswerable"),
    }
    return {
        "case_count": len(cases),
        "case_ids": [str(item.get("id", "")) for item in cases],
        "answerability": answerability,
    }


def apply_question_changes(
    dataset: Mapping[str, Any],
    changes: Mapping[str, str],
) -> dict[str, Any]:
    candidate = copy.deepcopy(dataset)
    by_id = {str(item.get("id")): item for item in candidate.get("test_cases", [])}
    for case_id, question in changes.items():
        case = by_id.get(case_id)
        if case is None:
            raise DatasetError(f"cannot apply a change to unknown case {case_id}")
        case["input"]["question_zh"] = question
    return candidate


def deep_diff_question_only(
    original: Mapping[str, Any],
    candidate: Mapping[str, Any],
) -> tuple[bool, list[dict[str, Any]], list[str]]:
    """Return (only_question_zh, expected_changes, forbidden_paths)."""

    expected: list[dict[str, Any]] = []
    forbidden: list[str] = []

    def walk(left: object, right: object, path: str) -> None:
        if isinstance(left, Mapping) and isinstance(right, Mapping):
            for key in sorted(set(left) | set(right)):
                next_path = f"{path}.{key}" if path else str(key)
                if key not in left:
                    forbidden.append(next_path)
                elif key not in right:
                    forbidden.append(next_path)
                else:
                    walk(left[key], right[key], next_path)
            return
        if isinstance(left, list) and isinstance(right, list):
            if len(left) != len(right):
                forbidden.append(path)
                return
            for index, (left_item, right_item) in enumerate(zip(left, right, strict=True)):
                walk(left_item, right_item, f"{path}[{index}]")
            return
        if left != right:
            if path.endswith("input.question_zh"):
                expected.append({"path": path, "old": left, "new": right})
            else:
                forbidden.append(path)

    walk(original, candidate, "")
    return not forbidden, expected, forbidden


__all__ = [
    "ACTIVE_DATASET_PATH",
    "ACTIVE_MANIFEST_PATH",
    "DatasetError",
    "EXPECTED_CASE_COUNT",
    "PAPER_ALIASES",
    "apply_question_changes",
    "build_question_reference_inputs",
    "canonical_hash",
    "dataset_statistics",
    "deep_diff_question_only",
    "dry_run_summary",
    "load_dataset",
    "load_manifest",
    "sha256_file",
]

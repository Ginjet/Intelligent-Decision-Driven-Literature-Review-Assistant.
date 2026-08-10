from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable


def make_dataset(case_count: int = 115) -> dict[str, Any]:
    cases = []
    for index in range(1, case_count + 1):
        case_id = f"Q{index:04d}"
        paper_index = ((index - 1) % 10) + 1
        paper_id = f"P{paper_index:02d}"
        answerable = index % 5 != 0
        evidence = {
            "paper_id": paper_id,
            "pdf_page": 1,
            "printed_page": 1,
            "section": "Section",
            "source_label": "Label",
            "quote_en": "A stable non-empty quote for the paper.",
        }
        gold = {
            "answerability": "answerable" if answerable else "unanswerable",
            "reference_answer_zh": "参考答案",
            "claims": [{"claim_id": "c1", "text_zh": "claim", "critical": True}],
            "evidence_sets": (
                [{"set_id": "s1", "evidence": [{**evidence, "supports_claims": ["c1"]}]}]
                if answerable
                else []
            ),
            "closest_context_for_unanswerable": (
                [{**evidence, "insufficiency": "not enough evidence"}]
                if not answerable
                else []
            ),
            "why_unanswerable": None if answerable else "现有语料不足以判断。",
        }
        cases.append(
            {
                "id": case_id,
                "input": {"question_zh": f"请问 {paper_id} 的方法对 {index} 是否有效？"},
                "gold": gold,
            }
        )
    return {
        "schema_version": 1,
        "dataset_id": "rag_eval_llm_adjudicated_gold_115",
        "test_cases": cases,
    }


def make_manifest(case_count: int = 115) -> dict[str, Any]:
    corpus = []
    for index in range(1, 11):
        paper_id = f"P{index:02d}"
        corpus.append(
            {
                "paper_id": paper_id,
                "source_file": f"paper/{paper_id}.pdf",
                "domain": "machine_learning",
                "title": f"Paper {index}",
                "physical_page_count": 10,
            }
        )
    answerable = sum(1 for index in range(1, case_count + 1) if index % 5 != 0)
    return {
        "schema_version": 1,
        "dataset_id": "rag_eval_llm_adjudicated_gold_115",
        "dataset_version": "1.0.0",
        "files": {
            "clean_dataset": {
                "path": "rag_eval_llm_adjudicated_gold_115.json",
                "sha256": "",
            }
        },
        "corpus": corpus,
        "statistics": {
            "case_count": case_count,
            "answerability": {"answerable": answerable, "unanswerable": case_count - answerable},
            "scope": {"cross_paper": 0, "single_paper": case_count},
        },
        "case_attributes": {
            f"Q{index:04d}": {
                "domain": "machine_learning",
                "scope": "single_paper",
                "paper_ids": [f"P{((index - 1) % 10) + 1:02d}"],
            }
            for index in range(1, case_count + 1)
        },
    }


def write_fixtures(tmp_path: Path, case_count: int = 115) -> tuple[Path, Path]:
    dataset_path = tmp_path / "dataset.json"
    manifest_path = tmp_path / "manifest.json"
    dataset_path.write_text(json.dumps(make_dataset(case_count), ensure_ascii=False, indent=2), encoding="utf-8")
    manifest_path.write_text(json.dumps(make_manifest(case_count), ensure_ascii=False, indent=2), encoding="utf-8")
    return dataset_path, manifest_path


def rewrite_decision(
    case_id: str,
    *,
    decision: str = "unchanged",
    candidate: str | None = None,
    referent_changes: list[dict[str, Any]] | None = None,
    findings: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "case_id": case_id,
        "decision": decision,
        "candidate_question_zh": candidate,
        "referent_changes": referent_changes or [],
        "reason": "reason",
        "audit_findings": findings or [],
    }


def default_checks() -> dict[str, bool]:
    return {
        "self_contained": True,
        "target_alignment": True,
        "semantic_equivalence": True,
        "answerability_preserved": True,
        "no_answer_leakage": True,
        "referent_only_edit": True,
    }


def validation_decision(
    case_id: str,
    *,
    verdict: str = "pass",
    checks: dict[str, bool] | None = None,
    issues: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    return {
        "case_id": case_id,
        "verdict": verdict,
        "checks": checks if checks is not None else default_checks(),
        "issues": issues or [],
    }


class FakeProvider:
    def __init__(
        self,
        rewrite_script: list[Any] | Callable[..., dict[str, Any]] | None = None,
        validation_script: list[Any] | Callable[..., dict[str, Any]] | None = None,
    ):
        self.profile = SimpleNamespace(
            provider="openai-compatible",
            model="deepseek-v4-flash",
            base_url="https://opencode.ai/zen/go/v1",
            wire_api="responses",
            credential_env="DEEPSEEK_API_KEY",
            vision=False,
        )
        self.rewrite_script = rewrite_script or []
        self.validation_script = validation_script or []
        self.rewrite_calls: list[dict[str, Any]] = []
        self.validation_calls: list[dict[str, Any]] = []
        self.rewrite_index = 0
        self.validation_index = 0

    def _script_item(self, script, index, name):
        if callable(script):
            return script
        if isinstance(script, list):
            if index >= len(script):
                raise RuntimeError(f"{name} script exhausted")
            return script[index]
        return None

    def _reply(self, item: Any, kwargs: dict[str, Any]):
        if callable(item):
            value = item(**kwargs)
        else:
            value = item
        if value is None:
            raise RuntimeError("fake provider returned no output")
        if isinstance(value, BaseException):
            raise value
        if not isinstance(value, dict):
            raise TypeError("fake provider output must be a dict")
        return SimpleNamespace(parsed=value.get("parsed"), request_id="req", usage={})

    def rewrite(self, **kwargs):
        self.rewrite_calls.append(kwargs)
        item = self._script_item(self.rewrite_script, self.rewrite_index, "rewrite")
        self.rewrite_index += 1
        return self._reply(item, kwargs)

    def validate(self, **kwargs):
        self.validation_calls.append(kwargs)
        item = self._script_item(self.validation_script, self.validation_index, "validation")
        self.validation_index += 1
        return self._reply(item, kwargs)


def make_all_pass_provider(case_count: int = 115) -> FakeProvider:
    representative = {"Q0041", "Q0046", "Q0047", "Q0050", "Q0073"}

    def rewrite(**kwargs):
        case_id = kwargs["question_input"].case_id
        if case_id in representative:
            original = kwargs["question_input"].original_question_zh
            return {
                "parsed": rewrite_decision(
                    case_id,
                    decision="rewrite_referent",
                    candidate=f"{original}（基于 P05/P06/P09 方法主体）",
                    referent_changes=[
                        {
                            "kind": "method",
                            "original_expression": "该方法",
                            "replacement_expression": "P05/P06/P09 对应方法",
                            "target_paper_ids": ["P05", "P06", "P09"],
                        }
                    ],
                )
            }
        return {"parsed": rewrite_decision(case_id)}

    def validate(**kwargs):
        return {"parsed": validation_decision(kwargs["question_input"].case_id)}

    return FakeProvider(rewrite_script=rewrite, validation_script=validate)


__all__ = [
    "FakeProvider",
    "default_checks",
    "make_all_pass_provider",
    "make_dataset",
    "make_manifest",
    "rewrite_decision",
    "validation_decision",
    "write_fixtures",
]

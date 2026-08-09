"""Business-oriented research tools over the PageIndex HTTP capability view."""

from __future__ import annotations

import base64
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import json
from typing import Any

from ..domain import PublicFailure
from ..ports import PageIndexResearchView
from .contracts import (
    Continuation,
    ManageResearchLedgerArguments,
    LedgerUpdate,
    ToolEffect,
    ToolResult,
    as_tool_result,
)
from .state import HandleRecord, ObservationAdd, ResearchContext, ResearchContractError, SearchResultSet


_VISUAL_TOOL_NAMES = frozenset({"view_page", "view_asset"})
_MAX_BATCH_ITEMS = 3
_MAX_CANDIDATE_HANDLES = 8
_MAX_TREE_TOKEN_BUDGET = 4000
_MAX_OBJECTIVE_LENGTH = 240
_MAX_GUIDE_LIMIT = 20
_MAX_LINE_CHUNK = 120
_MODEL_CORRECTABLE_CODES = frozenset(
    {
        "continuation_consumed",
        "control_call_must_be_exclusive",
        "dependency_requires_next_decision",
        "document_ambiguous",
        "duplicate_tool_call",
        "duplicate_without_progress",
        "evidence_task_link_missing",
        "evidence_task_not_open",
        "evidence_task_required",
        "evidence_task_unknown",
        "handle_expired",
        "handle_invalid",
        "invalid_continuation",
        "invalid_evidence_reference",
        "invalid_ledger_revision",
        "invalid_model_output",
        "ledger_required",
        "page_unavailable",
        "scope_violation",
        "terminal_call_must_be_exclusive",
        "tool_call_limit",
        "unknown_tool",
    }
)


def _model_ref(ref: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: ref[key]
        for key in (
            "doc_id",
            "node_id",
            "physical_page",
            "start_line",
            "end_line",
            "asset_id",
        )
        if key in ref
    }


def _error_result(
    objective: str,
    code: str,
    message: str,
    *,
    status: str = "blocked",
    retryable: bool = False,
    input_index: int | None = None,
    details: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    error: dict[str, Any] = {
        "code": code,
        "message": message,
        "retryable": retryable,
    }
    if input_index is not None:
        error["input_index"] = input_index
    if details:
        error["details"] = dict(details)
    return ToolResult(
        objective=objective,
        status=status,  # type: ignore[arg-type]
        error=error,
    ).model_dump(mode="json")


def _public_warning(value: object, *, input_index: int | None = None) -> dict[str, Any] | None:
    if isinstance(value, PublicFailure):
        warning = {
            "code": value.failure_code,
            "message": value.public_message,
            "retryable": value.retryable,
        }
    elif isinstance(value, Mapping):
        code = value.get("code")
        message = value.get("message")
        if not isinstance(code, str) or not isinstance(message, str):
            return None
        warning = {
            "code": code[:80],
            "message": message[:500],
            "retryable": bool(value.get("retryable", False)),
        }
        if isinstance(value.get("details"), Mapping):
            warning["details"] = {
                str(key): item
                for key, item in value["details"].items()
                if isinstance(key, str) and isinstance(item, (str, int, float, bool, type(None)))
            }
    else:
        return None
    if input_index is not None:
        warning["input_index"] = input_index
    return warning


@dataclass(frozen=True, slots=True)
class _BatchOutcome:
    input_index: int
    value: Mapping[str, Any] | None = None
    error: dict[str, Any] | None = None

    @property
    def ok(self) -> bool:
        return self.value is not None and self.error is None

    @property
    def retryable(self) -> bool:
        return bool(self.error and self.error.get("retryable"))


class ResearchTools:
    def __init__(
        self,
        view: PageIndexResearchView,
        context: ResearchContext,
        *,
        vision: bool = False,
        formal: bool = False,
    ) -> None:
        self.view = view
        self.context = context
        self.vision = vision
        self.formal = formal

    def schemas(self, *, finalization: bool = False) -> list[dict[str, Any]]:
        batch_limit = min(_MAX_BATCH_ITEMS, self.context.request.limits.max_batch_items)
        active_document_ids = list(self.context.active_document_ids)
        nullable_string = {
            "type": ["string", "null"],
            "description": "Set to null when this field is not part of the selected locator.",
        }
        document_selector = {
            "type": ["string", "null"],
            "enum": [None, *active_document_ids],
            "description": "Select one active document for a natural locator; use null with handles.",
        }
        nullable_integer = {
            "type": ["integer", "null"],
            "description": "Set to null when this field is not part of the selected locator.",
        }
        nullable_handles = {
            "type": ["array", "null"],
            "items": {"type": "string"},
            "minItems": 1,
            "maxItems": batch_limit,
            "description": "Use this locator form by itself; set all natural locator fields to null.",
        }
        ledger_item = {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": ["response_requirement", "evidence_task"],
                    "description": "response_requirement tracks the answer obligation; evidence_task tracks document evidence needed to support it.",
                },
                "text": {"type": "string", "minLength": 1, "maxLength": 2000},
            },
            "required": ["kind", "text"],
            "additionalProperties": False,
        }
        ledger_update = {
            "type": "object",
            "properties": {
                "item_id": {"type": "string", "minLength": 1, "maxLength": 120},
                "status": {
                    "type": "string",
                    "enum": ["satisfied", "unsatisfied", "supported", "conflicted", "insufficient", "blocked", "cancelled"],
                    "description": "For rr_* use satisfied/unsatisfied/cancelled. For et_* use supported/conflicted/insufficient/blocked/cancelled.",
                },
                "resolution": {"type": "string", "minLength": 1, "maxLength": 2000},
                "reason": {"type": "string", "maxLength": 2000, "description": "Required for unsatisfied, insufficient, blocked, or cancelled; empty for satisfied response requirements."},
                "evidence_ids": {"type": "array", "items": {"type": "string", "pattern": "^obs_[0-9]{3,}$"}, "maxItems": 64, "description": "Use only for evidence tasks; each observation must already be linked to that task."},
                "history_citation_refs": {"type": "array", "items": {"type": "object", "properties": {"source_turn_id": {"type": "string"}, "citation_id": {"type": "string", "pattern": "^cite_[0-9]{3,}$"}}, "required": ["source_turn_id", "citation_id"], "additionalProperties": False}, "maxItems": 64, "description": "Use only for evidence tasks when citing an earlier public turn."},
            },
            "required": ["item_id", "status", "resolution", "reason", "evidence_ids", "history_citation_refs"],
            "additionalProperties": False,
        }
        visual_finding = {
            "type": "object",
            "properties": {
                "finding_type": {"type": "string", "enum": ["transcription", "description", "inference"]},
                "text": {"type": "string", "minLength": 1, "maxLength": 12000},
                "location_hint": {"type": "string", "maxLength": 500},
            },
            "required": ["finding_type", "text", "location_hint"],
            "additionalProperties": False,
        }
        schemas = [
            {
                "name": "search",
                "description": "Find bounded navigation handles, never evidence. Supply one bm25_query for exact terms, entities, abbreviations, identifiers, and quoted source phrases, and one semantic_query that preserves the full question goal, relationships, and constraints for vector retrieval and reranking. The two may be identical but should stay complementary when they differ. doc_ids=null searches the full frozen scope; a non-empty unique list searches only that subset. Include one or more open et_* evidence_task_ids.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "objective": {"type": "string", "minLength": 1, "maxLength": _MAX_OBJECTIVE_LENGTH},
                        "bm25_query": {"type": "string", "minLength": 1, "maxLength": 1000, "description": "Exact terms, entities, abbreviations, identifiers, and quoted source phrases for the lexical BM25 channel."},
                        "semantic_query": {"type": "string", "minLength": 1, "maxLength": 1000, "description": "Full question goal, relationships, and constraints for dense retrieval and reranking."},
                        "doc_ids": {
                            "type": ["array", "null"],
                            "items": {"type": "string", "enum": list(self.context.scope_document_ids)},
                            "minItems": 1,
                            "maxItems": max(1, len(self.context.scope_document_ids)),
                            "uniqueItems": True,
                            "description": "Non-empty unique subset of the frozen scope; null or omitted searches the full scope.",
                        },
                        "evidence_task_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 16},
                    },
                    "required": ["objective", "bm25_query", "semantic_query", "doc_ids", "evidence_task_ids"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "continue_result",
                "description": "Expand one active system-issued continuation. Never construct or modify continuation IDs; include open et_* evidence_task_ids.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "objective": {"type": "string", "minLength": 1, "maxLength": _MAX_OBJECTIVE_LENGTH},
                        "continuation_id": {"type": "string", "minLength": 1, "maxLength": 160},
                        "evidence_task_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 16},
                    },
                    "required": ["objective", "continuation_id", "evidence_task_ids"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "inspect",
                "description": "Inspect handles or one natural target. Choose exactly one locator form: handles, doc_id+node_id, or a document target; set unused locator fields to null. Use continue_result for pagination. Navigation is not evidence; include open et_* evidence_task_ids.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "objective": {"type": "string", "minLength": 1, "maxLength": _MAX_OBJECTIVE_LENGTH},
                        "handles": nullable_handles,
                        "doc_id": document_selector,
                        "node_id": nullable_string,
                    },
                    "required": ["objective", "handles", "doc_id", "node_id"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "read_text",
                "description": "Read citable text. Choose exactly one locator form: handles, doc_id+node_id, doc_id+physical_page, or doc_id+start_line+end_line; set unused fields to null. Include open et_* evidence_task_ids.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "objective": {"type": "string", "minLength": 1, "maxLength": _MAX_OBJECTIVE_LENGTH},
                        "handles": nullable_handles,
                        "doc_id": document_selector,
                        "node_id": nullable_string,
                        "physical_page": nullable_integer,
                        "start_line": nullable_integer,
                        "end_line": nullable_integer,
                    },
                    "required": ["objective", "handles", "doc_id", "node_id", "physical_page", "start_line", "end_line"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "locate_page",
                "description": "Resolve exactly one locator form: handles or doc_id+physical_page. Do not send handles together with physical_page; set unused fields to null. Include open et_* evidence_task_ids.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "objective": {"type": "string", "minLength": 1, "maxLength": _MAX_OBJECTIVE_LENGTH},
                        "handles": nullable_handles,
                        "doc_id": document_selector,
                        "physical_page": nullable_integer,
                    },
                    "required": ["objective", "handles", "doc_id", "physical_page"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "manage_research_ledger",
                "description": "Create or revise the flat Research Ledger. rr_* are answer requirements and may close only as satisfied, unsatisfied, or cancelled; et_* are evidence tasks and may close as supported, conflicted, insufficient, blocked, or cancelled. Response requirements never carry evidence or history references. For create/add use non-empty new_items and updates=[]; for update use new_items=[] and non-empty updates. Declared items cannot be removed or reopened.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string", "enum": ["create", "add", "update"]},
                        "objective": {"type": "string", "minLength": 1, "maxLength": _MAX_OBJECTIVE_LENGTH},
                        "new_items": {"type": "array", "maxItems": 32, "items": ledger_item},
                        "updates": {"type": "array", "maxItems": 64, "items": ledger_update},
                    },
                    # OpenAI-compatible strict schemas require every declared
                    # property to be present in ``required``.  Callers send
                    # an empty list when there are no explicit audit events.
                    "required": ["action", "objective", "new_items", "updates"],
                    "additionalProperties": False,
                },
            },
        ]
        if self.vision:
            schemas.extend(
                [
                    {
                        "name": "record_visual_findings",
                        "description": "Turn a visual source already shown to the model into citable findings. Use only its observation ID and include open et_* evidence_task_ids.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "objective": {"type": "string", "minLength": 1, "maxLength": _MAX_OBJECTIVE_LENGTH},
                                "source_observation_id": {"type": "string", "minLength": 1},
                                "findings": {"type": "array", "minItems": 1, "maxItems": 32, "items": visual_finding},
                                "evidence_task_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 16},
                            },
                            "required": ["objective", "source_observation_id", "findings", "evidence_task_ids"],
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "view_page",
                        "description": "View visual evidence using exactly one locator form: page handles or doc_id+physical_page. Set unused fields to null and include open et_* evidence_task_ids.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "objective": {"type": "string", "minLength": 1, "maxLength": _MAX_OBJECTIVE_LENGTH},
                                "handles": nullable_handles,
                                "doc_id": document_selector,
                                "physical_page": nullable_integer,
                            },
                            "required": ["objective", "handles", "doc_id", "physical_page"],
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "view_asset",
                        "description": "View visual evidence using exactly one locator form: asset handles or doc_id+asset_id. Set unused fields to null and include open et_* evidence_task_ids.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "objective": {"type": "string", "minLength": 1, "maxLength": _MAX_OBJECTIVE_LENGTH},
                                "handles": nullable_handles,
                                "doc_id": document_selector,
                                "asset_id": nullable_string,
                            },
                            "required": ["objective", "handles", "doc_id", "asset_id"],
                            "additionalProperties": False,
                        },
                    },
                ]
            )
        research_names = {"search", "continue_result", "inspect", "read_text", "locate_page", "view_page", "view_asset", "record_visual_findings"}
        for schema in schemas:
            if schema["name"] not in research_names:
                continue
            properties = schema["parameters"]["properties"]
            properties["evidence_task_ids"] = {"type": "array", "items": {"type": "string", "pattern": "^et_[0-9]{3,}$"}, "minItems": 1, "maxItems": 16, "description": "Open evidence task IDs that justify this research action."}
            if "evidence_task_ids" not in schema["parameters"]["required"]:
                schema["parameters"]["required"].append("evidence_task_ids")
        if finalization:
            allowed = {"manage_research_ledger"}
            pending_visual = self.context.pending_visual_sources or (
                self.context.shown_visual_sources - self.context.visual_finding_sources
            )
            if pending_visual and self.vision:
                allowed.add("record_visual_findings")
            schemas = [item for item in schemas if item["name"] in allowed]
        elif not self.formal:
            schemas = [item for item in schemas if item["name"] not in {"continue_result", "record_visual_findings"}]
        return schemas

    def _repair_details(self, name: str) -> dict[str, Any]:
        schema = next((item for item in self.schemas() if item["name"] == name), None)
        parameters = schema.get("parameters", {}) if isinstance(schema, Mapping) else {}
        properties = parameters.get("properties", {}) if isinstance(parameters, Mapping) else {}
        required = parameters.get("required", []) if isinstance(parameters, Mapping) else []
        allowed_values: dict[str, Any] = {}

        if schema is None:
            allowed_values["tool_name"] = [item["name"] for item in self.schemas()]

        for field_name, field_schema in properties.items():
            if isinstance(field_schema, Mapping) and isinstance(field_schema.get("enum"), list):
                allowed_values[field_name] = list(field_schema["enum"])

        if name == "search":
            allowed_values["doc_ids"] = list(self.context.scope_document_ids)

        if "doc_id" in properties:
            allowed_values["doc_id"] = list(self.context.scope_document_ids)
            ranges: dict[str, dict[str, int]] = {}
            for doc_id in self.context.scope_document_ids:
                document = self.context.documents_by_id.get(doc_id)
                if document is None:
                    continue
                value: dict[str, int] = {}
                if document.page_count is not None:
                    value["physical_page_min"] = 1
                    value["physical_page_max"] = document.page_count
                if document.line_count is not None:
                    value["line_min"] = 1
                    value["line_max"] = document.line_count
                if value:
                    ranges[doc_id] = value
            if ranges:
                allowed_values["document_ranges"] = ranges

        if "handles" in properties:
            expected_handle_kinds = {
                "inspect": {"candidate", "node", "document"},
                "read_text": {"candidate", "node", "page", "line_range"},
                "locate_page": {"candidate", "node"},
                "view_page": {"page"},
                "view_asset": {"asset"},
            }.get(name)
            legal_handles = [
                item
                for item in self.context.handles.items.values()
                if item.active
                and item.remaining_uses > 0
                and (
                    expected_handle_kinds is None
                    or item.kind in expected_handle_kinds
                )
            ][:64]
            allowed_values["handles"] = [
                item.handle_id for item in legal_handles
            ]
            allowed_values["handle_kinds"] = {
                item.handle_id: item.kind for item in legal_handles
            }

        if "node_id" in properties:
            allowed_values["node_id"] = list(
                dict.fromkeys(
                    str(item.ref["node_id"])
                    for item in self.context.handles.items.values()
                    if item.active and isinstance(item.ref.get("node_id"), str)
                )
            )[:64]

        if "asset_id" in properties:
            allowed_values["asset_id"] = list(
                dict.fromkeys(
                    str(item.ref["asset_id"])
                    for item in self.context.handles.items.values()
                    if item.active and isinstance(item.ref.get("asset_id"), str)
                )
            )[:64]

        if "continuation_id" in properties:
            allowed_values["continuation_id"] = [
                item.continuation_id
                for item in (self.context.continuations.active() if self.context.continuations else ())
            ][:32]

        ledger = self.context.control.ledger
        open_items = list(self.context.control.open_items())
        open_tasks = [item for item in open_items if item.kind == "evidence_task"]
        if "evidence_task_ids" in properties:
            allowed_values["evidence_task_ids"] = [item.item_id for item in open_tasks]

        if name == "manage_research_ledger":
            allowed_values["action"] = ["create"] if ledger is None else ["add", "update"]
            allowed_values["item_id"] = [item.item_id for item in open_items]
            allowed_values["status_by_item"] = {
                item.item_id: (
                    ["satisfied", "unsatisfied", "cancelled"]
                    if item.kind == "response_requirement"
                    else ["supported", "conflicted", "insufficient", "blocked", "cancelled"]
                )
                for item in open_items
            }
            evidence_by_task: dict[str, list[str]] = {item.item_id: [] for item in open_tasks}
            for link in self.context.evidence_links:
                task_id = link.get("evidence_task_id")
                observation_id = link.get("observation_id")
                if task_id in evidence_by_task and isinstance(observation_id, str):
                    evidence_by_task[task_id].append(observation_id)
            allowed_values["evidence_ids_by_item"] = evidence_by_task
            allowed_values["history_citation_refs"] = [
                {
                    "source_turn_id": item["source_turn_id"],
                    "citation_id": item["citation_id"],
                }
                for item in self.context.history_citation_context()
            ][:64]

        if "source_observation_id" in properties:
            allowed_values["source_observation_id"] = sorted(
                self.context.shown_visual_sources - self.context.visual_finding_sources
            )

        locator_forms = {
            "inspect": ["handles", "doc_id+node_id", "doc_id document target"],
            "read_text": [
                "handles",
                "doc_id+node_id",
                "doc_id+physical_page",
                "doc_id+start_line+end_line",
            ],
            "locate_page": ["handles", "doc_id+physical_page"],
            "view_page": ["handles", "doc_id+physical_page"],
            "view_asset": ["handles", "doc_id+asset_id"],
        }
        if name in locator_forms:
            allowed_values["locator_forms"] = locator_forms[name]

        retry_instruction = (
            "Call search again with doc_ids=null or a unique non-empty scope subset."
            if name == "search"
            else (
                f"Correct the invalid arguments and call {name} again. "
                "Use only the fields and current values listed here."
                if schema is not None
                else "Choose one active tool_name and call it with only its declared fields."
            )
        )
        return {
            "retry_instruction": retry_instruction,
            "allowed_fields": list(properties),
            "required_fields": [str(item) for item in required],
            "allowed_values": allowed_values,
        }

    def correction_result(
        self,
        name: str,
        arguments: Mapping[str, Any],
        error: ResearchContractError,
    ) -> dict[str, Any]:
        raw_objective = arguments.get("objective")
        objective = (
            raw_objective.strip()[:_MAX_OBJECTIVE_LENGTH]
            if isinstance(raw_objective, str) and raw_objective.strip()
            else "correct tool arguments"
        )
        retryable = error.code in _MODEL_CORRECTABLE_CODES
        return _error_result(
            objective,
            error.code,
            error.public_message,
            status=error.status,
            retryable=retryable,
            details=self._repair_details(name) if retryable else None,
        )

    @staticmethod
    def is_model_correction_result(result: Mapping[str, Any]) -> bool:
        error = result.get("error")
        return isinstance(error, Mapping) and error.get("code") in _MODEL_CORRECTABLE_CODES

    def validate_evidence_tasks(self, arguments: Mapping[str, Any]) -> tuple[str, ...]:
        """Validate research intent before a budget reservation or PageIndex call."""

        raw = arguments.get("evidence_task_ids")
        if not isinstance(raw, list) or not raw:
            raise ResearchContractError("evidence_task_required", "Research calls require at least one open evidence task.")
        if len(raw) > 16 or any(not isinstance(item, str) or not item.strip() for item in raw):
            raise ResearchContractError("evidence_task_required", "evidence_task_ids must contain 1 to 16 non-empty IDs.")
        ids = tuple(item.strip() for item in raw)
        if len(ids) != len(set(ids)):
            raise ResearchContractError("evidence_task_required", "evidence_task_ids must not contain duplicates.")
        ledger = self.context.control.ledger
        if ledger is None:
            raise ResearchContractError("evidence_task_required", "Create an evidence task before researching.")
        by_id = {item.item_id: item for item in ledger.items}
        for item_id in ids:
            item = by_id.get(item_id)
            if item is None:
                raise ResearchContractError("evidence_task_unknown", f"The evidence task {item_id} is unknown.")
            if item.kind != "evidence_task" or item.status != "open":
                raise ResearchContractError("evidence_task_not_open", f"The evidence task {item_id} is not open.")
        return ids

    def validate_model_call(
        self,
        name: str,
        arguments: Mapping[str, Any],
    ) -> dict[str, Any] | None:
        """Return model-facing correction output before reserving evidence budget."""

        if name in _VISUAL_TOOL_NAMES | {"record_visual_findings"} and not self.vision:
            return _error_result(
                "research",
                "visual_capability_disabled" if name in _VISUAL_TOOL_NAMES else "capability_not_available",
                "Visual research tools are disabled for the active model profile.",
            )
        try:
            self._validate_model_fields(name, arguments)
            self._objective(arguments)
            if name in {
                "search",
                "continue_result",
                "inspect",
                "read_text",
                "locate_page",
                "view_page",
                "view_asset",
                "record_visual_findings",
            }:
                self.validate_evidence_tasks(arguments)
        except ResearchContractError as exc:
            return self.correction_result(name, arguments, exc)
        return None

    def _validate_model_fields(self, name: str, arguments: Mapping[str, Any]) -> None:
        schema = next((item for item in self.schemas() if item["name"] == name), None)
        if schema is None:
            return
        properties = schema["parameters"]["properties"]
        unknown = sorted(set(arguments) - set(properties) - {"call_id"})
        if unknown:
            raise ResearchContractError(
                "invalid_model_output",
                f"{name} received unsupported fields: {', '.join(unknown)}.",
                status="error",
            )

    def execute(self, name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        correction = self.validate_model_call(name, arguments)
        if correction is not None:
            return correction
        objective = self._objective(arguments)
        if name in _VISUAL_TOOL_NAMES | {"record_visual_findings"} and not self.vision:
            code = "visual_capability_disabled" if name in _VISUAL_TOOL_NAMES else "capability_not_available"
            return _error_result(objective, code, "Visual research tools are disabled for the active model profile.")
        method = getattr(self, name, None)
        if method is None or not callable(method):
            return self.correction_result(
                name,
                arguments,
                ResearchContractError(
                    "unknown_tool",
                    f"Unknown research tool: {name}.",
                    status="error",
                ),
            )
        canonical = self._canonical_action(name, arguments)
        if canonical is not None and canonical in self.context.executed_tool_calls and name != "search":
            return self.correction_result(
                name,
                arguments,
                ResearchContractError(
                    "duplicate_tool_call",
                    "The same research action has already been completed. Choose another current target.",
                ),
            )
        before_handles = {item.handle_id for item in self.context.handles.items.values() if item.active}
        before_observations = set(self.context.observations.items)
        try:
            raw = dict(method(arguments))
        except ResearchContractError as exc:
            if exc.code == "stale_revision":
                self.context.invalidate_revision_state()
                raise
            return self.correction_result(name, arguments, exc)
        except Exception as exc:
            code = getattr(exc, "code", "internal_error")
            message = getattr(exc, "public_message", "The research tool could not complete safely.")
            retryable = bool(getattr(exc, "retryable", True))
            if code == "stale_revision":
                raise ResearchContractError("stale_revision", str(message), status="error") from exc
            if code not in {
                "pageindex_unavailable",
                "invalid_model_output",
                "internal_error",
                "invalid_continuation",
                "continuation_consumed",
                "duplicate_without_progress",
                "invalid_evidence_reference",
                "evidence_task_required",
                "evidence_task_unknown",
                "evidence_task_not_open",
                "evidence_task_link_missing",
                "scope_violation",
                "capability_not_available",
            }:
                code = "internal_error"
            return _error_result(objective, code, str(message), status="error", retryable=retryable)

        navigation = raw.get("navigation")
        navigation_values = [item for item in navigation if isinstance(item, Mapping)] if isinstance(navigation, list) else []
        new_navigation = self.context.register_navigation(navigation_values)
        after_handles = {item.handle_id for item in self.context.handles.items.values() if item.active}
        new_handles = len(after_handles - before_handles)
        new_observations = len(set(self.context.observations.items) - before_observations)
        new_state_changes = 1 if raw.get("state_changed") is True else 0
        has_navigation = new_navigation > 0 or new_handles > 0
        has_evidence = new_observations > 0
        effect_kind = "mixed" if has_navigation and has_evidence else "evidence" if has_evidence else "navigation" if has_navigation else "control" if new_state_changes else "none"
        effect = ToolEffect(
            kind=effect_kind,
            new_navigation=new_navigation,
            new_actionable_handles=new_handles,
            new_observations=new_observations,
            new_state_changes=new_state_changes,
        )
        if raw.get("status") == "progress" and effect.kind == "none":
            raw["status"] = "no_match"
        raw["effect"] = effect.model_dump(mode="json")
        try:
            result = as_tool_result(raw).model_dump(mode="json")
        except ValueError as exc:
            raise ResearchContractError("internal_error", "The research tool returned an invalid state delta.", status="error", retryable=False) from exc
        if not self.formal:
            for key in ("call_id", "tool_name", "result_set_id", "state_changed", "state_events"):
                result.pop(key, None)
        error = result.get("error")
        warnings = result.get("warnings")
        has_retryable_warning = isinstance(warnings, list) and any(isinstance(item, Mapping) and item.get("retryable") for item in warnings)
        if canonical is not None and not (isinstance(error, Mapping) and bool(error.get("retryable"))) and not has_retryable_warning:
            self.context.executed_tool_calls.add(canonical)
        return result

    @staticmethod
    def _objective(arguments: Mapping[str, Any]) -> str:
        value = arguments.get("objective")
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > _MAX_OBJECTIVE_LENGTH:
            raise ResearchContractError("invalid_model_output", "Every research tool requires a short objective.", status="error")
        if any(ord(char) < 32 for char in value):
            raise ResearchContractError("invalid_model_output", "The research objective contains invalid characters.", status="error")
        return value.strip()

    def _doc_id(self, arguments: Mapping[str, Any]) -> str:
        value = arguments.get("doc_id")
        if isinstance(value, str) and value.strip():
            selected = value.strip()
            if selected not in self.context.scope_document_ids:
                raise ResearchContractError("scope_violation", "The document is outside the frozen document scope.")
            return selected
        raise ResearchContractError(
            "document_ambiguous",
            "Select an active doc_id before reading this coordinate.",
        )

    def _ref(self, arguments: Mapping[str, Any], *, doc_id: str | None = None, **locator: Any) -> dict[str, Any]:
        selected_doc = doc_id or self._doc_id(arguments)
        physical_page = locator.get("physical_page")
        document = self.context.documents_by_id.get(selected_doc)
        if isinstance(physical_page, int) and physical_page < 1:
            raise ResearchContractError("page_unavailable", "The requested physical page is unavailable.")
        if isinstance(physical_page, int) and document is not None and document.page_count is not None and physical_page > document.page_count:
            raise ResearchContractError("page_unavailable", "The requested physical page is unavailable.")
        ref = {
            "doc_id": selected_doc,
            "document_revision": self.context.document_revision(selected_doc),
        }
        ref.update({key: value for key, value in locator.items() if value is not None})
        return self.context.refs.accept(ref)

    def _handles(self, arguments: Mapping[str, Any]) -> list[str]:
        values = arguments.get("handles")
        if values is None:
            return []
        limit = min(_MAX_BATCH_ITEMS, self.context.request.limits.max_batch_items)
        if not isinstance(values, list) or not values or len(values) > limit or any(not isinstance(item, str) or not item.strip() for item in values):
            raise ResearchContractError("invalid_model_output", "handles must contain one to three opaque handles.", status="error")
        return values

    def _new_handle(
        self,
        kind: str,
        ref: Mapping[str, Any],
        objective: str,
        *,
        uses: int = 2,
        operation: str | None = None,
        continuation_refs: Sequence[Mapping[str, Any]] = (),
    ) -> HandleRecord:
        handle, _created = self.context.handles.create_or_reuse(
            kind=kind,
            ref=ref,
            objective=objective,
            created_action=self.context.budget.tool_calls,
            operation=operation,
            remaining_uses=uses,
            continuation_refs=continuation_refs,
        )
        if "physical_page" in ref:
            self.context.page_refs[handle.handle_id] = dict(ref)
        if "asset_id" in ref:
            self.context.asset_refs[handle.handle_id] = dict(ref)
        return handle

    @staticmethod
    def _handle_view(handle: HandleRecord) -> dict[str, Any]:
        return {"handle": handle.handle_id, "kind": handle.kind, "ref": _model_ref(handle.ref), "remaining_uses": handle.remaining_uses}

    @staticmethod
    def _unique_handles(handles: Sequence[HandleRecord]) -> list[HandleRecord]:
        seen: set[str] = set()
        unique: list[HandleRecord] = []
        for handle in handles:
            if handle.handle_id in seen:
                continue
            seen.add(handle.handle_id)
            unique.append(handle)
        return unique

    def _description(self, value: object) -> str:
        limit = self.context.request.limits.max_description_chars
        return str(value or "")[:limit]

    def _batch_items(self, values: Sequence[object], expected: int) -> list[_BatchOutcome]:
        outcomes: dict[int, _BatchOutcome] = {}
        for position, raw in enumerate(values):
            input_index = position
            value: Mapping[str, Any] | None = None
            error: dict[str, Any] | None = None
            if isinstance(raw, PublicFailure):
                error = {"code": raw.failure_code, "message": raw.public_message, "retryable": raw.retryable}
            elif isinstance(raw, Mapping) and ("value" in raw or "error" in raw) and isinstance(raw.get("input_index"), int):
                input_index = int(raw["input_index"])
                if isinstance(raw.get("value"), Mapping):
                    value = dict(raw["value"])
                elif isinstance(raw.get("error"), Mapping):
                    error = {str(key): item for key, item in raw["error"].items() if isinstance(key, str)}
            elif isinstance(raw, Mapping):
                value = dict(raw)
            else:
                error = {"code": "internal_error", "message": "PageIndex returned an invalid item.", "retryable": False}
            if input_index < 0 or input_index >= expected or input_index in outcomes:
                raise ResearchContractError("internal_error", "PageIndex returned invalid batch indexes.", status="error")
            outcomes[input_index] = _BatchOutcome(input_index, value, error)
        for input_index in range(expected):
            outcomes.setdefault(input_index, _BatchOutcome(input_index, error={"code": "internal_error", "message": "PageIndex returned an incomplete batch item.", "retryable": False}))
        return [outcomes[index] for index in range(expected)]

    @staticmethod
    def _warnings(outcomes: Sequence[_BatchOutcome]) -> list[dict[str, Any]]:
        warnings: list[dict[str, Any]] = []
        for item in outcomes:
            if item.error:
                warning = _public_warning(item.error, input_index=item.input_index)
                if warning:
                    warnings.append(warning)
        return warnings

    def _commit(self, record: HandleRecord, operation: str, outcome: _BatchOutcome) -> None:
        if outcome.retryable:
            return
        if record.handle_id not in self.context.handles.items:
            return
        self.context.handles.commit(record.handle_id, operation=operation, terminal=bool(outcome.error))

    def _validate_selectors(self, arguments: Mapping[str, Any], name: str) -> list[str]:
        handles_provided = arguments.get("handles") is not None
        handles = self._handles(arguments) if handles_provided else []
        natural: list[bool]
        natural_names: list[str]
        if name == "inspect":
            natural = [
                arguments.get("node_id") is not None,
                # ``doc_id`` is a required nullable schema field. Providers may
                # echo it with a handle, where it is metadata rather than a
                # second locator.
                arguments.get("node_id") is None and (not handles_provided),
            ]
            natural_names = ["doc_id+node_id", "document target"]
        elif name == "read_text":
            natural = [arguments.get("node_id") is not None, arguments.get("physical_page") is not None, arguments.get("start_line") is not None or arguments.get("end_line") is not None]
            natural_names = ["doc_id+node_id", "doc_id+physical_page", "doc_id+start_line+end_line"]
            if natural[2] and not (arguments.get("start_line") is not None and arguments.get("end_line") is not None):
                raise ResearchContractError("invalid_model_output", "read_text requires both start_line and end_line.", status="error")
        elif name in {"locate_page", "view_page"}:
            natural = [arguments.get("physical_page") is not None]
            natural_names = ["doc_id+physical_page"]
        elif name == "view_asset":
            natural = [arguments.get("asset_id") is not None]
            natural_names = ["doc_id+asset_id"]
        else:
            natural = []
            natural_names = []
        if handles_provided and (not handles or any(natural)):
            supplied = ["handles"]
            supplied.extend(label for flag, label in zip(natural, natural_names, strict=True) if flag)
            raise ResearchContractError(
                "invalid_model_output",
                f"{name} requires exactly one locator form; received {', '.join(supplied)}. Use handles alone or one natural form ({'; '.join(natural_names)}), and set unused fields to null.",
                status="error",
            )
        if not handles_provided and sum(natural) != 1:
            raise ResearchContractError(
                "invalid_model_output",
                f"{name} requires exactly one natural locator form: {', '.join(natural_names)}.",
                status="error",
            )
        return handles

    def _canonical_action(self, name: str, arguments: Mapping[str, Any]) -> tuple[object, ...] | None:
        try:
            if name == "search":
                bm25_query = arguments.get("bm25_query")
                semantic_query = arguments.get("semantic_query")
                if (
                    isinstance(bm25_query, str)
                    and bm25_query.strip()
                    and isinstance(semantic_query, str)
                    and semantic_query.strip()
                ):
                    return (
                        name,
                        bm25_query.strip(),
                        semantic_query.strip(),
                        tuple(self._effective_search_doc_ids(arguments)),
                    )
                return None
            handles = self._validate_selectors(arguments, name) if name != "search" else []
            if handles:
                records = self.context.handles.resolve_many(handles)
                refs = tuple((record.kind, tuple(sorted(_model_ref(record.ref).items()))) for record in records)
                return (name, refs, arguments.get("physical_page"), arguments.get("start_line"), arguments.get("end_line"))
            if name == "inspect":
                if arguments.get("node_id") is not None:
                    ref = self._ref(arguments, node_id=str(arguments.get("node_id")))
                else:
                    ref = self._ref(arguments)
            elif name == "read_text":
                if arguments.get("node_id") is not None:
                    ref = self._ref(arguments, node_id=str(arguments.get("node_id")))
                elif arguments.get("physical_page") is not None:
                    ref = self._ref(arguments, physical_page=arguments.get("physical_page"))
                else:
                    ref = self._ref(arguments, start_line=arguments.get("start_line"), end_line=arguments.get("end_line"))
            elif name in {"locate_page", "view_page"}:
                ref = self._ref(arguments, physical_page=arguments.get("physical_page"))
            elif name == "view_asset":
                ref = self._ref(arguments, asset_id=arguments.get("asset_id"))
            else:
                return None
            return (name, tuple(sorted(_model_ref(ref).items())))
        except ResearchContractError:
            return None

    def logical_operation_key(self, name: str, arguments: Mapping[str, Any]) -> str | None:
        """Return a transport-independent key for evidence budget accounting."""
        canonical = self._canonical_action(name, arguments)
        if canonical is None:
            return None
        return json.dumps(canonical, ensure_ascii=True, sort_keys=True, separators=(",", ":"), default=str)

    def search(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        objective = self._objective(arguments)
        bm25_query = arguments.get("bm25_query")
        semantic_query = arguments.get("semantic_query")
        if not isinstance(bm25_query, str) or not bm25_query.strip():
            raise ResearchContractError(
                "invalid_model_output",
                "search requires a non-empty bm25_query.",
                status="error",
            )
        if not isinstance(semantic_query, str) or not semantic_query.strip():
            raise ResearchContractError(
                "invalid_model_output",
                "search requires a non-empty semantic_query.",
                status="error",
            )
        effective_doc_ids = self._effective_search_doc_ids(arguments)
        existing = self.context.find_result_set(
            bm25_query,
            semantic_query,
            effective_doc_ids,
        )
        if existing is not None:
            return ToolResult(
                objective=objective,
                status="no_match",
                result_set_id=existing.search_result_set_id,
                warnings=[{"code": "duplicate_without_progress", "message": "This normalized query pair already has a local result set.", "retryable": False}],
            ).model_dump(mode="json")
        payload = self.view.search(
            bm25_query.strip(),
            semantic_query.strip(),
            effective_doc_ids,
        )
        raw_hits = payload.get("node_hits", [])
        document_hits = payload.get("document_hits", [])
        if not isinstance(raw_hits, list) or not isinstance(document_hits, list):
            raise ResearchContractError("internal_error", "PageIndex returned invalid search navigation.", status="error")
        result_set, created = self.context.create_result_set(
            source_call_id=str(arguments.get("call_id", "search")),
            bm25_query=bm25_query.strip(),
            semantic_query=semantic_query.strip(),
            objective=objective,
            payload=payload,
            effective_document_ids=effective_doc_ids,
        )
        return self._expose_result_page(result_set, objective=objective, start=0)

    def _expose_result_page(self, result_set: SearchResultSet, *, objective: str, start: int) -> dict[str, Any]:
        page_size = result_set.visible_page_size or min(_MAX_CANDIDATE_HANDLES, max(1, result_set.total_hits))
        hits, next_position = result_set.hits_after(start, page_size)
        handles: list[HandleRecord] = []
        navigation: list[dict[str, Any]] = []
        if start == 0:
            navigation.extend(
                {
                    "kind": "document_match",
                    **{
                        key: value
                        for key, value in dict(item).items()
                        if key in {"doc_id", "document_name", "rank", "match_level"}
                    },
                }
                for item in result_set.document_matches
            )
        for hit in hits:
            doc_id = hit.get("doc_id")
            revision = hit.get("document_revision")
            node_id = hit.get("node_id")
            if not isinstance(doc_id, str) or not isinstance(revision, str) or not isinstance(node_id, str):
                continue
            backend_ref = self.context.refs.accept(
                {"doc_id": doc_id, "document_revision": revision}
            )
            ref = {**backend_ref, "node_id": node_id}
            kind = "candidate"
            nav_kind = "candidate"
            handle = self._new_handle(kind, ref, objective, uses=1)
            handles.append(handle)
            navigation.append({"kind": nav_kind, "handle": handle.handle_id, "ref": _model_ref(ref), "match_level": str(hit.get("match_level", "node")), "rank": hit.get("rank")})
        exposed_count = start + len(hits)
        if result_set.exposed_node_count < exposed_count:
            self.context.result_sets[result_set.search_result_set_id] = result_set.model_copy(
                update={"exposed_node_count": exposed_count}
            )
        continuation = None
        if next_position is not None and self.context.continuations is not None:
            record = self.context.continuations.issue(
                source_kind="search_result_set",
                source_id=result_set.search_result_set_id,
                next_position=next_position,
                payload={"page_size": page_size},
            )
            continuation = Continuation(
                kind="search_result_set",
                remaining=max(0, len(result_set.ordered_node_hits) - next_position),
                handle=record.continuation_id,
                continuation_id=record.continuation_id,
            )
        navigation.append({
            "kind": "search_summary",
            "search_result_set_id": result_set.search_result_set_id,
            "document_match_count": result_set.document_match_count,
            "node_candidate_count": len(result_set.ordered_node_hits),
            "visible_top_k": result_set.visible_page_size,
            "exposed_count": exposed_count,
            "effective_document_ids": list(result_set.effective_document_ids),
        })
        self.context.replay.append(
            "SearchResultPageExposed",
            search_result_set_id=result_set.search_result_set_id,
            start=start,
            count=len(hits),
        )
        return ToolResult(
            objective=objective,
            status="progress" if handles else "no_match",
            result_set_id=result_set.search_result_set_id,
            handles=[self._handle_view(item) for item in handles],
            navigation=navigation,
            continuation=continuation,
            warnings=[dict(item) for item in result_set.warnings][-3:],
        ).model_dump(mode="json")

    def _effective_search_doc_ids(self, arguments: Mapping[str, Any]) -> list[str]:
        raw = arguments.get("doc_ids")
        scope = self.context.scope_document_ids
        if raw is None:
            return list(scope)
        if not isinstance(raw, list):
            raise ResearchContractError(
                "invalid_model_output",
                "search doc_ids must be null or a list of frozen scope document IDs.",
                status="error",
            )
        if not raw:
            raise ResearchContractError(
                "invalid_model_output",
                "search doc_ids cannot be empty; use null or omit it for the full frozen scope.",
                status="error",
            )
        if any(not isinstance(item, str) or not item.strip() for item in raw):
            raise ResearchContractError(
                "invalid_model_output",
                "search doc_ids must contain non-empty strings.",
                status="error",
            )
        ids = [item.strip() for item in raw]
        if len(ids) != len(set(ids)):
            raise ResearchContractError(
                "invalid_model_output",
                "search doc_ids must not contain duplicates.",
                status="error",
            )
        allowed = set(scope)
        if any(item not in allowed for item in ids):
            raise ResearchContractError(
                "invalid_model_output",
                "search doc_ids must be a subset of the frozen document scope.",
                status="error",
            )
        return [doc_id for doc_id in scope if doc_id in set(ids)]

    def continue_result(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        objective = self._objective(arguments)
        continuation_id = arguments.get("continuation_id")
        if not isinstance(continuation_id, str) or not continuation_id.strip():
            raise ResearchContractError("invalid_continuation", "continue_result requires a continuation_id.")
        if self.context.continuations is None:
            raise ResearchContractError("invalid_continuation", "This turn has no continuation registry.")
        record = self.context.continuations.consume(
            continuation_id.strip(),
            turn_id=self.context.request.turn_id,
            revision_fingerprint=self.context.scope_fingerprint,
        )
        if record.source_kind == "search_result_set":
            result_set = self.context.result_sets.get(record.source_id)
            if result_set is None:
                raise ResearchContractError("invalid_continuation", "The source result set is unavailable.")
            return self._expose_result_page(
                result_set,
                objective=objective,
                start=record.next_position,
            )
        if record.source_kind == "pageindex":
            ref = record.payload.get("ref")
            cursor = record.payload.get("cursor")
            limit = record.payload.get("limit")
            if (
                not isinstance(ref, Mapping)
                or not isinstance(cursor, str)
                or not cursor
                or not isinstance(limit, int)
                or not 1 <= limit <= _MAX_GUIDE_LIMIT
            ):
                raise ResearchContractError(
                    "internal_error",
                    "The system-issued continuation payload is invalid.",
                    status="error",
                )
            accepted_ref = self.context.refs.accept(ref)
            navigation, handles, continuation = self._guide_page(
                accepted_ref,
                objective,
                cursor=cursor,
                limit=limit,
            )
            return ToolResult(
                objective=objective,
                status="progress" if navigation or handles else "no_match",
                handles=[self._handle_view(item) for item in self._unique_handles(handles)],
                navigation=navigation,
                continuation=continuation,
            ).model_dump(mode="json")
        raise ResearchContractError(
            "invalid_continuation",
            "The continuation source is unsupported.",
        )

    def manage_research_ledger(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        objective = self._objective(arguments)
        try:
            payload_data = dict(arguments)
            payload_data.pop("call_id", None)
            payload = ManageResearchLedgerArguments.model_validate(payload_data)
        except Exception as exc:
            raise ResearchContractError(
                "invalid_model_output",
                "Ledger operations require action, new_items and updates with the unused collection set to an empty array.",
                status="error",
            ) from exc
        for update in payload.updates:
            self._validate_ledger_update(update)
        if payload.action == "create":
            ledger = self.context.control.create_ledger(payload.new_items)
        elif payload.action == "add":
            ledger = self.context.control.add_items(payload.new_items)
        else:
            ledger = self.context.control.update_items(payload.updates)
        event = ledger.audit_events[-1]
        replay_event = self.context.replay.append(
            "ResearchLedgerUpdated",
            ledger_id=ledger.ledger_id,
            version=ledger.version,
            item_ids=[item.item_id for item in ledger.items],
            audit_event=event.model_dump(mode="json"),
        )
        return ToolResult(
            objective=objective,
            status="progress",
            state_changed=True,
            state_events=[replay_event, {"kind": "authoritative_ledger", "ledger": ledger.model_dump(mode="json")}],
            navigation=[
                {
                    "kind": "research_ledger",
                    "ledger_id": ledger.ledger_id,
                    "version": ledger.version,
                    "item_ids": [item.item_id for item in ledger.items],
                }
            ],
        ).model_dump(mode="json")

    def _validate_ledger_update(self, update: LedgerUpdate) -> None:
        ledger = self.context.control.ledger
        if ledger is None:
            raise ResearchContractError("ledger_required", "Create a Ledger before updating an item.", status="error")
        item = next((value for value in ledger.items if value.item_id == update.item_id), None)
        if item is None:
            raise ResearchContractError("evidence_task_unknown", "The Ledger item is unknown.", status="error")
        allowed_statuses = (
            ("satisfied", "unsatisfied", "cancelled")
            if item.kind == "response_requirement"
            else ("supported", "conflicted", "insufficient", "blocked", "cancelled")
        )
        if update.status not in allowed_statuses:
            allowed = ", ".join(allowed_statuses)
            raise ResearchContractError(
                "invalid_ledger_revision",
                f"{item.item_id} is a {item.kind}; status {update.status!r} is invalid. Allowed statuses: {allowed}.",
                status="error",
            )
        if item.kind == "response_requirement" and (update.evidence_ids or update.history_citation_refs):
            raise ResearchContractError("invalid_evidence_reference", "Response requirements cannot carry evidence references.", status="error")
        if item.kind == "response_requirement" and update.status == "satisfied" and update.reason.strip():
            raise ResearchContractError("invalid_ledger_revision", "Satisfied response requirements must leave reason empty.", status="error")
        if update.status in {"unsatisfied", "insufficient", "blocked", "cancelled"} and not update.reason.strip():
            raise ResearchContractError("invalid_ledger_revision", f"{item.item_id} status {update.status!r} requires a non-empty reason.", status="error")
        if item.kind == "evidence_task" and update.status in {"supported", "conflicted"} and not (update.evidence_ids or update.history_citation_refs):
            raise ResearchContractError("invalid_evidence_reference", "Supported and conflicted evidence tasks require evidence.", status="error")
        for evidence_id in update.evidence_ids:
            observation = self.context.observations.items.get(evidence_id)
            if observation is None:
                raise ResearchContractError("invalid_evidence_reference", "The Observation does not exist.", status="error")
            if observation.source_kind not in {"markdown_lines", "pdf_page", "visual_finding"}:
                raise ResearchContractError("invalid_evidence_reference", "Only text or visual findings can be linked as evidence.", status="error")
            if not any(link.get("observation_id") == evidence_id and link.get("evidence_task_id") == update.item_id for link in self.context.evidence_links):
                raise ResearchContractError("evidence_task_link_missing", "The Observation is not linked to this evidence task.", status="error")
            self.context.refs.accept(observation.source_ref)
        for reference in update.history_citation_refs:
            self.context.history_citation(reference.source_turn_id, reference.citation_id)

    def _guide_page(
        self,
        ref: Mapping[str, Any],
        objective: str,
        *,
        cursor: str | None,
        limit: int,
    ) -> tuple[list[dict[str, Any]], list[HandleRecord], Continuation | None]:
        guide = self.view.node_guide(ref, cursor=cursor, limit=limit)
        navigation: list[dict[str, Any]] = []
        handles: list[HandleRecord] = []
        if not isinstance(guide, Mapping) or not guide:
            return navigation, handles, None

        for relationship in ("parent", "node"):
            item = guide.get(relationship)
            if isinstance(item, Mapping) and isinstance(item.get("node_id"), str):
                item_ref = {**ref, "node_id": item["node_id"]}
                handle = self._new_handle("node", item_ref, objective, uses=3)
                handles.append(handle)
                navigation.append(
                    {
                        "kind": relationship,
                        "handle": handle.handle_id,
                        "ref": _model_ref(item_ref),
                        "summary": self._description(item.get("summary", "")),
                    }
                )
        children = guide.get("children")
        if isinstance(children, list):
            for item in children[:limit]:
                if not isinstance(item, Mapping) or not isinstance(item.get("node_id"), str):
                    continue
                item_ref = {**ref, "node_id": item["node_id"]}
                handle = self._new_handle("node", item_ref, objective, uses=3)
                handles.append(handle)
                navigation.append(
                    {
                        "kind": "child",
                        "handle": handle.handle_id,
                        "ref": _model_ref(item_ref),
                        "summary": self._description(item.get("summary", "")),
                    }
                )

        continuation = None
        next_cursor = guide.get("next_cursor")
        if (
            isinstance(next_cursor, str)
            and next_cursor
            and self.context.continuations is not None
        ):
            record = self.context.continuations.issue(
                source_kind="pageindex",
                source_id=str(ref.get("node_id", "node_guide")),
                next_position=0,
                payload={"ref": dict(ref), "cursor": next_cursor, "limit": limit},
            )
            navigation.append(
                {
                    "kind": "guide_continuation",
                    "continuation_id": record.continuation_id,
                    "remaining": 1,
                }
            )
            continuation = Continuation(
                kind="node_guide",
                remaining=1,
                handle=record.continuation_id,
                continuation_id=record.continuation_id,
            )
        return navigation, handles, continuation

    def _inspect_node_records(
        self,
        records: Sequence[HandleRecord],
        objective: str,
    ) -> dict[str, Any]:
        refs = [dict(record.ref) for record in records]
        outcomes = self._batch_items(self.view.node_descriptors(refs), len(refs))
        warnings = self._warnings(outcomes)
        navigation: list[dict[str, Any]] = []
        new_handles: list[HandleRecord] = []
        continuation = None
        guide_limit = min(_MAX_GUIDE_LIMIT, self.context.request.limits.max_batch_items)
        for record, outcome, ref in zip(records, outcomes, refs, strict=True):
            if not outcome.ok or outcome.value is None:
                self._commit(record, "inspect", outcome)
                continue
            value = outcome.value
            item_navigation: list[dict[str, Any]] = [{"kind": "descriptor", "input_index": outcome.input_index, "ref": _model_ref(ref), "summary": self._description(value.get("summary", ""))}]
            pending_handles: list[HandleRecord] = []
            current = self._new_handle("node", ref, objective, uses=3)
            pending_handles.append(current)
            guide_navigation, guide_handles, guide_continuation = self._guide_page(
                ref,
                objective,
                cursor=None,
                limit=guide_limit,
            )
            item_navigation.extend(guide_navigation)
            pending_handles.extend(guide_handles)
            if continuation is None and guide_continuation is not None:
                continuation = guide_continuation
            for visual in value.get("visual_items", []) if isinstance(value.get("visual_items"), list) else []:
                if not isinstance(visual, Mapping):
                    continue
                page = visual.get("physical_page", visual.get("page"))
                if isinstance(page, int):
                    page_ref = self._ref({"doc_id": ref["doc_id"]}, doc_id=str(ref["doc_id"]), physical_page=page)
                    pending_handles.append(self._new_handle("page", page_ref, objective))
                if isinstance(visual.get("asset_id"), str):
                    asset_ref = self._ref({"doc_id": ref["doc_id"]}, doc_id=str(ref["doc_id"]), asset_id=visual["asset_id"])
                    pending_handles.append(self._new_handle("asset", asset_ref, objective))
            navigation.extend(item_navigation)
            new_handles.extend(pending_handles)
            self._commit(record, "inspect", outcome)
        return ToolResult(
            objective=objective,
            status="progress" if navigation or new_handles else "no_match",
            handles=[self._handle_view(item) for item in self._unique_handles(new_handles)],
            navigation=navigation,
            continuation=continuation,
            warnings=warnings[-3:],
        ).model_dump(mode="json")

    def _inspect_document(self, ref: Mapping[str, Any], objective: str, budget: int, record: HandleRecord | None = None) -> dict[str, Any]:
        value = self.view.document_tree(ref, budget)
        navigation: list[dict[str, Any]] = [{"kind": "tree", "ref": _model_ref(ref), "tree": value}]
        new_handles: list[HandleRecord] = []
        roots = value.get("root_nodes") if isinstance(value, Mapping) else None
        if isinstance(value, Mapping) and value.get("requires_navigation") and not isinstance(roots, list):
            roots_payload = self.view.tree_roots(ref, limit=min(_MAX_GUIDE_LIMIT, self.context.request.limits.max_batch_items))
            root_ids = roots_payload.get("root_node_ids", []) if isinstance(roots_payload, Mapping) else []
            roots = [{"node_id": item, "summary": "", "has_children": True} for item in root_ids if isinstance(item, str)]
        if not isinstance(roots, list) and isinstance(value, Mapping) and isinstance(value.get("tree"), Mapping):
            tree = value["tree"]
            candidate_roots = tree.get("root_nodes", tree.get("nodes", []))
            roots = candidate_roots if isinstance(candidate_roots, list) else [tree] if isinstance(tree.get("node_id"), str) else []
        if isinstance(roots, list):
            for root in roots[:_MAX_CANDIDATE_HANDLES]:
                if not isinstance(root, Mapping) or not isinstance(root.get("node_id"), str):
                    continue
                node_ref = {**ref, "node_id": root["node_id"]}
                handle = self._new_handle("node", node_ref, objective, uses=3)
                new_handles.append(handle)
                navigation.append({"kind": "root", "handle": handle.handle_id, "ref": _model_ref(node_ref), "summary": self._description(root.get("summary", "")), "has_children": bool(root.get("has_children"))})
        if record is not None:
            self._commit(record, "inspect", _BatchOutcome(0, value=value))
        return ToolResult(objective=objective, status="progress", handles=[self._handle_view(item) for item in new_handles], navigation=navigation).model_dump(mode="json")

    def inspect(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        objective = self._objective(arguments)
        handles = self._validate_selectors(arguments, "inspect")
        budget = _MAX_TREE_TOKEN_BUDGET
        if handles:
            records = self.context.handles.resolve_many(handles, expected_kinds={"candidate", "node", "document"})
            kinds = {record.kind for record in records}
            if kinds == {"document"}:
                values = [self._inspect_document(record.ref, objective, budget, record) for record in records]
                merged_navigation = [item for value in values for item in value.get("navigation", [])]
                merged_handles = [item for value in values for item in value.get("handles", [])]
                return ToolResult(objective=objective, status="progress", handles=merged_handles, navigation=merged_navigation).model_dump(mode="json")
            if "document" in kinds:
                raise ResearchContractError("invalid_model_output", "inspect cannot mix document and node handles.", status="error")
            return self._inspect_node_records(records, objective)
        if arguments.get("node_id") is not None:
            ref = self._ref(arguments, node_id=str(arguments.get("node_id")).strip())
            return self._inspect_node_records(
                [HandleRecord("direct", "node", ref, objective, self.context.budget.tool_calls, 1)],
                objective,
            )
        ref = self._ref(arguments)
        return self._inspect_document(ref, objective, budget)

    def _split_line_ref(self, ref: Mapping[str, Any]) -> list[dict[str, Any]]:
        start = ref.get("start_line")
        end = ref.get("end_line")
        if not isinstance(start, int) or not isinstance(end, int) or start < 1 or end < start:
            raise ResearchContractError("invalid_model_output", "The line range is invalid.", status="error")
        return [{**dict(ref), "start_line": cursor, "end_line": min(cursor + _MAX_LINE_CHUNK - 1, end)} for cursor in range(start, end + 1, _MAX_LINE_CHUNK)]

    def _add_text_observation(
        self,
        *,
        source_kind: str,
        source_ref: Mapping[str, Any],
        value: Mapping[str, Any],
        objective: str,
        metadata: Mapping[str, Any] | None = None,
    ) -> tuple[list[dict[str, Any]], bool]:
        ref = self.context.refs.accept(source_ref)
        text = value.get("text", "")
        if not isinstance(text, str) or not text.strip():
            return [], False
        # The backend result is already bounded by the exact evidence ref.
        # Never truncate here because the citation would then claim more than
        # the model actually received.  Chunking belongs to the continuation
        # contract, not to a silent projection.
        limit = int(getattr(self.context.request.limits, "max_observation_chars", 12_000))
        chunks = [text[index : index + limit] for index in range(0, len(text), limit)]
        observations: list[dict[str, Any]] = []
        created = False
        for part_index, visible in enumerate(chunks, start=1):
            part_ref = {**dict(ref), "part_index": part_index, "part_count": len(chunks)}
            meta = {"objective": objective, "truncated": False, "part_index": part_index, "part_count": len(chunks), "coverage": {"visible_chars": len(visible), "total_chars": len(text)}, **dict(metadata or {})}
            added: ObservationAdd = self.context.observations.add(
                source_kind=source_kind,
                source_ref=part_ref,
                text=visible,
                document_name=self.context.document_name(str(ref["doc_id"])),
                metadata=meta,
            )
            if not added.created:
                continue
            created = True
            observation = added.observation
            observations.append({
                "observation_id": observation.observation_id,
                "source_kind": observation.source_kind,
                "text": observation.text,
                "source_ref": _model_ref(observation.source_ref),
                "metadata": observation.metadata,
            })
        return observations, created

    def _read_line_refs(self, refs: Sequence[Mapping[str, Any]], objective: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[_BatchOutcome]]:
        outcomes = self._batch_items(self.view.evidence_lines(refs), len(refs))
        observations: list[dict[str, Any]] = []
        for outcome, requested in zip(outcomes, refs, strict=True):
            if not outcome.ok or outcome.value is None:
                continue
            ref = outcome.value.get("line_range_ref", requested)
            if isinstance(ref, Mapping):
                items, _created = self._add_text_observation(source_kind="markdown_lines", source_ref=ref, value=outcome.value, objective=objective, metadata={"coverage": {"start_line": ref.get("start_line"), "end_line": ref.get("end_line")}})
                observations.extend(items)
        return observations, self._warnings(outcomes), outcomes

    def _read_page_refs(self, refs: Sequence[Mapping[str, Any]], objective: str, *, continuation: Sequence[Mapping[str, Any]] = ()) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[HandleRecord], Continuation | None, list[_BatchOutcome]]:
        outcomes = self._batch_items(self.view.parsed_pages(refs, include=("text", "blocks", "assets")), len(refs))
        observations: list[dict[str, Any]] = []
        handles: list[HandleRecord] = []
        for outcome, requested in zip(outcomes, refs, strict=True):
            if not outcome.ok or outcome.value is None:
                continue
            value = outcome.value
            ref = value.get("page_ref", requested)
            if not isinstance(ref, Mapping):
                continue
            items, _created = self._add_text_observation(source_kind="pdf_page", source_ref=ref, value=value, objective=objective, metadata={"coverage": {"physical_page": ref.get("physical_page")}})
            observations.extend(items)
            handles.append(self._new_handle("page", ref, objective))
            assets = value.get("asset_refs", value.get("extracted_asset_refs", []))
            if isinstance(assets, list):
                for asset in assets[:_MAX_BATCH_ITEMS]:
                    if isinstance(asset, Mapping) and isinstance(asset.get("asset_id"), str):
                        asset_ref = {"doc_id": ref.get("doc_id"), "document_revision": ref.get("document_revision"), "asset_id": asset["asset_id"]}
                        handles.append(self._new_handle("asset", asset_ref, objective))
        next_continuation = None
        if continuation:
            next_ref = dict(continuation[0])
            next_handle = self._new_handle("page", next_ref, objective, continuation_refs=continuation[1:])
            handles.append(next_handle)
            next_continuation = Continuation(kind="page", remaining=len(continuation), handle=next_handle.handle_id)
        return observations, self._warnings(outcomes), handles, next_continuation, outcomes

    def _read_line_chunks(self, chunks: Sequence[Mapping[str, Any]], objective: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], Continuation | None]:
        current = list(chunks[:_MAX_BATCH_ITEMS])
        remaining = list(chunks[_MAX_BATCH_ITEMS:])
        observations, warnings, _outcomes = self._read_line_refs(current, objective)
        continuation = None
        if remaining:
            handle = self._new_handle("line_range", remaining[0], objective, uses=1, continuation_refs=remaining[1:])
            continuation = Continuation(kind="line_range", remaining=len(remaining), handle=handle.handle_id)
        return observations, warnings, continuation

    def read_text(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        objective = self._objective(arguments)
        handles = self._validate_selectors(arguments, "read_text")
        if not handles and arguments.get("start_line") is not None:
            ref = self._ref(arguments, start_line=arguments.get("start_line"), end_line=arguments.get("end_line"))
            observations, warnings, continuation = self._read_line_chunks(self._split_line_ref(ref), objective)
            return ToolResult(objective=objective, status="progress" if observations or continuation else "no_match", handles=[self._handle_view(self.context.handles.items[continuation.handle])] if continuation else [], observations=observations, continuation=continuation, warnings=warnings[-3:]).model_dump(mode="json")
        if not handles and arguments.get("physical_page") is not None:
            ref = self._ref(arguments, physical_page=arguments.get("physical_page"))
            observations, warnings, page_handles, continuation, _outcomes = self._read_page_refs([ref], objective)
            return ToolResult(objective=objective, status="progress" if observations or page_handles else "no_match", handles=[self._handle_view(item) for item in page_handles], observations=observations, continuation=continuation, warnings=warnings[-3:]).model_dump(mode="json")
        if handles:
            records = self.context.handles.resolve_many(handles, expected_kinds={"page", "line_range", "candidate", "node", "asset"})
            kinds = {record.kind for record in records}
            if "asset" in kinds:
                raise ResearchContractError("handle_invalid", "An asset handle can only be used with view_asset.")
            if kinds <= {"page"}:
                refs = [dict(record.ref) for record in records]
                observations, warnings, page_handles, continuation, outcomes = self._read_page_refs(refs, objective, continuation=records[0].continuation_refs if len(records) == 1 else ())
                for record, outcome in zip(records, outcomes, strict=True):
                    self._commit(record, "read_text", outcome)
                return ToolResult(objective=objective, status="progress" if observations or page_handles else "no_match", handles=[self._handle_view(item) for item in page_handles], observations=observations, continuation=continuation, warnings=warnings[-3:]).model_dump(mode="json")
            if kinds <= {"line_range"}:
                refs = [dict(record.ref) for record in records]
                observations, warnings, outcomes = self._read_line_refs(refs, objective)
                next_continuation = None
                if len(records) == 1 and records[0].continuation_refs:
                    next_ref = records[0].continuation_refs[0]
                    next_handle = self._new_handle("line_range", next_ref, objective, uses=1, continuation_refs=records[0].continuation_refs[1:])
                    next_continuation = Continuation(kind="line_range", remaining=len(records[0].continuation_refs), handle=next_handle.handle_id)
                for record, outcome in zip(records, outcomes, strict=True):
                    self._commit(record, "read_text", outcome)
                return ToolResult(objective=objective, status="progress" if observations or next_continuation else "no_match", handles=[self._handle_view(self.context.handles.items[next_continuation.handle])] if next_continuation else [], observations=observations, continuation=next_continuation, warnings=warnings[-3:]).model_dump(mode="json")
        if handles:
            records = self.context.handles.resolve_many(handles, expected_kinds={"candidate", "node"})
        else:
            ref = self._ref(arguments, node_id=str(arguments.get("node_id")).strip())
            records = [HandleRecord("direct", "node", ref, objective, self.context.budget.tool_calls, 1)]
        refs = [dict(record.ref) for record in records]
        outcomes = self._batch_items(self.view.evidence_refs(refs), len(refs))
        warnings = self._warnings(outcomes)
        observations: list[dict[str, Any]] = []
        new_handles: list[HandleRecord] = []
        continuation: Continuation | None = None
        for record, outcome, base in zip(records, outcomes, refs, strict=True):
            if not outcome.ok or outcome.value is None:
                self._commit(record, "read_text", outcome)
                continue
            evidence = outcome.value
            line_range = evidence.get("line_range")
            if isinstance(line_range, Mapping):
                chunks = self._split_line_ref(line_range)
                line_obs, line_warnings, line_continuation = self._read_line_chunks(chunks, objective)
                observations.extend(line_obs)
                warnings.extend(line_warnings)
                if line_continuation is not None and continuation is None:
                    continuation = line_continuation
            pages = evidence.get("page_refs")
            if isinstance(pages, list):
                # Node evidence returns complete PageRefs. Do not merge the
                # node ref into them: /agent/evidence/pages rejects node_id.
                page_refs = [dict(page) for page in pages if isinstance(page, Mapping)]
                page_refs = list(dict.fromkeys(tuple(sorted(ref.items())) for ref in page_refs))
                page_refs = [dict(item) for item in page_refs]
                page_obs, page_warnings, page_items, page_continuation, _page_outcomes = self._read_page_refs(page_refs[:_MAX_BATCH_ITEMS], objective, continuation=page_refs[_MAX_BATCH_ITEMS:])
                observations.extend(page_obs)
                warnings.extend(page_warnings)
                new_handles.extend(page_items)
                if page_continuation is not None and continuation is None:
                    continuation = page_continuation
            assets = evidence.get("extracted_asset_refs")
            if isinstance(assets, list):
                for asset in assets[:_MAX_BATCH_ITEMS]:
                    if isinstance(asset, Mapping) and isinstance(asset.get("asset_id"), str):
                        asset_ref = {"doc_id": base.get("doc_id"), "document_revision": base.get("document_revision"), "asset_id": asset["asset_id"]}
                        new_handles.append(self._new_handle("asset", asset_ref, objective))
            self._commit(record, "read_text", outcome)
        return ToolResult(objective=objective, status="progress" if observations or new_handles or continuation else "no_match", handles=[self._handle_view(item) for item in new_handles], observations=observations, continuation=continuation, warnings=warnings[-3:]).model_dump(mode="json")

    def _page_refs_from_handles(self, arguments: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[HandleRecord]]:
        handles = self._validate_selectors(arguments, "view_page") if arguments.get("handles") is not None or arguments.get("physical_page") is not None else []
        if handles:
            records = self.context.handles.resolve_many(handles, expected_kinds={"page"})
            return [dict(record.ref) for record in records], records
        return [self._ref(arguments, physical_page=arguments.get("physical_page"))], []

    def locate_page(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        objective = self._objective(arguments)
        handles = self._validate_selectors(arguments, "locate_page")
        warnings: list[dict[str, Any]] = []
        records: list[HandleRecord] = []
        if handles:
            records = self.context.handles.resolve_many(handles, expected_kinds={"candidate", "node"})
            refs = [dict(record.ref) for record in records]
            outcomes = self._batch_items(self.view.evidence_refs(refs), len(refs))
            warnings = self._warnings(outcomes)
            page_refs: list[dict[str, Any]] = []
            for record, outcome in zip(records, outcomes, strict=True):
                if outcome.ok and outcome.value is not None:
                    page_refs.extend(dict(item) for item in outcome.value.get("page_refs", []) if isinstance(item, Mapping))
                self._commit(record, "locate_page", outcome)
            page_refs = page_refs[:_MAX_BATCH_ITEMS]
        else:
            page_refs = [self._ref(arguments, physical_page=arguments.get("physical_page"))]
        page_handles = [self._new_handle("page", self.context.refs.accept(ref), objective) for ref in page_refs]
        return ToolResult(objective=objective, status="progress" if page_handles else "no_match", handles=[self._handle_view(item) for item in page_handles], navigation=[{"kind": "page_locator", "handle": item.handle_id, "ref": _model_ref(item.ref)} for item in page_handles], warnings=warnings[-3:]).model_dump(mode="json")

    def _render_page(self, arguments: Mapping[str, Any], objective: str) -> dict[str, Any]:
        refs, records = self._page_refs_from_handles(arguments)
        outcomes = self._batch_items(self.view.rendered_pages(refs), len(refs))
        observations: list[dict[str, Any]] = []
        for outcome, requested in zip(outcomes, refs, strict=True):
            if not outcome.ok or outcome.value is None:
                continue
            value = outcome.value
            raw = value.get("data_base64")
            media_type = value.get("media_type", "image/png")
            if not isinstance(raw, str) or not raw or not isinstance(media_type, str) or not media_type.startswith("image/"):
                raise ResearchContractError("internal_error", "PageIndex returned invalid rendered page bytes.", status="error")
            try:
                decoded = base64.b64decode(raw, validate=True)
            except Exception as exc:
                raise ResearchContractError("internal_error", "PageIndex returned invalid rendered page bytes.", status="error") from exc
            if len(decoded) > self.context.attachments.max_bytes:
                raise ResearchContractError("budget_exhausted", "The rendered page exceeds the attachment limit.")
            ref = value.get("page_ref", requested)
            added: ObservationAdd = self.context.observations.add(source_kind="rendered_page", source_ref=ref, text="Visual page evidence", document_name=self.context.document_name(str(ref["doc_id"])), metadata={"objective": objective, "truncated": False, "coverage": {"physical_page": ref.get("physical_page")}})
            if added.created:
                observation = added.observation
                attachment_ref = f"att_{observation.observation_id}"
                self.context.attachments.add(attachment_ref=attachment_ref, source_ref=ref, media_type=media_type, data_base64=raw, observation_id=observation.observation_id)
                observation.attachment_refs[:] = [attachment_ref]
                self.context.pending_visual_sources.add(observation.observation_id)
                observations.append({"observation_id": observation.observation_id, "source_kind": observation.source_kind, "text": observation.text, "source_ref": _model_ref(observation.source_ref), "attachment_refs": [attachment_ref], "metadata": observation.metadata})
        if records:
            for record, outcome in zip(records, outcomes, strict=True):
                self._commit(record, "view_page", outcome)
        return ToolResult(objective=objective, status="progress" if observations else "no_match", observations=observations, warnings=self._warnings(outcomes)[-3:]).model_dump(mode="json")

    def view_page(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        objective = self._objective(arguments)
        refs, _records = self._page_refs_from_handles(arguments)
        for ref in refs:
            document = self.context.documents_by_id.get(str(ref.get("doc_id")))
            if document is not None and document.document_type != "pdf":
                return _error_result(objective, "page_unavailable", "Visual page evidence is only available for PDF documents.")
        return self._render_page(arguments, objective)

    def view_asset(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        objective = self._objective(arguments)
        handles = self._validate_selectors(arguments, "view_asset")
        records: list[HandleRecord] = []
        if handles:
            records = self.context.handles.resolve_many(handles, expected_kinds={"asset"})
            refs = [dict(record.ref) for record in records]
        else:
            refs = [self._ref(arguments, asset_id=str(arguments.get("asset_id")).strip())]
        outcomes = self._batch_items(self.view.extracted_assets(refs), len(refs))
        observations: list[dict[str, Any]] = []
        for outcome, requested in zip(outcomes, refs, strict=True):
            if not outcome.ok or outcome.value is None:
                continue
            value = outcome.value
            raw = value.get("data_base64")
            media_type = value.get("media_type", "image/png")
            if not isinstance(raw, str) or not raw or not isinstance(media_type, str) or not media_type.startswith("image/"):
                raise ResearchContractError("internal_error", "PageIndex returned invalid asset bytes.", status="error")
            try:
                decoded = base64.b64decode(raw, validate=True)
            except Exception as exc:
                raise ResearchContractError("internal_error", "PageIndex returned invalid asset bytes.", status="error") from exc
            if len(decoded) > self.context.attachments.max_bytes:
                raise ResearchContractError("budget_exhausted", "The extracted asset exceeds the attachment limit.")
            ref = value.get("asset_ref", requested)
            added: ObservationAdd = self.context.observations.add(source_kind="asset", source_ref=ref, text="Visual asset evidence", document_name=self.context.document_name(str(ref["doc_id"])), metadata={"objective": objective, "truncated": False, "coverage": {"asset_id": ref.get("asset_id")}})
            if added.created:
                observation = added.observation
                attachment_ref = f"att_{observation.observation_id}"
                self.context.attachments.add(attachment_ref=attachment_ref, source_ref=ref, media_type=media_type, data_base64=raw, observation_id=observation.observation_id)
                observation.attachment_refs[:] = [attachment_ref]
                self.context.pending_visual_sources.add(observation.observation_id)
                observations.append({"observation_id": observation.observation_id, "source_kind": observation.source_kind, "text": observation.text, "source_ref": _model_ref(observation.source_ref), "attachment_refs": [attachment_ref], "metadata": observation.metadata})
        for record, outcome in zip(records, outcomes, strict=True):
            self._commit(record, "view_asset", outcome)
        return ToolResult(objective=objective, status="progress" if observations else "no_match", observations=observations, warnings=self._warnings(outcomes)[-3:]).model_dump(mode="json")

    def record_visual_findings(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        objective = self._objective(arguments)
        source_id = arguments.get("source_observation_id")
        findings = arguments.get("findings")
        if not isinstance(source_id, str) or source_id not in self.context.shown_visual_sources:
            raise ResearchContractError(
                "invalid_evidence_reference",
                "Visual findings require an image source shown to this model in this turn.",
            )
        source = self.context.observations.items.get(source_id)
        if source is None or source.source_kind not in {"rendered_page", "asset"}:
            raise ResearchContractError("invalid_evidence_reference", "The visual source is unavailable.")
        if not isinstance(findings, list) or not findings:
            raise ResearchContractError("invalid_model_output", "record_visual_findings requires findings.", status="error")
        observations: list[dict[str, Any]] = []
        for finding in findings:
            if not isinstance(finding, Mapping):
                raise ResearchContractError("invalid_model_output", "Visual findings must be objects.", status="error")
            finding_type = finding.get("finding_type")
            text = finding.get("text")
            if finding_type not in {"transcription", "description", "inference"} or not isinstance(text, str) or not text.strip():
                raise ResearchContractError("invalid_model_output", "Visual findings have an invalid type or text.", status="error")
            ref = {**source.source_ref, "parent_observation_id": source_id, "finding_type": finding_type}
            added = self.context.observations.add(
                source_kind="visual_finding",
                source_ref=ref,
                text=text.strip(),
                document_name=source.document_name,
                metadata={
                    "objective": objective,
                    "parent_observation_id": source_id,
                    "finding_type": finding_type,
                    "location_hint": str(finding.get("location_hint", ""))[:500],
                },
            )
            if added.created:
                observation = added.observation
                observations.append({
                    "observation_id": observation.observation_id,
                    "source_kind": observation.source_kind,
                    "text": observation.text,
                    "source_ref": _model_ref(source.source_ref),
                    "parent_observation_id": source_id,
                    "metadata": observation.metadata,
                })
        self.context.visual_finding_sources.add(source_id)
        return ToolResult(
            objective=objective,
            status="progress" if observations else "no_match",
            observations=observations,
        ).model_dump(mode="json")


__all__ = ["ResearchTools"]

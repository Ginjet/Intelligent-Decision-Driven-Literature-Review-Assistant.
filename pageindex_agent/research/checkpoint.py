"""Strict, bounded snapshots for the in-process research state."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..domain import TurnRequest
from ..model_contracts import ModelContextBudget
from .contracts import LedgerAuditEvent, ResearchLedger
from .state import (
    ContinuationRecord,
    ContinuationRegistry,
    ControlState,
    HandleRecord,
    Observation,
    ResearchContext,
    ReplayLog,
    SearchResultSet,
)


CHECKPOINT_SCHEMA_VERSION = 3
DEFAULT_MAX_CHECKPOINT_BYTES = 1_000_000
_SENSITIVE_KEYS = frozenset(
    {
        "api_key",
        "authorization",
        "data_base64",
        "input",
        "raw_output",
        "replay_items",
        "secret",
        "token",
    }
)


class CheckpointModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class RecoveryContext(CheckpointModel):
    reason: Literal["initial", "manual_continue", "error_recovery", "startup_recovery"]
    source_attempt_id: str | None = None
    target_attempt_id: str = Field(min_length=1)
    previous_error: dict[str, Any] | None = None


class ResearchCheckpointState(CheckpointModel):
    """The versioned semantic state stored inside one checkpoint envelope."""

    schema_version: int = Field(default=CHECKPOINT_SCHEMA_VERSION, ge=1)
    turn_id: str = Field(min_length=1)
    conversation_id: str = Field(min_length=1)
    attempt_id: str = Field(min_length=1)
    source_attempt_id: str | None = None
    scope_doc_ids: list[str] = Field(min_length=1)
    document_revisions: dict[str, str] = Field(default_factory=dict)
    profile_snapshot: dict[str, Any] = Field(default_factory=dict)
    protocol_fingerprint: str = Field(min_length=1)
    recovery_reason: str = "initial"
    state: dict[str, Any] = Field(default_factory=dict)


def _canonical(value: object) -> bytes:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("research checkpoint contains a non-serializable value") from exc


def _safe_value(value: object, *, depth: int = 0) -> object:
    if depth > 24:
        raise ValueError("research checkpoint nesting is too deep")
    if isinstance(value, bytes):
        raise ValueError("research checkpoint cannot contain binary data")
    if isinstance(value, Mapping):
        result: dict[str, object] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("research checkpoint keys must be strings")
            if key.casefold() in _SENSITIVE_KEYS or key.casefold().endswith("_base64"):
                continue
            result[key] = _safe_value(item, depth=depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        return [_safe_value(item, depth=depth + 1) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    raise ValueError(f"research checkpoint contains unsupported value {type(value).__name__}")


def _freeze_operation_key(value: object) -> object:
    """Restore JSON arrays and objects to the hashable operation-key shape."""

    if isinstance(value, Mapping):
        return tuple(
            sorted(
                (str(key), _freeze_operation_key(item))
                for key, item in value.items()
            )
        )
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_operation_key(item) for item in value)
    return value


def _revision_fingerprint(request: TurnRequest) -> str:
    values = sorted(
        (item.doc_id, item.document_revision)
        for item in request.documents
        if item.doc_id in set(request.scope_doc_ids)
    )
    return hashlib.sha256(_canonical(values)).hexdigest()


def research_protocol_fingerprint(
    *,
    prompt: str = "",
    tools: Sequence[Mapping[str, Any]] = (),
    protocol_version: str = "research-function-loop.v3",
) -> str:
    """Hash only stable protocol inputs, never question or research state."""

    payload = {
        "protocol_version": protocol_version,
        "prompt": prompt,
        "tools": [_safe_value(dict(tool)) for tool in tools],
    }
    return hashlib.sha256(_canonical(payload)).hexdigest()


def _context_state(context: ResearchContext) -> dict[str, Any]:
    handles = [
        {
            "handle_id": item.handle_id,
            "kind": item.kind,
            "ref": item.ref,
            "objective": item.objective,
            "created_action": item.created_action,
            "remaining_uses": item.remaining_uses,
            "active": item.active,
            "completed_operations": sorted(item.completed_operations),
            "continuation_refs": item.continuation_refs,
        }
        for item in context.handles.items.values()
    ]
    observations = [
        {
            "observation_id": item.observation_id,
            "source_kind": item.source_kind,
            "source_ref": item.source_ref,
            "text": item.text,
            "document_name": item.document_name,
            "metadata": item.metadata,
            "attachment_refs": list(item.attachment_refs),
        }
        for item in context.observations.items.values()
    ]
    result_sets = [item.model_dump(mode="json") for item in context.result_sets.values()]
    continuation_state: dict[str, Any] = {"items": [], "consumed": [], "next_id": 1}
    if context.continuations is not None:
        continuation_state = {
            "turn_id": context.continuations.turn_id,
            "revision_fingerprint": context.continuations.revision_fingerprint,
            "items": [item.model_dump(mode="json") for item in context.continuations._items.values()],
            "consumed": sorted(context.continuations._consumed),
            "next_id": context.continuations._next_id,
        }
    control = context.control
    return {
        "request": context.request.model_dump(mode="json"),
        "documents": [item.model_dump(mode="json") for item in context.documents_by_id.values()],
        "pinned_revisions": dict(context.refs.pinned_revisions),
        "handles": handles,
        "handle_next_id": context.handles._next_id,
        "handle_max": context.handles.max_handles,
        "observations": observations,
        "budget": {
            "max_evidence_actions": context.budget.max_evidence_actions,
            "max_no_progress": context.budget.max_no_progress,
            "evidence_actions_used": context.budget.evidence_actions_used,
            "billed_operation_keys": sorted(context.budget.billed_operation_keys),
            "no_progress_streak": context.budget.no_progress_streak,
            "stop_reason": context.budget.stop_reason,
        },
        "context_budget": {
            "context_window_tokens": context.context_budget.context_window_tokens,
            "max_output_tokens": context.context_budget.max_output_tokens,
            "protocol_margin_tokens": context.context_budget.protocol_margin_tokens,
            "finalization_margin_tokens": context.context_budget.finalization_margin_tokens,
            "turn_input_soft_limit": context.context_budget.turn_input_soft_limit,
            "turn_input_hard_limit": context.context_budget.turn_input_hard_limit,
            "unknown_image_reserve_tokens": context.context_budget.unknown_image_reserve_tokens,
            "input_tokens": context.context_budget.input_tokens,
            "output_tokens": context.context_budget.output_tokens,
        },
        "recent_context": context.recent_context,
        "history_message_ids": sorted(context.history_message_ids),
        "page_refs": context.page_refs,
        "asset_refs": context.asset_refs,
        "pageindex_warnings": context.pageindex_warnings,
        "tool_errors": context.tool_errors,
        "latest_navigation": context.latest_navigation,
        "latest_effect": context.latest_effect,
        "executed_tool_calls": [list(item) for item in context.executed_tool_calls],
        "navigation_identities": sorted(context.navigation_identities),
        "objectives": list(context.objectives),
        "vision_enabled": context.vision_enabled,
        "result_sets": result_sets,
        "result_set_keys": context.result_set_keys,
        "continuations": continuation_state,
        "replay_events": context.replay.since(),
        "control": {
            "ledger": control.ledger.model_dump(mode="json") if control.ledger else None,
            "ledger_history": [item.model_dump(mode="json") for item in control.ledger_history],
            "audit_events": [item.model_dump(mode="json") for item in control.audit_events],
            "declared_item_ids": sorted(control.declared_item_ids),
            "ledger_sequence": control.ledger_sequence,
            "response_requirement_sequence": control.response_requirement_sequence,
            "evidence_task_sequence": control.evidence_task_sequence,
            "audit_sequence": control.audit_sequence,
            "must_finalize": control.must_finalize,
            "stop_reason": control.stop_reason,
            "finalization_entered": control.finalization_entered,
            "terminal_submission_rejections": control.terminal_submission_rejections,
            "terminal_submission_failed": control.terminal_submission_failed,
            "terminal_attempts": list(control.terminal_attempts),
        },
        "pending_visual_sources": sorted(context.pending_visual_sources),
        "shown_visual_sources": sorted(context.shown_visual_sources),
        "visual_finding_sources": sorted(context.visual_finding_sources),
        "ledger_trigger_count": context.ledger_trigger_count,
        "research_action_links": context.research_action_links,
        "evidence_links": context.evidence_links,
        "next_result_set_id": context._next_result_set_id,
    }


def snapshot_context(
    context: ResearchContext,
    metadata: Mapping[str, Any] | None = None,
    *,
    max_bytes: int = DEFAULT_MAX_CHECKPOINT_BYTES,
) -> ResearchCheckpointState:
    """Create an explicit, JSON-safe snapshot of the current research facts."""

    if max_bytes <= 0:
        raise ValueError("checkpoint byte limit must be positive")
    values = dict(metadata or {})
    state = _safe_value(_context_state(context))
    assert isinstance(state, dict)
    profile = _safe_value(values.get("profile_snapshot", {}))
    assert isinstance(profile, dict)
    checkpoint = ResearchCheckpointState(
        turn_id=context.request.turn_id,
        conversation_id=context.request.conversation_id,
        attempt_id=str(values.get("attempt_id", "attempt_initial")),
        source_attempt_id=(
            str(values["source_attempt_id"])
            if values.get("source_attempt_id") is not None
            else None
        ),
        scope_doc_ids=list(context.request.scope_doc_ids),
        document_revisions={
            item.doc_id: item.document_revision
            for item in context.request.documents
            if item.doc_id in set(context.request.scope_doc_ids)
        },
        profile_snapshot=profile,
        protocol_fingerprint=str(values.get("protocol_fingerprint", "unconfigured")),
        recovery_reason=str(values.get("recovery_reason", "initial")),
        state=state,
    )
    encoded = _canonical(checkpoint.model_dump(mode="json"))
    if len(encoded) > max_bytes:
        raise ValueError("research checkpoint exceeds its byte limit")
    return checkpoint


def _restore_record_registry(context: ResearchContext, state: Mapping[str, Any]) -> None:
    original_pinned = dict(context.refs.pinned_revisions)
    context.refs.pinned_revisions = {
        str(key): str(value) for key, value in dict(state.get("pinned_revisions", {})).items()
    }
    context.handles.items.clear()
    for value in state.get("handles", []):
        item = HandleRecord(
            handle_id=str(value["handle_id"]),
            kind=str(value["kind"]),
            ref=dict(value["ref"]),
            objective=str(value["objective"]),
            created_action=int(value["created_action"]),
            remaining_uses=int(value["remaining_uses"]),
            active=bool(value["active"]),
            completed_operations={str(item) for item in value.get("completed_operations", [])},
            continuation_refs=[dict(item) for item in value.get("continuation_refs", [])],
        )
        context.handles.items[item.handle_id] = item
    context.handles._next_id = int(state.get("handle_next_id", len(context.handles.items) + 1))
    context.handles.max_handles = int(state.get("handle_max", context.handles.max_handles))

    context.observations.items.clear()
    context.observations._by_identity.clear()
    for value in state.get("observations", []):
        item = Observation(
            observation_id=str(value["observation_id"]),
            source_kind=str(value["source_kind"]),
            source_ref=dict(value["source_ref"]),
            text=str(value["text"]),
            document_name=str(value["document_name"]),
            metadata=dict(value.get("metadata", {})),
            attachment_refs=[str(item) for item in value.get("attachment_refs", [])],
        )
        context.observations.items[item.observation_id] = item
        context.observations._by_identity[context.observations._identity(item.source_kind, item.source_ref)] = item
    for item in context.handles.items.values():
        context.refs.accept(item.ref)
    for item in context.observations.items.values():
        context.refs.accept(item.source_ref)
    context.refs.pinned_revisions = original_pinned | {
        str(key): str(value) for key, value in dict(state.get("pinned_revisions", {})).items()
    }


def _legacy_document_match(value: Mapping[str, Any], context: ResearchContext) -> dict[str, Any]:
    doc_id = value.get("doc_id")
    return {
        "doc_id": str(doc_id) if isinstance(doc_id, str) else "",
        "document_name": context.document_name(doc_id) if isinstance(doc_id, str) else "",
        "rank": value.get("rank"),
        "match_level": str(value.get("match_level", "document")),
    }


def _migrate_result_set(
    value: Mapping[str, Any],
    context: ResearchContext,
) -> dict[str, Any]:
    item = dict(value)
    if "ordered_document_hits" in item:
        raw_documents = item.pop("ordered_document_hits", [])
        item["document_matches"] = [
            _legacy_document_match(doc, context)
            for doc in raw_documents
            if isinstance(doc, Mapping)
        ]
    if "effective_document_ids" not in item:
        item["effective_document_ids"] = list(context.scope_document_ids)
    item.setdefault("exposed_node_count", 0)
    return item


def restore_context(
    request: TurnRequest,
    snapshot: ResearchCheckpointState | Mapping[str, Any],
    recovery: RecoveryContext | Mapping[str, Any] | None = None,
) -> ResearchContext:
    """Restore a context and re-run its structural and reference guards."""

    try:
        checkpoint = (
            snapshot
            if isinstance(snapshot, ResearchCheckpointState)
            else ResearchCheckpointState.model_validate(snapshot)
        )
    except ValidationError as exc:
        raise ValueError("research checkpoint schema is invalid") from exc
    if checkpoint.schema_version not in {2, CHECKPOINT_SCHEMA_VERSION}:
        raise ValueError("unsupported research checkpoint schema")
    legacy_schema = checkpoint.schema_version == 2
    if checkpoint.turn_id != request.turn_id or checkpoint.conversation_id != request.conversation_id:
        raise ValueError("research checkpoint belongs to another turn")
    if checkpoint.scope_doc_ids != list(request.scope_doc_ids):
        raise ValueError("research checkpoint scope is stale")
    if checkpoint.document_revisions != {
        item.doc_id: item.document_revision
        for item in request.documents
        if item.doc_id in set(request.scope_doc_ids)
    }:
        raise ValueError("research checkpoint revisions are stale")
    if recovery is not None:
        value = recovery if isinstance(recovery, RecoveryContext) else RecoveryContext.model_validate(recovery)
        if value.source_attempt_id and value.source_attempt_id == value.target_attempt_id:
            raise ValueError("recovery attempt must differ from its source")

    context = ResearchContext.create(request)
    state = checkpoint.state
    _restore_record_registry(context, state)
    budget = dict(state.get("budget", {}))
    context.budget.max_evidence_actions = int(budget.get("max_evidence_actions", context.budget.max_evidence_actions))
    context.budget.max_no_progress = int(budget.get("max_no_progress", context.budget.max_no_progress))
    context.budget.evidence_actions_used = int(budget.get("evidence_actions_used", 0))
    context.budget.billed_operation_keys = {str(item) for item in budget.get("billed_operation_keys", [])}
    context.budget.no_progress_streak = int(budget.get("no_progress_streak", 0))
    context.budget.stop_reason = budget.get("stop_reason")

    budget_config = dict(state.get("context_budget", {}))
    context.context_budget = ModelContextBudget(
        context_window_tokens=int(budget_config.get("context_window_tokens", request.limits.context_window_tokens)),
        max_output_tokens=int(budget_config.get("max_output_tokens", request.limits.max_output_tokens)),
        protocol_margin_tokens=int(budget_config.get("protocol_margin_tokens", request.limits.protocol_margin_tokens)),
        finalization_margin_tokens=int(budget_config.get("finalization_margin_tokens", request.limits.finalization_margin_tokens)),
        turn_input_soft_limit=int(budget_config.get("turn_input_soft_limit", request.limits.turn_input_soft_limit)),
        turn_input_hard_limit=int(budget_config.get("turn_input_hard_limit", request.limits.turn_input_hard_limit)),
        unknown_image_reserve_tokens=int(budget_config.get("unknown_image_reserve_tokens", 8_000)),
    )
    context.context_budget.input_tokens = int(budget_config.get("input_tokens", 0))
    context.context_budget.output_tokens = int(budget_config.get("output_tokens", 0))
    context.recent_context = dict(state.get("recent_context", {}))
    context.history_message_ids = {str(item) for item in state.get("history_message_ids", [])}
    context.page_refs = {str(key): dict(value) for key, value in dict(state.get("page_refs", {})).items()}
    context.asset_refs = {str(key): dict(value) for key, value in dict(state.get("asset_refs", {})).items()}
    context.pageindex_warnings = [dict(item) for item in state.get("pageindex_warnings", [])]
    context.tool_errors = [dict(item) for item in state.get("tool_errors", [])]
    context.latest_navigation = [dict(item) for item in state.get("latest_navigation", [])]
    context.latest_effect = dict(state.get("latest_effect", {}))
    context.executed_tool_calls = {
        _freeze_operation_key(item)
        for item in state.get("executed_tool_calls", [])
    }
    context.navigation_identities = {str(item) for item in state.get("navigation_identities", [])}
    context.objectives = [str(item) for item in state.get("objectives", [])]
    context.vision_enabled = bool(state.get("vision_enabled", False))
    migrated_result_sets: set[str] = set()
    restored_result_sets: dict[str, SearchResultSet] = {}
    for value in state.get("result_sets", []):
        if not isinstance(value, Mapping):
            continue
        migrated = _migrate_result_set(value, context)
        if legacy_schema or "ordered_document_hits" in value:
            migrated_result_sets.add(str(migrated.get("search_result_set_id", "")))
        item = SearchResultSet.model_validate(migrated)
        restored_result_sets[item.search_result_set_id] = item
    context.result_sets = restored_result_sets
    context.result_set_keys = {str(key): str(value) for key, value in dict(state.get("result_set_keys", {})).items()}
    continuation = dict(state.get("continuations", {}))
    context.continuations = ContinuationRegistry(
        str(continuation.get("turn_id", request.turn_id)),
        str(continuation.get("revision_fingerprint", context.scope_fingerprint)),
    )
    context.continuations._items = {
        item.continuation_id: item
        for value in continuation.get("items", [])
        for item in [ContinuationRecord.model_validate(value)]
    }
    context.continuations._consumed = {str(item) for item in continuation.get("consumed", [])}
    if legacy_schema:
        for record in context.continuations._items.values():
            if record.source_kind == "search_result_set":
                context.continuations._consumed.add(record.continuation_id)
        for result_set_id in migrated_result_sets:
            if result_set_id:
                for record in context.continuations._items.values():
                    if (
                        record.source_kind == "search_result_set"
                        and record.source_id == result_set_id
                    ):
                        context.continuations._consumed.add(record.continuation_id)
    context.continuations._next_id = int(continuation.get("next_id", len(context.continuations._items) + 1))
    context.replay = ReplayLog()
    context.replay.events = [dict(item) for item in state.get("replay_events", [])]
    control = dict(state.get("control", {}))
    context.control = ControlState(
        ledger=ResearchLedger.model_validate(control["ledger"]) if control.get("ledger") else None,
        ledger_history=[ResearchLedger.model_validate(item) for item in control.get("ledger_history", [])],
        audit_events=[LedgerAuditEvent.model_validate(item) for item in control.get("audit_events", control.get("revision_events", []))],
        declared_item_ids={str(item) for item in control.get("declared_item_ids", [])},
        ledger_sequence=int(control.get("ledger_sequence", 0)),
        response_requirement_sequence=int(control.get("response_requirement_sequence", 0)),
        evidence_task_sequence=int(control.get("evidence_task_sequence", 0)),
        audit_sequence=int(control.get("audit_sequence", len(control.get("audit_events", [])))),
        must_finalize=bool(control.get("must_finalize", False)),
        stop_reason=control.get("stop_reason"),
        finalization_entered=bool(control.get("finalization_entered", False)),
        terminal_submission_rejections=int(control.get("terminal_submission_rejections", 0)),
        terminal_submission_failed=bool(control.get("terminal_submission_failed", False)),
        terminal_attempts=[dict(item) for item in control.get("terminal_attempts", [])],
    )
    context.pending_visual_sources = {str(item) for item in state.get("pending_visual_sources", [])}
    context.shown_visual_sources = {str(item) for item in state.get("shown_visual_sources", [])}
    context.visual_finding_sources = {str(item) for item in state.get("visual_finding_sources", [])}
    context.ledger_trigger_count = int(state.get("ledger_trigger_count", 0))
    context.research_action_links = [dict(item) for item in state.get("research_action_links", [])]
    context.evidence_links = [dict(item) for item in state.get("evidence_links", [])]
    context._next_result_set_id = int(state.get("next_result_set_id", len(context.result_sets) + 1))

    observation_ids = set(context.observations.items)
    for link in context.evidence_links:
        if link.get("observation_id") not in observation_ids:
            raise ValueError("checkpoint contains an invalid evidence link")
    if context.control.ledger is not None:
        for item in context.control.ledger.items:
            if any(evidence_id not in observation_ids for evidence_id in item.evidence_ids):
                raise ValueError("checkpoint ledger references missing evidence")
    return context


__all__ = [
    "CHECKPOINT_SCHEMA_VERSION",
    "DEFAULT_MAX_CHECKPOINT_BYTES",
    "RecoveryContext",
    "ResearchCheckpointState",
    "research_protocol_fingerprint",
    "restore_context",
    "snapshot_context",
]

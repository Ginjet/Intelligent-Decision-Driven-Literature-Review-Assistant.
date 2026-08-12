"""Per-turn registries that make evidence, lifecycle, and budget rules executable."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import re
import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..domain import CitationSnapshot, DocumentSummary, TurnRequest, utc_now
from ..model_contracts import ModelContextBudget
from .contracts import (
    LedgerAuditEvent,
    LedgerItem,
    LedgerItemInput,
    LedgerUpdate,
    ResearchLedger,
)


_REVISION_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_PROVIDER_CITATION_RE = re.compile(r"\ue000cite(?P<references>(?:\ue002[^\ue001]+)+)\ue001")
_PROVIDER_OBSERVATION_RE = re.compile(r"\ue002(obs_[0-9]{3,})")


class ResearchContractError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: str = "blocked",
        retryable: bool = False,
    ):
        super().__init__(message)
        self.code = code
        self.public_message = message
        self.status = status
        self.retryable = retryable


class TerminalSubmissionExhausted(ResearchContractError):
    def __init__(self, attempts: Sequence[Mapping[str, Any]]):
        super().__init__(
            "terminal_submission_exhausted",
            "The maximum number of terminal submissions was rejected.",
            status="error",
            retryable=False,
        )
        self.attempts = [dict(item) for item in attempts]


class TerminalValidationError(ResearchContractError):
    def __init__(self, issues: Sequence[Mapping[str, Any]]):
        first = dict(issues[0]) if issues else {"code": "terminal_schema_invalid", "message": "Terminal submission is invalid."}
        super().__init__(
            str(first.get("code", "terminal_schema_invalid")),
            str(first.get("message", "Terminal submission is invalid.")),
            status="blocked",
            retryable=False,
        )
        self.issues = [dict(item) for item in issues]


class RefRegistry:
    def __init__(
        self,
        scope_doc_ids: Sequence[str],
        *,
        pinned_revisions: Mapping[str, str] | None = None,
    ):
        self.scope_doc_ids = set(scope_doc_ids)
        self.pinned_revisions: dict[str, str] = {}
        for doc_id, revision in (pinned_revisions or {}).items():
            if (
                doc_id not in self.scope_doc_ids
                or not isinstance(revision, str)
                or not _REVISION_RE.fullmatch(revision)
            ):
                raise ResearchContractError(
                    "internal_error",
                    "The frozen document scope contains an invalid revision.",
                    status="error",
                )
            self.pinned_revisions[doc_id] = revision

    def accept(self, ref: Mapping[str, Any]) -> dict[str, Any]:
        doc_id = ref.get("doc_id")
        revision = ref.get("document_revision")
        if not isinstance(doc_id, str) or doc_id not in self.scope_doc_ids:
            raise ResearchContractError(
                "scope_violation",
                "The reference is outside the frozen document scope.",
            )
        if not isinstance(revision, str) or not _REVISION_RE.fullmatch(revision):
            raise ResearchContractError(
                "internal_error",
                "The reference does not contain a valid document revision.",
                status="error",
            )
        current = self.pinned_revisions.get(doc_id)
        if current is None:
            self.pinned_revisions[doc_id] = revision
        elif current != revision:
            raise ResearchContractError(
                "stale_revision",
                "A document changed during this turn.",
                status="error",
            )
        return dict(ref)


@dataclass(slots=True)
class HandleRecord:
    handle_id: str
    kind: str
    ref: dict[str, Any]
    objective: str
    created_action: int
    remaining_uses: int = 2
    active: bool = True
    completed_operations: set[str] = field(default_factory=set)
    continuation_refs: list[dict[str, Any]] = field(default_factory=list)


class HandleRegistry:
    """Own opaque handles for one turn; PageIndex never sees these IDs."""

    def __init__(self, refs: RefRegistry, *, max_handles: int = 24):
        self.refs = refs
        self.max_handles = max_handles
        self.items: dict[str, HandleRecord] = {}
        self._next_id = 1

    @staticmethod
    def _identity(kind: str, ref: Mapping[str, Any]) -> tuple[object, ...]:
        return (
            kind,
            ref.get("doc_id"),
            ref.get("document_revision"),
            ref.get("node_id"),
            ref.get("physical_page"),
            ref.get("start_line"),
            ref.get("end_line"),
            ref.get("asset_id"),
        )

    def _reclaim_inactive(self) -> None:
        for handle_id in [key for key, item in self.items.items() if not item.active or item.remaining_uses <= 0]:
            del self.items[handle_id]

    def create(
        self,
        *,
        kind: str,
        ref: Mapping[str, Any],
        objective: str,
        created_action: int,
        remaining_uses: int = 2,
        continuation_refs: Sequence[Mapping[str, Any]] = (),
    ) -> HandleRecord:
        self._reclaim_inactive()
        if len(self.items) >= self.max_handles:
            raise ResearchContractError(
                "budget_exhausted",
                "The turn has reached its handle limit.",
            )
        checked = self.refs.accept(ref)
        handle = HandleRecord(
            handle_id=f"h_{self._next_id:03d}",
            kind=kind,
            ref=checked,
            objective=objective,
            created_action=created_action,
            remaining_uses=max(1, remaining_uses),
            continuation_refs=[dict(item) for item in continuation_refs],
        )
        self._next_id += 1
        self.items[handle.handle_id] = handle
        return handle

    def create_or_reuse(
        self,
        *,
        kind: str,
        ref: Mapping[str, Any],
        objective: str,
        created_action: int,
        operation: str | None = None,
        remaining_uses: int = 2,
        continuation_refs: Sequence[Mapping[str, Any]] = (),
    ) -> tuple[HandleRecord, bool]:
        checked = self.refs.accept(ref)
        identity = self._identity(kind, checked)
        for item in self.items.values():
            if not item.active or item.remaining_uses <= 0 or self._identity(item.kind, item.ref) != identity:
                continue
            if continuation_refs and not item.continuation_refs:
                item.continuation_refs = [dict(value) for value in continuation_refs]
            return item, False
        return (
            self.create(
                kind=kind,
                ref=checked,
                objective=objective,
                created_action=created_action,
                remaining_uses=remaining_uses,
                continuation_refs=continuation_refs,
            ),
            True,
        )

    def resolve(
        self,
        value: object,
        *,
        expected_kinds: set[str] | None = None,
        consume: bool = False,
        operation: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(value, str) or not value.strip():
            raise ResearchContractError("handle_invalid", "A research handle is required.")
        record = self.items.get(value)
        if record is None:
            raise ResearchContractError("handle_invalid", "The research handle is unknown.")
        if not record.active or record.remaining_uses <= 0:
            raise ResearchContractError("handle_expired", "The research handle has expired.")
        if expected_kinds is not None and record.kind not in expected_kinds:
            raise ResearchContractError("handle_invalid", "The handle type cannot be used here.")
        checked = self.refs.accept(record.ref)
        if consume:
            self.commit(value, operation=operation or "consume")
        return checked

    def resolve_record(self, value: object, *, expected_kinds: set[str] | None = None) -> HandleRecord:
        if not isinstance(value, str) or not value.strip():
            raise ResearchContractError("handle_invalid", "A research handle is required.")
        record = self.items.get(value)
        if record is None:
            raise ResearchContractError("handle_invalid", "The research handle is unknown.")
        if not record.active or record.remaining_uses <= 0:
            raise ResearchContractError("handle_expired", "The research handle has expired.")
        if expected_kinds is not None and record.kind not in expected_kinds:
            raise ResearchContractError("handle_invalid", "The handle type cannot be used here.")
        self.refs.accept(record.ref)
        return record

    def resolve_many(self, values: Sequence[object], *, expected_kinds: set[str] | None = None) -> list[HandleRecord]:
        records: list[HandleRecord] = []
        for value in values:
            records.append(self.resolve_record(value, expected_kinds=expected_kinds))
        return records

    def commit(self, value: object, *, operation: str, terminal: bool = False) -> HandleRecord:
        record = self.resolve_record(value)
        record.completed_operations.add(operation)
        record.remaining_uses -= 1
        if terminal or record.remaining_uses <= 0 or record.kind == "candidate":
            record.active = False
            record.remaining_uses = 0
        return record

    def invalidate(self, handle_id: str) -> None:
        record = self.items.get(handle_id)
        if record is not None:
            record.active = False
            record.remaining_uses = 0

    def invalidate_kind(self, kinds: set[str]) -> None:
        for record in self.items.values():
            if record.kind in kinds:
                record.active = False
                record.remaining_uses = 0

    def has(self, handle_id: object) -> bool:
        return isinstance(handle_id, str) and handle_id in self.items and self.items[handle_id].active

    def context(self) -> list[dict[str, Any]]:
        return [
            {
                "handle": item.handle_id,
                "kind": item.kind,
                "objective": item.objective,
                "remaining_uses": item.remaining_uses,
                "operations": sorted(item.completed_operations),
                "ref": _model_ref(item.ref),
            }
            for item in self.items.values()
            if item.active and item.remaining_uses > 0
        ]


@dataclass(slots=True)
class Attachment:
    attachment_ref: str
    source_ref: dict[str, Any]
    media_type: str
    data_base64: str
    observation_id: str


class AttachmentRegistry:
    def __init__(self, *, max_attachments: int = 4, max_bytes: int = 8_000_000):
        self.max_attachments = max_attachments
        self.max_bytes = max_bytes
        self.items: dict[str, Attachment] = {}

    def add(
        self,
        *,
        attachment_ref: str,
        source_ref: Mapping[str, Any],
        media_type: str,
        data_base64: str,
        observation_id: str,
    ) -> Attachment:
        if len(self.items) >= self.max_attachments and attachment_ref not in self.items:
            raise ResearchContractError("budget_exhausted", "The visual attachment limit was reached.")
        if len(data_base64) > self.max_bytes * 2:
            raise ResearchContractError("budget_exhausted", "The visual attachment is too large.")
        item = Attachment(
            attachment_ref=attachment_ref,
            source_ref=dict(source_ref),
            media_type=media_type,
            data_base64=data_base64,
            observation_id=observation_id,
        )
        self.items[attachment_ref] = item
        return item

    def for_observations(self, observations: Sequence[Mapping[str, Any]]) -> list[str]:
        refs: list[str] = []
        for observation in observations:
            values = observation.get("attachment_refs", [])
            if isinstance(values, list):
                refs.extend(value for value in values if isinstance(value, str))
        return list(dict.fromkeys(refs))

    def clear(self) -> None:
        self.items.clear()

    def context(self) -> list[dict[str, Any]]:
        return [
            {
                "attachment_ref": item.attachment_ref,
                "media_type": item.media_type,
                "observation_id": item.observation_id,
            }
            for item in self.items.values()
        ]


_EVIDENCE_ACTIONS = frozenset({"search", "read_text", "view_page", "view_asset"})


@dataclass(slots=True, init=False)
class BudgetState:
    """One turn-local budget for external evidence acquisition."""

    max_evidence_actions: int
    max_no_progress: int
    evidence_actions_used: int
    billed_operation_keys: set[str]
    no_progress_streak: int
    stop_reason: str | None

    def __init__(
        self,
        max_evidence_actions: int | None = None,
        max_no_progress: int = 3,
        *,
        max_tool_calls: int | None = None,
        max_vision_calls: int | None = None,
    ) -> None:
        # The legacy names remain accepted for callers that construct this
        # internal value directly. Visual limits are intentionally ignored.
        selected = max_evidence_actions if max_evidence_actions is not None else max_tool_calls
        self.max_evidence_actions = selected if selected is not None else 12
        self.max_no_progress = max_no_progress
        self.evidence_actions_used = 0
        self.billed_operation_keys = set()
        self.no_progress_streak = 0
        self.stop_reason = None

    @property
    def tool_calls(self) -> int:
        return self.evidence_actions_used

    @tool_calls.setter
    def tool_calls(self, value: int) -> None:
        self.evidence_actions_used = value

    @property
    def max_tool_calls(self) -> int:
        return self.max_evidence_actions

    @max_tool_calls.setter
    def max_tool_calls(self, value: int) -> None:
        self.max_evidence_actions = value

    @property
    def max_vision_calls(self) -> int:
        # Compatibility projection only; it is not an independent quota.
        return self.max_evidence_actions

    @max_vision_calls.setter
    def max_vision_calls(self, _value: int) -> None:
        return

    def try_consume(self, action: str, logical_operation_key: str | None = None) -> bool:
        if action not in _EVIDENCE_ACTIONS:
            return True
        if logical_operation_key is None:
            return True
        if logical_operation_key in self.billed_operation_keys:
            return True
        if self.evidence_actions_used >= self.max_evidence_actions:
            self.stop_reason = self.stop_reason or "budget_exhausted"
            return False
        self.billed_operation_keys.add(logical_operation_key)
        self.evidence_actions_used += 1
        return True

    def release(self, logical_operation_key: str | None = None) -> None:
        """Return a reservation that was rejected before external evidence ran."""

        if logical_operation_key is None or logical_operation_key not in self.billed_operation_keys:
            return
        self.billed_operation_keys.remove(logical_operation_key)
        self.evidence_actions_used = max(self.evidence_actions_used - 1, 0)
        if self.stop_reason == "budget_exhausted" and self.evidence_actions_used < self.max_evidence_actions:
            self.stop_reason = None

    def can_attempt(self, name: str, logical_operation_key: str | None = None) -> bool:
        return self.try_consume(name, logical_operation_key)

    def consume(self, name: str, logical_operation_key: str | None = None) -> bool:
        return self.try_consume(name, logical_operation_key)

    def record(
        self,
        status: str,
        effect: Mapping[str, Any] | None = None,
        *,
        count_no_progress: bool = True,
    ) -> None:
        if not count_no_progress:
            return
        delta = effect or {}
        has_delta = any(
            isinstance(delta.get(key), int) and delta.get(key, 0) > 0
            for key in ("new_navigation", "new_actionable_handles", "new_observations", "new_state_changes")
        )
        if status == "progress" and has_delta:
            self.no_progress_streak = 0
        else:
            self.no_progress_streak += 1
        if self.no_progress_streak >= self.max_no_progress:
            self.stop_reason = self.stop_reason or "no_progress_limit"
        if self.evidence_actions_used >= self.max_evidence_actions:
            self.stop_reason = self.stop_reason or "budget_exhausted"

    @property
    def requires_finalization(self) -> bool:
        return self.stop_reason is not None

    def context(self) -> dict[str, Any]:
        return {
            "evidence_actions_remaining": max(self.max_evidence_actions - self.evidence_actions_used, 0),
            "no_progress_streak": self.no_progress_streak,
            "max_no_progress": self.max_no_progress,
            "stop_reason": self.stop_reason,
        }


@dataclass(slots=True)
class Observation:
    observation_id: str
    source_kind: str
    source_ref: dict[str, Any]
    text: str
    document_name: str
    metadata: dict[str, Any] = field(default_factory=dict)
    attachment_refs: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ResearchActionLink:
    """The declared purpose of one research call."""

    call_id: str
    tool_name: str
    evidence_task_id: str


@dataclass(frozen=True, slots=True)
class EvidenceLink:
    """A citable Observation associated with an open evidence task."""

    observation_id: str
    evidence_task_id: str
    source_call_id: str


@dataclass(frozen=True, slots=True)
class ObservationAdd:
    observation: Observation
    created: bool

    def __iter__(self):
        yield self.observation
        yield self.created

    def __getattr__(self, name: str) -> Any:
        return getattr(self.observation, name)


class ObservationRegistry:
    def __init__(self):
        self.items: dict[str, Observation] = {}
        self._by_identity: dict[tuple[object, ...], Observation] = {}

    @staticmethod
    def _identity(source_kind: str, source_ref: Mapping[str, Any]) -> tuple[object, ...]:
        return (
            source_kind,
            source_ref.get("doc_id"),
            source_ref.get("document_revision"),
            source_ref.get("node_id"),
            source_ref.get("physical_page"),
            source_ref.get("start_line"),
            source_ref.get("end_line"),
            source_ref.get("asset_id"),
            source_ref.get("parent_observation_id"),
            source_ref.get("finding_type"),
            source_ref.get("part_index"),
            source_ref.get("part_count"),
        )

    def find(self, source_kind: str, source_ref: Mapping[str, Any]) -> Observation | None:
        return self._by_identity.get(self._identity(source_kind, source_ref))

    def add(
        self,
        *,
        source_kind: str,
        source_ref: Mapping[str, Any],
        text: str,
        document_name: str,
        metadata: Mapping[str, Any] | None = None,
        attachment_refs: Sequence[str] | None = None,
    ) -> ObservationAdd:
        identity = self._identity(source_kind, source_ref)
        current = self._by_identity.get(identity)
        if current is not None:
            return ObservationAdd(current, False)
        observation = Observation(
            observation_id=f"obs_{len(self.items) + 1:03d}",
            source_kind=source_kind,
            source_ref=dict(source_ref),
            text=text,
            document_name=document_name,
            metadata=dict(metadata or {}),
            attachment_refs=list(attachment_refs or []),
        )
        self.items[observation.observation_id] = observation
        self._by_identity[identity] = observation
        return ObservationAdd(observation, True)

    def context(self, *, max_text: int | None = None) -> list[dict[str, Any]]:
        values: list[dict[str, Any]] = []
        for item in self.items.values():
            values.append(
                {
                    "observation_id": item.observation_id,
                    "source_kind": item.source_kind,
                    # Evidence is bounded when it is created.  Never silently
                    # shorten it while projecting state to the model.
                    "text": item.text,
                    "source_ref": _model_ref(item.source_ref),
                    "metadata": _safe_mapping(item.metadata),
                    "attachment_refs": list(item.attachment_refs),
                }
            )
        return values


def normalize_answer_evidence(
    text: str,
    evidence_ids: Sequence[str],
    observations: ObservationRegistry,
) -> tuple[str, list[str]]:
    provider_ids = [
        observation_id
        for match in _PROVIDER_CITATION_RE.finditer(text)
        for observation_id in _PROVIDER_OBSERVATION_RE.findall(match.group("references"))
        if observation_id in observations.items
    ]
    merged_ids = list(dict.fromkeys([*evidence_ids, *provider_ids]))
    return _PROVIDER_CITATION_RE.sub("", text).strip(), merged_ids


def _safe_mapping(value: Mapping[str, Any]) -> dict[str, Any]:
    return {
        str(key): item
        for key, item in value.items()
        if isinstance(key, str) and isinstance(item, (str, int, float, bool, type(None)))
    }


def _model_ref(value: Mapping[str, Any]) -> dict[str, Any]:
    allowed = {
        "doc_id",
        "node_id",
        "physical_page",
        "start_line",
        "end_line",
        "asset_id",
    }
    return {key: value[key] for key in allowed if key in value}


class CitationRegistry:
    def __init__(self, observations: ObservationRegistry, *, citation_offset: int = 0):
        self.observations = observations
        self.citation_offset = citation_offset
        self._by_observation: dict[str, CitationSnapshot] = {}
        self._by_identity: dict[tuple[object, ...], CitationSnapshot] = {}

    @staticmethod
    def _identity(source_kind: str, ref: Mapping[str, Any]) -> tuple[object, ...]:
        return (
            source_kind,
            ref.get("doc_id"),
            ref.get("document_revision"),
            ref.get("node_id"),
            ref.get("physical_page"),
            ref.get("start_line"),
            ref.get("end_line"),
            ref.get("asset_id"),
        )

    def citations_for(self, evidence_ids: Sequence[str]) -> list[CitationSnapshot]:
        citations: list[CitationSnapshot] = []
        seen: set[str] = set()
        for evidence_id in evidence_ids:
            if evidence_id in seen:
                continue
            seen.add(evidence_id)
            observation = self.observations.items.get(evidence_id)
            if observation is None:
                raise ResearchContractError(
                    "invalid_model_output",
                    "The answer cited unavailable evidence.",
                    status="error",
                )
            source = observation
            if observation.source_kind == "visual_finding":
                parent_id = observation.source_ref.get("parent_observation_id")
                parent = self.observations.items.get(parent_id) if isinstance(parent_id, str) else None
                if parent is None or parent.source_kind not in {"rendered_page", "asset"}:
                    raise ResearchContractError(
                        "invalid_evidence_reference",
                        "The visual finding has no valid visual source.",
                        status="error",
                    )
                source = parent
            if source.source_kind not in {"markdown_lines", "pdf_page", "rendered_page", "asset"}:
                raise ResearchContractError(
                    "invalid_evidence_reference",
                    "The answer cited an unsupported evidence source.",
                    status="error",
                )
            ref = source.source_ref
            identity = self._identity(source.source_kind, ref)
            citation = self._by_observation.get(evidence_id) or self._by_identity.get(identity)
            if citation is None:
                citation = CitationSnapshot(
                    citation_id=f"cite_{self.citation_offset + len(self._by_identity) + 1:03d}",
                    doc_id=str(ref["doc_id"]),
                    document_revision=str(ref["document_revision"]),
                    document_name=source.document_name,
                    source_kind=source.source_kind,
                    node_id=ref.get("node_id"),
                    physical_page=ref.get("physical_page"),
                    start_line=ref.get("start_line"),
                    end_line=ref.get("end_line"),
                    asset_id=ref.get("asset_id"),
                    availability="current",
                )
                self._by_identity[identity] = citation
            self._by_observation[evidence_id] = citation
            citations.append(citation)
        unique: list[CitationSnapshot] = []
        seen_ids: set[str] = set()
        for citation in citations:
            if citation.citation_id not in seen_ids:
                seen_ids.add(citation.citation_id)
                unique.append(citation)
        return unique


def _history_context(request: TurnRequest) -> tuple[dict[str, Any], set[str]]:
    selected: list[dict[str, Any]] = []
    history_ids: set[str] = set()
    history = request.public_history or request.recent_turns
    for turn in history:
        user_id = turn.user_message_id or f"history_user_{turn.turn_id}"
        assistant_id = turn.assistant_message_id or f"history_assistant_{turn.turn_id}"
        history_ids.update({user_id, assistant_id})
        selected.append(
            {
                "turn_id": turn.turn_id,
                "user_message_id": user_id,
                "assistant_message_id": assistant_id,
                "user": turn.user_content,
                "assistant": turn.assistant_content,
                "resolved_context": (
                    turn.resolved_context.model_dump(mode="json")
                    if turn.resolved_context is not None
                    else None
                ),
                "citation_locators": [
                    citation.model_dump(mode="json")
                    for citation in turn.citations
                    if citation.doc_id in request.scope_doc_ids
                ],
            }
        )
    # Public history is append-only for the life of the conversation.  Capacity
    # checks happen before a new turn is created; this projection never drops
    # older messages to make a request fit.
    return {"turns": selected, "history_message_ids": sorted(history_ids)}, history_ids


@dataclass(slots=True)
class ResearchContext:
    request: TurnRequest
    documents_by_id: dict[str, DocumentSummary]
    refs: RefRegistry
    handles: HandleRegistry
    observations: ObservationRegistry = field(default_factory=ObservationRegistry)
    attachments: AttachmentRegistry = field(default_factory=AttachmentRegistry)
    context_budget: ModelContextBudget = field(
        default_factory=lambda: ModelContextBudget(
            context_window_tokens=1_000_000,
            max_output_tokens=8_192,
        )
    )
    budget: BudgetState = field(default_factory=lambda: BudgetState(12, 3))
    recent_context: dict[str, Any] = field(default_factory=dict)
    history_message_ids: set[str] = field(default_factory=set)
    page_refs: dict[str, dict[str, Any]] = field(default_factory=dict)
    asset_refs: dict[str, dict[str, Any]] = field(default_factory=dict)
    pageindex_warnings: list[dict[str, Any]] = field(default_factory=list)
    tool_errors: list[dict[str, Any]] = field(default_factory=list)
    latest_navigation: list[dict[str, Any]] = field(default_factory=list)
    latest_effect: dict[str, Any] = field(default_factory=dict)
    executed_tool_calls: set[tuple[object, ...]] = field(default_factory=set)
    navigation_identities: set[str] = field(default_factory=set)
    objectives: list[str] = field(default_factory=list)
    vision_enabled: bool = False
    result_sets: dict[str, SearchResultSet] = field(default_factory=dict)
    result_set_keys: dict[str, str] = field(default_factory=dict)
    continuations: ContinuationRegistry | None = None
    replay: "ReplayLog" = field(default_factory=lambda: ReplayLog())
    control: "ControlState" = field(default_factory=lambda: ControlState())
    pending_visual_sources: set[str] = field(default_factory=set)
    shown_visual_sources: set[str] = field(default_factory=set)
    visual_finding_sources: set[str] = field(default_factory=set)
    ledger_trigger_count: int = 0
    research_action_links: list[dict[str, str]] = field(default_factory=list)
    evidence_links: list[dict[str, str]] = field(default_factory=list)
    _next_result_set_id: int = 1

    @classmethod
    def create(cls, request: TurnRequest) -> ResearchContext:
        recent_context, history_ids = _history_context(request)
        frozen_revisions = {
            item.doc_id: item.document_revision
            for item in request.documents
            if item.doc_id in request.scope_doc_ids
        }
        refs = RefRegistry(request.scope_doc_ids, pinned_revisions=frozen_revisions)
        revision_fingerprint = hashlib.sha256(
            json.dumps(
                sorted(refs.pinned_revisions.items()),
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        return cls(
            request=request,
            documents_by_id={document.doc_id: document for document in request.documents},
            refs=refs,
            # Search may expose a bounded candidate page and each inspected
            # node can add page/asset handles. Keep enough turn-local capacity
            # for a complete paper pass without making handles unbounded.
            handles=HandleRegistry(refs, max_handles=64),
            context_budget=ModelContextBudget(
                context_window_tokens=request.limits.context_window_tokens,
                max_output_tokens=request.limits.max_output_tokens,
                protocol_margin_tokens=request.limits.protocol_margin_tokens,
                finalization_margin_tokens=request.limits.finalization_margin_tokens,
                turn_input_soft_limit=request.limits.turn_input_soft_limit,
                turn_input_hard_limit=request.limits.turn_input_hard_limit,
            ),
            budget=BudgetState(
                max_evidence_actions=request.limits.max_actions,
                max_no_progress=request.limits.max_no_progress_actions,
            ),
            recent_context=recent_context,
            history_message_ids=history_ids,
            attachments=AttachmentRegistry(
                max_attachments=request.limits.max_attachments,
                max_bytes=request.limits.max_attachment_bytes,
            ),
            continuations=ContinuationRegistry(request.turn_id, revision_fingerprint),
        )

    @property
    def scope_fingerprint(self) -> str:
        if self.continuations is None:
            return ""
        return self.continuations.revision_fingerprint

    @property
    def scope_document_ids(self) -> list[str]:
        return [
            doc_id
            for doc_id in self.request.scope_doc_ids
            if doc_id in self.refs.scope_doc_ids
        ]

    @property
    def active_document_ids(self) -> list[str]:
        """Legacy alias kept for callers; the frozen scope is the only authority."""
        return self.scope_document_ids

    def create_result_set(
        self,
        *,
        source_call_id: str,
        bm25_query: str,
        semantic_query: str,
        objective: str,
        payload: Mapping[str, Any],
        effective_document_ids: Sequence[str],
    ) -> tuple[SearchResultSet, bool]:
        normalized = self._normalize_effective_doc_ids(effective_document_ids)
        key = json.dumps(
            [
                bm25_query.strip().casefold(),
                semantic_query.strip().casefold(),
                self.scope_fingerprint,
                normalized,
            ],
            ensure_ascii=True,
            separators=(",", ":"),
        )
        existing_id = self.result_set_keys.get(key)
        if existing_id is not None:
            return self.result_sets[existing_id], False
        result_set = SearchResultSet(
            search_result_set_id=f"srs_{self._next_result_set_id:04d}",
            source_call_id=source_call_id,
            bm25_query=bm25_query.strip(),
            semantic_query=semantic_query.strip(),
            objective=objective,
            scope_fingerprint=self.scope_fingerprint,
            effective_document_ids=tuple(normalized),
            mode_used=str(payload.get("mode_used", "auto")),
            warnings=tuple(dict(item) for item in payload.get("warnings", []) if isinstance(item, Mapping)),
            diagnostics=dict(payload.get("diagnostics", {})) if isinstance(payload.get("diagnostics"), Mapping) else {},
            document_matches=self._project_document_matches(payload.get("document_hits", [])),
            ordered_node_hits=tuple(dict(item) for item in payload.get("node_hits", []) if isinstance(item, Mapping)),
            visible_page_size=max(0, int(payload.get("visible_top_k", 0) or 0)),
        )
        self._next_result_set_id += 1
        self.result_sets[result_set.search_result_set_id] = result_set
        self.result_set_keys[key] = result_set.search_result_set_id
        self.replay.append(
            "SearchResultSetCreated",
            search_result_set_id=result_set.search_result_set_id,
            source_call_id=source_call_id,
            bm25_query=result_set.bm25_query,
            semantic_query=result_set.semantic_query,
            candidate_count=result_set.total_hits,
        )
        return result_set, True

    def _normalize_effective_doc_ids(self, values: Sequence[str]) -> list[str]:
        selected = {str(item) for item in values}
        return [
            doc_id
            for doc_id in self.scope_document_ids
            if doc_id in selected
        ]

    def _project_document_matches(self, raw_hits: object) -> tuple[dict[str, Any], ...]:
        projected: list[dict[str, Any]] = []
        if isinstance(raw_hits, list):
            for item in raw_hits:
                if not isinstance(item, Mapping):
                    continue
                doc_id = item.get("doc_id")
                if not isinstance(doc_id, str) or doc_id not in self.refs.scope_doc_ids:
                    continue
                projected.append(
                    {
                        "doc_id": doc_id,
                        "document_name": self.document_name(doc_id),
                        "rank": item.get("rank"),
                        "match_level": str(item.get("match_level", "document")),
                    }
                )
        return tuple(projected)

    def find_result_set(
        self,
        bm25_query: str,
        semantic_query: str,
        effective_document_ids: Sequence[str],
    ) -> SearchResultSet | None:
        normalized = self._normalize_effective_doc_ids(effective_document_ids)
        key = json.dumps(
            [
                bm25_query.strip().casefold(),
                semantic_query.strip().casefold(),
                self.scope_fingerprint,
                normalized,
            ],
            ensure_ascii=True,
            separators=(",", ":"),
        )
        result_set_id = self.result_set_keys.get(key)
        return self.result_sets.get(result_set_id) if result_set_id is not None else None

    def result_set_context(self) -> list[dict[str, Any]]:
        values = []
        for result_set in self.result_sets.values():
            visible_hits = [
                {
                    key: value
                    for key, value in item.items()
                    if key in {"doc_id", "node_id", "match_level", "rank", "retrieval_rank"}
                }
                for item in result_set.ordered_node_hits[: result_set.exposed_node_count]
            ]
            document_matches = [
                {
                    key: value
                    for key, value in item.items()
                    if key in {"doc_id", "document_name", "rank", "match_level"}
                }
                for item in result_set.document_matches
            ]
            values.append(
                {
                    "search_result_set_id": result_set.search_result_set_id,
                    "bm25_query": result_set.bm25_query,
                    "semantic_query": result_set.semantic_query,
                    "effective_document_ids": list(result_set.effective_document_ids),
                    "document_matches": document_matches,
                    "document_match_count": result_set.document_match_count,
                    "node_candidate_count": len(result_set.ordered_node_hits),
                    "exposed_node_count": result_set.exposed_node_count,
                    "visible_hits": visible_hits,
                    "total_hits": result_set.total_hits,
                }
            )
        return values

    def mark_visual_source_shown(self, observation_ids: Sequence[str]) -> None:
        for observation_id in observation_ids:
            if observation_id in self.pending_visual_sources:
                self.shown_visual_sources.add(observation_id)
                self.pending_visual_sources.discard(observation_id)

    def invalidate_revision_state(self) -> None:
        for handle in self.handles.items.values():
            handle.active = False
        if self.continuations is not None:
            self.continuations.invalidate()
        self.result_sets.clear()
        self.result_set_keys.clear()
        self.pending_visual_sources.clear()
        self.shown_visual_sources.clear()
        self.visual_finding_sources.clear()

    def document_name(self, doc_id: str) -> str:
        document = self.documents_by_id.get(doc_id)
        return document.doc_name if document else doc_id

    def document_revision(self, doc_id: str) -> str:
        document = self.documents_by_id.get(doc_id)
        if document is None:
            raise ResearchContractError("scope_violation", "The document is outside the frozen scope.")
        return document.document_revision

    def history_citation(self, source_turn_id: str, citation_id: str) -> CitationSnapshot:
        history = self.request.public_history or self.request.recent_turns
        for turn in history:
            if turn.turn_id != source_turn_id:
                continue
            for citation in turn.citations:
                if citation.citation_id != citation_id:
                    continue
                if citation.doc_id not in self.refs.scope_doc_ids:
                    raise ResearchContractError(
                        "scope_violation",
                        "Historical evidence must belong to the current frozen document scope.",
                        status="error",
                    )
                return citation
        raise ResearchContractError(
            "invalid_evidence_reference",
            "The historical citation is unavailable in this conversation.",
            status="error",
        )

    def history_citation_context(self) -> list[dict[str, Any]]:
        values: list[dict[str, Any]] = []
        history = self.request.public_history or self.request.recent_turns
        for turn in history:
            for citation in turn.citations:
                if citation.doc_id not in self.refs.scope_doc_ids:
                    continue
                values.append(
                    {
                        "source_turn_id": turn.turn_id,
                        "citation_id": citation.citation_id,
                        "doc_id": citation.doc_id,
                        "document_revision": citation.document_revision,
                        "document_name": citation.document_name,
                        "source_kind": citation.source_kind,
                    }
                )
        return values

    def record_tool_result(
        self,
        result: Mapping[str, Any],
        *,
        source_call_id: str | None = None,
        evidence_task_ids: Sequence[str] = (),
    ) -> None:
        objective = result.get("objective")
        if isinstance(objective, str) and objective not in self.objectives:
            self.objectives.append(objective)
        warnings = result.get("warnings")
        if isinstance(warnings, list) and warnings:
            self.pageindex_warnings = [dict(item) for item in warnings if isinstance(item, Mapping)][-3:]
        error = result.get("error")
        if isinstance(error, Mapping):
            safe_error = {
                "code": str(error.get("code", "internal_error")),
                "message": str(error.get("message", "Tool execution failed.")),
            }
            call_id = source_call_id or result.get("call_id")
            if isinstance(call_id, str) and call_id:
                safe_error["call_id"] = call_id
            task_ids = [item for item in evidence_task_ids if isinstance(item, str)][:16]
            if task_ids:
                safe_error["evidence_task_ids"] = task_ids
            self.tool_errors.append(safe_error)
            self.tool_errors = self.tool_errors[-3:]
        navigation = result.get("navigation")
        if isinstance(navigation, list) and navigation:
            self.latest_navigation = [dict(item) for item in navigation if isinstance(item, Mapping)][-8:]
        effect = result.get("effect")
        if isinstance(effect, Mapping):
            self.latest_effect = {
                str(key): int(value) if isinstance(value, int) else value
                for key, value in effect.items()
                if isinstance(key, str)
            }
        if result.get("status") in {"progress", "blocked", "error"} or result.get("observations"):
            self.ledger_trigger_count += 1

    def register_navigation(self, values: Sequence[Mapping[str, Any]]) -> int:
        import json

        created = 0
        for value in values:
            identity = json.dumps(dict(value), ensure_ascii=True, sort_keys=True, default=str)
            if identity not in self.navigation_identities:
                self.navigation_identities.add(identity)
                created += 1
        return created

    def recovery_model_context(self, *, reason: str) -> dict[str, Any]:
        """Project restored semantic state without introducing a second authority."""

        ledger = self.control.ledger
        evidence_ids_by_task: dict[str, list[str]] = {}
        if ledger is not None:
            for item in ledger.items:
                if item.kind == "evidence_task":
                    evidence_ids_by_task[item.item_id] = list(item.evidence_ids)
        for link in self.evidence_links:
            task_id = link.get("evidence_task_id")
            observation_id = link.get("observation_id")
            if (
                task_id not in evidence_ids_by_task
                or not isinstance(observation_id, str)
                or observation_id not in self.observations.items
                or observation_id in evidence_ids_by_task[task_id]
            ):
                continue
            evidence_ids_by_task[task_id].append(observation_id)

        evidence_by_task: list[dict[str, Any]] = []
        for task_id, evidence_ids in evidence_ids_by_task.items():
            observations = []
            for evidence_id in evidence_ids:
                observation = self.observations.items.get(evidence_id)
                if observation is None:
                    continue
                observations.append(
                    {
                        "observation_id": observation.observation_id,
                        "source_kind": observation.source_kind,
                        "text": observation.text,
                        "document_name": observation.document_name,
                        "source_ref": _model_ref(observation.source_ref),
                        "metadata": _safe_mapping(observation.metadata),
                    }
                )
            evidence_by_task.append(
                {
                    "evidence_task_id": task_id,
                    "observations": observations,
                }
            )

        continuations = []
        for record in self.continuations.active() if self.continuations is not None else ():
            value: dict[str, Any] = {
                "continuation_id": record.continuation_id,
                "kind": record.source_kind,
            }
            if record.source_kind == "search_result_set":
                result_set = self.result_sets.get(record.source_id)
                if result_set is not None:
                    value["remaining"] = max(
                        0,
                        result_set.total_hits - record.next_position,
                    )
            continuations.append(value)

        ledger_context = None
        if ledger is not None:
            ledger_context = {
                "ledger_id": ledger.ledger_id,
                "version": ledger.version,
                "items": [
                    item.model_dump(
                        mode="json",
                        exclude={"created_at", "updated_at"},
                    )
                    for item in ledger.items
                ],
            }
        return {
            "type": "authoritative_recovery_state",
            "recovery_reason": reason,
            "ledger": ledger_context,
            "evidence_by_task": evidence_by_task,
            "active_navigation": {
                "handles": self.handles.context(),
                "continuations": continuations,
            },
            "control": {
                "remaining_evidence_actions": max(
                    self.budget.max_evidence_actions
                    - self.budget.evidence_actions_used,
                    0,
                ),
                "must_finalize": bool(
                    self.control.must_finalize
                    or self.budget.requires_finalization
                    or self.context_budget.must_finalize
                ),
                "stop_reason": self.control.stop_reason or self.budget.stop_reason,
            },
        }

    def model_context(self, *, recovery_reason: str | None = None) -> dict[str, Any]:
        documents = [
            {
                "doc_id": document.doc_id,
                "doc_name": document.doc_name,
                "document_type": document.document_type,
                "page_count": document.page_count,
                "line_count": document.line_count,
            }
            for doc_id in self.request.scope_doc_ids
            if (document := self.documents_by_id.get(doc_id)) is not None
            and document.doc_id in self.refs.scope_doc_ids
        ]
        allowed_scope = {
            "scope_fingerprint": self.scope_fingerprint,
            "documents": documents,
        }
        current_turn = {
            "turn_id": self.request.turn_id,
            "user_message_id": self.request.user_message_id,
            "raw_question": self.request.question,
            "resolved_context": (
                self.request.resolved_context.model_dump(mode="json")
                if self.request.resolved_context is not None
                else None
            ),
        }
        context = {
            # Keep legacy keys for in-process test and compatibility sessions.
            # Provider requests use the append-only sections below.
            "question": self.request.question,
            "recent_context": self.recent_context,
            "scope": allowed_scope,
            "conversation_history": self.recent_context,
            "allowed_scope": allowed_scope,
            "current_turn": current_turn,
            "research_state": {
                "objectives": self.objectives[-5:],
                "observations": self.observations.context(),
                "handles": self.handles.context(),
                "navigation": self.latest_navigation,
                "effect": self.latest_effect,
                "warnings": self.pageindex_warnings,
                "tool_errors": self.tool_errors,
                "attachments": self.attachments.context(),
                "search_result_sets": self.result_set_context(),
                "ledger": self.control.ledger.model_dump(mode="json") if self.control.ledger else None,
                "open_items": [
                    item.model_dump(mode="json")
                    for item in self.control.open_items()
                ],
                "ledger_audit_events": [
                    event.model_dump(mode="json")
                    for event in self.control.audit_events[-8:]
                ],
                "ledger_item_states": self.control.item_states(),
                "replay_events": self.replay.since(max(0, len(self.replay.events) - 8)),
                "research_action_links": list(self.research_action_links[-32:]),
                "evidence_links": list(self.evidence_links[-64:]),
                "history_citations": self.history_citation_context(),
            },
            "capabilities": {
                "vision_enabled": self.vision_enabled,
                "tools": [
                    "search",
                    "inspect",
                    "read_text",
                    "locate_page",
                    "manage_research_ledger",
                    *(["view_page", "view_asset"] if self.vision_enabled else []),
                ],
            },
            "budget": self.budget.context(),
            "context_budget": self.context_budget.context(),
        }
        if recovery_reason is not None:
            context["recovery_state"] = self.recovery_model_context(
                reason=recovery_reason
            )
        return context


class FrozenStateModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class TurnEnvelope(FrozenStateModel):
    """Immutable identity and public context for one application turn."""

    turn_id: str = Field(min_length=1)
    conversation_id: str = Field(min_length=1)
    question: str = Field(min_length=1)
    public_history: tuple[Mapping[str, Any], ...] = ()
    scope: tuple[Mapping[str, Any], ...] = ()
    capabilities: Mapping[str, Any] = Field(default_factory=dict)
    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    protocol_version: str = "research-function-loop.v2"
    prompt_version: str = "research-prompt.v8"
    tool_schema_version: str = "research-tools.v6"


class SearchResultSet(FrozenStateModel):
    """Complete, immutable snapshot of one PageIndex search response."""

    search_result_set_id: str = Field(min_length=1, max_length=120)
    source_call_id: str = Field(min_length=1, max_length=160)
    bm25_query: str = Field(min_length=1, max_length=1000)
    semantic_query: str = Field(min_length=1, max_length=1000)
    objective: str = Field(min_length=1, max_length=240)
    scope_fingerprint: str = Field(min_length=1, max_length=160)
    effective_document_ids: tuple[str, ...] = ()
    mode_used: str = Field(min_length=1, max_length=80)
    warnings: tuple[Mapping[str, Any], ...] = ()
    diagnostics: Mapping[str, Any] = Field(default_factory=dict)
    document_matches: tuple[Mapping[str, Any], ...] = ()
    ordered_node_hits: tuple[Mapping[str, Any], ...] = ()
    visible_page_size: int = Field(ge=0)
    exposed_node_count: int = Field(default=0, ge=0)

    @property
    def total_hits(self) -> int:
        return len(self.ordered_node_hits)

    @property
    def document_match_count(self) -> int:
        return len(self.document_matches)

    def visible_hits(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self.ordered_node_hits[: self.visible_page_size]]

    def hits_after(self, position: int, page_size: int) -> tuple[list[dict[str, Any]], int | None]:
        if position < 0 or page_size <= 0:
            raise ValueError("position and page_size must be positive")
        values = self.ordered_node_hits
        page = [dict(item) for item in values[position : position + page_size]]
        next_position = position + len(page)
        return page, next_position if next_position < len(values) else None


class ContinuationRecord(FrozenStateModel):
    continuation_id: str = Field(min_length=1, max_length=160)
    turn_id: str = Field(min_length=1)
    document_revision_fingerprint: str = Field(min_length=1)
    source_kind: Literal["search_result_set", "pageindex"]
    source_id: str = Field(min_length=1)
    next_position: int = Field(ge=0)
    payload: Mapping[str, Any] = Field(default_factory=dict)


class ContinuationRegistry:
    """One-shot continuation tokens bound to the current turn and revision."""

    def __init__(self, turn_id: str, revision_fingerprint: str):
        self.turn_id = turn_id
        self.revision_fingerprint = revision_fingerprint
        self._items: dict[str, ContinuationRecord] = {}
        self._consumed: set[str] = set()
        self._next_id = 1

    def issue(
        self,
        *,
        source_kind: Literal["search_result_set", "pageindex"],
        source_id: str,
        next_position: int,
        payload: Mapping[str, Any] | None = None,
    ) -> ContinuationRecord:
        token = f"cont_{self._next_id:06d}"
        self._next_id += 1
        record = ContinuationRecord(
            continuation_id=token,
            turn_id=self.turn_id,
            document_revision_fingerprint=self.revision_fingerprint,
            source_kind=source_kind,
            source_id=source_id,
            next_position=next_position,
            payload=dict(payload or {}),
        )
        self._items[token] = record
        return record

    def consume(self, continuation_id: str, *, turn_id: str | None = None, revision_fingerprint: str | None = None) -> ContinuationRecord:
        record = self._items.get(continuation_id)
        if record is None:
            raise ResearchContractError("invalid_continuation", "The continuation is unknown or expired.")
        if continuation_id in self._consumed:
            raise ResearchContractError("continuation_consumed", "The continuation was already consumed.")
        if turn_id is not None and record.turn_id != turn_id:
            raise ResearchContractError("invalid_continuation", "The continuation belongs to another turn.")
        if revision_fingerprint is not None and record.document_revision_fingerprint != revision_fingerprint:
            raise ResearchContractError("stale_revision", "The continuation belongs to a stale document revision.", status="error")
        self._consumed.add(continuation_id)
        return record

    def invalidate(self) -> None:
        self._consumed.update(self._items)

    def active(self) -> tuple[ContinuationRecord, ...]:
        return tuple(record for token, record in self._items.items() if token not in self._consumed)


class ReplayLog:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def append(self, kind: str, **payload: Any) -> dict[str, Any]:
        event = {"kind": kind, **payload}
        self.events.append(event)
        return dict(event)

    def since(self, offset: int = 0) -> tuple[dict[str, Any], ...]:
        return tuple(dict(item) for item in self.events[offset:])


@dataclass(slots=True)
class ControlState:
    """System-owned turn-local Ledger and bounded terminal-attempt state."""

    ledger: ResearchLedger | None = None
    ledger_history: list[ResearchLedger] = field(default_factory=list)
    audit_events: list[LedgerAuditEvent] = field(default_factory=list)
    declared_item_ids: set[str] = field(default_factory=set)
    ledger_sequence: int = 0
    response_requirement_sequence: int = 0
    evidence_task_sequence: int = 0
    audit_sequence: int = 0
    must_finalize: bool = False
    stop_reason: str | None = None
    finalization_entered: bool = False
    terminal_submission_rejections: int = 0
    terminal_submission_failed: bool = False
    terminal_attempts: list[dict[str, Any]] = field(default_factory=list)

    def enter_finalization(self, reason: str | None = None) -> None:
        self.finalization_entered = True
        self.must_finalize = True
        if reason:
            self.stop_reason = reason

    def reject_terminal_submission(self) -> int:
        self.terminal_submission_rejections += 1
        self.terminal_submission_failed = True
        return self.terminal_submission_rejections

    def _new_item(self, item: LedgerItemInput) -> LedgerItem:
        if item.kind == "response_requirement":
            self.response_requirement_sequence += 1
            item_id = f"rr_{self.response_requirement_sequence:03d}"
            values = {"requirement": item.text, "question": None}
        else:
            self.evidence_task_sequence += 1
            item_id = f"et_{self.evidence_task_sequence:03d}"
            values = {"requirement": None, "question": item.text}
        now = utc_now()
        return LedgerItem(item_id=item_id, kind=item.kind, created_at=now, updated_at=now, **values)

    def _event(self, operation: Literal["create", "add", "update"], ids: Sequence[str], note: str) -> LedgerAuditEvent:
        self.audit_sequence += 1
        return LedgerAuditEvent(
            event_id=f"ledger_event_{self.audit_sequence:03d}",
            version=self.ledger_sequence,
            operation=operation,
            affected_item_ids=list(ids),
            note=note,
        )

    def _commit(self, items: Sequence[LedgerItem], event: LedgerAuditEvent) -> ResearchLedger:
        next_ledger = ResearchLedger(
            ledger_id="ledger_001",
            version=self.ledger_sequence,
            items=list(items),
            audit_events=[*self.audit_events, event],
        )
        self.ledger = next_ledger
        self.ledger_history.append(next_ledger)
        self.audit_events.append(event)
        self.declared_item_ids.update(item.item_id for item in items)
        return next_ledger

    def create_ledger(self, new_items: Sequence[LedgerItemInput]) -> ResearchLedger:
        if self.ledger is not None:
            raise ResearchContractError("duplicate_without_progress", "A Research Ledger already exists.")
        if not new_items:
            raise ResearchContractError("invalid_ledger_revision", "create requires at least one item.", status="error")
        items = [self._new_item(item) for item in new_items]
        self.ledger_sequence = 1
        return self._commit(items, self._event("create", [item.item_id for item in items], "Ledger created"))

    def add_items(self, new_items: Sequence[LedgerItemInput]) -> ResearchLedger:
        if self.ledger is None:
            raise ResearchContractError("ledger_required", "A Ledger must be created before adding items.", status="error")
        if not new_items:
            raise ResearchContractError("invalid_ledger_revision", "add requires at least one item.", status="error")
        items = [*self.ledger.items, *[self._new_item(item) for item in new_items]]
        self.ledger_sequence += 1
        return self._commit(items, self._event("add", [item.item_id for item in items[-len(new_items):]], "Ledger items added"))

    def update_items(self, updates: Sequence[LedgerUpdate]) -> ResearchLedger:
        if self.ledger is None:
            raise ResearchContractError("ledger_required", "A Ledger must be created before updating items.", status="error")
        by_id = {item.item_id: item for item in self.ledger.items}
        next_items = list(self.ledger.items)
        changed = False
        for update in updates:
            item = by_id.get(update.item_id)
            if item is None:
                raise ResearchContractError("evidence_task_unknown", "The Ledger item is unknown.", status="error")
            if item.status != "open":
                if item.model_dump(mode="json") == item.model_copy(update={
                    "status": update.status, "resolution": update.resolution, "reason": update.reason,
                    "evidence_ids": update.evidence_ids, "history_citation_refs": update.history_citation_refs,
                }).model_dump(mode="json"):
                    continue
                raise ResearchContractError(
                    "invalid_ledger_revision",
                    f"Ledger item {item.item_id} is terminal ({item.status}) and cannot be reopened or changed.",
                    status="error",
                )
            if update.status == "open":
                raise ResearchContractError(
                    "invalid_ledger_revision",
                    f"Ledger item {item.item_id} is open and must be closed with a non-open terminal status.",
                    status="error",
                )
            values = update.model_dump(mode="json", exclude={"item_id"})
            values["updated_at"] = utc_now()
            next_item = item.model_copy(update=values)
            try:
                next_items[next_items.index(item)] = LedgerItem.model_validate(next_item.model_dump(mode="json"))
            except ValueError as exc:
                raise ResearchContractError("invalid_ledger_revision", "The Ledger update is invalid for this item kind.", status="error") from exc
            changed = True
        if not changed:
            return self.ledger
        self.ledger_sequence += 1
        return self._commit(next_items, self._event("update", [item.item_id for item in updates], "Ledger items updated"))

    def set_ledger(self, ledger: ResearchLedger) -> None:
        """Restore a system-generated snapshot without accepting model IDs."""
        self.ledger = ledger
        self.ledger_history = [ResearchLedger.model_validate(ledger.model_dump(mode="json"))]
        self.audit_events = list(ledger.audit_events)
        self.declared_item_ids = {item.item_id for item in ledger.items}
        self.ledger_sequence = ledger.version
        self.audit_sequence = len(self.audit_events)
        self.response_requirement_sequence = max((int(item.item_id[3:]) for item in ledger.items if item.item_id.startswith("rr_")), default=0)
        self.evidence_task_sequence = max((int(item.item_id[3:]) for item in ledger.items if item.item_id.startswith("et_")), default=0)

    def open_items(self) -> tuple[LedgerItem, ...]:
        if self.ledger is None:
            return ()
        return tuple(item for item in self.ledger.items if item.status == "open")

    def all_items(self) -> tuple[LedgerItem, ...]:
        return tuple(self.ledger.items) if self.ledger is not None else ()

    def all_terminal(self) -> bool:
        return self.ledger is None or not self.open_items()

    def item_states(self) -> list[dict[str, Any]]:
        return [
            {
                "item_id": item.item_id,
                "kind": item.kind,
                "status": item.status,
                "resolution": item.resolution,
                "reason": item.reason,
                "evidence_ids": list(item.evidence_ids),
            }
            for item in self.all_items()
        ]


def derive_research_status(
    items: Sequence[LedgerItem],
) -> Literal["complete", "partial", "insufficient"]:
    """Derive the public status from every project's terminal disposition."""

    dispositions = []
    for item in items:
        value = item.get("status") if isinstance(item, Mapping) else getattr(item, "status", None)
        if value is not None:
            dispositions.append(value)
    if not dispositions:
        return "insufficient"
    effective = any(value in {"satisfied", "supported", "conflicted"} for value in dispositions)
    limited = any(value in {"unsatisfied", "insufficient", "blocked"} for value in dispositions)
    if effective and limited:
        return "partial"
    if effective:
        return "complete"
    return "insufficient"


__all__ = [
    "Attachment",
    "AttachmentRegistry",
    "BudgetState",
    "CitationRegistry",
    "HandleRecord",
    "HandleRegistry",
    "Observation",
    "ObservationAdd",
    "ObservationRegistry",
    "EvidenceLink",
    "ResearchActionLink",
    "RefRegistry",
    "ResearchContext",
    "ResearchContractError",
    "TerminalSubmissionExhausted",
    "TerminalValidationError",
    "ContinuationRecord",
    "ContinuationRegistry",
    "ControlState",
    "derive_research_status",
    "LedgerItem",
    "LedgerItemInput",
    "FrozenStateModel",
    "ReplayLog",
    "ResearchLedger",
    "SearchResultSet",
    "TurnEnvelope",
    "normalize_answer_evidence",
]

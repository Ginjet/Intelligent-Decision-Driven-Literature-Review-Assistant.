"""Per-turn registries that make evidence, lifecycle, and budget rules executable."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import re
from typing import Any

from ..domain import CitationSnapshot, DocumentSummary, TurnRequest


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


class RefRegistry:
    def __init__(self, scope_doc_ids: Sequence[str]):
        self.scope_doc_ids = set(scope_doc_ids)
        self.pinned_revisions: dict[str, str] = {}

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


class HandleRegistry:
    """Own opaque handles for one turn; PageIndex never sees these IDs."""

    def __init__(self, refs: RefRegistry, *, max_handles: int = 24):
        self.refs = refs
        self.max_handles = max_handles
        self.items: dict[str, HandleRecord] = {}

    def create(
        self,
        *,
        kind: str,
        ref: Mapping[str, Any],
        objective: str,
        created_action: int,
        remaining_uses: int = 2,
    ) -> HandleRecord:
        if len(self.items) >= self.max_handles:
            raise ResearchContractError(
                "budget_exhausted",
                "The turn has reached its handle limit.",
            )
        checked = self.refs.accept(ref)
        handle = HandleRecord(
            handle_id=f"h_{len(self.items) + 1:03d}",
            kind=kind,
            ref=checked,
            objective=objective,
            created_action=created_action,
            remaining_uses=max(1, remaining_uses),
        )
        self.items[handle.handle_id] = handle
        return handle

    def resolve(
        self,
        value: object,
        *,
        expected_kinds: set[str] | None = None,
        consume: bool = False,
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
            record.remaining_uses -= 1
            if record.remaining_uses <= 0 or record.kind in {"candidate", "node"}:
                record.active = False
        return checked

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


@dataclass(slots=True)
class BudgetState:
    max_tool_calls: int
    max_vision_calls: int
    max_no_progress: int
    tool_calls: int = 0
    vision_calls: int = 0
    no_progress_streak: int = 0
    stop_reason: str | None = None

    def can_attempt(self, name: str) -> bool:
        if self.tool_calls >= self.max_tool_calls:
            self.stop_reason = self.stop_reason or "budget_exhausted"
            return False
        if name in {"view_page", "view_asset"} and self.vision_calls >= self.max_vision_calls:
            self.stop_reason = self.stop_reason or "vision_budget_exhausted"
            return False
        return True

    def consume(self, name: str) -> bool:
        if not self.can_attempt(name):
            return False
        self.tool_calls += 1
        if name in {"view_page", "view_asset"}:
            self.vision_calls += 1
        return True

    def record(self, status: str) -> None:
        if status == "progress":
            self.no_progress_streak = 0
        else:
            self.no_progress_streak += 1
        if self.no_progress_streak >= self.max_no_progress:
            self.stop_reason = self.stop_reason or "no_progress_limit"
        if self.tool_calls >= self.max_tool_calls:
            self.stop_reason = self.stop_reason or "budget_exhausted"

    @property
    def requires_finalization(self) -> bool:
        return self.stop_reason is not None

    def context(self) -> dict[str, Any]:
        return {
            "tool_calls_remaining": max(self.max_tool_calls - self.tool_calls, 0),
            "vision_calls_remaining": max(self.max_vision_calls - self.vision_calls, 0),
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
    ) -> Observation:
        identity = self._identity(source_kind, source_ref)
        current = self._by_identity.get(identity)
        if current is not None:
            return current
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
        return observation

    def context(self, *, max_text: int = 12000) -> list[dict[str, Any]]:
        values: list[dict[str, Any]] = []
        for item in self.items.values():
            values.append(
                {
                    "observation_id": item.observation_id,
                    "source_kind": item.source_kind,
                    "text": item.text[:max_text],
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
    def __init__(self, observations: ObservationRegistry):
        self.observations = observations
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
            ref = observation.source_ref
            identity = self._identity(observation.source_kind, ref)
            citation = self._by_observation.get(evidence_id) or self._by_identity.get(identity)
            if citation is None:
                citation = CitationSnapshot(
                    citation_id=f"cite_{len(self._by_identity) + 1:03d}",
                    doc_id=str(ref["doc_id"]),
                    document_revision=str(ref["document_revision"]),
                    document_name=observation.document_name,
                    source_kind=observation.source_kind,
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
    total = 0
    for turn in reversed(request.recent_turns):
        size = len(turn.user_content) + len(turn.assistant_content)
        if total + size > request.limits.max_recent_chars:
            continue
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
                "citation_locators": [
                    citation.model_dump(mode="json") for citation in turn.citations
                ],
            }
        )
        total += size
    selected.reverse()
    return {"turns": selected, "history_message_ids": sorted(history_ids)}, history_ids


@dataclass(slots=True)
class ResearchContext:
    request: TurnRequest
    documents_by_id: dict[str, DocumentSummary]
    refs: RefRegistry
    handles: HandleRegistry
    observations: ObservationRegistry = field(default_factory=ObservationRegistry)
    attachments: AttachmentRegistry = field(default_factory=AttachmentRegistry)
    budget: BudgetState = field(default_factory=lambda: BudgetState(12, 3, 3))
    recent_context: dict[str, Any] = field(default_factory=dict)
    history_message_ids: set[str] = field(default_factory=set)
    page_refs: dict[str, dict[str, Any]] = field(default_factory=dict)
    asset_refs: dict[str, dict[str, Any]] = field(default_factory=dict)
    pageindex_warnings: list[dict[str, Any]] = field(default_factory=list)
    tool_errors: list[dict[str, Any]] = field(default_factory=list)
    latest_navigation: list[dict[str, Any]] = field(default_factory=list)
    executed_tool_calls: set[tuple[str, str]] = field(default_factory=set)
    objectives: list[str] = field(default_factory=list)
    vision_enabled: bool = False

    @classmethod
    def create(cls, request: TurnRequest) -> ResearchContext:
        recent_context, history_ids = _history_context(request)
        refs = RefRegistry(request.scope_doc_ids)
        return cls(
            request=request,
            documents_by_id={document.doc_id: document for document in request.documents},
            refs=refs,
            handles=HandleRegistry(refs),
            budget=BudgetState(
                request.limits.max_actions,
                request.limits.max_visual_actions,
                request.limits.max_no_progress_actions,
            ),
            recent_context=recent_context,
            history_message_ids=history_ids,
            attachments=AttachmentRegistry(
                max_attachments=request.limits.max_attachments,
                max_bytes=request.limits.max_attachment_bytes,
            ),
        )

    def document_name(self, doc_id: str) -> str:
        document = self.documents_by_id.get(doc_id)
        return document.doc_name if document else doc_id

    def document_revision(self, doc_id: str, requested: object = None) -> str:
        document = self.documents_by_id.get(doc_id)
        if document is None:
            raise ResearchContractError("scope_violation", "The document is outside the frozen scope.")
        if requested is not None and requested != document.document_revision:
            raise ResearchContractError("stale_revision", "The requested revision is not active.", status="error")
        return document.document_revision

    def record_tool_result(self, result: Mapping[str, Any]) -> None:
        objective = result.get("objective")
        if isinstance(objective, str) and objective not in self.objectives:
            self.objectives.append(objective)
        warnings = result.get("warnings")
        if isinstance(warnings, list):
            self.pageindex_warnings = [
                dict(item) for item in warnings if isinstance(item, Mapping)
            ][-3:]
        error = result.get("error")
        if isinstance(error, Mapping):
            self.tool_errors.append(
                {
                    "code": str(error.get("code", "internal_error")),
                    "message": str(error.get("message", "Tool execution failed.")),
                }
            )
            self.tool_errors = self.tool_errors[-3:]
        navigation = result.get("navigation")
        self.latest_navigation = [
            dict(item) for item in navigation if isinstance(item, Mapping)
        ][-8:] if isinstance(navigation, list) else []

    def model_context(self) -> dict[str, Any]:
        return {
            "question": self.request.question,
            "recent_context": self.recent_context,
            "scope": {
                "documents": [
                    {
                        "doc_id": document.doc_id,
                        "doc_name": document.doc_name,
                        "document_type": document.document_type,
                        "page_count": document.page_count,
                        "line_count": document.line_count,
                    }
                    for document in self.documents_by_id.values()
                    if document.doc_id in self.refs.scope_doc_ids
                ]
            },
            "research_state": {
                "objectives": self.objectives[-5:],
                "observations": self.observations.context(),
                "handles": self.handles.context(),
                "navigation": self.latest_navigation,
                "warnings": self.pageindex_warnings,
                "tool_errors": self.tool_errors,
                "attachments": self.attachments.context(),
            },
            "capabilities": {
                "vision_enabled": self.vision_enabled,
                "tools": [
                    "search",
                    "inspect",
                    "read_text",
                    "locate_page",
                    *(["view_page", "view_asset"] if self.vision_enabled else []),
                ],
            },
            "budget": self.budget.context(),
        }


__all__ = [
    "Attachment",
    "AttachmentRegistry",
    "BudgetState",
    "CitationRegistry",
    "HandleRecord",
    "HandleRegistry",
    "Observation",
    "ObservationRegistry",
    "RefRegistry",
    "ResearchContext",
    "ResearchContractError",
    "normalize_answer_evidence",
]

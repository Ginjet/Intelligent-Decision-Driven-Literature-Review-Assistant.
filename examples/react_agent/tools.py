"""Model-facing tools built exclusively on the public PageIndex HTTP API."""

from __future__ import annotations

import base64
import binascii
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Literal

from pydantic import Field, ValidationError

from .contracts import (
    AssetRef,
    DocumentRef,
    EvidenceAssessment,
    ImageInput,
    LineRangeRef,
    NodeRef,
    PageRef,
    StrictModel,
    ToolObservation,
)
from .pageindex_client import PageIndexHttpError, PageIndexTransportError
from .state import AgentRunState, CandidatePool


class ToolContractError(ValueError):
    """Raised when a model argument or PageIndex response violates a contract."""


class _DecisionArguments(StrictModel):
    decision_summary: str = Field(min_length=1)
    evidence_assessment: EvidenceAssessment | None = None


class _ListDocumentsArguments(_DecisionArguments):
    cursor: str | None = None
    limit: int | None = Field(default=None, ge=1)


class _SearchDocumentsArguments(_DecisionArguments):
    query: str = Field(min_length=1)
    purpose: str = Field(min_length=1)
    mode: Literal["auto", "semantic", "bm25", "fusion"] = "auto"
    doc_ids: list[str] | None = None
    bm25_union_top_k: int = Field(default=0, ge=0)
    allow_degraded: bool = False


class _InspectCandidatesArguments(_DecisionArguments):
    pool_id: str = Field(min_length=1)
    count: int = Field(ge=1)


class _NodeDescriptorsArguments(_DecisionArguments):
    node_refs: list[NodeRef] = Field(min_length=1)


class _DocumentTreeArguments(_DecisionArguments):
    document_ref: DocumentRef
    token_budget: int = Field(ge=1)


class _NodeGuideArguments(_DecisionArguments):
    node_ref: NodeRef
    cursor: str | None = None
    limit: int | None = Field(default=None, ge=1)


class _ReadNodeTextArguments(_DecisionArguments):
    node_refs: list[NodeRef] = Field(min_length=1)


class _ViewPagesArguments(_DecisionArguments):
    page_refs: list[PageRef] = Field(min_length=1)


class _ExplorePageWindowArguments(_DecisionArguments):
    anchor_page_ref: PageRef
    before: int = Field(default=1, ge=0, le=5)
    after: int = Field(default=1, ge=0, le=5)


class _ViewAssetsArguments(_DecisionArguments):
    asset_refs: list[AssetRef] = Field(min_length=1)


def batch_values(payload: dict[str, object], expected: int) -> list[dict[str, object]]:
    """Decode one ordered PageIndex batch without hiding per-item errors."""

    results = payload.get("results")
    if not isinstance(results, list) or len(results) != expected:
        raise ToolContractError("Batch response length does not match request")
    values: list[dict[str, object]] = []
    for index, item in enumerate(results):
        if not isinstance(item, dict) or item.get("input_index") != index:
            raise ToolContractError("Batch response order is invalid")
        error = item.get("error")
        if isinstance(error, dict):
            values.append({"error": error})
            continue
        value = item.get("value")
        if not isinstance(value, dict):
            raise ToolContractError("Batch result requires value or error")
        values.append(value)
    return values


def _dict_list(value: object, field: str) -> list[dict[str, object]]:
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ToolContractError(f"{field} must be a list of objects")
    return list(value)


def _ref_payload(ref: StrictModel | Mapping[str, object]) -> dict[str, object]:
    if isinstance(ref, StrictModel):
        return ref.model_dump()
    return dict(ref)


def _document_ref_from(value: Mapping[str, object]) -> DocumentRef:
    return DocumentRef.model_validate(
        {
            "doc_id": value.get("doc_id"),
            "document_revision": value.get("document_revision"),
        }
    )


def _node_ref_from(value: Mapping[str, object]) -> NodeRef:
    return NodeRef.model_validate(
        {
            "doc_id": value.get("doc_id"),
            "document_revision": value.get("document_revision"),
            "node_id": value.get("node_id"),
        }
    )


def _tree_nodes(tree: object) -> Iterable[dict[str, object]]:
    if isinstance(tree, dict):
        yield tree
        children = tree.get("nodes")
        if children is not None:
            yield from _tree_nodes(children)
    elif isinstance(tree, list):
        for item in tree:
            yield from _tree_nodes(item)


class ToolExecutor:
    """Validate, execute, trace, and normalize Agent navigation and observation tools."""

    _descriptions = {
        "list_documents": "List current documents and their safe descriptors.",
        "search_documents": "Search PageIndex and create a locally pageable candidate pool.",
        "inspect_more_candidates": "Read the next unseen window from an existing candidate pool.",
        "get_node_descriptors": "Resolve registered node references to navigation descriptors.",
        "get_document_tree": "Read a registered document tree when it fits a token budget.",
        "get_node_guide": "Read a registered node's parent, self, and direct children.",
        "read_node_text": "Read actual Markdown or parsed PDF text and create observations, not final evidence.",
        "explore_page_window": "Discover candidate PDF pages adjacent to an observed candidate page without treating them as evidence.",
        "view_pages": "Attach candidate PDF pages as images and create observations, not final evidence.",
        "view_assets": "Attach candidate extracted assets as images and create observations, not final evidence.",
    }

    def __init__(
        self,
        client: object,
        trace: object,
        *,
        candidate_batch_size: int,
        vision_enabled: bool,
    ) -> None:
        if isinstance(candidate_batch_size, bool) or candidate_batch_size < 1:
            raise ValueError("candidate_batch_size must be a positive integer")
        self.client = client
        self.trace = trace
        self.candidate_batch_size = candidate_batch_size
        self.vision_enabled = vision_enabled
        self._handlers: dict[str, Callable[..., ToolObservation]] = {
            "list_documents": self.list_documents,
            "search_documents": self.search_documents,
            "inspect_more_candidates": self.inspect_more_candidates,
            "get_node_descriptors": self.get_node_descriptors,
            "get_document_tree": self.get_document_tree,
            "get_node_guide": self.get_node_guide,
            "read_node_text": self.read_node_text,
            "explore_page_window": self.explore_page_window,
            "view_pages": self.view_pages,
            "view_assets": self.view_assets,
        }
        self._argument_models: dict[str, type[StrictModel]] = {
            "list_documents": _ListDocumentsArguments,
            "search_documents": _SearchDocumentsArguments,
            "inspect_more_candidates": _InspectCandidatesArguments,
            "get_node_descriptors": _NodeDescriptorsArguments,
            "get_document_tree": _DocumentTreeArguments,
            "get_node_guide": _NodeGuideArguments,
            "read_node_text": _ReadNodeTextArguments,
            "explore_page_window": _ExplorePageWindowArguments,
            "view_pages": _ViewPagesArguments,
            "view_assets": _ViewAssetsArguments,
        }

    def specs(self) -> list[dict[str, object]]:
        names = list(self._handlers)
        if not self.vision_enabled:
            names = [name for name in names if name not in {"view_pages", "view_assets"}]
        return [
            {
                "type": "function",
                "name": name,
                "description": self._descriptions[name],
                "parameters": self._argument_models[name].model_json_schema(),
            }
            for name in names
        ]

    def execute(
        self,
        name: str,
        arguments: dict[str, object],
        state: AgentRunState,
        *,
        step: int,
    ) -> ToolObservation:
        handler = self._handlers.get(name)
        if handler is None or (not self.vision_enabled and name in {"view_pages", "view_assets"}):
            raise ToolContractError(f"Unknown Agent tool: {name}")
        try:
            validated = self._argument_models[name].model_validate(arguments)
        except ValidationError as exc:
            raise ToolContractError(f"Invalid arguments for {name}: {exc}") from exc
        return handler(state, step=step, **validated.model_dump())

    def _run(
        self,
        name: str,
        state: AgentRunState,
        arguments: dict[str, object],
        decision_summary: str,
        step: int,
        operation: Callable[[], ToolObservation],
    ) -> ToolObservation:
        started = time.perf_counter()
        self.trace.tool_started(step, name, arguments, decision_summary)
        try:
            observation = operation()
        except PageIndexHttpError as exc:
            if exc.code == "stale_revision":
                self._invalidate_stale_refs(state, exc.details)
            elapsed = (time.perf_counter() - started) * 1000
            error = {
                "code": exc.code,
                "message": exc.message,
                "details": exc.details,
                "status": exc.status,
                "retryable": exc.status >= 500,
            }
            self.trace.tool_failed(step, name, elapsed, error)
            return ToolObservation(payload={"tool_error": error}, made_progress=False)
        except PageIndexTransportError as exc:
            elapsed = (time.perf_counter() - started) * 1000
            error = {
                "code": "pageindex_transport_error",
                "message": str(exc),
                "retryable": True,
            }
            self.trace.tool_failed(step, name, elapsed, error)
            return ToolObservation(payload={"tool_error": error}, made_progress=False)
        except (ToolContractError, ValueError) as exc:
            elapsed = (time.perf_counter() - started) * 1000
            error = {
                "code": "tool_contract_error",
                "message": str(exc),
                "retryable": False,
            }
            self.trace.tool_failed(step, name, elapsed, error)
            return ToolObservation(payload={"tool_error": error}, made_progress=False)
        elapsed = (time.perf_counter() - started) * 1000
        self.trace.tool_completed(
            step,
            name,
            elapsed,
            self._summary(observation),
            observation.payload,
        )
        return observation

    @staticmethod
    def _summary(observation: ToolObservation) -> dict[str, object]:
        payload = observation.payload
        summary: dict[str, object] = {"made_progress": observation.made_progress}
        for key in (
            "pool_id",
            "candidate_count",
            "remaining_candidates",
            "evidence_count",
            "images",
            "observation_ids",
            "tool_error",
        ):
            if key in payload:
                summary[key] = payload[key]
        if "candidates" in payload and isinstance(payload["candidates"], list):
            summary["candidate_count"] = len(payload["candidates"])
        if "evidence" in payload and isinstance(payload["evidence"], list):
            summary["evidence_count"] = len(payload["evidence"])
        return summary

    @staticmethod
    def _apply_assessment(
        state: AgentRunState, assessment: EvidenceAssessment | dict[str, object] | None
    ) -> None:
        if assessment is None:
            return
        state.latest_assessment = (
            assessment
            if isinstance(assessment, EvidenceAssessment)
            else EvidenceAssessment.model_validate(assessment)
        )

    @staticmethod
    def _invalidate_stale_refs(state: AgentRunState, details: object) -> None:
        if not isinstance(details, Mapping):
            return
        doc_id = details.get("doc_id")
        revision = details.get("requested_revision") or details.get("document_revision")
        if not isinstance(doc_id, str):
            return
        registry = state.refs
        registry.invalidate_document(
            doc_id,
            revision if isinstance(revision, str) else None,
        )

    @staticmethod
    def _invalidate_batch_stale(
        state: AgentRunState,
        value: Mapping[str, object],
        ref: DocumentRef,
    ) -> None:
        error = value.get("error")
        if isinstance(error, Mapping) and error.get("code") == "stale_revision":
            state.refs.invalidate_document(ref.doc_id, ref.document_revision)

    def list_documents(
        self,
        state: AgentRunState,
        *,
        decision_summary: str,
        step: int,
        cursor: str | None = None,
        limit: int | None = None,
        evidence_assessment: EvidenceAssessment | dict[str, object] | None = None,
    ) -> ToolObservation:
        arguments = {"cursor": cursor, "limit": limit}

        def operation() -> ToolObservation:
            self._apply_assessment(state, evidence_assessment)
            listed = self.client.list_documents(cursor=cursor, limit=limit, step=step)
            refs = _dict_list(listed.get("documents"), "documents")
            validated: list[DocumentRef] = []
            for raw in refs:
                ref = _document_ref_from(raw)
                state.refs.add_document(ref)
                validated.append(ref)
            descriptors = (
                batch_values(
                    self.client.document_descriptors(
                        [ref.model_dump() for ref in validated], step=step
                    ),
                    len(validated),
                )
                if validated
                else []
            )
            for ref, value in zip(validated, descriptors, strict=True):
                self._invalidate_batch_stale(state, value, ref)
            return ToolObservation(
                payload={"documents": descriptors, "next_cursor": listed.get("next_cursor")},
                made_progress=bool(validated),
            )

        return self._run(
            "list_documents", state, arguments, decision_summary, step, operation
        )

    def search_documents(
        self,
        state: AgentRunState,
        *,
        query: str,
        purpose: str,
        mode: str,
        decision_summary: str,
        step: int,
        doc_ids: list[str] | None = None,
        bm25_union_top_k: int = 0,
        allow_degraded: bool = False,
        evidence_assessment: EvidenceAssessment | dict[str, object] | None = None,
    ) -> ToolObservation:
        arguments: dict[str, object] = {
            "query": query,
            "purpose": purpose,
            "mode": mode,
            "bm25_union_top_k": bm25_union_top_k,
            "allow_degraded": allow_degraded,
        }
        if doc_ids is not None:
            arguments["doc_ids"] = doc_ids

        def operation() -> ToolObservation:
            self._apply_assessment(state, evidence_assessment)
            request: dict[str, object] = {
                "query": query,
                "mode": mode,
                "bm25_union_top_k": bm25_union_top_k,
                "allow_degraded": allow_degraded,
            }
            if doc_ids is not None:
                request["doc_ids"] = doc_ids
            result = self.client.search(request, step=step)
            node_hits = _dict_list(result.get("node_hits"), "node_hits")
            document_hits = _dict_list(result.get("document_hits"), "document_hits")
            for raw in document_hits:
                state.refs.add_document(_document_ref_from(raw))
            for raw in node_hits:
                ref = _node_ref_from(raw)
                state.refs.add_node(ref)
                state.refs.add_document(
                    DocumentRef(doc_id=ref.doc_id, document_revision=ref.document_revision)
                )
            pool_id = state.next_pool_id()
            pool = CandidatePool(
                pool_id=pool_id,
                query=query,
                purpose=purpose,
                node_hits=node_hits,
            )
            state.candidate_pools[pool_id] = pool
            first = pool.take_next(self.candidate_batch_size)
            candidates = self._describe_hits(state, first, step)
            payload = {
                "pool_id": pool_id,
                "query": query,
                "purpose": purpose,
                "candidates": candidates,
                "candidate_count": len(candidates),
                "candidate_pool_size": len(node_hits),
                "remaining_candidates": len(node_hits) - pool.cursor,
                "document_hits": document_hits,
                "mode_used": result.get("mode_used"),
                "visible_top_k": result.get("visible_top_k"),
                "warnings": result.get("warnings", []),
                "diagnostics": result.get("diagnostics", {}),
            }
            return ToolObservation(payload=payload, made_progress=bool(node_hits or document_hits))

        return self._run(
            "search_documents", state, arguments, decision_summary, step, operation
        )

    def _describe_hits(
        self, state: AgentRunState, hits: list[dict[str, object]], step: int
    ) -> list[dict[str, object]]:
        if not hits:
            return []
        refs = [_node_ref_from(hit).model_dump() for hit in hits]
        values = batch_values(self.client.node_descriptors(refs, step=step), len(refs))
        candidates: list[dict[str, object]] = []
        for hit, value in zip(hits, values, strict=True):
            candidate = dict(hit)
            ref = _node_ref_from(hit)
            self._invalidate_batch_stale(state, value, ref)
            if "error" in value:
                candidate["descriptor_error"] = value["error"]
            else:
                candidate["descriptor"] = value
                state.observed_nodes[
                    (ref.doc_id, ref.document_revision, ref.node_id)
                ] = value
                self._register_visual_candidates(state, ref, value)
            candidates.append(candidate)
        return candidates

    def inspect_more_candidates(
        self,
        state: AgentRunState,
        *,
        pool_id: str,
        count: int,
        decision_summary: str,
        step: int,
        evidence_assessment: EvidenceAssessment | dict[str, object] | None = None,
    ) -> ToolObservation:
        arguments = {"pool_id": pool_id, "count": count}

        def operation() -> ToolObservation:
            self._apply_assessment(state, evidence_assessment)
            try:
                pool = state.candidate_pools[pool_id]
            except KeyError as exc:
                raise ToolContractError(f"Unknown candidate pool: {pool_id}") from exc
            hits = pool.take_next(count)
            candidates = self._describe_hits(state, hits, step)
            return ToolObservation(
                payload={
                    "pool_id": pool_id,
                    "candidates": candidates,
                    "candidate_count": len(candidates),
                    "remaining_candidates": len(pool.node_hits) - pool.cursor,
                },
                made_progress=bool(candidates),
            )

        return self._run(
            "inspect_more_candidates", state, arguments, decision_summary, step, operation
        )

    def get_node_descriptors(
        self,
        state: AgentRunState,
        *,
        node_refs: list[NodeRef | dict[str, object]],
        decision_summary: str,
        step: int,
        evidence_assessment: EvidenceAssessment | dict[str, object] | None = None,
    ) -> ToolObservation:
        arguments = {"node_refs": [_ref_payload(ref) for ref in node_refs]}

        def operation() -> ToolObservation:
            self._apply_assessment(state, evidence_assessment)
            refs = [NodeRef.model_validate(ref) for ref in node_refs]
            for ref in refs:
                state.refs.require_node(ref)
            values = batch_values(
                self.client.node_descriptors(
                    [ref.model_dump() for ref in refs], step=step
                ),
                len(refs),
            )
            new_count = 0
            for ref, value in zip(refs, values, strict=True):
                self._invalidate_batch_stale(state, value, ref)
                if "error" in value:
                    continue
                key = (ref.doc_id, ref.document_revision, ref.node_id)
                if key not in state.observed_nodes or state.observed_nodes[key] != value:
                    new_count += 1
                state.observed_nodes[key] = value
                self._register_visual_candidates(state, ref, value)
            return ToolObservation(
                payload={"descriptors": values}, made_progress=new_count > 0
            )

        return self._run(
            "get_node_descriptors", state, arguments, decision_summary, step, operation
        )

    def get_document_tree(
        self,
        state: AgentRunState,
        *,
        document_ref: DocumentRef | dict[str, object],
        token_budget: int,
        decision_summary: str,
        step: int,
        evidence_assessment: EvidenceAssessment | dict[str, object] | None = None,
    ) -> ToolObservation:
        raw_ref = _ref_payload(document_ref)
        arguments = {"document_ref": raw_ref, "token_budget": token_budget}

        def operation() -> ToolObservation:
            self._apply_assessment(state, evidence_assessment)
            ref = DocumentRef.model_validate(document_ref)
            state.refs.require_document(ref)
            result = self.client.document_tree(ref.model_dump(), token_budget, step=step)
            new_count = 0
            tree = result.get("tree")
            if tree is not None:
                for raw in _tree_nodes(tree):
                    node_id = raw.get("node_id")
                    if not isinstance(node_id, str) or not node_id:
                        raise ToolContractError("Document tree node is missing node_id")
                    node_ref = NodeRef(
                        doc_id=str(raw.get("doc_id", ref.doc_id)),
                        document_revision=str(
                            raw.get("document_revision", ref.document_revision)
                        ),
                        node_id=node_id,
                    )
                    key = (node_ref.doc_id, node_ref.document_revision, node_ref.node_id)
                    if key not in state.refs.nodes:
                        new_count += 1
                    state.refs.add_node(node_ref)
                    state.observed_nodes[key] = dict(raw)
                    self._register_visual_candidates(state, node_ref, raw)
            root_nodes = result.get("root_nodes")
            if root_nodes is not None:
                if not isinstance(root_nodes, list):
                    raise ToolContractError("Document tree root_nodes must be a list")
                for raw in root_nodes:
                    if not isinstance(raw, dict):
                        raise ToolContractError("Document tree root node must be an object")
                    node_id = raw.get("node_id")
                    if not isinstance(node_id, str) or not node_id:
                        raise ToolContractError("Document tree root node is missing node_id")
                    node_ref = NodeRef(
                        doc_id=ref.doc_id,
                        document_revision=ref.document_revision,
                        node_id=node_id,
                    )
                    key = (node_ref.doc_id, node_ref.document_revision, node_ref.node_id)
                    if key not in state.refs.nodes:
                        new_count += 1
                    state.refs.add_node(node_ref)
                    state.observed_nodes[key] = {
                        **raw,
                        "doc_id": ref.doc_id,
                        "document_revision": ref.document_revision,
                    }
                    self._register_visual_candidates(
                        state,
                        node_ref,
                        state.observed_nodes[key],
                    )
            return ToolObservation(payload=result, made_progress=new_count > 0)

        return self._run(
            "get_document_tree", state, arguments, decision_summary, step, operation
        )

    def get_node_guide(
        self,
        state: AgentRunState,
        *,
        node_ref: NodeRef | dict[str, object],
        decision_summary: str,
        step: int,
        cursor: str | None = None,
        limit: int | None = None,
        evidence_assessment: EvidenceAssessment | dict[str, object] | None = None,
    ) -> ToolObservation:
        raw_ref = _ref_payload(node_ref)
        arguments = {"node_ref": raw_ref, "cursor": cursor, "limit": limit}

        def operation() -> ToolObservation:
            self._apply_assessment(state, evidence_assessment)
            ref = NodeRef.model_validate(node_ref)
            state.refs.require_node(ref)
            request: dict[str, object] = {"node_ref": ref.model_dump()}
            if cursor is not None:
                request["cursor"] = cursor
            if limit is not None:
                request["limit"] = limit
            result = self.client.node_guide(request, step=step)
            doc_id = result.get("doc_id")
            revision = result.get("document_revision")
            if doc_id != ref.doc_id or revision != ref.document_revision:
                raise ToolContractError("Node guide identity does not match the request")
            new_count = 0
            guide_items: list[dict[str, object]] = []
            parent = result.get("parent")
            if parent is not None:
                if not isinstance(parent, dict):
                    raise ToolContractError("Node guide parent must be an object or null")
                guide_items.append(parent)
            node = result.get("node")
            if not isinstance(node, dict):
                raise ToolContractError("Node guide node must be an object")
            guide_items.append(node)
            guide_items.extend(_dict_list(result.get("children"), "children"))
            for item in guide_items:
                node_id = item.get("node_id")
                if not isinstance(node_id, str) or not node_id:
                    raise ToolContractError("Node guide item is missing node_id")
                discovered = NodeRef(
                    doc_id=ref.doc_id,
                    document_revision=ref.document_revision,
                    node_id=node_id,
                )
                key = (discovered.doc_id, discovered.document_revision, discovered.node_id)
                if key not in state.observed_nodes or state.observed_nodes[key] != item:
                    new_count += 1
                state.refs.add_node(discovered)
                state.observed_nodes[key] = dict(item)
            return ToolObservation(payload=result, made_progress=new_count > 0)

        return self._run(
            "get_node_guide", state, arguments, decision_summary, step, operation
        )

    def read_node_text(
        self,
        state: AgentRunState,
        *,
        node_refs: list[NodeRef | dict[str, object]],
        decision_summary: str,
        step: int,
        evidence_assessment: EvidenceAssessment | dict[str, object] | None = None,
    ) -> ToolObservation:
        arguments = {"node_refs": [_ref_payload(ref) for ref in node_refs]}

        def operation() -> ToolObservation:
            self._apply_assessment(state, evidence_assessment)
            refs = [NodeRef.model_validate(ref) for ref in node_refs]
            for ref in refs:
                state.refs.require_node(ref)
            located = batch_values(
                self.client.evidence_refs(
                    [ref.model_dump() for ref in refs], step=step
                ),
                len(refs),
            )
            line_requests: list[dict[str, object]] = []
            line_origins: list[int] = []
            page_requests: list[dict[str, object]] = []
            page_origins: list[tuple[int, int]] = []
            per_input_pages: dict[int, list[dict[str, object]]] = {}
            evidence: list[dict[str, object] | None] = [None] * len(refs)
            for index, (ref, locator) in enumerate(zip(refs, located, strict=True)):
                self._invalidate_batch_stale(state, locator, ref)
                if "error" in locator:
                    evidence[index] = {"node_ref": ref.model_dump(), "error": locator["error"]}
                    continue
                line_range = locator.get("line_range")
                if isinstance(line_range, dict):
                    line_ref = LineRangeRef.model_validate(line_range)
                    state.refs.add_line(line_ref)
                    line_origins.append(index)
                    line_requests.append(line_ref.model_dump())
                    continue
                raw_pages = locator.get("page_refs")
                raw_assets = locator.get("extracted_asset_refs")
                if not isinstance(raw_pages, list) or not isinstance(raw_assets, list):
                    raise ToolContractError(
                        "Evidence ref must contain a line range or PDF page and asset refs"
                    )
                pages: list[dict[str, object]] = []
                for page_index, raw_page in enumerate(raw_pages):
                    page_ref = PageRef.model_validate(raw_page)
                    state.refs.add_page(page_ref)
                    pages.append(page_ref.model_dump())
                    page_origins.append((index, page_index))
                    page_requests.append(page_ref.model_dump())
                per_input_pages[index] = pages
                for raw_asset in raw_assets:
                    state.refs.add_asset(AssetRef.model_validate(raw_asset))

            line_values = (
                batch_values(self.client.line_ranges(line_requests, step=step), len(line_requests))
                if line_requests
                else []
            )
            page_values = (
                batch_values(self.client.parsed_pages(page_requests, step=step), len(page_requests))
                if page_requests
                else []
            )
            for original, line_ref, value in zip(
                line_origins, line_requests, line_values, strict=True
            ):
                node_ref = refs[original]
                self._invalidate_batch_stale(
                    state,
                    value,
                    LineRangeRef.model_validate(line_ref),
                )
                if "error" in value:
                    evidence[original] = {
                        "node_ref": node_ref.model_dump(),
                        "error": value["error"],
                    }
                    continue
                record = {
                    "kind": "text",
                    "node_ref": node_ref.model_dump(),
                    "text": str(value.get("text", "")),
                    "blocks": value.get("blocks", []),
                    "visual_candidates": [],
                    "citation_sources": [
                        {
                            "source_kind": "markdown_lines",
                            "doc_id": node_ref.doc_id,
                            "document_revision": node_ref.document_revision,
                            "document_name": self._document_name(state, node_ref.doc_id),
                            "node_id": node_ref.node_id,
                            "start_line": line_ref["start_line"],
                            "end_line": line_ref["end_line"],
                        }
                    ],
                }
                evidence[original] = record

            grouped_page_results: dict[
                int, list[tuple[dict[str, object], dict[str, object]]]
            ] = {}
            for (original, page_index), value in zip(
                page_origins, page_values, strict=True
            ):
                raw_page = per_input_pages[original][page_index]
                page_ref = PageRef.model_validate(raw_page)
                self._invalidate_batch_stale(state, value, page_ref)
                grouped_page_results.setdefault(original, []).append(
                    (raw_page, value)
                )
            for original in per_input_pages:
                node_ref = refs[original]
                citation_sources: list[dict[str, object]] = []
                texts: list[str] = []
                blocks: list[object] = []
                visual_candidates: list[dict[str, object]] = []
                errors: list[object] = []
                for raw_page, value in grouped_page_results.get(original, []):
                    if "error" in value:
                        errors.append(value["error"])
                        continue
                    page_ref = PageRef.model_validate(value.get("page_ref", raw_page))
                    citation_sources.append(
                        {
                            "source_kind": "pdf_page",
                            "doc_id": node_ref.doc_id,
                            "document_revision": node_ref.document_revision,
                            "document_name": self._document_name(state, node_ref.doc_id),
                            "node_id": node_ref.node_id,
                            "physical_page": page_ref.physical_page,
                        }
                    )
                    text = value.get("text")
                    if isinstance(text, str) and text:
                        texts.append(text)
                    if isinstance(value.get("blocks"), list):
                        blocks.extend(value["blocks"])
                    visual_candidates.append(
                        {"type": "rendered_page", "page_ref": page_ref.model_dump()}
                    )
                    for raw_asset in value.get("asset_refs", []):
                        asset_ref = AssetRef.model_validate(raw_asset)
                        state.refs.add_asset(asset_ref)
                        visual_candidates.append(
                            {"type": "asset", "asset_ref": asset_ref.model_dump()}
                        )
                record = {
                    "kind": "text",
                    "node_ref": node_ref.model_dump(),
                    "text": "\n\n".join(texts),
                    "blocks": blocks,
                    "visual_candidates": visual_candidates,
                    "citation_sources": citation_sources,
                }
                if not citation_sources:
                    record = {
                        "node_ref": node_ref.model_dump(),
                        "error": (
                            errors[0]
                            if errors
                            else {
                                "code": "evidence_unavailable",
                                "message": "No readable PDF pages were returned.",
                            }
                        ),
                    }
                if errors:
                    record["errors"] = errors
                evidence[original] = record

            normalized: list[dict[str, object]] = []
            new_count = 0
            for item in evidence:
                if item is None:
                    raise ToolContractError("Evidence response could not be reassembled")
                if "error" not in item:
                    stored, created = state.observations.add(item)
                    normalized.append(stored)
                    new_count += int(created)
                else:
                    normalized.append(item)
            return ToolObservation(
                payload={"evidence": normalized, "evidence_count": len(normalized)},
                made_progress=new_count > 0,
            )

        return self._run(
            "read_node_text", state, arguments, decision_summary, step, operation
        )

    @staticmethod
    def _register_visual_candidates(
        state: AgentRunState,
        node_ref: NodeRef,
        descriptor: Mapping[str, object],
    ) -> None:
        """Register only backend-provided visual locators as viewable candidates."""

        raw_items = descriptor.get("visual_items")
        if raw_items is None:
            return
        if not isinstance(raw_items, list):
            raise ToolContractError("visual_items must be a list")
        for item in raw_items:
            if not isinstance(item, Mapping):
                raise ToolContractError("visual_items must contain objects")
            page = item.get("page")
            if page is not None:
                state.refs.add_page(
                    PageRef(
                        doc_id=node_ref.doc_id,
                        document_revision=node_ref.document_revision,
                        physical_page=page,
                    )
                )
            asset_id = item.get("asset_id")
            if asset_id is not None:
                state.refs.add_asset(
                    AssetRef(
                        doc_id=node_ref.doc_id,
                        document_revision=node_ref.document_revision,
                        asset_id=asset_id,
                    )
                )

    @staticmethod
    def _document_name(state: AgentRunState, doc_id: str) -> str:
        for descriptor in state.observed_nodes.values():
            name = descriptor.get("doc_name")
            if descriptor.get("doc_id") == doc_id and isinstance(name, str) and name:
                return name
        return doc_id

    def view_pages(
        self,
        state: AgentRunState,
        *,
        page_refs: list[PageRef | dict[str, object]],
        decision_summary: str,
        step: int,
        evidence_assessment: EvidenceAssessment | dict[str, object] | None = None,
    ) -> ToolObservation:
        arguments = {"page_refs": [_ref_payload(ref) for ref in page_refs]}

        def operation() -> ToolObservation:
            if not self.vision_enabled:
                raise ToolContractError("Visual tools are disabled for this model profile")
            self._apply_assessment(state, evidence_assessment)
            refs = [PageRef.model_validate(ref) for ref in page_refs]
            for ref in refs:
                state.refs.require_page(ref)
            values = batch_values(
                self.client.rendered_pages([ref.model_dump() for ref in refs], step=step),
                len(refs),
            )
            return self._image_observation(state, refs, values, source_kind="rendered_page")

        return self._run("view_pages", state, arguments, decision_summary, step, operation)

    def explore_page_window(
        self,
        state: AgentRunState,
        *,
        anchor_page_ref: PageRef | dict[str, object],
        before: int,
        after: int,
        decision_summary: str,
        step: int,
        evidence_assessment: EvidenceAssessment | dict[str, object] | None = None,
    ) -> ToolObservation:
        anchor_payload = _ref_payload(anchor_page_ref)
        arguments = {
            "anchor_page_ref": anchor_payload,
            "before": before,
            "after": after,
        }

        def operation() -> ToolObservation:
            self._apply_assessment(state, evidence_assessment)
            anchor = PageRef.model_validate(anchor_page_ref)
            state.refs.require_page(anchor)
            values = batch_values(
                self.client.document_descriptors(
                    [
                        {
                            "doc_id": anchor.doc_id,
                            "document_revision": anchor.document_revision,
                        }
                    ],
                    step=step,
                ),
                1,
            )
            descriptor = values[0]
            self._invalidate_batch_stale(state, descriptor, anchor)
            if "error" in descriptor:
                return ToolObservation(
                    payload={"tool_error": descriptor["error"]}, made_progress=False
                )
            page_count = descriptor.get("page_count")
            if isinstance(page_count, bool) or not isinstance(page_count, int):
                raise ToolContractError("PDF document descriptor requires page_count")
            start = max(1, anchor.physical_page - before)
            end = min(page_count, anchor.physical_page + after)
            refs = [
                PageRef(
                    doc_id=anchor.doc_id,
                    document_revision=anchor.document_revision,
                    physical_page=page,
                )
                for page in range(start, end + 1)
            ]
            before_count = len(state.refs.pages)
            for ref in refs:
                state.refs.add_page(ref)
            return ToolObservation(
                payload={
                    "anchor_page_ref": anchor.model_dump(),
                    "candidate_page_refs": [ref.model_dump() for ref in refs],
                    "page_count": page_count,
                },
                made_progress=len(state.refs.pages) > before_count,
            )

        return self._run(
            "explore_page_window", state, arguments, decision_summary, step, operation
        )

    def view_assets(
        self,
        state: AgentRunState,
        *,
        asset_refs: list[AssetRef | dict[str, object]],
        decision_summary: str,
        step: int,
        evidence_assessment: EvidenceAssessment | dict[str, object] | None = None,
    ) -> ToolObservation:
        arguments = {"asset_refs": [_ref_payload(ref) for ref in asset_refs]}

        def operation() -> ToolObservation:
            if not self.vision_enabled:
                raise ToolContractError("Visual tools are disabled for this model profile")
            self._apply_assessment(state, evidence_assessment)
            refs = [AssetRef.model_validate(ref) for ref in asset_refs]
            for ref in refs:
                state.refs.require_asset(ref)
            values = batch_values(
                self.client.assets([ref.model_dump() for ref in refs], step=step), len(refs)
            )
            return self._image_observation(state, refs, values, source_kind="asset")

        return self._run("view_assets", state, arguments, decision_summary, step, operation)

    def _image_observation(
        self,
        state: AgentRunState,
        refs: list[PageRef] | list[AssetRef],
        values: list[dict[str, object]],
        *,
        source_kind: Literal["rendered_page", "asset"],
    ) -> ToolObservation:
        images: list[ImageInput] = []
        metadata: list[dict[str, object]] = []
        total_bytes = 0
        for ref, value in zip(refs, values, strict=True):
            self._invalidate_batch_stale(state, value, ref)
            if "error" in value:
                metadata.append({"error": value["error"]})
                continue
            media_type = value.get("media_type")
            encoded = value.get("data_base64")
            if not isinstance(media_type, str) or not media_type.startswith("image/"):
                raise ToolContractError("Visual evidence requires an image media type")
            if not isinstance(encoded, str) or not encoded:
                raise ToolContractError("Visual evidence is missing base64 data")
            try:
                decoded = base64.b64decode(encoded, validate=True)
            except (ValueError, binascii.Error) as exc:
                raise ToolContractError("Visual evidence contains invalid base64 data") from exc
            if not decoded:
                raise ToolContractError("Visual evidence decoded to an empty image")
            citation_source: dict[str, Any] = {
                "source_kind": source_kind,
                "doc_id": ref.doc_id,
                "document_revision": ref.document_revision,
                "document_name": self._document_name(state, ref.doc_id),
            }
            if isinstance(ref, PageRef):
                citation_source["physical_page"] = ref.physical_page
            else:
                citation_source["asset_id"] = ref.asset_id
            stored, _created = state.observations.add(
                {
                    "kind": "visual",
                    "source_kind": source_kind,
                    "locator": ref.model_dump(),
                    "citation_sources": [citation_source],
                }
            )
            observation_id = str(stored["observation_id"])
            images.append(
                ImageInput(
                    media_type=media_type,
                    data_base64=encoded,
                    observation_id=observation_id,
                )
            )
            total_bytes += len(decoded)
            item = {
                "media_type": media_type,
                "bytes": len(decoded),
                "observation_id": observation_id,
            }
            metadata.append(item)
        observation_ids = [item.observation_id for item in images]
        payload: dict[str, object] = {
            "images": len(images),
            "bytes": total_bytes,
            "observation_ids": observation_ids,
            "items": metadata,
        }
        if len(images) == 1:
            payload["media_type"] = images[0].media_type
        return ToolObservation(payload=payload, images=images, made_progress=bool(images))


__all__ = ["ToolContractError", "ToolExecutor", "batch_values"]

"""Business-oriented research tools over the PageIndex HTTP capability view."""

from __future__ import annotations

import base64
from collections.abc import Mapping, Sequence
import json
from typing import Any

from ..domain import PublicFailure
from ..ports import PageIndexResearchView
from .contracts import ToolResult
from .state import HandleRecord, ResearchContext, ResearchContractError


_VISUAL_TOOL_NAMES = frozenset({"view_page", "view_asset"})
_MAX_BATCH_ITEMS = 3
_MAX_CANDIDATE_HANDLES = 8
_MAX_TREE_TOKEN_BUDGET = 4000
_MAX_OBJECTIVE_LENGTH = 240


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


def _error_result(objective: str, code: str, message: str, *, status: str = "blocked", retryable: bool = False) -> dict[str, Any]:
    return ToolResult(
        objective=objective,
        status=status,  # type: ignore[arg-type]
        error={"code": code, "message": message, "retryable": retryable},
    ).model_dump(mode="json")


def _public_warning(value: object) -> dict[str, Any] | None:
    if isinstance(value, PublicFailure):
        return {"code": value.failure_code, "message": value.public_message}
    if not isinstance(value, Mapping):
        return None
    code = value.get("code")
    message = value.get("message")
    if not isinstance(code, str) or not isinstance(message, str):
        return None
    return {"code": code[:80], "message": message[:500]}


class ResearchTools:
    def __init__(
        self,
        view: PageIndexResearchView,
        context: ResearchContext,
        *,
        vision: bool = False,
    ) -> None:
        self.view = view
        self.context = context
        self.vision = vision

    def schemas(self) -> list[dict[str, Any]]:
        batch_limit = min(_MAX_BATCH_ITEMS, self.context.request.limits.max_batch_items)
        nullable_string = {"type": ["string", "null"]}
        nullable_integer = {"type": ["integer", "null"]}
        nullable_handles = {
            "type": ["array", "null"],
            "items": {"type": "string"},
            "maxItems": batch_limit,
        }
        schemas = [
            {
                "name": "search",
                "description": "Find navigation handles for one information objective. Results are not evidence.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "objective": {"type": "string", "minLength": 1, "maxLength": _MAX_OBJECTIVE_LENGTH},
                        "query": {"type": "string", "minLength": 1},
                    },
                    "required": ["objective", "query"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "inspect",
                "description": "Inspect document or node navigation to choose the next read.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "objective": {"type": "string", "minLength": 1, "maxLength": _MAX_OBJECTIVE_LENGTH},
                        "handles": nullable_handles,
                        "doc_id": nullable_string,
                        "node_id": nullable_string,
                        "token_budget": {"type": "integer", "minimum": 1, "maximum": _MAX_TREE_TOKEN_BUDGET},
                    },
                    "required": ["objective", "handles", "doc_id", "node_id", "token_budget"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "read_text",
                "description": "Read citable document text using a handle or natural line/page coordinates.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "objective": {"type": "string", "minLength": 1, "maxLength": _MAX_OBJECTIVE_LENGTH},
                        "handles": nullable_handles,
                        "doc_id": nullable_string,
                        "node_id": nullable_string,
                        "document_revision": nullable_string,
                        "physical_page": nullable_integer,
                        "start_line": nullable_integer,
                        "end_line": nullable_integer,
                    },
                    "required": ["objective", "handles", "doc_id", "node_id", "document_revision", "physical_page", "start_line", "end_line"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "locate_page",
                "description": "Resolve a page coordinate or node handle into short-lived page handles.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "objective": {"type": "string", "minLength": 1, "maxLength": _MAX_OBJECTIVE_LENGTH},
                        "handles": nullable_handles,
                        "doc_id": nullable_string,
                        "document_revision": nullable_string,
                        "physical_page": nullable_integer,
                    },
                    "required": ["objective", "handles", "doc_id", "document_revision", "physical_page"],
                    "additionalProperties": False,
                },
            },
        ]
        if self.vision:
            schemas.extend(
                [
                    {
                        "name": "view_page",
                        "description": "View a PDF page as visual evidence when layout or a figure matters.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "objective": {"type": "string", "minLength": 1, "maxLength": _MAX_OBJECTIVE_LENGTH},
                                "handles": nullable_handles,
                                "doc_id": nullable_string,
                                "document_revision": nullable_string,
                                "physical_page": nullable_integer,
                            },
                            "required": ["objective", "handles", "doc_id", "document_revision", "physical_page"],
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "view_asset",
                        "description": "View an extracted image or table asset as visual evidence.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "objective": {"type": "string", "minLength": 1, "maxLength": _MAX_OBJECTIVE_LENGTH},
                                "handles": nullable_handles,
                                "doc_id": nullable_string,
                                "document_revision": nullable_string,
                                "asset_id": nullable_string,
                            },
                            "required": ["objective", "handles", "doc_id", "document_revision", "asset_id"],
                            "additionalProperties": False,
                        },
                    },
                ]
            )
        return schemas

    def execute(self, name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        if name in _VISUAL_TOOL_NAMES and not self.vision:
            raw_objective = arguments.get("objective")
            objective = (raw_objective.strip()[:_MAX_OBJECTIVE_LENGTH] if isinstance(raw_objective, str) and raw_objective.strip() else "visual research")
            return _error_result(
                objective,
                "visual_capability_disabled",
                "Visual research tools are disabled for the active model profile.",
            )
        objective = self._objective(arguments)
        method = getattr(self, name, None)
        if method is None or not callable(method):
            return _error_result(objective, "invalid_model_output", f"Unknown research tool: {name}.", status="error")
        signature = (name, json.dumps(dict(arguments), sort_keys=True, default=str))
        if signature in self.context.executed_tool_calls:
            return _error_result(objective, "duplicate_tool_call", "The same research action has already been completed.")
        self.context.executed_tool_calls.add(signature)
        try:
            return ToolResult.model_validate(method(arguments)).model_dump(mode="json")
        except ResearchContractError as exc:
            if exc.code == "stale_revision":
                raise
            return _error_result(objective, exc.code, exc.public_message, status=exc.status, retryable=exc.retryable)
        except Exception as exc:
            code = getattr(exc, "code", "internal_error")
            message = getattr(exc, "public_message", "The research tool could not complete safely.")
            retryable = bool(getattr(exc, "retryable", True))
            if code == "stale_revision":
                raise ResearchContractError("stale_revision", str(message), status="error") from exc
            if code not in {"pageindex_unavailable", "invalid_model_output", "internal_error"}:
                code = "internal_error"
            return _error_result(objective, code, str(message), status="error", retryable=retryable)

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
            if value not in self.context.refs.scope_doc_ids:
                raise ResearchContractError("scope_violation", "The document is outside the frozen scope.")
            return value
        if len(self.context.refs.scope_doc_ids) == 1:
            return next(iter(self.context.refs.scope_doc_ids))
        raise ResearchContractError("document_ambiguous", "A document must be identified before reading this coordinate.")

    def _ref(self, arguments: Mapping[str, Any], *, doc_id: str | None = None, **locator: Any) -> dict[str, Any]:
        selected_doc = doc_id or self._doc_id(arguments)
        physical_page = locator.get("physical_page")
        document = self.context.documents_by_id.get(selected_doc)
        if isinstance(physical_page, int) and document is not None and document.page_count is not None and physical_page > document.page_count:
            raise ResearchContractError("page_unavailable", "The requested physical page is unavailable.")
        ref = {
            "doc_id": selected_doc,
            "document_revision": self.context.document_revision(selected_doc, arguments.get("document_revision")),
        }
        ref.update({key: value for key, value in locator.items() if value is not None})
        return self.context.refs.accept(ref)

    def _handles(self, arguments: Mapping[str, Any]) -> list[str]:
        values = arguments.get("handles")
        if values is None:
            return []
        limit = min(_MAX_BATCH_ITEMS, self.context.request.limits.max_batch_items)
        if not isinstance(values, list) or not values or len(values) > limit or any(not isinstance(item, str) for item in values):
            raise ResearchContractError("invalid_model_output", "handles must contain one to three opaque handles.", status="error")
        return values

    def _new_handle(self, kind: str, ref: Mapping[str, Any], objective: str, *, uses: int = 2) -> HandleRecord:
        handle = self.context.handles.create(
            kind=kind,
            ref=ref,
            objective=objective,
            created_action=self.context.budget.tool_calls,
            remaining_uses=uses,
        )
        if "physical_page" in ref:
            self.context.page_refs[handle.handle_id] = dict(ref)
        if "asset_id" in ref:
            self.context.asset_refs[handle.handle_id] = dict(ref)
        return handle

    @staticmethod
    def _handle_view(handle: HandleRecord) -> dict[str, Any]:
        return {"handle": handle.handle_id, "kind": handle.kind, "ref": _model_ref(handle.ref)}

    def _description(self, value: object) -> str:
        limit = self.context.request.limits.max_description_chars
        return str(value or "")[:limit]

    def _batch_values(self, values: Sequence[object]) -> tuple[list[Mapping[str, Any]], list[dict[str, Any]]]:
        accepted: list[Mapping[str, Any]] = []
        warnings: list[dict[str, Any]] = []
        for value in values:
            if isinstance(value, PublicFailure):
                warning = _public_warning(value)
                if warning:
                    warnings.append(warning)
            elif isinstance(value, Mapping):
                accepted.append(value)
            else:
                warnings.append({"code": "internal_error", "message": "PageIndex returned an invalid item."})
        return accepted, warnings

    def search(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        objective = self._objective(arguments)
        query = arguments.get("query")
        if not isinstance(query, str) or not query.strip():
            raise ResearchContractError("invalid_model_output", "search requires a non-empty query.", status="error")
        payload = self.view.search(query.strip(), list(self.context.refs.scope_doc_ids))
        raw_hits = payload.get("node_hits", [])
        if not isinstance(raw_hits, list):
            raise ResearchContractError("internal_error", "PageIndex returned invalid search navigation.", status="error")
        self.context.handles.invalidate_kind({"candidate", "node", "page", "asset"})
        handles: list[HandleRecord] = []
        navigation: list[dict[str, Any]] = []
        for hit in raw_hits[:_MAX_CANDIDATE_HANDLES]:
            if not isinstance(hit, Mapping) or not isinstance(hit.get("doc_id"), str) or not isinstance(hit.get("node_id"), str):
                continue
            ref = self.context.refs.accept(
                {
                    "doc_id": hit["doc_id"],
                    "node_id": hit["node_id"],
                    "document_revision": hit.get("document_revision"),
                }
            )
            handle = self._new_handle("candidate", ref, objective, uses=1)
            handles.append(handle)
            navigation.append(
                {
                    "kind": "candidate",
                    "handle": handle.handle_id,
                    "doc_id": ref["doc_id"],
                    "node_id": ref["node_id"],
                    "match_level": str(hit.get("match_level", "node")),
                    "rank": hit.get("rank"),
                }
            )
        warnings = [item for item in (payload.get("warnings", []) if isinstance(payload, Mapping) else []) if isinstance(item, Mapping)]
        return ToolResult(
            objective=objective,
            status="progress" if handles else "no_match",
            handles=[self._handle_view(item) for item in handles],
            navigation=navigation,
            warnings=warnings[-3:],
        ).model_dump(mode="json")

    def inspect(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        objective = self._objective(arguments)
        handles = self._handles(arguments)
        navigation: list[dict[str, Any]] = []
        new_handles: list[HandleRecord] = []
        if handles:
            refs = [self.context.handles.resolve(item, expected_kinds={"candidate", "node"}, consume=True) for item in handles]
            values, warnings = self._batch_values(self.view.node_descriptors(refs))
            for ref, value in zip(refs, values, strict=False):
                navigation.append({"kind": "descriptor", "ref": _model_ref(ref), "summary": self._description(value.get("summary", ""))})
                for visual in value.get("visual_items", []) if isinstance(value.get("visual_items"), list) else []:
                    if not isinstance(visual, Mapping):
                        continue
                    if isinstance(visual.get("asset_id"), str):
                        asset_ref = self._ref({"doc_id": ref["doc_id"], "document_revision": ref["document_revision"]}, doc_id=ref["doc_id"], asset_id=visual["asset_id"])
                        new_handles.append(self._new_handle("asset", asset_ref, objective))
                    elif isinstance(visual.get("physical_page"), int):
                        page_ref = self._ref({"doc_id": ref["doc_id"], "document_revision": ref["document_revision"]}, doc_id=ref["doc_id"], physical_page=visual["physical_page"])
                        new_handles.append(self._new_handle("page", page_ref, objective))
            return ToolResult(objective=objective, status="progress" if navigation else "no_match", handles=[self._handle_view(item) for item in new_handles], navigation=navigation, warnings=warnings).model_dump(mode="json")
        doc_id = arguments.get("doc_id")
        node_id = arguments.get("node_id")
        if isinstance(node_id, str) and node_id:
            ref = self._ref(arguments, node_id=node_id)
            value = self.view.node_descriptors([ref])[0]
            if isinstance(value, PublicFailure):
                return _error_result(objective, value.failure_code, value.public_message, status="error", retryable=value.retryable)
            return ToolResult(objective=objective, status="progress", navigation=[{"kind": "descriptor", "ref": _model_ref(ref), "summary": self._description(value.get("summary", ""))}]).model_dump(mode="json")
        selected_doc = self._doc_id(arguments) if not isinstance(doc_id, str) else self._doc_id(arguments)
        ref = self._ref(arguments, doc_id=selected_doc)
        budget = arguments.get("token_budget")
        if not isinstance(budget, int) or not 1 <= budget <= _MAX_TREE_TOKEN_BUDGET:
            raise ResearchContractError("invalid_model_output", "inspect token_budget is invalid.", status="error")
        value = self.view.document_tree(ref, budget)
        return ToolResult(objective=objective, status="progress", navigation=[{"kind": "tree", "doc_id": selected_doc, "tree": value}]).model_dump(mode="json")

    def _node_refs(self, arguments: Mapping[str, Any], *, consume: bool) -> list[dict[str, Any]]:
        handles = self._handles(arguments)
        if handles:
            return [self.context.handles.resolve(item, expected_kinds={"candidate", "node"}, consume=consume) for item in handles]
        node_id = arguments.get("node_id")
        if isinstance(node_id, str) and node_id.strip():
            return [self._ref(arguments, node_id=node_id.strip())]
        raise ResearchContractError("invalid_model_output", "read_text requires a node handle or node_id.", status="error")

    def _add_text_observation(self, *, source_kind: str, source_ref: Mapping[str, Any], value: Mapping[str, Any], objective: str, metadata: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
        ref = self.context.refs.accept(source_ref)
        text = value.get("text", "")
        if not isinstance(text, str) or not text.strip():
            return None
        observation = self.context.observations.add(
            source_kind=source_kind,
            source_ref=ref,
            text=text[:12000],
            document_name=self.context.document_name(str(ref["doc_id"])),
            metadata={"objective": objective, **dict(metadata or {})},
        )
        return {
            "observation_id": observation.observation_id,
            "source_kind": observation.source_kind,
            "text": observation.text,
            "source_ref": _model_ref(observation.source_ref),
        }

    def _read_line_refs(self, refs: Sequence[Mapping[str, Any]], objective: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        values, warnings = self._batch_values(self.view.evidence_lines(refs))
        observations: list[dict[str, Any]] = []
        for value, requested in zip(values, refs, strict=False):
            ref = value.get("line_range_ref", requested)
            if isinstance(ref, Mapping):
                item = self._add_text_observation(source_kind="markdown_lines", source_ref=ref, value=value, objective=objective)
                if item:
                    observations.append(item)
        return observations, warnings

    def _read_page_refs(self, refs: Sequence[Mapping[str, Any]], objective: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[HandleRecord]]:
        values, warnings = self._batch_values(self.view.parsed_pages(refs, include=("text", "blocks", "assets")))
        observations: list[dict[str, Any]] = []
        handles: list[HandleRecord] = []
        for value, requested in zip(values, refs, strict=False):
            ref = value.get("page_ref", requested)
            if not isinstance(ref, Mapping):
                continue
            item = self._add_text_observation(source_kind="pdf_page", source_ref=ref, value=value, objective=objective)
            if item:
                observations.append(item)
            for asset in value.get("asset_refs", value.get("extracted_asset_refs", [])) if isinstance(value, Mapping) else []:
                if isinstance(asset, Mapping) and isinstance(asset.get("asset_id"), str):
                    asset_ref = {"doc_id": ref.get("doc_id"), "document_revision": ref.get("document_revision"), "asset_id": asset["asset_id"]}
                    handles.append(self._new_handle("asset", asset_ref, objective))
        return observations, warnings, handles

    def read_text(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        objective = self._objective(arguments)
        start_line = arguments.get("start_line")
        end_line = arguments.get("end_line")
        physical_page = arguments.get("physical_page")
        handles = self._handles(arguments)
        if not handles and isinstance(start_line, int) and isinstance(end_line, int):
            if start_line < 1 or end_line < start_line:
                raise ResearchContractError("invalid_model_output", "The line range is invalid.", status="error")
            ref = self._ref(arguments, start_line=start_line, end_line=end_line)
            observations, warnings = self._read_line_refs([ref], objective)
            return ToolResult(objective=objective, status="progress" if observations else "no_match", observations=observations, warnings=warnings).model_dump(mode="json")
        if not handles and isinstance(physical_page, int):
            ref = self._ref(arguments, physical_page=physical_page)
            observations, warnings, page_handles = self._read_page_refs([ref], objective)
            return ToolResult(objective=objective, status="progress" if observations else "no_match", handles=[self._handle_view(item) for item in page_handles], observations=observations, warnings=warnings).model_dump(mode="json")
        node_refs = self._node_refs(arguments, consume=True)
        values, warnings = self._batch_values(self.view.evidence_refs(node_refs))
        observations: list[dict[str, Any]] = []
        page_handles: list[HandleRecord] = []
        for evidence in values:
            base = {key: evidence.get(key) for key in ("doc_id", "node_id", "document_revision")}
            line_range = evidence.get("line_range")
            if isinstance(line_range, Mapping):
                line_obs, line_warnings = self._read_line_refs([dict(line_range)], objective)
                observations.extend(line_obs)
                warnings.extend(line_warnings)
            pages = evidence.get("page_refs")
            if isinstance(pages, list):
                page_refs = [{**base, **dict(page)} for page in pages if isinstance(page, Mapping)][: _MAX_BATCH_ITEMS]
                page_obs, page_warnings, discovered = self._read_page_refs(page_refs, objective)
                observations.extend(page_obs)
                warnings.extend(page_warnings)
                page_handles.extend(discovered)
            assets = evidence.get("extracted_asset_refs")
            if isinstance(assets, list):
                for asset in assets[:_MAX_BATCH_ITEMS]:
                    if isinstance(asset, Mapping) and isinstance(asset.get("asset_id"), str):
                        asset_ref = {
                            "doc_id": base.get("doc_id"),
                            "document_revision": base.get("document_revision"),
                            "asset_id": asset["asset_id"],
                        }
                        page_handles.append(self._new_handle("asset", asset_ref, objective))
        return ToolResult(objective=objective, status="progress" if observations else "no_match", handles=[self._handle_view(item) for item in page_handles], observations=observations, warnings=warnings[-3:]).model_dump(mode="json")

    def _page_refs_from_handles(self, arguments: Mapping[str, Any], objective: str) -> list[dict[str, Any]]:
        handles = self._handles(arguments)
        if handles:
            return [self.context.handles.resolve(item, expected_kinds={"page"}, consume=False) for item in handles]
        physical_page = arguments.get("physical_page")
        if not isinstance(physical_page, int) or physical_page < 1:
            raise ResearchContractError("invalid_model_output", "locate_page requires a positive physical_page or page handle.", status="error")
        return [self._ref(arguments, physical_page=physical_page)]

    def locate_page(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        objective = self._objective(arguments)
        handles = self._handles(arguments)
        if handles:
            node_handles = [self.context.handles.resolve(item, expected_kinds={"candidate", "node"}, consume=True) for item in handles]
            values, warnings = self._batch_values(self.view.evidence_refs(node_handles))
            page_refs: list[dict[str, Any]] = []
            for value in values:
                page_refs.extend(dict(item) for item in value.get("page_refs", []) if isinstance(item, Mapping))
            page_refs = page_refs[:_MAX_BATCH_ITEMS]
        else:
            page_refs = self._page_refs_from_handles(arguments, objective)
            warnings = []
        page_handles = [self._new_handle("page", self.context.refs.accept(ref), objective) for ref in page_refs]
        return ToolResult(objective=objective, status="progress" if page_handles else "no_match", handles=[self._handle_view(item) for item in page_handles], navigation=[{"kind": "page_locator", "handle": item.handle_id, "ref": _model_ref(item.ref)} for item in page_handles], warnings=warnings).model_dump(mode="json")

    def _render_page(self, arguments: Mapping[str, Any], objective: str) -> dict[str, Any]:
        refs = self._page_refs_from_handles(arguments, objective)
        values, warnings = self._batch_values(self.view.rendered_pages(refs))
        observations: list[dict[str, Any]] = []
        for value, requested in zip(values, refs, strict=False):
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
            observation = self.context.observations.add(source_kind="rendered_page", source_ref=ref, text="Visual page evidence", document_name=self.context.document_name(str(ref["doc_id"])), metadata={"objective": objective})
            attachment_ref = f"att_{observation.observation_id}"
            self.context.attachments.add(attachment_ref=attachment_ref, source_ref=ref, media_type=media_type, data_base64=raw, observation_id=observation.observation_id)
            observation.attachment_refs[:] = [attachment_ref]
            observations.append({"observation_id": observation.observation_id, "source_kind": observation.source_kind, "text": observation.text, "source_ref": _model_ref(observation.source_ref), "attachment_refs": [attachment_ref]})
        return ToolResult(objective=objective, status="progress" if observations else "no_match", observations=observations, warnings=warnings).model_dump(mode="json")

    def view_page(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        objective = self._objective(arguments)
        doc_id = self._doc_id(arguments)
        document = self.context.documents_by_id.get(doc_id)
        if document is not None and document.document_type != "pdf":
            return _error_result(objective, "page_unavailable", "Visual page evidence is only available for PDF documents.")
        return self._render_page(arguments, objective)

    def view_asset(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        objective = self._objective(arguments)
        handles = self._handles(arguments)
        if handles:
            refs = [self.context.handles.resolve(item, expected_kinds={"asset"}, consume=False) for item in handles]
        else:
            asset_id = arguments.get("asset_id")
            if not isinstance(asset_id, str) or not asset_id.strip():
                raise ResearchContractError("invalid_model_output", "view_asset requires an asset handle or asset_id.", status="error")
            refs = [self._ref(arguments, asset_id=asset_id.strip())]
        values, warnings = self._batch_values(self.view.extracted_assets(refs))
        observations: list[dict[str, Any]] = []
        for value, requested in zip(values, refs, strict=False):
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
            observation = self.context.observations.add(source_kind="asset", source_ref=ref, text="Visual asset evidence", document_name=self.context.document_name(str(ref["doc_id"])), metadata={"objective": objective})
            attachment_ref = f"att_{observation.observation_id}"
            self.context.attachments.add(attachment_ref=attachment_ref, source_ref=ref, media_type=media_type, data_base64=raw, observation_id=observation.observation_id)
            observation.attachment_refs[:] = [attachment_ref]
            observations.append({"observation_id": observation.observation_id, "source_kind": observation.source_kind, "text": observation.text, "source_ref": _model_ref(observation.source_ref), "attachment_refs": [attachment_ref]})
        return ToolResult(objective=objective, status="progress" if observations else "no_match", observations=observations, warnings=warnings).model_dump(mode="json")


__all__ = ["ResearchTools"]

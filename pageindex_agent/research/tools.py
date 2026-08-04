"""PageIndex research tools that turn successful evidence reads into observations."""

from __future__ import annotations

import base64
from collections.abc import Mapping
import json
from typing import Any

from ..ports import PageIndexResearchView
from .state import Candidate, ResearchContext, ResearchContractError


_VISUAL_TOOL_NAMES = frozenset(
    {"explore_page_window", "view_pages", "view_assets"}
)
_MAX_BATCH_ITEMS = 3
_MAX_CANDIDATE_EXPANSION = 10
_MAX_TREE_TOKEN_BUDGET = 4000


class ResearchTools:
    def __init__(self, view: PageIndexResearchView, context: ResearchContext, *, vision: bool = False):
        self.view = view
        self.context = context
        self.vision = vision

    def schemas(self) -> list[dict[str, Any]]:
        schemas = [
            {"name": "search_documents", "description": "Find navigation candidates in selected documents. Not evidence.", "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"], "additionalProperties": False}},
            {"name": "inspect_more_candidates", "description": "Reveal more candidates from the current search. Not evidence.", "parameters": {"type": "object", "properties": {"count": {"type": "integer", "minimum": 1, "maximum": _MAX_CANDIDATE_EXPANSION}}, "required": ["count"], "additionalProperties": False}},
            {"name": "read_node_evidence", "description": "Read citable text or parsed-page evidence for candidates.", "parameters": {"type": "object", "properties": {"candidate_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": _MAX_BATCH_ITEMS}}, "required": ["candidate_ids"], "additionalProperties": False}},
            {"name": "read_node_descriptors", "description": "Read candidate summaries and visual locators. Not evidence.", "parameters": {"type": "object", "properties": {"candidate_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": _MAX_BATCH_ITEMS}}, "required": ["candidate_ids"], "additionalProperties": False}},
            {"name": "read_document_tree", "description": "Read a bounded document tree for navigation. Not evidence.", "parameters": {"type": "object", "properties": {"doc_id": {"type": "string"}, "token_budget": {"type": "integer", "minimum": 1, "maximum": _MAX_TREE_TOKEN_BUDGET}}, "required": ["doc_id", "token_budget"], "additionalProperties": False}},
            {"name": "read_node_guide", "description": "Read one-hop parent, node, and children. Not evidence.", "parameters": {"type": "object", "properties": {"candidate_id": {"type": "string"}}, "required": ["candidate_id"], "additionalProperties": False}},
        ]
        if self.vision:
            schemas.extend([
                {"name": "explore_page_window", "description": "Find adjacent PDF pages for visual navigation. Not evidence.", "parameters": {"type": "object", "properties": {"candidate_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": _MAX_BATCH_ITEMS}}, "required": ["candidate_ids"], "additionalProperties": False}},
                {"name": "view_pages", "description": "View rendered PDF pages as citable visual evidence.", "parameters": {"type": "object", "properties": {"page_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": _MAX_BATCH_ITEMS}}, "required": ["page_ids"], "additionalProperties": False}},
                {"name": "view_assets", "description": "View extracted assets as citable visual evidence.", "parameters": {"type": "object", "properties": {"asset_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": _MAX_BATCH_ITEMS}}, "required": ["asset_ids"], "additionalProperties": False}},
            ])
        return schemas

    def execute(self, name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        if name in _VISUAL_TOOL_NAMES and not self.vision:
            raise ResearchContractError(
                "visual_capability_disabled",
                "Visual research tools are disabled for the active model profile.",
            )
        method = getattr(self, name, None)
        if method is None or not callable(method):
            raise ResearchContractError("invalid_model_output", f"Unknown research tool: {name}.")
        signature = (name, json.dumps(dict(arguments), sort_keys=True, default=str))
        if signature in self.context.executed_tool_calls:
            return {
                "error": {
                    "code": "duplicate_tool_call",
                    "message": "The same research action has already been completed.",
                },
                "made_progress": False,
            }
        if name not in {"read_document_tree", "read_node_guide"}:
            self.context.latest_navigation = None
        result = method(arguments)
        self.context.executed_tool_calls.add(signature)
        return result

    def _selected_candidates(self, values: object) -> list[Candidate]:
        if not isinstance(values, list) or not values or len(values) > _MAX_BATCH_ITEMS:
            raise ResearchContractError(
                "invalid_model_output",
                f"candidate_ids must contain 1 to {_MAX_BATCH_ITEMS} items.",
            )
        by_id = {
            item.candidate_id: item
            for item in self.context.candidates[: self.context.candidate_cursor]
        }
        selected: list[Candidate] = []
        for value in values:
            if not isinstance(value, str) or value not in by_id:
                raise ResearchContractError("invalid_model_output", "The model selected an unknown candidate.")
            selected.append(by_id[value])
        return selected

    def search_documents(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        query = arguments.get("query")
        if not isinstance(query, str) or not query.strip():
            raise ResearchContractError("invalid_model_output", "search_documents requires a query.")
        payload = self.view.search(query.strip(), self.context.request.scope_doc_ids)
        hits = payload.get("node_hits", [])
        if not isinstance(hits, list):
            raise ResearchContractError("internal_error", "PageIndex returned invalid search candidates.")
        self.context.candidates.clear()
        for hit in hits:
            if not isinstance(hit, Mapping) or hit.get("node_id") is None:
                continue
            ref = self.context.refs.accept({"doc_id": hit.get("doc_id"), "node_id": hit.get("node_id"), "document_revision": hit.get("document_revision")})
            self.context.candidates.append(Candidate(f"cand_{len(self.context.candidates) + 1:03d}", ref, str(hit.get("match_level", "node"))))
        visible_top_k = payload.get("visible_top_k", 0)
        if not isinstance(visible_top_k, int) or visible_top_k < 0:
            visible_top_k = len(self.context.candidates)
        self.context.search_query = query.strip()
        self.context.candidate_pool_id = f"pool_{self.context.action_count + 1:03d}"
        self.context.candidate_total = len(self.context.candidates)
        self.context.candidate_visible_top_k = min(visible_top_k, self.context.candidate_total)
        self.context.candidate_cursor = self.context.candidate_visible_top_k
        warnings = payload.get("warnings", [])
        self.context.record_tool_result("search_documents", {"warnings": warnings})
        return {
            "candidate_ids": [item.candidate_id for item in self.context.candidates[: self.context.candidate_cursor]],
            "candidate_pool_size": self.context.candidate_total,
            "warnings": warnings,
            "visible_top_k": self.context.candidate_visible_top_k,
            "remaining": self.context.candidate_total - self.context.candidate_cursor,
        }

    def inspect_more_candidates(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        count = arguments.get("count", 5)
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= _MAX_CANDIDATE_EXPANSION:
            raise ResearchContractError(
                "invalid_model_output",
                f"count must be between 1 and {_MAX_CANDIDATE_EXPANSION}.",
            )
        start = self.context.candidate_cursor
        selected = self.context.candidates[start : start + count]
        self.context.candidate_cursor = min(
            start + len(selected), self.context.candidate_total
        )
        return {
            "candidates": [
                {
                    "candidate_id": item.candidate_id,
                    "match_level": item.match_level,
                    "ref": dict(item.ref),
                }
                for item in selected
            ],
            "cursor": self.context.candidate_cursor,
            "remaining": self.context.candidate_total - self.context.candidate_cursor,
            "made_progress": bool(selected),
        }

    def read_node_descriptors(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        selected = self._selected_candidates(arguments.get("candidate_ids"))
        pending = [item for item in selected if not item.summary]
        if not pending:
            return {"descriptors": [], "made_progress": False}
        values = self.view.node_descriptors([item.ref for item in pending])
        summaries: list[dict[str, Any]] = []
        for candidate, value in zip(pending, values, strict=True):
            if isinstance(value, Mapping):
                candidate.summary = str(value.get("summary", ""))
                summaries.append({"candidate_id": candidate.candidate_id, "summary": candidate.summary, "visual_items": value.get("visual_items")})
        return {"descriptors": summaries, "made_progress": bool(summaries)}

    def read_node_evidence(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        selected = self._selected_candidates(arguments.get("candidate_ids"))
        values = self.view.evidence_refs([item.ref for item in selected])
        observations: list[dict[str, Any]] = []
        for candidate, evidence in zip(selected, values, strict=True):
            if not isinstance(evidence, Mapping):
                continue
            doc_id = str(evidence["doc_id"])
            base = {"doc_id": doc_id, "node_id": evidence.get("node_id"), "document_revision": str(evidence["document_revision"])}
            line_range = evidence.get("line_range")
            if isinstance(line_range, Mapping):
                expected_source = {**base, **line_range}
                if self.context.observations.find("markdown_lines", expected_source):
                    line_range = None
            if isinstance(line_range, Mapping):
                line_values = self.view.evidence_lines([dict(line_range)])
                for value in line_values:
                    if not isinstance(value, Mapping):
                        continue
                    ref = dict(value.get("line_range_ref", line_range))
                    source = {**base, **ref}
                    before = len(self.context.observations.items)
                    observation = self.context.observations.add(source_kind="markdown_lines", source_ref=source, text=str(value.get("text", "")), document_name=self.context.document_name(doc_id), metadata={"candidate_id": candidate.candidate_id})
                    if len(self.context.observations.items) > before:
                        observations.append({"observation_id": observation.observation_id, "text": observation.text, "source_kind": observation.source_kind})
            pages = evidence.get("page_refs")
            if isinstance(pages, list):
                unread_pages = [
                    dict(page)
                    for page in pages
                    if isinstance(page, Mapping)
                    and not self.context.observations.find(
                        "pdf_page", {**base, **page}
                    )
                ][:_MAX_BATCH_ITEMS]
                page_values = self.view.parsed_pages(unread_pages)
                for value in page_values:
                    if not isinstance(value, Mapping):
                        continue
                    page_ref = dict(value.get("page_ref", {}))
                    source = {**base, **page_ref}
                    page_id = self._page_id(source)
                    before = len(self.context.observations.items)
                    observation = self.context.observations.add(source_kind="pdf_page", source_ref=source, text=str(value.get("text", "")), document_name=self.context.document_name(doc_id), metadata={"candidate_id": candidate.candidate_id, "page_id": page_id})
                    if len(self.context.observations.items) > before:
                        observations.append({"observation_id": observation.observation_id, "text": observation.text, "source_kind": observation.source_kind, "page_id": page_id})
            assets = evidence.get("extracted_asset_refs")
            if isinstance(assets, list):
                for asset in assets:
                    if not isinstance(asset, Mapping) or not isinstance(asset.get("asset_id"), str):
                        continue
                    asset_id = f"asset_{len(self.context.asset_refs) + 1:03d}"
                    self.context.asset_refs[asset_id] = dict(asset)
                    observations.append({"asset_id": asset_id, "source_kind": "asset_locator", "made_progress": False})
        if not observations:
            return {"observations": [], "made_progress": False}
        return {"observations": observations, "made_progress": True}

    def read_document_tree(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        doc_id = arguments.get("doc_id")
        budget = arguments.get("token_budget", 2000)
        if not isinstance(doc_id, str) or doc_id not in self.context.refs.scope_doc_ids or not isinstance(budget, int) or not 1 <= budget <= _MAX_TREE_TOKEN_BUDGET:
            raise ResearchContractError("invalid_model_output", "read_document_tree arguments are invalid.")
        revision = self.context.refs.pinned_revisions.get(doc_id)
        if revision is None:
            document = self.context.documents_by_id.get(doc_id)
            revision = document.document_revision if document else None
        if revision is None:
            raise ResearchContractError("pageindex_unavailable", "The selected document revision is unavailable.")
        self.context.refs.accept({"doc_id": doc_id, "document_revision": revision})
        result = dict(self.view.document_tree({"doc_id": doc_id, "document_revision": revision}, budget))
        self.context.latest_navigation = {"kind": "document_tree", "result": result}
        return result

    def read_node_guide(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        selected = self._selected_candidates([arguments.get("candidate_id")])
        result = dict(self.view.node_guide(selected[0].ref))
        self.context.latest_navigation = {"kind": "node_guide", "result": result}
        return result

    def _page_id(self, ref: Mapping[str, Any]) -> str:
        for page_id, current in self.context.page_refs.items():
            if current == ref:
                return page_id
        page_id = f"page_{len(self.context.page_refs) + 1:03d}"
        self.context.page_refs[page_id] = dict(ref)
        return page_id

    def explore_page_window(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        selected = self._selected_candidates(arguments.get("candidate_ids"))
        discovered: list[str] = []
        for candidate in selected:
            values = self.view.evidence_refs([candidate.ref])
            for evidence in values:
                if not isinstance(evidence, Mapping) or not isinstance(evidence.get("page_refs"), list):
                    continue
                for page in evidence["page_refs"]:
                    if not isinstance(page, Mapping):
                        continue
                    physical_page = page.get("physical_page")
                    if not isinstance(physical_page, int):
                        continue
                    for number in range(max(1, physical_page - 1), physical_page + 2):
                        ref = {"doc_id": page["doc_id"], "document_revision": page["document_revision"], "physical_page": number}
                        discovered.append(self._page_id(ref))
        return {"page_ids": list(dict.fromkeys(discovered)), "made_progress": bool(discovered)}

    def view_pages(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        page_ids = arguments.get("page_ids")
        if not isinstance(page_ids, list) or not page_ids or len(page_ids) > _MAX_BATCH_ITEMS:
            raise ResearchContractError("invalid_model_output", f"view_pages requires 1 to {_MAX_BATCH_ITEMS} page_ids.")
        selected = [(item, self.context.page_refs[item]) for item in page_ids if isinstance(item, str) and item in self.context.page_refs]
        if len(selected) != len(page_ids):
            raise ResearchContractError("invalid_model_output", "The model selected an unknown page.")
        pending = [item for item in selected if not self.context.observations.find("rendered_page", item[1])]
        if not pending:
            return {"images": [], "made_progress": False}
        values = self.view.rendered_pages([ref for _page_id, ref in pending])
        result: list[dict[str, Any]] = []
        for (page_id, _ref), value in zip(pending, values, strict=True):
            if not isinstance(value, Mapping):
                continue
            raw = value.get("data_base64")
            media_type = value.get("media_type", "image/png")
            if not isinstance(raw, str) or not raw or not isinstance(media_type, str) or not media_type.startswith("image/"):
                raise ResearchContractError("internal_error", "PageIndex returned invalid rendered page bytes.")
            try:
                base64.b64decode(raw, validate=True)
            except Exception as exc:
                raise ResearchContractError("internal_error", "PageIndex returned invalid rendered page bytes.") from exc
            source = self.context.page_refs[page_id]
            attachment_ref = f"attachment_{page_id}"
            observation = self.context.observations.add(source_kind="rendered_page", source_ref=source, text="Visual page evidence", document_name=self.context.document_name(str(source["doc_id"])), metadata={"page_id": page_id}, attachment_refs=[attachment_ref])
            result.append({"observation_id": observation.observation_id, "attachment_ref": attachment_ref, "media_type": media_type, "data_base64": raw})
        return {"images": result, "made_progress": bool(result)}

    def view_assets(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        asset_ids = arguments.get("asset_ids")
        if not isinstance(asset_ids, list) or not asset_ids or len(asset_ids) > _MAX_BATCH_ITEMS:
            raise ResearchContractError("invalid_model_output", f"view_assets requires 1 to {_MAX_BATCH_ITEMS} asset_ids.")
        selected = [(item, self.context.asset_refs[item]) for item in asset_ids if isinstance(item, str) and item in self.context.asset_refs]
        if len(selected) != len(asset_ids):
            raise ResearchContractError("invalid_model_output", "The model selected an unknown asset.")
        pending = [item for item in selected if not self.context.observations.find("asset", item[1])]
        if not pending:
            return {"images": [], "made_progress": False}
        values = self.view.extracted_assets([ref for _asset_id, ref in pending])
        result: list[dict[str, Any]] = []
        for (asset_id, _ref), value in zip(pending, values, strict=True):
            if not isinstance(value, Mapping):
                continue
            raw = value.get("data_base64")
            media_type = value.get("media_type", "image/png")
            if not isinstance(raw, str) or not raw or not isinstance(media_type, str) or not media_type.startswith("image/"):
                raise ResearchContractError("internal_error", "PageIndex returned invalid asset bytes.")
            try:
                base64.b64decode(raw, validate=True)
            except Exception as exc:
                raise ResearchContractError("internal_error", "PageIndex returned invalid asset bytes.") from exc
            source = self.context.asset_refs[asset_id]
            attachment_ref = f"attachment_{asset_id}"
            observation = self.context.observations.add(source_kind="asset", source_ref=source, text="Visual asset evidence", document_name=self.context.document_name(str(source["doc_id"])), metadata={"asset_id": asset_id}, attachment_refs=[attachment_ref])
            result.append({"observation_id": observation.observation_id, "attachment_ref": attachment_ref, "media_type": media_type, "data_base64": raw})
        return {"images": result, "made_progress": bool(result)}


__all__ = ["ResearchTools"]

"""PageIndex research tools that turn successful evidence reads into observations."""

from __future__ import annotations

import base64
from collections.abc import Mapping
from typing import Any

from ..ports import PageIndexResearchView
from .state import Candidate, ResearchContext, ResearchContractError


_VISUAL_TOOL_NAMES = frozenset(
    {"explore_page_window", "view_pages", "view_assets"}
)


class ResearchTools:
    def __init__(self, view: PageIndexResearchView, context: ResearchContext, *, vision: bool = False):
        self.view = view
        self.context = context
        self.vision = vision

    def schemas(self) -> list[dict[str, Any]]:
        schemas = [
            {"name": "search_documents", "description": "Search frozen documents for navigation candidates; results are not evidence and cannot be cited.", "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"], "additionalProperties": False}},
            {"name": "inspect_more_candidates", "description": "Advance the current candidate pool cursor; returned candidates are navigation only and cannot be cited.", "parameters": {"type": "object", "properties": {"count": {"type": "integer", "minimum": 1}}, "required": ["count"], "additionalProperties": False}},
            {"name": "read_node_evidence", "description": "Resolve candidates and read concrete lines or parsed pages; successful observations can be cited.", "parameters": {"type": "object", "properties": {"candidate_ids": {"type": "array", "items": {"type": "string"}}}, "required": ["candidate_ids"], "additionalProperties": False}},
            {"name": "read_node_descriptors", "description": "Read safe summaries and visual locators for navigation; returned metadata is not evidence and cannot be cited.", "parameters": {"type": "object", "properties": {"candidate_ids": {"type": "array", "items": {"type": "string"}}}, "required": ["candidate_ids"], "additionalProperties": False}},
            {"name": "read_document_tree", "description": "Read a bounded document tree for navigation; tree nodes are not evidence and cannot be cited.", "parameters": {"type": "object", "properties": {"doc_id": {"type": "string"}, "token_budget": {"type": "integer", "minimum": 1}}, "required": ["doc_id", "token_budget"], "additionalProperties": False}},
            {"name": "read_node_guide", "description": "Read one-hop parent, node, and child navigation context; summaries are not evidence and cannot be cited.", "parameters": {"type": "object", "properties": {"candidate_id": {"type": "string"}}, "required": ["candidate_id"], "additionalProperties": False}},
        ]
        if self.vision:
            schemas.extend([
                {"name": "explore_page_window", "description": "Discover adjacent PDF PageRefs without downloading images; this is navigation and cannot be cited.", "parameters": {"type": "object", "properties": {"candidate_ids": {"type": "array", "items": {"type": "string"}}}, "required": ["candidate_ids"], "additionalProperties": False}},
                {"name": "view_pages", "description": "Read rendered PDF pages as visual evidence; successful visual observations can be cited.", "parameters": {"type": "object", "properties": {"page_ids": {"type": "array", "items": {"type": "string"}}}, "required": ["page_ids"], "additionalProperties": False}},
                {"name": "view_assets", "description": "Read extracted PDF assets as visual evidence; successful visual observations can be cited.", "parameters": {"type": "object", "properties": {"asset_ids": {"type": "array", "items": {"type": "string"}}}, "required": ["asset_ids"], "additionalProperties": False}},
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
        return method(arguments)

    def _selected_candidates(self, values: object) -> list[Candidate]:
        if not isinstance(values, list) or not values:
            raise ResearchContractError("invalid_model_output", "A non-empty candidate_ids list is required.")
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
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise ResearchContractError("invalid_model_output", "count must be a positive integer.")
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
        values = self.view.node_descriptors([item.ref for item in selected])
        summaries: list[dict[str, Any]] = []
        for candidate, value in zip(selected, values, strict=True):
            if isinstance(value, Mapping):
                candidate.summary = str(value.get("summary", ""))
                summaries.append({"candidate_id": candidate.candidate_id, "summary": candidate.summary, "visual_items": value.get("visual_items")})
        return {"descriptors": summaries}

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
                line_values = self.view.evidence_lines([dict(line_range)])
                for value in line_values:
                    if not isinstance(value, Mapping):
                        continue
                    ref = dict(value.get("line_range_ref", line_range))
                    source = {**base, **ref}
                    observation = self.context.observations.add(source_kind="markdown_lines", source_ref=source, text=str(value.get("text", "")), document_name=self.context.document_name(doc_id), metadata={"candidate_id": candidate.candidate_id})
                    observations.append({"observation_id": observation.observation_id, "text": observation.text, "source_kind": observation.source_kind})
            pages = evidence.get("page_refs")
            if isinstance(pages, list):
                page_values = self.view.parsed_pages([dict(page) for page in pages])
                for value in page_values:
                    if not isinstance(value, Mapping):
                        continue
                    page_ref = dict(value.get("page_ref", {}))
                    source = {**base, **page_ref}
                    page_id = f"page_{len(self.context.page_refs) + 1:03d}"
                    self.context.page_refs[page_id] = source
                    observation = self.context.observations.add(source_kind="pdf_page", source_ref=source, text=str(value.get("text", "")), document_name=self.context.document_name(doc_id), metadata={"candidate_id": candidate.candidate_id, "page_id": page_id})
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
        if not isinstance(doc_id, str) or doc_id not in self.context.refs.scope_doc_ids or not isinstance(budget, int) or budget < 1:
            raise ResearchContractError("invalid_model_output", "read_document_tree arguments are invalid.")
        revision = self.context.refs.pinned_revisions.get(doc_id)
        if revision is None:
            document = self.context.documents_by_id.get(doc_id)
            revision = document.document_revision if document else None
        if revision is None:
            raise ResearchContractError("pageindex_unavailable", "The selected document revision is unavailable.")
        self.context.refs.accept({"doc_id": doc_id, "document_revision": revision})
        return dict(self.view.document_tree({"doc_id": doc_id, "document_revision": revision}, budget))

    def read_node_guide(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        selected = self._selected_candidates([arguments.get("candidate_id")])
        return dict(self.view.node_guide(selected[0].ref))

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
                        page_id = f"page_{len(self.context.page_refs) + 1:03d}"
                        self.context.page_refs[page_id] = ref
                        discovered.append(page_id)
        return {"page_ids": list(dict.fromkeys(discovered)), "made_progress": bool(discovered)}

    def view_pages(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        page_ids = arguments.get("page_ids")
        if not isinstance(page_ids, list) or not page_ids:
            raise ResearchContractError("invalid_model_output", "view_pages requires page_ids.")
        refs = [self.context.page_refs[item] for item in page_ids if isinstance(item, str) and item in self.context.page_refs]
        if len(refs) != len(page_ids):
            raise ResearchContractError("invalid_model_output", "The model selected an unknown page.")
        values = self.view.rendered_pages(refs)
        result: list[dict[str, Any]] = []
        for page_id, value in zip(page_ids, values, strict=True):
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
        if not isinstance(asset_ids, list) or not asset_ids:
            raise ResearchContractError("invalid_model_output", "view_assets requires asset_ids.")
        refs = [self.context.asset_refs[item] for item in asset_ids if isinstance(item, str) and item in self.context.asset_refs]
        if len(refs) != len(asset_ids):
            raise ResearchContractError("invalid_model_output", "The model selected an unknown asset.")
        values = self.view.extracted_assets(refs)
        result: list[dict[str, Any]] = []
        for asset_id, value in zip(asset_ids, values, strict=True):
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

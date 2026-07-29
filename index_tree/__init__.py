"""Public package surface for the PageIndex HTTP backend."""

from .api import create_app
from .config import BackendSettings, load_settings
from .domain import (
    BatchResult,
    CandidateHit,
    DocumentRef,
    EvidenceRef,
    ExtractedAssetRef,
    LineRangeRef,
    NodeRef,
    PageIndexError,
    PageRef,
    RenderedPageRef,
    SearchRequest,
    SearchResult,
    UploadedDocument,
)
from .runtime import Runtime
from .services import (
    CatalogService,
    DocumentMutationResult,
    DocumentService,
    EvidenceService,
    RetrievalService,
)

__all__ = [
    "BackendSettings",
    "BatchResult",
    "CandidateHit",
    "CatalogService",
    "DocumentMutationResult",
    "DocumentRef",
    "DocumentService",
    "EvidenceRef",
    "EvidenceService",
    "ExtractedAssetRef",
    "LineRangeRef",
    "NodeRef",
    "PageIndexError",
    "PageRef",
    "RenderedPageRef",
    "RetrievalService",
    "Runtime",
    "SearchRequest",
    "SearchResult",
    "UploadedDocument",
    "create_app",
    "load_settings",
]

"""Transport-independent types for the PageIndex backend."""

from .candidates import CandidateHit, SearchRequest, SearchResult
from .errors import PageIndexError
from .models import (
    BatchResult,
    DocumentDelta,
    DocumentRecord,
    ParsedDocument,
    PreparedIndexes,
    UploadedDocument,
    WorkspaceManifest,
)
from .refs import (
    DocumentRef,
    EvidenceRef,
    ExtractedAssetRef,
    LineRangeRef,
    NodeRef,
    PageRef,
    RenderedPageRef,
)

__all__ = [
    "BatchResult",
    "CandidateHit",
    "DocumentDelta",
    "DocumentRecord",
    "DocumentRef",
    "EvidenceRef",
    "ExtractedAssetRef",
    "LineRangeRef",
    "NodeRef",
    "PageIndexError",
    "PageRef",
    "ParsedDocument",
    "PreparedIndexes",
    "RenderedPageRef",
    "SearchRequest",
    "SearchResult",
    "UploadedDocument",
    "WorkspaceManifest",
]

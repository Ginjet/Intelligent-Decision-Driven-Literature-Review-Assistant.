"""Transactional index preparation and lazy candidate-runtime loading.

The search implementations pre-date :class:`WorkspaceStore` and use a
``_search``-shaped staging tree.  This module is the small anti-corruption
layer between those implementations and the fixed ``indexes/{bm25,
embeddings,faiss}`` workspace layout.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import logging
import os
import shutil
import stat
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
from typing import Any, Protocol

from ...config import BackendSettings, load_settings
from ...domain._values import thaw_json
from ...domain.models import DocumentDelta, PreparedIndexes
from ...infrastructure.workspace_store import (
    StagingArea,
    WorkspaceSnapshot,
    WorkspaceStore,
)
from .bm25 import SearchSettings, WorkspaceSearchIndex
from .candidate_pool import CandidateSearchRuntime
from .dense import WorkspaceDenseIndex
from .reranker import NodePassageRegistry, create_reranker
from .semantic import OllamaEmbeddingProvider


logger = logging.getLogger(__name__)


class _BM25Index(Protocol):
    def prepare_document_delta(
        self,
        current_sidecars: list[dict],
        delta: DocumentDelta,
        staging_root: str | Path,
    ) -> object: ...

    def ensure_ready(
        self, sidecars: list[dict], force_rebuild: bool = False
    ) -> dict: ...


class _DenseIndex(Protocol):
    def apply_document_delta(
        self,
        sidecars: list[dict],
        delta: DocumentDelta,
        output_cache_root: str | Path,
        *,
        allow_model: bool | None = None,
    ) -> dict: ...

    def ensure_ready(
        self, sidecars: list[dict], force_rebuild: bool = False
    ) -> dict: ...


BM25Factory = Callable[[Path | None, SearchSettings], _BM25Index]
DenseFactory = Callable[[Path | None, object, str], _DenseIndex]
EmbeddingProviderFactory = Callable[[], object]
CandidateRuntimeFactory = Callable[[WorkspaceSnapshot], object]

_MISSING = object()
_INDEX_SLOTS = ("bm25", "embeddings", "faiss")


def _sidecars_after_delta(
    current: Sequence[Mapping[str, Any]], delta: DocumentDelta
) -> list[dict[str, Any]]:
    """Return the deterministic post-transaction sidecar collection."""

    # Domain deltas freeze nested JSON as mappingproxy/tuples.  Index adapters
    # are legacy-shaped consumers and require detached mutable JSON objects.
    result = [
        thaw_json(item, "sidecar")
        for item in current
        if item.get("doc_id") != delta.doc_id
    ]
    if delta.sidecar is not None:
        result.append(thaw_json(delta.sidecar, "sidecar"))
    return sorted(result, key=lambda item: str(item.get("doc_id", "")))


def _copy_tree(source: Path, destination: Path) -> None:
    if _path_is_link(source):
        raise RuntimeError("prepared index output cannot be a symlink or junction")
    source = source.resolve()
    if not source.is_dir():
        raise RuntimeError(f"prepared index output is not a directory: {source}")
    _assert_no_links(source)
    if _path_is_link(destination):
        raise RuntimeError("prepared index destination cannot be a symlink or junction")
    if destination.exists():
        shutil.rmtree(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, destination)


def _copy_file_tree(source_file: Path, destination: Path) -> None:
    if _path_is_link(source_file):
        raise RuntimeError("prepared embedding cache cannot be a symlink or junction")
    source_file = source_file.resolve()
    if not source_file.is_file():
        raise RuntimeError(f"prepared embedding cache is not a file: {source_file}")
    _copy_tree(source_file.parent, destination)


def _path_is_link(path: Path) -> bool:
    """Detect symbolic links and Windows junction/reparse-point directories."""

    try:
        if path.is_symlink():
            return True
        is_junction = getattr(path, "is_junction", None)
        if callable(is_junction) and is_junction():
            return True
        attributes = os.lstat(path).st_file_attributes
    except (AttributeError, FileNotFoundError, OSError):
        return False
    return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _assert_no_links(root: Path) -> None:
    if _path_is_link(root):
        raise RuntimeError("prepared index output cannot contain a symlink or junction")
    for current, directories, files in os.walk(root, topdown=True, followlinks=False):
        entries = [Path(current) / name for name in (*directories, *files)]
        linked = next((entry for entry in entries if _path_is_link(entry)), None)
        if linked is not None:
            raise RuntimeError(
                "prepared index output cannot contain a symlink or junction: "
                f"{linked.name}"
            )


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def _diagnostics(value: object) -> dict[str, Any]:
    """Keep diagnostics JSON-safe and avoid leaking temporary absolute paths."""

    if not isinstance(value, Mapping):
        return {}
    blocked = {"output_root", "prepared_root", "prepared_paths"}
    result: dict[str, Any] = {}
    for key, item in value.items():
        if str(key) in blocked:
            continue
        if isinstance(item, Mapping):
            result[str(key)] = _diagnostics(item)
        elif isinstance(item, (str, int, float, bool)) or item is None:
            result[str(key)] = item
        elif isinstance(item, Sequence) and not isinstance(
            item, (str, bytes, bytearray)
        ):
            result[str(key)] = [
                _diagnostics(entry) if isinstance(entry, Mapping) else entry
                for entry in item
            ]
    return result


def _default_embedding_factory(settings: BackendSettings) -> object:
    provider = settings.embedding_provider.casefold()
    if provider == "none":
        return None
    if provider != "ollama":
        raise ValueError(
            f"embedding provider {settings.embedding_provider!r} is not implemented"
        )
    return OllamaEmbeddingProvider(
        model=settings.embedding_model,
        endpoint=settings.embedding_endpoint,
        dimensions=settings.embedding_dimensions,
        batch_size=settings.embedding_batch_size,
        timeout=settings.embedding_timeout,
        query_instruction=settings.embedding_query_instruction,
    )


def _default_bm25_factory(root: Path | None, settings: SearchSettings) -> _BM25Index:
    return WorkspaceSearchIndex(root, settings)


def _default_dense_factory(
    root: Path | None, provider: object, device: str
) -> _DenseIndex:
    return WorkspaceDenseIndex(root, provider, device=device)


@dataclass(slots=True)
class _PreparedState:
    prepared: PreparedIndexes
    sidecars: list[dict[str, Any]]
    staging_root: Path


class WorkspaceIndexCoordinator:
    """Prepare and validate all derived indexes for one workspace mutation.

    The coordinator never writes below the live ``indexes`` directory while a
    transaction is being prepared.  Legacy builders are given a temporary
    output root and their results are copied into the three fixed staging
    slots owned by :class:`StagingArea`.
    """

    def __init__(
        self,
        workspace: WorkspaceStore | str | Path | None = None,
        settings: BackendSettings | Mapping[str, Any] | None = None,
        *,
        store: WorkspaceStore | None = None,
        bm25_factory: BM25Factory | None = None,
        dense_factory: DenseFactory | None = None,
        embedding_provider_factory: EmbeddingProviderFactory | None = None,
        candidate_provider: "CandidateRuntimeProvider | None" = None,
    ) -> None:
        if store is not None:
            if workspace is not None and workspace is not store:
                raise TypeError("workspace and store refer to different values")
            workspace = store
        if isinstance(workspace, WorkspaceStore):
            self.store = workspace
        elif isinstance(workspace, (str, Path)):
            self.store = WorkspaceStore(workspace)
        else:
            raise TypeError(
                "workspace must be a WorkspaceStore, path, or store keyword"
            )
        self.settings = load_settings(settings)
        self.search_settings = SearchSettings.from_config(self.settings)
        self.indexes_root = self.store.workspace / "indexes"
        self._bm25_factory = bm25_factory or _default_bm25_factory
        self._dense_factory = dense_factory or _default_dense_factory
        self._embedding_provider_factory = embedding_provider_factory or (
            lambda: _default_embedding_factory(self.settings)
        )
        self._embedding_provider: object = _MISSING
        self._lock = RLock()
        self._pending: _PreparedState | None = None
        self._candidate_provider = candidate_provider

    def bind_candidate_provider(
        self, provider: "CandidateRuntimeProvider | None"
    ) -> None:
        """Bind the runtime cache that must be invalidated before publication."""

        if provider is not None and not isinstance(provider, CandidateRuntimeProvider):
            raise TypeError("provider must be a CandidateRuntimeProvider or None")
        with self._lock:
            self._candidate_provider = provider

    bind_runtime_provider = bind_candidate_provider

    def _embedding_provider_or_none(self) -> object | None:
        if self._embedding_provider is _MISSING:
            self._embedding_provider = self._embedding_provider_factory()
        return self._embedding_provider  # type: ignore[return-value]

    @staticmethod
    def _close(value: object) -> None:
        close = getattr(value, "close", None)
        if callable(close):
            close()

    def _prepare_bm25(
        self,
        current: list[dict[str, Any]],
        next_sidecars: list[dict[str, Any]],
        delta: DocumentDelta,
        staging: StagingArea,
    ) -> tuple[str | None, dict[str, Any]]:
        live = self._bm25_factory(self.indexes_root, self.search_settings)
        try:
            # The migrated implementation writes ``prepared/_search/bm25``.
            # Keep that compatibility tree outside the fixed slots and copy
            # only its completed result into ``prepared/indexes/bm25``.
            with TemporaryDirectory(
                prefix="pageindex-bm25-", dir=str(staging.index_staging_root.parent)
            ) as temporary:
                result = live.prepare_document_delta(current, delta, temporary)
                prepared_root = getattr(result, "prepared_root", None)
                if prepared_root is not None:
                    source = Path(prepared_root)
                    temporary_root = Path(temporary).resolve()
                    if not _inside(source, temporary_root):
                        raise RuntimeError(
                            "BM25 builder returned an unsafe staging path"
                        )
                    target = staging.prepare_index("bm25")
                    _copy_tree(source, target)
                    return "indexes/bm25", {
                        "action": getattr(result, "action", "updated"),
                        "fingerprint": getattr(result, "fingerprint", None),
                    }
        finally:
            self._close(live)

        # A new workspace has no live BM25 tree for the incremental adapter to
        # copy.  Build the first snapshot directly in the fixed staging slot.
        target = staging.prepare_index("bm25")
        staged = self._bm25_factory(staging.index_staging_root, self.search_settings)
        try:
            result = staged.ensure_ready(next_sidecars, force_rebuild=True)
            return "indexes/bm25", {"action": "rebuilt", **_diagnostics(result)}
        finally:
            self._close(staged)

    def _prepare_dense(
        self,
        next_sidecars: list[dict[str, Any]],
        delta: DocumentDelta,
        staging: StagingArea,
    ) -> tuple[str | None, str | None, dict[str, Any]]:
        provider = self._embedding_provider_or_none()
        live_faiss = self.indexes_root / "faiss"
        live_embeddings = self.indexes_root / "embeddings"
        live_dense = live_faiss.is_dir() and any(live_faiss.iterdir())
        live_dense = live_dense or (
            live_embeddings.is_dir() and any(live_embeddings.iterdir())
        )
        if provider is None:
            if live_dense:
                raise RuntimeError(
                    "active semantic indexes require an embedding provider"
                )
            return None, None, {"action": "disabled"}

        live = self._dense_factory(
            self.indexes_root, provider, self.settings.faiss_device
        )
        try:
            if live_dense:
                with TemporaryDirectory(
                    prefix="pageindex-dense-",
                    dir=str(staging.index_staging_root.parent),
                ) as temporary:
                    result = live.apply_document_delta(next_sidecars, delta, temporary)
                    prepared = (
                        result.get("prepared_paths", {})
                        if isinstance(result, Mapping)
                        else {}
                    )
                    cache = prepared.get("embedding_cache")
                    faiss_root = prepared.get("faiss")
                    if not isinstance(cache, (str, Path)) or not isinstance(
                        faiss_root, (str, Path)
                    ):
                        raise RuntimeError(
                            "dense builder did not return both staged outputs"
                        )
                    temporary_root = Path(temporary).resolve()
                    cache_path = Path(cache)
                    faiss_path = Path(faiss_root)
                    if not _inside(cache_path, temporary_root) or not _inside(
                        faiss_path, temporary_root
                    ):
                        raise RuntimeError(
                            "dense builder returned an unsafe staging path"
                        )
                    _copy_file_tree(cache_path, staging.prepare_index("embeddings"))
                    _copy_tree(faiss_path, staging.prepare_index("faiss"))
                    return "indexes/embeddings", "indexes/faiss", _diagnostics(result)
        finally:
            self._close(live)

        if delta.action == "delete":
            return None, None, {"action": "deferred"}
        # Bootstrap a semantic snapshot directly into the fixed slots.
        staged = self._dense_factory(
            staging.index_staging_root, provider, self.settings.faiss_device
        )
        try:
            result = staged.ensure_ready(next_sidecars, force_rebuild=True)
            if (
                not (staging.index_staging_root / "embeddings").is_dir()
                or not (staging.index_staging_root / "faiss").is_dir()
            ):
                raise RuntimeError(
                    "dense builder did not create both fixed index slots"
                )
            staging.prepare_index("embeddings")
            staging.prepare_index("faiss")
            return (
                "indexes/embeddings",
                "indexes/faiss",
                {
                    "action": "rebuilt",
                    **_diagnostics(result),
                },
            )
        finally:
            self._close(staged)

    def prepare(
        self,
        current: list[dict[str, Any]],
        delta: DocumentDelta,
        staging: StagingArea,
    ) -> PreparedIndexes:
        if not isinstance(current, list):
            raise TypeError("current must be a list")
        if not isinstance(delta, DocumentDelta):
            raise TypeError("delta must be a DocumentDelta")
        if not isinstance(staging, StagingArea):
            raise TypeError("staging must be a StagingArea")
        with self._lock:
            self._pending = None
            provider = self._candidate_provider
            if provider is not None:
                provider.invalidate()
            next_sidecars = _sidecars_after_delta(current, delta)
            bm25_path, bm25_diag = self._prepare_bm25(
                current, next_sidecars, delta, staging
            )
            cache_path, faiss_path, dense_diag = self._prepare_dense(
                next_sidecars, delta, staging
            )
            prepared = PreparedIndexes(
                bm25_relative_path=bm25_path,
                embedding_cache_relative_path=cache_path,
                faiss_relative_path=faiss_path,
                diagnostics={"bm25": bm25_diag, "dense": dense_diag},
            )
            self._pending = _PreparedState(
                prepared=prepared,
                sidecars=next_sidecars,
                staging_root=staging.index_staging_root,
            )
            return prepared

    def _validate_bm25(self, root: Path, sidecars: list[dict[str, Any]]) -> None:
        checker = self._bm25_factory(root.parent, self.search_settings)
        try:
            result = checker.ensure_ready(sidecars, force_rebuild=False)
            action = result.get("action") if isinstance(result, Mapping) else None
            if action not in {"loaded", "already_ready"}:
                raise RuntimeError("staged BM25 validation rebuilt instead of loading")
        finally:
            self._close(checker)

    def _validate_dense(self, root: Path, sidecars: list[dict[str, Any]]) -> None:
        provider = self._embedding_provider_or_none()
        if provider is None:
            raise RuntimeError(
                "cannot validate a semantic index without an embedding provider"
            )
        checker = self._dense_factory(root.parent, provider, self.settings.faiss_device)
        try:
            result = checker.ensure_ready(sidecars, force_rebuild=False)
            action = result.get("action") if isinstance(result, Mapping) else None
            if action not in {"loaded", "already_ready"}:
                raise RuntimeError("staged dense validation rebuilt instead of loading")
        finally:
            self._close(checker)

    def validate(self, prepared: PreparedIndexes) -> None:
        if not isinstance(prepared, PreparedIndexes):
            raise TypeError("prepared must be PreparedIndexes")
        with self._lock:
            state = self._pending
            self._pending = None
            if state is None or state.prepared != prepared:
                raise RuntimeError("no matching prepared index transaction")
            root = state.staging_root
            if prepared.bm25_relative_path is not None:
                self._validate_bm25(root / "bm25", state.sidecars)
            if (
                prepared.embedding_cache_relative_path is not None
                or prepared.faiss_relative_path is not None
            ):
                self._validate_dense(root / "faiss", state.sidecars)


class CandidateRuntimePreflightError(RuntimeError):
    """Raised when a required search component fails startup preflight."""


class CandidateRuntimeProvider:
    """Load a candidate runtime whenever the published corpus token changes."""

    def __init__(
        self,
        store: WorkspaceStore,
        settings: BackendSettings | Mapping[str, Any] | None = None,
        *,
        runtime_factory: CandidateRuntimeFactory | None = None,
        bm25_factory: BM25Factory | None = None,
        dense_factory: DenseFactory | None = None,
        embedding_provider_factory: EmbeddingProviderFactory | None = None,
        reranker_factory: Callable[[], object] | None = None,
    ) -> None:
        if not isinstance(store, WorkspaceStore):
            raise TypeError("store must be a WorkspaceStore")
        self.store = store
        self.settings = load_settings(settings)
        self.search_settings = SearchSettings.from_config(self.settings)
        self.indexes_root = store.workspace / "indexes"
        self._runtime_factory = runtime_factory
        self._bm25_factory = bm25_factory or _default_bm25_factory
        self._dense_factory = dense_factory or _default_dense_factory
        self._embedding_provider_factory = embedding_provider_factory or (
            lambda: _default_embedding_factory(self.settings)
        )
        self._reranker_factory = reranker_factory
        self._runtime: object | None = None
        self._token: str | None = None
        self._initialization_failures: dict[str, Exception] = {}
        self._lock = RLock()
        self._closed = False

    @property
    def corpus_token(self) -> str | None:
        return self._token

    @property
    def initialization_failures(self) -> dict[str, dict[str, str]]:
        with self.store.write_lock:
            return {
                component: {
                    "error_type": type(error).__name__,
                    "message": self._error_message(error),
                }
                for component, error in self._initialization_failures.items()
            }

    @staticmethod
    def _error_message(error: Exception) -> str:
        message = " ".join(str(error).split())
        return (message or type(error).__name__)[:1000]

    def _record_failure(self, component: str, error: Exception) -> None:
        self._initialization_failures[component] = error
        logger.error(
            "candidate_runtime_initialization_failed component=%s "
            "error_type=%s error=%s",
            component,
            type(error).__name__,
            self._error_message(error),
        )

    @staticmethod
    def _sidecars(snapshot: WorkspaceSnapshot) -> list[dict[str, Any]]:
        result = []
        for record in snapshot.records:
            document = snapshot.load_document(record.doc_id)
            sidecar = document.get("search_sidecar")
            if not isinstance(sidecar, Mapping):
                raise RuntimeError(f"document {record.doc_id!r} has no search sidecar")
            result.append(dict(sidecar))
        return result

    def _default_runtime(self, snapshot: WorkspaceSnapshot) -> object:
        self._initialization_failures.clear()
        sidecars = self._sidecars(snapshot)
        lexical = None
        bm25_root = self.indexes_root / "bm25"
        if bm25_root.is_dir() and any(bm25_root.iterdir()):
            try:
                lexical = self._bm25_factory(self.indexes_root, self.search_settings)
                loader = getattr(lexical, "load_existing", None)
                result = (
                    loader(sidecars)
                    if callable(loader)
                    else lexical.ensure_ready(sidecars, force_rebuild=False)
                )
                if isinstance(result, Mapping) and result.get("action") not in {
                    "loaded",
                    "already_ready",
                }:
                    raise RuntimeError("live BM25 index could not be loaded")
            except Exception as exc:
                self._record_failure("bm25", exc)
                if lexical is not None:
                    self._close_runtime(lexical, strict=False)
                lexical = None

        dense = None
        faiss_root = self.indexes_root / "faiss"
        embeddings_root = self.indexes_root / "embeddings"
        dense_published = (faiss_root.is_dir() and any(faiss_root.iterdir())) or (
            embeddings_root.is_dir() and any(embeddings_root.iterdir())
        )
        provider = None
        if dense_published:
            try:
                provider = self._embedding_provider_factory()
                if provider is not None:
                    dense = self._dense_factory(
                        self.indexes_root, provider, self.settings.faiss_device
                    )
                    loader = getattr(dense, "load_existing", None)
                    result = (
                        loader(sidecars)
                        if callable(loader)
                        else dense.ensure_ready(sidecars, force_rebuild=False)
                    )
                    if isinstance(result, Mapping) and result.get("action") not in {
                        "loaded",
                        "already_ready",
                    }:
                        raise RuntimeError("live dense index could not be loaded")
            except Exception as exc:
                self._record_failure("semantic", exc)
                if dense is not None:
                    self._close_runtime(dense, strict=False)
                if provider is not None and provider is not dense:
                    self._close_runtime(provider, strict=False)
                dense = None

        registry = None
        reranker = None
        reranker_enabled = self._reranker_factory is not None or (
            self.settings.reranker_provider.casefold() != "none"
        )
        if reranker_enabled:
            try:
                registry = NodePassageRegistry.from_sidecars(sidecars)
            except Exception as exc:
                self._record_failure("reranker_registry", exc)
                registry = None

        if registry is not None:
            try:
                if self._reranker_factory is not None:
                    reranker = self._reranker_factory()
                else:
                    options = {
                        "revision": self.settings.reranker_revision,
                        "max_length": self.settings.reranker_max_length,
                        "batch_size": self.settings.reranker_batch_size,
                        "device": "auto",
                        "dtype": self.settings.reranker_dtype,
                    }
                    if self.settings.reranker_instruction.strip():
                        options["instruction"] = (
                            self.settings.reranker_instruction.strip()
                        )
                    reranker = create_reranker(
                        self.settings.reranker_provider,
                        self.settings.reranker_model,
                        **options,
                    )
            except Exception as exc:
                self._record_failure("reranker_factory", exc)
                if reranker is not None:
                    self._close_runtime(reranker, strict=False)
                reranker = None
                registry = None

        if reranker is not None:
            try:
                ensure_ready = getattr(reranker, "ensure_ready", None)
                if callable(ensure_ready):
                    ensure_ready()
            except Exception as exc:
                self._record_failure("reranker_preflight", exc)
                self._close_runtime(reranker, strict=False)
                reranker = None
                registry = None
        return CandidateSearchRuntime(
            lexical,
            dense,
            rrf_k=self.settings.search_rrf_k,
            reranker=reranker,
            rerank_registry=registry,
            reranker_candidates=self.settings.reranker_candidates,
            bm25_fallback_enabled=self.settings.bm25_fallback_enabled,
        )

    def preflight(self) -> dict[str, object]:
        """Load configured search models before the API accepts requests."""

        with self.store.write_lock:
            runtime = self._get_locked(self.store.snapshot())
            enabled = self._reranker_factory is not None or (
                self.settings.reranker_provider.casefold() != "none"
            )
            reranker = getattr(runtime, "reranker", None)
            diagnostics: dict[str, object] = {
                "reranker": {
                    "enabled": enabled,
                    "status": "disabled" if not enabled else "ready",
                }
            }
            if enabled and reranker is None:
                failure = next(
                    (
                        self._initialization_failures[name]
                        for name in (
                            "reranker_preflight",
                            "reranker_factory",
                            "reranker_registry",
                        )
                        if name in self._initialization_failures
                    ),
                    None,
                )
                diagnostics["reranker"] = {
                    "enabled": True,
                    "status": "unavailable",
                    "failures": self.initialization_failures,
                }
                if self.settings.reranker_required:
                    detail = (
                        self._error_message(failure)
                        if failure is not None
                        else "reranker runtime was not created"
                    )
                    raise CandidateRuntimePreflightError(
                        f"required reranker failed startup preflight: {detail}"
                    ) from failure
            elif enabled:
                metrics = getattr(reranker, "resource_metrics", None)
                if callable(metrics):
                    diagnostics["reranker"]["resource_metrics"] = metrics()
            return diagnostics

    def _get_locked(self, snapshot: WorkspaceSnapshot) -> object:
        if self._closed:
            raise RuntimeError("candidate runtime provider is closed")
        if self._runtime is not None and self._token == snapshot.corpus_token:
            return self._runtime
        factory = self._runtime_factory or self._default_runtime
        loaded = factory(snapshot)
        previous = self._runtime
        self._runtime = loaded
        self._token = snapshot.corpus_token
        if previous is not None and previous is not loaded:
            self._close_runtime(previous, strict=False)
        return loaded

    @staticmethod
    def _close_runtime(runtime: object, *, strict: bool) -> None:
        direct_close = getattr(runtime, "close", None)
        if callable(direct_close):
            try:
                direct_close()
            except Exception:
                if strict:
                    raise
            return
        seen: set[int] = set()
        first_error: Exception | None = None
        for name in ("lexical", "dense", "reranker"):
            value = getattr(runtime, name, None)
            if value is None or id(value) in seen:
                continue
            seen.add(id(value))
            close = getattr(value, "close", None)
            if callable(close):
                try:
                    close()
                except Exception as exc:
                    if first_error is None:
                        first_error = exc
        if first_error is not None and strict:
            raise first_error

    def get_runtime(self) -> object:
        with self.store.write_lock:
            return self._get_locked(self.store.snapshot())

    def provide(self) -> object:
        return self.get_runtime()

    def search(self, *args: Any, **kwargs: Any) -> Mapping[str, Any]:
        with self.store.write_lock:
            runtime = self._get_locked(self.store.snapshot())
            search = getattr(runtime, "search", None)
            if not callable(search):
                raise TypeError("candidate runtime must provide search(...)")
            return search(*args, **kwargs)

    def invalidate(self) -> None:
        """Drop the current runtime and release live index/model handles."""

        with self.store.write_lock:
            runtime = self._runtime
            # Clear the reference before attempting cleanup.  A failing close
            # must never leave a half-closed runtime available to a later
            # search or mutation.
            self._runtime = None
            self._token = None
            if runtime is not None:
                self._close_runtime(runtime, strict=True)

    def close(self) -> None:
        with self.store.write_lock:
            if self._closed:
                return
            runtime = self._runtime
            self._runtime = None
            self._token = None
            if runtime is not None:
                self._close_runtime(runtime, strict=False)
            self._closed = True


__all__ = [
    "CandidateRuntimePreflightError",
    "CandidateRuntimeProvider",
    "WorkspaceIndexCoordinator",
]

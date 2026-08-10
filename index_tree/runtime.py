from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING, Any, Protocol, TypeVar, cast

from .config import BackendSettings, load_project_environment, load_settings
from .infrastructure.workspace_store import WorkspaceStore

if TYPE_CHECKING:
    from .services.catalog_service import CatalogService
    from .services.document_service import DocumentService
    from .services.evidence_service import EvidenceService
    from .services.retrieval_service import RetrievalService


class Closable(Protocol):
    def close(self) -> object: ...


ResourceT = TypeVar("ResourceT")
_MISSING = object()


@dataclass(slots=True)
class _LazyResource:
    factory: Callable[[], object]
    closer: Callable[[object], object] | None = None
    value: object = _MISSING


def _bound_workspace_store(service: object) -> WorkspaceStore | None:
    """Return an explicitly exposed WorkspaceStore binding, if any."""

    for attribute in ("workspace", "store", "workspace_store"):
        value = getattr(service, attribute, None)
        if isinstance(value, WorkspaceStore):
            return value
    candidates = getattr(service, "candidates", None)
    candidate_store = getattr(candidates, "store", None)
    if isinstance(candidate_store, WorkspaceStore):
        return candidate_store
    return None


class Runtime:
    """Own the process-wide services and lazy resources for one workspace."""

    def __init__(
        self,
        workspace: str | Path,
        settings: BackendSettings | Mapping[str, Any] | None = None,
        *,
        environment: Mapping[str, str] | None = None,
        workspace_store: "WorkspaceStore | None" = None,
        document_service: "DocumentService | None" = None,
        retrieval_service: "RetrievalService | None" = None,
        catalog_service: "CatalogService | None" = None,
        evidence_service: "EvidenceService | None" = None,
    ) -> None:
        if isinstance(workspace, str) and not workspace.strip():
            raise ValueError("workspace must be a non-empty path")
        if not isinstance(workspace, (str, Path)):
            raise TypeError("workspace must be a string or Path")

        self.environment = (
            load_project_environment() if environment is None else dict(environment)
        )
        self.settings = load_settings(settings, environ=self.environment)
        if workspace_store is not None and not isinstance(
            workspace_store, WorkspaceStore
        ):
            raise TypeError("workspace_store must be a WorkspaceStore")
        requested_workspace = Path(workspace).expanduser().resolve(strict=False)
        self.workspace = (
            workspace_store.workspace
            if workspace_store is not None
            else requested_workspace
        )
        self.write_lock = (
            workspace_store.write_lock if workspace_store is not None else RLock()
        )
        self.mutation_lock = self.write_lock
        self._resource_lock = RLock()
        self._resources: dict[str, _LazyResource] = {}
        self._closed = False

        owned_store = (
            workspace_store
            if workspace_store is not None
            else WorkspaceStore(self.workspace, write_lock=self.write_lock)
        )
        self.workspace_store = owned_store
        self.store = owned_store
        for injected in (
            document_service,
            retrieval_service,
            catalog_service,
            evidence_service,
        ):
            bound_store = _bound_workspace_store(injected)
            if bound_store is not None and bound_store is not owned_store:
                raise ValueError(
                    "injected service is bound to a different workspace store"
                )
        # Service construction is intentionally local and lazy with respect to
        # heavyweight search resources.  Parsers, coordinators, and the
        # token-aware candidate provider are cheap ports; embedding and
        # reranker factories are only invoked by a mutation or search.
        auto_services: set[str] = set()
        candidate_provider = None
        index_coordinator = None
        from .infrastructure.search.coordinator import CandidateRuntimeProvider

        if document_service is None:
            from .infrastructure.document_parser import BackendDocumentParser
            from .infrastructure.search.coordinator import WorkspaceIndexCoordinator
            from .services.document_service import DocumentService

            parser = BackendDocumentParser(
                self.settings,
                environment=self.environment,
                checkpoint_root=(
                    self.workspace / ".pageindex" / "parse-checkpoints"
                ),
            )
            indexes = WorkspaceIndexCoordinator(
                store=owned_store,
                settings=self.settings,
            )
            index_coordinator = indexes
            document_service = DocumentService(
                workspace=owned_store,
                parser=parser,
                indexes=indexes,
            )
            auto_services.add("document")
        if retrieval_service is None:
            from .services.retrieval_service import RetrievalService

            candidate_provider = CandidateRuntimeProvider(
                owned_store,
                settings=self.settings,
            )
            retrieval_service = RetrievalService(candidate_provider, owned_store)
            auto_services.add("retrieval")
        else:
            injected_candidates = getattr(retrieval_service, "candidates", None)
            if isinstance(injected_candidates, CandidateRuntimeProvider):
                candidate_provider = injected_candidates
        if catalog_service is None:
            from .services.catalog_service import CatalogService

            catalog_service = CatalogService(owned_store)
            auto_services.add("catalog")
        if evidence_service is None:
            from .services.evidence_service import EvidenceService

            evidence_service = EvidenceService(owned_store)
            auto_services.add("evidence")

        if candidate_provider is not None:
            if index_coordinator is None:
                index_coordinator = getattr(document_service, "indexes", None)
            bind_provider = getattr(index_coordinator, "bind_candidate_provider", None)
            if callable(bind_provider):
                bind_provider(candidate_provider)

        self.document = document_service
        self.retrieval = retrieval_service
        self.catalog = catalog_service
        self.evidence = evidence_service
        self._default_services = auto_services
        self._candidate_provider = candidate_provider
        self._index_coordinator = index_coordinator

    @property
    def document_service(self) -> "DocumentService | None":
        return self.document

    @property
    def retrieval_service(self) -> "RetrievalService | None":
        return self.retrieval

    @property
    def catalog_service(self) -> "CatalogService | None":
        return self.catalog

    @property
    def evidence_service(self) -> "EvidenceService | None":
        return self.evidence

    @property
    def closed(self) -> bool:
        with self._resource_lock:
            return self._closed

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("runtime is closed")

    def bind_workspace_store(self, store: "WorkspaceStore") -> None:
        with self._resource_lock:
            self._ensure_open()
            if self.workspace_store is store:
                return
            raise RuntimeError("runtime already owns a workspace store")

    def bind_services(
        self,
        *,
        document: "DocumentService | None" = None,
        retrieval: "RetrievalService | None" = None,
        catalog: "CatalogService | None" = None,
        evidence: "EvidenceService | None" = None,
    ) -> None:
        with self._resource_lock:
            self._ensure_open()
            bindings = {
                "document": document,
                "retrieval": retrieval,
                "catalog": catalog,
                "evidence": evidence,
            }
            for name, service in bindings.items():
                if service is None:
                    continue
                bound_store = _bound_workspace_store(service)
                if bound_store is not None and bound_store is not self.store:
                    raise ValueError(
                        "injected service is bound to a different workspace store"
                    )
                current = getattr(self, name)
                if name in self._default_services:
                    setattr(self, name, service)
                    self._default_services.remove(name)
                    if name == "document":
                        self._index_coordinator = getattr(service, "indexes", None)
                        bind = getattr(
                            self._index_coordinator, "bind_candidate_provider", None
                        )
                        if callable(bind) and self._candidate_provider is not None:
                            bind(self._candidate_provider)
                    if name == "retrieval":
                        provider = self._candidate_provider
                        if provider is not None and provider is not service:
                            close = getattr(provider, "close", None)
                            if callable(close):
                                close()
                        self._candidate_provider = None
                        coordinator = self._index_coordinator
                        unbind = getattr(coordinator, "bind_candidate_provider", None)
                        if callable(unbind):
                            unbind(None)
                        from .infrastructure.search.coordinator import (
                            CandidateRuntimeProvider,
                        )

                        injected_candidates = getattr(service, "candidates", None)
                        if isinstance(injected_candidates, CandidateRuntimeProvider):
                            self._candidate_provider = injected_candidates
                            if callable(unbind):
                                unbind(injected_candidates)
                    continue
                if current is not None and current is not service:
                    raise RuntimeError(f"runtime service {name!r} is already bound")
                setattr(self, name, service)

    def register_lazy_resource(
        self,
        name: str,
        factory: Callable[[], ResourceT],
        *,
        closer: Callable[[ResourceT], object] | None = None,
    ) -> None:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("resource name must be a non-empty string")
        if not callable(factory):
            raise TypeError("resource factory must be callable")
        normalized = name.strip()
        with self._resource_lock:
            self._ensure_open()
            if normalized in self._resources:
                raise ValueError(f"resource {normalized!r} is already registered")
            untyped_closer = cast(Callable[[object], object] | None, closer)
            self._resources[normalized] = _LazyResource(factory, untyped_closer)

    register_resource = register_lazy_resource

    def has_resource(self, name: str, *, loaded_only: bool = False) -> bool:
        with self._resource_lock:
            resource = self._resources.get(name)
            return resource is not None and (
                not loaded_only or resource.value is not _MISSING
            )

    def get_resource(self, name: str) -> ResourceT:
        with self._resource_lock:
            self._ensure_open()
            try:
                resource = self._resources[name]
            except KeyError as exc:
                raise KeyError(f"resource {name!r} is not registered") from exc
            if resource.value is _MISSING:
                resource.value = resource.factory()
            return cast(ResourceT, resource.value)

    def release_resource(self, name: str) -> bool:
        with self._resource_lock:
            try:
                resource = self._resources[name]
            except KeyError as exc:
                raise KeyError(f"resource {name!r} is not registered") from exc
            if resource.value is _MISSING:
                return False
            value = resource.value
            if resource.closer is not None:
                resource.closer(value)
            else:
                close = getattr(value, "close", None)
                if callable(close):
                    close()
            resource.value = _MISSING
            return True

    def release_search_resources(self) -> None:
        with self._resource_lock:
            names = tuple(
                name
                for name, resource in self._resources.items()
                if resource.value is not _MISSING
            )
            first_error: Exception | None = None
            for name in names:
                try:
                    self.release_resource(name)
                except Exception as exc:
                    if first_error is None:
                        first_error = exc
                    else:
                        first_error.add_note(
                            f"also failed to release resource {name!r}: "
                            f"{type(exc).__name__}: {exc}"
                        )
            if first_error is not None:
                raise first_error

    def preflight(self) -> dict[str, object]:
        """Load required search resources before serving HTTP requests."""

        with self._resource_lock:
            self._ensure_open()
            provider = self._candidate_provider
            if provider is None:
                return {}
            preflight = getattr(provider, "preflight", None)
            if not callable(preflight):
                return {}
            result = preflight()
            return dict(result) if isinstance(result, Mapping) else {}

    def close(self) -> None:
        with self._resource_lock:
            if self._closed:
                return
            provider = self._candidate_provider
            if provider is not None:
                close = getattr(provider, "close", None)
                if callable(close):
                    close()
                self._candidate_provider = None
            self.release_search_resources()
            self._closed = True

    def __enter__(self) -> "Runtime":
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self.close()


__all__ = ["Runtime"]

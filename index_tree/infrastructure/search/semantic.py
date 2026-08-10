from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Protocol
from urllib import error as urllib_error
from urllib import request as urllib_request

import numpy as np

from ...config import load_project_environment


DEFAULT_OLLAMA_BASE_URL = "http://127.0.0.1:11434"
DEFAULT_QUERY_INSTRUCTION = (
    "Given a user question, retrieve relevant documents or sections that "
    "provide evidence for answering it."
)


class EmbeddingError(RuntimeError):
    """Base error for local embedding failures."""


class EmbeddingTransportError(EmbeddingError):
    """Raised when Ollama cannot be reached or returns an HTTP error."""


class EmbeddingResponseError(EmbeddingError):
    """Raised when Ollama returns an invalid embedding response."""


class JsonTransport(Protocol):
    def request(
        self,
        method: str,
        url: str,
        payload: dict | None,
        timeout: float,
    ) -> dict:
        raise RuntimeError("Protocol methods are not called directly.")


class UrllibJsonTransport:
    def request(
        self,
        method: str,
        url: str,
        payload: dict | None,
        timeout: float,
    ) -> dict:
        body = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib_request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib_request.urlopen(req, timeout=timeout) as response:
                raw = response.read()
        except (
            urllib_error.HTTPError,
            urllib_error.URLError,
            TimeoutError,
            OSError,
        ) as exc:
            raise EmbeddingTransportError(
                f"Ollama request failed for {url}: {exc}"
            ) from exc
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise EmbeddingResponseError("Ollama returned invalid JSON.") from exc
        if not isinstance(decoded, dict):
            raise EmbeddingResponseError("Ollama response must be a JSON object.")
        return decoded


def resolve_ollama_base_url(explicit_endpoint: str | None = None) -> str:
    endpoint = (explicit_endpoint or "").strip()
    if not endpoint:
        endpoint = load_project_environment().get(
            "PAGEINDEX_OLLAMA_BASE_URL", ""
        ).strip()
    if not endpoint:
        endpoint = DEFAULT_OLLAMA_BASE_URL
    return endpoint.rstrip("/")


@dataclass(frozen=True)
class EmbeddingModelFingerprint:
    provider: str
    model: str
    digest: str
    dimensions: int

    def as_dict(self) -> dict:
        return {
            "provider": self.provider,
            "model": self.model,
            "digest": self.digest,
            "dimensions": self.dimensions,
        }


class OllamaEmbeddingProvider:
    def __init__(
        self,
        model: str = "qwen3-embedding:0.6b",
        endpoint: str | None = None,
        dimensions: int = 1024,
        batch_size: int = 16,
        timeout: float = 30,
        query_instruction: str = DEFAULT_QUERY_INSTRUCTION,
        transport: JsonTransport | None = None,
    ):
        if not isinstance(model, str) or not model.strip():
            raise ValueError("model must be a non-empty string")
        if (
            isinstance(dimensions, bool)
            or not isinstance(dimensions, int)
            or dimensions <= 0
        ):
            raise ValueError("dimensions must be a positive integer")
        if (
            isinstance(batch_size, bool)
            or not isinstance(batch_size, int)
            or batch_size <= 0
        ):
            raise ValueError("batch_size must be a positive integer")
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or timeout <= 0
        ):
            raise ValueError("timeout must be positive")
        if not isinstance(query_instruction, str) or not query_instruction.strip():
            raise ValueError("query_instruction must be a non-empty string")

        self.model = model.strip()
        self.endpoint = resolve_ollama_base_url(endpoint)
        self.dimensions = dimensions
        self.batch_size = batch_size
        self.timeout = float(timeout)
        self.query_instruction = query_instruction.strip()
        self.transport = transport or UrllibJsonTransport()

    def _request(
        self,
        path: str,
        payload: dict | None = None,
        method: str = "POST",
    ) -> dict:
        return self.transport.request(
            method,
            f"{self.endpoint}{path}",
            payload,
            self.timeout,
        )

    def _embed_batch(self, texts: list[str]) -> np.ndarray:
        response = self._request(
            "/api/embed",
            {"model": self.model, "input": texts},
        )
        embeddings = response.get("embeddings")
        if not isinstance(embeddings, list) or len(embeddings) != len(texts):
            raise EmbeddingResponseError(
                "Ollama embedding count does not match the input count."
            )
        try:
            matrix = np.asarray(embeddings, dtype=np.float32)
        except (TypeError, ValueError) as exc:
            raise EmbeddingResponseError("Ollama embeddings must be numeric.") from exc
        if matrix.shape != (len(texts), self.dimensions):
            raise EmbeddingResponseError(
                f"Expected embeddings with shape ({len(texts)}, {self.dimensions}), "
                f"got {matrix.shape}."
            )
        if not np.isfinite(matrix).all():
            raise EmbeddingResponseError("Ollama embeddings contain non-finite values.")
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        if np.any(norms <= 0) or not np.isfinite(norms).all():
            raise EmbeddingResponseError("Ollama returned a zero-length embedding.")
        return np.ascontiguousarray(matrix / norms, dtype=np.float32)

    @staticmethod
    def _validate_texts(texts: list[str]) -> list[str]:
        if not isinstance(texts, list):
            raise TypeError("texts must be a list of strings")
        if any(not isinstance(text, str) for text in texts):
            raise TypeError("texts must contain only strings")
        return texts

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        texts = self._validate_texts(texts)
        if not texts:
            return np.empty((0, self.dimensions), dtype=np.float32)
        batches = []
        for offset in range(0, len(texts), self.batch_size):
            batches.append(self._embed_batch(texts[offset : offset + self.batch_size]))
        return np.ascontiguousarray(np.concatenate(batches, axis=0), dtype=np.float32)

    def embed_query(self, query: str) -> np.ndarray:
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string")
        encoded = f"{self.query_instruction}\n\nQuery: {query.strip()}"
        return self._embed_batch([encoded])[0]

    def model_fingerprint(self) -> EmbeddingModelFingerprint:
        response = self._request("/api/tags", payload=None, method="GET")
        models = response.get("models")
        if not isinstance(models, list):
            raise EmbeddingResponseError(
                "Ollama tags response does not contain models."
            )

        requested = self.model.casefold()
        requested_without_latest = requested.removesuffix(":latest")
        for item in models:
            if not isinstance(item, dict):
                continue
            names = {
                str(item.get(key, "")).casefold()
                for key in ("name", "model")
                if item.get(key)
            }
            normalized_names = names | {name.removesuffix(":latest") for name in names}
            if (
                requested not in normalized_names
                and requested_without_latest not in normalized_names
            ):
                continue
            digest = item.get("digest")
            if not isinstance(digest, str) or not digest.strip():
                raise EmbeddingResponseError(
                    f"Ollama model {self.model!r} does not expose a digest."
                )
            return EmbeddingModelFingerprint(
                provider="ollama",
                model=self.model,
                digest=digest.strip(),
                dimensions=self.dimensions,
            )
        raise EmbeddingResponseError(f"Ollama model {self.model!r} is not installed.")

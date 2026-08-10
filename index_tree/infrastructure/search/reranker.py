from __future__ import annotations

import gc
import hashlib
import inspect
import json
import math
import re
import threading
import time
from dataclasses import dataclass
from numbers import Real
from types import MappingProxyType
from typing import Mapping, Protocol, Sequence

import numpy as np

from .sidecar import validate_search_sidecar


NODE_PASSAGE_SCHEMA_VERSION = "stage2d-tree-summary-v1"
QWEN3_PROMPT_SCHEMA_VERSION = "qwen3-reranker-yes-no-v1"
DEFAULT_RERANK_INSTRUCTION = (
    "Given a user question, rank passages that provide direct evidence for "
    "answering it or determining that it is unsupported or unanswerable. "
    "Prefer direct evidence over passages that are merely topically related."
)

_QWEN3_PREFIX = (
    "<|im_start|>system\n"
    "Judge whether the Document meets the requirements based on the Query and "
    'the Instruct provided. Note that the answer can only be "yes" or "no".'
    "<|im_end|>\n<|im_start|>user\n"
)
_QWEN3_SUFFIX = "<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"
_CUDA_DEVICE_RE = re.compile(r"^cuda(?::[0-9]+)?$")


class RerankerError(RuntimeError):
    """Base error for reranker construction, input, and inference failures."""


class RerankerUnavailableError(RerankerError):
    """Raised when the requested local reranker runtime cannot be used."""


class RerankerInputError(RerankerError):
    """Raised when passages or candidate identities are invalid."""


class RerankerOutputError(RerankerError):
    """Raised when a backend returns malformed or non-finite scores."""


class Reranker(Protocol):
    def model_fingerprint(self) -> dict:
        raise RuntimeError("Protocol methods are not called directly.")

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        raise RuntimeError("Protocol methods are not called directly.")

    def resource_metrics(self) -> dict:
        raise RuntimeError("Protocol methods are not called directly.")

    def close(self) -> dict:
        raise RuntimeError("Protocol methods are not called directly.")


@dataclass(frozen=True, order=True)
class NodePassageKey:
    doc_id: str
    document_revision: str
    node_id: str

    @classmethod
    def from_hit(cls, hit: Mapping[str, object]) -> "NodePassageKey":
        if not isinstance(hit, Mapping):
            raise RerankerInputError("node hits must be mappings")
        values = {}
        for field in ("doc_id", "document_revision", "node_id"):
            value = hit.get(field)
            if not isinstance(value, str) or not value.strip():
                raise RerankerInputError(f"node hits require a non-empty {field}")
            values[field] = value.strip()
        return cls(**values)


def _canonical_json_hash(value: object) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _text(value: object, field: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise RerankerInputError(f"{field} must be a string")
    return value.strip()


def _title_path(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise RerankerInputError("title_path must be a string or a list of strings")
    return " > ".join(item.strip() for item in value if item.strip())


def _project_node_passage(
    document: Mapping[str, object], node: Mapping[str, object]
) -> str:
    summary = _text(node.get("summary"), "summary")
    fallback = ""
    if not summary:
        fallback = _text(node.get("embedding_text"), "embedding_text")
        if not fallback:
            fallback = _text(node.get("visual_summary"), "visual_summary")
        if not fallback:
            fallback = _title_path(node.get("title_path"))
        if not fallback:
            fallback = _text(node.get("title"), "title")
        if not fallback:
            raise RerankerInputError(
                "nodes without a summary require embedding_text as a fallback"
            )

    fields = (
        ("Document", _text(document.get("doc_name"), "doc_name")),
        (
            "Document description",
            _text(document.get("doc_description"), "doc_description"),
        ),
        ("Title path", _title_path(node.get("title_path"))),
        ("Title", _text(node.get("title"), "title")),
        ("Summary", summary),
        ("Visual summary", _text(node.get("visual_summary"), "visual_summary")),
        ("Content", fallback),
    )
    passage = "\n".join(f"{label}: {value}" for label, value in fields if value)
    if not passage:
        raise RerankerInputError("reranker passage projection is empty")
    return passage


class NodePassageRegistry:
    """Private, revision-strict node text used only during reranker inference."""

    def __init__(self, passages: Mapping[NodePassageKey, str]):
        copied = {}
        for key, passage in passages.items():
            if not isinstance(key, NodePassageKey):
                raise TypeError("passage registry keys must be NodePassageKey values")
            if not isinstance(passage, str) or not passage.strip():
                raise RerankerInputError(
                    "passage registry values must be non-empty strings"
                )
            if key in copied:
                raise RerankerInputError(f"duplicate passage identity: {key}")
            copied[key] = passage
        self._passages = MappingProxyType(copied)
        registry_rows = [
            {
                "doc_id": key.doc_id,
                "document_revision": key.document_revision,
                "node_id": key.node_id,
                "passage_hash": "sha256:"
                + hashlib.sha256(passage.encode("utf-8")).hexdigest(),
            }
            for key, passage in sorted(copied.items())
        ]
        self._fingerprint = _canonical_json_hash(
            {
                "schema": NODE_PASSAGE_SCHEMA_VERSION,
                "rows": registry_rows,
            }
        )

    @classmethod
    def from_sidecars(cls, sidecars: list[dict]) -> "NodePassageRegistry":
        if not isinstance(sidecars, list):
            raise TypeError("sidecars must be a list")
        passages = {}
        for sidecar_index, sidecar in enumerate(sidecars):
            try:
                validate_search_sidecar(sidecar)
            except (TypeError, ValueError, KeyError) as exc:
                raise RerankerInputError(
                    f"invalid search sidecar at index {sidecar_index}: {exc}"
                ) from exc
            doc_id = sidecar["doc_id"]
            revision = sidecar["document_revision"]
            document = sidecar["document"]
            for node in sidecar["nodes"]:
                key = NodePassageKey(
                    doc_id=doc_id,
                    document_revision=revision,
                    node_id=node["node_id"],
                )
                if key in passages:
                    raise RerankerInputError(f"duplicate passage identity: {key}")
                passages[key] = _project_node_passage(document, node)
        return cls(passages)

    def __len__(self) -> int:
        return len(self._passages)

    @property
    def schema_version(self) -> str:
        return NODE_PASSAGE_SCHEMA_VERSION

    def fingerprint(self) -> dict:
        return {
            "schema": NODE_PASSAGE_SCHEMA_VERSION,
            "row_count": len(self._passages),
            "fingerprint": self._fingerprint,
        }

    def passage_for(self, node_hit: Mapping[str, object]) -> str:
        key = NodePassageKey.from_hit(node_hit)
        try:
            return self._passages[key]
        except KeyError as exc:
            raise RerankerInputError(
                "no passage matches the exact doc_id, document_revision, and node_id"
            ) from exc

    def passages_for(self, node_hits: Sequence[Mapping[str, object]]) -> list[str]:
        if isinstance(node_hits, (str, bytes)) or not isinstance(node_hits, Sequence):
            raise TypeError("node_hits must be a sequence of mappings")
        return [self.passage_for(hit) for hit in node_hits]


def _validate_scores(scores: object, expected_count: int) -> list[float]:
    if isinstance(scores, (str, bytes)) or not isinstance(scores, Sequence):
        if not isinstance(scores, np.ndarray):
            raise RerankerOutputError("reranker scores must be a sequence")
    if len(scores) != expected_count:
        raise RerankerOutputError(
            f"reranker returned {len(scores)} scores for {expected_count} passages"
        )
    values = []
    for score in scores:
        if isinstance(score, bool) or not isinstance(score, Real):
            raise RerankerOutputError("reranker scores must be real numbers")
        value = float(score)
        if not math.isfinite(value):
            raise RerankerOutputError("reranker scores must be finite")
        values.append(value)
    return values


def _retrieval_rank(hit: Mapping[str, object], position: int) -> int:
    value = hit.get("retrieval_rank", hit.get("rank", position))
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise RerankerInputError("candidate rank must be a positive integer")
    return value


def rerank_node_hits(
    query: str,
    node_hits: Sequence[Mapping[str, object]],
    registry: NodePassageRegistry,
    reranker: Reranker,
) -> list[dict]:
    """Return the same identity pool in score order without mutating its inputs."""
    if not isinstance(query, str) or not query.strip():
        raise RerankerInputError("query must be a non-empty string")
    if isinstance(node_hits, (str, bytes)) or not isinstance(node_hits, Sequence):
        raise TypeError("node_hits must be a sequence of mappings")
    if not isinstance(registry, NodePassageRegistry):
        raise TypeError("registry must be a NodePassageRegistry")
    if not node_hits:
        return []

    candidates = []
    identities = set()
    for position, source in enumerate(node_hits, 1):
        identity = NodePassageKey.from_hit(source)
        if identity in identities:
            raise RerankerInputError(f"duplicate candidate identity: {identity}")
        identities.add(identity)
        hit = dict(source)
        hit["retrieval_rank"] = _retrieval_rank(source, position)
        candidates.append((identity, position, hit))

    passages = registry.passages_for([hit for _, _, hit in candidates])
    try:
        raw_scores = reranker.score(query.strip(), passages)
    except RerankerError:
        raise
    except Exception as exc:
        raise RerankerError(f"reranker inference failed: {exc}") from exc
    scores = _validate_scores(raw_scores, len(candidates))

    scored = [
        (identity, position, hit, score)
        for (identity, position, hit), score in zip(candidates, scores)
    ]
    scored.sort(
        key=lambda item: (
            -item[3],
            item[2]["retrieval_rank"],
            item[1],
            item[0].doc_id,
            item[0].node_id,
        )
    )
    results = []
    for rank, (_, _, source, score) in enumerate(scored, 1):
        item = dict(source)
        item["rank"] = rank
        item["reranker_score"] = score
        results.append(item)

    result_identities = {NodePassageKey.from_hit(item) for item in results}
    if len(results) != len(candidates) or result_identities != identities:
        raise AssertionError("reranking changed the candidate identity pool")
    return results


class Qwen3TransformersReranker:
    """Lazy local Qwen3 reranker using the official yes/no final-token score."""

    _DTYPE_ALIASES = {
        "auto": "auto",
        "float16": "float16",
        "fp16": "float16",
        "float32": "float32",
        "fp32": "float32",
        "bfloat16": "bfloat16",
        "bf16": "bfloat16",
    }

    def __init__(
        self,
        model: str = "Qwen/Qwen3-Reranker-0.6B",
        *,
        revision: str = "main",
        instruction: str = DEFAULT_RERANK_INSTRUCTION,
        max_length: int = 1024,
        batch_size: int = 4,
        device: str = "auto",
        dtype: str = "auto",
        passage_schema: str = NODE_PASSAGE_SCHEMA_VERSION,
    ):
        if not isinstance(model, str) or not model.strip():
            raise ValueError("model must be a non-empty string")
        if not isinstance(revision, str) or not revision.strip():
            raise ValueError("revision must be a non-empty string")
        if not isinstance(instruction, str) or not instruction.strip():
            raise ValueError("instruction must be a non-empty string")
        if (
            isinstance(max_length, bool)
            or not isinstance(max_length, int)
            or max_length <= 0
        ):
            raise ValueError("max_length must be a positive integer")
        if (
            isinstance(batch_size, bool)
            or not isinstance(batch_size, int)
            or batch_size <= 0
        ):
            raise ValueError("batch_size must be a positive integer")
        if not isinstance(device, str):
            raise ValueError("device must be a string")
        normalized_device = device.strip().casefold()
        if normalized_device not in {"auto", "cpu"} and not _CUDA_DEVICE_RE.fullmatch(
            normalized_device
        ):
            raise ValueError("device must be 'auto', 'cpu', 'cuda', or 'cuda:N'")
        if not isinstance(dtype, str):
            raise ValueError("dtype must be a string")
        normalized_dtype = self._DTYPE_ALIASES.get(dtype.strip().casefold())
        if normalized_dtype is None:
            raise ValueError(
                "dtype must be auto, float16/fp16, float32/fp32, or bfloat16/bf16"
            )
        if not isinstance(passage_schema, str) or not passage_schema.strip():
            raise ValueError("passage_schema must be a non-empty string")

        self.model = model.strip()
        self.revision = revision.strip()
        self.instruction = instruction.strip()
        self.max_length = max_length
        self.batch_size = batch_size
        self.device = normalized_device
        self.dtype = normalized_dtype
        self.passage_schema = passage_schema.strip()

        self._torch = None
        self._tokenizer = None
        self._model_instance = None
        self._prefix_tokens = None
        self._suffix_tokens = None
        self._yes_token_id = None
        self._no_token_id = None
        self._resolved_device = None
        self._resolved_dtype = None
        self._resolved_model_commit = None
        self._resolved_tokenizer_commit = None
        self._supports_logits_to_keep = False
        self._load_elapsed_ms = None
        self._score_calls = 0
        self._pairs_scored = 0
        self._total_latency_ms = 0.0
        self._last_latency_ms = None
        self._peak_gpu_memory_bytes = None
        self._load_lock = threading.RLock()
        self._score_lock = threading.RLock()

    @staticmethod
    def _load_runtime():
        try:
            import torch
        except ImportError as exc:
            raise RerankerUnavailableError(
                "PyTorch is required for the local Qwen3 reranker."
            ) from exc
        try:
            from transformers import AutoModelForCausalLM, AutoTokenizer
        except ImportError as exc:
            raise RerankerUnavailableError(
                "Transformers is required for the local Qwen3 reranker."
            ) from exc
        return torch, AutoTokenizer, AutoModelForCausalLM

    @staticmethod
    def _resolve_pretrained_source(model: str, revision: str) -> tuple[str, bool]:
        """Prefer an exact cached snapshot without requiring hub metadata."""

        try:
            from huggingface_hub import snapshot_download

            cached = snapshot_download(
                repo_id=model,
                revision=revision,
                local_files_only=True,
            )
        except Exception:
            return model, False
        return cached, True

    def _resolve_device(self, torch) -> str:
        if self.device == "auto":
            return "cuda" if bool(torch.cuda.is_available()) else "cpu"
        if self.device.startswith("cuda") and not bool(torch.cuda.is_available()):
            raise RerankerUnavailableError(
                f"Requested reranker device {self.device!r} is unavailable."
            )
        return self.device

    def _resolve_dtype(self, torch, device: str):
        name = self.dtype
        if name == "auto":
            name = "float16" if device.startswith("cuda") else "float32"
        value = getattr(torch, name, None)
        if value is None:
            raise RerankerUnavailableError(f"PyTorch does not support dtype {name!r}.")
        return name, value

    @staticmethod
    def _resolved_commit(value: object) -> str | None:
        if isinstance(value, str) and value.strip():
            return value.strip()
        return None

    @classmethod
    def _runtime_commits(cls, tokenizer, model) -> tuple[str | None, str | None]:
        config = getattr(model, "config", None)
        model_commit = cls._resolved_commit(getattr(config, "_commit_hash", None))
        tokenizer_commit = cls._resolved_commit(
            getattr(tokenizer, "_commit_hash", None)
        )
        init_kwargs = getattr(tokenizer, "init_kwargs", None)
        if tokenizer_commit is None and isinstance(init_kwargs, Mapping):
            tokenizer_commit = cls._resolved_commit(init_kwargs.get("_commit_hash"))
        return model_commit, tokenizer_commit

    @staticmethod
    def _accepts_logits_to_keep(model) -> bool:
        forward = getattr(model, "forward", None)
        if not callable(forward):
            return False
        try:
            parameters = inspect.signature(forward).parameters.values()
        except (TypeError, ValueError):
            return False
        return any(
            parameter.name == "logits_to_keep"
            or parameter.kind == inspect.Parameter.VAR_KEYWORD
            for parameter in parameters
        )

    def _ensure_loaded(self) -> bool:
        if self._model_instance is not None:
            return False
        with self._load_lock:
            if self._model_instance is not None:
                return False
            return self._load_model()

    def _load_model(self) -> bool:
        torch, tokenizer_cls, model_cls = self._load_runtime()
        resolved_device = self._resolve_device(torch)
        resolved_dtype_name, resolved_dtype = self._resolve_dtype(
            torch, resolved_device
        )
        pretrained_source, local_files_only = self._resolve_pretrained_source(
            self.model,
            self.revision,
        )
        source_options = (
            {"local_files_only": True}
            if local_files_only
            else {"revision": self.revision}
        )
        try:
            tokenizer = tokenizer_cls.from_pretrained(
                pretrained_source,
                padding_side="left",
                **source_options,
            )
            model = model_cls.from_pretrained(
                pretrained_source,
                dtype=resolved_dtype,
                **source_options,
            )
            model = model.to(resolved_device)
            model.eval()
        except RerankerError:
            raise
        except Exception as exc:
            raise RerankerUnavailableError(
                f"Could not load local reranker {self.model!r}: {exc}"
            ) from exc

        try:
            tokenizer.padding_side = "left"
            yes_token_id = tokenizer.convert_tokens_to_ids("yes")
            no_token_id = tokenizer.convert_tokens_to_ids("no")
            prefix_tokens = tokenizer.encode(_QWEN3_PREFIX, add_special_tokens=False)
            suffix_tokens = tokenizer.encode(_QWEN3_SUFFIX, add_special_tokens=False)
        except Exception as exc:
            raise RerankerUnavailableError(
                f"Could not initialize the Qwen3 reranker prompt: {exc}"
            ) from exc
        for name, token_id in (("yes", yes_token_id), ("no", no_token_id)):
            if (
                isinstance(token_id, bool)
                or not isinstance(token_id, int)
                or token_id < 0
            ):
                raise RerankerUnavailableError(
                    f"Tokenizer does not expose a valid {name!r} token ID."
                )
            if token_id == getattr(tokenizer, "unk_token_id", None):
                raise RerankerUnavailableError(
                    f"Tokenizer maps {name!r} to the unknown token."
                )
        if yes_token_id == no_token_id:
            raise RerankerUnavailableError("yes and no token IDs must be different")
        if self.max_length <= len(prefix_tokens) + len(suffix_tokens):
            raise RerankerUnavailableError(
                "max_length is too small for the Qwen3 reranker prompt template"
            )

        self._torch = torch
        self._tokenizer = tokenizer
        self._model_instance = model
        self._prefix_tokens = list(prefix_tokens)
        self._suffix_tokens = list(suffix_tokens)
        self._yes_token_id = yes_token_id
        self._no_token_id = no_token_id
        self._resolved_device = resolved_device
        self._resolved_dtype = resolved_dtype_name
        (
            self._resolved_model_commit,
            self._resolved_tokenizer_commit,
        ) = self._runtime_commits(tokenizer, model)
        self._supports_logits_to_keep = self._accepts_logits_to_keep(model)
        return True

    def ensure_ready(self) -> dict:
        """Load model resources once and report load time separately from scoring."""
        with self._score_lock:
            started = time.perf_counter()
            loaded = self._ensure_loaded()
            elapsed_ms = (time.perf_counter() - started) * 1000
            if loaded:
                self._load_elapsed_ms = elapsed_ms
                if self._resolved_device.startswith("cuda"):
                    try:
                        self._torch.cuda.reset_peak_memory_stats(self._resolved_device)
                    except (AttributeError, RuntimeError, TypeError, ValueError):
                        pass
            return {
                "action": "loaded" if loaded else "already_ready",
                "elapsed_ms": elapsed_ms,
                "model_fingerprint": self.model_fingerprint(),
                "resource_metrics": self.resource_metrics(),
            }

    def _format_pair(self, query: str, passage: str) -> str:
        return (
            f"<Instruct>: {self.instruction}\n<Query>: {query}\n<Document>: {passage}"
        )

    def _prepare_inputs(self, pairs: list[str]) -> dict:
        available_length = (
            self.max_length - len(self._prefix_tokens) - len(self._suffix_tokens)
        )
        try:
            encoded = self._tokenizer(
                pairs,
                padding=False,
                truncation="longest_first",
                return_attention_mask=False,
                max_length=available_length,
            )
            input_ids = encoded["input_ids"]
            if len(input_ids) != len(pairs):
                raise ValueError("tokenizer output count does not match input count")
            sequences = [
                self._prefix_tokens + list(tokens) + self._suffix_tokens
                for tokens in input_ids
            ]
            padded = self._tokenizer.pad(
                {"input_ids": sequences},
                padding=True,
                return_tensors="pt",
            )
        except Exception as exc:
            raise RerankerInputError(
                f"Could not tokenize reranker inputs: {exc}"
            ) from exc
        if not isinstance(padded, Mapping):
            raise RerankerInputError("tokenizer.pad() must return a mapping")
        return {
            key: value.to(self._resolved_device) if hasattr(value, "to") else value
            for key, value in padded.items()
        }

    @staticmethod
    def _as_numpy(value: object) -> np.ndarray:
        current = value
        for method in ("detach", "float", "cpu"):
            operation = getattr(current, method, None)
            if callable(operation):
                current = operation()
        return np.asarray(current, dtype=np.float64)

    def _score_batch(self, pairs: list[str]) -> list[float]:
        inputs = self._prepare_inputs(pairs)
        try:
            with self._torch.no_grad():
                model_inputs = dict(inputs)
                if self._supports_logits_to_keep:
                    model_inputs["logits_to_keep"] = 1
                output = self._model_instance(**model_inputs)
        except Exception as exc:
            raise RerankerError(f"Qwen3 reranker inference failed: {exc}") from exc
        logits = getattr(output, "logits", None)
        if logits is None:
            raise RerankerOutputError("Qwen3 reranker output does not contain logits")
        try:
            last_logits = self._as_numpy(logits[:, -1, :])
        except (TypeError, ValueError, IndexError) as exc:
            raise RerankerOutputError(
                "Qwen3 reranker logits have an invalid shape"
            ) from exc
        if last_logits.ndim != 2 or last_logits.shape[0] != len(pairs):
            raise RerankerOutputError(
                "Qwen3 reranker logits have an invalid batch shape"
            )
        if max(self._yes_token_id, self._no_token_id) >= last_logits.shape[1]:
            raise RerankerOutputError(
                "Qwen3 reranker token ID exceeds logits vocabulary"
            )
        yes_logits = last_logits[:, self._yes_token_id]
        no_logits = last_logits[:, self._no_token_id]
        if not np.isfinite(yes_logits).all() or not np.isfinite(no_logits).all():
            raise RerankerOutputError(
                "Qwen3 reranker returned non-finite yes/no logits"
            )
        maximum = np.maximum(yes_logits, no_logits)
        yes_exp = np.exp(yes_logits - maximum)
        no_exp = np.exp(no_logits - maximum)
        scores = yes_exp / (yes_exp + no_exp)
        return _validate_scores(scores, len(pairs))

    def _capture_resource_metrics(self) -> None:
        if not self._resolved_device or not self._resolved_device.startswith("cuda"):
            return
        try:
            current = int(self._torch.cuda.max_memory_allocated(self._resolved_device))
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return
        if self._peak_gpu_memory_bytes is None:
            self._peak_gpu_memory_bytes = current
        else:
            self._peak_gpu_memory_bytes = max(self._peak_gpu_memory_bytes, current)

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        if not isinstance(query, str) or not query.strip():
            raise RerankerInputError("query must be a non-empty string")
        if isinstance(passages, (str, bytes)) or not isinstance(passages, Sequence):
            raise TypeError("passages must be a sequence of strings")
        normalized = []
        for passage in passages:
            if not isinstance(passage, str) or not passage.strip():
                raise RerankerInputError("passages must contain non-empty strings")
            normalized.append(passage.strip())
        if not normalized:
            return []

        # A single model instance is intentionally serialized. Concurrent calls
        # would multiply activation memory and can exhaust a 6 GB GPU.
        with self._score_lock:
            self.ensure_ready()
            started = time.perf_counter()
            scores = []
            for offset in range(0, len(normalized), self.batch_size):
                pairs = [
                    self._format_pair(query.strip(), passage)
                    for passage in normalized[offset : offset + self.batch_size]
                ]
                scores.extend(self._score_batch(pairs))
            scores = _validate_scores(scores, len(normalized))
            elapsed_ms = (time.perf_counter() - started) * 1000
            self._score_calls += 1
            self._pairs_scored += len(normalized)
            self._last_latency_ms = elapsed_ms
            self._total_latency_ms += elapsed_ms
            self._capture_resource_metrics()
            return scores

    def close(self) -> dict:
        """Release model resources so other GPU-heavy stages can run safely."""
        with self._score_lock:
            with self._load_lock:
                released = self._model_instance is not None
                torch = self._torch
                resolved_device = self._resolved_device
                self._model_instance = None
                self._tokenizer = None
                self._torch = None
                self._prefix_tokens = None
                self._suffix_tokens = None
                self._yes_token_id = None
                self._no_token_id = None
                self._resolved_device = None
                self._resolved_dtype = None
                self._supports_logits_to_keep = False
        if released:
            gc.collect()
            if (
                torch is not None
                and isinstance(resolved_device, str)
                and resolved_device.startswith("cuda")
            ):
                try:
                    torch.cuda.empty_cache()
                except (AttributeError, RuntimeError, TypeError, ValueError):
                    pass
        return {"released": released}

    def model_fingerprint(self) -> dict:
        payload = {
            "schema_version": 1,
            "provider": "huggingface",
            "backend": "qwen3-transformers-yes-no",
            "model": self.model,
            "revision": self.revision,
            "instruction": self.instruction,
            "prompt_schema": QWEN3_PROMPT_SCHEMA_VERSION,
            "passage_schema": self.passage_schema,
            "max_length": self.max_length,
            "batch_size": self.batch_size,
            "device": self.device,
            "dtype": self.dtype,
            "resolved_model_commit": self._resolved_model_commit,
            "resolved_tokenizer_commit": self._resolved_tokenizer_commit,
            "score_normalization": "yes-no-softmax",
        }
        return {**payload, "fingerprint": _canonical_json_hash(payload)}

    def fingerprint(self) -> dict:
        return self.model_fingerprint()

    def resource_metrics(self) -> dict:
        return {
            "loaded": self._model_instance is not None,
            "requested_device": self.device,
            "runtime_device": self._resolved_device,
            "requested_dtype": self.dtype,
            "runtime_dtype": self._resolved_dtype,
            "resolved_model_commit": self._resolved_model_commit,
            "resolved_tokenizer_commit": self._resolved_tokenizer_commit,
            "logits_to_keep": 1 if self._supports_logits_to_keep else None,
            "load_elapsed_ms": self._load_elapsed_ms,
            "score_calls": self._score_calls,
            "pairs_scored": self._pairs_scored,
            "last_latency_ms": self._last_latency_ms,
            "total_latency_ms": self._total_latency_ms,
            "peak_gpu_memory_bytes": self._peak_gpu_memory_bytes,
        }


Qwen3Reranker = Qwen3TransformersReranker


def create_reranker(backend: str, model: str, **kwargs) -> Reranker:
    if not isinstance(backend, str) or not backend.strip():
        raise ValueError("backend must be a non-empty string")
    normalized = backend.strip().casefold().replace("_", "-")
    if normalized in {
        "huggingface",
        "hf",
        "transformers",
        "qwen3-transformers",
    }:
        return Qwen3TransformersReranker(model=model, **kwargs)
    raise ValueError(f"unsupported reranker backend: {backend}")


__all__ = [
    "DEFAULT_RERANK_INSTRUCTION",
    "NODE_PASSAGE_SCHEMA_VERSION",
    "NodePassageKey",
    "NodePassageRegistry",
    "Qwen3Reranker",
    "Qwen3TransformersReranker",
    "Reranker",
    "RerankerError",
    "RerankerInputError",
    "RerankerOutputError",
    "RerankerUnavailableError",
    "create_reranker",
    "rerank_node_hits",
]

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, Literal

import yaml


DEFAULT_RERANKER_MODEL = "Qwen/Qwen3-Reranker-0.6B"
DEFAULT_RERANKER_REVISION = "e61197ed45024b0ed8a2d74b80b4d909f1255473"
DEFAULT_RERANKER_INSTRUCTION = (
    "Given a user question, rank passages that provide direct evidence for "
    "answering it or determining that it is unsupported or unanswerable. "
    "Prefer direct evidence over passages that are merely topically related."
)


def _load_yaml(path: str | os.PathLike[str]) -> dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as stream:
        loaded = yaml.safe_load(stream) or {}
    if not isinstance(loaded, dict):
        raise ValueError("configuration file must contain a YAML object")
    return loaded


def _require_string(values: dict[str, Any], key: str) -> str:
    value = values[key]
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string")
    return value.strip()


def _require_positive_int(
    values: dict[str, Any], key: str, *, allow_zero: bool = False
) -> None:
    value = values[key]
    minimum = 0 if allow_zero else 1
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        qualifier = "a non-negative integer" if allow_zero else "a positive integer"
        raise ValueError(f"{key} must be {qualifier}")


def _require_number(
    values: dict[str, Any], key: str, *, minimum: float | None = None
) -> None:
    value = values[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} must be a number")
    if minimum is not None and value < minimum:
        raise ValueError(f"{key} must be at least {minimum}")


def _require_bool(values: dict[str, Any], key: str) -> None:
    if not isinstance(values[key], bool):
        raise ValueError(f"{key} must be a boolean")


def _parse_bool_env(value: str, env_name: str) -> bool:
    normalized = value.strip().casefold()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(
        f"{env_name} must be one of true/false, 1/0, yes/no, or on/off"
    )


def _validate_search_values(values: dict[str, Any]) -> None:
    supported_providers = {
        "embedding_provider": {
            "none",
            "ollama",
            "openai-compatible",
            "huggingface",
        },
        "reranker_provider": {"none", "huggingface"},
    }
    for provider_key, allowed in supported_providers.items():
        provider = _require_string(values, provider_key).casefold()
        if provider not in allowed:
            raise ValueError(f"{provider_key} must be one of {sorted(allowed)}")
        values[provider_key] = provider
        model_key = provider_key.removesuffix("_provider") + "_model"
        model = _require_string(values, model_key)
        values[model_key] = model
        if provider != "none" and not model:
            raise ValueError(
                f"{model_key} is required when {provider_key} is {provider}"
            )

    for key in (
        "embedding_endpoint",
        "embedding_credential_env",
        "embedding_query_instruction",
        "faiss_device",
        "reranker_revision",
        "reranker_instruction",
        "reranker_dtype",
    ):
        values[key] = _require_string(values, key)

    if values["reranker_provider"] != "none" and not values[
        "reranker_revision"
    ]:
        raise ValueError(
            "reranker_revision is required when reranker_provider is enabled"
        )

    for key in (
        "embedding_dimensions",
        "embedding_batch_size",
        "search_branch_descendant_limit",
        "reranker_max_length",
        "reranker_batch_size",
        "reranker_candidates",
        "search_fusion_rrf_k",
    ):
        _require_positive_int(values, key)
    _require_positive_int(values, "bm25_union_top_k", allow_zero=True)
    _require_bool(values, "bm25_fallback_enabled")
    for key in (
        "search_document_candidates",
        "search_branch_candidates",
        "search_direct_leaf_candidates",
        "search_semantic_leaf_candidates",
        "search_routed_leaf_candidates",
        "search_branch_max_depth",
    ):
        _require_positive_int(values, key, allow_zero=True)

    _require_number(values, "embedding_timeout", minimum=0)
    if values["embedding_timeout"] == 0:
        raise ValueError("embedding_timeout must be positive")
    _require_number(values, "search_depth_decay", minimum=0)
    if values["search_depth_decay"] > 1:
        raise ValueError("search_depth_decay must be at most 1")
    _require_number(values, "search_document_prior", minimum=0)

    faiss_device = values["faiss_device"].casefold()
    if faiss_device not in {"cpu", "gpu", "auto"}:
        raise ValueError("faiss_device must be one of ['auto', 'cpu', 'gpu']")
    values["faiss_device"] = faiss_device
    if values["embedding_provider"] == "ollama" and not values[
        "embedding_query_instruction"
    ]:
        raise ValueError(
            "embedding_query_instruction is required when embedding_provider is ollama"
        )


@dataclass(frozen=True, slots=True)
class BackendSettings:
    model: str = ""
    toc_check_page_num: int = 20
    max_page_num_each_node: int = 10
    max_token_num_each_node: int = 20_000
    if_add_node_id: str = "yes"
    if_add_node_summary: str = "yes"
    if_add_doc_description: str = "no"
    if_add_node_text: str = "no"
    pdf_parser: str = "auto"
    mineru_backend: str = "pipeline"
    mineru_fallback_backend: str = "pipeline"
    fallback_parser: str = "native"
    mineru_hybrid_batch_ratio: int = 8
    mineru_tree_builder: Literal["flash", "legacy"] = "flash"
    return_page_content: bool = False
    bm25_method: str = "lucene"
    bm25_k1: float = 1.5
    bm25_b: float = 0.75
    search_title_weight: int = 3
    search_title_path_weight: int = 2
    search_default_weight: int = 1
    search_candidate_multiplier: int = 5
    search_candidate_min: int = 50
    search_rrf_k: int = 60
    search_snippet_max_chars: int = 1000
    search_snippet_max_fragments: int = 2
    embedding_provider: str = "ollama"
    embedding_model: str = "qwen3-embedding:0.6b"
    embedding_endpoint: str = ""
    embedding_credential_env: str = ""
    embedding_dimensions: int = 1024
    embedding_timeout: float = 30
    embedding_batch_size: int = 16
    embedding_query_instruction: str = (
        "Given a user question, retrieve relevant documents or sections that "
        "provide evidence for answering it."
    )
    faiss_device: str = "cpu"
    search_document_candidates: int = 20
    search_branch_candidates: int = 30
    search_direct_leaf_candidates: int = 40
    search_semantic_leaf_candidates: int = 40
    search_routed_leaf_candidates: int = 40
    search_branch_descendant_limit: int = 50
    search_branch_max_depth: int = 4
    search_depth_decay: float = 0.85
    search_document_prior: float = 0.0
    search_fusion_rrf_k: int = 60
    bm25_union_top_k: int = 0
    bm25_fallback_enabled: bool = True
    reranker_provider: str = "huggingface"
    reranker_model: str = DEFAULT_RERANKER_MODEL
    reranker_revision: str = DEFAULT_RERANKER_REVISION
    reranker_instruction: str = DEFAULT_RERANKER_INSTRUCTION
    reranker_max_length: int = 1024
    reranker_batch_size: int = 4
    reranker_dtype: str = "auto"
    reranker_candidates: int = 40
    reranker_required: bool = True
    allow_degraded: bool = False

    def __post_init__(self) -> None:
        values = self.to_dict()
        values["model"] = _require_string(values, "model")
        values["mineru_tree_builder"] = _require_string(values, "mineru_tree_builder").casefold()
        if values["mineru_tree_builder"] not in {"flash", "legacy"}:
            raise ValueError("mineru_tree_builder must be one of ['flash', 'legacy']")
        _require_bool(values, "reranker_required")
        _require_bool(values, "allow_degraded")
        _validate_search_values(values)
        if values["reranker_required"] and values["reranker_provider"] == "none":
            raise ValueError(
                "reranker_provider cannot be none when reranker_required is true"
            )
        if values["reranker_required"] and not values["reranker_instruction"]:
            raise ValueError(
                "reranker_instruction is required when reranker_required is true"
            )
        for field in fields(self):
            object.__setattr__(self, field.name, values[field.name])

    def to_dict(self) -> dict[str, Any]:
        return {field.name: getattr(self, field.name) for field in fields(self)}

    @classmethod
    def from_mapping(cls, values: Mapping[str, Any] | None = None) -> "BackendSettings":
        return load_settings(values)


_BACKEND_ENV_KEYS = {
    "model": ("PAGEINDEX_LLM_MODEL", "str"),
    "pdf_parser": ("PAGEINDEX_PDF_PARSER", "str"),
    "mineru_backend": ("PAGEINDEX_MINERU_BACKEND", "str"),
    "mineru_fallback_backend": ("PAGEINDEX_MINERU_FALLBACK_BACKEND", "str"),
    "fallback_parser": ("PAGEINDEX_FALLBACK_PARSER", "str"),
    "mineru_hybrid_batch_ratio": ("PAGEINDEX_MINERU_HYBRID_BATCH_RATIO", "int"),
    "mineru_tree_builder": ("PAGEINDEX_MINERU_TREE_BUILDER", "str"),
    "embedding_provider": ("PAGEINDEX_EMBEDDING_PROVIDER", "str"),
    "embedding_model": ("PAGEINDEX_EMBEDDING_MODEL", "str"),
    "embedding_endpoint": ("PAGEINDEX_EMBEDDING_ENDPOINT", "str"),
    "embedding_credential_env": ("PAGEINDEX_EMBEDDING_CREDENTIAL_ENV", "str"),
    "embedding_dimensions": ("PAGEINDEX_EMBEDDING_DIMENSIONS", "int"),
    "embedding_timeout": ("PAGEINDEX_EMBEDDING_TIMEOUT", "float"),
    "embedding_batch_size": ("PAGEINDEX_EMBEDDING_BATCH_SIZE", "int"),
    "embedding_query_instruction": (
        "PAGEINDEX_EMBEDDING_QUERY_INSTRUCTION",
        "str",
    ),
    "faiss_device": ("PAGEINDEX_FAISS_DEVICE", "str"),
    "bm25_union_top_k": ("PAGEINDEX_BM25_UNION_TOP_K", "int"),
    "bm25_fallback_enabled": ("PAGEINDEX_BM25_FALLBACK_ENABLED", "bool"),
    "reranker_provider": ("PAGEINDEX_RERANKER_PROVIDER", "str"),
    "reranker_model": ("PAGEINDEX_RERANKER_MODEL", "str"),
    "reranker_revision": ("PAGEINDEX_RERANKER_REVISION", "str"),
    "reranker_instruction": ("PAGEINDEX_RERANKER_INSTRUCTION", "str"),
    "reranker_max_length": ("PAGEINDEX_RERANKER_MAX_LENGTH", "int"),
    "reranker_batch_size": ("PAGEINDEX_RERANKER_BATCH_SIZE", "int"),
    "reranker_dtype": ("PAGEINDEX_RERANKER_DTYPE", "str"),
    "reranker_candidates": ("PAGEINDEX_RERANKER_CANDIDATES", "int"),
    "reranker_required": ("PAGEINDEX_RERANKER_REQUIRED", "bool"),
    "allow_degraded": ("PAGEINDEX_ALLOW_DEGRADED", "bool"),
}


def _coerce_user_options(user_opt: object) -> dict[str, Any]:
    if user_opt is None:
        return {}
    if isinstance(user_opt, BackendSettings):
        return user_opt.to_dict()
    if isinstance(user_opt, Mapping):
        return dict(user_opt)
    raise TypeError("user_opt must be a mapping, BackendSettings, or None")


def load_settings(
    user_opt: Mapping[str, Any] | BackendSettings | None = None,
    *,
    default_path: str | os.PathLike[str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> BackendSettings:
    defaults = BackendSettings().to_dict()
    config_path = (
        Path(__file__).with_name("config.yaml")
        if default_path is None
        else Path(default_path)
    )
    configured = _load_yaml(config_path)
    unknown = set(configured) - set(defaults)
    if unknown:
        raise ValueError(f"Unknown config keys: {unknown}")
    defaults.update(configured)

    user_values = _coerce_user_options(user_opt)
    unknown = set(user_values) - set(defaults)
    if unknown:
        raise ValueError(f"Unknown config keys: {unknown}")

    environment = os.environ if environ is None else environ
    for key, (env_name, value_type) in _BACKEND_ENV_KEYS.items():
        if key in user_values:
            continue
        raw_value = environment.get(env_name, "").strip()
        if not raw_value:
            continue
        if value_type == "int":
            try:
                defaults[key] = int(raw_value)
            except ValueError as exc:
                raise ValueError(f"{env_name} must be an integer") from exc
        elif value_type == "float":
            try:
                defaults[key] = float(raw_value)
            except ValueError as exc:
                raise ValueError(f"{env_name} must be a number") from exc
        elif value_type == "bool":
            defaults[key] = _parse_bool_env(raw_value, env_name)
        else:
            defaults[key] = raw_value

    defaults.update(user_values)
    endpoint = str(defaults["embedding_endpoint"]).strip()
    if str(defaults["embedding_provider"]).strip().casefold() == "ollama" and not endpoint:
        endpoint = (
            environment.get("PAGEINDEX_OLLAMA_BASE_URL", "").strip()
            or "http://127.0.0.1:11434"
        )
    defaults["embedding_endpoint"] = endpoint.rstrip("/")
    return BackendSettings(**defaults)


__all__ = [
    "BackendSettings",
    "DEFAULT_RERANKER_INSTRUCTION",
    "DEFAULT_RERANKER_MODEL",
    "DEFAULT_RERANKER_REVISION",
    "load_settings",
]

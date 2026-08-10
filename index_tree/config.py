from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, Literal

import yaml
from pageindex_environment import load_environment


DEFAULT_RERANKER_MODEL = "Qwen/Qwen3-Reranker-0.6B"
DEFAULT_RERANKER_REVISION = "e61197ed45024b0ed8a2d74b80b4d909f1255473"
DEFAULT_RERANKER_INSTRUCTION = (
    "Given a user question, rank passages that provide direct evidence for "
    "answering it or determining that it is unsupported or unanswerable. "
    "Prefer direct evidence over passages that are merely topically related."
)
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "backend.toml"


def _environment_anchor() -> Path:
    candidate = Path.cwd() / "config" / "backend.toml"
    if candidate.is_file() or (Path.cwd() / ".env.local").is_file():
        return candidate
    legacy = Path.cwd() / "pageindex.toml"
    if legacy.is_file() or legacy.with_name(".env").is_file():
        return legacy
    return DEFAULT_CONFIG_PATH


def _default_config_path() -> Path:
    candidate = Path.cwd() / "config" / "backend.toml"
    if candidate.is_file():
        return candidate
    legacy = Path.cwd() / "pageindex.toml"
    return legacy if legacy.is_file() else DEFAULT_CONFIG_PATH


def load_project_environment(
    *,
    config_path: str | os.PathLike[str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Load the selected project environment as one immutable-by-convention snapshot."""

    source = _environment_anchor() if config_path is None else Path(config_path)
    local_env = Path.cwd() / ".env.local"
    if config_path is None and local_env.is_file():
        source = local_env
    try:
        return load_environment(anchor=source, environ=environ)
    except ValueError as exc:
        raise ValueError(str(exc)) from exc


def _resolve_config_path(
    default_path: str | os.PathLike[str] | None,
    environment: Mapping[str, str],
) -> Path:
    if default_path is not None:
        return Path(default_path)
    configured = environment.get("PAGEINDEX_CONFIG_FILE", "").strip()
    if not configured:
        return _default_config_path()
    candidate = Path(configured)
    return candidate if candidate.is_absolute() else Path.cwd() / candidate


def _load_yaml(path: str | os.PathLike[str]) -> dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as stream:
        loaded = yaml.safe_load(stream) or {}
    if not isinstance(loaded, dict):
        raise ValueError("configuration file must contain a YAML object")
    return loaded


def _load_project_toml(path: Path) -> dict[str, Any]:
    try:
        loaded = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f"Could not load project config: {path}") from exc
    if not isinstance(loaded, dict):
        raise ValueError("project configuration must contain a TOML object")
    unknown = set(loaded) - {"config_version", "agent", "pageindex"}
    if unknown:
        raise ValueError(f"Unknown project config keys: {unknown}")
    if loaded.get("config_version", 1) != 1:
        raise ValueError("config_version must be 1")
    pageindex = loaded.get("pageindex", {})
    if not isinstance(pageindex, dict):
        raise ValueError("pageindex must be a TOML table")
    return pageindex


def _flatten_pageindex_config(values: Mapping[str, Any]) -> dict[str, Any]:
    allowed_sections = {"enrichment", "parser", "search"}
    unknown = set(values) - allowed_sections
    if unknown:
        raise ValueError(f"Unknown pageindex config sections: {unknown}")

    flattened: dict[str, Any] = {}
    section_prefixes = {
        "enrichment": {
            "model": "model",
            "provider": "llm_provider",
            "base_url": "llm_base_url",
            "wire_api": "llm_wire_api",
            "reasoning_effort": "llm_reasoning_effort",
            "thinking": "llm_thinking",
            "store": "llm_store",
            "timeout": "llm_timeout",
            "api_key_env": "llm_api_key_env",
            "toc_check_page_num": "toc_check_page_num",
            "max_page_num_each_node": "max_page_num_each_node",
            "max_token_num_each_node": "max_token_num_each_node",
        },
        "parser": {
            "pdf_parser": "pdf_parser",
            "mineru_backend": "mineru_backend",
            "mineru_fallback_backend": "mineru_fallback_backend",
            "fallback_parser": "fallback_parser",
            "mineru_hybrid_batch_ratio": "mineru_hybrid_batch_ratio",
            "mineru_tree_builder": "mineru_tree_builder",
        },
    }
    for section_name, key_map in section_prefixes.items():
        section = values.get(section_name, {})
        if not isinstance(section, Mapping):
            raise ValueError(f"pageindex.{section_name} must be a TOML table")
        unknown = set(section) - set(key_map)
        if unknown:
            raise ValueError(f"Unknown pageindex.{section_name} config keys: {unknown}")
        flattened.update({key_map[key]: value for key, value in section.items()})

    search = values.get("search", {})
    if not isinstance(search, Mapping):
        raise ValueError("pageindex.search must be a TOML table")
    search_maps = {
        "bm25": {
            "method": "bm25_method",
            "k1": "bm25_k1",
            "b": "bm25_b",
            "title_weight": "search_title_weight",
            "title_path_weight": "search_title_path_weight",
            "default_weight": "search_default_weight",
            "candidate_multiplier": "search_candidate_multiplier",
            "candidate_min": "search_candidate_min",
            "rrf_k": "search_rrf_k",
            "snippet_max_chars": "search_snippet_max_chars",
            "snippet_max_fragments": "search_snippet_max_fragments",
            "union_top_k": "bm25_union_top_k",
            "fallback_enabled": "bm25_fallback_enabled",
        },
        "embedding": {
            "provider": "embedding_provider",
            "model": "embedding_model",
            "endpoint": "embedding_endpoint",
            "credential_env": "embedding_credential_env",
            "dimensions": "embedding_dimensions",
            "timeout": "embedding_timeout",
            "batch_size": "embedding_batch_size",
            "query_instruction": "embedding_query_instruction",
            "faiss_device": "faiss_device",
        },
        "routing": {
            "document_candidates": "search_document_candidates",
            "branch_candidates": "search_branch_candidates",
            "direct_leaf_candidates": "search_direct_leaf_candidates",
            "semantic_leaf_candidates": "search_semantic_leaf_candidates",
            "routed_leaf_candidates": "search_routed_leaf_candidates",
            "branch_descendant_limit": "search_branch_descendant_limit",
            "branch_max_depth": "search_branch_max_depth",
            "depth_decay": "search_depth_decay",
            "document_prior": "search_document_prior",
            "fusion_rrf_k": "search_fusion_rrf_k",
        },
        "reranker": {
            "provider": "reranker_provider",
            "model": "reranker_model",
            "revision": "reranker_revision",
            "instruction": "reranker_instruction",
            "max_length": "reranker_max_length",
            "batch_size": "reranker_batch_size",
            "dtype": "reranker_dtype",
            "candidates": "reranker_candidates",
            "required": "reranker_required",
            "allow_degraded": "allow_degraded",
        },
    }
    unknown = set(search) - set(search_maps)
    if unknown:
        raise ValueError(f"Unknown pageindex.search config sections: {unknown}")
    for section_name, key_map in search_maps.items():
        section = search.get(section_name, {})
        if not isinstance(section, Mapping):
            raise ValueError(f"pageindex.search.{section_name} must be a TOML table")
        unknown = set(section) - set(key_map)
        if unknown:
            raise ValueError(
                f"Unknown pageindex.search.{section_name} config keys: {unknown}"
            )
        flattened.update({key_map[key]: value for key, value in section.items()})
    return flattened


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
    raise ValueError(f"{env_name} must be one of true/false, 1/0, yes/no, or on/off")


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

    if values["reranker_provider"] != "none" and not values["reranker_revision"]:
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
    if (
        values["embedding_provider"] == "ollama"
        and not values["embedding_query_instruction"]
    ):
        raise ValueError(
            "embedding_query_instruction is required when embedding_provider is ollama"
        )


@dataclass(frozen=True, slots=True)
class BackendSettings:
    model: str = ""
    llm_provider: str = "auto"
    llm_base_url: str = ""
    llm_wire_api: str = "responses"
    llm_reasoning_effort: str = ""
    llm_thinking: str = ""
    llm_store: bool = False
    llm_timeout: float = 300
    llm_api_key_env: str = "OPENAI_API_KEY"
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
    mineru_batch_root: str = ""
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
        for key in (
            "llm_base_url",
            "llm_provider",
            "llm_wire_api",
            "llm_reasoning_effort",
            "llm_thinking",
            "llm_api_key_env",
        ):
            values[key] = _require_string(values, key)
        values["llm_provider"] = values["llm_provider"].casefold()
        if values["llm_provider"] not in {
            "auto",
            "deepseek",
            "openai-compatible",
        }:
            raise ValueError(
                "llm_provider must be one of ['auto', 'deepseek', 'openai-compatible']"
            )
        if values["llm_wire_api"] not in {"chat_completions", "responses"}:
            raise ValueError(
                "llm_wire_api must be 'chat_completions' or 'responses'"
            )
        values["llm_thinking"] = values["llm_thinking"].casefold()
        if values["llm_thinking"] not in {"", "enabled", "disabled"}:
            raise ValueError("llm_thinking must be empty, 'enabled', or 'disabled'")
        _require_bool(values, "llm_store")
        _require_number(values, "llm_timeout", minimum=0)
        if values["llm_timeout"] == 0:
            raise ValueError("llm_timeout must be positive")
        values["mineru_tree_builder"] = _require_string(
            values, "mineru_tree_builder"
        ).casefold()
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
    "llm_provider": ("PAGEINDEX_LLM_PROVIDER", "str"),
    "llm_base_url": ("PAGEINDEX_LLM_BASE_URL", "str"),
    "llm_wire_api": ("PAGEINDEX_LLM_WIRE_API", "str"),
    "llm_reasoning_effort": ("PAGEINDEX_LLM_REASONING_EFFORT", "str"),
    "llm_thinking": ("PAGEINDEX_LLM_THINKING", "str"),
    "llm_store": ("PAGEINDEX_LLM_STORE", "bool"),
    "llm_timeout": ("PAGEINDEX_LLM_TIMEOUT", "float"),
    "llm_api_key_env": ("PAGEINDEX_LLM_API_KEY_ENV", "str"),
    "pdf_parser": ("PAGEINDEX_PDF_PARSER", "str"),
    "mineru_backend": ("PAGEINDEX_MINERU_BACKEND", "str"),
    "mineru_fallback_backend": ("PAGEINDEX_MINERU_FALLBACK_BACKEND", "str"),
    "fallback_parser": ("PAGEINDEX_FALLBACK_PARSER", "str"),
    "mineru_hybrid_batch_ratio": ("PAGEINDEX_MINERU_HYBRID_BATCH_RATIO", "int"),
    "mineru_tree_builder": ("PAGEINDEX_MINERU_TREE_BUILDER", "str"),
    "mineru_batch_root": ("PAGEINDEX_MINERU_BATCH_ROOT", "str"),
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
    initial_environment = load_project_environment(
        config_path=default_path,
        environ=environ,
    )
    config_path = _resolve_config_path(default_path, initial_environment)
    environment = initial_environment
    if config_path.suffix.casefold() in {".yaml", ".yml"}:
        configured = _load_yaml(config_path)
    else:
        configured = _flatten_pageindex_config(_load_project_toml(config_path))
    unknown = set(configured) - set(defaults)
    if unknown:
        raise ValueError(f"Unknown config keys: {unknown}")
    defaults.update(configured)

    user_values = _coerce_user_options(user_opt)
    unknown = set(user_values) - set(defaults)
    if unknown:
        raise ValueError(f"Unknown config keys: {unknown}")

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
    if not str(defaults["llm_base_url"]).strip():
        defaults["llm_base_url"] = (
            environment.get("OPENAI_API_BASE", "").strip()
            or environment.get("OPENAI_BASE_URL", "").strip()
        )
    defaults["llm_base_url"] = str(defaults["llm_base_url"]).rstrip("/")
    endpoint = str(defaults["embedding_endpoint"]).strip()
    if (
        str(defaults["embedding_provider"]).strip().casefold() == "ollama"
        and not endpoint
    ):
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
    "DEFAULT_CONFIG_PATH",
    "load_project_environment",
    "load_settings",
]

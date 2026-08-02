"""Strict local configuration for the HTTP-only ReAct Agent."""

from __future__ import annotations

import math
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values


class ConfigError(ValueError):
    """Raised when the local Agent configuration is invalid."""


@dataclass(frozen=True, slots=True)
class ModelSettings:
    model: str
    base_url: str
    wire_api: str
    reasoning_effort: str | None
    store: bool
    api_key: str
    tool_calling: bool
    vision: bool
    structured_output: str = "json_schema"
    thinking: str | None = None
    timeout_seconds: float = 300.0


@dataclass(frozen=True, slots=True)
class PageIndexSettings:
    base_url: str
    timeout_seconds: float


@dataclass(frozen=True, slots=True)
class RuntimeSettings:
    max_agent_actions: int
    max_no_progress_actions: int
    candidate_batch_size: int


@dataclass(frozen=True, slots=True)
class TraceSettings:
    console_detail: str
    save_json: bool
    output_dir: Path


@dataclass(frozen=True, slots=True)
class AgentConfig:
    model: ModelSettings
    pageindex: PageIndexSettings
    runtime: RuntimeSettings
    trace: TraceSettings


_MODEL_FIELDS = {
    "model",
    "base_url",
    "wire_api",
    "reasoning_effort",
    "store",
    "api_key_env",
    "capabilities",
    "structured_output",
    "thinking",
    "timeout_seconds",
}


def _table(value: object, field: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ConfigError(f"{field} must be a table")
    return value


def _reject_unknown(
    values: Mapping[str, object], allowed: set[str], field: str
) -> None:
    unknown = sorted(set(values) - allowed)
    if unknown:
        raise ConfigError(f"{field} contains unknown keys: {unknown}")


def _non_empty_string(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{field} must be a non-empty string")
    return value.strip()


def _optional_string(value: object, field: str) -> str | None:
    if value is None:
        return None
    return _non_empty_string(value, field)


def _boolean(value: object, field: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{field} must be a boolean")
    return value


def _positive_int(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ConfigError(f"{field} must be a positive integer")
    return value


def _positive_number(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{field} must be a positive number")
    result = float(value)
    if not math.isfinite(result) or result <= 0:
        raise ConfigError(f"{field} must be a positive number")
    return result


def _environment_bool(value: str, field: str) -> bool:
    normalized = value.strip().casefold()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"{field} must be a boolean")


def _load_environment(source: Path) -> Mapping[str, str]:
    """Load the adjacent dotenv file, with process variables taking precedence."""

    env_file = (
        source
        if source.name == ".env" or source.name.startswith(".env.")
        else source.with_name(".env")
    )
    file_values: dict[str, str] = {}
    if env_file.is_file():
        try:
            parsed = dotenv_values(env_file, interpolate=False)
        except (OSError, UnicodeError) as exc:
            raise ConfigError(f"Could not load Agent env file: {env_file}") from exc
        file_values = {
            key: value
            for key, value in parsed.items()
            if isinstance(key, str) and isinstance(value, str)
        }

    file_values.update(os.environ)
    return file_values


def _default_config_path() -> Path:
    environment = _load_environment(Path(".env.local"))
    configured = environment.get("PAGEINDEX_CONFIG_FILE", "").strip()
    if configured:
        return Path(configured)
    raise ConfigError(
        "The reference HTTP-only Agent requires PAGEINDEX_CONFIG_FILE; "
        "use pageindex_agent with config/agent.toml for the formal Agent."
    )


def _select_model_config(
    model: Mapping[str, object],
) -> Mapping[str, object]:
    """Resolve the active model profile while preserving flat configs."""

    _reject_unknown(
        model,
        _MODEL_FIELDS | {"active_profile", "profiles"},
        "model",
    )
    profiles_value = model.get("profiles")
    if profiles_value is None:
        if "active_profile" in model:
            raise ConfigError("model.active_profile requires model.profiles")
        _reject_unknown(model, _MODEL_FIELDS, "model")
        return model

    # A shared capabilities table is useful when profiles only differ in
    # endpoint/model identity.  Other flat model fields remain rejected: a
    # silently merged API key or endpoint makes profile selection ambiguous.
    shared_capabilities = model.get("capabilities")
    if set(model) - {"active_profile", "profiles", "capabilities"}:
        raise ConfigError("model.profiles cannot be combined with flat model settings")
    shared: Mapping[str, object] | None = None
    if shared_capabilities is not None:
        shared = _table(shared_capabilities, "model.capabilities")
        _reject_unknown(shared, {"tool_calling", "vision"}, "model.capabilities")
    profiles = _table(profiles_value, "model.profiles")
    if not profiles:
        raise ConfigError("model.profiles must contain at least one profile")
    active_name = _non_empty_string(model.get("active_profile"), "model.active_profile")
    for name, value in profiles.items():
        if not isinstance(name, str) or not name.strip():
            raise ConfigError("model.profiles names must be non-empty strings")
        profile = _table(value, f"model.profiles.{name}")
        _reject_unknown(profile, _MODEL_FIELDS, f"model.profiles.{name}")
    if active_name not in profiles:
        raise ConfigError(f"Unknown active model profile: {active_name}")
    selected = dict(_table(profiles[active_name], f"model.profiles.{active_name}"))
    if shared is not None:
        profile_capabilities = selected.get("capabilities")
        if profile_capabilities is None:
            selected["capabilities"] = dict(shared)
        else:
            profile_caps = _table(
                profile_capabilities,
                f"model.profiles.{active_name}.capabilities",
            )
            merged = dict(shared)
            merged.update(profile_caps)
            selected["capabilities"] = merged
    return selected


def load_agent_config(
    path: str | Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> AgentConfig:
    source = _default_config_path() if path is None else Path(path)
    try:
        raw = tomllib.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"Could not load Agent config: {source}") from exc

    env = _load_environment(source) if environ is None else dict(environ)
    if "agent" in raw:
        _reject_unknown(raw, {"config_version", "agent", "pageindex"}, "config")
        if raw.get("config_version", 1) != 1:
            raise ConfigError("config_version must be 1")
        agent = _table(raw.get("agent"), "agent")
        _reject_unknown(agent, {"model", "pageindex", "runtime", "trace"}, "agent")
    else:
        _reject_unknown(raw, {"model", "pageindex", "runtime", "trace"}, "config")
        agent = raw

    model_table = dict(_table(agent.get("model"), "agent.model"))
    active_profile = env.get("PAGEINDEX_AGENT_PROFILE", "").strip()
    if active_profile:
        model_table["active_profile"] = active_profile
    model = dict(_select_model_config(model_table))
    string_overrides = {
        "PAGEINDEX_AGENT_MODEL": "model",
        "PAGEINDEX_AGENT_MODEL_BASE_URL": "base_url",
        "PAGEINDEX_AGENT_WIRE_API": "wire_api",
        "PAGEINDEX_AGENT_REASONING_EFFORT": "reasoning_effort",
        "PAGEINDEX_AGENT_API_KEY_ENV": "api_key_env",
        "PAGEINDEX_AGENT_STRUCTURED_OUTPUT": "structured_output",
        "PAGEINDEX_AGENT_THINKING": "thinking",
    }
    for env_name, field in string_overrides.items():
        value = env.get(env_name, "").strip()
        if value:
            model[field] = value
    store_override = env.get("PAGEINDEX_AGENT_STORE", "").strip()
    if store_override:
        model["store"] = _environment_bool(store_override, "PAGEINDEX_AGENT_STORE")

    capabilities = _table(model.get("capabilities", {}), "model.capabilities")
    _reject_unknown(
        capabilities,
        {"tool_calling", "vision"},
        "model.capabilities",
    )
    pageindex = dict(_table(agent.get("pageindex", {}), "agent.pageindex"))
    api_base_url = env.get("PAGEINDEX_API_BASE_URL", "").strip()
    if api_base_url:
        pageindex["base_url"] = api_base_url
    _reject_unknown(pageindex, {"base_url", "timeout_seconds"}, "pageindex")
    runtime = _table(agent.get("runtime", {}), "runtime")
    _reject_unknown(
        runtime,
        {
            "max_agent_actions",
            "max_no_progress_actions",
            "candidate_batch_size",
        },
        "runtime",
    )
    trace = _table(agent.get("trace", {}), "trace")
    _reject_unknown(
        trace,
        {"console_detail", "save_json", "output_dir"},
        "trace",
    )

    key_name = _non_empty_string(
        model.get("api_key_env", "OPENAI_API_KEY"), "model.api_key_env"
    )
    api_key_value = env.get(key_name, "")
    api_key = api_key_value.strip() if isinstance(api_key_value, str) else ""
    if not api_key:
        raise ConfigError(f"Missing API key environment variable: {key_name}")

    wire_api = _non_empty_string(
        model.get("wire_api", "chat_completions"), "model.wire_api"
    )
    if wire_api != "chat_completions":
        raise ConfigError("model.wire_api must be 'chat_completions'")
    structured_output = _non_empty_string(
        model.get("structured_output", "json_schema"),
        "model.structured_output",
    )
    if structured_output not in {"json_schema", "json_object"}:
        raise ConfigError(
            "model.structured_output must be 'json_schema' or 'json_object'"
        )
    thinking_value = model.get("thinking")
    if thinking_value in {None, ""}:
        thinking = None
    else:
        thinking = _non_empty_string(thinking_value, "model.thinking").casefold()
        if thinking not in {"enabled", "disabled"}:
            raise ConfigError("model.thinking must be 'enabled', 'disabled', or empty")
    detail = _non_empty_string(
        trace.get("console_detail", "summary"), "trace.console_detail"
    )
    if detail not in {"summary", "full"}:
        raise ConfigError("trace.console_detail must be 'summary' or 'full'")

    model_name = _non_empty_string(model.get("model"), "model.model")
    model_base_url = _non_empty_string(model.get("base_url"), "model.base_url").rstrip(
        "/"
    )
    pageindex_base_url = _non_empty_string(
        pageindex.get("base_url", "http://127.0.0.1:8000"),
        "pageindex.base_url",
    ).rstrip("/")
    if not model_base_url:
        raise ConfigError("model.base_url must not resolve to an empty URL")
    if not pageindex_base_url:
        raise ConfigError("pageindex.base_url must not resolve to an empty URL")

    output_value = _non_empty_string(
        trace.get("output_dir", ".local/agent-runs"), "trace.output_dir"
    )
    return AgentConfig(
        model=ModelSettings(
            model=model_name,
            base_url=model_base_url,
            wire_api=wire_api,
            reasoning_effort=_optional_string(
                model.get("reasoning_effort"), "model.reasoning_effort"
            ),
            store=_boolean(model.get("store", False), "model.store"),
            api_key=api_key,
            tool_calling=_boolean(
                capabilities.get("tool_calling", True),
                "model.capabilities.tool_calling",
            ),
            vision=_boolean(
                capabilities.get("vision", False), "model.capabilities.vision"
            ),
            structured_output=structured_output,
            thinking=thinking,
            timeout_seconds=_positive_number(
                model.get("timeout_seconds", 300), "model.timeout_seconds"
            ),
        ),
        pageindex=PageIndexSettings(
            base_url=pageindex_base_url,
            timeout_seconds=_positive_number(
                pageindex.get("timeout_seconds", 120),
                "pageindex.timeout_seconds",
            ),
        ),
        runtime=RuntimeSettings(
            max_agent_actions=_positive_int(
                runtime.get("max_agent_actions", 12),
                "runtime.max_agent_actions",
            ),
            max_no_progress_actions=_positive_int(
                runtime.get("max_no_progress_actions", 3),
                "runtime.max_no_progress_actions",
            ),
            candidate_batch_size=_positive_int(
                runtime.get("candidate_batch_size", 5),
                "runtime.candidate_batch_size",
            ),
        ),
        trace=TraceSettings(
            console_detail=detail,
            save_json=_boolean(trace.get("save_json", True), "trace.save_json"),
            output_dir=Path(output_value),
        ),
    )


__all__ = [
    "AgentConfig",
    "ConfigError",
    "ModelSettings",
    "PageIndexSettings",
    "RuntimeSettings",
    "TraceSettings",
    "load_agent_config",
]

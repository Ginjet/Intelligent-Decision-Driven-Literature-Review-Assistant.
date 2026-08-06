"""Independent, strict configuration for the local Agent."""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationError,
    model_validator,
)

from pageindex_environment import EnvironmentFileError, load_environment


class ConfigError(ValueError):
    """Raised when the Agent configuration is invalid."""


class StrictConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class PageIndexConfig(StrictConfig):
    base_url: str = "http://127.0.0.1:8000"
    timeout_seconds: float = Field(default=30, gt=0)


class StorageConfig(StrictConfig):
    sqlite_path: Path = Path(".local/runtime/agent/agent.db")


class RuntimeConfig(StrictConfig):
    max_recent_turns: int = Field(default=6, ge=0)
    max_recent_chars: int = Field(default=12000, ge=1)
    max_actions: int = Field(default=12, ge=1)
    max_no_progress_actions: int = Field(default=3, ge=1)
    max_visual_actions: int = Field(default=3, ge=0)
    max_tool_calls: int | None = Field(default=None, ge=1)
    max_vision_calls: int | None = Field(default=None, ge=0)
    max_batch_items: int = Field(default=3, ge=1, le=20)
    max_description_chars: int = Field(default=4000, ge=100)
    max_attachment_bytes: int = Field(default=8_000_000, ge=1024)
    max_attachments: int = Field(default=4, ge=1)
    max_observation_chars: int = Field(default=12000, ge=1000)
    allow_degraded_search: bool = False
    model_timeout_seconds: float = Field(default=120, gt=0)
    # Compatibility name: this is the number of retries after the first request.
    model_retry_attempts: int = Field(default=5, ge=0)
    model_retry_backoff_seconds: float = Field(default=1.0, ge=0)
    context_window_tokens: int = Field(default=1_000_000, ge=1)
    turn_input_soft_limit: int = Field(default=900_000, ge=1)
    turn_input_hard_limit: int = Field(default=1_000_000, ge=1)
    protocol_margin_tokens: int = Field(default=8_192, ge=1)
    finalization_margin_tokens: int = Field(default=32_768, ge=1)

    @model_validator(mode="after")
    def apply_explicit_budget_names(self) -> RuntimeConfig:
        if self.max_tool_calls is not None:
            self.max_actions = self.max_tool_calls
        if self.max_vision_calls is not None:
            self.max_visual_actions = self.max_vision_calls
        return self


class ModelProfile(StrictConfig):
    provider: Literal["openai", "deepseek", "openai-compatible"] = "openai"
    model: str
    base_url: str = "https://api.openai.com/v1"
    wire_api: Literal["responses", "chat_completions"] = "responses"
    reasoning_effort: str | None = Field(default=None, min_length=1)
    reasoning_mode: Literal["fast", "balanced", "deep"] = "fast"
    context_window_tokens: int = Field(default=1_000_000, ge=1)
    max_output_tokens: int = Field(default=8_192, ge=1)
    visual_output_tokens: int = Field(default=8_192, ge=1)
    finalization_output_tokens: int = Field(default=16_384, ge=1)
    protocol_repair_output_tokens: int = Field(default=4_096, ge=1)
    send_max_output_tokens: bool = True
    responses_replay_mode: Literal["provider_native", "tool_compatibility"] = "provider_native"
    cache_mode: Literal["provider_default", "openai_explicit", "disabled"] = "provider_default"
    prompt_version: str = "research-prompt.v4"
    tool_schema_version: str = "research-tools.v3"
    credential_env: str = "OPENAI_API_KEY"
    structured_output: bool = True
    tool_calling: bool = True
    vision: bool = False

    @model_validator(mode="after")
    def validate_capabilities(self) -> "ModelProfile":
        if self.provider == "deepseek":
            if self.vision:
                raise ValueError("DeepSeek profile cannot enable vision")
        if self.wire_api == "chat_completions" and self.provider != "openai-compatible":
            raise ValueError("the formal OpenAI and DeepSeek paths use Responses")
        if self.max_output_tokens > self.context_window_tokens:
            raise ValueError("max_output_tokens cannot exceed the context window")
        return self

    @property
    def profile_kind(self) -> Literal["official", "compatible"]:
        return "compatible" if self.provider == "openai-compatible" else "official"

    def effort_for(self, semantic_mode: Literal["fast", "balanced", "deep"] | None = None) -> str:
        mode = semantic_mode or self.reasoning_mode
        if self.provider == "openai":
            return {"fast": "low", "balanced": "medium", "deep": "high"}[mode]
        if self.provider == "deepseek":
            return {"fast": "low", "balanced": "high", "deep": "max"}[mode]
        return self.reasoning_effort or {"fast": "low", "balanced": "medium", "deep": "high"}[mode]


class AgentConfig(StrictConfig):
    pageindex: PageIndexConfig = Field(default_factory=PageIndexConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    runtime: RuntimeConfig = Field(default_factory=RuntimeConfig)
    active_profile: str = "gpt-responses"
    profiles: dict[str, ModelProfile]
    _environment_snapshot: dict[str, str] | None = PrivateAttr(default=None)

    @model_validator(mode="after")
    def validate_active_profile(self) -> AgentConfig:
        if self.active_profile not in self.profiles:
            raise ValueError(f"Unknown active model profile: {self.active_profile}")
        return self

    def profile(self, name: str | None = None) -> ModelProfile:
        selected = name or self.active_profile
        try:
            return self.profiles[selected]
        except KeyError as exc:
            raise ConfigError(f"Unknown active model profile: {selected}") from exc

    def api_key(
        self,
        profile: str | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> str:
        if environ is not None:
            env = dict(environ)
        elif self._environment_snapshot is not None:
            env = dict(self._environment_snapshot)
        else:
            env = _load_environment()
        key_name = self.profile(profile).credential_env
        value = env.get(key_name, "")
        if not value.strip():
            raise ConfigError(f"Missing API key environment variable: {key_name}")
        return value.strip()


def _load_environment(
    environ: Mapping[str, str] | None = None,
    *,
    anchor: str | Path = "config/agent.toml",
) -> dict[str, str]:
    return load_environment(anchor=anchor, environ=environ)


def load_agent_config(
    path: str | Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> AgentConfig:
    try:
        bootstrap_anchor = Path(path) if path is not None else Path("config/agent.toml")
        environment_anchor = (
            Path(".env.local")
            if path is None and Path(".env.local").is_file()
            else bootstrap_anchor
        )
        env = _load_environment(environ, anchor=environment_anchor)
        source = Path(path or env.get("PAGEINDEX_AGENT_CONFIG", "config/agent.toml"))
        if (
            path is None
            and environ is None
            and not env.get("PAGEINDEX_ENV_FILE", "").strip()
            and source.resolve(strict=False) != bootstrap_anchor.resolve(strict=False)
        ):
            adjacent = source.with_name(".env")
            if adjacent.is_file():
                env = _load_environment(anchor=source)

        raw = tomllib.loads(source.read_text(encoding="utf-8"))
        if not isinstance(raw, Mapping):
            raise ConfigError("Agent TOML must contain a table")
        allowed = {"pageindex", "storage", "runtime", "active_profile", "profiles"}
        unknown = sorted(set(raw) - allowed)
        if unknown:
            raise ConfigError(f"Unknown Agent config keys: {unknown}")
        data = dict(raw)
        pageindex = dict(data.get("pageindex", {}))
        api_base_url = env.get("PAGEINDEX_API_BASE_URL", "").strip()
        if api_base_url:
            pageindex["base_url"] = api_base_url
        data["pageindex"] = pageindex
        config = AgentConfig.model_validate(data)
        config.pageindex.base_url = config.pageindex.base_url.rstrip("/")
        config.storage.sqlite_path = Path(config.storage.sqlite_path)
        config._environment_snapshot = dict(env)
        return config
    except ConfigError:
        raise
    except EnvironmentFileError as exc:
        raise ConfigError(str(exc)) from exc
    except (OSError, UnicodeError, tomllib.TOMLDecodeError, ValidationError) as exc:
        raise ConfigError(f"Could not load Agent config: {source}") from exc


__all__ = [
    "AgentConfig",
    "ConfigError",
    "ModelProfile",
    "PageIndexConfig",
    "RuntimeConfig",
    "StorageConfig",
    "load_agent_config",
]

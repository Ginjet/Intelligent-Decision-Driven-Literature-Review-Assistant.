"""Provider-neutral contracts shared by Research and model adapters.

The research loop deliberately knows nothing about an SDK response object.  A
provider session projects its wire response into these small immutable values,
and receives only the new semantic tool outputs on the next step.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


ModelOperation = Literal["research", "visual_finding", "finalization", "protocol_repair"]
ProviderResponseStatus = Literal["completed", "incomplete", "failed"]


class ContractModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
    )


class ModelFailure(ContractModel):
    code: str = Field(min_length=1, max_length=120)
    message: str = Field(min_length=1, max_length=1000)
    retryable: bool = False
    provider_status: str | None = None
    request_id: str | None = None


class ModelUsage(ContractModel):
    """Nullable because providers legitimately omit individual counters."""

    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)
    reasoning_tokens: int | None = Field(default=None, ge=0)
    cache_read_tokens: int | None = Field(default=None, ge=0)
    cache_write_tokens: int | None = Field(default=None, ge=0)
    cache_miss_tokens: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def validate_total(self) -> "ModelUsage":
        if (
            self.input_tokens is not None
            and self.output_tokens is not None
            and self.total_tokens is not None
            and self.total_tokens < self.input_tokens + self.output_tokens
        ):
            raise ValueError("total_tokens cannot be less than input plus output tokens")
        return self

    @property
    def cache_hit_ratio(self) -> float | None:
        if self.input_tokens in (None, 0) or self.cache_read_tokens is None:
            return None
        return self.cache_read_tokens / self.input_tokens


class ModelContextBudget:
    """Provider-aware cumulative input boundary for one application turn."""

    def __init__(
        self,
        *,
        context_window_tokens: int,
        max_output_tokens: int,
        protocol_margin_tokens: int = 8_192,
        finalization_margin_tokens: int = 32_768,
        turn_input_soft_limit: int = 900_000,
        turn_input_hard_limit: int = 1_000_000,
        unknown_image_reserve_tokens: int = 8_000,
    ) -> None:
        values = (
            context_window_tokens,
            max_output_tokens,
            protocol_margin_tokens,
            finalization_margin_tokens,
            turn_input_soft_limit,
            turn_input_hard_limit,
            unknown_image_reserve_tokens,
        )
        if any(value <= 0 for value in values):
            raise ValueError("context budget values must be positive")
        if turn_input_soft_limit > turn_input_hard_limit:
            raise ValueError("soft input limit cannot exceed hard input limit")
        self.context_window_tokens = context_window_tokens
        self.max_output_tokens = max_output_tokens
        self.protocol_margin_tokens = protocol_margin_tokens
        self.finalization_margin_tokens = finalization_margin_tokens
        self.turn_input_soft_limit = turn_input_soft_limit
        self.turn_input_hard_limit = turn_input_hard_limit
        self.unknown_image_reserve_tokens = unknown_image_reserve_tokens
        self.input_tokens = 0
        self.output_tokens = 0

    @property
    def continue_research_limit(self) -> int:
        return self.context_window_tokens - self.max_output_tokens - self.protocol_margin_tokens - self.finalization_margin_tokens

    @property
    def hard_input_limit(self) -> int:
        return self.context_window_tokens - self.max_output_tokens - self.protocol_margin_tokens

    @property
    def must_finalize(self) -> bool:
        return self.input_tokens >= min(self.continue_research_limit, self.turn_input_soft_limit)

    @property
    def hard_exhausted(self) -> bool:
        return self.input_tokens >= min(self.hard_input_limit, self.turn_input_hard_limit)

    def hard_exhausted_with_images(self, image_count: int = 0) -> bool:
        if image_count < 0:
            raise ValueError("image_count cannot be negative")
        reserved = image_count * self.unknown_image_reserve_tokens
        return self.input_tokens + reserved >= min(self.hard_input_limit, self.turn_input_hard_limit)

    def record(self, usage: ModelUsage) -> None:
        if usage.input_tokens is not None:
            self.input_tokens += usage.input_tokens
        if usage.output_tokens is not None:
            self.output_tokens += usage.output_tokens

    def context(self) -> dict[str, int | bool]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "continue_research_limit": self.continue_research_limit,
            "hard_input_limit": self.hard_input_limit,
            "turn_input_soft_limit": self.turn_input_soft_limit,
            "turn_input_hard_limit": self.turn_input_hard_limit,
            "unknown_image_reserve_tokens": self.unknown_image_reserve_tokens,
            "must_finalize": self.must_finalize,
            "hard_exhausted": self.hard_exhausted,
        }


class ModelFunctionCall(ContractModel):
    call_id: str = Field(min_length=1, max_length=160)
    name: str = Field(min_length=1, max_length=120)
    arguments: dict[str, Any] = Field(default_factory=dict)


class ModelToolOutput(ContractModel):
    call_id: str = Field(min_length=1, max_length=160)
    name: str = Field(min_length=1, max_length=120)
    result: dict[str, Any]

    @model_validator(mode="after")
    def validate_result_contract(self) -> "ModelToolOutput":
        if not isinstance(self.result.get("status"), str):
            raise ValueError("tool outputs require a validated ToolResult status")
        return self


class ModelStepInput(ContractModel):
    operation: ModelOperation = "research"
    tool_outputs: tuple[ModelToolOutput, ...] = ()
    state_events: tuple[Mapping[str, Any], ...] = ()
    temporary_images: tuple[Mapping[str, str], ...] = ()
    must_finalize: bool = False

    @model_validator(mode="after")
    def validate_images(self) -> "ModelStepInput":
        call_ids = [item.call_id for item in self.tool_outputs]
        if len(call_ids) != len(set(call_ids)):
            raise ValueError("tool outputs cannot contain duplicate call IDs")
        for image in self.temporary_images:
            if not image.get("media_type") or not image.get("data_base64"):
                raise ValueError("temporary images require media_type and data_base64")
        return self


class ModelStep(ContractModel):
    status: ProviderResponseStatus
    function_calls: tuple[ModelFunctionCall, ...] = ()
    output_text: str | None = None
    incomplete_reason: str | None = None
    request_id: str | None = None
    usage: ModelUsage = Field(default_factory=ModelUsage)
    failure: ModelFailure | None = None
    replay_items: tuple[Mapping[str, Any], ...] = ()

    @model_validator(mode="after")
    def validate_status(self) -> "ModelStep":
        if self.status == "failed" and self.failure is None:
            raise ValueError("failed model steps require a failure")
        if self.status == "completed" and self.failure is not None:
            raise ValueError("completed model steps cannot contain a failure")
        if self.status == "incomplete" and not self.incomplete_reason:
            raise ValueError("incomplete model steps require a reason")
        return self


__all__ = [
    "ModelFailure",
    "ModelContextBudget",
    "ModelFunctionCall",
    "ModelOperation",
    "ModelStep",
    "ModelStepInput",
    "ModelToolOutput",
    "ModelUsage",
    "ProviderResponseStatus",
]

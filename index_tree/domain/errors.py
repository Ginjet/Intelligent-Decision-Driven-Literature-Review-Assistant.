"""Domain errors shared by services and transport adapters."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ._values import freeze_json_object, thaw_json


def _clean_string(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value.strip()


@dataclass(frozen=True, slots=True)
class PageIndexError(Exception):
    """A transport-independent failure with a stable public error code."""

    code: str
    message: str
    details: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        code = _clean_string(self.code, "code")
        message = _clean_string(self.message, "message")
        object.__setattr__(self, "code", code)
        object.__setattr__(self, "message", message)
        if self.details is not None:
            object.__setattr__(
                self,
                "details",
                freeze_json_object(self.details, "details"),
            )
        Exception.__init__(self, f"{code}: {message}")

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            result["details"] = thaw_json(self.details, "details")
        return result


__all__ = ["PageIndexError"]

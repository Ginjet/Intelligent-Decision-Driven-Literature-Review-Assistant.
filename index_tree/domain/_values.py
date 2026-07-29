"""Internal validation and immutable JSON-value helpers."""

from collections.abc import Mapping
import math
from types import MappingProxyType
from typing import Any, cast


def freeze_json(value: Any, field_name: str = "value") -> Any:
    """Return an immutable JSON value, rejecting non-JSON domain metadata."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{field_name} must contain finite JSON numbers")
        return value
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise ValueError(f"{field_name} object keys must be strings")
        return MappingProxyType(
            {
                key: freeze_json(item, f"{field_name}.{key}")
                for key, item in value.items()
            }
        )
    if isinstance(value, (list, tuple)):
        return tuple(
            freeze_json(item, f"{field_name}[{index}]")
            for index, item in enumerate(value)
        )
    raise ValueError(
        f"{field_name} must contain only JSON-compatible values; "
        f"got {type(value).__name__}"
    )


def freeze_json_object(
    value: Mapping[str, Any], field_name: str = "value"
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{field_name} must be an object")
    return cast(Mapping[str, Any], freeze_json(value, field_name))


def thaw_json(value: Any, field_name: str = "value") -> Any:
    """Return a detached JSON-serializable dict/list/scalar copy."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{field_name} must contain finite JSON numbers")
        return value
    if isinstance(value, Mapping):
        return {
            key: thaw_json(item, f"{field_name}.{key}")
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [
            thaw_json(item, f"{field_name}[{index}]")
            for index, item in enumerate(value)
        ]
    raise ValueError(
        f"{field_name} must contain only JSON-compatible values; "
        f"got {type(value).__name__}"
    )


__all__ = ["freeze_json", "freeze_json_object", "thaw_json"]

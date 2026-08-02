"""Shared environment selection and process-isolation primitives."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from io import TextIOBase
import os
from collections.abc import Iterator, Mapping
from pathlib import Path

from dotenv.parser import parse_stream


ENV_FILE_VARIABLE = "PAGEINDEX_ENV_FILE"


class EnvironmentFileError(ValueError):
    """Raised when an explicitly selected dotenv file cannot be loaded."""


_ACTIVE_ENVIRONMENT: ContextVar[dict[str, str] | None] = ContextVar(
    "pageindex_active_environment",
    default=None,
)


def _resolve_path(value: str | os.PathLike[str], *, cwd: Path | None = None) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = (cwd or Path.cwd()) / path
    return path.resolve(strict=False)


def _anchor_env_path(anchor: str | os.PathLike[str] | None) -> Path:
    if anchor is None:
        return Path.cwd() / ".env"
    path = _resolve_path(anchor)
    return (
        path
        if path.name == ".env" or path.name.startswith(".env.")
        else path.with_name(".env")
    )


def _parse_dotenv(stream: TextIOBase, path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for binding in parse_stream(stream):
        if binding.error:
            line = getattr(binding.original, "line", "?")
            raise EnvironmentFileError(
                f"Could not parse environment file {path} at line {line}."
            )
        if binding.key is not None and binding.value is not None:
            values[binding.key] = binding.value
    return values


def load_dotenv_file(path: str | os.PathLike[str]) -> dict[str, str]:
    """Read one dotenv file without consulting process environment."""

    resolved = _resolve_path(path)
    if not resolved.is_file():
        raise EnvironmentFileError(
            f"Selected environment file does not exist or is not a regular file: {resolved}"
        )
    try:
        with resolved.open("r", encoding="utf-8") as stream:
            return _parse_dotenv(stream, resolved)
    except EnvironmentFileError:
        raise
    except (OSError, UnicodeError) as exc:
        raise EnvironmentFileError(
            f"Could not read selected environment file: {resolved}"
        ) from exc


def load_environment(
    *,
    anchor: str | os.PathLike[str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Load one selected dotenv snapshot and overlay process variables.

    An explicit mapping is already a complete snapshot and never triggers a
    filesystem read. When no mapping is supplied, PAGEINDEX_ENV_FILE selects a
    required file; otherwise the dotenv file beside ``anchor`` is optional.
    """

    if environ is not None:
        return dict(environ)

    scoped = _ACTIVE_ENVIRONMENT.get()
    if scoped is not None:
        return dict(scoped)

    process = {key: value for key, value in os.environ.items()}
    selected = process.get(ENV_FILE_VARIABLE, "").strip()
    if selected:
        values = load_dotenv_file(selected)
    else:
        env_path = _anchor_env_path(anchor)
        values = load_dotenv_file(env_path) if env_path.is_file() else {}
    values.update(process)
    return values


@contextmanager
def environment_scope(environment: Mapping[str, str]) -> Iterator[None]:
    """Make one environment snapshot visible to nested backend operations."""

    token = _ACTIVE_ENVIRONMENT.set(dict(environment))
    try:
        yield
    finally:
        _ACTIVE_ENVIRONMENT.reset(token)


__all__ = [
    "ENV_FILE_VARIABLE",
    "EnvironmentFileError",
    "environment_scope",
    "load_dotenv_file",
    "load_environment",
]

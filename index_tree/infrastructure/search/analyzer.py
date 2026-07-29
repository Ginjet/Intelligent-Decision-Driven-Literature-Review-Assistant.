from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from typing import Mapping

ANALYZER_NAME = "mixed-cjk-v1"
_SHORT_TEXT_CACHE_MAX_CHARS = 512
_HAN_RANGE = "\\u3400-\\u4dbf\\u4e00-\\u9fff\\uf900-\\ufaff"
_SEGMENT_RE = re.compile(
    rf"(?P<han>[{_HAN_RANGE}]+)|"
    r"(?P<technical>[A-Za-z0-9]+(?:[-_./+][A-Za-z0-9]+)*%?)"
)
_HAN_RE = re.compile(rf"[{_HAN_RANGE}]")
_ASCII_SEGMENT_RE = re.compile(r"[A-Za-z0-9]+(?:[-_./+][A-Za-z0-9]+)*%?")
_COMPONENT_RE = re.compile(r"[^-_./+]+")
_TECHNICAL_SPLIT_CHARS = frozenset("-_./+")


@dataclass(frozen=True)
class SearchToken:
    value: str
    start: int
    end: int


def normalize_search_text(text: object) -> str:
    if text is None:
        return ""
    return unicodedata.normalize("NFKC", str(text)).casefold()


def _technical_tokens(value: str, start: int, end: int) -> list[SearchToken]:
    if not value.endswith("%") and not any(
        char in value for char in _TECHNICAL_SPLIT_CHARS
    ):
        return [SearchToken(value=value, start=start, end=end)]
    tokens = [SearchToken(value=value, start=start, end=end)]
    component_source = value[:-1] if value.endswith("%") else value
    components = [
        (match.group(0), start + match.start(), start + match.end())
        for match in _COMPONENT_RE.finditer(component_source)
    ]
    if value.endswith("%") and component_source:
        components.append((component_source, start, end - 1))
    seen = {value}
    for component, component_start, component_end in components:
        if component not in seen:
            tokens.append(SearchToken(component, component_start, component_end))
            seen.add(component)
    return tokens


@lru_cache(maxsize=65536)
def _technical_token_values(value: str) -> list[str]:
    if not value.endswith("%") and not any(
        char in value for char in _TECHNICAL_SPLIT_CHARS
    ):
        return [value]
    tokens = [value]
    component_source = value[:-1] if value.endswith("%") else value
    components = [match.group(0) for match in _COMPONENT_RE.finditer(component_source)]
    if value.endswith("%") and component_source:
        components.append(component_source)
    seen = {value}
    for component in components:
        if component not in seen:
            tokens.append(component)
            seen.add(component)
    return tokens


def analyze(text: object) -> list[SearchToken]:
    normalized = normalize_search_text(text)
    tokens: list[SearchToken] = []
    for match in _SEGMENT_RE.finditer(normalized):
        value = match.group(0)
        start, end = match.span()
        if match.lastgroup == "han":
            if len(value) == 1:
                tokens.append(SearchToken(value, start, end))
            else:
                for offset in range(len(value) - 1):
                    tokens.append(
                        SearchToken(
                            value=value[offset : offset + 2],
                            start=start + offset,
                            end=start + offset + 2,
                        )
                    )
        else:
            tokens.extend(_technical_tokens(value, start, end))
    return tokens


@lru_cache(maxsize=32768)
def _cached_short_token_values(normalized: str) -> tuple[str, ...]:
    return tuple(_token_values_from_normalized(normalized))


def _ascii_token_values_from_normalized(normalized: str) -> list[str]:
    result: list[str] = []
    for match in _ASCII_SEGMENT_RE.finditer(normalized):
        result.extend(_technical_token_values(match.group(0)))
    return result


def _token_values_from_normalized(normalized: str) -> list[str]:
    if _HAN_RE.search(normalized) is None:
        return _ascii_token_values_from_normalized(normalized)

    result: list[str] = []
    for match in _SEGMENT_RE.finditer(normalized):
        value = match.group(0)
        if match.lastgroup == "han":
            if len(value) == 1:
                result.append(value)
            else:
                result.extend(
                    value[offset : offset + 2] for offset in range(len(value) - 1)
                )
        else:
            result.extend(_technical_token_values(value))
    return result


def token_values(text: object) -> list[str]:
    normalized = normalize_search_text(text)
    if len(normalized) <= _SHORT_TEXT_CACHE_MAX_CHARS:
        return list(_cached_short_token_values(normalized))
    return _token_values_from_normalized(normalized)


def weighted_tokens(
    fields: Mapping[str, object], weights: Mapping[str, int]
) -> list[str]:
    result: list[str] = []
    analyzed: dict[object, list[str]] = {}
    for field_name, value in fields.items():
        if not value:
            continue
        cache_key = (
            value
            if isinstance(value, (str, int, float, bool, type(None)))
            else str(value)
        )
        if cache_key not in analyzed:
            analyzed[cache_key] = token_values(value)
        field_tokens = analyzed[cache_key]
        result.extend(field_tokens * int(weights.get(field_name, 1)))
    return result


def analyzer_fingerprint() -> str:
    payload = {
        "name": ANALYZER_NAME,
        "normalization": "NFKC+casefold",
        "cjk": "overlapping-bigram-isolated-unigram",
        "technical_components": "-_./+%",
        "stop_words": False,
        "stemming": False,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()

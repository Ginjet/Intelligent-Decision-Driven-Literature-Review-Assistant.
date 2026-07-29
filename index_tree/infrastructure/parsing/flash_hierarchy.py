"""Input-independent Flash heading hierarchy rules.

The implementation is extracted from these native Flash sources without
importing the legacy package at runtime:

* the Flash numbering model;
* the Flash outline style context;
* the Flash outline selection rules.

Flash's PDF ``Span``/``Line``/``Block`` inputs are represented by the small
``HeadingView`` projection below.  The decision order, document-wide numbering
and style context, and stack walk remain deterministic and input agnostic.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from enum import Enum
import math
import re
import unicodedata

import regex as regex_module


MAX_HIERARCHY_DEPTH = 8


class NumberingKind(str, Enum):
    """Normalized heading numbering families."""

    NONE = "none"
    DECIMAL = "decimal"
    ROMAN = "roman"
    ALPHA = "alpha"
    CHAPTER = "chapter"
    PART = "part"
    SECTION = "section"
    APPENDIX = "appendix"
    CJK = "cjk"
    SPECIAL = "special"


@dataclass(frozen=True, slots=True)
class NumberingSpec:
    kind: NumberingKind
    path: tuple[int, ...]
    raw_prefix: str
    explicit_depth: int
    ambiguous: bool = False


@dataclass(frozen=True, slots=True)
class HeadingView:
    """The fields Flash hierarchy assembly needs from a heading candidate."""

    source_id: str
    title: str
    page: int
    order: int
    numbering: NumberingSpec
    section_kind: str
    style_signature: tuple
    score: float
    size_proxy: float
    caps_heavy: bool
    centered: bool
    skewed: bool
    bold: bool
    prominent: bool
    level_hint: int | None
    diagnostic_labels: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ParentDecision:
    left_is_parent: bool
    peer: bool
    evidence: str
    correction_reason: str | None = None


# Copied from Flash model/char_stats.py.  Python and the two regex engines use
# subtly different whitespace sets, so the source grammar spells it out.
_UNICODE_WHITESPACE_CHARS = (
    "\t\n\x0b\x0c\r \xa0\u1680"
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000\ufeff"
)
_UNICODE_WHITESPACE_CLASS = (
    r"\t\n\x0b\x0c\r\x20\xa0\u1680\u2000-\u200a"
    r"\u2028\u2029\u202f\u205f\u3000\ufeff"
)


def _trim_unicode_ws(text: str) -> str:
    return text.strip(_UNICODE_WHITESPACE_CHARS)


# Verbatim Flash prefix grammar.  The outer parser adds dotted paths, chapter
# words, appendices, CJK forms, and special roots after NFKC normalization.
_NUMBERING_PREFIX_RE = regex_module.compile(
    r"^(?:"
    r"([IVX]+|[1-9１-９]\p{Number}?)(?:[.．｡。):]|-\P{Number}|-$|["
    + _UNICODE_WHITESPACE_CLASS
    + r"]|$)"
    r"|(?:([A-Ha-h])|([ivx]))[.．｡。)]"
    r")"
)

# Bracketed numeric labels such as "[1]" or "(1)".
_BRACKETED_NUM_RE = re.compile(r"^[\[\(] *([1-9][0-9]?) *[\)\]]")

# Flash ``to_number`` accepts this intentionally narrow JavaScript-like
# grammar after NFKC normalization.
_TO_NUMBER_DEC = re.compile(
    r"^[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$"
)
_TO_NUMBER_INF = re.compile(r"^[+-]?Infinity$")
_TO_NUMBER_HEX = re.compile(r"^0[xX][0-9a-fA-F]+$")
_TO_NUMBER_OCT = re.compile(r"^0[oO][0-7]+$")
_TO_NUMBER_BIN = re.compile(r"^0[bB][01]+$")


def to_number(text: str | None) -> float:
    """Port of Flash ``numbering.to_number`` without a ``Line`` dependency."""

    if text is None:
        return math.nan
    token = _trim_unicode_ws(unicodedata.normalize("NFKC", text))
    if token == "":
        return 0.0
    if _TO_NUMBER_INF.match(token):
        return -math.inf if token[0] == "-" else math.inf
    if _TO_NUMBER_HEX.match(token):
        return float(int(token[2:], 16))
    if _TO_NUMBER_OCT.match(token):
        return float(int(token[2:], 8))
    if _TO_NUMBER_BIN.match(token):
        return float(int(token[2:], 2))
    if _TO_NUMBER_DEC.match(token):
        return float(token)
    return math.nan


_SPECIAL_TITLES = frozenset(
    {
        "acknowledgement",
        "acknowledgements",
        "acknowledgment",
        "acknowledgments",
        "bibliography",
        "glossary",
        "index",
        "literature cited",
        "references",
        "works cited",
    }
)
_WORD_NUMBER_RE = re.compile(
    r"^(?P<label>chapter|part|section)\s+"
    r"(?P<token>[0-9]+(?:\.[0-9]+)*|[A-Za-z]+)(?=\s|[:.)]|$)",
    re.IGNORECASE,
)
_APPENDIX_RE = re.compile(
    r"^(?P<label>appendix)\s+"
    r"(?P<token>[0-9]+(?:\.[0-9]+)*|[A-Za-z]+)(?=\s|[:.)]|$)",
    re.IGNORECASE,
)
_DECIMAL_PREFIX_RE = re.compile(
    r"^(?P<prefix>[1-9][0-9]*(?:\.[0-9]+)*)(?:[.):]|(?=\s)|$)"
)
_PLAIN_ROMAN_RE = re.compile(r"^[IVXivx]+$")
_WORD_ROMAN_RE = re.compile(r"^[IVXLCDMivxlcdm]+$")
_ALPHA_PREFIX_RE = re.compile(r"^(?P<prefix>[A-Za-z]{1,8})[.):]")
_ROMAN_PREFIX_RE = re.compile(
    r"^(?P<prefix>[IVXivx]+)(?:[.):]|(?=\s)|$)"
)
_CJK_DIGITS = "〇零一二三四五六七八九十百千万两"
_CJK_SECTION_RE = re.compile(
    rf"^第(?P<number>[0-9]+|[{_CJK_DIGITS}]+)(?P<unit>[章篇部节])"
)
_CJK_PAREN_RE = re.compile(rf"^\((?P<number>[{_CJK_DIGITS}]+)\)")
_CJK_ENUM_RE = re.compile(rf"^(?P<number>[{_CJK_DIGITS}]+)[、.]" )


def _roman_value(token: str) -> int:
    values = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
    total = 0
    previous = 0
    for char in reversed(token.upper()):
        value = values[char]
        if value < previous:
            total -= value
        else:
            total += value
            previous = value
    return total


def _alpha_value(token: str) -> int:
    value = 0
    for char in token.upper():
        value = value * 26 + ord(char) - ord("A") + 1
    return value


def _cjk_value(token: str) -> int:
    digit_values = {
        "〇": 0,
        "零": 0,
        "一": 1,
        "二": 2,
        "两": 2,
        "三": 3,
        "四": 4,
        "五": 5,
        "六": 6,
        "七": 7,
        "八": 8,
        "九": 9,
    }
    unit_values = {"十": 10, "百": 100, "千": 1000, "万": 10000}
    total = 0
    section = 0
    number = 0
    for char in token:
        if char in digit_values:
            number = digit_values[char]
            continue
        unit = unit_values[char]
        if unit == 10000:
            section = (section + number) * unit
            total += section
            section = 0
            number = 0
            continue
        section += (number or 1) * unit
        number = 0
    return total + section + number


def _path_value(token: str, *, prefer_roman: bool = False) -> tuple[int, ...]:
    if re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", token):
        return tuple(int(part) for part in token.split("."))
    if prefer_roman and _WORD_ROMAN_RE.fullmatch(token):
        return (_roman_value(token),)
    return (_alpha_value(token),)


def _raw_prefix(original: str, normalized_prefix: str) -> str:
    stripped = original.lstrip(_UNICODE_WHITESPACE_CHARS)
    candidate = stripped[: len(normalized_prefix)]
    if unicodedata.normalize("NFKC", candidate).casefold() == normalized_prefix.casefold():
        return candidate
    return normalized_prefix


def _numbering_spec(
    original: str,
    normalized_prefix: str,
    kind: NumberingKind,
    path: tuple[int, ...],
    explicit_depth: int,
    *,
    ambiguous: bool = False,
) -> NumberingSpec:
    return NumberingSpec(
        kind=kind,
        path=path,
        raw_prefix=_raw_prefix(original, normalized_prefix),
        explicit_depth=explicit_depth,
        ambiguous=ambiguous,
    )


def parse_heading_numbering(text: str) -> NumberingSpec:
    """Port Flash ``_detect_numbering`` and add the approved outer grammar.

    The original prefix and bracket regexes, NFKC conversion, Roman values,
    and alphabetic values retain their Flash behavior.  Chapter/Part/Section,
    Appendix, CJK section words, dotted paths, and special roots are narrow
    input-independent extensions required by the MinerU design.
    """

    if not isinstance(text, str):
        raise TypeError("heading text must be a string")
    original = _trim_unicode_ws(text)
    normalized = _trim_unicode_ws(unicodedata.normalize("NFKC", original))
    if not normalized:
        return NumberingSpec(NumberingKind.NONE, (), "", 0)

    special_key = normalized.rstrip(" .:：").casefold()
    if special_key in _SPECIAL_TITLES:
        return _numbering_spec(
            original, normalized.rstrip(" .:："), NumberingKind.SPECIAL, (), 0
        )

    match = _APPENDIX_RE.match(normalized)
    if match:
        token = match.group("token")
        prefix = match.group(0).rstrip(" .:)")
        path = _path_value(token, prefer_roman=True)
        return _numbering_spec(
            original, prefix, NumberingKind.APPENDIX, path, len(path)
        )

    match = _WORD_NUMBER_RE.match(normalized)
    if match:
        token = match.group("token")
        prefix = match.group(0).rstrip(" .:)")
        kind = {
            "chapter": NumberingKind.CHAPTER,
            "part": NumberingKind.PART,
            "section": NumberingKind.SECTION,
        }[match.group("label").casefold()]
        path = _path_value(token, prefer_roman=True)
        return _numbering_spec(original, prefix, kind, path, len(path))

    match = _CJK_SECTION_RE.match(normalized)
    if match:
        token = match.group("number")
        value = int(token) if token.isascii() and token.isdigit() else _cjk_value(token)
        depth = 2 if match.group("unit") == "节" else 1
        return _numbering_spec(
            original, match.group(0), NumberingKind.CJK, (value,), depth
        )

    match = _CJK_PAREN_RE.match(normalized)
    if match:
        return _numbering_spec(
            original,
            match.group(0),
            NumberingKind.CJK,
            (_cjk_value(match.group("number")),),
            3,
        )

    match = _CJK_ENUM_RE.match(normalized)
    if match:
        return _numbering_spec(
            original,
            match.group("number"),
            NumberingKind.CJK,
            (_cjk_value(match.group("number")),),
            2,
        )

    match = _BRACKETED_NUM_RE.match(normalized)
    if match:
        return _numbering_spec(
            original,
            match.group(0),
            NumberingKind.DECIMAL,
            (int(match.group(1)),),
            1,
        )

    match = _DECIMAL_PREFIX_RE.match(normalized)
    if match:
        prefix = match.group("prefix")
        path = tuple(int(part) for part in prefix.split("."))
        return _numbering_spec(
            original, prefix, NumberingKind.DECIMAL, path, len(path)
        )

    # Flash checks Roman tokens before alphabetic tokens.  A single I/V/X is
    # marked ambiguous so the full-document pass can reinterpret it only when
    # a compatible alphabetic sequence establishes that role.
    match = _ROMAN_PREFIX_RE.match(normalized)
    if match and _PLAIN_ROMAN_RE.fullmatch(match.group("prefix")):
        prefix = match.group("prefix")
        return _numbering_spec(
            original,
            prefix,
            NumberingKind.ROMAN,
            (_roman_value(prefix),),
            1,
            ambiguous=len(prefix) == 1,
        )

    match = _ALPHA_PREFIX_RE.match(normalized)
    if match:
        prefix = match.group("prefix")
        return _numbering_spec(
            original,
            prefix,
            NumberingKind.ALPHA,
            (_alpha_value(prefix),),
            1,
        )

    # Retain the source regex as a final compatibility check for forms not
    # covered by the structural extensions above.
    source_match = _NUMBERING_PREFIX_RE.match(normalized)
    if source_match and source_match.group(2):
        prefix = source_match.group(2)
        return _numbering_spec(
            original,
            prefix,
            NumberingKind.ALPHA,
            (_alpha_value(prefix),),
            1,
        )

    return NumberingSpec(NumberingKind.NONE, (), "", 0)


class NumberingTrie:
    """Semantic port of Flash ``style_context.NumberingTrie``."""

    __slots__ = ("children", "terminal_count")

    def __init__(self) -> None:
        self.children: dict[int, NumberingTrie] = {}
        self.terminal_count = 0

    def insert(self, path: Iterable[int]) -> None:
        """Port of Flash ``insert_numbering`` with a path-only input."""

        values = tuple(path)
        if any(isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in values):
            raise ValueError("numbering paths must contain non-negative integers")
        node = self
        for value in values:
            node = node.children.setdefault(value, NumberingTrie())
        node.terminal_count += 1

    def count_siblings(self, path: Iterable[int]) -> int:
        """Port of Flash ``count_sibling_numberings``."""

        values = tuple(path)
        if not values:
            return 0
        node = self
        for value in values[:-1]:
            node = node.children.get(value)
            if node is None:
                return 0
        return sum(child.terminal_count > 0 for child in node.children.values())


def _style_signature_key(signature: tuple) -> tuple:
    try:
        hash(signature)
    except TypeError:
        return tuple(repr(value) for value in signature)
    return signature


def _heading_signature(heading: HeadingView) -> tuple:
    if heading.numbering.path:
        return (heading.numbering.kind, heading.numbering.path)
    return (NumberingKind.NONE, heading.title.casefold())


class StyleCluster:
    """Port of Flash ``style_context.StyleCluster`` over ``HeadingView``."""

    __slots__ = ("_headings", "_signatures", "first", "last")

    def __init__(self) -> None:
        self._headings: list[HeadingView] = []
        self._signatures: dict[tuple, HeadingView] = {}
        self.first: HeadingView | None = None
        self.last: HeadingView | None = None

    @staticmethod
    def _sort_key(heading: HeadingView) -> tuple[float, int]:
        return heading.score, heading.order

    def size(self) -> int:
        return len(self._headings)

    def contains(self, heading: HeadingView) -> bool:
        """Port Flash key-based ``StyleCluster.contains`` semantics."""

        key = self._sort_key(heading)
        return any(self._sort_key(item) == key for item in self._headings)

    def add(self, heading: HeadingView) -> None:
        """Port Flash set-like ``StyleCluster.add`` ordering semantics."""

        self._signatures[_heading_signature(heading)] = heading
        if not self.contains(heading):
            self._headings.append(heading)
            self._headings.sort(key=self._sort_key)
        if self.first is None or heading.order < self.first.order:
            self.first = heading
        if self.last is None or heading.order > self.last.order:
            self.last = heading

    def has_nearby_duplicate(self, heading: HeadingView) -> bool:
        """Port Flash nearby matching signature within 20 pages."""

        existing = self._signatures.get(_heading_signature(heading))
        return existing is not None and abs(heading.page - existing.page) < 20

    def has_style_neighbor(self, heading: HeadingView, tolerance: float = 1.0) -> bool:
        """Port Flash ``has_style_neighbor`` using projected style fields."""

        for item in self._headings:
            if abs(heading.score - item.score) >= tolerance:
                continue
            if heading.numbering.path and item.numbering.path:
                compatible = (
                    heading.numbering.kind is item.numbering.kind
                    and heading.numbering.explicit_depth
                    == item.numbering.explicit_depth
                )
            elif (
                bool(heading.numbering.path) != bool(item.numbering.path)
                and max(
                    heading.numbering.explicit_depth,
                    item.numbering.explicit_depth,
                ) > 1
            ):
                compatible = False
            elif heading.centered or item.centered:
                compatible = heading.centered == item.centered
            else:
                compatible = (
                    _style_signature_key(heading.style_signature)
                    == _style_signature_key(item.style_signature)
                    or abs(heading.size_proxy - item.size_proxy) < tolerance
                )
            if compatible:
                return True
        return False


class OutlineState:
    """Port Flash ``OutlineState`` as one document-wide heading scan."""

    __slots__ = (
        "headings",
        "numbering_trie",
        "style_clusters",
        "special_boundaries",
        "ambiguous_source_ids",
    )

    def __init__(self, headings: Sequence[HeadingView]) -> None:
        self.headings = tuple(headings)
        self.numbering_trie = NumberingTrie()
        self.style_clusters: dict[tuple, StyleCluster] = {}
        self.special_boundaries: tuple[int, ...] = tuple(
            heading.order
            for heading in self.headings
            if heading.numbering.kind is NumberingKind.SPECIAL
        )
        self.ambiguous_source_ids = frozenset(
            heading.source_id
            for heading in self.headings
            if heading.numbering.ambiguous
        )
        for heading in self.headings:
            if heading.numbering.path:
                self.numbering_trie.insert(heading.numbering.path)
            signature = _style_signature_key(heading.style_signature)
            self.style_clusters.setdefault(signature, StyleCluster()).add(heading)

    def shared_style_clique(
        self, left: HeadingView, right: HeadingView
    ) -> StyleCluster | None:
        left_signature = _style_signature_key(left.style_signature)
        if left_signature != _style_signature_key(right.style_signature):
            return None
        cluster = self.style_clusters.get(left_signature)
        if cluster is None or not cluster.contains(left) or not cluster.contains(right):
            return None
        return cluster


def resolve_numbering_context(headings: Sequence[HeadingView]) -> list[HeadingView]:
    """Resolve Flash numbering kinds using a full-document sequence scan.

    A single Roman-looking token remains Roman unless an immediately preceding
    same-style alphabetic run establishes its alphabetic value.  This is the
    document-level extension that resolves ASIL's ``A`` through ``I`` sequence.
    """

    resolved: list[HeadingView] = []
    alpha_run: tuple[int, int, int] | None = None
    previous_order: int | None = None
    for source in headings:
        heading = source
        spec = heading.numbering
        if spec.kind is NumberingKind.ROMAN and spec.ambiguous:
            alpha_value = _alpha_value(spec.raw_prefix)
            if (
                alpha_run is not None
                and alpha_run[0] + 1 == alpha_value
                and alpha_run[1] >= 2
                and previous_order is not None
                and alpha_run[2] == previous_order
            ):
                labels = tuple(dict.fromkeys((*heading.diagnostic_labels, "ambiguous_style")))
                heading = replace(
                    heading,
                    numbering=replace(
                        spec,
                        kind=NumberingKind.ALPHA,
                        path=(alpha_value,),
                        ambiguous=True,
                    ),
                    diagnostic_labels=labels,
                )
                spec = heading.numbering

        if spec.kind is NumberingKind.ALPHA and len(spec.path) == 1:
            value = spec.path[0]
            if (
                alpha_run is not None
                and alpha_run[0] + 1 == value
                and alpha_run[2] == previous_order
            ):
                alpha_run = (value, alpha_run[1] + 1, heading.order)
            else:
                alpha_run = (value, 1, heading.order)
        else:
            alpha_run = None

        resolved.append(heading)
        previous_order = heading.order
    return resolved


def _decision_left_parent(evidence: str) -> ParentDecision:
    return ParentDecision(True, False, evidence)


def _decision_right_parent(evidence: str) -> ParentDecision:
    return ParentDecision(False, False, evidence)


def _decision_peer(evidence: str) -> ParentDecision:
    return ParentDecision(False, True, evidence)


_DEPTH_KINDS = frozenset(
    {
        NumberingKind.DECIMAL,
        NumberingKind.SECTION,
        NumberingKind.APPENDIX,
        NumberingKind.CJK,
    }
)
_BOUNDARY_KINDS = frozenset(
    {NumberingKind.PART, NumberingKind.CHAPTER, NumberingKind.APPENDIX}
)


def compare_heading_depth(
    left: HeadingView,
    right: HeadingView,
    state: OutlineState | None = None,
) -> ParentDecision:
    """Port Flash ``style_context.compare_heading_depth`` decision order.

    ``left_is_parent`` corresponds to Flash's stack return value ``1``;
    ``peer`` corresponds to ``0``; otherwise the right heading is shallower.
    Projected style fields replace all direct font and block access.
    """

    left_spec = left.numbering
    right_spec = right.numbering

    # 1. Explicit structural numbering depth has absolute priority.
    if left_spec.kind is right_spec.kind and left_spec.kind in _DEPTH_KINDS:
        if left_spec.explicit_depth < right_spec.explicit_depth:
            return _decision_left_parent("numbering_depth")
        if left_spec.explicit_depth > right_spec.explicit_depth:
            return _decision_right_parent("numbering_depth")
        return _decision_peer("numbering_depth")

    # 2. Full-document numbering systems and coherent sequences.
    if left_spec.kind is right_spec.kind and left_spec.kind not in {
        NumberingKind.NONE,
        NumberingKind.SPECIAL,
    }:
        return _decision_peer("numbering_sequence")
    if left_spec.kind in {NumberingKind.ROMAN, NumberingKind.DECIMAL} and right_spec.kind is NumberingKind.ALPHA:
        return _decision_left_parent("numbering_system")
    if left_spec.kind is NumberingKind.ALPHA and right_spec.kind in {
        NumberingKind.ROMAN,
        NumberingKind.DECIMAL,
    }:
        return _decision_right_parent("numbering_system")

    # 3. Part/chapter/appendix/CJK/special structure boundaries.
    if left_spec.kind is NumberingKind.SPECIAL or right_spec.kind is NumberingKind.SPECIAL:
        return _decision_peer("special_root")
    if left_spec.kind is NumberingKind.PART:
        return _decision_peer("structural_kind") if right_spec.kind is NumberingKind.PART else _decision_left_parent("structural_kind")
    if right_spec.kind is NumberingKind.PART:
        return _decision_right_parent("structural_kind")
    if left_spec.kind in {NumberingKind.CHAPTER, NumberingKind.APPENDIX}:
        if right_spec.kind in {NumberingKind.CHAPTER, NumberingKind.APPENDIX}:
            return _decision_peer("structural_kind")
        return _decision_left_parent("structural_kind")
    if right_spec.kind in {NumberingKind.CHAPTER, NumberingKind.APPENDIX}:
        return _decision_right_parent("structural_kind")
    if left_spec.kind is NumberingKind.SECTION and right_spec.kind in {
        NumberingKind.ALPHA,
        NumberingKind.NONE,
    }:
        return _decision_left_parent("structural_kind")
    if right_spec.kind is NumberingKind.SECTION and left_spec.kind in {
        NumberingKind.ALPHA,
        NumberingKind.NONE,
    }:
        return _decision_right_parent("structural_kind")
    if left_spec.kind is NumberingKind.CJK and left_spec.explicit_depth == 1 and right_spec.kind is not NumberingKind.CJK:
        return _decision_left_parent("structural_kind")
    if right_spec.kind is NumberingKind.CJK and right_spec.explicit_depth == 1 and left_spec.kind is not NumberingKind.CJK:
        return _decision_right_parent("structural_kind")

    # 4. Flash gives a generic unnumbered heading precedence over a numbered
    # one; equal numbering families were already decided above.
    left_numbered = left_spec.kind not in {NumberingKind.NONE, NumberingKind.SPECIAL}
    right_numbered = right_spec.kind not in {NumberingKind.NONE, NumberingKind.SPECIAL}
    if left_numbered != right_numbered:
        return (
            _decision_right_parent("numbering_presence")
            if left_numbered
            else _decision_left_parent("numbering_presence")
        )

    # 5. Flash style comparison order: score gap, caps, centered, skew,
    # clique containment/tie, then bold.
    clique = state.shared_style_clique(left, right) if state is not None else None
    score_gap = abs(left.score - right.score)
    if score_gap > 1.9 or (score_gap > 0.9 and clique is None):
        return (
            _decision_left_parent("score_gap")
            if left.score > right.score
            else _decision_right_parent("score_gap")
        )
    size_gap = abs(left.size_proxy - right.size_proxy)
    if size_gap > 1.9 or (size_gap > 0.9 and clique is None):
        return (
            _decision_left_parent("size_gap")
            if left.size_proxy > right.size_proxy
            else _decision_right_parent("size_gap")
        )
    if left.caps_heavy != right.caps_heavy:
        return (
            _decision_left_parent("caps")
            if left.caps_heavy
            else _decision_right_parent("caps")
        )
    if left.centered != right.centered:
        return (
            _decision_left_parent("centered")
            if left.centered
            else _decision_right_parent("centered")
        )
    if left.skewed != right.skewed:
        return (
            _decision_right_parent("skewed")
            if left.skewed
            else _decision_left_parent("skewed")
        )
    if left.caps_heavy or clique is not None:
        return _decision_peer("style_clique")
    if left.bold != right.bold:
        return (
            _decision_left_parent("bold")
            if left.bold
            else _decision_right_parent("bold")
        )

    # 6. MinerU level is deliberately weak and cannot override prior evidence.
    if (
        left.level_hint is not None
        and right.level_hint is not None
        and left.level_hint != right.level_hint
    ):
        return (
            _decision_left_parent("level_hint")
            if left.level_hint < right.level_hint
            else _decision_right_parent("level_hint")
        )

    # 7. Missing evidence is a peer relationship, never invented depth.
    return _decision_peer("conservative_peer")


class HierarchyStack:
    """Port of Flash ``selection.HierarchyStack`` and parent stack walk."""

    __slots__ = ("state", "_open", "saw_appendix", "saw_prominent")

    def __init__(self, state: OutlineState) -> None:
        self.state = state
        self._open: list[HeadingView] = []
        self.saw_appendix = False
        self.saw_prominent = False

    def pop(self) -> HeadingView | None:
        return self._open.pop() if self._open else None

    def push(self, heading: HeadingView) -> None:
        self._open.append(heading)
        self.saw_appendix = self.saw_appendix or heading.numbering.kind is NumberingKind.APPENDIX
        self.saw_prominent = self.saw_prominent or heading.prominent

    def find_parent_heading(
        self, heading: HeadingView
    ) -> tuple[HeadingView | None, ParentDecision]:
        """Port Flash ``selection.find_parent_heading`` pop semantics."""

        last_decision = ParentDecision(False, False, "root")
        while self._open:
            current = self._open[-1]
            if (
                heading.prominent
                and heading.numbering.explicit_depth <= 1
                and current.numbering.kind
                not in {NumberingKind.CHAPTER, NumberingKind.PART}
            ):
                self.pop()
                last_decision = _decision_peer("prominent")
                continue
            if (
                current.prominent
                and heading.numbering.kind is NumberingKind.NONE
                and heading.section_kind == "normal"
            ):
                self.pop()
                last_decision = _decision_peer("prominent")
                continue

            decision = compare_heading_depth(current, heading, self.state)
            if decision.left_is_parent:
                if len(self._open) >= MAX_HIERARCHY_DEPTH:
                    parent = self._open[MAX_HIERARCHY_DEPTH - 2]
                    del self._open[MAX_HIERARCHY_DEPTH - 1 :]
                    return parent, replace(
                        decision, correction_reason="max_depth_8"
                    )
                return current, decision
            self.pop()
            last_decision = decision
        return None, last_decision


def _validate_heading_sequence(headings: Sequence[HeadingView]) -> None:
    seen: set[str] = set()
    previous_order: int | None = None
    for heading in headings:
        if not isinstance(heading, HeadingView):
            raise TypeError("headings must contain HeadingView values")
        if not heading.source_id:
            raise ValueError("heading source_id must be non-empty")
        if heading.source_id in seen:
            raise ValueError(f"duplicate heading source_id: {heading.source_id}")
        if previous_order is not None and heading.order <= previous_order:
            raise ValueError("heading order must be strictly increasing")
        seen.add(heading.source_id)
        previous_order = heading.order


def _parent_depth(source_id: str, parents: dict[str, str | None]) -> int:
    depth = 1
    seen = {source_id}
    parent = parents[source_id]
    while parent is not None:
        if parent in seen:
            raise ValueError("hierarchy contains a cycle")
        if parent not in parents:
            raise ValueError(f"unknown parent source_id: {parent}")
        seen.add(parent)
        depth += 1
        parent = parents[parent]
    return depth


def _validate_parent_mapping(
    headings: Sequence[HeadingView],
    parents: dict[str, str | None],
) -> None:
    """Validate Flash outline invariants without changing heading facts."""

    expected = [heading.source_id for heading in headings]
    if list(parents) != expected or len(parents) != len(expected):
        raise ValueError("every heading must occur exactly once")
    order_by_id = {heading.source_id: index for index, heading in enumerate(headings)}
    for source_id, parent_id in parents.items():
        if parent_id is not None and order_by_id.get(parent_id, len(headings)) >= order_by_id[source_id]:
            raise ValueError("a parent heading must precede its child")
        if _parent_depth(source_id, parents) > MAX_HIERARCHY_DEPTH:
            raise ValueError("hierarchy depth exceeds 8")

    children: dict[str | None, list[str]] = {None: []}
    for source_id, parent_id in parents.items():
        children.setdefault(parent_id, []).append(source_id)
        children.setdefault(source_id, [])

    dfs_order: list[str] = []

    def visit(source_id: str) -> None:
        dfs_order.append(source_id)
        for child_id in children[source_id]:
            visit(child_id)

    for root_id in children[None]:
        visit(root_id)
    if dfs_order != expected:
        raise ValueError("hierarchy must preserve heading DFS order")


def assemble_hierarchy(
    headings: Sequence[HeadingView],
) -> tuple[dict[str, str | None], dict[str, ParentDecision]]:
    """Assemble and validate a flat parent map using the Flash stack walk.

    Only ``parent_source_id`` values are produced or corrected.  Titles,
    heading order, pages, style projections, and source identities are never
    changed.  The decision mapping contains one primary evidence record for
    each heading and records a correction when the depth cap is applied.
    """

    source = list(headings)
    if not source:
        return {}, {}
    _validate_heading_sequence(source)
    state = OutlineState(source)
    stack = HierarchyStack(state)
    parents: dict[str, str | None] = {}
    decisions: dict[str, ParentDecision] = {}

    for heading in source:
        parent, decision = stack.find_parent_heading(heading)
        parents[heading.source_id] = parent.source_id if parent is not None else None
        decisions[heading.source_id] = decision
        stack.push(heading)

    _validate_parent_mapping(source, parents)
    return parents, decisions


__all__ = [
    "HeadingView",
    "HierarchyStack",
    "MAX_HIERARCHY_DEPTH",
    "NumberingKind",
    "NumberingSpec",
    "NumberingTrie",
    "OutlineState",
    "ParentDecision",
    "StyleCluster",
    "assemble_hierarchy",
    "compare_heading_depth",
    "parse_heading_numbering",
    "resolve_numbering_context",
    "to_number",
]

"""Validate reusable spelling hints learned from a user's correction."""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

Correction = tuple[str, str]
MAX_CORRECTIONS = 24
MAX_TERM_CHARS = 60


def normalized(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def contains_term(text: str, term: str) -> bool:
    term = normalized(term)
    first = r"(?<![a-z0-9])" if term[0].isascii() and term[0].isalnum() else ""
    last = r"(?![a-z0-9])" if term[-1].isascii() and term[-1].isalnum() else ""
    return re.search(first + re.escape(term) + last, normalized(text)) is not None


def correction_pairs(raw: Any) -> list[Correction]:
    if not isinstance(raw, list) or len(raw) > MAX_CORRECTIONS:
        raise ValueError("纠错词格式无效")
    pairs = []
    for pair in raw:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2 or not all(isinstance(term, str) for term in pair):
            raise ValueError("纠错词格式无效")
        old, new = (term.strip() for term in pair)
        if (
            any(not 2 <= len(term) <= MAX_TERM_CHARS or not all(char.isprintable() for char in term)
                or not any(char.isalpha() for char in term) for term in (old, new))
            or normalized(old) == normalized(new)
        ):
            continue
        pairs.append((old, new))
    return list(dict.fromkeys(pairs))


def unique_aliases(corrections: Iterable[Correction]) -> list[Correction]:
    names: dict[str, list[Correction]] = defaultdict(list)
    for old, new in corrections:
        names[normalized(old)].append((old, new))
    return [pairs[0] for pairs in names.values() if len({normalized(new) for _, new in pairs}) == 1]

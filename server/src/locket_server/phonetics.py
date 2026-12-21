"""Suggest Mandarin spellings from a bounded vocabulary without editing transcripts."""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from functools import lru_cache

from pypinyin import lazy_pinyin

HAN = re.compile(r"[\u3400-\u9fff]+")
INITIALS = (("zh", "z"), ("ch", "c"), ("sh", "s"), ("n", "l"), ("f", "h"))
FINALS = (("ang", "an"), ("eng", "en"), ("ing", "in"))
MAX_CANDIDATES_PER_SPAN = 3


@lru_cache(maxsize=4096)
def _sounds(text: str) -> tuple[str, ...]:
    return tuple(lazy_pinyin(text))


def _fuzzy_syllable(sound: str) -> str:
    for long, short in INITIALS:
        if sound.startswith(long):
            sound = short + sound[len(long):]
            break
    for long, short in FINALS:
        if sound.endswith(long):
            sound = sound[:-len(long)] + short
            break
    return sound


@lru_cache(maxsize=4096)
def _fuzzy_sounds(text: str) -> tuple[str, ...]:
    return tuple(_fuzzy_syllable(s) for s in _sounds(text))


def _near(sounds: tuple[str, ...]) -> Iterator[tuple[str, ...]]:
    for index, sound in enumerate(sounds):
        for long, short in INITIALS:
            if sound.startswith(long):
                yield sounds[:index] + (short + sound[len(long):],) + sounds[index + 1:]
            elif sound.startswith(short) and not sound.startswith(long):
                yield sounds[:index] + (long + sound[len(short):],) + sounds[index + 1:]
        for long, short in FINALS:
            if sound.endswith(long):
                yield sounds[:index] + (sound[:-len(long)] + short,) + sounds[index + 1:]
            elif sound.endswith(short):
                yield sounds[:index] + (sound[:-len(short)] + long,) + sounds[index + 1:]


def is_phonetically_close(a: str, b: str) -> bool:
    """Return True when two Chinese terms share exact or fuzzy Mandarin pronunciation."""
    sa, sb = (a or "").strip(), (b or "").strip()
    if not sa or not sb or sa == sb:
        return False
    if not (HAN.fullmatch(sa) and HAN.fullmatch(sb)) or len(sa) != len(sb):
        return False
    pa, pb = _sounds(sa), _sounds(sb)
    if len(pa) != len(sa) or len(pb) != len(sb):
        return False
    if pa == pb:
        return True
    if len(sa) >= 2 and _fuzzy_sounds(sa) == _fuzzy_sounds(sb):
        return True
    return len(sa) >= 3 and pb in set(_near(pa))


def suggestions(
    texts: list[str],
    terms: list[str],
    limit: int = 8,
    *,
    person_terms: Iterable[str] | None = None,
) -> list[tuple[str, str]]:
    exact: dict[tuple[str, ...], set[str]] = defaultdict(set)
    similar: dict[tuple[str, ...], set[str]] = defaultdict(set)
    person_fuzzy: dict[tuple[str, ...], set[str]] = defaultdict(set)
    known = {term for term in terms if 2 <= len(term) <= 12 and HAN.fullmatch(term)}
    known_people = {
        term for term in (person_terms or ()) if 2 <= len(term) <= 12 and HAN.fullmatch(term)
    }
    known.update(known_people)
    for term in known:
        sounds = _sounds(term)
        if len(sounds) != len(term):
            continue
        exact[sounds].add(term)
        if len(sounds) >= 3:
            for near in _near(sounds):
                similar[near].add(term)
        if term in known_people:
            person_fuzzy[_fuzzy_sounds(term)].add(term)
    lengths = sorted({len(term) for term in known}, reverse=True)
    found: dict[tuple[str, str], int] = {}
    span_counts: dict[str, int] = defaultdict(int)
    for text in texts:
        for match in HAN.finditer(text):
            run = match.group()
            pronounced = _sounds(run)
            if len(pronounced) != len(run):
                continue
            for length in lengths:
                for start in range(len(run) - length + 1):
                    written = run[start:start + length]
                    if written in known:
                        continue
                    sound = pronounced[start:start + length]
                    fuzzy = tuple(_fuzzy_syllable(s) for s in sound)
                    matches = exact.get(sound)
                    score = 0
                    if not matches:
                        matches = similar.get(sound)
                        score = 1
                    if not matches and length == 2:
                        # 2-char fuzzy Mandarin matching is restricted strictly to known people.
                        matches = person_fuzzy.get(fuzzy)
                        score = 2
                    if not matches:
                        continue
                    # Allow up to MAX_CANDIDATES_PER_SPAN homophones for disambiguation.
                    is_person_match = any(m in known_people for m in matches)
                    if len(matches) == 1 or (is_person_match and len(matches) <= MAX_CANDIDATES_PER_SPAN):
                        for candidate in sorted(matches):
                            pair = (written, candidate)
                            if pair in found:
                                found[pair] = min(found[pair], score)
                                continue
                            if span_counts[written] >= MAX_CANDIDATES_PER_SPAN:
                                continue
                            found[pair] = score
                            span_counts[written] += 1
    return sorted(found, key=lambda pair: (found[pair], -len(pair[0]), pair))[:limit]

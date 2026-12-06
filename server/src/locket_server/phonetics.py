"""Suggest Mandarin spellings from a bounded vocabulary without editing transcripts."""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterator
from functools import lru_cache

from pypinyin import lazy_pinyin

HAN = re.compile(r"[\u3400-\u9fff]+")
INITIALS = (("zh", "z"), ("ch", "c"), ("sh", "s"), ("n", "l"))
FINALS = (("ang", "an"), ("eng", "en"), ("ing", "in"))


@lru_cache(maxsize=4096)
def _sounds(text: str) -> tuple[str, ...]:
    return tuple(lazy_pinyin(text))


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


def suggestions(texts: list[str], terms: list[str], limit: int = 8) -> list[tuple[str, str]]:
    exact: dict[tuple[str, ...], set[str]] = defaultdict(set)
    similar: dict[tuple[str, ...], set[str]] = defaultdict(set)
    known = {term for term in terms if 2 <= len(term) <= 12 and HAN.fullmatch(term)}
    for term in known:
        sounds = _sounds(term)
        exact[sounds].add(term)
        if len(sounds) >= 3:
            for near in _near(sounds):
                similar[near].add(term)
    lengths = sorted({len(term) for term in known}, reverse=True)
    found: dict[tuple[str, str], int] = {}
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
                    matches = exact.get(sound)
                    score = 0 if matches else 1
                    matches = matches or similar.get(sound)
                    if matches and len(matches) == 1:
                        found[(written, next(iter(matches)))] = score
    return sorted(found, key=lambda pair: (found[pair], -len(pair[0]), pair))[:limit]

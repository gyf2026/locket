"""Assemble an authorized summary's recordings without creating a public file."""
from __future__ import annotations

import tempfile
import wave
from datetime import timedelta
from itertools import groupby
from sqlite3 import Row
from typing import BinaryIO

from .audio import SAMPLE_RATE, SAMPLE_WIDTH
from .store import Store
from .timeutil import from_iso, utcnow


class RecordingUnavailable(Exception):
    """At least one required source cannot be exported in full."""


def _ranges(rows: list[Row], frames: int) -> list[tuple[int, int]]:
    if all(row["selected"] for row in rows):
        return [(0, frames)]
    # A recording split between cards must not expose the other card's turns.
    origin = from_iso(rows[0]["audio_at"])
    ranges: list[tuple[int, int]] = []
    for row in rows:
        if not row["selected"]:
            continue
        start, end = (round((from_iso(row[key]) - origin).total_seconds() * SAMPLE_RATE)
                      for key in ("started_at", "ended_at"))
        start, end = max(0, start), min(frames, end)
        if end <= start:
            raise RecordingUnavailable
        if ranges and start <= ranges[-1][1]:
            ranges[-1] = (ranges[-1][0], max(end, ranges[-1][1]))
        else:
            ranges.append((start, end))
    return ranges


def assemble(store: Store, memory_id: str, hours: int) -> BinaryIO:
    """Validate and finish the WAV before sending headers. Caller closes the spool."""
    rows = store.summary_audio_rows(memory_id)
    if not rows:
        raise RecordingUnavailable
    base = store.audio_dir.resolve()
    cutoff = utcnow() - timedelta(hours=hours)
    output = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b")
    try:
        with wave.open(output, "wb") as dst:
            dst.setparams((1, SAMPLE_WIDTH, SAMPLE_RATE, 0, "NONE", ""))
            for _, group in groupby(rows, key=lambda r: r["audio_id"]):
                parts = list(group)
                first = parts[0]
                if not first["path"] or (not first["keep"] and from_iso(first["audio_at"]) < cutoff):
                    raise RecordingUnavailable
                path = (base / first["path"]).resolve()
                if not path.is_relative_to(base) or not path.is_file():
                    raise RecordingUnavailable
                with wave.open(str(path), "rb") as src:
                    frames = src.getnframes()
                    if src.getparams()[:3] != (1, SAMPLE_WIDTH, SAMPLE_RATE) or not frames:
                        raise RecordingUnavailable
                    for start, end in _ranges(parts, frames):
                        src.setpos(start)
                        remaining = end - start
                        while remaining:
                            count = min(remaining, 65536)
                            pcm = src.readframes(count)
                            if len(pcm) != count * SAMPLE_WIDTH:
                                raise RecordingUnavailable
                            dst.writeframesraw(pcm)
                            remaining -= count
        output.seek(0)
        return output
    except (wave.Error, OSError, EOFError, ValueError) as exc:
        output.close()
        raise RecordingUnavailable from exc
    except BaseException:
        output.close()
        raise

"""Project requirement identification helper."""
from __future__ import annotations


def is_requirement(row) -> bool:
    prefix, _, subject = row["topic_key"].partition(":")
    return row["type"] == "decision" and prefix == "requirement" and bool(subject)

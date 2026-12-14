"""Resolve the fact and recording versions of the same journal task."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import TYPE_CHECKING

from .overlap import normalize
from .permissions import has_scope
from .store import MEMORY_AT, commitment_key

if TYPE_CHECKING:
    from .service import MemoryService
    from .store import Principal

TASK_FIELDS = {"todo": "my_todos", "commitment": "their_commitments"}

# A voice fact and a task must have the same recording provenance. Older memories
# without segment links were imported with their source, occurrence time and body.
VOICE_EVIDENCE = """
SELECT f.id AS fact_id, f.type, f.statement, ev.snippet, mat.id AS material_id,
       mat.source_client, mat.occurred_at, mat.body
FROM ctx_facts f
JOIN ctx_evidence ev ON ev.fact_id = f.id AND ev.role = 'supports'
JOIN ctx_materials mat ON mat.id = ev.material_id AND mat.source_type = 'voice'
WHERE f.type IN ('todo', 'commitment') AND {fact_scope} AND (? OR mat.sensitivity = 'normal')
"""
REQUESTED_LINK = """(e.fact_id IN (SELECT value FROM requested_facts)
    OR m.id IN (SELECT value FROM requested_memories))"""
RECORDINGS = f"""
SELECT e.*, m.id AS memory_id, m.details
FROM evidence e
JOIN ctx_voice_segments v ON v.material_id = e.material_id
JOIN summary_segments ss ON ss.segment_id = v.segment_id
JOIN memories m ON m.id = ss.memory_id
WHERE m.details IS NOT NULL AND {REQUESTED_LINK}
UNION
SELECT e.*, m.id AS memory_id, m.details
FROM evidence e
JOIN sources src ON src.name = e.source_client
JOIN memories m ON m.source_id = src.id AND {MEMORY_AT} = e.occurred_at
    AND trim(m.text, char(9,10,13,32)) = e.body
WHERE m.kind IN ('summary', 'conversation') AND m.details IS NOT NULL AND {REQUESTED_LINK}
"""
FACT_ID = re.compile(r"fact:([0-9]{1,19})")
TASK_ID = re.compile(r"todo:m:([0-9]{1,19}):(?:my_todos|their_commitments):[a-f0-9]{16}")


def related_task_ids(service: MemoryService, principal: Principal, ids: Iterable[str]) -> set[str]:
    resolved = set(ids)
    if not has_scope(principal, "commitments:read"):
        return resolved

    frontier = resolved.copy()
    while frontier:
        matched = {key for pair in task_pairs(service, principal, frontier) for key in pair}
        frontier = matched - resolved
        resolved.update(frontier)
    return resolved


def task_pairs(service: MemoryService, principal: Principal, frontier: set[str]) -> set[tuple[str, str]]:
    visible = service.context.visibility(principal)
    fact_scope, params = visible.clause()
    fact_ids = [int(m[1]) for key in frontier if (m := FACT_ID.fullmatch(key))]
    memory_ids = [int(m[1]) for key in frontier if (m := TASK_ID.fullmatch(key))]
    if not fact_ids and not memory_ids:
        return set()
    # Filter on both IDs so the same lookup works when hiding or restoring
    # from either list. Expand through a fact if several recordings quote it.
    rows = service.store._query(
        "WITH requested_facts AS (SELECT value FROM json_each(?)),"
        " requested_memories AS (SELECT value FROM json_each(?)),"
        f" evidence AS ({VOICE_EVIDENCE.format(fact_scope=fact_scope)}),"
        f" recordings AS ({RECORDINGS})"
        " SELECT DISTINCT fact_id, type, statement, snippet, memory_id, details FROM recordings",
        [json.dumps(fact_ids), json.dumps(memory_ids), *params, visible.sensitive],
    )
    pairs = set()
    for row in rows:
        fact_id = f"fact:{row['fact_id']}"
        field = TASK_FIELDS[row["type"]]
        for text in _matched_tasks(row["details"], field, row["statement"], row["snippet"]):
            task_id = f"todo:m:{row['memory_id']}:{field}:{commitment_key(text)}"
            if fact_id in frontier or task_id in frontier:
                pairs.add((fact_id, task_id))
    return pairs


def _matched_tasks(details: str, field: str, statement: str, snippet: str) -> list[str]:
    try:
        data = json.loads(details)
    except ValueError:
        return []
    values = data.get(field) if isinstance(data, dict) else None
    if not isinstance(values, list):
        return []

    candidates = [(text, normalize(text)) for text in dict.fromkeys(v for v in values if isinstance(v, str))]
    references = {normalize(statement), normalize(snippet)} - {""}
    exact = [text for text, key in candidates if key in references]
    if exact:
        return exact
    # The organizer can wrap the same task in a sentence or quote a longer line.
    # Only accept containment when it points to one task from this recording.
    partial = [text for text, key in candidates if len(key) >= 6 and any(key in ref for ref in references)]
    return partial if len(partial) == 1 else []

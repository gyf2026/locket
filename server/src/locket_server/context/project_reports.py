"""Project associations backed by structured Agent reports."""

from __future__ import annotations

import json
import sqlite3

from .repo import norm


def project_name_key(name: str) -> str:
    key = norm(name)
    return key.removesuffix("项目") or key


def source_from_evidence(sources: list[dict], kind: str, snippet: object) -> dict | None:
    if not isinstance(snippet, str) or not snippet.strip():
        return None
    matches = [source for source in sources
               if source["type"] == kind and snippet.strip() in source["hint"]]
    return matches[0] if len(matches) == 1 else None


def repair_project_links(conn: sqlite3.Connection) -> None:
    """Restore explicit project links when saved evidence identifies a single reported item."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'ctx_materials'").fetchone():
        return
    rows = conn.execute(
        "SELECT f.id, f.type, f.updated_at, f.sensitivity, m.reported_items, ev.snippet"
        " FROM ctx_facts f JOIN ctx_evidence ev ON ev.fact_id = f.id"
        " JOIN ctx_materials m ON m.id = ev.material_id"
        " WHERE f.origin = 'organizer_inferred' AND f.category = 'work'"
        " AND f.state IN ('proposed', 'confirmed', 'disputed') AND m.source_type = 'agent'"
        " AND m.reported_items <> '[]' AND ev.role = 'supports' AND ev.snippet <> ''"
        " AND NOT EXISTS (SELECT 1 FROM ctx_evidence other"
        " WHERE other.fact_id = f.id AND other.material_id <> m.id)"
        " AND NOT EXISTS (SELECT 1 FROM ctx_fact_entities fe JOIN ctx_entities e ON e.id = fe.entity_id"
        " WHERE fe.fact_id = f.id AND e.kind = 'project')"
    ).fetchall()
    for fact_id, kind, updated_at, sensitivity, reported, snippet in rows:
        source = source_from_evidence(json.loads(reported), kind, snippet)
        if source is None:
            continue
        for ref in source["entities"]:
            if ref["kind"] != "project":
                continue
            name, entity_id = ref["name"], ref["id"]
            matches = conn.execute(
                "SELECT id FROM ctx_entities WHERE kind = 'project' AND status = 'active'"
                " AND (id = ? OR (? IS NULL AND (norm_name = ? OR EXISTS (SELECT 1 FROM ctx_aliases"
                " WHERE entity_id = ctx_entities.id AND confirmed = 1 AND norm_alias = ?))))",
                (entity_id, entity_id, norm(name), norm(name)),
            ).fetchall()
            if len(matches) > 1:
                continue
            if matches:
                entity_id = matches[0][0]
                # Do not expose the name of an entity only linked to sensitive facts.
                if sensitivity == "normal" and conn.execute(
                    "SELECT 1 FROM ctx_fact_entities fe JOIN ctx_facts f ON f.id = fe.fact_id"
                    " WHERE fe.entity_id = ? GROUP BY fe.entity_id"
                    " HAVING MIN(f.sensitivity = 'sensitive') = 1", (entity_id,),
                ).fetchone():
                    continue
            elif not entity_id and name:
                entity_id = conn.execute(
                    "INSERT INTO ctx_entities(kind, canonical_name, norm_name, created_at, updated_at)"
                    " VALUES ('project', ?, ?, ?, ?)", (name, norm(name), updated_at, updated_at),
                ).lastrowid
            else:
                continue
            conn.execute("INSERT OR IGNORE INTO ctx_fact_entities(fact_id, entity_id) VALUES (?, ?)",
                         (fact_id, entity_id))
            if name:
                wrong_links = conn.execute(
                    "SELECT e.id, e.canonical_name FROM ctx_fact_entities fe"
                    " JOIN ctx_entities e ON e.id = fe.entity_id"
                    " WHERE fe.fact_id = ? AND e.kind = 'other'", (fact_id,),
                ).fetchall()
                conn.executemany("DELETE FROM ctx_fact_entities WHERE fact_id = ? AND entity_id = ?", [
                    (fact_id, old_id) for old_id, old_name in wrong_links
                    if project_name_key(old_name) == project_name_key(name)
                ])

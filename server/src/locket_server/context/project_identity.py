"""Project identity shared by structured reports and the journal's work history."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime
from typing import TYPE_CHECKING

from ..work_store import normalize_repo_fingerprint
from ..timeutil import to_iso
from .repo import norm
from .review import merge_project_entities_tx

if TYPE_CHECKING:
    from ..store import Principal
    from .resolver import Visibility
    from .service import ContextService


def project_repository(value: object) -> str:
    if not isinstance(value, str):
        return ""
    try:
        fingerprint = normalize_repo_fingerprint(value)
    except ValueError:
        return ""
    return fingerprint if re.fullmatch(r"[a-z0-9.-]+(?::\d+)?(?:/[a-z0-9_.-]+){2,}", fingerprint) else ""


def project_entities(c: sqlite3.Connection) -> list[sqlite3.Row]:
    return c.execute("SELECT * FROM ctx_entities WHERE kind = 'project' AND status = 'active' ORDER BY id").fetchall()


def entity_keys(c: sqlite3.Connection, row: sqlite3.Row) -> tuple[set[str], set[str]]:
    aliases = c.execute("SELECT alias, norm_alias FROM ctx_aliases WHERE entity_id = ? AND confirmed = 1",
                        (row["id"],)).fetchall()
    keys = {row["norm_name"], *(alias["norm_alias"] for alias in aliases)}
    repos = {project_repository(json.loads(row["attrs"] or "{}").get("repo")),
             *(project_repository(alias["alias"]) for alias in aliases)}
    return keys - {""}, repos - {""}


def legacy_keys(row: sqlite3.Row) -> set[str]:
    return {norm(value) for value in (row["name"], row["display_name"], *json.loads(row["aliases_json"])) if value}


def legacy_projects(c: sqlite3.Connection) -> list[sqlite3.Row]:
    return c.execute(
        "SELECT w.*, j.entity_id FROM work_projects w JOIN ctx_journal_work_projects j ON j.work_id = w.id"
        " WHERE NOT EXISTS (SELECT 1 FROM project_merges m WHERE m.source_id = w.id AND m.undone_at IS NULL)"
        " ORDER BY w.id",
    ).fetchall()


def matching_work_project(rows: list[sqlite3.Row], names: set[str], repositories: set[str]) -> sqlite3.Row | None:
    same_repo = [row for row in rows if row["repo_fingerprint"] and row["repo_fingerprint"] in repositories]
    if same_repo:
        return same_repo[0] if len(same_repo) == 1 else None
    exact = [row for row in rows if names & legacy_keys(row)
             and (not repositories or not row["repo_fingerprint"] or row["repo_fingerprint"] in repositories)]
    return exact[0] if len(exact) == 1 else None


def attach_work_project(c: sqlite3.Connection, ctx: ContextService, entity_id: int,
                        work: sqlite3.Row, now: datetime) -> None:
    c.execute("INSERT OR IGNORE INTO ctx_work_project_links(work_id, entity_id) VALUES (?, ?)",
              (work["id"], entity_id))
    for name in (work["name"], work["display_name"], *json.loads(work["aliases_json"])):
        if name:
            add_project_name(c, ctx, entity_id, name, origin="work_project")
    if work["repo_fingerprint"]:
        ctx.repo.add_alias(c, entity_id, work["repo_fingerprint"], origin="project_repository", confirmed=True)


def add_project_name(c: sqlite3.Connection, ctx: ContextService, entity_id: int, name: str, *, origin: str) -> None:
    key = norm(name)
    if key and not c.execute(
        "SELECT 1 FROM ctx_entities e WHERE e.kind = 'project' AND e.status = 'active' AND e.id <> ?"
        " AND (e.norm_name = ? OR EXISTS (SELECT 1 FROM ctx_aliases a WHERE a.entity_id = e.id"
        " AND a.norm_alias = ? AND a.confirmed = 1)) LIMIT 1", (entity_id, key, key),
    ).fetchone():
        ctx.repo.add_alias(c, entity_id, name, origin=origin, confirmed=True)


def rename_project(c: sqlite3.Connection, ctx: ContextService, entity: sqlite3.Row, name: str, now: datetime) -> None:
    from ..service import InvalidInput

    key = norm(name)
    if not key:
        raise InvalidInput("项目名称无效。")
    eid = entity["id"]
    if key != entity["norm_name"]:
        if (any(key in entity_keys(c, row)[0] for row in project_entities(c) if row["id"] != eid)
                or any(key in legacy_keys(row) for row in legacy_projects(c) if row["entity_id"] != eid)):
            raise InvalidInput("该名称已关联到另一个项目。请选用其他名称，或确认合并这两个项目。")
        add_project_name(c, ctx, eid, entity["canonical_name"], origin="project_rename")
    c.execute("UPDATE ctx_entities SET canonical_name = ?, norm_name = ?, confirmed = 1, updated_at = ? WHERE id = ?",
              (name, key, to_iso(now), eid))
    c.execute("DELETE FROM ctx_vectors WHERE kind = 'entity' AND ref_id = ?", (eid,))


def bind_named_project(c: sqlite3.Connection, ctx: ContextService, name: str, repository: str,
                       attrs: dict, vis: Visibility, now: datetime) -> tuple[int | None, dict]:
    name_repository = project_repository(name)
    repository = repository or name_repository
    key = norm(name)
    legacy = matching_work_project(legacy_projects(c), {key}, {repository} if repository else set())
    entities = [(row, *entity_keys(c, row)) for row in project_entities(c)]
    by_repo = [row for row, _, repos in entities if repository and repository in repos]
    by_name = [row for row, names, repos in entities if key in names
               and (not repository or not repos or repository in repos)]
    repo_and_name = [row for row in by_repo if row in by_name]
    matches = repo_and_name or by_repo or by_name
    if not matches and legacy is not None and legacy["entity_id"] is not None:
        matches = [row for row, _, _ in entities if row["id"] == legacy["entity_id"]]
    if len(matches) > 1:
        candidates = [ctx.resolver.brief(row, vis) for row in matches
                      if ctx.resolver._has_visible_or_no_facts(row["id"], vis)]
        return None, {"error": "ambiguous_entity", "entity": name, "candidates": candidates}
    if matches:
        row = matches[0]
        eid, canonical = row["id"], row["canonical_name"]
        if not ctx.resolver._has_visible_or_no_facts(eid, vis):
            return None, {"error": "entity_not_found", "entity": name}
        match = "repository" if by_repo else "exact"
    else:
        canonical = (legacy["display_name"] or legacy["name"]) if legacy is not None else (name_repository or name)
        eid = ctx.repo.create_entity(c, kind="project", name=canonical, now=now, attrs=attrs)
        match = "new"
    if repository:
        ctx.repo.add_alias(c, eid, repository, origin="project_repository", confirmed=True)
    if by_repo and not name_repository and key != norm(canonical):
        add_project_name(c, ctx, eid, name, origin="project_repository")
    if legacy is not None and legacy["entity_id"] is None:
        attach_work_project(c, ctx, eid, legacy, now)
    return eid, {"id": eid, "name": canonical, "match": match}


def _merge_unambiguous(c: sqlite3.Connection, ctx: ContextService, actor: Principal,
                       keep: int, drop: int, now: datetime) -> None:
    if keep == drop:
        return
    prior = c.execute(
        "SELECT 1 FROM ctx_project_reviews WHERE status IN ('rejected', 'undone')"
        " AND ((keep_id = ? AND drop_id = ?) OR (keep_id = ? AND drop_id = ?))",
        (keep, drop, drop, keep),
    ).fetchone()
    if prior is None and not c.execute(
        "SELECT 1 FROM ctx_project_splits WHERE parent IN (?,?) AND child IN (?,?)",
        (keep,drop,keep,drop),
    ).fetchone():
        merge_project_entities_tx(c, ctx, actor, keep, drop, now)


def reconcile_projects(c: sqlite3.Connection, ctx: ContextService, actor: Principal, now: datetime) -> None:
    """Reconcile only unambiguous names already recorded as aliases or exact repository matches."""
    work_rows = legacy_projects(c)
    groups: dict[int, list[tuple[sqlite3.Row, set[str]]]] = {}
    for entity in project_entities(c):
        names, repos = entity_keys(c, entity)
        work = matching_work_project(work_rows, names, repos)
        if work is not None and work["entity_id"] is None:
            groups.setdefault(work["id"], []).append((entity, repos))
    for work in work_rows:
        matches = groups.get(work["id"], [])
        if not matches:
            continue
        repos = set().union(*(repos for _, repos in matches))
        if work["repo_fingerprint"]:
            repos.add(work["repo_fingerprint"])
        if len(repos) > 1:
            continue
        preferred = norm(work["display_name"] or work["name"])
        named = [entity for entity, _ in matches if entity["norm_name"] == preferred]
        keep = named[0] if named else matches[0][0]
        for entity, _ in matches:
            _merge_unambiguous(c, ctx, actor, keep["id"], entity["id"], now)
        # Link only once during migration. A later undo remains the user's decision.
        attach_work_project(c, ctx, keep["id"], work, now)

    by_repo: dict[str, list[sqlite3.Row]] = {}
    for entity in project_entities(c):
        _, repos = entity_keys(c, entity)
        if len(repos) == 1:
            by_repo.setdefault(next(iter(repos)), []).append(entity)
    for candidates in by_repo.values():
        chosen = [e for e in candidates if e["confirmed"]]
        if len(chosen) > 1:
            continue
        keep = (chosen or candidates)[0]
        for candidate in candidates:
            _merge_unambiguous(c, ctx, actor, keep["id"], candidate["id"], now)


def reconcile_reported_project(c, ctx, actor, eid, related, now):
    """Only fold a proven pair. A merge must never change project-scoped visibility."""
    if type(related) is not int or not 0 < related < 2**63 or related == eid:
        return
    pair = c.execute("SELECT * FROM ctx_entities WHERE kind='project' AND status='active' AND id IN (?,?)"
                     " ORDER BY confirmed DESC,id", (eid, related)).fetchall()
    if len(pair) != 2 or pair[1]["confirmed"]:
        return
    keep, drop = pair
    repos = entity_keys(c, keep)[1]
    if len(repos) != 1 or repos != entity_keys(c, drop)[1]:
        return
    if c.execute("SELECT 1 FROM agent_access a,json_each(a.projects) j WHERE j.key IN (?,?) LIMIT 1",
                 (str(eid), str(related))).fetchone():
        return
    _merge_unambiguous(c, ctx, actor, keep["id"], drop["id"], now)

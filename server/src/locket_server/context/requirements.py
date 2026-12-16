"""Owner-reviewed project requirements. Never rank a report by its receipt time."""
from __future__ import annotations

import sqlite3
from datetime import datetime

from ..service import InvalidInput
from ..timeutil import to_iso
from .repo import ContextRepo


def is_requirement(row) -> bool:
    prefix, _, subject = row["topic_key"].partition(":")
    return row["type"] == "decision" and prefix == "requirement" and bool(subject)


def review(c: sqlite3.Connection, repo: ContextRepo, fid: int, project_id: int, expected: str, condition: str, expressed: str,
           actor: str, now: datetime, reason: str) -> None:
    row = c.execute("SELECT * FROM ctx_facts WHERE id=?", (fid,)).fetchone()
    if not row or not is_requirement(row) or row["state"] not in ("confirmed", "proposed", "disputed"):
        raise InvalidInput("要求不存在或已关闭")
    if row["statement"] != expected:
        raise InvalidInput("内容已变化，请刷新后核对")
    projects = c.execute(
        "SELECT e.id FROM ctx_fact_entities fe JOIN ctx_entities e ON e.id=fe.entity_id"
        " WHERE fe.fact_id=? AND e.kind='project' AND e.status='active'", (fid,)).fetchall()
    if len(projects) != 1 or projects[0][0] != project_id:
        raise InvalidInput("核对要求需要唯一的有效项目")
    pid = projects[0][0]
    previous = c.execute("SELECT * FROM ctx_requirement_reviews WHERE fact_id=?", (fid,)).fetchone()
    if previous:
        if previous["project_id"] == pid and row["state"] != "disputed":
            raise InvalidInput("已核对，请刷新后查看")
        c.execute("DELETE FROM ctx_requirement_reviews WHERE fact_id=?", (fid,))
    c.execute("INSERT INTO ctx_requirement_reviews(fact_id,project_id,condition,expressed_at,reason)"
              " VALUES(?,?,?,?,?)", (fid, pid, condition, expressed, reason))
    repo.log_edit(c, fid, actor, "expressed_at", previous["expressed_at"] if previous else None,
                  expressed, reason, now)
    # Only compare owner-designated alternatives for one atomic condition.
    peers = c.execute(
        "SELECT f.id,f.statement,r.expressed_at FROM ctx_requirement_reviews r JOIN ctx_facts f ON f.id=r.fact_id"
        " JOIN ctx_fact_entities fe ON fe.fact_id=f.id AND fe.entity_id=r.project_id"
        " WHERE r.project_id=? AND f.topic_key=? AND r.condition=? AND f.sensitivity=?"
        " AND f.state IN ('confirmed','proposed','disputed')",
        (pid, row["topic_key"], condition, row["sensitivity"])).fetchall()
    latest = max(r["expressed_at"] for r in peers)
    conflict = len({r["statement"] for r in peers if r["expressed_at"] == latest}) > 1
    for peer in peers:
        state = "disputed" if conflict else "confirmed"
        if peer["expressed_at"] < latest:
            state = "superseded"
        # A reviewed fact may already have been confirmed by an Agent. Publish
        # the review on the incremental feed even when its state stays the same.
        if peer["id"] == fid and row["state"] == state:
            c.execute(
                "INSERT INTO ctx_changes(fact_id,from_state,to_state,at,actor,note,category,sensitivity,"
                "fact_type,statement) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (fid, state, state, to_iso(now), actor, "核对用户要求", row["category"], row["sensitivity"],
                 row["type"], row["statement"]))
        repo.transition(c, peer["id"], state, actor=actor, now=now, can_confirm=True,
                        note=reason if peer["id"] == fid else "同一条件下的用户要求已重新核对")
        c.execute("UPDATE ctx_facts SET conflict_of=NULL,updated_at=? WHERE id=?", (to_iso(now), peer["id"]))

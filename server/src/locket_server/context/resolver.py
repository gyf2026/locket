"""对象解析:读取路径上不调用生成式模型。

顺序:精确名称 → 已确认别名 → 召回候选(仅作候选,不绑定) → 上下文打分消歧 → 唯一 / ambiguous / unmatched。
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from ..timeutil import to_iso
from ..work_store import normalize_repo_fingerprint
from .repo import ContextRepo, norm

DEFAULT_WEIGHTS: dict[str, float] = {
    "cooccurrence": 3.0,
    "time_window": 1.0,
    "recent_activity": 0.5,
    "source_client": 0.5,
    "margin": 2.0,
}
NEAR_JACCARD = 0.5
RECENT_DAYS = 30


@dataclass(frozen=True)
class Visibility:
    """调用方能看到的事实范围:哪些类别、是否含敏感。"""

    categories: frozenset[str]
    sensitive: bool
    projects: tuple[int, ...] | None = None
    token_id: int | None = None

    @property
    def bounded(self) -> bool:
        return self.projects is not None or self.token_id is not None

    def clause(self, alias: str = "f") -> tuple[str, list[Any]]:
        if not self.categories:
            return "0", []
        marks = ",".join("?" for _ in self.categories)
        sql = f"{alias}.category IN ({marks})"
        params: list[Any] = sorted(self.categories)
        if not self.sensitive:
            sql += f" AND {alias}.sensitivity = 'normal'"
        if self.token_id is not None:
            sql += (f" AND NOT EXISTS (SELECT 1 FROM ctx_fact_privacy priv WHERE priv.fact_id={alias}.id"
                    " AND NOT EXISTS (SELECT 1 FROM ctx_fact_grants g WHERE g.fact_id=priv.fact_id AND g.token_id=?))")
            params.append(self.token_id)
        if self.projects is not None:
            # All associated projects must be allowed. Unassigned work and mixed raw data fail closed.
            links = ("SELECT e.id FROM ctx_fact_entities link JOIN ctx_entities e ON e.id=link.entity_id"
                     f" WHERE link.fact_id={alias}.id AND e.kind='project'")
            sql += (f" AND ({alias}.category='profile' OR EXISTS ({links}))"
                    f" AND NOT EXISTS ({links} AND (e.status!='active' OR e.id NOT IN (SELECT value FROM json_each(?))))")
            params.append(json.dumps(self.projects))
        return f"({sql})", params


@dataclass
class Resolution:
    status: str  # resolved | ambiguous | unmatched
    match: str = ""  # exact | alias | context
    entity: dict[str, Any] | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"status": self.status}
        if self.match:
            out["match"] = self.match
        if self.entity is not None:
            out["entity"] = self.entity
        if self.candidates:
            out["candidates"] = self.candidates
        return out


def _bigrams(s: str) -> set[str]:
    return {s[i : i + 2] for i in range(len(s) - 1)} if len(s) > 1 else {s}


def _jaccard(a: str, b: str) -> float:
    x, y = _bigrams(a), _bigrams(b)
    return len(x & y) / len(x | y) if x and y else 0.0


class Resolver:
    def __init__(self, repo: ContextRepo, now_fn: Any, weights: dict[str, float] | None = None) -> None:
        self.repo = repo
        self._now = now_fn
        self.weights = {**DEFAULT_WEIGHTS, **(weights or {})}

    # ---- 展示 ----

    def brief(self, row: sqlite3.Row, vis: Visibility, *, formal: bool = False) -> dict[str, Any]:
        eid = int(row["id"])
        out: dict[str, Any] = {
            "id": eid,
            "kind": row["kind"],
            "name": row["canonical_name"],
            "confirmed": bool(row["confirmed"]),
        }
        attrs = json.loads(row["attrs"] or "{}")
        if attrs and not vis.bounded:
            out["attrs"] = attrs
        aliases = [a["alias"] for a in self.repo.aliases(eid) if a["confirmed"]]
        if aliases and not vis.bounded:
            out["aliases"] = aliases
        clause, params = vis.clause("f")
        states = "'confirmed','done'" if formal else "'proposed','confirmed','disputed','done'"
        last = self.repo.one(
            "SELECT f.id, f.statement, f.event_at, f.origin, fs.summary FROM ctx_facts f"
            " JOIN ctx_fact_entities fe ON fe.fact_id = f.id"
            " LEFT JOIN ctx_agent_fact_summaries fs ON fs.fact_id = f.id"
            f" WHERE fe.entity_id = ? AND f.state IN ({states}) AND {clause}"
            " ORDER BY f.event_at DESC LIMIT 1",
            [eid, *params],
        )
        if last:
            out["last_fact"] = {"id": last["id"], "statement": last["statement"][:80], "event_at": last["event_at"]}
            if not vis.bounded and last["origin"] == "agent_reported":
                out["last_fact"]["display_statement"] = (last["summary"] or "")[:80]
        return out

    def _has_visible_or_no_facts(self, eid: int, vis: Visibility) -> bool:
        if vis.projects is not None and eid in vis.projects:
            return bool(self.repo.one("SELECT 1 FROM ctx_entities WHERE id=? AND kind='project' AND status='active'", (eid,)))
        total = self.repo.one("SELECT COUNT(*) FROM ctx_fact_entities WHERE entity_id = ?", (eid,))
        if not total or total[0] == 0:
            return not vis.bounded
        clause, params = vis.clause("f")
        row = self.repo.one(
            "SELECT 1 FROM ctx_facts f JOIN ctx_fact_entities fe ON fe.fact_id = f.id"
            f" WHERE fe.entity_id = ? AND {clause} LIMIT 1",
            [eid, *params],
        )
        return row is not None

    # ---- 解析 ----

    def resolve(
        self,
        name: str,
        vis: Visibility,
        *,
        kind: str = "",
        with_entities: list[int] | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        source_client: str = "",
        semantic_near: list[int] | None = None,
    ) -> Resolution:
        ref_id = parse_entity_ref(name)
        if ref_id is not None:
            ent = self.repo.entity(ref_id)
            if ent is not None and self._has_visible_or_no_facts(int(ent["id"]), vis):
                return Resolution("resolved", "id", self.brief(ent, vis))
            return Resolution("unmatched")

        n = norm(name)
        if not n:
            return Resolution("unmatched")
        entities = self.repo.q("SELECT * FROM ctx_entities WHERE status = 'active'")
        by_id = {int(e["id"]): e for e in entities}
        aliases = self.repo.q("SELECT entity_id, norm_alias, confirmed FROM ctx_aliases")

        exact: dict[int, str] = {}
        repo_fp = normalize_repo_fingerprint(name) if ("/" in name or ":" in name or name.strip().endswith(".git")) else ""
        for e in entities:
            if e["norm_name"] == n:
                exact[int(e["id"])] = "exact"
            elif repo_fp:
                attrs = json.loads(e["attrs"] or "{}")
                ent_repo = normalize_repo_fingerprint(str(attrs.get("repo", "")))
                if ent_repo and ent_repo == repo_fp:
                    exact[int(e["id"])] = "exact"
        for a in aliases:
            eid = int(a["entity_id"])
            if a["norm_alias"] == n and a["confirmed"] and eid in by_id and eid not in exact:
                exact[eid] = "alias"

        # 只有无权查看的事实挂着的对象,对该调用方视为不存在(不泄露存在性)
        exact = {k: v for k, v in exact.items() if self._has_visible_or_no_facts(k, vis)}
        if kind and exact:
            narrowed = {k: v for k, v in exact.items() if by_id[k]["kind"] == kind}
            exact = narrowed or exact

        if len(exact) == 1:
            eid, how = next(iter(exact.items()))
            return Resolution("resolved", how, self.brief(by_id[eid], vis))
        if len(exact) > 1:
            return self._disambiguate(
                exact, by_id, vis, with_entities or [], since, until, source_client,
            )

        # 无精确命中:只给候选,不绑定
        near: dict[int, float] = {}
        for e in entities:
            en = e["norm_name"]
            if len(n) >= 2 and (n in en or (len(en) >= 2 and en in n)):
                near[int(e["id"])] = max(near.get(int(e["id"]), 0), 0.8)
            else:
                j = _jaccard(n, en)
                if j >= NEAR_JACCARD:
                    near[int(e["id"])] = max(near.get(int(e["id"]), 0), j)
            if not vis.bounded and len(n) >= 2 and e["kind"] == "person":
                try:
                    attrs = json.loads(e["attrs"] or "{}") if e["attrs"] else {}
                except (TypeError, ValueError):
                    attrs = {}
                note = str(attrs.get("note") or "").strip() if isinstance(attrs, dict) else ""
                if note and n in norm(note):
                    near[int(e["id"])] = max(near.get(int(e["id"]), 0), 0.75)
        for a in aliases:
            eid = int(a["entity_id"])
            if eid not in by_id:
                continue
            if a["norm_alias"] == n or (len(n) >= 2 and (n in a["norm_alias"] or a["norm_alias"] in n)):
                near[eid] = max(near.get(eid, 0), 0.7)
        for eid in semantic_near or []:
            if eid in by_id:
                near.setdefault(eid, 0.6)
        ordered = sorted(near, key=lambda k: -near[k])
        cands = [self.brief(by_id[k], vis) for k in ordered[:5] if self._has_visible_or_no_facts(k, vis)]
        return Resolution("unmatched", candidates=cands)

    def _disambiguate(
        self, exact: dict[int, str], by_id: dict[int, sqlite3.Row], vis: Visibility, with_entities: list[int],
        since: datetime | None, until: datetime | None, source_client: str,
    ) -> Resolution:
        now = self._now()
        recent_from = to_iso(now - timedelta(days=RECENT_DAYS))
        clause, params = vis.clause("f")
        scores: dict[int, float] = {}
        for eid in exact:
            s = 0.0
            for h in with_entities:
                shared = self.repo.one(
                    "SELECT 1 FROM ctx_fact_entities a JOIN ctx_fact_entities b ON a.fact_id = b.fact_id"
                    " WHERE a.entity_id = ? AND b.entity_id = ? LIMIT 1", (eid, h),
                )
                if shared:
                    s += self.weights["cooccurrence"]
            rec = self.repo.one(
                "SELECT COUNT(*) FROM ctx_facts f JOIN ctx_fact_entities fe ON fe.fact_id = f.id"
                f" WHERE fe.entity_id = ? AND f.event_at >= ? AND {clause}", [eid, recent_from, *params],
            )
            s += min(3, int(rec[0] if rec else 0)) * self.weights["recent_activity"]
            if since or until:
                lo = to_iso(since) if since else "0000"
                hi = to_iso(until) if until else "9999"
                win = self.repo.one(
                    "SELECT COUNT(*) FROM ctx_facts f JOIN ctx_fact_entities fe ON fe.fact_id = f.id"
                    f" WHERE fe.entity_id = ? AND f.event_at BETWEEN ? AND ? AND {clause}", [eid, lo, hi, *params],
                )
                s += min(3, int(win[0] if win else 0)) * self.weights["time_window"]
            if source_client:
                src = self.repo.one(
                    "SELECT COUNT(*) FROM ctx_facts f JOIN ctx_fact_entities fe ON fe.fact_id = f.id"
                    f" WHERE fe.entity_id = ? AND f.source_client = ? AND {clause}", [eid, source_client, *params],
                )
                s += min(2, int(src[0] if src else 0)) * self.weights["source_client"]
            scores[eid] = s
        ranked = sorted(scores, key=lambda k: -scores[k])
        top, second = scores[ranked[0]], scores[ranked[1]]
        if top - second >= self.weights["margin"]:
            return Resolution("resolved", "context", self.brief(by_id[ranked[0]], vis))
        return Resolution("ambiguous", candidates=[self.brief(by_id[k], vis) for k in ranked])


_ID_RE = re.compile(r"^#?(\d+)$")


def parse_entity_ref(ref: str) -> int | None:
    """`#12` 或 `12` 形式的实体 ID。"""
    m = _ID_RE.match((ref or "").strip())
    return int(m.group(1)) if m else None

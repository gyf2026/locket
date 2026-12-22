"""Durable restrictions keyed by immutable token IDs. No credentials or payloads in usage records."""
from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from .timeutil import from_iso, to_iso, utcnow

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_access (
 token_id INTEGER PRIMARY KEY REFERENCES tokens(id) ON DELETE CASCADE,
 paused_until TEXT, expires_at TEXT, projects TEXT, revision INTEGER NOT NULL DEFAULT 0, last_used TEXT
);
CREATE TABLE IF NOT EXISTS agent_verified (
 token INTEGER PRIMARY KEY REFERENCES tokens(id) ON DELETE CASCADE, revision INTEGER,
 first_at TEXT, policy TEXT, tools TEXT);
CREATE TRIGGER IF NOT EXISTS agent_rotated AFTER UPDATE OF hash ON tokens WHEN OLD.hash<>NEW.hash BEGIN
 DELETE FROM agent_verified WHERE token=NEW.id;
 INSERT INTO agent_access(token_id,revision) VALUES(NEW.id,1)
 ON CONFLICT(token_id) DO UPDATE SET revision=revision+1;
END;
CREATE TABLE IF NOT EXISTS agent_calls (
 id INTEGER PRIMARY KEY, token_id INTEGER NOT NULL REFERENCES tokens(id) ON DELETE CASCADE,
 at TEXT NOT NULL, tool TEXT NOT NULL, outcome TEXT NOT NULL, resource TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS agent_calls_time ON agent_calls(at);
CREATE INDEX IF NOT EXISTS agent_calls_token ON agent_calls(token_id, at);
CREATE TABLE IF NOT EXISTS agent_grants_log (
 token_id INTEGER REFERENCES tokens(id) ON DELETE CASCADE, at TEXT NOT NULL,
 before_value TEXT NOT NULL, after_value TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS agent_scope_change AFTER UPDATE OF scopes ON tokens
 WHEN OLD.scopes <> NEW.scopes BEGIN
 INSERT INTO agent_access(token_id,revision) VALUES(NEW.id,1)
 ON CONFLICT(token_id) DO UPDATE SET revision=revision+1;
 INSERT INTO agent_grants_log VALUES(NEW.id,strftime('%Y-%m-%dT%H:%M:%fZ','now'),OLD.scopes,NEW.scopes);
END;
CREATE TABLE IF NOT EXISTS ctx_fact_privacy (
 fact_id INTEGER PRIMARY KEY REFERENCES ctx_facts(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS ctx_fact_grants (
 fact_id INTEGER REFERENCES ctx_fact_privacy(fact_id) ON DELETE CASCADE,
 token_id INTEGER REFERENCES tokens(id) ON DELETE CASCADE, PRIMARY KEY(fact_id,token_id)
);
"""


def _row_to_principal(r, now):
    from .store import Principal
    pause = r["paused_until"]
    if pause == "manual" or (pause and from_iso(pause) > now) or (r["expires_at"] and from_iso(r["expires_at"]) <= now):
        return None
    scopes = frozenset(r["scopes"].split(","))
    projects = json.loads(r["projects"]) if r["projects"] is not None else None
    return Principal(r["name"], scopes, token_id=r["id"], projects=projects,
                     filtered=bool(r["filtered"]) and "owner" not in scopes,
                     expires_at=r["expires_at"], revision=r["revision"] or 0)


def read_principal(store, digest):
    now = utcnow()
    rows = store._query(
        "SELECT t.id,t.name,t.scopes,a.*, EXISTS(SELECT 1 FROM ctx_fact_privacy fp WHERE NOT EXISTS"
        " (SELECT 1 FROM ctx_fact_grants g WHERE g.fact_id=fp.fact_id AND g.token_id=t.id)) AS filtered"
        " FROM tokens t LEFT JOIN agent_access a ON t.id=a.token_id WHERE hash=? AND revoked_at IS NULL", (digest,))
    if not rows:
        return None
    return _row_to_principal(rows[0], now)


def read_principal_by_id(store, token_id: int):
    now = utcnow()
    rows = store._query(
        "SELECT t.id,t.name,t.scopes,a.*, EXISTS(SELECT 1 FROM ctx_fact_privacy fp WHERE NOT EXISTS"
        " (SELECT 1 FROM ctx_fact_grants g WHERE g.fact_id=fp.fact_id AND g.token_id=t.id)) AS filtered"
        " FROM tokens t LEFT JOIN agent_access a ON t.id=a.token_id WHERE t.id=? AND revoked_at IS NULL", (token_id,))
    if not rows:
        return None
    return _row_to_principal(rows[0], now)


def record(store, p, tool, outcome, resource="", policy=None):
    if p.token_id is None:
        return
    now = utcnow()
    with store._tx() as c:
        c.execute("INSERT INTO agent_calls(token_id,at,tool,outcome,resource)"
                  " SELECT id,?,?,?,? FROM tokens WHERE id=? AND name=?",
                  (to_iso(now), tool, outcome, resource, p.token_id, p.name))
        c.execute("INSERT INTO agent_access(token_id,last_used) SELECT id,? FROM tokens WHERE id=? AND name=?"
                  " ON CONFLICT(token_id) DO UPDATE SET last_used=excluded.last_used", (to_iso(now), p.token_id, p.name))
        if outcome == "ok" and c.execute(
                "SELECT 1 FROM tokens t JOIN agent_access a ON a.token_id=t.id WHERE t.id=? AND t.name=?"
                " AND t.revoked_at IS NULL AND a.revision=?", (p.token_id, p.name, p.revision)).fetchone():
            row = c.execute("SELECT * FROM agent_verified WHERE token=? AND revision=?", (p.token_id, p.revision)).fetchone()
            tools = set(json.loads(row["tools"])) if row else set()
            if tool not in ("get_my_permissions", "policy_resource", "instructions_resource"):
                tools.add(tool)
            c.execute("INSERT OR REPLACE INTO agent_verified VALUES(?,?,?,?,?)",
                      (p.token_id, p.revision, row["first_at"] if row else to_iso(now),
                       policy or (row["policy"] if row else None), json.dumps(sorted(tools))))
        c.execute("DELETE FROM agent_calls WHERE at < ?", (to_iso(now - timedelta(days=30)),))


def controls(admin, p, body, *, write=False):
    from .service import InvalidInput
    admin._owner(p, "管理 Agent 授权")
    store = admin.store
    now = utcnow()
    name = str(body.get("name") or "")
    if write:
        with store._tx() as c:
            row = c.execute("SELECT t.id,t.scopes,a.* FROM tokens t LEFT JOIN agent_access a ON t.id=a.token_id"
                            " WHERE t.name=? AND revoked_at IS NULL", (name,)).fetchone()
            if not row or "owner" in row["scopes"].split(","):
                raise InvalidInput("请选择有效的 Agent 接入")
            if body.get("revision") != (row["revision"] or 0) or body.get("token_id") != row["id"]:
                raise InvalidInput("授权已更新，请刷新后重试")
            old = {key: row[key] for key in ("paused_until", "expires_at", "projects")}
            new = dict(old)
            if "pause" in body:
                pause = body["pause"]
                if pause not in ("resume", "manual", "hour", "day"):
                    raise InvalidInput("暂停时间无效")
                new["paused_until"] = {"resume": None, "manual": "manual", "hour": to_iso(now + timedelta(hours=1)),
                                       "day": to_iso(now + timedelta(days=1))}[pause]
            if "expires_at" in body:
                value = body["expires_at"]
                if value is not None:
                    try:
                        if not isinstance(value, str) or not value.endswith(("Z", "+00:00")) or from_iso(value) <= now:
                            raise ValueError
                        value = to_iso(from_iso(value))
                    except (ValueError, OverflowError):
                        raise InvalidInput("请选择未来的 UTC 到期时间") from None
                new["expires_at"] = value
            if "projects" in body:
                projects = body["projects"]
                if projects is not None:
                    validate_projects(c, row["scopes"].split(","), projects)
                new["projects"] = None if projects is None else json.dumps(projects, sort_keys=True)
            if new != old:
                c.execute("INSERT INTO agent_access(token_id,paused_until,expires_at,projects,revision) VALUES(?,?,?,?,1) ON CONFLICT(token_id) DO UPDATE SET"
                          " paused_until=excluded.paused_until, expires_at=excluded.expires_at,"
                          " projects=excluded.projects, revision=revision+1", (row["id"], *new.values()))
                c.execute("INSERT INTO agent_grants_log VALUES(?,?,?,?)",
                          (row["id"], to_iso(now), json.dumps(old), json.dumps(new)))
        if getattr(admin.rt, "mcp_notifier", None):
            admin.rt.mcp_notifier.notify_changed(name)
        return {"ok": True}
    projects = [dict(r) for r in store._query("SELECT id,canonical_name AS name FROM ctx_entities"
                                            " WHERE kind='project' AND status='active' ORDER BY canonical_name")]
    items = []
    for row in store._query("SELECT t.id,t.name,a.last_used,a.paused_until,a.expires_at,a.projects,coalesce(a.revision,0) revision"
                            " FROM tokens t LEFT JOIN agent_access a ON a.token_id=t.id WHERE revoked_at IS NULL"):
        r = dict(row)
        tid = r["id"]
        r["projects"] = json.loads(r["projects"]) if r["projects"] is not None else None
        r["paused"] = bool(r["paused_until"] and (r["paused_until"] == "manual" or from_iso(r["paused_until"]) > now))
        r["expired"] = bool(r["expires_at"] and from_iso(r["expires_at"]) <= now)
        since = to_iso(now - timedelta(days=30))
        r.update(dict(store._query(
            "SELECT count(*) calls30, count(CASE WHEN at>=? THEN 1 END) calls7,"
            " count(CASE WHEN at>=? THEN 1 END) calls24, count(CASE WHEN outcome='denied' THEN 1 END) denied"
            " FROM agent_calls WHERE token_id=? AND at>=?",
            (to_iso(now-timedelta(days=7)), to_iso(now-timedelta(days=1)), tid, since))[0]))
        if r["name"] == name:
            r["calls"] = [dict(a) for a in store._query("SELECT at,tool,outcome,resource FROM agent_calls"
                          " WHERE token_id=? AND at>=? ORDER BY id DESC LIMIT 50", (tid,since))]
            r["tools"] = [dict(a) for a in store._query("SELECT tool,count(*) n FROM agent_calls WHERE token_id=?"
                          " AND at>=? GROUP BY tool ORDER BY n DESC", (tid,since))]
            r["history"] = [dict(a) for a in store._query("SELECT at,before_value,after_value FROM agent_grants_log"
                            " WHERE token_id=? ORDER BY rowid DESC LIMIT 30", (tid,))]
        items.append(r)
    return {"items": items, "projects": projects}


def sharing(admin, p, body, *, write=False):
    from .service import InvalidInput
    admin._owner(p, "管理记忆共享范围")
    store = admin.store
    raw = str(body.get("id") or "")
    if not raw.isascii() or not raw.isdigit() or len(raw) > 18:
        raise InvalidInput("需要有效的事实 ID")
    fid = int(raw)
    if not store._query("SELECT 1 FROM ctx_facts WHERE id=?", (fid,)):
        raise InvalidInput("找不到这条事实")
    if write:
        ids = body["tokens"] if "tokens" in body else False
        with store._tx() as c:
            if ids is not None:
                valid = {r[0] for r in c.execute("SELECT id FROM tokens WHERE revoked_at IS NULL")}
                if not isinstance(ids, list) or any(type(i) is not int or i not in valid for i in ids):
                    raise InvalidInput("请选择有效接入")
            old = None
            if c.execute("SELECT 1 FROM ctx_fact_privacy WHERE fact_id=?", (fid,)).fetchone():
                old = {r[0] for r in c.execute("SELECT token_id FROM ctx_fact_grants WHERE fact_id=?", (fid,))}
            for (tid,) in c.execute("SELECT id FROM tokens WHERE revoked_at IS NULL"):
                before = "default" if old is None else ("allow" if tid in old else "deny")
                after = "default" if ids is None else ("allow" if tid in ids else "deny")
                if before != after:
                    c.execute("INSERT INTO agent_grants_log VALUES(?,?,?,?)",
                              (tid, to_iso(utcnow()), f"fact #{fid}: {before}", f"fact #{fid}: {after}"))
            c.execute("DELETE FROM ctx_fact_privacy WHERE fact_id=?", (fid,))
            if ids is not None:
                c.execute("INSERT INTO ctx_fact_privacy VALUES(?)", (fid,))
                c.executemany("INSERT INTO ctx_fact_grants VALUES(?,?)", [(fid,i) for i in set(ids)])
            c.execute("INSERT OR IGNORE INTO agent_access(token_id) SELECT id FROM tokens WHERE revoked_at IS NULL")
            c.execute("UPDATE agent_access SET revision=revision+1")
        store.add_admin_log(p.name, "fact_sharing", f"fact={fid} grants={len(ids) if ids is not None else 'default'}")
        if getattr(admin.rt, "mcp_notifier", None):
            admin.rt.mcp_notifier.notify_changed()
    restricted = bool(store._query("SELECT 1 FROM ctx_fact_privacy WHERE fact_id=?", (fid,)))
    return {"tokens": [r[0] for r in store._query("SELECT token_id FROM ctx_fact_grants WHERE fact_id=?", (fid,))]
            if restricted else None, "agents": [dict(r) for r in store._query(
                "SELECT id,name FROM tokens WHERE revoked_at IS NULL AND ','||scopes||',' NOT LIKE '%,owner,%'")]}


def verification(store, name):
    return verification_with_principal(store, name)[0]


def verification_with_principal(store, name):
    """Bindings and successful calls are separate evidence, scoped to the current credential."""
    row = store._query(
        "SELECT t.hash,t.id,t.client,b.config_token_hash=t.hash AS configured,v.first_at,v.policy,v.tools,"
        " v.revision,coalesce(a.revision,0) AS current_revision FROM tokens t"
        " LEFT JOIN local_mcp_bindings b ON b.token_id=t.id LEFT JOIN agent_access a ON a.token_id=t.id"
        " LEFT JOIN agent_verified v ON v.token=t.id WHERE t.name=?", (name,))
    if not row:
        return {"active": False}, None
    r = row[0]
    principal = read_principal(store, r["hash"])
    active = principal is not None
    current = active and r["revision"] == r["current_revision"]
    tools = json.loads(r["tools"]) if current else []
    return {"active": active, "local_config_written": bool(r["configured"]),
            "client": r["client"], "reload_hint": "reload_stdio_or_reconnect_http" if active and not current else None,
            "first_success": r["first_at"] if current else None,
            "capabilities": tools, "confirmed_policy": r["policy"] if current else None,
            "next": "check_access" if not active else "reload_client" if not current else
                    "confirm_policy" if not r["policy"] else "test_required_tool" if not tools else None}, principal


def validate_projects(c, scopes, projects):
    from .service import InvalidInput
    if "admin" in scopes or "owner" in scopes:
        raise InvalidInput("请先取消全局管理权限")
    if not isinstance(projects, dict) or len(projects) > 500:
        raise InvalidInput("项目范围无效")
    valid = {str(r[0]) for r in c.execute("SELECT id FROM ctx_entities WHERE kind='project' AND status='active'")}
    if any(k not in valid or v not in ("read", "write") for k, v in projects.items()):
        raise InvalidInput("项目已变更，请刷新")

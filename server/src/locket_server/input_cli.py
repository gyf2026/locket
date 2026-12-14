"""Source administration is local-only. Never accept server paths via MCP."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from . import features, input_dimensions
from .inputs import Inputs
from .store import Store


def configure(sub):
    parser = sub.add_parser("inputs", help="管理本地图片目录的文件元数据和独立授权")
    parser.set_defaults(func=run)
    ops = parser.add_subparsers(dest="operation", required=True)
    ops.add_parser("register").add_argument("folder", type=Path)
    for op in ("list", "tasks", "events", "audit", "grants"):
        ops.add_parser(op)
    for op in ("scan", "pause", "resume", "remove", "retry", "cancel", "forget"):
        ops.add_parser(op).add_argument("id")
    rebind = ops.add_parser("rebind")
    rebind.add_argument("id")
    rebind.add_argument("folder", type=Path)
    grant = ops.add_parser("grant")
    grant.add_argument("id")
    grant.add_argument("agent")
    grant.add_argument("level", choices=["none", "summary", "original"])
    confirm = ops.add_parser("confirm")
    confirm.add_argument("id")
    confirm.add_argument("text")
    confirm.add_argument("--occurred-at", help="发生时间，含时区，例如 2025-04-01T10:00:00+08:00")
    confirm.add_argument("--segment", type=int)
    confirm.add_argument("--fact", type=int)


def run(args, cfg):
    try:
        with closing(Store(cfg.db_path, cfg.audio_dir)) as store:
            result = dispatch(args, store, cfg)
            print(json.dumps(result if result is not None else {"ok": True}, ensure_ascii=False))
    except (OSError, sqlite3.IntegrityError) as exc:
        raise ValueError("目录不可用、来源重复或引用不存在") from exc
    return 0


def dispatch(args, store, cfg=None):
    api = Inputs(store, enabled=features.ImageSelection(cfg, store) if cfg else lambda: False)
    op = args.operation
    views = {"list": "SELECT * FROM input_roots", "tasks": "SELECT id,version,state,error,attempts FROM input_tasks",
             "grants": "SELECT * FROM input_grants",
             "audit": "SELECT * FROM input_audit"}
    if op == "events":
        with store._tx() as c:
            rows = c.execute(
                "SELECT e.*,a.root AS source_id,'directory' AS source_type,a.id AS asset_id,"
                "v.received_at AS imported_at,e.received_at AS processed_at FROM input_events e"
                " JOIN input_versions v ON e.version=v.id JOIN input_assets a ON v.asset=a.id"
                " ORDER BY e.rowid DESC LIMIT 200")
            return input_dimensions.attach(c, [dict(r) for r in rows])
    if op in views:
        return [dict(r) for r in store._query(views[op] + " ORDER BY rowid DESC LIMIT 200")]
    if op == "register":
        if cfg is None or cfg.features.scenes != ("auto",):
            api.require_enabled()
        return {"id": api.register(args.folder)}
    if op == "grant":
        rows = store._query("SELECT id FROM tokens WHERE name=? AND revoked_at IS NULL", (args.agent,))
        if not rows:
            raise ValueError("找不到有效的 Agent")
        actions = {"none": [], "summary": ["summary"], "original": ["summary", "original"]}
        return api.grant(args.id, rows[0][0], actions[args.level])
    if op in ("pause", "resume"):
        return api.enable(args.id, op == "resume")
    if op in ("retry", "cancel"):
        return api.task(args.id, op == "retry")
    if op == "rebind":
        api.require_enabled()
        return api.rebind(args.id, args.folder)
    if op == "confirm":
        return api.annotate(args.id, args.text, segment=args.segment, fact=args.fact, occurred_at=args.occurred_at)
    return {"scan": api.scan, "forget": api.forget, "remove": api.remove}[op](args.id)

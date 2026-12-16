"""Cross-source evidence graph and live permission-checked resolution."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
import json
import sqlite3
from typing import Any
from uuid import uuid4

from . import input_dimensions
from .input_access import ACTIVE, CURRENT, Evidence, authorize_ref, compute_ref_digest, verify_active_principal
from .permissions import OWNER_SCOPE, expand_scopes, has_any_write
from .service import InvalidInput, PermissionDenied
from .store import Principal, Store
from .timeutil import to_iso, utcnow

SUPPORTED_KINDS = frozenset({"fact", "memory", "segment", "input_event"})
LINK_ORIGINS = frozenset({"user", "agent", "inference"})
LINK_STATES = frozenset({"confirmed", "proposed", "dismissed"})


@dataclass(frozen=True)
class SourceRef:
    """Normalized reference to any evidence node."""
    kind: str
    id: str

    def __post_init__(self) -> None:
        kind = str(self.kind).strip()
        ref_id = str(self.id).strip()
        if not kind or not ref_id:
            raise InvalidInput("来源引用 kind 与 id 不能为空")
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "id", ref_id)


def _row_exists(c: sqlite3.Connection, ref: SourceRef) -> bool:
    if ref.kind == "fact":
        return ref.id.isdigit() and bool(c.execute("SELECT 1 FROM ctx_facts WHERE id=?", (int(ref.id),)).fetchone())
    if ref.kind == "memory":
        return ref.id.isdigit() and bool(c.execute("SELECT 1 FROM memories WHERE id=?", (int(ref.id),)).fetchone())
    if ref.kind == "segment":
        return ref.id.isdigit() and bool(c.execute("SELECT 1 FROM segments WHERE id=?", (int(ref.id),)).fetchone())
    if ref.kind == "input_event":
        return bool(c.execute(
            "SELECT 1" + ACTIVE + " JOIN input_events e ON e.version=v.id WHERE" + CURRENT + " AND e.id=?",
            (ref.id,),
        ).fetchone())
    return False


def _format_peer(c: sqlite3.Connection, kind: str, row: sqlite3.Row) -> tuple[str, dict[str, Any]]:
    if kind == "fact":
        detail = {
            "id": int(row["id"]), "type": row["type"], "category": row["category"],
            "statement": row["statement"], "state": row["state"], "origin": row["origin"],
            "event_at": row["event_at"], "due_at": row["due_at"],
        }
        if row["sensitivity"] == "sensitive":
            detail["sensitivity"] = "sensitive"
        return str(row["statement"]), detail
    if kind == "memory":
        snippet = str(row["text"] or "")[:300]
        return snippet, {"id": int(row["id"]), "kind": row["kind"], "title": row["title"] or "", "text": snippet, "created_at": row["created_at"]}
    if kind == "segment":
        text = str(row["reading"] or row["text"] or "")
        return text[:300], {"id": int(row["id"]), "text": text, "speaker": row["speaker"], "started_at": row["started_at"], "ended_at": row["ended_at"]}
    event_id = str(row["event"])
    ev = c.execute("SELECT kind,processor,occurred_at,time_basis,received_at,body FROM input_events WHERE id=?", (event_id,)).fetchone()
    item = {
        "id": event_id, "source_id": str(row["id"]),
        "source_type": "managed" if str(row["id"]).startswith("managed:") else "directory",
        "kind": ev["kind"], "processor": ev["processor"],
        "occurred_at": ev["occurred_at"], "time_basis": ev["time_basis"],
        "received_at": ev["received_at"], "body": row["body"],
    }
    input_dimensions.attach(c, [item])
    meta_row = c.execute("SELECT metadata FROM managed_submissions WHERE event=?", (event_id,)).fetchone()
    if not meta_row:
        meta_row = c.execute("SELECT value FROM ctx_state WHERE key=?", (f"input_asset_meta:{row['version']}",)).fetchone()
    if meta_row:
        meta = json.loads(meta_row[0])
        item["submitted_by"] = meta.get("submitted_by", "")
        item["source_kind"] = meta.get("source_kind", "")
        item["origin"] = "user_confirmed" if ev["kind"] == "confirmation" else meta.get("origin", "agent_submitted")
    else:
        item["origin"] = "user_confirmed" if ev["kind"] == "confirmation" else ev["kind"]
    return str(row["body"]), item


class EvidenceGraph:
    """Persistent cross-source link graph with live per-node authorization."""

    def __init__(
        self,
        store: Store,
        *,
        images_enabled: Callable[[], bool] = lambda: True,
        extra_kinds: Iterable[str] = (),
    ) -> None:
        self.store = store
        self.images_enabled = images_enabled
        self._kinds = SUPPORTED_KINDS | {str(k).strip() for k in extra_kinds if str(k).strip()}

    def _validate_ref(self, ref: SourceRef) -> SourceRef:
        if ref.kind not in self._kinds:
            raise InvalidInput(f"不支持的证据类型: {ref.kind}")
        return ref

    def digest_for(self, ref: SourceRef) -> str | None:
        self._validate_ref(ref)
        with self.store._lock:
            return compute_ref_digest(self.store._conn, ref.kind, ref.id)

    def link(
        self,
        principal: Principal,
        src: SourceRef,
        dst: SourceRef,
        *,
        relation: str = "references",
        origin: str = "agent",
        state: str = "confirmed",
        note: str = "",
    ) -> dict[str, Any]:
        src = self._validate_ref(src)
        dst = self._validate_ref(dst)
        if (src.kind, src.id) == (dst.kind, dst.id):
            raise InvalidInput("不能将节点关联到自身")
        rel = str(relation or "").strip()
        if not rel or len(rel) > 64:
            raise InvalidInput("relation 须为 1 至 64 字符")
        if origin not in LINK_ORIGINS:
            raise InvalidInput(f"origin 只能是 {sorted(LINK_ORIGINS)}")
        if state not in LINK_STATES:
            raise InvalidInput(f"state 只能是 {sorted(LINK_STATES)}")
        clean_note = str(note or "").strip()
        if len(clean_note) > 1000:
            raise InvalidInput("note 最多 1000 字")
        now_iso = to_iso(utcnow())
        with self.store._tx() as c:
            current = verify_active_principal(self.store, c, principal)
            if current is None:
                raise PermissionDenied("令牌无效或已变更")
            is_owner = OWNER_SCOPE in current.scopes
            is_admin = "admin" in expand_scopes(current.scopes)
            if not (is_owner or is_admin or has_any_write(current)):
                raise PermissionDenied("需要写入权限才能建立跨源证据关联")
            for ref in (src, dst):
                ok = _row_exists(c, ref) if is_owner else (
                    authorize_ref(self.store, c, current, ref.kind, ref.id, images_enabled=self.images_enabled) is not None
                )
                if not ok:
                    raise PermissionDenied("关联来源不存在或无权限", code="not_found")
            link_id = uuid4().hex
            c.execute(
                "INSERT INTO evidence_links(id,src_kind,src_id,dst_kind,dst_id,relation,origin,state,note,created_at,actor)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(src_kind,src_id,dst_kind,dst_id,relation) DO UPDATE SET"
                " origin=excluded.origin,state=excluded.state,"
                " note=CASE WHEN excluded.note!='' THEN excluded.note ELSE evidence_links.note END,"
                " actor=excluded.actor",
                (link_id, src.kind, src.id, dst.kind, dst.id, rel, origin, state, clean_note, now_iso, current.name),
            )
            row = c.execute(
                "SELECT * FROM evidence_links WHERE src_kind=? AND src_id=? AND dst_kind=? AND dst_id=? AND relation=?",
                (src.kind, src.id, dst.kind, dst.id, rel),
            ).fetchone()
            return dict(row)

    def unlink(self, principal: Principal, link_id: str) -> bool:
        key = str(link_id or "").strip()
        if not key:
            raise InvalidInput("link_id 不能为空")
        with self.store._tx() as c:
            current = verify_active_principal(self.store, c, principal)
            if current is None:
                raise PermissionDenied("令牌无效或已变更")
            is_priv = OWNER_SCOPE in current.scopes or "admin" in expand_scopes(current.scopes)
            if not (is_priv or has_any_write(current)):
                raise PermissionDenied("需要写入权限才能移除跨源证据关联")
            row = c.execute("SELECT * FROM evidence_links WHERE id=?", (key,)).fetchone()
            if row:
                if not is_priv and row["actor"] != current.name:
                    if (authorize_ref(self.store, c, current, row["src_kind"], row["src_id"], images_enabled=self.images_enabled) is None
                            or authorize_ref(self.store, c, current, row["dst_kind"], row["dst_id"], images_enabled=self.images_enabled) is None):
                        raise PermissionDenied("无权移除该关联", code="not_found")
                c.execute("DELETE FROM evidence_links WHERE id=?", (key,))
                return True
            if key.startswith("input_link:"):
                parts = key.split(":", 3)
                if len(parts) == 4 and parts[1] in ("segment", "fact") and parts[3].isdigit():
                    col = parts[1]
                    if c.execute(f"DELETE FROM input_links WHERE event=? AND {col}=?", (parts[2], int(parts[3]))).rowcount:
                        return True
            raise InvalidInput("关联不存在", code="not_found")

    def _raw_links(self, c: sqlite3.Connection, ref: SourceRef, *, include_dismissed: bool) -> list[dict[str, Any]]:
        state_clause = "" if include_dismissed else " AND state!='dismissed'"
        rows = c.execute(
            "SELECT * FROM evidence_links WHERE ((src_kind=? AND src_id=?) OR (dst_kind=? AND dst_id=?))"
            + state_clause + " ORDER BY created_at DESC, id DESC",
            (ref.kind, ref.id, ref.kind, ref.id),
        ).fetchall()
        links = [dict(r) for r in rows]
        seen_pairs = {
            frozenset(((item["src_kind"], item["src_id"]), (item["dst_kind"], item["dst_id"])))
            for item in links
        }
        legacy_rows: list[sqlite3.Row] = []
        if ref.kind == "input_event":
            legacy_rows = c.execute("SELECT event,segment,fact FROM input_links WHERE event=?", (ref.id,)).fetchall()
        elif ref.kind in ("segment", "fact") and ref.id.isdigit():
            legacy_rows = c.execute(f"SELECT event,segment,fact FROM input_links WHERE {ref.kind}=?", (int(ref.id),)).fetchall()
        for lr in legacy_rows:
            dst_kind, dst_id = ("segment", str(lr["segment"])) if lr["segment"] is not None else ("fact", str(lr["fact"]))
            pair = frozenset((("input_event", lr["event"]), (dst_kind, dst_id)))
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            links.append({
                "id": f"input_link:{dst_kind}:{lr['event']}:{dst_id}",
                "src_kind": "input_event", "src_id": lr["event"],
                "dst_kind": dst_kind, "dst_id": dst_id,
                "relation": "references", "origin": "user", "state": "confirmed",
                "note": "", "created_at": "", "actor": "local", "legacy": True,
            })
        return links

    def list_links(self, ref: SourceRef, *, include_dismissed: bool = False) -> list[dict[str, Any]]:
        self._validate_ref(ref)
        with self.store._lock:
            return self._raw_links(self.store._conn, ref, include_dismissed=include_dismissed)

    def resolve_linked(
        self,
        principal: Principal,
        ref: SourceRef,
        *,
        images_enabled: Callable[[], bool] | None = None,
    ) -> list[dict[str, Any]]:
        """Resolve linked evidence with strict live per-node authorization. Silent filter on denial."""
        self._validate_ref(ref)
        img_enabled = self.images_enabled if images_enabled is None else images_enabled
        with self.store._lock:
            c = self.store._conn
            current = verify_active_principal(self.store, c, principal)
            if current is None:
                return []
            if authorize_ref(self.store, c, current, ref.kind, ref.id, images_enabled=img_enabled) is None:
                return []
            results: list[dict[str, Any]] = []
            for link in self._raw_links(c, ref, include_dismissed=False):
                outgoing = (link["src_kind"], link["src_id"]) == (ref.kind, ref.id)
                peer_kind = link["dst_kind"] if outgoing else link["src_kind"]
                peer_id = link["dst_id"] if outgoing else link["src_id"]
                row = authorize_ref(self.store, c, current, peer_kind, peer_id, images_enabled=img_enabled)
                if row is None:
                    continue
                summary, detail = _format_peer(c, peer_kind, row)
                results.append({
                    "link_id": link["id"], "relation": link["relation"], "origin": link["origin"],
                    "state": link["state"], "note": link["note"],
                    "direction": "outgoing" if outgoing else "incoming",
                    "kind": peer_kind, "id": peer_id, "summary": summary, "detail": detail,
                })
            return results

    def record_dependencies(self, derived_kind: str, derived_id: str, refs_with_digests: Iterable[Any]) -> int:
        dk = str(derived_kind or "").strip()
        di = str(derived_id or "").strip()
        if not dk or not di:
            raise InvalidInput("derived_kind 与 derived_id 不能为空")
        items: list[tuple[SourceRef, str | None]] = []
        for entry in refs_with_digests:
            if isinstance(entry, SourceRef):
                items.append((self._validate_ref(entry), None))
            elif isinstance(entry, dict):
                items.append((self._validate_ref(SourceRef(entry["kind"], entry["id"])), entry.get("digest")))
            elif isinstance(entry, tuple) and len(entry) == 2 and isinstance(entry[0], SourceRef):
                items.append((self._validate_ref(entry[0]), None if entry[1] is None else str(entry[1])))
            elif isinstance(entry, tuple) and len(entry) == 2:
                items.append((self._validate_ref(SourceRef(entry[0], entry[1])), None))
            elif isinstance(entry, tuple) and len(entry) == 3:
                items.append((self._validate_ref(SourceRef(entry[0], entry[1])), None if entry[2] is None else str(entry[2])))
            else:
                raise InvalidInput("无效的依赖项格式")
        now_iso = to_iso(utcnow())
        with self.store._tx() as c:
            c.execute("DELETE FROM evidence_dependencies WHERE derived_kind=? AND derived_id=?", (dk, di))
            rows = []
            for ref, digest in items:
                dep_digest = compute_ref_digest(c, ref.kind, ref.id) if digest is None else str(digest)
                if dep_digest is None:
                    raise InvalidInput(f"依赖来源不存在或已失效: {ref.kind}:{ref.id}")
                rows.append((dk, di, ref.kind, ref.id, dep_digest, now_iso))
            c.executemany(
                "INSERT INTO evidence_dependencies(derived_kind,derived_id,dep_kind,dep_id,dep_digest,created_at)"
                " VALUES(?,?,?,?,?,?)",
                rows,
            )
            return len(rows)

    def validate_dependencies(
        self,
        principal: Principal,
        derived_kind: str,
        derived_id: str,
        *,
        images_enabled: Callable[[], bool] | None = None,
    ) -> bool:
        img_enabled = self.images_enabled if images_enabled is None else images_enabled
        with self.store._lock:
            return Evidence.validate_dependencies(
                self.store, self.store._conn, principal, str(derived_kind), str(derived_id), images_enabled=img_enabled,
            )

"""Live authorization and version checks for input evidence. No content is cached here."""
from dataclasses import dataclass
import hashlib
import json

from . import agent_access
from .permissions import has_scope
from .service import KIND_READ_SCOPE, PermissionDenied

ACTIVE = """ FROM input_versions v JOIN input_assets a ON v.id=a.current_version AND v.asset=a.id
 JOIN input_roots r ON r.id=a.root AND r.enabled=1 AND a.present=1 """
CURRENT = " NOT EXISTS(SELECT 1 FROM input_events n WHERE n.replaces=e.id)"
VISIBLE = ACTIVE + " JOIN input_events e ON e.version=v.id JOIN input_grants g ON g.root=r.id" \
          " WHERE g.token=? AND g.action=? AND" + CURRENT
INVALID_FACT_STATES = frozenset({"superseded", "retracted", "merged", "cancelled"})


def verify_active_principal(store, c, p):
    """Re-verify token principals against live DB state; synthetic/local principals without token_id pass through."""
    if p.token_id is None:
        return p
    row = c.execute("SELECT hash FROM tokens WHERE id=? AND name=?", (p.token_id, p.name)).fetchone()
    current = agent_access.read_principal(store, row[0]) if row else None
    if not current or current.revision != p.revision:
        return None
    return current


def authorize(store, c, p, enabled):
    if not enabled():
        raise PermissionDenied("图片处理已停用")
    row = c.execute("SELECT hash FROM tokens WHERE id=? AND name=?", (p.token_id, p.name)).fetchone()
    current = agent_access.read_principal(store, row[0]) if row else None
    if (not current or current.bounded or p.bounded or current.revision != p.revision
            or not has_scope(current, "memory:read") or not has_scope(p, "memory:read")):
        raise PermissionDenied("需要有效且未限定项目的记忆读取授权")
    return current


def image_row(c, p, event, action):
    row = c.execute("SELECT r.*,v.digest,a.path AS relative,e.version,e.body,e.id AS event,"
                    " (SELECT MAX(id) FROM input_audit WHERE resource=r.id AND action LIKE ?) AS grant_revision"
                    + VISIBLE + " AND e.id=?", (f"grant:{p.token_id}:%", p.token_id, action, event)).fetchone()
    if not row:
        raise PermissionDenied("原件不可用")
    return row


def authorize_ref(store, c, p, kind, key, *, images_enabled=lambda: True, fact_states=None):
    """Live per-item authorization check for a cross-source reference. Returns row or None."""
    current = verify_active_principal(store, c, p)
    if not current:
        return None
    ref_id = str(key)
    if kind == "fact":
        if not ref_id.isdigit():
            return None
        from .context.service import ContextService
        clause, args = ContextService.visibility(current).clause("f")
        sql = "SELECT f.* FROM ctx_facts f WHERE f.id=? AND " + clause
        params = [int(ref_id), *args]
        if fact_states:
            marks = ",".join("?" for _ in fact_states)
            sql += f" AND f.state IN ({marks})"
            params.extend(fact_states)
        return c.execute(sql, params).fetchone()
    if kind == "memory":
        if current.bounded or not ref_id.isdigit():
            return None
        row = c.execute("SELECT * FROM memories WHERE id=?", (int(ref_id),)).fetchone()
        if row and has_scope(current, KIND_READ_SCOPE[row["kind"]]):
            return row
        return None
    if kind == "segment":
        if current.bounded or not ref_id.isdigit() or not has_scope(current, "transcript:read"):
            return None
        return c.execute("SELECT s.*,r.reading FROM segments s LEFT JOIN ctx_transcript_readings r"
                         " ON r.segment_id=s.id WHERE s.id=?", (int(ref_id),)).fetchone()
    if kind in ("input_event", "summary", "original"):
        action = "original" if kind == "original" else "summary"
        try:
            cur_img = authorize(store, c, current, images_enabled)
            return image_row(c, cur_img, ref_id, action)
        except PermissionDenied:
            return None
    return None


def compute_ref_digest(c, kind, key):
    """Compute a principal-independent content/version digest for a reference, or None if missing/superseded."""
    ref_id = str(key)
    payload = None
    if kind == "fact":
        if not ref_id.isdigit():
            return None
        row = c.execute("SELECT id,type,category,statement,state,origin,sensitivity,due_at,updated_at"
                        " FROM ctx_facts WHERE id=?", (int(ref_id),)).fetchone()
        if row and row["state"] not in INVALID_FACT_STATES:
            payload = ("fact", *tuple(row))
    elif kind == "memory":
        if not ref_id.isdigit():
            return None
        row = c.execute("SELECT id,kind,text,title,details,edited_at FROM memories WHERE id=?",
                        (int(ref_id),)).fetchone()
        if row:
            payload = ("memory", *tuple(row))
    elif kind == "segment":
        if not ref_id.isdigit():
            return None
        row = c.execute("SELECT s.id,s.text,r.reading FROM segments s LEFT JOIN ctx_transcript_readings r"
                        " ON r.segment_id=s.id WHERE s.id=?", (int(ref_id),)).fetchone()
        if row:
            payload = ("segment", *tuple(row))
    elif kind in ("input_event", "summary", "original"):
        row = c.execute("SELECT e.id,e.version,e.kind,e.processor,e.occurred_at,e.time_basis,e.body,"
                        "v.digest,a.current_version,a.present,r.enabled"
                        + ACTIVE + " JOIN input_events e ON e.version=v.id WHERE" + CURRENT + " AND e.id=?",
                        (ref_id,)).fetchone()
        if row:
            payload = ("input_event", *tuple(row))
    if payload is None:
        return None
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class Evidence:
    """An in-process dependency set. Revalidate every contributor before using derived text."""
    token: int
    revision: int
    references: tuple
    fingerprint: bytes

    @classmethod
    def capture(cls, api, c, p, references):
        current = authorize(api.store, c, p, api.enabled)
        references = tuple(references)
        if not references:
            raise PermissionDenied("缺少依据")
        digest = hashlib.sha256()
        for kind, key in references:
            if kind in ("summary", "original", "input_event"):
                row = image_row(c, current, key, "original" if kind == "original" else "summary")
            elif kind == "segment" and has_scope(current, "transcript:read"):
                row = c.execute("SELECT s.*,r.reading FROM segments s LEFT JOIN ctx_transcript_readings r"
                                " ON r.segment_id=s.id WHERE s.id=?", (key,)).fetchone()
            elif kind == "memory":
                row = c.execute("SELECT * FROM memories WHERE id=?", (key,)).fetchone()
                if row and not has_scope(current, KIND_READ_SCOPE[row["kind"]]):
                    row = None
            elif kind == "fact":
                from .context.service import ContextService
                clause, args = ContextService.visibility(current).clause("f")
                row = c.execute("SELECT f.* FROM ctx_facts f WHERE f.id=? AND f.state='confirmed' AND " + clause,
                                (key, *args)).fetchone()
            else:
                row = None
            if not row:
                raise PermissionDenied("依据不可用")
            digest.update(repr(tuple(row)).encode())
        return cls(current.token_id, current.revision, references, digest.digest())

    def validate(self, api, c, p):
        if self != self.capture(api, c, p, self.references):
            raise PermissionDenied("依据已变更")

    @classmethod
    def validate_dependencies(cls, store, c, p, derived_kind, derived_id, *, images_enabled=lambda: True):
        """Validate persisted evidence_dependencies live against permissions, existence and digests."""
        deps = c.execute(
            "SELECT dep_kind,dep_id,dep_digest FROM evidence_dependencies"
            " WHERE derived_kind=? AND derived_id=? ORDER BY dep_kind,dep_id",
            (derived_kind, derived_id),
        ).fetchall()
        if not deps:
            return False
        current = verify_active_principal(store, c, p)
        if not current:
            return False
        for dep in deps:
            if authorize_ref(store, c, current, dep["dep_kind"], dep["dep_id"], images_enabled=images_enabled) is None:
                return False
            live_digest = compute_ref_digest(c, dep["dep_kind"], dep["dep_id"])
            if live_digest is None or (dep["dep_digest"] and live_digest != dep["dep_digest"]):
                return False
        return True

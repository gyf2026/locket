"""Live authorization and version checks for input evidence. No content is cached here."""
from dataclasses import dataclass
import hashlib

from . import agent_access
from .permissions import has_scope
from .service import KIND_READ_SCOPE, PermissionDenied

ACTIVE = """ FROM input_versions v JOIN input_assets a ON v.id=a.current_version AND v.asset=a.id
 JOIN input_roots r ON r.id=a.root AND r.enabled=1 AND a.present=1 """
CURRENT = " NOT EXISTS(SELECT 1 FROM input_events n WHERE n.replaces=e.id)"
VISIBLE = ACTIVE + " JOIN input_events e ON e.version=v.id JOIN input_grants g ON g.root=r.id" \
          " WHERE g.token=? AND g.action=? AND" + CURRENT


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
            if kind in ("summary", "original"):
                row = image_row(c, current, key, kind)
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

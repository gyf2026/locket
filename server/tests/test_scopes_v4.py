"""删除权限拆出(需求 25.2)与数据库 v4。"""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from locket_server.admin import OWNER
from locket_server.permissions import ALL_SCOPES
from locket_server.service import MemoryService, PermissionDenied
from locket_server.store import SCHEMA_VERSION, SCOPES, Principal, Store


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


def test_delete_is_its_own_scope(store: Store) -> None:
    assert SCOPES == ALL_SCOPES
    assert {"read", "write", "delete", "admin"} <= SCOPES
    service = MemoryService(store, ZoneInfo("UTC"))
    writer = Principal("kiro", frozenset({"read", "write"}))
    mid = service.add_observation(writer, "用户喜欢茶")
    with pytest.raises(PermissionDenied, match="delete"):
        service.forget(writer, [mid])
    with pytest.raises(PermissionDenied, match="delete"):
        service.delete_range(writer, "2026-01-01", "2030-01-01")
    with pytest.raises(PermissionDenied, match="delete:any"):
        service.delete_range(Principal("kiro", frozenset({"delete"})), "2026-01-01", "2030-01-01")
    assert service.forget(Principal("kiro", frozenset({"delete"})), [mid])["memories"] == 1
    assert service.delete_range(Principal("mgr", frozenset({"admin", "delete:any"})), "2026-01-01", "2030-01-01")["memories"] == 0
    assert "delete" in OWNER.scopes


def test_token_metadata(store: Store) -> None:
    store.add_token("kiro", ["read", "write", "delete"], client="kiro", via="tailscale", created_by="owner")
    info = store.list_tokens()[0]
    assert (info.client, info.via, info.created_by) == ("kiro", "tailscale", "owner")
    assert info.scopes == ["delete", "read", "write"]


def test_update_scopes_and_rotate(store: Store) -> None:
    old = store.add_token("kiro", ["read"])
    store.update_token_scopes("kiro", ["read", "write"])
    assert store.verify_token(old).scopes == {"read", "write"}  # type: ignore[union-attr]
    new = store.rotate_token("kiro")
    assert store.verify_token(old) is None and store.verify_token(new).scopes == {"read", "write"}  # type: ignore[union-attr]
    store.revoke_token("kiro")
    with pytest.raises(ValueError):
        store.rotate_token("kiro")  # 已吊销的不能重新生成
    with pytest.raises(ValueError):
        store.update_token_scopes("nobody", ["read"])


def test_approved_device_defaults_to_upload_only(store: Store) -> None:
    pairing = store.start_pairing("aa:bb:cc:dd:ee:ff", "client-1")
    assert pairing and store.approve_device(pairing.code) is not None
    assert store.verify_token(pairing.token).scopes == {"write"}  # type: ignore[union-attr]


def test_migrates_v3(tmp_path: Path) -> None:
    db = tmp_path / "v3.sqlite3"
    s = Store(db, tmp_path / "audio")
    s.add_token("agent", ["read", "write"])
    s.add_token("desk", ["read", "write"])
    s.close()
    conn = sqlite3.connect(db)
    for col in ("client", "via", "created_by"):
        conn.execute(f"ALTER TABLE tokens DROP COLUMN {col}")
    conn.execute("INSERT INTO devices(device_id, name, state, created_at) VALUES ('d1', 'desk', 'approved', '2026-12-01')")
    conn.execute("PRAGMA user_version = 3")
    conn.commit()
    conn.close()
    s = Store(db, tmp_path / "audio")
    scopes = {t.name: t.scopes for t in s.list_tokens()}
    assert scopes == {"agent": ["read", "write"], "desk": ["delete", "read", "write"]}  # 只有设备获得删除
    assert s.list_tokens()[0].client == ""
    s.close()
    assert sqlite3.connect(db).execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    assert list((tmp_path / "backups").glob("before-v*.sqlite3"))

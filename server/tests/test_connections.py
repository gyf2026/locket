"""MCP 接入管理(需求 25):接入方式、多份接入、权限、Agent 的限制、重新获取、REST 与 MCP 工具。"""

from __future__ import annotations

import json
import os
from dataclasses import replace
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mcp import Client

from locket_server.admin import OWNER, AdminService, OwnerOnly
from locket_server.app import Runtime, build_runtime, create_app
from locket_server.asr import FakeASR
from locket_server.config import load_config
from locket_server.mcp_server import build_mcp
from locket_server.service import InvalidInput, PermissionDenied
from locket_server.store import Principal, Store

AGENT = Principal("ops-agent", frozenset({"read", "write", "delete", "admin"}))
W = {"X-Locket-Admin": "1"}


class FakeTailscale:
    def __init__(self, mode: str = "off") -> None:
        self.mode = mode

    def status(self, port: int) -> dict[str, Any]:
        url = "https://mac.tailnet.ts.net:8443" if self.mode != "off" else None
        return {"installed": True, "running": True, "mode": self.mode, "url": url}


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("locket_server.admin.in_container", lambda: False)
    monkeypatch.setattr("locket_server.app.in_container", lambda: False)
    monkeypatch.setattr("locket_server.status.in_container", lambda: False)
    (tmp_path / "locket.toml").write_text("[speaker]\nenabled = false\n", encoding="utf-8")
    yield


@pytest.fixture
def rt() -> Iterator[Runtime]:
    runtime = build_runtime(load_config(), asr=FakeASR(), chat=None)
    yield runtime
    runtime.store.close()


def make_admin(rt: Runtime, mode: str = "off", lan: bool = False) -> AdminService:
    if lan:  # 已打开「允许局域网设备接入」
        rt.cfg = replace(rt.cfg, server=replace(rt.cfg.server, host="0.0.0.0"))
    return AdminService(rt.store, rt, tailscale=FakeTailscale(mode), lan=lambda: ["192.168.1.20", "10.0.0.5"])  # type: ignore[arg-type]


def option(admin: AdminService, via: str, client: str | None = None) -> dict[str, Any]:
    return next(o for o in admin.connection_options(OWNER, client)["options"] if o["via"] == via)


# ---- 接入方式 ----


def test_options_when_only_local(rt: Runtime) -> None:
    admin = make_admin(rt)
    assert option(admin, "local") | {"available": True, "url": "http://127.0.0.1:8765/mcp"} == option(admin, "local")
    for via in ("lan", "tailscale", "public", "custom"):
        o = option(admin, via)
        assert o["available"] is False and o["reason"] and o["page"] == "access"


def test_options_with_lan_and_tailscale(rt: Runtime) -> None:
    admin = make_admin(rt, mode="serve", lan=True)
    lan = option(admin, "lan")
    assert lan["available"] and lan["url"] == "http://192.168.1.20:8765/mcp" and lan["other_urls"] == ["http://10.0.0.5:8765/mcp"]
    assert lan["warning"]  # http:令牌在局域网里明文传输
    assert option(admin, "tailscale")["url"] == "https://mac.tailnet.ts.net:8443/mcp"
    assert option(admin, "public")["available"] is False  # Serve 只在 tailnet 内
    assert option(admin, "lan", "kiro")["available"] is False  # Kiro 只接受 https


def test_public_via_funnel_or_custom_url(rt: Runtime) -> None:
    admin = make_admin(rt, mode="funnel")
    assert option(admin, "public")["available"] is False
    admin.require_access_authentication(OWNER)
    admin.set_public_url(OWNER, "https://locket.example.com")
    assert option(admin, "public")["url"] == "https://mac.tailnet.ts.net:8443/mcp"
    assert option(admin, "custom")["url"] == "https://locket.example.com/mcp"
    result = admin.create_connection(OWNER, "other", ["read"], "custom")
    assert result["via"] == "custom"
    assert rt.store.verify_token(result["token"]).scopes == frozenset({"read"})
    with pytest.raises(InvalidInput):
        admin.create_connection(OWNER, "other", ["admin"], "custom")


def test_container_lan_requires_host_address_and_stdio_unavailable(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("locket_server.admin.in_container", lambda: True)
    monkeypatch.setenv("LOCKET_SERVER_HOST", "0.0.0.0")
    rt.apply(load_config())
    admin = make_admin(rt)
    assert option(admin, "lan")["available"] is False and "宿主机" in option(admin, "lan")["reason"]
    admin.set_docker_lan_url(OWNER, "http://locket-host.local:18765")
    assert option(admin, "lan")["url"] == "http://locket-host.local:18765/mcp"
    info = admin.create_connection(OWNER, "other", ["read"], "local")
    assert "stdio" not in info["setup"]


# ---- 创建、列表、修改、重新获取、吊销 ----


def test_owner_creates_several_connections(rt: Runtime) -> None:
    admin = make_admin(rt, mode="serve")
    a = admin.create_connection(OWNER, "kiro", ["read", "write"], "tailscale")
    b = admin.create_connection(OWNER, "kiro", ["read"], "local")
    assert (a["name"], b["name"]) == ("kiro", "kiro-2")
    assert a["url"] == "https://mac.tailnet.ts.net:8443/mcp" and a["token"] in a["setup"]["json"]
    assert "`write`" not in a["prompt"]["en"] and "`write`" not in b["prompt"]["en"]
    assert "`get_my_permissions`" in a["prompt"]["en"] and "`get_my_permissions`" in b["prompt"]["en"]
    listed = {c["name"]: c for c in admin.list_connections(OWNER)}
    assert listed["kiro"]["via"] == "tailscale" and listed["kiro"]["client"] == "kiro" and listed["kiro"]["created_by"] == "owner"
    assert "token" not in listed["kiro"]


def test_update_rotate_revoke(rt: Runtime) -> None:
    admin = make_admin(rt)
    first = admin.create_connection(OWNER, "cursor", ["read"], "local")
    admin.update_connection(OWNER, "cursor", ["read", "write", "delete"])
    assert rt.store.verify_token(first["token"]).scopes == {"read", "write", "delete"}  # type: ignore[union-attr]
    again = admin.rotate_connection(OWNER, "cursor")
    assert rt.store.verify_token(first["token"]) is None and again["token"] != first["token"]
    assert "`delete`" not in again["prompt"]["en"] and again["setup"]["link"].startswith("cursor://")
    admin.revoke_connection(OWNER, "cursor")
    assert rt.store.verify_token(again["token"]) is None
    with pytest.raises(InvalidInput):
        admin.rotate_connection(OWNER, "cursor")


def test_rename_preserves_sync_and_record_ownership(rt: Runtime) -> None:
    admin = make_admin(rt)
    conn = admin.create_connection(
        OWNER, "cursor", ["memory:read", "work:write", "delete:own"], name="original",
        sync_policy={"sync_on_turn": False}, custom_prompt={"zh": "自定义指令"},
    )
    admin.create_connection(OWNER, "cursor", ["read"], name="taken")
    rt.store.ensure_source("original", "agent")
    with pytest.raises(InvalidInput):
        admin.update_connection(OWNER, "original", ["read"], new_name="taken")
    old_principal = rt.store.verify_token(conn["token"])
    assert old_principal is not None and old_principal.scopes == {"memory:read", "work:write", "delete:own"}
    items = [{"type": "progress", "statement": "已完成接入", "event_at": "2026-01-01"}]
    report = rt.service.context.report(old_principal, items=items)

    updated = admin.update_connection(OWNER, "original", new_name="renamed")
    principal = rt.store.verify_token(conn["token"])
    assert principal is not None and principal.name == "renamed"
    assert rt.service.get_my_permissions(principal)["principal"] == "renamed"
    assert updated["sync_config"]["token_name"] == "renamed"
    assert updated["sync_config"]["custom_prompt_zh"] == "自定义指令"
    assert rt.store.get_sync_config("original")["custom_prompt_zh"] is None
    assert {source.name for source in rt.store.list_sources()} >= {"renamed"}
    assert rt.service.context.report(principal, items=items)["material_id"] == report["material_id"]

    admin.revoke_connection(OWNER, "renamed")
    assert rt.store.verify_token(conn["token"]) is None
    assert rt.store.get_token_secret("renamed") is None
    assert any(t.name == "renamed" and t.revoked_at for t in rt.store.list_tokens())
    assert admin.create_connection(OWNER, "cursor", ["delete:own"], name="renamed")["name"] == "renamed-2"


def test_legacy_deleted_connections_keep_only_names_that_own_history(tmp_path: Path) -> None:
    db = tmp_path / "legacy.db"
    old = Store(db, tmp_path / "audio")
    old.add_token("unused", ["read"], client="cursor", via="local")
    old.add_token("has-history", ["read"], client="cursor", via="local")
    old.ensure_source("has-history", "agent")
    old.revoke_token("unused")
    old.revoke_token("has-history")
    with old._tx() as connection:
        connection.execute("DROP TABLE local_mcp_bindings")
    old.close()

    upgraded = Store(db, tmp_path / "audio")
    try:
        assert [row.name for row in upgraded.list_tokens()] == ["has-history"]
        assert upgraded.get_token_secret("has-history") is None
        assert [row.name for row in upgraded.list_sources()] == ["has-history"]
    finally:
        upgraded.close()


def test_validation(rt: Runtime) -> None:
    admin = make_admin(rt, mode="funnel")
    admin.require_access_authentication(OWNER)
    admin.set_lan_access(OWNER, True)
    with pytest.raises(InvalidInput):
        admin.create_connection(OWNER, "nope", ["read"], "local")
    with pytest.raises(InvalidInput):
        admin.create_connection(OWNER, "kiro", ["read", "owner"], "local")
    with pytest.raises(InvalidInput, match="https"):
        admin.create_connection(OWNER, "kiro", ["read"], "lan")
    with pytest.raises(InvalidInput, match="确认"):
        admin.create_connection(OWNER, "claude-code", ["read", "admin"], "public")  # 公网带管理权限要确认
    assert admin.create_connection(OWNER, "claude-code", ["read", "admin"], "public", confirm=True)["via"] == "public"
    with pytest.raises(InvalidInput):
        admin.create_connection(OWNER, "kiro", ["read"], "public", name="bad name!")


def test_device_tokens_cannot_be_rotated(rt: Runtime) -> None:
    pairing = rt.store.start_pairing("aa:bb:cc:dd:ee:ff", "c1")
    device = rt.store.approve_device(pairing.code)
    assert device is not None
    with pytest.raises(InvalidInput, match="配对"):
        make_admin(rt).rotate_connection(OWNER, device.name)


def test_legacy_add_token_still_works(rt: Runtime) -> None:
    r = make_admin(rt).add_token(OWNER, "claude", ["read", "write"])
    assert r["name"] == "claude" and r["clients"]["claude-code"]["command"] and "mcpServers" in r["mcp_stdio"]


# ---- 管理 Agent 的限制(需求 25.6) ----


def test_agent_limits(rt: Runtime) -> None:
    admin = make_admin(rt)
    mine = admin.create_connection(AGENT, "codex", ["read", "write"], "local")
    assert mine["name"] == "codex"
    with pytest.raises(OwnerOnly):
        admin.create_connection(AGENT, "kiro", ["read", "admin"], "local")  # 不能授予管理权限
    weak = Principal("weak", frozenset({"read", "admin"}))
    with pytest.raises(PermissionDenied):
        admin.create_connection(weak, "kiro", ["read", "write"], "local")  # 不能超过自己的权限
    admin.create_connection(OWNER, "kiro", ["read"], "local")
    assert [c["name"] for c in admin.list_connections(AGENT)] == ["codex"]  # 只看得到自己创建的
    with pytest.raises(PermissionDenied):
        admin.revoke_connection(AGENT, "kiro")
    with pytest.raises(PermissionDenied):
        admin.rotate_connection(AGENT, "kiro")
    with pytest.raises(OwnerOnly):
        admin.update_connection(AGENT, "codex", ["read", "admin"])
    admin.update_connection(AGENT, "codex", ["read"])
    assert admin.rotate_connection(AGENT, "codex")["name"] == "codex"
    admin.revoke_connection(AGENT, "codex")
    with pytest.raises(PermissionDenied):
        admin.create_connection(Principal("r", frozenset({"read"})), "kiro", ["read"], "local")  # 没有 admin


async def test_mcp_tools(rt: Runtime) -> None:
    admin = make_admin(rt)
    mcp = build_mcp(rt.service, rt.store.verify_token, AGENT, admin=admin)
    async with Client(mcp) as client:
        opts = await client.call_tool("get_connection_options", {"client": "kiro"})
        assert not opts.is_error and "local" in opts.content[0].text
        made = await client.call_tool("create_connection", {"client": "claude-code", "scopes": ["read", "write"]})
        assert not made.is_error, made.content
        info = json.loads(made.content[0].text)
        assert info["setup"]["command"].startswith("claude mcp add") and info["prompt"]["zh"]
        listed = await client.call_tool("list_connections", {})
        assert "claude-code" in listed.content[0].text
        bad = await client.call_tool("create_connection", {"client": "kiro", "scopes": ["admin"]})
        assert bad.is_error
        assert not (await client.call_tool("revoke_connection", {"name": "claude-code"})).is_error


def test_rest_endpoints(rt: Runtime) -> None:
    rt.admin = make_admin(rt)
    c = TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 5000))
    opts = c.get("/api/admin/connections/options?client=kiro").json()["options"]
    assert opts[0]["via"] == "local"
    r = c.post("/api/admin/connections", json={"client": "kiro", "scopes": ["read"], "via": "local"}, headers=W)
    assert r.status_code == 200, r.text
    assert c.get("/api/admin/tokens").json()["items"][0]["client"] == "kiro"
    assert c.post("/api/admin/connections/update", json={"name": "kiro", "scopes": ["read", "write"]}, headers=W).status_code == 200
    assert c.post("/api/admin/connections/rotate", json={"name": "kiro"}, headers=W).json()["token"].startswith("lk_")
    assert c.post("/api/admin/connections/revoke", json={"name": "kiro"}, headers=W).status_code == 200
    assert c.post("/api/admin/connections", json={"client": "kiro", "scopes": "read"}, headers=W).status_code == 400


def test_history_backfill_days_on_create_and_edit(rt: Runtime) -> None:
    rt.admin = make_admin(rt)
    c = TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 5000))
    response = c.post("/api/admin/connections", headers=W, json={
        "client": "kiro", "scopes": ["work:write"], "via": "local",
        "sync_policy": {"history_backfill_days": 90},
    })
    assert response.status_code == 200, response.text
    connection = response.json()
    assert connection["sync_config"]["history_backfill_days"] == 90
    principal = rt.store.verify_token(connection["token"])
    policy = rt.service.get_my_permissions(principal, lang="en")
    action, = policy["pending_actions"]
    assert "last 90 days" in action["message"]
    rt.service.ack_sync_status(principal, mode="initial_history_backfill", session_index_complete=True)

    for days, pending in [(90, False), (45, True)]:
        response = c.post("/api/admin/connections/update", headers=W, json={
            "name": "kiro", "sync_policy": {"history_backfill_days": days},
        })
        assert response.status_code == 200, response.text
        config = c.get("/api/admin/connections/detail?name=kiro").json()["sync_config"]
        assert config["history_backfill_days"] == days
        assert config["initial_history_backfill_required"] is pending
    action, = rt.service.get_my_permissions(principal, lang="en")["pending_actions"]
    assert "last 45 days" in action["message"]
    assert c.post("/api/admin/connections/update", headers=W, json={
        "name": "kiro", "sync_policy": {"history_backfill_days": True},
    }).status_code == 400


def test_owner_display_name_keeps_mcp_identity_and_policy(rt):
    admin = make_admin(rt)
    conn = admin.create_connection(OWNER, "workbuddy", ["work:write"], "local")
    name = conn["name"]
    before = rt.store.verify_token(conn["token"])
    sync = rt.store.get_sync_config(name)
    grant = next(g for g in admin.list_agent_grants(OWNER)["items"] if g["name"] == name)
    admin.update_connection(OWNER, name, display_name=" 办公电脑 ", grant_version=grant["version"])
    item = next(t for t in admin.list_tokens(OWNER) if t["name"] == name)
    assert item["display_name"] == "办公电脑"
    after = rt.store.verify_token(conn["token"])
    assert after == before and after.token_id == before.token_id
    assert rt.store.get_sync_config(name) == sync
    assert admin.get_connection_detail(OWNER, name)["generated_prompt"] == conn["generated_prompt"]
    with pytest.raises(OwnerOnly):
        admin.update_connection(Principal("manager", frozenset({"admin"})), name, display_name="test")
    for invalid in ("   ", "x" * 41, "a\nb"):
        with pytest.raises(InvalidInput):
            admin.update_connection(OWNER, name, display_name=invalid)
    admin.update_connection(OWNER, name, display_name="家用电脑", scopes=["memory:write"])
    assert rt.store.verify_token(conn["token"]).scopes == frozenset({"memory:write"})
    assert next(t for t in admin.list_tokens(OWNER) if t["name"] == name)["display_name"] == "家用电脑"


def test_display_names_reusable_after_deletion_without_reusing_history(rt):
    admin = make_admin(rt)
    args = (OWNER, "other", ["work:write"])
    first = admin.create_connection(*args, name="desk", display_name="办公室 A")
    for bad in ("办公室 a", " 办公室 Ａ ", "ＬＯＣＫＥＴ", "web", "mic", "voice", "DESK"):
        with pytest.raises(InvalidInput):
            admin.create_connection(*args, name="another", display_name=bad)
    second = admin.create_connection(*args, name="other-device", display_name="家用")
    with pytest.raises(InvalidInput):
        admin.update_connection(OWNER, second["name"], display_name="办公室 A", scopes=["read"])
    assert rt.store.verify_token(second["token"]).scopes == {"work:write"}
    with pytest.raises(InvalidInput):
        rt.store.issue_desktop_recorder_config(platform="windows", name="DESK", via="local", base="",
                                                console=False, require_token=True, created_by="owner")
    items = [{"type": "progress", "statement": "完成设计", "event_at": "2026-01-01"}]

    def report(conn):
        return rt.service.context.report(rt.store.verify_token(conn["token"]), items=items)["material_id"]

    mid = report(first)
    admin.update_connection(OWNER, "desk", display_name="工位")
    assert report(first) == mid
    admin.revoke_connection(OWNER, "desk")
    new = admin.create_connection(*args, name="desk", display_name="工位")
    assert new["name"] != first["name"] and rt.store.verify_token(first["token"]) is None
    new_mid = report(new)
    assert new_mid != mid
    rows = rt.store._query("SELECT source_id,label FROM ctx_material_sources ORDER BY material_id")
    assert len(rows) == 2 and rows[0]["source_id"] != rows[1]["source_id"]
    assert [r["label"] for r in rows] == ["办公室 A", "工位"]


def test_builtin_names_and_incompatible_sources(rt):
    for key in ("web", "locket", "mic", "voice", "owner", "recorder-local-macos"):
        assert rt.store.free_token_name(key, mcp=True) != key
    src = rt.store.ensure_source("web", "system")
    with pytest.raises(InvalidInput):
        rt.store.ensure_source("web", "agent")
    assert rt.store.ensure_source("web", "system") == src

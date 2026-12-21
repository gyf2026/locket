"""v11 管理后台接口与权限校验测试:接入同步策略、细粒度权限、项目整理/合并、结构化画像。"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from locket_server.admin import OWNER, AdminService, OwnerOnly
from locket_server.app import Runtime, build_runtime, create_app
from locket_server.asr import FakeASR
from locket_server.config import load_config
from locket_server.llm import FakeChatClient
from locket_server.service import InvalidInput, PermissionDenied
from locket_server.store import Principal, Store
from locket_server.timeutil import utcnow

W = {"X-Locket-Admin": "1"}
T0 = datetime(2026, 12, 7, 2, 0, tzinfo=UTC)
T1 = datetime(2026, 12, 7, 6, 0, tzinfo=UTC)
T2 = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)


class FakeTailscale:
    def __init__(self, mode: str = "funnel") -> None:
        self.mode = mode

    def status(self, port: int) -> dict[str, object]:
        return {"installed": True, "running": True, "mode": self.mode, "url": "https://mac.tailnet.ts.net:8443"}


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
    runtime.admin = AdminService(runtime.store, runtime, tailscale=FakeTailscale())  # type: ignore[arg-type]
    yield runtime
    runtime.store.close()


def local(rt: Runtime) -> TestClient:
    return TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 1))


def remote(rt: Runtime) -> TestClient:
    return TestClient(create_app(rt), base_url="http://192.168.1.5:8765", client=("192.168.1.9", 1))


# ---- 1. 细粒度权限与 delete:any 约束 ----


def test_delete_any_requires_admin_and_owner_only(rt: Runtime) -> None:
    admin = rt.admin
    assert admin is not None

    # 即使是本人，缺少 admin 也不能授予 delete:any
    with pytest.raises(InvalidInput, match="admin"):
        admin.create_connection(OWNER, "kiro", ["work:read", "delete:any"], "local")

    admin.require_access_authentication(OWNER)
    # 本人带 admin + delete:any 在公网需要 confirm
    with pytest.raises(InvalidInput, match="确认"):
        admin.create_connection(OWNER, "claude-code", ["work:read", "admin", "delete:any"], "public")
    ok = admin.create_connection(OWNER, "claude-code", ["work:read", "admin", "delete:any"], "public", confirm=True)
    assert "delete:any" in ok["scopes"]

    # 非 owner 的 admin Agent 不能授予 admin 或 delete:any
    agent = Principal("mgr-agent", frozenset({"read", "write", "delete", "admin"}))
    with pytest.raises(OwnerOnly):
        admin.create_connection(agent, "kiro", ["work:read", "admin", "delete:any"], "local")

    # 展开权限校验: 仅持有 read + admin 的 Agent 可以授予 work:read，不能授予 work:write
    read_admin = Principal("read-admin", frozenset({"read", "admin"}))
    sub = admin.create_connection(read_admin, "codex", ["work:read", "profile:read"], "local")
    assert set(sub["scopes"]) == {"profile:read", "work:read"}
    with pytest.raises(PermissionDenied):
        admin.create_connection(read_admin, "codex", ["work:write"], "local")

    # 仅持有 work:read + admin 的 Agent 不能授予聚合 read
    narrow_admin = Principal("narrow", frozenset({"work:read", "admin"}))
    with pytest.raises(PermissionDenied):
        admin.create_connection(narrow_admin, "codex", ["read"], "local")


# ---- 2. 接入详情、同步策略、无旋转更新提示词与预览 ----


def test_connection_detail_sync_policy_and_update_without_rotation(rt: Runtime) -> None:
    c = local(rt)
    created = c.post(
        "/api/admin/connections",
        json={
            "client": "claude-code",
            "name": "cc-main",
            "via": "local",
            "scopes": ["profile:read", "profile:write", "work:read", "work:write", "delete:own"],
            "sync_policy": {
                "sync_on_turn": True,
                "sync_scheduled": True,
                "schedule_times": ["12:00", "18:30"],
                "sync_profile_auto": True,
            },
        },
        headers=W,
    )
    assert created.status_code == 200, created.text
    data = created.json()
    token = data["token"]
    assert data["sync_config"]["sync_on_turn"] is True
    assert data["sync_config"]["schedule_times"] == ["12:00", "18:30"]
    assert data["sync_config"]["client_sync_state"] == "awaiting_client"
    assert data["generated_prompt"]["zh"] and data["prompt"]["zh"] == data["generated_prompt"]["zh"]
    for text in (data["generated_prompt"]["zh"], data["generated_prompt"]["en"]):
        assert data["mcp_http"] in text
        assert "LOCKET_TOKEN" in text
        assert token not in text

    # list_connections 包含 sync_config
    listed = c.get("/api/admin/tokens").json()["items"]
    cc_item = next(x for x in listed if x["name"] == "cc-main")
    assert cc_item["sync_config"]["sync_scheduled"] is True

    # detail 可在不轮换令牌的情况下读取配置和提示词
    detail = c.get("/api/admin/connections/detail?name=cc-main")
    assert detail.status_code == 200
    djson = detail.json()
    assert djson["name"] == "cc-main"
    assert djson["url"] == data["mcp_http"]
    assert djson["llm_is_cloud"] is False
    assert djson["sync_config"]["sync_profile_auto"] is True
    assert djson["url"] in djson["generated_prompt"]["zh"] and token not in djson["generated_prompt"]["zh"]
    assert djson["url"] in djson["generated_prompt"]["en"] and token not in djson["generated_prompt"]["en"]

    # 无旋转修改权限与自定义提示词，原 token 依然有效且权限立即更新
    updated = c.post(
        "/api/admin/connections/update",
        json={
            "name": "cc-main",
            "scopes": ["work:read", "work:write"],
            "sync_policy": {"sync_on_turn": False, "sync_scheduled": True, "schedule_times": ["9:00", "21:00"]},
            "custom_prompt": {"zh": "仅使用中文自定义提示词"},
        },
        headers=W,
    )
    assert updated.status_code == 200, updated.text
    ujson = updated.json()
    assert ujson["scopes"] == ["work:read", "work:write"]
    assert ujson["sync_config"]["schedule_times"] == ["09:00", "21:00"]
    assert ujson["prompt"]["zh"] == "仅使用中文自定义提示词"
    assert ujson["prompt"]["en"] == ujson["generated_prompt"]["en"]
    assert data["mcp_http"] in ujson["generated_prompt"]["en"] and token not in ujson["generated_prompt"]["en"]
    assert "`profile:write`" not in ujson["generated_prompt"]["en"]
    assert "`work:write`" not in ujson["generated_prompt"]["en"]
    assert "`get_my_permissions`" in ujson["generated_prompt"]["en"]
    assert "`_locket_update`" in ujson["generated_prompt"]["en"]

    verified = rt.store.verify_token(token)
    assert verified is not None and verified.scopes == {"work:read", "work:write"}

    # 清空 custom_prompt 恢复默认模板
    restored = c.post(
        "/api/admin/connections/update",
        json={"name": "cc-main", "custom_prompt": {"zh": ""}},
        headers=W,
    ).json()
    assert restored["prompt"]["zh"] == restored["generated_prompt"]["zh"]

    # 实时预览接口
    preview = c.post(
        "/api/admin/connections/preview_prompt",
        json={
            "scopes": ["transcript:read"],
            "sync_policy": {"sync_on_turn": True},
            "client": "claude-code",
            "via": "local",
            "name": "cc-main",
        },
        headers=W,
    )
    assert preview.status_code == 200 and set(preview.json()) == {"zh", "en"}
    pjson = preview.json()
    assert data["mcp_http"] in pjson["zh"] and data["mcp_http"] in pjson["en"]
    assert "安全输入" in pjson["zh"] and "secure input" in pjson["en"]
    assert "`principal` is `cc-main`" in pjson["en"]
    assert pjson == ujson["generated_prompt"]
    for text in pjson.values():
        assert "known_policy_version" in text and "pending_actions" in text
        assert "transcript:read" not in text and "sync_on_turn" not in text

    # 轮换令牌后的提示词也不包含真实令牌
    rotated = c.post("/api/admin/connections/rotate", json={"name": "cc-main"}, headers=W)
    assert rotated.status_code == 200
    rjson = rotated.json()
    assert rjson["token"] != token
    assert rjson["mcp_http"] in rjson["prompt"]["zh"]
    assert rjson["token"] not in rjson["prompt"]["zh"] and rjson["token"] not in rjson["prompt"]["en"]


# ---- 3. 工作项目管理、LLM 整理与合并建议 REST 接口 ----


def test_projects_and_merge_suggestions_rest(rt: Runtime) -> None:
    p1 = rt.store.add_work_update(
        source_name="claude-code",
        project="Locket-Server",
        repo="git@github.com:u/locket.git",
        summary="完成了管理后台 API",
        stage="implementing",
        goal="发布 v11",
        occurred_at=T0,
        ingested_at=T0,
    )
    p2 = rt.store.add_work_update(
        source_name="cursor",
        project="Locket",
        summary="补齐了前端样式",
        occurred_at=T1,
        ingested_at=T1,
    )
    rt.store.upsert_profile_fact(
        category="constraint",
        fact_key="no_auto_merge",
        statement="不能自动合并项目",
        source_name="owner",
        scope_project_id=p1["project_id"],
        is_owner=True,
    )
    c = local(rt)

    # 未配置 LLM 时 /projects/organize 返回 llm_enabled=False
    no_llm = c.post("/api/admin/projects/organize", json={}, headers=W)
    assert no_llm.status_code == 200 and no_llm.json() == {"organized": 0, "suggestions_created": 0, "llm_enabled": False}

    # 配置 FakeChatClient 后运行 /projects/organize
    assert rt.work_organizer is not None
    rt.work_organizer.chat = FakeChatClient([
        json.dumps({"current_summary": "后端 API 已就绪。", "conflicts": []}, ensure_ascii=False),
        json.dumps({"current_summary": "前端样式已补齐。", "conflicts": []}, ensure_ascii=False),
        json.dumps(
            {
                "suggestions": [
                    {
                        "source_id": p2["project_id"],
                        "target_id": p1["project_id"],
                        "confidence": 0.92,
                        "reason": "同一产品前后端",
                    }
                ]
            },
            ensure_ascii=False,
        ),
    ])
    org = c.post("/api/admin/projects/organize", json={}, headers=W)
    assert org.status_code == 200
    assert org.json()["organized"] == 2 and org.json()["suggestions_created"] == 1

    # 列表与详情
    proj_list = c.get("/api/admin/projects?status=active").json()
    assert len(proj_list["items"]) == 2 and proj_list["pending_suggestions_count"] == 1

    detail = c.get(f"/api/admin/projects/detail?id={p1['project_id']}").json()
    assert detail["project"]["current_summary"] == "后端 API 已就绪。"
    assert len(detail["updates"]) == 1 and len(detail["facts"]) == 1

    # 用户编辑项目字段
    upd = c.post(
        "/api/admin/projects/update",
        json={"id": p1["project_id"], "stage": "testing", "where_to_resume": "server/tests"},
        headers=W,
    )
    assert upd.status_code == 200 and upd.json()["project"]["stage"] == "testing"

    # 查看并接受合并建议
    sug_list = c.get("/api/admin/projects/merge_suggestions?status=pending").json()["items"]
    assert len(sug_list) == 1
    resolved = c.post(
        "/api/admin/projects/merge_suggestions/resolve",
        json={"id": sug_list[0]["id"], "action": "accept"},
        headers=W,
    )
    assert resolved.status_code == 200 and resolved.json()["status"] == "accepted"
    assert len(c.get("/api/admin/projects").json()["items"]) == 1

    # 手动合并接口
    p3 = rt.store.add_work_update(
        source_name="codex",
        project="Extra",
        summary="额外分支",
        occurred_at=T2,
        ingested_at=T2,
    )
    merged = c.post(
        "/api/admin/projects/merge",
        json={"source_id": p3["project_id"], "target_id": resolved.json()["project"]["id"]},
        headers=W,
    )
    assert merged.status_code == 200
    assert len(c.get("/api/admin/projects").json()["items"]) == 1


# ---- 4. 结构化用户画像与冲突解决 REST 接口 ----


def test_profile_facts_rest_and_owner_protection(rt: Runtime) -> None:
    c = local(rt)
    rc = remote(rt)
    agent_token = rt.store.add_token("cursor-mgr", ["profile:read", "profile:write", "admin"])
    agent_headers = {"Authorization": f"Bearer {agent_token}", **W}

    # Owner 录入一条偏好（自动 verified_by_owner=True）
    owner_res = c.post(
        "/api/admin/profile/facts/upsert",
        json={"category": "preference", "fact_key": "reply_lang", "statement": "用中文沟通"},
        headers=W,
    )
    assert owner_res.status_code == 200
    fact_id = owner_res.json()["fact"]["id"]
    assert owner_res.json()["fact"]["verified_by_owner"] is True

    # 非 owner admin 令牌上报同 fact_key 冲突偏好 -> status=conflict，不覆盖 owner 记录
    conflict_res = rc.post(
        "/api/admin/profile/facts/upsert",
        json={"category": "preference", "fact_key": "reply_lang", "statement": "只用英文沟通"},
        headers=agent_headers,
    )
    assert conflict_res.status_code == 200
    assert conflict_res.json()["status"] == "conflict"
    conflict_id = conflict_res.json()["fact"]["id"]

    listed = c.get("/api/admin/profile/facts?category=preference").json()
    assert len(listed["items"]) == 1 and listed["items"][0]["statement"] == "用中文沟通"
    assert len(listed["conflicts"]) == 1 and listed["conflicts"][0]["id"] == conflict_id

    # 解决冲突: accept_incoming
    resolved = c.post(
        "/api/admin/profile/facts/resolve_conflict",
        json={"conflict_id": conflict_id, "action": "accept_incoming"},
        headers=W,
    )
    assert resolved.status_code == 200 and resolved.json()["status"] == "accepted_incoming"
    assert c.get("/api/admin/profile/facts?category=preference").json()["items"][0]["statement"] == "只用英文沟通"

    # 取消锁定再重新锁定
    unverified = c.post("/api/admin/profile/facts/verify", json={"id": conflict_id, "verified": False}, headers=W)
    assert unverified.status_code == 200 and unverified.json()["fact"]["verified_by_owner"] is False

    # 删除事实
    deleted = c.post("/api/admin/profile/facts/delete", json={"id": fact_id}, headers=W)
    assert deleted.status_code == 200 and deleted.json()["deleted"] is True


def test_board_alias_and_reverse_merge_undo_preserve_agent_identity(rt: Runtime) -> None:
    store = rt.store
    first = store.add_work_update(
        source_name="codex-mac", project="第一项目", path="/Users/test/project",
        summary="第一阶段完成", occurred_at=T0, ingested_at=T0,
    )
    second = store.add_work_update(
        source_name="cursor-windows", project="第二项目", path="D:\\Projects\\other",
        summary="等待 Windows 构建", occurred_at=T1, ingested_at=T1, topics=["保留标签"],
    )
    a, b = first["project_id"], second["project_id"]
    c = local(rt)
    assert c.post("/api/admin/projects/update", json={"id": a, "display_name": "看板名"}, headers=W).status_code == 200
    assert c.get("/api/admin/projects?q=看板名").json()["items"][0]["id"] == a
    assert store.find_project(project="看板名") is None
    assert store.find_project(project="第一项目")["id"] == a
    assert store.save_merge_suggestion(a, b, 0.95, "相似项目")
    suggestion = store.list_merge_suggestions()[0]
    merged = c.post("/api/admin/projects/merge_suggestions/resolve", json={
        "id": suggestion["id"], "action": "accept", "target_id": a,
    }, headers=W)
    assert merged.json()["project"]["id"] == a
    backfill = store.add_work_update(
        source_name="cursor-windows", project="第二项目", summary="收到签名包", occurred_at=T2, ingested_at=T2,
    )
    assert backfill["project_id"] == a
    assert {item["name"] for item in c.get("/api/tags").json()["topics"]} == {"第一项目", "保留标签"}
    assert len(c.get("/api/admin/search?topic=第一项目").json()["items"]) == 3
    assert store.get_items([second["memory_id"]])[0].tags["topic"] == ["保留标签", "第一项目"]
    detail = c.get(f"/api/admin/projects/detail?id={a}").json()
    assert detail["project"]["devices"] == ["Windows", "macOS"]
    assert detail["project"]["sources"] == ["codex-mac", "cursor-windows"]
    assert detail["project"]["origins"] == [
        {"device": "Windows", "sources": ["cursor-windows"]},
        {"device": "macOS", "sources": ["codex-mac"]},
    ]
    history = c.get("/api/admin/projects/merges").json()["items"]
    assert history[0]["source_id"] == b and history[0]["can_undo"]
    undone = c.post("/api/admin/projects/merges/undo", json={"id": history[0]["id"]}, headers=W)
    assert undone.json()["undone_at"]
    assert [row["id"] for row in store.list_project_updates(b)] == [backfill["update_id"], second["update_id"]]
    assert [row["id"] for row in store.list_project_updates(a)] == [first["update_id"]]
    assert store.get_items([backfill["memory_id"]])[0].tags["topic"] == ["第二项目"]


def test_topic_delete_modes_and_preview(rt: Runtime) -> None:
    store = rt.store
    source = store.ensure_source("notes", "system")
    preserved = store.add_memory(source, "observation", "第一句。第二句。", tags={"topic": ["Alpha", "Beta"]})
    removed = store.add_memory(source, "observation", "另一条记忆。", tags={"topic": ["Beta", "Gamma"]})
    c = local(rt)
    topics = {entry["name"]: entry for entry in c.get("/api/tags").json()["topics"]}
    assert topics["Alpha"]["summary"] == "第一句。"
    label_only = c.post("/api/admin/topics/delete", json={"name": "alpha", "action": "topic"}, headers=W)
    assert label_only.json() == {"tags": 1, "memories": 0}
    assert store.get_items([f"m:{preserved}"])[0].tags == {"topic": ["Beta"]}
    trash = c.post("/api/admin/topics/delete", json={"name": "Gamma", "action": "memories"}, headers=W)
    assert trash.json() == {"tags": 1, "memories": 1}
    assert store.get_items([f"m:{removed}"]) == []
    assert [item["count"] for item in c.get("/api/tags").json()["topics"]] == [1]
    assert store.list_trash()["total"] == 1



def test_project_cards_use_latest_event_and_group_recorded_sources_by_device(rt: Runtime) -> None:
    rt.store.add_work_update(
        source_name="codex-Mac", project="跨端项目", path="C:\\Projects\\demo",
        summary="已完成 Windows 构建", occurred_at=T2, ingested_at=T2,
    )
    rt.store.add_work_update(
        source_name="manual-note", project="跨端项目", summary="补录以前的设计决定",
        occurred_at=T1, ingested_at=T2 + timedelta(hours=1),
    )
    client = local(rt)
    project, = client.get("/api/admin/projects").json()["items"]
    assert project["latest_summary"] == "已完成 Windows 构建"
    assert [item["id"] for item in client.get("/api/admin/projects", params={"q": "已完成 Windows"}).json()["items"]] == [project["id"]]
    assert project["origins"] == [
        {"device": "Windows", "sources": ["codex-Mac"]},
        {"device": "", "sources": ["manual-note"]},
    ]


def test_recorder_local_and_remote_config_and_upload(rt: Runtime) -> None:
    c = local(rt)
    r = remote(rt)
    config_path = "/api/admin/desktop/config"
    recording_path = "/api/recordings"
    base = "http://127.0.0.1:8765"
    local_config = c.post(config_path, headers=W, json={"platform": "macos", "base": base}).json()
    assert local_config["mode"] == "local" and local_config["via"] == "local"
    assert local_config["recording_token"].startswith("lk_")
    assert rt.store.verify_token(local_config["recording_token"]).scopes == frozenset({"transcript:write"})  # type: ignore[union-attr]
    assert c.get(recording_path + "/status", headers={"Authorization": f"Bearer {local_config['recording_token']}"}).json()["ready"] is True
    assert c.post("/api/admin/desktop/revoke", json={"name": local_config["name"]}, headers=W).status_code == 200
    assert r.get(recording_path + "/status").status_code == 401
    assert c.get(recording_path + "/status", headers={"X-Forwarded-For": "203.0.113.4"}).status_code == 401

    owner_token = rt.store.add_token("recorder-test-owner", ["owner"], allow_owner=True)
    owner_headers = W | {"Authorization": f"Bearer {owner_token}"}
    assert c.post("/api/admin/access/require_token", json={}, headers=owner_headers).status_code == 200
    assert c.get(recording_path + "/status").status_code == 401
    public = "https://example.test:8443"
    assert c.post("/api/admin/access/public_url", json={"url": public}, headers=owner_headers).status_code == 200
    config_result = c.post(config_path, headers=owner_headers, json={
        "platform": "windows", "base": public, "console": True, "name": "home",
    })
    assert config_result.headers["Cache-Control"] == "no-store"
    config = config_result.json()
    assert config["mode"] == "remote" and config["server"] == public
    upload_token = config["recording_token"]
    console_token = config["console_token"]
    assert rt.store.verify_token(upload_token).scopes == frozenset({"transcript:write"})
    assert frozenset({"owner"}) <= rt.store.verify_token(console_token).scopes
    assert r.get("/api/admin/tokens", headers={"Authorization": f"Bearer {console_token}"}).status_code == 200
    assert r.get(recording_path + "/status", headers={"Authorization": f"Bearer {console_token}"}).status_code == 403

    headers = {
        "Authorization": f"Bearer {upload_token}", "Recording-Id": "0123456789abcdef01234567",
        "Recorded-At-Ms": "1767225600000",
    }
    assert r.post(recording_path, content=bytes(32000), headers=headers).status_code == 204
    assert r.post(recording_path, content=bytes(32000), headers=headers).status_code == 204
    assert r.post(recording_path, content=bytes(32002), headers=headers).status_code == 409
    assert c.post("/api/admin/desktop/revoke", json={"name": config["name"]}, headers=owner_headers).status_code == 200
    assert r.get(recording_path + "/status", headers=headers).status_code == 401
    assert not rt.store.verify_token(console_token)


def test_windows_installer_redirects_to_official_release(rt: Runtime) -> None:
    filename = "recorder-locket-windows-x64-setup.exe"
    response = local(rt).get(f"/downloads/{filename}", follow_redirects=False)
    if response.status_code == 200:
        assert response.headers["Content-Type"] == "application/octet-stream"
        assert filename in response.headers["Content-Disposition"]
    else:
        assert response.status_code == 307
        assert response.headers["Location"] == f"https://github.com/gyf2026/locket-memory/releases/latest/download/{filename}"
    assert local(rt).get("/downloads/arbitrary.exe").status_code == 404

    for asset in ("recorder-locket-app.asar", "recorder-locket-manifest.json", "install-recorder.sh", "install-recorder.ps1"):
        r_asset = local(rt).get(f"/downloads/{asset}", follow_redirects=False)
        assert r_asset.status_code in {200, 307}

    # When mirror is configured and local file is missing, redirect uses the configured mirror
    from dataclasses import replace

    rt.cfg = replace(rt.cfg, updates=replace(rt.cfg.updates, mirror="https://ghfast.top"))
    mirror_resp = local(rt).get("/downloads/recorder-locket-linux-x64.tar.gz", follow_redirects=False)
    if mirror_resp.status_code == 307:
        assert mirror_resp.headers["Location"] == (
            "https://ghfast.top/https://github.com/gyf2026/locket-memory/releases/latest/download/recorder-locket-linux-x64.tar.gz"
        )


def test_mic_handoff_requires_direct_local_requests(rt: Runtime) -> None:
    path = "/api/recordings/local-mic/" + "a" * 32
    headers = {"X-Locket-Recorder": "1"}
    c = local(rt)
    # A loopback Host alone is not enough. The peer must also be local.
    assert remote(rt).post(path, headers=headers | {"Host": "localhost:8765"}).status_code == 403
    assert c.post(path, headers=headers | {"X-Forwarded-For": "203.0.113.4"}).status_code == 403
    assert c.post(path, headers=headers | {"Origin": "http://localhost:8765"}).status_code == 403
    assert c.post(path).status_code == 403
    assert c.post(path + "x", headers=headers).status_code == 400
    assert c.post(path, headers=headers).status_code == 204
    assert c.delete(path, headers=headers).status_code == 204


def test_existing_merge_gains_topic_rewrites_on_upgrade(rt: Runtime) -> None:
    store = rt.store
    x = store.add_work_update(source_name="codex", project="合并前", summary="已开始")
    y = store.add_work_update(source_name="codex", project="保留项目", summary="将继续")
    store.merge_projects(x["project_id"], y["project_id"])
    merge_id = store.list_project_merges()[0]["id"]
    mem = int(x["memory_id"][2:])
    # Model a database saved by v1.0.1, where project IDs moved but topic tags did not.
    with store._tx() as conn:
        conn.execute("UPDATE memory_tags SET value = '合并前' WHERE memory_id = ? AND type = 'topic'", (mem,))
        conn.execute("DROP TABLE project_topic_rewrites")
        conn.execute("PRAGMA user_version = 14")
    upgraded = Store(rt.cfg.db_path, rt.cfg.audio_dir)
    try:
        assert upgraded.get_items([x["memory_id"]])[0].tags["topic"] == ["保留项目"]
        upgraded.undo_project_merge(merge_id)
        assert upgraded.get_items([x["memory_id"]])[0].tags["topic"] == ["合并前"]
    finally:
        upgraded.close()


def test_enable_access_protection_is_local_only_and_idempotent(rt: Runtime) -> None:
    c = local(rt)
    r = remote(rt)
    path = "/api/admin/access/enable_protection"
    # Forwarded/remote requests must never be allowed to mint an owner token.
    assert r.post(path, headers=W).status_code == 403
    assert c.post(path, headers=W | {"X-Forwarded-For": "203.0.113.5"}).status_code == 403

    res = c.post(path, headers=W)
    assert res.status_code == 200
    assert res.headers["Cache-Control"] == "no-store"
    body = res.json()
    owner_token = body["token"]
    assert body["ok"] is True and owner_token.startswith("lk_")
    assert rt.cfg.require_access_token is True
    assert "owner" in rt.store.verify_token(owner_token).scopes  # type: ignore[union-attr]
    # Anonymous local requests are now rejected, and repeat enablement returns 400.
    assert c.get("/api/admin/session").status_code == 401
    assert c.post(path, headers=W | {"Authorization": f"Bearer {owner_token}"}).status_code == 400


def test_phone_recordings_report_pause_and_retry_the_same_clip(rt: Runtime) -> None:
    c = local(rt)
    token = rt.store.add_token("phone-offline", ["transcript:write"], client="phone")
    status_path = "/api/recordings/status?client=phone&capture="
    assert c.get(status_path + "on").headers["X-Locket-Error"] == "recording_unauthorized"
    headers = {
        "Authorization": f"Bearer {token}",
        "Recording-Id": "a" * 24,
    }
    # Use a recent fixture time so the retry still carries the original capture time.
    at = utcnow() - timedelta(seconds=30)
    headers["Recorded-At-Ms"] = str(int(at.timestamp() * 1000))
    status = c.get(status_path + "on", headers=headers)
    assert status.json()["ready"] is True and status.json()["source_name"] == "phone-offline"
    assert any(row["mode"] == "listening" for row in rt.ingest.sources_status() if row["name"] == "phone-offline")

    rt.ingest.set_paused("phone-offline", True)
    content = bytes(3200)
    upload = "/api/recordings?client=phone"
    paused = c.post(upload, headers=headers, content=content)
    assert (paused.status_code, paused.headers["X-Locket-Error"]) == (503, "recording_paused")
    assert c.get(status_path + "on", headers=headers).headers["X-Locket-Error"] == "recording_paused"

    rt.ingest.set_paused("phone-offline", False)
    assert c.get(status_path + "off", headers=headers).status_code == 200
    assert any(row["mode"] == "mic_off" for row in rt.ingest.sources_status() if row["name"] == "phone-offline")
    for _ in range(2):
        assert c.post(upload, headers=headers, content=content).status_code == 204
    started, = rt.store._query("SELECT started_at FROM audio")
    assert abs(datetime.fromisoformat(started[0]).timestamp() - at.timestamp()) < 0.01

    invalid = c.post(upload, headers=headers | {"Recording-Id": "invalid"}, content=content)
    assert (invalid.status_code, invalid.headers["X-Locket-Error"]) == (400, "invalid_recording")
    rt.store.revoke_token("phone-offline")
    assert c.post(upload, headers=headers, content=content).headers["X-Locket-Error"] == "recording_unauthorized"
    expired = c.post("/api/recordings/pair/expired-pairing-secret")
    assert (expired.status_code, expired.headers["X-Locket-Error"]) == (404, "pairing_expired")


def test_desktop_one_time_pairing_link_lifecycle(rt: Runtime) -> None:
    c = local(rt)
    r = remote(rt)
    owner_token = c.post("/api/admin/access/enable_protection", headers=W).json()["token"]
    owner_headers = W | {"Authorization": f"Bearer {owner_token}"}

    public = "https://locket.example:8443"
    assert c.post("/api/admin/access/public_url", json={"url": public}, headers=owner_headers).status_code == 200

    pair_res = c.post("/api/admin/desktop/pair", headers=owner_headers, json={
        "platform": "windows",
        "name": "studio",
        "base": public,
        "console": True,
    })
    assert pair_res.status_code == 200
    assert pair_res.headers["Cache-Control"] == "no-store"
    pair_url = pair_res.json()["url"]
    assert pair_url.startswith(f"{public}/api/recordings/pair/")
    secret = pair_url.rsplit("/", 1)[-1]

    # First claim succeeds (over remote client without admin auth) and returns credentials.
    claim1 = r.post(f"/api/recordings/pair/{secret}")
    assert claim1.status_code == 200
    assert claim1.headers["Cache-Control"] == "no-store"
    cfg = claim1.json()
    assert cfg["format"] == 1 and cfg["mode"] == "remote" and cfg["server"] == public
    assert cfg["name"] == "windows-studio"
    upload_token = cfg["recording_token"]
    console_token = cfg["console_token"]
    assert rt.store.verify_token(upload_token).scopes == frozenset({"transcript:write"})  # type: ignore[union-attr]
    assert frozenset({"owner"}) <= rt.store.verify_token(console_token).scopes  # type: ignore[union-attr]
    listed = r.get("/api/admin/tokens", headers={"Authorization": f"Bearer {console_token}"})
    assert listed.status_code == 200
    assert {item["name"] for item in listed.json()["items"]} >= {cfg["name"], f"{cfg['name']}-ui", "owner"} or len(listed.json()["items"]) >= 2

    # Second claim is strictly rejected (single-use).
    assert r.post(f"/api/recordings/pair/{secret}").status_code == 404
    assert r.post("/api/recordings/pair/invalid-short").status_code == 404

    # Claimed recording token can upload, while console token cannot.
    upload_headers = {
        "Authorization": f"Bearer {upload_token}",
        "Recording-Id": "fedcba987654321001234567",
        "Recorded-At-Ms": "1767225600000",
    }
    assert r.post("/api/recordings", content=bytes(32000), headers=upload_headers).status_code == 204
    assert r.get("/api/recordings/status", headers={"Authorization": f"Bearer {console_token}"}).status_code == 403


@pytest.mark.parametrize("platform", ["windows", "macos"])
def test_protected_local_desktop_link_without_console_access(rt: Runtime, platform: str) -> None:
    c = local(rt)
    owner = c.post("/api/admin/access/enable_protection", headers=W).json()["token"]
    headers = W | {"Authorization": f"Bearer {owner}"}
    access = c.get("/api/admin/access", headers=headers).json()
    base = next(item["url"] for item in access["desktop_bases"] if item["via"] == "local")
    link = c.post("/api/admin/desktop/pair", headers=headers, json={
        "platform": platform, "base": base, "name": "", "console": False,
    }).json()
    assert link["expires_in_minutes"] == 10
    assert link["url"].startswith(f"{base}/api/recordings/pair/")
    assert owner not in link["url"]
    path = link["url"].removeprefix(base)
    config = c.post(path, headers={"X-Locket-Recorder": "1"}).json()
    assert config["mode"] == "local" and config["server"] == base
    assert "console_token" not in config
    principal = rt.store.verify_token(config["recording_token"])
    assert principal and principal.scopes == frozenset({"transcript:write"})
    assert c.post(path).status_code in {404, 409}


def test_local_desktop_pairing_registers_token_heartbeat_and_yields_mic(rt: Runtime) -> None:
    rt.sources.enabled = True
    c = local(rt)
    base = "http://127.0.0.1:8765"

    pair_res = c.post("/api/admin/desktop/pair", headers=W, json={
        "platform": "windows",
        "name": "my-pc",
        "base": base,
        "console": True,
    })
    assert pair_res.status_code == 200
    secret = pair_res.json()["url"].rsplit("/", 1)[-1]

    claimed = c.post(f"/api/recordings/pair/{secret}").json()
    assert claimed["mode"] == "local"
    assert claimed["via"] == "local"
    assert claimed["name"] == "windows-my-pc"
    assert claimed["recording_token"].startswith("lk_")

    # Local pairing immediately hands off the backend's built-in mic to the local desktop client.
    mic = rt.sources.status()
    assert mic["state"] == "local_client"
    assert mic["enabled"] is False
    assert mic["local_client"] == "windows-my-pc"

    # Registered in tokens as local desktop client.
    tok = next(t for t in c.get("/api/admin/tokens").json()["items"] if t["name"] == "windows-my-pc")
    assert tok["via"] == "local" and tok["client"] == "windows" and tok["revoked"] is False

    # Before heartbeat, verified is False; after status check, device is online & test-passed.
    inputs_before = {item["name"]: item for item in c.get("/api/admin/inputs").json()["items"]}
    assert inputs_before["windows-my-pc"]["online"] is False
    assert inputs_before["windows-my-pc"]["verified"] is False
    assert inputs_before["mic"]["state"] == "local_client"

    assert c.get("/api/recordings/status", headers={"Authorization": f"Bearer {claimed['recording_token']}"}).json()["ready"] is True
    inputs_after = {item["name"]: item for item in c.get("/api/admin/inputs").json()["items"]}
    assert inputs_after["windows-my-pc"]["online"] is True
    assert inputs_after["windows-my-pc"]["verified"] is True
    assert inputs_after["windows-my-pc"]["last_contact_at"]
    assert "windows-my-pc" in rt.store.get_recorder_verified_map()

    # Revoking the local desktop client releases the backend mic and clears verification.
    assert c.post("/api/admin/desktop/revoke", headers=W, json={"name": "windows-my-pc"}).status_code == 200
    assert rt.sources.status()["state"] != "local_client"
    assert "windows-my-pc" not in rt.store.get_recorder_verified_map()


def test_phone_pairing_once_cancel_and_expiry(rt):
    c = local(rt)
    def issue(ttl=10):
        return rt.store.create_desktop_pairing_link(platform="phone", name="", base="https://example.org",
            via="remote", console=False, created_by="owner", ttl_minutes=ttl)
    def claim(secret):
        return c.post("/api/recordings/phone", json={"secret": secret})
    secret = issue()
    assert claim(issue(-1)).status_code == 404
    assert rt.admin.cancel_phone(OWNER, secret)["ok"]
    assert claim(secret).status_code == 404
    secret = issue()
    res = claim(secret)
    assert res.status_code == 200 and "console_token" not in res.json()
    assert claim(secret).status_code == 404
    assert rt.store.verify_token(res.json()["recording_token"]).scopes == {"transcript:write"}


def test_search_sources_before_extraction(rt):
    c = local(rt)
    rt.service.context.report(OWNER, text="unprocessed evidence", session_id="test")
    response = c.get("/api/admin/search/sources?q=unprocessed")
    assert response.status_code == 200
    assert response.json()["items"][0]["body"] == "unprocessed evidence"


def test_concurrent_phone_claims_are_exclusive(rt):
    from concurrent.futures import ThreadPoolExecutor
    secret = rt.store.create_desktop_pairing_link(platform="phone", name="", base="https://example.org",
        via="remote", console=False, created_by="owner")
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: rt.store.claim_desktop_pairing_link(secret, phone=True), range(4)))
    assert sum(bool(result) for result in results) == 1


def test_custom_recorder_pairing_upload_and_revocation(rt: Runtime) -> None:
    c = local(rt)
    base = c.get("/api/admin/access").json()["desktop_bases"][0]["url"]
    endpoint = "/api/admin/recorders/pair"
    expired = rt.store.create_desktop_pairing_link(platform="recorder", name="", base=base,
        via="local", console=False, created_by="owner", ttl_minutes=-1)
    assert c.post(f"/api/recordings/pair/{expired}").status_code == 404
    assert c.post(endpoint, headers=W, json={"base": "https://untrusted.invalid"}).status_code == 400
    link = c.post(endpoint, headers=W, json={"base": base, "name": "studio", "console": True}).json()
    assert link["expires_in_minutes"] == 10
    path = link["url"].removeprefix(base)
    assert c.get(path).status_code in (404, 405)
    config = c.post(path).json()
    assert c.post(path).status_code == 404
    assert config["name"] == "recorder-studio" and "console_token" not in config
    token = config["recording_token"]
    assert rt.store.verify_token(token).scopes == {"transcript:write"}
    headers = {"Authorization": f"Bearer {token}", "Recording-Id": "0123456789abcdef01234567",
               "Recorded-At-Ms": "1767225600000"}
    assert c.post(endpoint, headers=W | headers, json={"base": base}).status_code == 403
    assert c.post("/api/recordings", headers=headers, content=bytes(32000)).status_code == 204
    assert c.post("/api/admin/tokens/revoke", headers=W, json={"name": config["name"]}).status_code == 200
    assert c.get("/api/recordings/status", headers=headers).status_code == 401

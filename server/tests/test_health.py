from __future__ import annotations

import asyncio
from contextlib import closing
from types import SimpleNamespace

import pytest

from locket_server import agent_access, health
from locket_server.admin import OWNER, OwnerOnly
from locket_server.app import _every
from locket_server.lifecycle import LazyResource
from locket_server.mcp_server import McpNotifier
from locket_server.service import InvalidInput, PermissionDenied
from locket_server.store import Store
from test_admin_api import isolated, rt  # noqa: F401
from test_mcp_management import call, connect


def observe(store, level, now=1):
    with store._tx() as c:
        health.observe(c, "backup", level, now)


def test_lifecycle_reconnect_and_receipts(rt, monkeypatch):
    store = rt.store
    a = store.verify_token(store.add_token("a", ["system:read"]))
    b = store.verify_token(store.add_token("b", ["system:read"]))
    for i in range(20):
        observe(store, 1, i)
    item, = health.read(store, a)["alerts"]
    assert item["version"] == 1 and item["last_at"] == 19
    monkeypatch.setattr(health.time, "time", lambda: 20)
    health.respond(store, a, item["id"], 1, "snooze", 60)
    with closing(Store(store.db_path, store.audio_dir)) as other:
        assert not health.read(other, a, pending=True)["alerts"]
        assert health.read(other, b, pending=True)["alerts"]
        monkeypatch.setattr(health.time, "time", lambda: 80)
        assert health.read(other, a, pending=True)["alerts"]
        health.respond(other, a, item["id"], 1, "ack", 1)
        assert not health.read(store, a, pending=True)["alerts"]
        observe(store, 2, 81)
        assert health.read(other, a, pending=True)["alerts"][0]["version"] == 2
        with pytest.raises(InvalidInput):
            health.respond(other, a, item["id"], 1, "ack", 1)
        observe(store, 0, 82)
        assert not health.read(other, a)["alerts"]
        assert health.read(other, a, after=2)["alerts"][0]["recovered_at"] == 82
        observe(store, 1, 83)
        first = health.read(other, a, after=0, limit=1)
        assert first["more"] and health.read(other, a, after=first["cursor"])["alerts"][0]["id"] != item["id"]


async def test_active_session_only_and_revoked_delivery(rt):
    delivered = []
    class Session:
        async def send_resource_updated(self, uri):
            delivered.append((self, uri))

    notify = McpNotifier()
    for name in ("a", "b"):
        p = rt.store.verify_token(rt.store.add_token(name, ["system:read"]))
        ctx = SimpleNamespace(session=Session())
        notify.register(ctx, name)
        assert notify.subscribe_health(ctx, p, True)
    observe(rt.store, 1)
    notify.notify_health(rt.store)
    notify.notify_health(rt.store)
    await asyncio.sleep(.05)
    assert delivered == [(ctx.session, "locket://health/current")]
    observe(rt.store, 2)
    notify.notify_health(rt.store)
    rt.store.rotate_token("b")
    await asyncio.sleep(.05)
    assert len(delivered) == 1
    with pytest.raises(PermissionDenied):
        health.read(rt.store, p)


async def test_mcp_access_proof_retry_and_stale_config(rt):
    token = rt.store.add_token("agent", ["admin", "memory:read"], client="codex")
    rt.store.remember_local_mcp_binding("agent")
    assert agent_access.verification(rt.store, "agent")["next"] == "reload_client"
    material = rt.service.context.report(OWNER, text="PRIVATE_BODY")["material_id"]
    with rt.store._tx() as c:
        c.execute("UPDATE ctx_materials SET organize_state='failed' WHERE id=?", (material,))
    observe(rt.store, 2)
    async with connect(rt, token) as client:
        policy = await call(client, "get_my_permissions")
        await call(client, "get_my_permissions", known_policy_version=policy["policy_version"])
        assert agent_access.verification(rt.store, "agent")["confirmed_policy"] == policy["policy_version"]
        settings = await call(client, "get_settings")
        item, = settings["_locket_health"]["alerts"]
        await call(client, "respond_health", alert_id=item["id"], version=item["version"], action="ack")
        assert "_locket_health" not in await call(client, "get_settings")
        args = dict(summarize_interval_minutes=37, expected_version=settings["settings_version"])
        assert (await call(client, "set_general", **args))["effective"]["summarize_interval_minutes"] == 37
        assert (await client.call_tool("set_general", args)).is_error
        failure, = (await call(client, "list_failed_materials"))["failed_samples"]
        args = dict(material_id=material, operation_id="job", version=failure["version"])
        assert (await call(client, "retry_material", **args))["state"] == "queued"
        assert (await call(client, "retry_material", **args))["replayed"]
        with rt.store._tx() as c:
            c.execute("UPDATE ctx_materials SET organize_state='failed' WHERE id=?", (material,))
        assert (await call(client, "retry_material", operation_id="job"))["state"] == "failed"
        assert (await client.call_tool("retry_material", {**args,"operation_id":"another"})).is_error
        rt.store.rotate_token("agent")
        assert (await client.call_tool("get_health", {})).is_error
        assert not agent_access.verification(rt.store, "agent")["first_success"]
    async with connect(rt, rt.store.add_token("reader", ["read"])) as reader:
        assert (await reader.call_tool("get_health", {})).is_error
        assert "health" not in str(await call(reader, "get_status"))


async def test_independent_tasks_and_write_recovery(rt):
    async def fail():
        raise RuntimeError("PRIVATE")
    async def work():
        pass
    jobs = [asyncio.create_task(_every(60, fn, key, rt.store)) for fn,key in ((fail,"summarize"),(work,"work"))]
    try:
        for _ in range(100):
            if len(health.snapshot(rt.store)["tasks"]) == 2:
                break
            await asyncio.sleep(.01)
        result = health.snapshot(rt.store)
        assert result["tasks"][1]["success_at"] and result["tasks"][0]["failures"] == 1
        assert "PRIVATE" not in str(result)
    finally:
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
    rt.store._conn.execute("PRAGMA query_only=ON")
    with pytest.raises(Exception, match="readonly"):
        rt.store.set_status("test", {})
    assert health.snapshot(rt.store)["storage"]
    rt.store._conn.execute("PRAGMA query_only=OFF")
    health.sample(rt.store, {"pipeline":{"retryable":1}})
    assert any(r["code"] == "storage" and r["recovered_at"] for r in health.snapshot(rt.store, after=0)["alerts"])


def test_owner_preparation_and_idle_release(rt, monkeypatch):
    prep = rt.admin.preparation
    with pytest.raises(OwnerOnly):
        prep.request(rt.store.verify_token(rt.store.add_token("agent", ["admin"])), "start")
    monkeypatch.setattr("locket_server.preparation.in_container", lambda:False)
    plan = prep.request(OWNER, "preview", scenes=["library"])
    assert plan["models"] == [] and not plan["extras"]
    job = prep.request(OWNER, "start", version=plan["version"], scenes=["library"])
    prep.thread.join(5)
    result = prep.request(OWNER, "status", operation_id=job["operation_id"])
    assert result["state"] == "completed"
    assert result["extras"] == plan["extras"] == []
    assert result["removed"] == plan["removed"]
    assert rt.enabled("images")
    r = LazyResource(object)
    with r.use():
        assert not r.release_idle(0)
    assert r.release_idle(0) and not r.loaded


@pytest.mark.parametrize("expected,state", [("unknown","interrupted"),("current","verified")])
def test_update_reconnect_reads_checkpoint(rt, expected, state):
    from locket_server.updater import UpdateManager
    old = rt.updater
    old._begin_operation("all", expected)
    old._set_progress("restarting", "test")
    op = old.detail()["operation"]
    new = UpdateManager(repo_root=old.repo_root, current_version="current", config_fn=lambda:rt.cfg.updates,
                        in_container_fn=lambda:False, store=rt.store)
    new.verify_startup()
    actual = health.snapshot(rt.store)["update_operation"]
    assert actual["operation_id"] == op["operation_id"] and actual["state"] == state
    assert (new.summary()["state"] == "error") == (state == "interrupted")


def test_delivery_dedup_and_snooze(rt, monkeypatch):
    token = rt.store.verify_token(rt.store.add_token("reader", ["system:read"]))
    monkeypatch.setattr(health.time, "time", lambda: 10)
    observe(rt.store, 1)
    alert, = health.delivery(rt.store, token, "tool")["alerts"]
    assert not health.delivery(rt.store, token, "tool")["alerts"]
    health.respond(rt.store, token, alert["id"], alert["version"], "snooze", 60)
    monkeypatch.setattr(health.time, "time", lambda: 71)
    assert health.delivery(rt.store, token, "tool")["alerts"]
    assert not health.delivery(rt.store, token, "tool")["alerts"]


def test_component_cancel_and_resume(rt, monkeypatch):
    import threading
    from locket_server import features
    entered, finish = threading.Event(), threading.Event()
    def install(*args, **kwargs):
        entered.set()
        finish.wait(3)
    monkeypatch.setattr(features, "install", install)
    monkeypatch.setattr(features, "installed", lambda *a,**k:False)
    monkeypatch.setattr("locket_server.preparation.in_container", lambda:False)
    prep = rt.admin.preparation
    plan = prep.request(OWNER, "preview", scenes=["library"])
    args = {"version":plan["version"], "scenes":["library"]}
    job = prep.request(OWNER, "start", **args)
    assert entered.wait(2)
    from locket_server.admin import ConfigOnlyRuntime
    from locket_server.preparation import Preparation
    Preparation(SimpleNamespace(store=rt.store, rt=ConfigOnlyRuntime(rt.cfg)))
    assert rt.store.get_status()["preparation"]["value"]["state"] == "preparing"
    assert prep.request(OWNER, "start", **args)["operation_id"] == job["operation_id"]
    prep.request(OWNER, "cancel", operation_id=job["operation_id"])
    finish.set()
    prep.thread.join(3)
    assert prep.job["state"] == "cancelled" and not rt.enabled("images")
    prep.request(OWNER, "resume", version=plan["version"], operation_id=job["operation_id"])
    prep.thread.join(3)
    assert prep.job["state"] == "completed" and rt.enabled("images")


async def test_http_stdio_health_reconnect(tmp_path):
    import httpx
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client
    from locket_server.app import build_runtime, create_app
    from locket_server.config import load_config
    from test_handoff_transports import BASE, stdio

    path = tmp_path / "locket.toml"
    path.write_text(f'data_dir="{tmp_path.as_posix()}"\n[features]\nscenes=["agent"]\n')
    runtime = build_runtime(load_config(path))
    token = runtime.store.add_token("observer", ["system:read"])
    app = create_app(runtime)
    responses = []

    async def record_status(response):
        responses.append(response.status_code)

    async with app.router.lifespan_context(app), httpx.AsyncClient(
            event_hooks={"response": [record_status]},
            transport=httpx.ASGITransport(app=app), headers={"Authorization":f"Bearer {token}"}
    ) as http, Client(streamable_http_client(f"{BASE}/mcp", http_client=http)) as web:
        with runtime.store._tx() as db:
            health.observe(db, "simulated", 1, 1)
        async with stdio(path, token) as local:
            first = await call(local, "get_health")
            alert, = first["alerts"]
            await call(web, "respond_health", alert_id=alert["id"], version=alert["version"], action="ack")
            assert "_locket_health" not in await call(local, "get_status")
        with runtime.store._tx() as db:
            health.observe(db, "simulated", 2, 2)
        async with stdio(path, token) as local:
            changed = await call(local, "get_health", after=first["cursor"])
            alert, = changed["alerts"]
            assert alert["level"] == 2
            await call(local, "respond_health", alert_id=alert["id"], version=alert["version"], action="ack")
            assert "_locket_health" not in await call(web, "get_status")
            runtime.store.revoke_token("observer")
            from mcp.shared.exceptions import MCPError
            with pytest.raises(MCPError) as denied:
                await web.call_tool("get_health", {})
            assert denied.value.code == -32603 and responses[-1] == 401
            assert (await local.call_tool("get_health", {})).is_error


def test_owner_without_token_id_can_respond_and_retry(rt, monkeypatch):
    from locket_server.store import Principal

    store = rt.store
    observe(store, 2, 10)
    alert, = health.read(store, OWNER)["alerts"]
    monkeypatch.setattr(health.time, "time", lambda: 20)
    health.respond(store, OWNER, alert["id"], alert["version"], "snooze", 60)
    assert not health.read(store, OWNER, pending=True)["alerts"]
    read_item, = health.read(store, OWNER)["alerts"]
    assert read_item["action"] == "snooze"

    monkeypatch.setattr(health.time, "time", lambda: 90)
    assert health.read(store, OWNER, pending=True)["alerts"]
    health.respond(store, OWNER, alert["id"], alert["version"], "ack", 1)
    assert not health.read(store, OWNER, pending=True)["alerts"]

    # Non-owner tokenless synthetic principal must still be rejected.
    synthetic_admin = Principal("fake-admin", frozenset({"admin"}))
    with pytest.raises(PermissionDenied):
        health.respond(store, synthetic_admin, alert["id"], alert["version"], "ack", 1)
    with pytest.raises(PermissionDenied):
        health.retry(store, synthetic_admin, "op-fake", 1, 0)

    material = rt.service.context.report(OWNER, text="owner retry sample")["material_id"]
    with store._tx() as c:
        c.execute("UPDATE ctx_materials SET organize_state='failed' WHERE id=?", (material,))
    failure, = rt.admin.failed_materials(rt.service, OWNER)["failed_samples"]
    first = health.retry(store, OWNER, "owner-op-1", material, failure["version"])
    assert first["state"] == "queued" and first["replayed"] is False
    second = health.retry(store, OWNER, "owner-op-1", material, failure["version"])
    assert second["state"] == "queued" and second["replayed"] is True


@pytest.mark.parametrize("language,model", [("zh", "sensevoice-small-int8"), ("en", "small")])
def test_recommended_scene_download_and_reuse(rt, monkeypatch, language, model):
    from locket_server.asr_models import ModelDownloads
    from locket_server.asr import FakeASR
    from locket_server.embed import SemanticSearch
    from test_admin_api import W, local

    admin = rt.admin
    admin._patch(OWNER, "setup", {"asr.language": language, "features.scenes": ["agent"]})
    monkeypatch.setattr("locket_server.preparation.in_container", lambda: False)
    monkeypatch.setattr("locket_server.features.installed", lambda *a, **k: True)
    rt.asr_factory = lambda c: FakeASR()
    calls = []
    admin._downloads = ModelDownloads(rt.cfg.models_dir, downloader=lambda name, *_: calls.append(name),
                                      is_present=lambda name, _: name in calls)
    rt.semantic = SemanticSearch(rt.store, rt.cfg.models_dir / "embed", True, 0.3,
                                 downloader=lambda *_: calls.append("semantic"), presence=lambda _: "semantic" in calls)

    def speaker(path, url, mirror):
        calls.append("segmentation" if "segmentation" in path.name else "speaker")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"existing")

    monkeypatch.setattr("locket_server.speaker.ensure_model", speaker)
    web = local(rt)
    args = {"scenes": ["meetings", "conversation"], "recommended": True}
    route = "/api/admin/features/prepare"
    plan = web.post(route, headers=W, json={**args, "action": "preview"}).json()
    assert not calls and plan["models"] == [model, "speaker", "semantic"]
    response = web.post(route, headers=W, json={**args, "action": "start", "version": plan["version"]})
    assert response.status_code == 200
    admin.preparation.thread.join(5)
    assert admin.preparation.job["state"] == "completed", admin.preparation.job
    assert rt.cfg.asr.model == model and rt.cfg.asr.language == language and not rt.cfg.mic.enabled
    assert calls == [model, "speaker", "segmentation", "semantic"]
    assert web.post(route, headers=W, json={**args, "action": "preview"}).json()["models"] == []


def test_recommended_scene_honors_disabled_and_custom_settings(rt, monkeypatch):
    from locket_server.asr_models import ModelDownloads
    admin = rt.admin
    monkeypatch.setattr("locket_server.features.installed", lambda *a, **k: True)
    admin._patch(OWNER, "setup", {"speaker.enabled": False, "search.semantic": False,
                                  "features.scenes": ["agent"], "asr.model": "/models/custom"})
    admin._downloads = ModelDownloads(rt.cfg.models_dir, is_present=lambda *_: pytest.fail("should keep custom model"))
    plan = admin.preparation.request(OWNER, "preview", scenes=["meetings"], recommended=True)
    assert "voiceprint" in plan["selected"] and plan["changes"]["speaker.enabled"]
    assert plan["models"] == ["speaker"] and "asr.model" not in plan["changes"]


def test_recommended_scene_failed_asr_retries_only_missing_files(rt, monkeypatch):
    from locket_server.asr_models import ModelDownloads, SENSEVOICE
    from locket_server.asr import FakeASR
    monkeypatch.setattr("locket_server.preparation.in_container", lambda: False)
    monkeypatch.setattr("locket_server.features.installed", lambda *a, **k: True)
    admin = rt.admin
    admin._patch(OWNER, "setup", {"features.scenes": ["agent"], "search.semantic": False})
    rt.asr_factory = lambda c: FakeASR()
    calls = []

    def asr(name, *_):
        calls.append(name)
        if calls.count(name) == 1:
            raise OSError("offline")

    def speaker(path, url, mirror):
        calls.append("segmentation" if "segmentation" in path.name else "speaker")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"voice")

    monkeypatch.setattr("locket_server.speaker.ensure_model", speaker)
    admin._downloads = ModelDownloads(rt.cfg.models_dir, downloader=asr,
                                      is_present=lambda name, _: calls.count(name) > 1)
    setup = admin.preparation
    for attempt in (1, 2):
        args = {"scenes": ["meetings"], "recommended": True}
        plan = setup.request(OWNER, "preview", **args)
        setup.request(OWNER, "start", version=plan["version"], **args)
        setup.thread.join(5)
        if attempt == 1:
            assert setup.job["state"] == "failed" and setup.job["failed_models"] == [SENSEVOICE]
            assert not rt.cfg.asr.model and rt.cfg.features.scenes == ("meetings",)
        else:
            assert setup.job["state"] == "completed" and rt.cfg.asr.model == SENSEVOICE
    assert calls == [SENSEVOICE, "speaker", "segmentation", SENSEVOICE]


def test_new_transcription_waits_for_speaker_model(rt, monkeypatch):
    from locket_server.asr_models import ModelDownloads
    from locket_server.asr import FakeASR
    monkeypatch.setattr("locket_server.preparation.in_container", lambda: False)
    monkeypatch.setattr("locket_server.features.installed", lambda *a, **k: True)
    admin = rt.admin
    admin._patch(OWNER, "setup", {"features.scenes": ["agent"], "search.semantic": False})
    rt.asr_factory = lambda c: FakeASR()
    admin._downloads = ModelDownloads(rt.cfg.models_dir, is_present=lambda *_: True)
    attempts = []

    def speaker(path, url, mirror):
        attempts.append(path)
        if len(attempts) == 1:
            raise OSError("offline")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"voice")

    monkeypatch.setattr("locket_server.speaker.ensure_model", speaker)
    setup = admin.preparation
    for attempt in (1, 2):
        args = {"scenes": ["meetings"], "recommended": True}
        plan = setup.request(OWNER, "preview", **args)
        assert plan["models"] == ["speaker"]
        setup.request(OWNER, "start", version=plan["version"], **args)
        setup.thread.join(5)
        if attempt == 1:
            assert setup.job["failed_models"] == ["speaker"] and not rt.enabled("transcription")
            assert rt.cfg.features.scenes == ("agent",)
        else:
            assert setup.job["state"] == "completed" and rt.enabled("transcription")
            assert rt.ingest.pipeline.labeler is not None


def test_update_cannot_verify_unreadable_console(rt, monkeypatch):
    from locket_server.updater import UpdateManager
    old = rt.updater
    old._begin_operation("all", "current")
    old._set_progress("restarting", "test")
    new = UpdateManager(repo_root=old.repo_root, current_version="current", config_fn=lambda: rt.cfg.updates,
                        in_container_fn=lambda: False, store=rt.store)
    def denied(server):
        raise PermissionError("index.html")
    monkeypatch.setattr("locket_server.updater._check_web", denied)
    assert not new.verify_startup()
    assert health.snapshot(rt.store)["update_operation"]["state"] == "interrupted"

"""Owner provisioning and remote administration using the actual REST and MCP handlers."""
from locket_server.admin import OWNER
from locket_server.permissions import MANAGER_SCOPES
from test_admin_api import W, isolated, local, remote, rt  # noqa: F401
from test_health import observe
from test_mcp_management import call, connect

ROOT = "/api/admin/"


def auth(secret):
    return {**W, "Authorization": "Bearer " + secret}


async def test_explicit_manager_only(rt):
    old = rt.store.add_token("old", ["admin"])
    web, client = local(rt), remote(rt)
    path = ROOT + "connections"
    body = dict(client="kiro", via="local", name="manager", preset="manager")
    assert client.post(path, headers=auth(old), json=body).status_code == 403
    assert web.post(path, headers=W, json={**body, "scopes": []}).status_code == 400
    assert web.post(path, headers=W, json={**body, "via": "public"}).status_code == 400
    created = web.post(path, headers=W, json=body)
    assert created.status_code == 200, created.text
    secret = created.json()["token"]
    assert rt.store.verify_token(old).scopes == {"admin"}
    assert rt.store.verify_token(secret).scopes == MANAGER_SCOPES
    assert "owner" not in MANAGER_SCOPES and {"delete:any", "sensitive:edit", "transcript:read"} <= MANAGER_SCOPES
    async with connect(rt, secret) as mcp:
        tools = (await call(mcp, "get_my_permissions"))["allowed_tools"]
        assert {"get_settings", "search_transcript", "retry_material"} <= set(tools)
        assert web.post(path + "/update", headers=W, json={
            "name": "manager", "scopes": ["work:read"]
        }).status_code == 200
        assert "get_settings" not in (await call(mcp, "get_my_permissions"))["allowed_tools"]
        assert client.get(ROOT+"management", headers=auth(secret)).status_code == 403


def test_remote_diagnosis_and_recovery(rt):
    client = remote(rt)
    secret = rt.store.add_token("ops", MANAGER_SCOPES)
    reader = rt.store.add_token("reader", ["system:read"])
    for route in ("management", "health", "connections/grants", "organize/failures"):
        assert client.get(ROOT+route, headers=auth(reader)).status_code == 403
    client.headers.update(auth(secret))
    assert not client.get(ROOT+"management").json()["owner"]
    assert client.get(ROOT+"connections/grants").status_code == 200
    assert client.post(ROOT+"features/prepare", json={"action":"preview", "scenes":["library"]}).status_code == 200
    for route in ("features/prepare", "update/apply", "update/rollback", "backups/create"):
        assert client.post(ROOT+route, json={"action":"start","confirm":True}).status_code == 403
    observe(rt.store, 2)
    alert, = client.get(ROOT+"health").json()["alerts"]
    args = dict(id=alert["id"], version=alert["version"], action="ack")
    assert client.post(ROOT+"health/respond", json=args).status_code == 200
    assert client.get(ROOT+"health").json()["alerts"][0]["action"] == "ack"
    assert client.get(ROOT+"health?after=-1").status_code == 400
    args = dict(expected_version=client.get(ROOT+"settings").json()["settings_version"],
                summarize_interval_minutes=38)
    result = client.post(ROOT+"general", json=args).json()
    assert result["effective"]["summarize_interval_minutes"] == 38
    assert client.post(ROOT+"general", json=args).status_code == 400
    material = rt.service.context.report(OWNER, text="PRIVATE_BODY")["material_id"]
    with rt.store._tx() as c:
        c.execute("UPDATE ctx_materials SET organize_state='failed',organize_error='PRIVATE' WHERE id=?", (material,))
    result = client.get(ROOT+"organize/failures")
    assert "PRIVATE" not in result.text
    failure, = result.json()["failed_samples"]
    job = dict(operation_id="test", material_id=material, version=failure["version"])
    path = ROOT+"organize/retry"
    assert client.post(path, json=job).json()["state"] == "queued"
    assert client.post(path, json=job).json()["replayed"]
    assert client.post(path, json={"operation_id":"test"}).json()["replayed"]
    rt.store.revoke_token("ops")
    assert client.post(path, json=job).status_code == 401
    assert client.get(ROOT+"health").status_code == 401


def test_manager_cli(rt, capsys):
    from locket_server.cli import build_parser, cmd_connect
    from json import loads
    args = build_parser().parse_args(["connect", "add", "kiro", "--manager", "--json"])
    assert cmd_connect(args, rt.cfg) == 0
    secret = loads(capsys.readouterr().out)["token"]
    assert rt.store.verify_token(secret).scopes == MANAGER_SCOPES


def test_explicit_auth_never_inherits_owner(rt, monkeypatch):
    monkeypatch.setattr("locket_server.admin_api.has_console_session", lambda _: True)
    client = local(rt)
    path = ROOT + "management"
    assert client.get(path).json()["owner"]
    assert client.get(path, headers={"Authorization": "Bearer "}).status_code == 401
    reader = rt.store.add_token("reader", ["work:read"])
    assert client.get(path, headers=auth(reader)).status_code == 403
    manager = rt.store.add_token("ops", ["admin"])
    assert not client.get(path, headers=auth(manager)).json()["owner"]
    rt.store.revoke_token("ops")
    assert client.get(path, headers=auth(manager)).status_code == 401


def test_remote_grants_and_pause(rt):
    from test_agent_access import change

    owner, client = local(rt), remote(rt)
    secret = rt.store.add_token("agent", MANAGER_SCOPES)
    client.headers.update(auth(secret))
    rt.store.add_token("worker", ["work:read"], client="kiro")
    grants = ROOT + "connections/grants"
    worker, = client.get(grants).json()["items"]
    path = ROOT + "connections/update"
    body = dict(name="worker", grant_version=worker["version"], scopes=["work:read", "work:write"])
    assert client.post(path, json={**body, "scopes":["admin"]}).status_code == 403
    assert client.post(path, json=body).status_code == 200
    assert client.post(path, json=body).status_code == 403
    change(owner, pause="manual")
    assert client.get(grants).status_code == 401
    change(owner, pause="resume")
    assert client.get(grants).status_code == 200


def test_skill_routes_are_registered(rt):
    import re
    from pathlib import Path
    from locket_server.admin_api import admin_router

    skill = (Path(__file__).resolve().parents[2] / "skills/locket-admin/SKILL.md").read_text()
    documented = set(re.findall(r"`(GET|POST) (/[^ `]+)`", skill))
    # Binary downloads are registered directly alongside the JSON handlers.
    router = admin_router(rt.admin, rt.store, rt.service)
    actual = {(method, route.path.removeprefix("/api/admin")) for route in router.routes
              if route.path.startswith(ROOT) for method in route.methods}
    assert documented and not documented - actual


def test_console_setup_preview_is_read_only(rt):
    web = local(rt)
    identity = web.get(ROOT + "management").json()
    assert identity["server"]["name"] and identity["server"]["platform"]
    before = web.get(ROOT + "features").json()
    plan = web.post(ROOT + "features/prepare", headers=W, json={
        "action": "preview", "scenes": ["meetings", "conversation"], "enabled": ["images"],
    }).json()
    assert {"images", "transcription", "devices"} <= set(plan["selected"])
    assert not set(plan["selected"]).intersection(plan["removed"])
    changed = web.post(ROOT + "features/prepare", headers=W, json={
        "action": "start", "version": plan["version"], "scenes": ["agent"], "enabled": [],
    })
    assert changed.status_code == 400
    assert web.get(ROOT + "features").json()["scenes"] == before["scenes"]
    assert web.get(ROOT + "features").json()["enabled"] == before["enabled"]
    manager = rt.store.add_token("preview-test", MANAGER_SCOPES)
    assert "server" not in remote(rt).get(ROOT + "management", headers=auth(manager)).json()

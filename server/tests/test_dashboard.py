import os
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from locket_server.config import Config, load_config
from locket_server.dashboard import dashboard_router
from locket_server.service import MemoryService
from locket_server.status import build_status, heartbeat, mark_stopped, storage_check
from locket_server.store import Store
from locket_server.timeutil import to_iso, utcnow


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("locket_server.status.in_container", lambda: False)


@pytest.fixture
def cfg() -> Config:
    return load_config()


@pytest.fixture
def store(cfg: Config) -> Iterator[Store]:
    s = Store(cfg.db_path, cfg.audio_dir)
    yield s
    s.close()


def runtime(started: str) -> dict:
    return {
        "started_at": started,
        "listen": "127.0.0.1:8765",
        "sources": [{"name": "desk", "kind": "device", "online": True, "muted": True, "last_audio_at": None}],
        "pipeline": {"asr": "fake", "queued": 0, "processed": 3, "failed": 0},
    }


def test_status_when_never_started(store: Store, cfg: Config) -> None:
    s = build_status(store, cfg)
    assert s["serve"]["running"] is False
    assert s["privacy"]["asr"]["mode"] == "off"
    assert s["privacy"]["llm"]["mode"] == "off"
    assert s["storage"]["persistent"] is True
    assert s["sources"] == []


def test_status_with_heartbeat(store: Store, cfg: Config) -> None:
    heartbeat(store, runtime(to_iso(utcnow() - timedelta(minutes=5))))
    s = build_status(store, cfg)
    assert s["serve"]["running"] is True
    assert 290 <= s["serve"]["uptime_s"] <= 310
    assert s["sources"][0]["muted"] is True and s["sources"][0]["online"] is True
    assert s["pipeline"]["processed"] == 3


def test_stale_heartbeat_means_not_running(store: Store, cfg: Config) -> None:
    heartbeat(store, runtime(to_iso(utcnow())))
    s = build_status(store, cfg, now=utcnow() + timedelta(minutes=2))
    assert s["serve"]["running"] is False
    assert s["sources"][0]["online"] is False


def test_mark_stopped(store: Store, cfg: Config) -> None:
    heartbeat(store, runtime(to_iso(utcnow())))
    mark_stopped(store)
    assert build_status(store, cfg)["serve"]["running"] is False


def test_storage_check_in_container(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("locket_server.status.in_container", lambda: True)
    ok, warning = storage_check(tmp_path)
    assert ok is False and warning is not None and "卷" in warning
    monkeypatch.setattr("os.path.ismount", lambda p: True)
    assert storage_check(tmp_path) == (True, None)


# --- 看板访问控制 ---


def app_for(store: Store, cfg: Config) -> FastAPI:
    service = MemoryService(store, cfg.tzinfo())
    app = FastAPI()
    app.include_router(dashboard_router(store, service, lambda: build_status(store, cfg)))
    return app


def test_loopback_needs_no_token(store: Store, cfg: Config) -> None:
    client = TestClient(app_for(store, cfg), client=("127.0.0.1", 5000), base_url="http://localhost:8765")
    assert client.get("/api/status").json()["serve"]["running"] is False


def test_remote_needs_read_token(store: Store, cfg: Config) -> None:
    client = TestClient(app_for(store, cfg), client=("192.168.1.30", 5000))
    assert client.get("/api/status").status_code == 401
    write_only = store.add_token("device", ["write"])
    assert client.get(f"/api/status?token={write_only}").status_code == 401
    reader = store.add_token("phone", ["read"])
    assert client.get("/api/status", headers={"Authorization": f"Bearer {reader}"}).status_code == 200


def test_memories_exclude_raw_transcripts(store: Store, cfg: Config) -> None:
    src = store.ensure_source("desk", "device")
    now = utcnow()
    store.add_segment(src, None, now, now, "zh", "原始转写不应出现在看板")
    sys_src = store.ensure_source("locket", "system")
    store.add_memory(sys_src, "summary", "这是一条摘要")
    client = TestClient(app_for(store, cfg), client=("127.0.0.1", 5000), base_url="http://localhost:8765")
    items = client.get("/api/memories").json()["items"]
    assert [i["text"] for i in items] == ["这是一条摘要"]


def test_index_endpoints(store: Store, cfg: Config) -> None:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    sys_src = store.ensure_source("locket", "system")
    at = datetime.now(ZoneInfo("UTC"))
    store.add_memory(sys_src, "conversation", "预算会议", created_at=at, covers_from=at, covers_to=at,
                     title="预算", details={"my_todos": ["出表"]}, tags={"topic": ["预算"], "person": ["老王"]})  # fmt: skip
    store.add_memory(sys_src, "summary", "别的事", created_at=at, tags={"topic": ["演示"]})
    client = TestClient(app_for(store, cfg), client=("127.0.0.1", 5000), base_url="http://localhost:8765")
    tags = client.get("/api/tags").json()
    assert {t["name"] for t in tags["topics"]} == {"预算", "演示"} and tags["people"][0]["name"] == "老王"
    items = client.get("/api/memories?topic=预算").json()["items"]
    assert [i["title"] for i in items] == ["预算"]
    assert [i["kind"] for i in client.get("/api/memories").json()["items"]][0] in {"conversation", "summary"}
    today = at.astimezone(cfg.tzinfo()).date().isoformat()
    day = client.get(f"/api/day?date={today}").json()
    assert len(day["conversations"]) == 1 and len(day["summaries"]) == 1
    assert client.get("/api/day?date=bad").status_code == 400
    status = client.get("/api/status").json()
    assert status["privacy"]["speaker"]["mode"] == "local" and status["counts"]["conversations"] == 1


def test_days_endpoint_and_timezone_bucketing(store: Store, cfg: Config) -> None:
    from dataclasses import replace
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    cfg = replace(cfg, timezone="Asia/Shanghai")
    service = MemoryService(store, ZoneInfo("Asia/Shanghai"))
    app = FastAPI()
    app.include_router(dashboard_router(store, service, lambda: build_status(store, cfg)))

    src = store.ensure_source("desk", "device")
    sys_src = store.ensure_source("locket", "system")
    # 2026-11-30T17:00:00Z -> 2026-12-01 01:00:00+08:00 (falls into 2026-12, not 2026-11)
    boundary = datetime(2026, 11, 30, 17, 0, tzinfo=UTC)
    store.add_segment(src, None, boundary, boundary, "zh", "跨月零点后的转写")
    store.add_memory(sys_src, "summary", "跨月摘要", created_at=boundary + timedelta(hours=2), covers_from=boundary)
    # profile should NOT be counted in day_counts
    store.add_memory(sys_src, "profile", "用户画像", created_at=boundary)
    # Earlier in November (2026-11-15 in Shanghai)
    nov_day = datetime(2026, 11, 15, 4, 0, tzinfo=UTC)
    store.add_memory(sys_src, "observation", "十一月观察", created_at=nov_day)

    client = TestClient(app, client=("127.0.0.1", 5000), base_url="http://localhost:8765")
    dec = client.get("/api/days?month=2026-12")
    assert dec.status_code == 200
    assert dec.json() == {
        "month": "2026-12",
        "timezone": "Asia/Shanghai",
        "days": {"2026-12-01": {"memories": 1, "segments": 1}},
    }

    nov = client.get("/api/days?month=2026-11")
    assert nov.status_code == 200
    assert nov.json()["days"] == {"2026-11-15": {"memories": 1, "segments": 0}}

    default_month = client.get("/api/days")
    assert default_month.status_code == 200
    assert len(default_month.json()["month"]) == 7

    for bad in ("bad", "2026-13", "2026-00", "2026-1", "2026-11-01"):
        assert client.get(f"/api/days?month={bad}").status_code == 400

    remote_client = TestClient(app, client=("192.168.1.30", 5000))
    assert remote_client.get("/api/days").status_code == 401
    write_only = store.add_token("writer", ["write"])
    assert remote_client.get(f"/api/days?token={write_only}").status_code == 401
    reader = store.add_token("reader", ["read"])
    assert remote_client.get("/api/days", headers={"Authorization": f"Bearer {reader}"}).status_code == 200


def test_sources_endpoint_and_memories_source_filter(store: Store, cfg: Config) -> None:
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    t0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    service = MemoryService(store, ZoneInfo("Asia/Shanghai"))
    app = FastAPI()
    app.include_router(dashboard_router(store, service, lambda: build_status(store, cfg)))

    mic = store.ensure_source("mic", "mic")
    kiro = store.ensure_source("kiro", "agent")
    store.ensure_source("unused", "device")
    store.add_segment(mic, None, t0, t0 + timedelta(seconds=5), "zh", "麦克风测试")
    store.add_memory(kiro, "activity", "Kiro 完成任务", created_at=t0 + timedelta(minutes=1))

    client = TestClient(app, client=("127.0.0.1", 5000), base_url="http://localhost:8765")
    resp = client.get("/api/sources")
    assert resp.status_code == 200
    sources = {s["name"]: s for s in resp.json()["sources"]}
    assert set(sources) == {"mic", "kiro"}
    assert sources["mic"] == {
        "name": "mic",
        "kind": "mic",
        "alias": "",
        "note": "",
        "memories": 0,
        "segments": 1,
        "last": sources["mic"]["last"],
    }
    assert sources["kiro"]["memories"] == 1 and sources["kiro"]["kind"] == "agent"

    filtered = client.get("/api/memories?source=kiro")
    assert filtered.status_code == 200
    assert [m["text"] for m in filtered.json()["items"]] == ["Kiro 完成任务"]

    remote_client = TestClient(app, client=("192.168.1.30", 5000))
    assert remote_client.get("/api/sources").status_code == 401
    reader = store.add_token("reader", ["read"])
    assert remote_client.get("/api/sources", headers={"Authorization": f"Bearer {reader}"}).status_code == 200


def test_dashboard_reports_forbidden_for_unrelated_read_scope(store: Store, cfg: Config) -> None:
    client = TestClient(app_for(store, cfg))
    token = store.add_token("profile-agent", ["profile:read"])
    for route in ("/api/day", "/api/tags", "/api/commitments"):
        assert client.get(route, headers={"Authorization": f"Bearer {token}"}).status_code == 403


def test_status_distinguishes_task_models(store, cfg):
    from dataclasses import replace

    ask = replace(cfg.llm, base_url="http://localhost:11434/v1", model="example")
    status = build_status(store, replace(cfg, routes={"ask": ask}))
    assert status["model_configured"] == {"ask": True, "organize": False, "summary": False}
    assert all(build_status(store, replace(cfg, llm=ask))["model_configured"].values())

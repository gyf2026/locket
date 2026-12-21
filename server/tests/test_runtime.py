"""Runtime.apply:改配置后立即生效,只重建变化的部分;流式接入按配置接受连接。"""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from locket_server.app import build_runtime, create_app
from locket_server.asr import FakeASR
from locket_server.config import Config, load_config
from locket_server.llm import FakeChatClient


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("locket_server.status.in_container", lambda: False)
    monkeypatch.setattr("locket_server.app.in_container", lambda: False)
    yield


def local_llm(cfg: Config, model: str = "qwen3") -> Config:
    return replace(cfg, llm=replace(cfg.llm, provider="ollama", base_url="http://localhost:11434/v1", model=model))


def test_apply_swaps_asr_and_llm() -> None:
    cfg = load_config()
    rt = build_runtime(cfg, asr=FakeASR(), chat=None)
    new_asr, new_chat = FakeASR(["新"]), FakeChatClient()
    rt.asr_factory = lambda c: new_asr
    rt.chat_factory = lambda c: new_chat
    notes = rt.apply(replace(local_llm(cfg), asr=replace(cfg.asr, model="base")))
    assert rt.ingest.pipeline.asr is new_asr
    assert rt.summarizer.chat is new_chat and rt.chat is new_chat
    assert rt.cfg.asr.model == "base" and notes == []
    rt.store.close()


def test_apply_unchanged_parts_are_kept() -> None:
    cfg = load_config()
    asr = FakeASR()
    rt = build_runtime(cfg, asr=asr, chat=None)
    built: list[str] = []
    rt.asr_factory = lambda c: built.append("asr") or FakeASR()  # type: ignore[func-returns-value]
    rt.apply(replace(cfg, summarize_interval_minutes=3))
    assert rt.ingest.pipeline.asr is asr and built == []
    assert rt.cfg.summarize_interval_minutes == 3
    rt.store.close()


def test_apply_failure_keeps_old_config() -> None:
    cfg = load_config()
    asr = FakeASR()
    rt = build_runtime(cfg, asr=asr, chat=None)

    def boom(c: Config) -> FakeASR:
        raise RuntimeError("模型损坏")

    rt.asr_factory = boom
    with pytest.raises(RuntimeError):
        rt.apply(replace(cfg, asr=replace(cfg.asr, model="tiny")))
    assert rt.cfg is cfg and rt.ingest.pipeline.asr is asr
    rt.store.close()


def test_apply_reports_restart_needed() -> None:
    cfg = load_config()
    rt = build_runtime(cfg, asr=FakeASR(), chat=None)
    notes = rt.apply(replace(cfg, server=replace(cfg.server, port=9999)))
    assert notes == ["监听地址和端口"]
    rt.store.close()


def test_recorder_does_not_depend_on_chat() -> None:
    cfg = load_config()
    rt = build_runtime(cfg, asr=FakeASR(), chat=None)
    create_app(rt)
    new_chat = FakeChatClient()
    rt.chat_factory = lambda c: new_chat
    rt.apply(local_llm(cfg))
    assert rt.hub is not None and not hasattr(rt.hub, "chat") and rt.chat is new_chat
    rt.store.close()


def test_mic_is_off_by_default_and_unavailable_does_not_block_start() -> None:
    cfg = load_config()
    assert cfg.mic.enabled is False and cfg.mic.auto_start is False
    standby_cfg = replace(cfg, mic=replace(cfg.mic, enabled=True))
    rt_standby = build_runtime(standby_cfg, asr=FakeASR(), chat=None)
    with TestClient(create_app(rt_standby), client=("127.0.0.1", 1), base_url="http://localhost:8765") as client:
        assert client.get("/api/status").status_code == 200
        assert rt_standby.sources is not None
        assert rt_standby.sources.status()["state"] == "paused"

    enabled_cfg = replace(cfg, mic=replace(cfg.mic, enabled=True, auto_start=True))
    rt = build_runtime(enabled_cfg, asr=FakeASR(), chat=None)
    with TestClient(create_app(rt), client=("127.0.0.1", 1), base_url="http://localhost:8765") as client:
        assert client.get("/api/status").status_code == 200
        assert rt.sources is not None
        assert rt.sources.status()["state"] in {"error", "starting"}  # 测试里麦克风不可用


def test_network_toggle_applies_to_new_connections() -> None:
    cfg = load_config()
    rt = build_runtime(cfg, asr=FakeASR(), chat=None)
    token = rt.store.add_token("phone", ["write"])
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(create_app(rt), client=("127.0.0.1", 1), base_url="http://localhost:8765") as client:
        with client.websocket_connect("/ws/audio", headers=headers) as ws:
            assert ws.receive_json()["type"] == "ready"
        rt.apply(replace(rt.cfg, network_enabled=False))
        with client.websocket_connect("/ws/audio", headers=headers) as ws:
            with pytest.raises(WebSocketDisconnect) as err:
                ws.receive_json()
            assert err.value.code == 4404


def test_status_shows_mic_change_immediately() -> None:
    """暂停或恢复后,状态接口马上反映,不用等 5 秒一次的心跳。"""
    cfg = load_config()
    rt = build_runtime(cfg, asr=FakeASR(), chat=None)
    with TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 1)) as client:
        assert rt.sources is not None
        rt.sources.enabled = True
        rt.sources.running = True
        r = client.post("/api/admin/listening", json={"paused": True}, headers={"X-Locket-Admin": "1"})
        assert r.status_code == 200
        assert client.get("/api/status").json()["mic"]["state"] == "paused"
        client.post("/api/admin/listening", json={"paused": False}, headers={"X-Locket-Admin": "1"})
        assert client.get("/api/status").json()["mic"]["paused"] is False


def test_status_shows_per_source_pause_immediately() -> None:
    cfg = load_config()
    rt = build_runtime(cfg, asr=FakeASR(), chat=None)
    with TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 1)) as client:
        rt.ingest.open("phone-a", "device")
        hdr = {"X-Locket-Admin": "1"}
        assert client.post("/api/admin/listening", json={"paused": True, "source": "phone-a"}, headers=hdr).status_code == 200
        inputs = {s["name"]: s for s in client.get("/api/admin/inputs").json()["items"]}
        assert inputs["phone-a"]["paused"] is True
        srcs = {s["name"]: s for s in client.get("/api/status").json()["sources"]}
        assert srcs["phone-a"]["paused"] is True
        r = client.post("/api/admin/listening", json={"paused": True, "source": "nope"}, headers=hdr)
        assert r.status_code == 400

"""Tests for locket_server.doctor diagnostics, REST /api/admin/doctor, and `locket doctor` CLI."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from locket_server import cli
from locket_server.admin import OWNER, AdminService
from locket_server.app import build_runtime, create_app
from locket_server.asr import FakeASR
from locket_server.config import load_config
from locket_server.doctor import run_doctor
from locket_server.status import heartbeat
from locket_server.llm import LLMError
from locket_server.service import PermissionDenied
from locket_server.store import Principal, Store


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("locket_server.status.in_container", lambda: False)
    monkeypatch.setattr("locket_server.doctor.in_container", lambda: False)
    monkeypatch.setattr("locket_server.app.in_container", lambda: False)
    yield


def test_run_doctor_covers_all_checks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_file = tmp_path / "locket.toml"
    cfg_file.write_text(
        '[asr]\nmodel = "small"\n[llm]\nprovider = "ollama"\nbase_url = "http://localhost:11434/v1"\nmodel = "qwen3:4b"\n',
        encoding="utf-8",
    )
    cfg = load_config(cfg_file)
    store = Store(cfg.db_path, cfg.audio_dir)
    try:
        store.add_token("kiro", ["read", "write"])
        monkeypatch.setattr("locket_server.embed.is_present", lambda _root: True)
        report = run_doctor(
            cfg,
            store,
            probe_llm=True,
            port_probe=lambda _h, _p: False,
            device_lister=lambda: [{"name": "Built-in Mic", "default": True}],
            llm_probe=lambda _c: ["qwen3:4b"],
            tailscale_finder=lambda: "/usr/local/bin/tailscale",
        )
    finally:
        store.close()

    by_id = {c["id"]: c for c in report["checks"]}
    assert set(by_id) == {
        "server", "storage", "mic", "asr", "search", "llm", "tailscale", "connections", "config",
        "backlog", "updates", "voice_pending",
    }
    assert report["ok"] is True
    assert by_id["storage"]["status"] == "ok"
    assert by_id["mic"]["status"] == "ok"
    assert by_id["asr"]["status"] == "ok"
    assert by_id["search"]["status"] == "ok"
    assert by_id["llm"]["status"] == "ok" and by_id["llm"]["meta"]["reachable"] is True
    assert by_id["tailscale"]["status"] == "ok"
    assert by_id["connections"]["status"] == "ok"
    assert by_id["config"]["status"] == "ok"
    assert by_id["backlog"]["status"] == "info"  # 服务未运行,没有实时积压可看
    assert by_id["updates"]["status"] == "info"
    assert by_id["voice_pending"]["status"] == "ok"


def test_run_doctor_reports_errors_and_warnings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_file = tmp_path / "locket.toml"
    cfg_file.write_text('[llm]\nprovider = "ollama"\nbase_url = "http://localhost:11434/v1"\nmodel = "qwen3"\n', encoding="utf-8")
    cfg = load_config(cfg_file)
    # Break config file after loading to simulate invalid user edit.
    cfg_file.write_text("[asr]\nunknown_key = 1\n", encoding="utf-8")
    monkeypatch.setattr("locket_server.status.in_container", lambda: True)
    monkeypatch.setattr("locket_server.doctor.in_container", lambda: True)
    monkeypatch.setattr("locket_server.status.os.path.ismount", lambda _p: False)

    store = Store(cfg.db_path, cfg.audio_dir)
    try:
        report = run_doctor(
            cfg,
            store,
            probe_llm=True,
            port_probe=lambda _h, _p: True,
            llm_probe=lambda _c: (_ for _ in ()).throw(LLMError("connection refused")),
        )
    finally:
        store.close()

    by_id = {c["id"]: c for c in report["checks"]}
    assert report["ok"] is False
    assert by_id["server"]["status"] == "warn"
    assert by_id["storage"]["status"] == "error"
    assert by_id["llm"]["status"] == "error"
    assert by_id["config"]["status"] == "error"
    assert report["summary"]["error"] == 3


def test_doctor_reports_backlog_updates_voice_pending_and_dropped_audio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_file = tmp_path / "locket.toml"
    cfg_file.write_text('[asr]\nmodel = "small"\n', encoding="utf-8")
    cfg = load_config(cfg_file)
    store = Store(cfg.db_path, cfg.audio_dir)
    try:
        heartbeat(store, {
            "version": "1.0.21",
            "pid": os.getpid(),
            "pipeline": {"queued": 30, "retryable": 2, "alive": True},
            "mic": {"state": "listening", "enabled": True, "paused": False, "device": "", "running": True,
                    "error": None, "dropped_seconds": 12.5},
            "update": {"available": True, "latest_version": "9.9.9", "current_version": "1.0.21"},
        })
        monkeypatch.setattr(store, "list_pending_voiceprints", lambda: [{"id": 1}, {"id": 2}])
        monkeypatch.setattr(store, "transcription_failure_count", lambda: 2)
        report = run_doctor(
            cfg, store, port_probe=lambda _h, _p: False, device_lister=lambda: [], tailscale_finder=lambda: None
        )
    finally:
        store.close()
    by_id = {c["id"]: c for c in report["checks"]}
    assert by_id["backlog"]["status"] == "warn"
    assert by_id["backlog"]["meta"] == {"queued": 30, "retryable": 2}
    assert by_id["updates"]["status"] == "info" and "9.9.9" in by_id["updates"]["summary"]
    assert by_id["voice_pending"]["status"] == "warn" and by_id["voice_pending"]["meta"]["pending"] == 2
    assert by_id["mic"]["status"] == "warn" and "12.5" in by_id["mic"]["summary"]


def test_doctor_env_permissions_warning(tmp_path: Path) -> None:
    if sys.platform == "win32":
        pytest.skip("POSIX file permissions only")
    cfg_file = tmp_path / "locket.toml"
    cfg_file.write_text('[asr]\nmodel = "small"\n', encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.write_text("LOCKET_KEY_GLM=secret\n", encoding="utf-8")
    env_file.chmod(0o644)
    cfg = load_config(cfg_file)
    store = Store(cfg.db_path, cfg.audio_dir)
    try:
        report = run_doctor(cfg, store, port_probe=lambda _h, _p: False, device_lister=lambda: [], tailscale_finder=lambda: None)
    finally:
        store.close()
    by_id = {c["id"]: c for c in report["checks"]}
    assert by_id["config"]["status"] == "warn" and "0600" in by_id["config"]["summary"]


def test_doctor_admin_service_and_rest_api(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("locket_server.doctor._default_port_in_use", lambda _h, _p: False)
    monkeypatch.setattr("locket_server.doctor.find_tailscale", lambda: None)
    rt = build_runtime(load_config(), asr=FakeASR(), chat=None)
    admin = AdminService(rt.store, rt)
    reader = Principal("reader", frozenset({"read"}))
    with pytest.raises(PermissionDenied):
        admin.doctor(reader)
    assert admin.doctor(OWNER)["ok"] is True
    assert admin.run_doctor(OWNER)["summary"]["total"] == 12

    with TestClient(create_app(rt), client=("127.0.0.1", 1), base_url="http://localhost:8765") as client:
        resp = client.get("/api/admin/doctor")
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True and len(body["checks"]) == 12


def test_cli_doctor_and_init_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr("locket_server.doctor._default_port_in_use", lambda _h, _p: False)
    monkeypatch.setattr("locket_server.doctor.find_tailscale", lambda: None)

    def run_cli(argv: list[str]) -> tuple[int, str]:
        with pytest.raises(SystemExit) as exc:
            cli.main(argv)
        out = capsys.readouterr()
        return int(exc.value.code or 0), out.out + out.err

    code, out = run_cli(["init"])
    assert code == 0 and "默认关闭电脑麦克风，可在管理后台按需开启" in out

    code, out = run_cli(["doctor", "--json"])
    assert code == 0
    data = json.loads(out)
    assert data["ok"] is True and len(data["checks"]) == 12

    code, out = run_cli(["doctor"])
    assert code == 0 and "体检结果:" in out


def test_agent_only_skips_unrelated_checks(tmp_path):
    path = tmp_path / "locket.toml"
    path.write_text('[features]\nscenes=["agent"]\n')
    cfg = load_config(path)
    store = Store(cfg.db_path, cfg.audio_dir)
    calls = []
    try:
        def devices():
            calls.append(True)
            return []
        report = run_doctor(cfg, store, device_lister=devices)
        assert not calls and not report["summary"]["warn"]
        assert not {"mic", "asr", "search", "llm"} & {i["id"] for i in report["checks"]}
        run_doctor(cfg, store, device_lister=devices, full=True)
        assert calls == [True]
    finally:
        store.close()

import json
import os
import shutil
import tomllib
import wave
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from locket_server import cli
from locket_server.app import build_runtime, create_app, startup_banner
from locket_server.asr import FakeASR
from locket_server.audio import SAMPLE_RATE, from_float32
from locket_server.config import load_config
from locket_server.llm import FakeChatClient
from locket_server.store import Store

SERVER_DIR = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("locket_server.status.in_container", lambda: False)
    yield


def speech(seconds: float) -> bytes:
    t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
    return from_float32(0.2 * np.sin(2 * np.pi * 220 * t))


def run_cli(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    out = capsys.readouterr()
    return int(exc.value.code or 0), out.out, out.err


# --- serve 组装 ---


def test_serve_end_to_end() -> None:
    cfg = load_config()
    rt = build_runtime(cfg, asr=FakeASR(["设备上的一句话"]), chat=FakeChatClient())
    token = rt.store.add_token("desk", ["read", "write"])
    app = create_app(rt)
    with TestClient(app, client=("127.0.0.1", 1)) as client:
        with client.websocket_connect("/ws/audio?source=desk", headers={"Authorization": f"Bearer {token}"}) as ws:
            ws.receive_json()
            ws.send_bytes(speech(1.5) + bytes(SAMPLE_RATE * 2 * 2))
        rt.ingest.pipeline.drain(5)
        assert client.get("/").status_code == 200
        assert client.post("/mcp", json={}).status_code == 401
        rt.store.set_status("probe", 1)
    # 退出后数据库已关闭,重新打开检查
    store = Store(cfg.db_path, cfg.audio_dir)
    assert store.search("设备上的")[0].source == "desk"
    assert store.get_status()["serve"]["value"]["stopped"] is True
    store.close()


def test_network_disabled_rejects_ws(tmp_path: Path) -> None:
    from starlette.websockets import WebSocketDisconnect

    (tmp_path / "locket.toml").write_text("[sources.network]\nenabled = false\n", encoding="utf-8")
    rt = build_runtime(load_config(), asr=FakeASR(), chat=FakeChatClient())
    with TestClient(create_app(rt), client=("127.0.0.1", 1)) as client:
        with client.websocket_connect("/ws/audio") as ws:
            with pytest.raises(WebSocketDisconnect) as err:
                ws.receive_json()
            assert err.value.code == 4404


def test_banner_mentions_privacy_and_tokens() -> None:
    rt = build_runtime(load_config(), asr=FakeASR(), chat=FakeChatClient())
    text = "\n".join(startup_banner(rt))
    assert "ASR: 未启用" in text and "locket token add" in text and "网络接入" in text
    rt.store.close()


def test_banner_warns_when_not_persistent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("locket_server.status.in_container", lambda: True)
    rt = build_runtime(load_config(), asr=FakeASR(), chat=FakeChatClient())
    assert "删除容器" in "\n".join(startup_banner(rt))
    rt.store.close()


# --- CLI ---


def test_example_config_is_valid(tmp_path: Path) -> None:
    shutil.copy(SERVER_DIR / "locket.example.toml", tmp_path / "locket.toml")
    cfg = load_config()
    assert cfg.asr.model == ""
    assert cfg.mic.enabled is False
    assert set(tomllib.loads((tmp_path / "locket.toml").read_text(encoding="utf-8")))


def test_init_creates_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run_cli(["init"], capsys)
    assert code == 0 and (tmp_path / "locket.toml").exists() and (tmp_path / "data").is_dir()
    code, out, _ = run_cli(["init"], capsys)
    assert "已存在" in out


def test_token_lifecycle(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run_cli(["token", "add", "claude", "--scope", "read,write"], capsys)
    assert code == 0
    token = next(line.strip() for line in out.splitlines() if line.strip().startswith("lk_"))
    assert '"LOCKET_TOKEN": "' + token in out
    code, out, _ = run_cli(["token", "list"], capsys)
    assert "claude" in out and "有效" in out and token not in out
    code, out, _ = run_cli(["token", "revoke", "claude"], capsys)
    assert code == 0
    code, out, _ = run_cli(["token", "list"], capsys)
    assert "已吊销" in out


def test_token_bad_scope(capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run_cli(["token", "add", "x", "--scope", "root"], capsys)
    assert code == 2 and "范围" in err


def test_ingest_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr("locket_server.app.build_asr", lambda cfg: FakeASR(["文件里的话"]))
    path = tmp_path / "a.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(speech(1.5) + bytes(SAMPLE_RATE * 2 * 2))
    code, out, _ = run_cli(["ingest", str(path), "--summarize"], capsys)
    assert code == 0
    assert "新增转写分段 1 条" in out and "未配置 LLM" in out


def test_status_json(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run_cli(["status", "--json"], capsys)
    assert code == 0 and json.loads(out)["serve"]["running"] is False
    code, out, _ = run_cli(["status"], capsys)
    assert "服务: 未运行" in out


def test_mcp_requires_token(capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run_cli(["mcp"], capsys)
    assert code == 2 and "LOCKET_TOKEN" in err


def test_ask_without_llm(capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run_cli(["ask", "我刚才说了什么"], capsys)
    assert code == 2 and "llm setup" in err


def test_cloud_without_consent_refuses(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "locket.toml").write_text('[llm]\nbase_url = "https://x.example.com/v1"\nmodel = "m"\n', encoding="utf-8")
    code, _, err = run_cli(["ask", "x"], capsys)
    assert code == 3 and "consent" in err


def test_backup(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run_cli(["backup"], capsys)
    assert code == 0
    backups = list((tmp_path / "data" / "backups").iterdir())
    assert len(backups) == 1 and ":" not in backups[0].name


def test_serve_mic_in_container_fails_cleanly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LOCKET_IN_CONTAINER", "1")
    code, _, err = run_cli(["serve", "--source", "mic"], capsys)
    assert code == 2 and "容器" in err


def test_container_mic_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("locket_server.app.in_container", lambda: True)
    rt = build_runtime(load_config(), asr=FakeASR(), chat=FakeChatClient())
    assert rt.sources is not None and "容器" in rt.sources.status()["error"]
    rt.store.close()


def test_connect_cli(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """需求 25.6:命令行(Docker 里 docker compose exec)创建、列出、重新获取、吊销接入。"""
    monkeypatch.setattr("locket_server.admin.in_container", lambda: True)  # 像在容器里:没有 stdio
    code, out, err = run_cli(["connect", "add", "claude-code", "--scope", "read,write"], capsys)
    assert code == 0, err
    assert "claude mcp add --scope user --transport http locket http://127.0.0.1:8765/mcp" in out
    assert "get_my_permissions" in out and "lk_" in out and "stdio" not in out
    code, out, _ = run_cli(["connect", "list"], capsys)
    assert "claude-code" in out and "read,write" in out and "local" in out
    code, out, _ = run_cli(["connect", "rotate", "claude-code"], capsys)
    assert code == 0 and "lk_" in out
    code, _, err = run_cli(["connect", "add", "kiro", "--via", "tailscale"], capsys)
    assert code == 2 and "Tailscale" in err  # 没开启时说明原因
    code, out, _ = run_cli(["connect", "add", "cursor", "--json"], capsys)
    info = json.loads(out)
    assert info["setup"]["link"].startswith("cursor://") and info["prompt"]["en"]
    assert run_cli(["connect", "revoke", "claude-code"], capsys)[0] == 0
    assert run_cli(["connect", "revoke", "claude-code"], capsys)[0] == 2


def test_context_reset_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cfg = load_config()
    store = Store(cfg.db_path, cfg.audio_dir)
    store.add_token("kiro", ["work:read"], client="kiro", via="local")
    with store._tx() as c:
        c.execute("INSERT INTO ctx_entities(kind, canonical_name, norm_name, created_at, updated_at)"
                  " VALUES ('project', 'Locket', 'locket', '2026-12-10T00:00:00Z', '2026-12-10T00:00:00Z')")
    store.close()

    code, out, err = run_cli(["context", "reset", "--yes"], capsys)
    assert code == 0, err
    assert "重置上下文表" in out
    reopened = Store(cfg.db_path, cfg.audio_dir)
    try:
        assert reopened._query("SELECT COUNT(*) FROM ctx_entities")[0][0] == 0
        assert [t.name for t in reopened.list_tokens()] == ["kiro"]
    finally:
        reopened.close()

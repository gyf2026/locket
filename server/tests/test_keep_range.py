import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from locket_server import cli
from locket_server.agent import MemoryAgent
from locket_server.config import load_config
from locket_server.llm import ChatReply, FakeChatClient, ToolCall
from locket_server.service import InvalidInput, MemoryService, PermissionDenied
from locket_server.store import Principal, Store
from locket_server.timeutil import file_stamp

SH = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 11, 24, 10, 0, tzinfo=UTC)
OWNER = Principal("locket-ask", frozenset({"read", "write", "delete", "owner"}))
READER = Principal("r", frozenset({"read"}))


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


def seg_with_audio(store: Store, text: str, at: datetime) -> tuple[int, int]:
    src = store.ensure_source("desk", "device")
    name = f"{file_stamp(at)}_{text[:2]}.wav"
    (store.audio_dir / name).write_bytes(b"RIFF")
    aid = store.add_audio(src, name, at, 1.0)
    return store.add_segment(src, aid, at, at, "zh", text), aid


# --- store ---


def test_keep_segments_protects_from_purge(store: Store) -> None:
    sid, aid = seg_with_audio(store, "要留着的录音", NOW - timedelta(hours=30))
    seg_with_audio(store, "会被清理的录音", NOW - timedelta(hours=30))
    assert store.keep_segments([sid], True) == 1
    assert store.purge_audio(now=NOW, max_age_hours=24) == 1
    assert store.audio_path(aid) is not None
    assert store.keep_segments([sid], False) == 1
    assert store.purge_audio(now=NOW, max_age_hours=24) == 1


def test_keep_segment_without_audio(store: Store) -> None:
    src = store.ensure_source("x", "mic")
    sid = store.add_segment(src, None, NOW, NOW, "zh", "没有录音")
    assert store.keep_segments([sid], True) == 0


def test_count_range_matches_delete(store: Store) -> None:
    seg_with_audio(store, "范围内", NOW)
    seg_with_audio(store, "范围外", NOW - timedelta(days=2))
    store.add_memory(store.ensure_source("locket", "system"), "summary", "摘要", created_at=NOW)
    counts = store.count_range(NOW - timedelta(hours=1), NOW + timedelta(hours=1))
    assert counts == {"segments": 1, "memories": 1, "audio": 1}
    assert store.delete_range(NOW - timedelta(hours=1), NOW + timedelta(hours=1)) == counts


def test_range_trashes_text_and_protects_profile_activity_and_voice_capture(store: Store) -> None:
    from locket_server.recording_api import save_pending_voice_sample

    sid, audio = seg_with_audio(store, "范围内", NOW)
    src = store.ensure_source("locket", "system")
    for kind in ("summary", "profile", "activity"):
        store.add_memory(src, kind, kind, created_at=NOW)
    sample = save_pending_voice_sample(store, "voice-device", "desktop", bytes(3 * 32000))
    start, end = NOW - timedelta(days=365), max(NOW, datetime.now(UTC)) + timedelta(days=1)
    counts = {"segments": 1, "memories": 1, "audio": 1}
    assert store.count_range(start, end) == counts
    assert store.delete_range(start, end, trash_actor="tester") == counts
    assert {item.kind for item in store.memories()} == {"profile", "activity"}
    assert store.get_pending_voiceprint(sample["pending_id"]) is not None
    assert store.audio_path(audio) is None
    items = store.list_trash()["items"]
    assert len(items) == 2
    assert {item["deleted_by"] for item in items} == {"tester"}
    segment = next(item for item in items if item["original_id"] == f"s:{sid}")
    store.restore_trash([segment["id"]])
    assert [item.text for item in store.search("范围内")] == ["范围内"]


def test_pending_voice_capture_survives_purge_until_reviewed(store: Store) -> None:
    from locket_server.recording_api import save_pending_voice_sample

    sample = save_pending_voice_sample(store, "voice-device", "desktop", bytes(3 * 32000))
    future = datetime.now(UTC) + timedelta(hours=25)
    assert store.purge_audio(now=future) == 0
    assert store.get_pending_voiceprint(sample["pending_id"]) is not None
    assert store.set_pending_voiceprint_status(sample["pending_id"], "dismissed")
    assert store.purge_audio(now=future) == 1
    assert store.audio_path(sample["audio_id"]) is None


# --- service ---


def test_service_keep_and_range(store: Store) -> None:
    svc = MemoryService(store, SH, now_fn=lambda: NOW)
    sid, _ = seg_with_audio(store, "录音", NOW)
    with pytest.raises(PermissionDenied):
        svc.keep_audio(READER, [f"s:{sid}"])
    assert svc.keep_audio(OWNER, [f"s:{sid}"]) == {"kept": 1}
    with pytest.raises(InvalidInput):
        svc.keep_audio(OWNER, ["m:1"])
    preview = svc.preview_delete_range(OWNER, "2026-11-24", "2026-11-25")
    assert preview["counts"]["segments"] == 1
    assert preview["since"].startswith("2026-11-24T00:00")
    with pytest.raises(InvalidInput):
        svc.preview_delete_range(OWNER, "2026-11-25", "2026-11-24")
    with pytest.raises(PermissionDenied):
        svc.delete_range(READER, "2026-11-24", "2026-11-25")
    assert svc.delete_range(OWNER, "2026-11-24", "2026-11-25")["segments"] == 1


# --- agent ---


def call(name: str, **args: object) -> ChatReply:
    return ChatReply(None, [ToolCall(f"c-{name}", name, dict(args))])


def test_agent_keep_audio(store: Store) -> None:
    sid, aid = seg_with_audio(store, "重要的录音", NOW)
    fake = FakeChatClient([call("keep_audio", ids=[f"s:{sid}"]), "已保存。"])
    agent = MemoryAgent(MemoryService(store, SH, now_fn=lambda: NOW), OWNER, fake, now_fn=lambda: NOW)
    agent.ask("保存刚才那段录音")
    assert store.purge_audio(now=NOW + timedelta(days=3)) == 0
    assert store.audio_path(aid) is not None


def test_agent_delete_range_needs_confirmation(store: Store) -> None:
    seg_with_audio(store, "昨天下午的话", datetime(2026, 11, 23, 15, 0, tzinfo=SH))
    fake = FakeChatClient(
        [call("propose_delete_range", since="2026-11-23T12:00", until="2026-11-23T18:00"), "共 1 条,确认后删除。"]
    )
    agent = MemoryAgent(MemoryService(store, SH, now_fn=lambda: NOW), OWNER, fake, now_fn=lambda: NOW)
    result = agent.ask("删掉昨天下午的内容")
    assert result.pending_range is not None
    assert result.pending_range["counts"]["segments"] == 1
    assert store.stats()["segments"] == 1
    assert agent.confirm_delete_range(result.pending_range)["segments"] == 1
    assert store.stats()["segments"] == 0


# --- CLI ---


@pytest.fixture
def cli_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Store]:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    cfg = load_config()
    s = Store(cfg.db_path, cfg.audio_dir)
    yield s
    s.close()


def run_cli(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    out = capsys.readouterr()
    return int(exc.value.code or 0), out.out + out.err


def test_cli_keep(cli_env: Store, capsys: pytest.CaptureFixture[str]) -> None:
    sid, _ = seg_with_audio(cli_env, "录音", NOW)
    code, out = run_cli(["keep", f"s:{sid}"], capsys)
    assert code == 0 and "1" in out
    code, out = run_cli(["keep", "--off", f"s:{sid}"], capsys)
    assert code == 0
    code, out = run_cli(["keep", "bad"], capsys)
    assert code == 2


def test_cli_forget_range_confirms(
    cli_env: Store, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    seg_with_audio(cli_env, "要删的", NOW)
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    code, out = run_cli(["forget", "--since", "2026-11-24", "--until", "2026-11-25"], capsys)
    assert "转写 1" in out and "已取消" in out
    assert cli_env.stats()["segments"] == 1
    code, out = run_cli(["forget", "--since", "2026-11-24", "--until", "2026-11-25", "--yes"], capsys)
    assert code == 0 and cli_env.stats()["segments"] == 0


def test_cli_forget_ids(cli_env: Store, capsys: pytest.CaptureFixture[str]) -> None:
    sid, _ = seg_with_audio(cli_env, "按id删", NOW)
    code, out = run_cli(["forget", f"s:{sid}", "--yes"], capsys)
    assert code == 0 and cli_env.stats()["segments"] == 0
    code, out = run_cli(["forget"], capsys)
    assert code == 2

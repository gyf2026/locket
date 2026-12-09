from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from locket_server.app import build_runtime, create_app
from locket_server.asr import FakeASR
from locket_server.cli import main
from locket_server.config import load_config
from locket_server.llm import FakeChatClient
from locket_server.recovery import restore_snapshot
from locket_server.store import Store
from locket_server.timeutil import from_iso, utcnow

WRITE = {"X-Locket-Admin": "1"}


def test_record_retry_organize_search_and_restore(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOCKET_DATA_DIR", str(tmp_path / "source"))
    cfg = load_config()
    cfg = replace(cfg, speaker=replace(cfg.speaker, enabled=False))
    runtime = build_runtime(cfg, asr=FakeASR(fail=True), chat=FakeChatClient(fail=True))
    app = create_app(runtime)
    client = TestClient(app, client=("127.0.0.1", 10), base_url="http://localhost:8765")
    try:
        at = utcnow() - timedelta(seconds=30)
        headers = {"Recording-Id": "ab" * 12, "Recorded-At-Ms": str(int(at.timestamp() * 1000))}
        for _ in range(2):
            response = client.post("/api/recordings", headers=headers, content=bytes(32_000))
            assert response.status_code == 204
        failed, = client.get("/api/admin/transcription/failures").json()["items"]
        assert failed["available"] and failed["stage"] == "recognition"
        assert abs((from_iso(failed["started_at"]) - at).total_seconds()) < 0.01
        assert client.get("/api/status").json()["pipeline"]["retryable"] == 1

        pipeline = runtime.ingest.pipeline
        pipeline.asr = FakeASR(["First recording mentions the lighthouse prototype."])
        with pipeline._asr_lock:
            retry = {"audio_id": failed["id"]}
            assert client.post("/api/admin/transcription/retry", json=retry, headers=WRITE).json() == {"queued": True}
            assert client.post("/api/admin/transcription/retry", json=retry, headers=WRITE).json() == {"queued": False}
        assert pipeline.drain(3)
        assert client.get("/api/admin/transcription/failures").json()["items"] == []
        assert runtime.store.stats()["segments"] == 1

        failure = client.post("/api/admin/organize", json={}, headers=WRITE)
        assert failure.status_code == 400
        health = client.get("/api/admin/organize").json()
        assert health["error"] == "model" and health["pending"] == 1
        runtime.summarizer.chat = FakeChatClient(["Lighthouse prototype is ready for review."])
        assert client.post("/api/admin/organize", json={}, headers=WRITE).json()["summaries"] == 1
        health = client.get("/api/admin/organize").json()
        assert health["error"] is None and health["last_success_at"]
        result = client.get("/api/admin/search", params={"q": "lighthouse", "kind": "summary"}).json()
        assert [item["text"] for item in result["items"]] == ["Lighthouse prototype is ready for review."]

        project = runtime.store.add_work_update(source_name="codex", project="Lighthouse",
                                                summary="Prototype is ready for review.")
        backup = client.post("/api/admin/backups/create", json={}, headers=WRITE).json()
        snapshot = cfg.backups_dir / backup["name"]
        destination = tmp_path / "restored"
        with pytest.raises(SystemExit) as exit_info:
            main(["backup", "--restore", str(snapshot), "--into", str(destination)])
        assert exit_info.value.code == 0
        with pytest.raises(ValueError, match="恢复目录已存在"):
            restore_snapshot(snapshot, destination)
        restored = Store(destination / "locket.sqlite3", destination / "audio")
        try:
            assert [item.text for item in restored.search("lighthouse", kinds=["summary"])] == [
                "Lighthouse prototype is ready for review.",
            ]
            assert restored.list_projects(include_latest_summary=True)[0]["latest_summary"] == "Prototype is ready for review."
            assert restored.list_projects()[0]["id"] == project["project_id"]
            assert restored.get_status()["serve"]["value"] == {"stopped": True}
            assert list(restored.audio_dir.iterdir()) == []
        finally:
            restored.close()
    finally:
        runtime.ingest.shutdown()
        runtime.store.close()


def test_corrupt_backup_never_creates_destination(tmp_path: Path) -> None:
    snapshot = tmp_path / "corrupt.sqlite3"
    snapshot.write_text("not a SQLite backup")
    destination = tmp_path / "restored"
    with pytest.raises(ValueError, match="无法读取"):
        restore_snapshot(snapshot, destination)
    assert not destination.exists()

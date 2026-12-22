import sqlite3
from contextlib import closing

import pytest

from locket_server.store import Store, SCHEMA_VERSION
from locket_server.timeutil import utcnow


def test_future_database_is_untouched(tmp_path):
    db = tmp_path / "future"
    with closing(sqlite3.connect(db)) as c:
        c.execute("CREATE TABLE future(x)")
        c.execute(f"PRAGMA user_version={SCHEMA_VERSION+1}")
    before = db.read_bytes()
    with pytest.raises(RuntimeError, match="较新"):
        Store(db, tmp_path / "audio")
    assert db.read_bytes() == before


def test_snapshot_failure_preserves_previous(tmp_path, monkeypatch):
    with closing(Store(tmp_path / "db", tmp_path / "audio")) as store:
        dest = tmp_path / "snap"
        store.backup(dest)
        before = dest.read_bytes()
        def fail(*args):
            raise OSError("disk full")
        monkeypatch.setattr("os.replace", fail)
        with pytest.raises(OSError):
            store.backup(dest)
        assert dest.read_bytes() == before


def test_vectors_coexist(tmp_path):
    with closing(Store(tmp_path / "db", tmp_path / "audio")) as store:
        mid = store.add_memory(store.ensure_source("test", "system"), "summary", "test", created_at=utcnow())
        for name in ("old", "new"):
            store.put_vectors(name, [(mid, name.encode())])
        for name in ("old", "new"):
            assert store.vector_pending(name, 5) == []
            assert store.load_vectors(name) == [(mid, name.encode())]


def test_offline_encoder(tmp_path):
    from tokenizers import Tokenizer, models
    from locket_server.app import build_semantic
    from locket_server.config import load_config
    # A tiny self-contained ONNX graph: cast the token IDs to floats.
    def field(n, payload):
        if isinstance(payload, int):
            return bytes([8*n, payload])
        return bytes([8*n+2, len(payload)]) + payload

    def info(name, dtype):
        shape = field(1, field(2, b"batch")) + field(1, field(1, 1))
        return field(1, name) + field(2, field(1, field(1, dtype)+field(2, shape)))

    cast = field(1, b"input_ids")+field(2, b"y")+field(4, b"Cast")
    cast += field(5, field(1, b"to")+field(3, 1)+bytes([160, 1, 2]))
    graph = field(1, cast)+field(2, b"g")+field(11, info(b"input_ids", 7))+field(12, info(b"y", 1))
    proto = field(1, 8)+field(7, graph)+field(8, field(2, 13))
    (tmp_path / "model.onnx").write_bytes(proto)
    tok = Tokenizer(models.WordLevel({"[PAD]": 0, "[UNK]": 1}, unk_token="[UNK]"))
    tok.save(str(tmp_path / "tokenizer.json"))
    config = tmp_path / "custom.toml"
    config.write_text(f"[search]\nmodel_dir = '{tmp_path}'\n")
    from dataclasses import replace
    from argparse import Namespace
    from locket_server.local_models import prepare_search
    cfg = replace(load_config(config), data_dir=tmp_path)
    with closing(Store(cfg.db_path, tmp_path / "audio")) as store:
        sem = build_semantic(cfg, store)
        assert not sem.loaded
        assert sem.ready(), sem.status()
        mid = store.add_memory(store.ensure_source("test", "system"), "summary", "test", created_at=utcnow())
        store.put_vectors("old", [(mid, b"old-index")])
        assert prepare_search(Namespace(directory=tmp_path), cfg) == 0
        assert store.load_vectors("old") == [(mid, b"old-index")]
        assert sem.index_pending() == 0 and sem.query("test")[0][0] == mid
        assert sem.loaded
        (tmp_path / "model.onnx").write_bytes(b"bad")
        bad = build_semantic(load_config(config), store)
        bad.start_download("")
        assert not bad.downloading() and not bad.loaded
        assert not bad.validate() and bad.query("test") == []
        assert bad.status()["state"] == "error"
        assert sem.query("test")[0][0] == mid
        (tmp_path / "model.onnx").write_bytes(proto)
        assert build_semantic(load_config(config), store).index_pending() == 0
    from locket_server.app import build_runtime
    rt = build_runtime(replace(cfg, search=replace(cfg.search, model_dir="")))
    try:
        rt.apply(cfg)
        assert rt.semantic.query("test")[0][0] == mid and rt.service.semantic is rt.semantic
        active = rt.semantic
        with pytest.raises(ValueError):
            rt.apply(replace(cfg, search=replace(cfg.search, model_dir=str(tmp_path / "absent"))))
        assert rt.semantic is active and rt.cfg == cfg
    finally:
        rt.store.close()


def test_migration_33_real_layout_and_interruption(tmp_path, monkeypatch):
    from locket_server import foundation_schema
    path = tmp_path / "db"
    with closing(Store(path, tmp_path / "audio")) as store:
        mid = store.add_memory(store.ensure_source("test", "system"), "summary", "hello", created_at=utcnow())
        store.put_vectors("old", [(mid, b"old")])
        store._conn.executescript("""
        DROP TABLE ctx_vectors;
        CREATE TABLE ctx_vectors(kind TEXT,ref_id INTEGER,dim INTEGER,vec BLOB,PRIMARY KEY(kind,ref_id));
        INSERT INTO ctx_vectors VALUES('fact',1,1,x'0000803F');
        CREATE UNIQUE INDEX single_vector ON memory_vectors(memory_id);
        PRAGMA user_version=33;
        """)
    with monkeypatch.context() as m:
        m.setattr(foundation_schema, "SCHEMA", "CREATE TABLE invalid (broken statement;\n")
        with pytest.raises(sqlite3.Error):
            Store(path, tmp_path / "audio")
    with closing(sqlite3.connect(path)) as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 33
        assert len(c.execute("SELECT * FROM ctx_vectors").fetchone()) == 4
    with closing(Store(path, tmp_path / "audio")) as store:
        store.put_vectors("next", [(mid, b"new")])
        assert store.load_vectors("old") == [(mid, b"old")]
        assert store._query("SELECT model FROM ctx_vectors")[0][0] == foundation_schema.DEFAULT_TEXT_MODEL


def test_encrypted_upgrade_backup_restore(tmp_path):
    pytest.importorskip("sqlcipher3")
    from locket_server import db_crypto
    from locket_server.recovery import restore_snapshot
    db = tmp_path / "locket.sqlite3"
    with closing(Store(db, tmp_path / "audio")) as store:
        token = store.add_token("history", ["read"])
        store._conn.execute("PRAGMA user_version=33")
    result = db_crypto.encrypt_database(db, tmp_path)
    assert result["ok"], result
    with closing(Store(db, tmp_path / "audio")) as store:
        assert store.verify_token(token)
        dest = store.backup(tmp_path / "backups" / "encrypted.sqlite3")
    assert not db_crypto.is_plaintext_db(dest)
    restored = restore_snapshot(dest, tmp_path / "fresh")
    assert not db_crypto.is_plaintext_db(restored)
    with closing(Store(restored, tmp_path / "fresh/audio")) as restored_store:
        assert restored_store.verify_token(token)
        restored_store._conn.execute(f"PRAGMA user_version={SCHEMA_VERSION+1}")
    with pytest.raises(RuntimeError, match="较新"):
        Store(restored, tmp_path / "fresh/audio")


def test_no_model_fallback_or_implicit_download(tmp_path, monkeypatch):
    from locket_server import asr, speaker, tts
    monkeypatch.setattr("locket_server.asr_models.is_downloaded", lambda *a: False)
    with pytest.raises(FileNotFoundError):
        asr._load_whisper("small", tmp_path)
    with pytest.raises(FileNotFoundError):
        asr.LocalSenseVoiceASR(tmp_path)._ensure_model()
    with pytest.raises(speaker.EnrollError):
        speaker.SherpaEmbedder(tmp_path, "https://example.org/demo.onnx")._load()
    with pytest.raises(FileNotFoundError):
        tts.SherpaTTS(tmp_path, "https://example.org/demo.tar.bz2")._load()
    local = tmp_path / "speaker.onnx"
    local.write_bytes(b"first")
    original = speaker.SherpaEmbedder(tmp_path, str(local))
    local.write_bytes(b"next")
    assert speaker.SherpaEmbedder(tmp_path, str(local)).model_name != original.model_name
    with pytest.raises(speaker.EnrollError):
        original._load()


def test_local_insert_times_are_independent_and_follow_deletion(tmp_path):
    from datetime import UTC, datetime
    from locket_server.timeutil import to_iso
    past = datetime(2001, 1, 1, tzinfo=UTC)
    with closing(Store(tmp_path / "db", tmp_path / "audio")) as store:
        source = store.ensure_source("mic", "mic")
        audio = store.add_audio(source, "old.wav", past, 1)
        segment = store.add_segment(source, audio, past, past, "zh", "test")
        memory = store.add_memory(source, "summary", "test", created_at=past)
        with store._tx() as c:
            for table, key in (("audio", audio), ("segments", segment), ("memories", memory)):
                stamp = c.execute(f"SELECT inserted_at FROM {table}_ingest WHERE id=?", (key,)).fetchone()[0]
                assert stamp > to_iso(past) and stamp == to_iso(datetime.fromisoformat(stamp))
                c.execute(f"DELETE FROM {table} WHERE id=?", (key,))
                assert not c.execute(f"SELECT * FROM {table}_ingest").fetchall()


def test_migration_34_to_38_and_future_guard(tmp_path):
    db = tmp_path / "db34.sqlite3"
    with closing(Store(db, tmp_path / "audio")) as store:
        store._conn.executescript("""
        ALTER TABLE tokens DROP COLUMN display_name;
        DROP TABLE IF EXISTS ctx_requirement_reviews;
        DROP TABLE IF EXISTS evidence_links;
        DROP TABLE IF EXISTS evidence_dependencies;
        DROP TABLE IF EXISTS insight_items;
        DROP TABLE IF EXISTS oauth_tokens;
        DROP TABLE IF EXISTS oauth_auth_codes;
        DROP TABLE IF EXISTS oauth_clients;
        PRAGMA user_version=34;
        """)
    with closing(Store(db, tmp_path / "audio")) as migrated:
        assert migrated._query("PRAGMA user_version")[0][0] == SCHEMA_VERSION == 38
        assert "display_name" in {r[1] for r in migrated._query("PRAGMA table_info(tokens)")}
        tables = {r[0] for r in migrated._query("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {
            "evidence_links", "evidence_dependencies", "insight_items", "ctx_requirement_reviews",
            "oauth_clients", "oauth_auth_codes", "oauth_tokens",
        } <= tables
        migrated._conn.execute("PRAGMA user_version=39")
    with pytest.raises(RuntimeError, match="较新"):
        Store(db, tmp_path / "audio")
    with closing(sqlite3.connect(db)) as raw:
        assert raw.execute("PRAGMA user_version").fetchone()[0] == 39


def test_v35_review_migration_failure_and_recovery(tmp_path, monkeypatch):
    from locket_server.context import schema
    db = tmp_path / "v35.sqlite3"
    with closing(Store(db, tmp_path / "audio")) as store:
        token = store.add_token("reader", ["work:read"])
        store._conn.executescript("DROP TABLE ctx_requirement_reviews; PRAGMA user_version=35;")
    with monkeypatch.context() as patch:
        patch.setattr(schema, "REQUIREMENT_SCHEMA", schema.REQUIREMENT_SCHEMA + "INVALID;")
        with pytest.raises(sqlite3.Error):
            Store(db, tmp_path / "audio")
    with closing(sqlite3.connect(db)) as raw:
        assert raw.execute("PRAGMA user_version").fetchone()[0] == 35
        assert not raw.execute("SELECT 1 FROM sqlite_master WHERE name='ctx_requirement_reviews'").fetchone()
    with closing(Store(db, tmp_path / "audio")) as upgraded:
        assert upgraded.verify_token(token)
        assert not upgraded._query("SELECT * FROM ctx_requirement_reviews")
        assert not upgraded._query("PRAGMA foreign_key_check")


def test_v36_source_history_keeps_legacy_dedup_per_device(tmp_path):
    from locket_server.context.repo import ContextRepo, content_hash
    from locket_server.timeutil import to_iso
    db = tmp_path / "v36.sqlite3"
    now = utcnow()
    at = to_iso(now)
    with closing(Store(db, tmp_path / "audio")) as store:
        store._conn.execute(
            "INSERT INTO ctx_materials(source_type,source_client,token_name,occurred_at,received_at,body,content_hash)"
            " VALUES ('voice','desk','voice',?,?,?,?)", (at, at, "会议", content_hash("voice", at, "会议")),
        )
        store._conn.executescript("""
        DROP TABLE ctx_material_sources;
        DROP TABLE ctx_sources;
        ALTER TABLE tokens DROP COLUMN display_name;
        PRAGMA user_version=36;
        """)
    with closing(Store(db, tmp_path / "audio")) as upgraded:
        with upgraded._tx() as c:
            for source, expected in (("desk", False), ("phone", True), ("phone", False)):
                _, created = ContextRepo.insert_material(
                    c, source_type="voice", source_client=source, token_name="voice", occurred_at=now,
                    received_at=now, sensitivity="normal", body="会议", organize_pending=True,
                )
                assert created == expected
            assert c.execute("SELECT COUNT(DISTINCT source_id) FROM ctx_material_sources").fetchone()[0] == 2

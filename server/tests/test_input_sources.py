import pytest
from locket_server.inputs import Inputs, Metadata
from locket_server.store import Store
from locket_server.service import PermissionDenied


@pytest.fixture
def inputs(tmp_path):
    store = Store(tmp_path / "db", tmp_path / "audio")
    api = Inputs(store)
    api.folder = tmp_path / "photos"
    api.folder.mkdir()
    api.photo = api.folder / "private.jpg"
    api.photo.write_bytes(b"\xff\xd8\xffimage")
    api.root = api.register(api.folder)
    api.alice = store.verify_token(store.add_token("alice", ["read", "write"]))
    api.bob = store.verify_token(store.add_token("bob", ["read"]))
    yield api
    store.close()


def test_separate_grants_and_revoke(inputs):
    x = inputs
    x.scan(x.root)
    assert x.process() and not x.process()
    assert not x.list_events(x.alice)["items"]
    x.grant(x.root, x.alice.token_id, ["summary"])
    item, = x.list_events(x.alice)["items"]
    assert "private" not in str(item) and item["occurred_at"] is None
    assert not x.list_events(x.bob)["items"]
    with pytest.raises(PermissionDenied):
        x.original(x.alice, item["id"])
    x.grant(x.root, x.alice.token_id, ["summary", "original"])
    assert x.original(x.alice, item["id"]) == x.photo.read_bytes()
    x.grant(x.root, x.alice.token_id, [])
    assert not x.list_events(x.alice)["items"]


def test_rename_offline_replace_delete(inputs):
    x = inputs
    x.grant(x.root, x.alice.token_id, ["summary", "original"])
    x.scan(x.root)
    x.process()
    item, = x.list_events(x.alice)["items"]
    moved = x.photo.rename(x.folder / "moved.jpg")
    x.scan(x.root)
    assert not x.process()
    assert x.list_events(x.alice)["items"] == [item]
    temp = x.folder.rename(x.folder.parent / "offline")
    with pytest.raises(OSError):
        x.scan(x.root)
    temp.rename(x.folder)
    moved.write_bytes(b"\xff\xd8\xffreplacement")
    with pytest.raises(PermissionDenied):
        x.original(x.alice, item["id"])
    x.scan(x.root)
    assert x.process()
    new, = x.list_events(x.alice)["items"]
    assert new["id"] != item["id"]
    x.forget(new["version"])
    x.scan(x.root)
    assert not x.process() and moved.exists()
    assert not x.list_events(x.alice)["items"]


def test_stale_worker_cannot_commit(inputs):
    x = inputs
    x.scan(x.root)
    job = x.claim(Metadata.key, now=1)
    next_job = x.claim(Metadata.key, now=1000)
    assert next_job and not x.finish(job, "late", now=1001)
    x.enable(x.root, False)
    assert not x.finish(next_job, "late", now=1001)
    x.enable(x.root, True)
    assert x.process()


async def test_input_access_mcp(inputs):
    from mcp import Client
    from locket_server.mcp_server import build_mcp
    from locket_server.service import MemoryService
    from zoneinfo import ZoneInfo
    x = inputs
    x.scan(x.root)
    x.process()
    api = build_mcp(MemoryService(x.store, ZoneInfo("Asia/Shanghai")), x.store.verify_token, x.alice)
    async with Client(api) as client:
        async def call(name, **params):
            result = await client.call_tool(name, params)
            assert not result.is_error, result.content
            return result.structured_content
        assert "list_input_events" not in (await call("get_my_permissions"))["allowed_tools"]
        x.grant(x.root, x.alice.token_id, ["summary"])
        assert "list_input_events" in (await call("get_my_permissions"))["allowed_tools"]
        summary = await call("list_input_events", filters={"format": "JPEG"})
        assert summary["available_dimensions"]["capture_date"] == "date"
        event, = summary["items"]
        assert not (await call("list_input_events", filters={"capture_date": {"gte": "2020-01-01"}}))["items"]
        assert (await client.call_tool("read_input_original", {"event": event["id"]})).is_error
        x.grant(x.root, x.alice.token_id, ["summary", "original"])
        assert (await call("read_input_original", event=event["id"]))["base64"]
        x.enable(x.root, False)
        assert (await client.call_tool("read_input_original", {"event": event["id"]})).is_error


def test_same_bytes_other_source_and_cancel(inputs):
    x = inputs
    private = x.folder.parent / "private"
    private.mkdir()
    (private / "copy.jpg").write_bytes(x.photo.read_bytes())
    (private / "linked.jpg").symlink_to(x.photo)
    other = x.register(private)
    for root, p in ((x.root, x.alice), (other, x.bob)):
        assert x.scan(root)["files"] == 1
        x.grant(root, p.token_id, ["summary"])
    job = x.claim(Metadata.key)
    x.task(job["job"])
    assert not x.finish(job, "cancelled")
    x.task(job["job"], retry=True)
    assert x.process() and x.process()
    first, = x.list_events(x.alice)["items"]
    second, = x.list_events(x.bob)["items"]
    assert first["version"] != second["version"]
    x.annotate(first["id"], "personal correction")
    assert x.list_events(x.alice)["items"][0]["kind"] == "confirmation"
    assert x.list_events(x.bob)["items"] == [second]
    x.remove(x.root)
    assert x.list_events(x.bob)["items"] == [second] and x.photo.exists()


def test_limited_retries(inputs):
    x = inputs
    x.scan(x.root)
    for i in range(3):
        now = i * 100
        job = x.claim(Metadata.key, now)
        assert x.finish(job, "", now + 1, "OSError")
    assert not x.claim(Metadata.key, 1000)
    assert x.store._query("SELECT state FROM input_tasks")[0][0] == "failed"


def test_evidence_and_model_revision(inputs):
    from datetime import timedelta
    from locket_server.inputs import Finding
    from locket_server.timeutil import utcnow
    x = inputs
    t = utcnow() - timedelta(days=2)

    class Dummy:
        key = "mock:1:v2"
        def describe(self, data):
            return Finding("uncertain", "inference", t, "metadata", 0.6)

    x.scan(x.root, Dummy.key)
    assert x.process(Dummy())
    x.grant(x.root, x.alice.token_id, ["summary"])
    event, = x.list_events(x.alice)["items"]
    assert event["kind"] == "inference" and event["occurred_at"] < event["received_at"]
    assert event["confidence"] == 0.6
    segment = x.store.add_segment(x.store.ensure_source("mic", "mic"), None, t, t, "zh", "private audio")
    with x.store._tx() as c:
        c.execute("INSERT INTO ctx_facts(type,category,statement,event_at,received_at,origin,updated_at)"
                  " VALUES('decision','work','private decision',?,?,'user_confirmed',?)", (t.isoformat(),)*3)
    key = x.annotate(event["id"], "confirmed", segment=segment, fact=1)
    assert len(x.store._query("SELECT * FROM input_links WHERE event=?", (key,))) == 2
    visible, = x.list_events(x.alice)["items"]
    assert visible["body"] == "confirmed" and "private" not in str(visible)
    x.store.revoke_token("alice")
    with pytest.raises(PermissionDenied):
        x.list_events(x.alice)


def test_restore_suspends_sources(inputs, tmp_path):
    from locket_server.recovery import restore_snapshot
    from contextlib import closing
    x = inputs
    x.grant(x.root, x.alice.token_id, ["summary"])
    x.scan(x.root)
    assert x.claim(Metadata.key)
    db = restore_snapshot(x.store.backup(tmp_path / "backup"), tmp_path / "restored")
    with closing(Store(db, db.parent / "audio")) as restored:
        api = Inputs(restored)
        assert not api.process()
        api.rebind(x.root, x.folder)
        api.enable(x.root, True)
        api.scan(x.root)
        assert api.process()
        assert api.list_events(x.alice)["items"] == []


def test_invalid_file_isolated(inputs):
    x = inputs
    (x.folder / "bad.jpg").write_bytes(b"bad")
    x.scan(x.root)
    assert x.process() and x.process()
    assert {r[0] for r in x.store._query("SELECT state FROM input_tasks")} == {"done", "queued"}


def test_source_time_filters_and_confirmation(inputs, monkeypatch):
    from locket_server.service import InvalidInput
    x = inputs
    other = x.folder.parent / "second"
    other.mkdir()
    (other / "copy.jpg").write_bytes(x.photo.read_bytes())
    other_id = x.register(other)
    imported = "2026-12-01T00:00:00.000+00:00"
    processed = "2026-12-02T00:00:00.000+00:00"
    monkeypatch.setattr("locket_server.inputs._now", lambda: imported)
    for root in (x.root, other_id):
        x.grant(root, x.alice.token_id, ["summary"])
        x.scan(root)
    monkeypatch.setattr("locket_server.inputs._now", lambda: processed)
    assert x.process() and x.process()
    first = x.list_events(x.alice, limit=1)
    second = x.list_events(x.alice, first["next"], limit=1)
    assert second["next"] is None
    assert {p["items"][0]["source_id"] for p in (first, second)} == {x.root, other_id}
    event, = x.list_events(x.alice, source_id=x.root, since=imported, until=processed)["items"]
    assert event["source_type"] == "directory"
    assert event["imported_at"] == imported and event["processed_at"] == processed
    assert not x.list_events(x.alice, since=imported, time_field="occurred_at")["items"]
    assert not x.list_events(x.alice, until=processed, time_field="processed_at")["items"]
    assert not x.list_events(x.bob, source_id=x.root)["items"]
    with pytest.raises(InvalidInput):
        x.list_events(x.bob, first["next"])
    with pytest.raises(InvalidInput):
        x.annotate(event["id"], "旧照片", occurred_at="2024-01-01T08:00:00")
    x.annotate(event["id"], "旧照片", occurred_at="2024-01-01T08:00:00+08:00")
    confirmed, = x.list_events(x.alice, time_field="occurred_at", since="2024-01-01T00:00:00Z",
                               until="2024-01-02T00:00:00Z")["items"]
    assert confirmed["occurred_at"] == "2024-01-01T00:00:00.000+00:00"
    assert confirmed["time_basis"] == "user" and confirmed["imported_at"] == imported
    assert confirmed["asset_id"] == event["asset_id"]
    page = x.list_events(x.alice, time_field="occurred_at", limit=1)
    assert page["items"] == [confirmed]
    assert x.list_events(x.alice, page["next"], time_field="occurred_at")["items"][0]["occurred_at"] is None
    for params in (dict(since=processed, until=imported), dict(time_field="path"), dict(since="yesterday")):
        with pytest.raises(InvalidInput):
            x.list_events(x.alice, **params)


def test_local_event_metadata_matches_authorized_summary(inputs):
    from argparse import ArgumentParser
    from locket_server.input_cli import configure, dispatch
    parser = ArgumentParser()
    configure(parser.add_subparsers())
    x = inputs
    x.scan(x.root)
    x.process()
    x.grant(x.root, x.alice.token_id, ["summary"])
    original, = dispatch(parser.parse_args(["inputs", "events"]), x.store)
    dispatch(parser.parse_args(["inputs", "confirm", original["id"], "拍摄时间",
                                "--occurred-at", "2020-05-01T12:00:00+08:00"]), x.store)
    latest, previous = dispatch(parser.parse_args(["inputs", "events"]), x.store)
    assert previous == original and latest["replaces"] == original["id"]
    visible, = x.list_events(x.alice)["items"]
    assert all(latest[k] == v for k, v in visible.items())
    assert visible["occurred_at"] == "2020-05-01T04:00:00.000+00:00"
    x.grant(x.root, x.alice.token_id, [])
    from locket_server.service import InvalidInput
    with pytest.raises(InvalidInput):
        x.list_events(x.alice, visible["id"])


def make_photo(path, fmt="JPEG", original="2023:01:01 01:02:03", offset="+08:00"):
    from PIL import Image
    exif = Image.Exif()
    exif[306] = "2025:12:31 00:00:00"
    exif[272] = "private camera"
    exif[34665] = {36867: original, 37521: "45678", 42033: "private serial"}
    if offset is not None:
        exif[34665][36881] = offset
    Image.new("RGB", (2, 2)).save(path, fmt, exif=exif)


@pytest.mark.parametrize("fmt", ["PNG", "JPEG"])
def test_original_photo_time_and_dimensions(inputs, fmt):
    from locket_server.service import InvalidInput
    x = inputs
    make_photo(x.photo, fmt)
    x.scan(x.root)
    assert x.process()
    x.grant(x.root, x.alice.token_id, ["summary"])
    filters = {"format": fmt, "capture_date": {"gte": "2023-01-01", "lt": "2023-02-01"}}
    result = x.list_events(x.alice, source_id=x.root, filters=filters, time_field="occurred_at",
                           until="2023-01-01T00:00:00Z")
    item, = result["items"]
    assert item["time_basis"] == "metadata"
    assert item["occurred_at"] == "2022-12-31T17:02:03.456+00:00"
    assert item["dimensions"] == {"format": fmt, "capture_basis": "metadata", "capture_local": "2023-01-01T01:02:03.456",
                                  "capture_date": "2023-01-01", "capture_offset": "+08:00"}
    assert "private" not in str(result)
    assert not x.list_events(x.bob, filters=filters)["items"]
    for bad in ({"gps": "x"}, {"capture_date": "2024-02-30"}, {"format": {"gte": "x"}},
                {"capture_date": {"like": "%"}}):
        with pytest.raises(InvalidInput):
            x.list_events(x.alice, filters=bad)
    x.annotate(item["id"], "更正", occurred_at="2024-03-01T23:00:00-08:00")
    assert not x.list_events(x.alice, filters=filters)["items"]
    corrected, = x.list_events(x.alice, filters={"capture_date": "2024-03-01", "format": fmt})["items"]
    assert corrected["dimensions"]["capture_offset"] == "-08:00"
    assert corrected["time_basis"] == "user"
    x.forget(item["version"])
    assert not x.store._query("SELECT * FROM input_dimensions")


@pytest.mark.parametrize("offset", [None, "broken", "+14:01"])
def test_local_capture_date_without_usable_offset(inputs, offset):
    x = inputs
    make_photo(x.photo, offset=offset)
    x.scan(x.root)
    assert x.process()
    x.grant(x.root, x.alice.token_id, ["summary"])
    item, = x.list_events(x.alice, filters={"capture_date": "2023-01-01"})["items"]
    assert "capture_offset" not in item["dimensions"] and item["occurred_at"] is None
    assert not x.list_events(x.alice, time_field="occurred_at", since="2020-01-01T00:00:00Z")["items"]
    make_photo(x.photo, original="2024:02:31 12:00:00")
    assert Metadata().describe(x.photo.read_bytes()).dimensions == {"format": "JPEG"}


@pytest.mark.parametrize("mode", ["unchanged", "text", "time"])
def test_rescan_old_header(inputs, mode):
    x = inputs
    make_photo(x.photo)
    x.scan(x.root, "file-header:v1")
    x.finish(x.claim("file-header:v1"), "old header")
    x.grant(x.root, x.alice.token_id, ["summary"])
    old, = x.list_events(x.alice)["items"]
    if mode != "unchanged":
        key = x.annotate(old["id"], "first", occurred_at="2021-02-03T01:00:00Z" if mode == "time" else None)
        x.annotate(key, "second")
    x.scan(x.root)
    assert x.process()
    x.scan(x.root)
    assert not x.process()
    item, = x.list_events(x.alice)["items"]
    assert item["imported_at"] == old["imported_at"]
    assert item["dimensions"]["capture_date"] == ("2021-02-03" if mode == "time" else "2023-01-01")
    if mode != "unchanged":
        assert item["body"] == "second"


def test_new_registered_dimension_without_schema_change(inputs, monkeypatch):
    from locket_server.input_dimensions import DIMENSIONS
    from locket_server.inputs import Finding
    from locket_server.service import InvalidInput
    x = inputs
    with pytest.raises(InvalidInput):
        Finding("sample", dimensions={"topic": "travel"})
    monkeypatch.setitem(DIMENSIONS, "topic", "text")
    x.scan(x.root, "test:v1")
    x.finish(x.claim("test:v1"), Finding("sample", dimensions={"topic": "travel"}))
    x.grant(x.root, x.alice.token_id, ["summary"])
    item, = x.list_events(x.alice, filters={"topic": "travel"})["items"]
    assert item["dimensions"] == {"topic": "travel"}
    assert not x.list_events(x.alice, filters={"topic": "travel' OR 1=1"})["items"]


async def test_isolation_timeout_cancel_and_restart(inputs, monkeypatch):
    from locket_server.input_worker import InputWorker
    import asyncio
    x = inputs
    x.scan(x.root)
    worker = InputWorker(x, timeout=0.02)
    original = worker._run
    async def hang(job):
        await asyncio.sleep(60)
    monkeypatch.setattr(worker, "_run", hang)
    assert await worker.process()
    row, = x.store._query("SELECT * FROM input_tasks")
    assert row["state"] == "queued" and row["error"] == "TimeoutError"
    x.task(row["id"])
    x.task(row["id"], retry=True)
    worker.timeout = 10
    running = asyncio.create_task(worker.process())
    await asyncio.sleep(0.01)
    x.task(row["id"])
    assert not await running
    assert not x.store._query("SELECT * FROM input_events")
    x.task(row["id"], retry=True)
    monkeypatch.setattr(worker, "_run", original)
    try:
        assert await worker.process()
        assert len(x.store._query("SELECT * FROM input_events")) == 1
        assert not await worker.process()
    finally:
        await worker.close()


def test_mixed_evidence_invalidated_by_regrant_correction_and_scope(inputs):
    from locket_server.input_access import Evidence
    from locket_server.timeutil import utcnow
    x = inputs
    x.scan(x.root)
    x.process()
    x.grant(x.root, x.alice.token_id, ["summary"])
    event, = x.list_events(x.alice)["items"]
    t = utcnow()
    src = x.store.ensure_source("mic", "mic")
    segment = x.store.add_segment(src, None, t, t, "zh", "private audio")
    mid = x.store.add_memory(src, "summary", "private text", created_at=t)
    with x.store._tx() as c:
        c.execute("INSERT INTO ctx_facts(type,category,statement,event_at,received_at,origin,updated_at,state)"
                  " VALUES('decision','work','decision',?,?,'user_confirmed',?,'confirmed')", (t.isoformat(),)*3)
        refs = [("summary", event["id"]), ("segment", segment), ("memory", mid), ("fact", 1)]
        snapshot = Evidence.capture(x, c, x.alice, refs)
        snapshot.validate(x, c, x.alice)
        with pytest.raises(PermissionDenied):
            snapshot.validate(x, c, x.bob)
    x.grant(x.root, x.alice.token_id, [])
    x.grant(x.root, x.alice.token_id, ["summary"])
    with x.store._tx() as c:
        with pytest.raises(PermissionDenied):
            snapshot.validate(x, c, x.alice)
        snapshot = Evidence.capture(x, c, x.alice, refs)
        c.execute("UPDATE ctx_facts SET state='retracted'")
        with pytest.raises(PermissionDenied):
            snapshot.validate(x, c, x.alice)
    x.annotate(event["id"], "correction")
    with x.store._tx() as c, pytest.raises(PermissionDenied):
        Evidence.capture(x, c, x.alice, refs[:1])


async def test_real_hung_child_is_reaped_on_pause(inputs):
    import asyncio
    import sys
    from locket_server.input_worker import InputWorker
    x = inputs
    x.scan(x.root)
    worker = InputWorker(x, timeout=10)
    child = await asyncio.create_subprocess_exec(sys.executable, "-c", "import time; time.sleep(60)",
                                                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
    worker.child = child
    try:
        running = asyncio.create_task(worker.process())
        async with asyncio.timeout(5):
            while not x.store._query("SELECT 1 FROM input_tasks WHERE state='running'"):
                await asyncio.sleep(0.01)
            x.enable(x.root, False)
            assert not await running
        assert child.returncode is not None
        assert not x.store._query("SELECT * FROM input_events")
    finally:
        await worker.close()


def test_revoke_and_regrant_during_original_read(inputs, monkeypatch):
    from locket_server import inputs as module
    x = inputs
    x.scan(x.root)
    x.process()
    x.grant(x.root, x.alice.token_id, ["summary", "original"])
    item, = x.list_events(x.alice)["items"]
    original = module._read
    def change(*args):
        data = original(*args)
        x.grant(x.root, x.alice.token_id, [])
        x.grant(x.root, x.alice.token_id, ["summary", "original"])
        return data
    monkeypatch.setattr(module, "_read", change)
    with pytest.raises(PermissionDenied):
        x.original(x.alice, item["id"])


def test_large_directory_ids_are_lossless(inputs):
    from types import SimpleNamespace
    from locket_server.inputs import _directory_id

    info = SimpleNamespace(st_dev=2**63, st_ino=2**120 + 1)
    with inputs.store._tx() as c:
        c.execute("UPDATE input_roots SET device=?,inode=? WHERE id=?", (*_directory_id(info), inputs.root))
        saved = tuple(c.execute("SELECT device,inode FROM input_roots WHERE id=?", (inputs.root,)).fetchone())
    assert saved == _directory_id(info)
    info.st_ino += 1
    assert saved != _directory_id(info)

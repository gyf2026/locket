from __future__ import annotations

import base64
from io import BytesIO
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from mcp import Client
from PIL import Image
import pytest

from locket_server import agent_access
from locket_server.context.organizer import ContextOrganizer
from locket_server.evidence_graph import EvidenceGraph, SourceRef
from locket_server.inputs import (
    MANAGED_ROOT_ID,
    Finding,
    Inputs,
    RapidOCRProcessor,
    register_processor,
    unregister_processor,
)
from locket_server.llm import ChatReply
from locket_server.mcp_server import build_mcp
from locket_server.service import InvalidInput, MemoryService, PermissionDenied
from locket_server.store import Principal, Store
from locket_server.timeutil import utcnow

SH = ZoneInfo("Asia/Shanghai")
OWNER = Principal("owner", frozenset({"owner"}))


def _png_bytes(color: tuple[int, int, int] = (20, 120, 200), size: tuple[int, int] = (16, 12)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _jpeg_bytes(color: tuple[int, int, int] = (200, 80, 40), size: tuple[int, int] = (12, 10)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG")
    return buf.getvalue()


def _payload(res) -> dict:  # noqa: ANN001
    assert not res.is_error, res.content
    if res.structured_content is not None:
        return res.structured_content
    return json.loads(res.content[0].text)


class _EchoChat:
    def __init__(self, items: list[dict]) -> None:
        self.items = items

    def chat(self, messages, tools=None):  # noqa: ANN001
        return ChatReply(json.dumps({"items": self.items}, ensure_ascii=False))

    def describe(self) -> str:
        return "echo"


@pytest.fixture
def env(tmp_path: Path):
    store = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    svc = MemoryService(store, SH)
    inputs_api = Inputs(store, enabled=lambda: svc.feature_enabled("images"))
    yield store, svc, inputs_api, tmp_path
    store.close()


async def test_e2e_managed_reference_handoff_grant_revoke_and_correction(env) -> None:
    store, svc, inputs_api, tmp_path = env

    # Seed user's private local directory that must remain completely isolated.
    private_dir = tmp_path / "private_family"
    private_dir.mkdir()
    (private_dir / "private_secret.jpg").write_bytes(_jpeg_bytes())
    private_root = inputs_api.register(private_dir)
    inputs_api.scan(private_root)
    inputs_api.process()

    # Create a confirmed project decision fact.
    items = [{
        "type": "decision",
        "statement": "客厅尺寸决定为 3600x4200mm",
        "entities": [{"name": "客厅改造", "kind": "project"}],
    }]
    svc.context.report(OWNER, items=items)
    ContextOrganizer(svc.context, _EchoChat(items)).run_once()
    fact_row = svc.context.repo.one("SELECT id FROM ctx_facts ORDER BY id DESC LIMIT 1")
    assert fact_row is not None
    decision_fid = int(fact_row["id"])
    svc.context.confirm_fact(OWNER, decision_fid, action="confirm")
    proj_id = svc.context.repo.one(
        "SELECT entity_id FROM ctx_fact_entities WHERE fact_id=?", (decision_fid,),
    )["entity_id"]

    # Tokens for Assistant A (submitter) and Assistant B variants (readers).
    tok_a = store.add_token("assistant-a", ["work:read", "memory:write"])
    tok_b_work = store.add_token("assistant-b-work", ["work:read"])
    tok_b_read = store.add_token("assistant-b-reader", ["work:read", "memory:read"])
    tok_b_bounded = store.add_token("assistant-b-bounded", ["work:read", "memory:read"])

    p_a = store.verify_token(tok_a)
    p_b_work = store.verify_token(tok_b_work)
    p_b_read = store.verify_token(tok_b_read)
    p_b_bounded_raw = store.verify_token(tok_b_bounded)
    assert p_a and p_b_work and p_b_read and p_b_bounded_raw

    # Restrict assistant-b-bounded to the project via agent_access.
    class _FakeAdmin:
        rt = None

        def __init__(self, st: Store) -> None:
            self.store = st
        def _owner(self, p: Principal, what: str = "") -> None:
            assert "owner" in p.scopes

    agent_access.controls(
        _FakeAdmin(store), OWNER,
        {"name": "assistant-b-bounded", "token_id": p_b_bounded_raw.token_id, "revision": p_b_bounded_raw.revision,
         "projects": {str(proj_id): "read"}},
        write=True,
    )
    p_b_bounded = store.verify_token(tok_b_bounded)
    assert p_b_bounded and p_b_bounded.bounded

    mcp = build_mcp(svc, store.verify_token, None)
    png = _png_bytes()
    b64 = base64.b64encode(png).decode("ascii")

    # 1. Assistant A submits a reference image via MCP submit_reference linked to decision_fid.
    async with Client(build_mcp(svc, store.verify_token, p_a)) as client_a:
        sub = _payload(await client_a.call_tool("submit_reference", {
            "content_base64": b64,
            "filename": "/Users/secret/living_room_ref.png",
            "source_kind": "reference",
            "note": "浅色木纹参考图",
            "idempotency_key": "ref-1",
            "fact_id": decision_fid,
        }))
    assert sub["source_id"] == MANAGED_ROOT_ID
    assert sub["source_type"] == "managed"
    assert sub["submitted_by"] == "assistant-a"
    assert sub["source_kind"] == "reference"
    assert sub["origin"] == "agent_submitted"
    assert sub["occurred_at"] is None
    assert sub["time_basis"] == "unknown"
    assert sub["fact_id"] == decision_fid
    assert "16x12" in sub["body"]
    assert "/Users/secret" not in json.dumps(sub, ensure_ascii=False)
    assert "private_secret" not in json.dumps(sub, ensure_ascii=False)
    # Managed file stored in isolated db_path.parent/inputs/managed, never in private_dir.
    managed_files = list((tmp_path / "inputs" / "managed").glob("*.png"))
    assert len(managed_files) == 1
    assert not any(p.name.endswith(".png") for p in private_dir.iterdir())
    # Verify event kind is observation (never preference or user confirmation).
    ev_row = store._query("SELECT kind,processor FROM input_events WHERE id=?", (sub["event_id"],))[0]
    assert ev_row["kind"] == "observation"
    assert not store._query("SELECT 1 FROM ctx_facts WHERE type='preference'")

    # 2. Assistant B (work:read only) & Assistant B2 (ungranted) see ONLY the decision, zero leak of reference image.
    for reader in (p_b_work, p_b_read):
        async with Client(build_mcp(svc, store.verify_token, reader)) as c_reader:
            handoff = _payload(await c_reader.call_tool("get_handoff", {"project": "客厅改造"}))
            assert handoff["decisions"][0]["statement"] == "客厅尺寸决定为 3600x4200mm"
            assert handoff["linked_evidence"] == []
            linked = _payload(await c_reader.call_tool("list_linked_evidence", {"kind": "fact", "id": str(decision_fid)}))
            assert linked["items"] == []
            assert "浅色木纹参考图" not in json.dumps(handoff, ensure_ascii=False)
            assert MANAGED_ROOT_ID not in json.dumps(handoff, ensure_ascii=False)

    # 3. Grant summary on managed:references to Assistant B2 and B_bounded.
    inputs_api.grant(MANAGED_ROOT_ID, p_b_read.token_id, ["summary"])
    inputs_api.grant(MANAGED_ROOT_ID, p_b_bounded.token_id, ["summary"])

    # Bounded token STILL must not see input_event (input_access.authorize enforces non-bounded).
    async with Client(build_mcp(svc, store.verify_token, p_b_bounded)) as c_bounded:
        b_handoff = _payload(await c_bounded.call_tool("get_handoff", {"project": "客厅改造"}))
        assert b_handoff["decisions"][0]["id"] == decision_fid
        assert b_handoff["linked_evidence"] == []

    # Unbounded Assistant B2 now sees BOTH the decision and the managed reference provenance.
    async with Client(build_mcp(svc, store.verify_token, p_b_read)) as c_b2:
        matched = _payload(await c_b2.call_tool("list_input_events", {"text": "浅色木纹"}))
        assert [r["id"] for r in matched["items"]] == [sub["event_id"]]
        handoff2 = _payload(await c_b2.call_tool("get_handoff", {"project": "客厅改造"}))
        assert handoff2["decisions"][0]["id"] == decision_fid
        assert len(handoff2["linked_evidence"]) == 1
        le = handoff2["linked_evidence"][0]
        assert le["kind"] == "input_event" and le["id"] == sub["event_id"]
        assert le["detail"]["submitted_by"] == "assistant-a"
        assert le["detail"]["source_kind"] == "reference"
        assert le["detail"]["source_type"] == "managed"
        assert "浅色木纹参考图" in le["summary"]
        assert str(tmp_path) not in json.dumps(handoff2, ensure_ascii=False)

        listed2 = _payload(await c_b2.call_tool("list_linked_evidence", {"kind": "fact", "id": str(decision_fid)}))
        assert len(listed2["items"]) == 1 and listed2["items"][0]["id"] == sub["event_id"]
        # Original bytes still denied without "original" grant, and private local dir still isolated.
        orig_err = await c_b2.call_tool("read_input_original", {"event": sub["event_id"]})
        assert orig_err.is_error
        assert "private_secret" not in json.dumps(
            _payload(await c_b2.call_tool("list_input_events", {})), ensure_ascii=False,
        )

    # 4. Revoke grant from Assistant B2 -> reference disappears immediately.
    inputs_api.grant(MANAGED_ROOT_ID, p_b_read.token_id, [])
    async with Client(build_mcp(svc, store.verify_token, p_b_read)) as c_b2:
        assert not _payload(await c_b2.call_tool("list_input_events", {"text": "浅色木纹"}))["items"]
        handoff3 = _payload(await c_b2.call_tool("get_handoff", {"project": "客厅改造"}))
        assert handoff3["linked_evidence"] == []
        listed3 = _payload(await c_b2.call_tool("list_linked_evidence", {"kind": "fact", "id": str(decision_fid)}))
        assert listed3["items"] == []

    # 5. User correction: update fact & annotate input_event -> reflects customer preference, not user preference.
    svc.context.update_fact(
        OWNER, decision_fid,
        statement="客户偏好浅色木纹（非用户本人偏好），尺寸 3600x4200mm",
        reason="用户纠错：这是客户需求",
    )
    corrected_event_id = inputs_api.annotate(sub["event_id"], "客户偏好浅色木纹参考图（非用户本人偏好）")
    inputs_api.grant(MANAGED_ROOT_ID, p_b_read.token_id, ["summary"])
    async with Client(build_mcp(svc, store.verify_token, p_b_read)) as c_b2:
        handoff4 = _payload(await c_b2.call_tool("get_handoff", {"project": "客厅改造"}))
        assert "客户偏好浅色木纹" in handoff4["decisions"][0]["statement"]
        assert len(handoff4["linked_evidence"]) == 1
        corrected_le = handoff4["linked_evidence"][0]
        assert corrected_le["id"] == corrected_event_id
        assert corrected_le["detail"]["kind"] == "confirmation"
        assert corrected_le["detail"]["origin"] == "user_confirmed"
        assert corrected_le["detail"]["submitted_by"] == "assistant-a"
        assert corrected_le["detail"]["source_kind"] == "reference"
        assert corrected_le["summary"] == "客户偏好浅色木纹参考图（非用户本人偏好）"
    _ = mcp


def test_idempotency_conflict_and_ocr_graceful_skip(env) -> None:
    store, svc, inputs_api, _ = env
    p_a = store.verify_token(store.add_token("agent-a", ["memory:write"]))
    p_b = store.verify_token(store.add_token("agent-b", ["memory:write"]))
    assert p_a and p_b
    assert RapidOCRProcessor.available() is False  # Optional dependency not installed in test env.

    png1 = _png_bytes((10, 20, 30))
    png2 = _png_bytes((90, 80, 70))

    first = inputs_api.submit_managed_asset(p_a, data_bytes=png1, idempotency_key="same-key", note="first")
    assert first["deduplicated"] is False
    replay = inputs_api.submit_managed_asset(p_a, data_bytes=png1, idempotency_key="same-key", note="first")
    assert replay["deduplicated"] is True
    assert replay["event_id"] == first["event_id"]
    assert replay["version_id"] == first["version_id"]

    with pytest.raises(InvalidInput, match="idempotency_key"):
        inputs_api.submit_managed_asset(p_a, data_bytes=png2, idempotency_key="same-key")

    # Different actor can reuse the same idempotency_key safely.
    other = inputs_api.submit_managed_asset(p_b, data_bytes=png2, idempotency_key="same-key")
    assert other["deduplicated"] is False and other["event_id"] != first["event_id"]

    # Registering an OCR processor via ProcessorRegistry extracts text without changing core code.
    class _StubOCR:
        key = RapidOCRProcessor.key

        def describe(self, data: bytes) -> Finding:
            return Finding("OCR: 尺寸 3600mm", kind="observation", time_basis="unknown")

    register_processor(RapidOCRProcessor.key, _StubOCR)
    try:
        with_ocr = inputs_api.submit_managed_asset(p_a, data_bytes=_jpeg_bytes(), idempotency_key="ocr-key")
        assert with_ocr["ocr_state"] == "pending" and "3600mm" not in with_ocr["body"]
        assert inputs_api.process_ocr()
        assert not inputs_api.process_ocr()
        reader = store.verify_token(store.add_token("ocr-reader", ["memory:read"]))
        inputs_api.grant(MANAGED_ROOT_ID, reader.token_id, ["summary"])
        assert inputs_api.list_events(reader, text="3600MM")["items"][0]["id"] == with_ocr["event_id"]
        assert not inputs_api.list_events(reader, text="%")["items"]
        inputs_api.annotate(with_ocr["event_id"], "尺寸已更正为 3400mm")
        assert not inputs_api.list_events(reader, text="3600")["items"]
        assert inputs_api.list_events(reader, text="3400")["items"]
    finally:
        unregister_processor(RapidOCRProcessor.key)


async def test_cross_source_links_legacy_merge_and_live_auth(env) -> None:
    store, svc, inputs_api, tmp_path = env
    now = utcnow()
    src = store.ensure_source("mic", "mic")
    seg_id = store.add_segment(src, None, now, now, "zh", "原始转写：确认使用深色地板")
    mem_id = store.add_memory(src, "profile", "偏好记录：用户喜欢安静环境", created_at=now)
    items = [{"type": "note", "statement": "敏感医疗笔记", "sensitivity": "sensitive"}]
    svc.context.report(OWNER, items=items)
    ContextOrganizer(svc.context, _EchoChat(items)).run_once()
    sens_fid = int(svc.context.repo.one("SELECT id FROM ctx_facts ORDER BY id DESC LIMIT 1")["id"])

    work_items = [{"type": "progress", "statement": "完成户型测量", "entities": [{"name": "新房", "kind": "project"}]}]
    svc.context.report(OWNER, items=work_items)
    ContextOrganizer(svc.context, _EchoChat(work_items)).run_once()
    work_fid = int(svc.context.repo.one("SELECT id FROM ctx_facts ORDER BY id DESC LIMIT 1")["id"])
    work_mid = int(svc.context.repo.one("SELECT material_id FROM ctx_evidence WHERE fact_id=?", (work_fid,))["material_id"])

    # Managed asset + legacy input_links on a directory root.
    p_writer = store.verify_token(store.add_token("writer", ["read", "write"]))
    p_work_only = store.verify_token(store.add_token("work-only", ["work:read"]))
    p_work_tr = store.verify_token(store.add_token("work-tr", ["work:read", "transcript:read"]))
    assert p_writer and p_work_only and p_work_tr

    asset = inputs_api.submit_managed_asset(p_writer, data_bytes=_png_bytes(), fact_id=work_fid)
    ev_id = asset["event_id"]

    graph = EvidenceGraph(store, images_enabled=lambda: svc.feature_enabled("images"))
    # Link work_fid <-> mem_id and work_fid <-> sens_fid as OWNER.
    l_mem = graph.link(OWNER, SourceRef("fact", str(work_fid)), SourceRef("memory", str(mem_id)))
    graph.link(OWNER, SourceRef("fact", str(work_fid)), SourceRef("fact", str(sens_fid)))
    # Legacy input_links row linking ev_id <-> seg_id.
    with store._tx() as c:
        c.execute("INSERT INTO input_links(event, segment) VALUES(?,?)", (ev_id, seg_id))

    # list_links on ev_id merges evidence_links and legacy input_links.
    raw_ev_links = graph.list_links(SourceRef("input_event", ev_id))
    assert { (l["src_kind"], l["dst_kind"]) for l in raw_ev_links } == {("fact", "input_event"), ("input_event", "segment")}

    # work-only reader sees NO sensitive fact, NO profile memory, NO segment, NO ungranted input_event.
    assert graph.resolve_linked(p_work_only, SourceRef("fact", str(work_fid))) == []
    ev_res = svc.context.get_evidence(p_work_only, work_mid)
    assert ev_res["linked_evidence"] == []
    # Asking about an unauthorized root node returns [] without leaking.
    assert graph.resolve_linked(p_work_only, SourceRef("fact", str(sens_fid))) == []
    assert graph.resolve_linked(p_work_only, SourceRef("input_event", ev_id)) == []

    # work-tr reader linked to seg_id via legacy input_links (even if ev_id is not granted, seg_id on ev_id isn't reachable if root ev_id is denied!).
    assert graph.resolve_linked(p_work_tr, SourceRef("input_event", ev_id)) == []
    # Link work_fid <-> seg_id directly -> work-tr sees segment, work-only does not.
    graph.link(OWNER, SourceRef("fact", str(work_fid)), SourceRef("segment", str(seg_id)))
    assert len(graph.resolve_linked(p_work_tr, SourceRef("fact", str(work_fid)))) == 1
    assert graph.resolve_linked(p_work_only, SourceRef("fact", str(work_fid))) == []

    # Grant summary on managed root + disable images feature -> hidden when disabled, visible when enabled.
    inputs_api.grant(MANAGED_ROOT_ID, p_writer.token_id, ["summary"])
    assert len(graph.resolve_linked(p_writer, SourceRef("fact", str(work_fid)))) == 3  # input_event + mem_id + seg_id (not sens_fid)
    ev_writer = svc.context.get_evidence(p_writer, work_mid)
    assert len(ev_writer["linked_evidence"]) == 3
    svc.feature_enabled = lambda name: False
    assert len(graph.resolve_linked(p_writer, SourceRef("fact", str(work_fid)))) == 2  # input_event hidden when images disabled
    svc.feature_enabled = lambda name: True

    # MCP link_evidence refuses to link an unauthorized sensitive fact.
    async with Client(build_mcp(svc, store.verify_token, p_writer)) as c_writer:
        err = await c_writer.call_tool("link_evidence", {
            "src_kind": "fact", "src_id": str(work_fid),
            "dst_kind": "fact", "dst_id": str(sens_fid),
        })
        assert err.is_error and "not_found" in err.content[0].text

    # Unlink works and removes link cleanly.
    assert graph.unlink(OWNER, l_mem["id"]) is True
    assert all(item["kind"] != "memory" for item in graph.resolve_linked(p_writer, SourceRef("fact", str(work_fid))))


def test_mixed_dependencies_invalidation(env) -> None:
    store, svc, inputs_api, _ = env
    now = utcnow()
    src = store.ensure_source("mic", "mic")
    seg_id = store.add_segment(src, None, now, now, "zh", "初始转写")
    mem_id = store.add_memory(src, "summary", "初始记忆", created_at=now)
    items = [{"type": "decision", "statement": "初始决定", "entities": [{"name": "项目X", "kind": "project"}]}]
    svc.context.report(OWNER, items=items)
    ContextOrganizer(svc.context, _EchoChat(items)).run_once()
    fid = int(svc.context.repo.one("SELECT id FROM ctx_facts ORDER BY id DESC LIMIT 1")["id"])
    svc.context.confirm_fact(OWNER, fid, action="confirm")

    p_reader = store.verify_token(store.add_token("reader", ["read", "write"]))
    assert p_reader
    asset = inputs_api.submit_managed_asset(p_reader, data_bytes=_png_bytes())
    ev_id = asset["event_id"]
    inputs_api.grant(MANAGED_ROOT_ID, p_reader.token_id, ["summary"])

    graph = EvidenceGraph(store)
    refs = [
        SourceRef("fact", str(fid)),
        SourceRef("memory", str(mem_id)),
        SourceRef("segment", str(seg_id)),
        SourceRef("input_event", ev_id),
    ]
    assert graph.record_dependencies("insight", "ins-1", refs) == 4
    assert graph.validate_dependencies(p_reader, "insight", "ins-1") is True

    # Missing images feature -> invalid.
    assert graph.validate_dependencies(p_reader, "insight", "ins-1", images_enabled=lambda: False) is False
    # Revoked grant -> invalid; re-grant -> valid again (because dep_digest is content-based).
    inputs_api.grant(MANAGED_ROOT_ID, p_reader.token_id, [])
    assert graph.validate_dependencies(p_reader, "insight", "ins-1") is False
    inputs_api.grant(MANAGED_ROOT_ID, p_reader.token_id, ["summary"])
    assert graph.validate_dependencies(p_reader, "insight", "ins-1") is True

    # Fact updated (content changed) -> digest mismatch -> invalid.
    svc.context.update_fact(OWNER, fid, statement="修改后的决定", reason="变更")
    assert graph.validate_dependencies(p_reader, "insight", "ins-1") is False

    # Re-record with current digests, then test input_event replacement via annotate -> invalid.
    assert graph.record_dependencies("insight", "ins-2", refs) == 4
    assert graph.validate_dependencies(p_reader, "insight", "ins-2") is True
    inputs_api.annotate(ev_id, "用户更正图片说明")
    assert graph.validate_dependencies(p_reader, "insight", "ins-2") is False

    # Test segment reading update invalidates segment dependency.
    assert graph.record_dependencies("insight", "ins-3", [SourceRef("segment", str(seg_id))]) == 1
    assert graph.validate_dependencies(p_reader, "insight", "ins-3") is True
    with store._tx() as c:
        c.execute("INSERT INTO ctx_transcript_readings(segment_id, reading) VALUES(?,?)", (seg_id, "校对后转写"))
    assert graph.validate_dependencies(p_reader, "insight", "ins-3") is False

    # Nonexistent derived_id -> False; revoked token -> False.
    assert graph.validate_dependencies(p_reader, "insight", "missing") is False
    store.revoke_token("reader")
    assert graph.validate_dependencies(p_reader, "insight", "ins-3") is False


@pytest.mark.parametrize("automatic", [False, True])
def test_managed_snapshot_is_portable_and_checked(env, automatic):
    from locket_server.recovery import restore_snapshot
    from contextlib import closing
    import sqlite3
    store, _, inputs_api, root = env
    data = _jpeg_bytes()
    p = store.verify_token(store.add_token("uploader", ["memory:write"]))
    saved = inputs_api.submit_managed_asset(p, data_bytes=data)
    snapshot = store.auto_backup(root / "backups") if automatic else store.backup(root / "manual.sqlite3")
    assert snapshot
    original = snapshot.read_bytes()
    next((root / "inputs/managed").glob("*.jpg")).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="受管图片"):
        store.backup(snapshot)
    assert snapshot.read_bytes() == original
    target = root / "restore"
    restore_snapshot(snapshot, target)
    assert next((target / "inputs/managed").glob("*.jpg")).read_bytes() == data
    with closing(sqlite3.connect(target / "locket.sqlite3")) as db:
        assert db.execute("SELECT enabled FROM input_roots").fetchone()[0] == 0
        assert db.execute("SELECT version FROM input_events").fetchone()[0] == saved["version_id"]
    with closing(Store(target / "locket.sqlite3", target / "audio")) as restored:
        inputs = Inputs(restored)
        inputs.enable(MANAGED_ROOT_ID, True)
        assert inputs.submit_managed_asset(OWNER, data_bytes=_png_bytes())["version_id"]
    with closing(sqlite3.connect(snapshot)) as db:
        db.execute("UPDATE update_assets SET payload=x'00'")
        db.commit()
    with pytest.raises(ValueError, match="受管图片"):
        restore_snapshot(snapshot, root / "bad")
    assert not (root / "bad").exists()


@pytest.mark.parametrize("outcome", ["failed", "empty", "corrected", "revoked"])
def test_managed_ocr_late_result(env, outcome):
    store, _, inputs_api, _ = env
    p = store.verify_token(store.add_token("uploader", ["memory:write"]))
    class Processor:
        def describe(self, data):
            if outcome == "failed":
                raise ValueError("PRIVATE")
            if outcome == "corrected":
                inputs_api.annotate(item["event_id"], "已更正")
            if outcome == "revoked":
                store.revoke_token("uploader")
            return Finding("OCR: 无可识别文字" if outcome == "empty" else "PRIVATE")
    register_processor(RapidOCRProcessor.key, Processor)
    try:
        item = inputs_api.submit_managed_asset(p, data_bytes=_jpeg_bytes())
        assert item["ocr_state"] == "pending" and inputs_api.process_ocr()
        row = store._query("SELECT state,body FROM managed_ocr j JOIN input_events e ON j.event=e.id")[0]
        assert row["state"] == (outcome if outcome in ("failed","empty") else "cancelled")
        assert "PRIVATE" not in row["body"]
    finally:
        unregister_processor(RapidOCRProcessor.key)


def test_same_photo_keeps_each_submitter_after_correction(env):
    store, _, api, _ = env
    a, b = [store.verify_token(store.add_token(name, ["memory:write","memory:read"])) for name in ("alice","bob")]
    first = api.submit_managed_asset(a, data_bytes=_jpeg_bytes())
    second = api.submit_managed_asset(b, data_bytes=_jpeg_bytes())
    assert first["version_id"] == second["version_id"]
    corrected = api.annotate(first["event_id"], "已核对")
    api.grant(MANAGED_ROOT_ID, a.token_id, ["summary"])
    assert {i["id"]:i["submitted_by"] for i in api.list_events(a)["items"]} == {
        corrected:"alice", second["event_id"]:"bob"}

"""Tests for cross-layer correction and person propagation (L1, L2, L3)."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from locket_server.context.api import context_routes
from locket_server.context.organizer import ContextOrganizer
from locket_server.context.propagation import (
    BATCHES_KEY,
    INSIGHTS_DIRTY_KEY,
    PERSON_CAL_KEY,
    apply_term_propagation,
    extract_changed_pair,
    get_insights_dirty,
    is_safe_term,
    pending_person_calibration_wait_s,
    preview_term_propagation,
    replace_term_safe,
    run_person_calibrations,
    undo_propagation_batch,
)
from locket_server.context.review import decide_transcript, people_directory
from locket_server.context.service import ContextService
from locket_server.llm import ChatReply
from locket_server.proactive_insights import ProactiveInsightAnalyzer
from locket_server.service import InvalidInput, MemoryService
from locket_server.store import Principal, Store
from locket_server.summarize import Summarizer
from locket_server.timeutil import to_iso, utcnow

SH = ZoneInfo("Asia/Shanghai")


@pytest.fixture()
def store(tmp_path: Path) -> Store:
    s = Store(tmp_path / "locket.sqlite3", tmp_path / "audio")
    yield s
    s.close()


@pytest.fixture()
def owner() -> Principal:
    return Principal(name="owner", scopes=frozenset({"owner"}))


@pytest.fixture()
def reader() -> Principal:
    return Principal(name="agent-read", scopes=frozenset({"work:read", "life:read"}))


@pytest.fixture()
def ctx(store: Store) -> ContextService:
    return ContextService(store, SH)


@pytest.fixture()
def mem_svc(store: Store) -> MemoryService:
    return MemoryService(store, SH)


def _seed_source(store: Store, name: str = "macos", kind: str = "mic") -> int:
    with store._tx() as c:
        row = c.execute("SELECT id FROM sources WHERE name = ?", (name,)).fetchone()
        if row:
            return int(row[0])
        return int(c.execute("INSERT INTO sources(name, kind) VALUES (?, ?)", (name, kind)).lastrowid)


def _seed_entity(store: Store, name: str, kind: str = "person", attrs: dict | None = None) -> int:
    now = to_iso(utcnow())
    with store._tx() as c:
        return int(c.execute(
            "INSERT INTO ctx_entities(kind, canonical_name, norm_name, attrs, confirmed, status, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, 1, 'active', ?, ?)",
            (kind, name, name.casefold(), json.dumps(attrs or {}, ensure_ascii=False), now, now),
        ).lastrowid)


def _seed_fact(
    store: Store,
    ctx: ContextService,
    statement: str,
    *,
    ftype: str = "note",
    origin: str = "organizer_inferred",
    state: str = "confirmed",
    sensitivity: str = "normal",
    entity_ids: list[int] | None = None,
    event_at=None,
) -> int:
    now = event_at or utcnow()
    with store._tx() as c:
        return ctx.repo.insert_fact(
            c,
            type=ftype,
            statement=statement,
            topic_key="",
            event_at=now,
            due_at=None,
            received_at=now,
            state=state,
            origin=origin,
            sensitivity=sensitivity,
            supersedes=None,
            conflict_of=None,
            owner_token="test",
            source_client="test",
            entity_ids=entity_ids or [],
            material_id=None,
            organized=True,
            now=now,
            actor="organizer",
        )


def _seed_active_insight(store: Store, iid: str, summary: str, detail: str, evidence: list[dict] | None = None) -> None:
    now = to_iso(utcnow())
    with store._tx() as c:
        c.execute(
            "INSERT INTO insight_items(id, kind, topic_key, entity_id, summary, detail, origin, state,"
            " confidence, evidence_json, reason, suppressed_until, created_at, updated_at)"
            " VALUES (?, 'proactive_advice', ?, NULL, ?, ?, 'inference', 'active', 0.85, ?, '', NULL, ?, ?)",
            (iid, f"proactive_advice:connection:{iid}", summary, detail, json.dumps(evidence or []), now, now),
        )


class _StubChat:
    model = "stub-model"
    context_window = 32768
    output_tokens = 4096

    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.calls: list[list[dict]] = []

    def chat(self, messages, tools=None):  # noqa: ANN001
        self.calls.append(messages)
        return ChatReply(json.dumps(self.payload, ensure_ascii=False))

    def describe(self) -> str:
        return self.model


# ---- 1. Term helpers & overlap safety ----


def test_replace_term_safe_and_boundaries() -> None:
    assert replace_term_safe("张三丰和张三一起开会", "张三", "张三丰") == "张三丰和张三丰一起开会"
    assert replace_term_safe("张三丰已经到了", "张三", "张三丰") == "张三丰已经到了"
    assert replace_term_safe("Check email and ai model", "ai", "AI") == "Check email and AI model"
    assert replace_term_safe("互汇宝缴费，互汇宝续费", "互汇宝", "沪惠保") == "沪惠保缴费，沪惠保续费"
    assert is_safe_term("说话人13") is True
    assert is_safe_term("的") is False
    assert is_safe_term("我们") is False
    assert is_safe_term("123") is False
    assert extract_changed_pair("昨天讨论了互汇宝续费", "昨天讨论了沪惠保续费") == ("互汇宝", "沪惠保")
    assert extract_changed_pair("金额改为100元", "金额改为200元") is None


# ---- 2. L1 person rename & merge + undo ----


def test_l1_person_rename_propagates_and_undoes(store: Store, ctx: ContextService, owner: Principal) -> None:
    src_id = _seed_source(store)
    now = utcnow()
    now_iso = to_iso(now)
    eid = _seed_entity(store, "说话人13", "person")
    fid = _seed_fact(store, ctx, "说话人13提到下周要交合同", entity_ids=[eid], event_at=now)
    _seed_active_insight(store, "ins1", "说话人13的合同进度", "记得跟进说话人13的合同。")

    with store._tx() as c:
        c.execute(
            "INSERT INTO voice_samples(person, label, vector, dim, model, created_at) VALUES (?, '', X'00', 1, 'cam', ?)",
            ("说话人13", now_iso),
        )
        sid = int(c.execute(
            "INSERT INTO segments(source_id, started_at, ended_at, text, speaker, speaker_label, speaker_confirmed)"
            " VALUES (?, ?, ?, '说话人13说下周交合同', 'other', 'person:说话人13', 1)",
            (src_id, now_iso, to_iso(now + timedelta(seconds=5))),
        ).lastrowid)
        details = {
            "participants": ["person:说话人13"],
            "polished_transcript": [{"speaker": "说话人13", "text": "下周交合同", "segment_ids": [sid]}],
        }
        mid = int(c.execute(
            "INSERT INTO memories(source_id, created_at, kind, title, text, details)"
            " VALUES (?, ?, 'summary', '说话人13聊合同', '说话人13提到下周交合同', ?)",
            (src_id, now_iso, json.dumps(details, ensure_ascii=False)),
        ).lastrowid)
        c.execute("INSERT INTO summary_state(memory_id, linked) VALUES (?, 1)", (mid,))
        c.execute("INSERT INTO summary_segments(memory_id, segment_id) VALUES (?, ?)", (mid, sid))
        c.execute("INSERT INTO memory_tags(memory_id, type, value) VALUES (?, 'person', '说话人13')", (mid,))

    res = ctx.update_entity(owner, eid, name="方老师")
    batch = res["propagation"]["batch"]
    assert batch["batch_id"]
    assert batch["updated"]["facts"] == 1
    assert batch["updated"]["memories"] == 1
    assert batch["updated"]["segments"] == 1
    assert batch["updated"]["insights"] == 1
    assert batch["updated"]["voice_samples"] == 1

    # Raw ASR text is untouched
    assert store._query("SELECT text FROM segments WHERE id = ?", (sid,))[0][0] == "说话人13说下周交合同"
    assert store._query("SELECT speaker_label FROM segments WHERE id = ?", (sid,))[0][0] == "person:方老师"
    assert store._query("SELECT person FROM voice_samples")[0][0] == "方老师"
    assert store._query("SELECT value FROM memory_tags WHERE memory_id = ? AND type = 'person'", (mid,))[0][0] == "方老师"
    # Automatic memory keeps edited_at NULL
    mem_row = store._query("SELECT title, text, details, edited_at FROM memories WHERE id = ?", (mid,))[0]
    assert mem_row[0] == "方老师聊合同"
    assert mem_row[1] == "方老师提到下周交合同"
    assert json.loads(mem_row[2])["participants"] == ["person:方老师"]
    assert json.loads(mem_row[2])["polished_transcript"][0]["speaker"] == "方老师"
    assert mem_row[3] is None
    # Fact & FTS updated
    assert store._query("SELECT statement FROM ctx_facts WHERE id = ?", (fid,))[0][0] == "方老师提到下周要交合同"
    assert store._query("SELECT rowid FROM ctx_facts_fts WHERE ctx_facts_fts MATCH '\"方老师\"'")
    # Active insight updated
    ins = store._query("SELECT summary, detail FROM insight_items WHERE id = 'ins1'")[0]
    assert "方老师" in ins[0] and "方老师" in ins[1]
    # Dirty flag set because active insight exists
    assert get_insights_dirty(store) is not None
    # Batch stores compact edit_id reference instead of duplicating details payload
    batches = json.loads(store._query("SELECT value FROM app_kv WHERE key = ?", (BATCHES_KEY,))[0][0])
    target_batch = next(b for b in batches if b["batch_id"] == batch["batch_id"])
    assert "edit_id" in target_batch["memories"][0]
    assert "details" not in target_batch["memories"][0]

    # Undo restores downstream records
    undo_res = undo_propagation_batch(store, ctx, owner, batch_id=batch["batch_id"])
    assert undo_res["undone"] is True
    assert store._query("SELECT speaker_label FROM segments WHERE id = ?", (sid,))[0][0] == "person:说话人13"
    assert store._query("SELECT person FROM voice_samples")[0][0] == "说话人13"
    assert store._query("SELECT statement FROM ctx_facts WHERE id = ?", (fid,))[0][0] == "说话人13提到下周要交合同"
    assert store._query("SELECT text FROM memories WHERE id = ?", (mid,))[0][0] == "说话人13提到下周交合同"
    assert store._query("SELECT summary FROM insight_items WHERE id = 'ins1'")[0][0] == "说话人13的合同进度"


def test_l1_person_merge_merges_note_and_renames(store: Store, ctx: ContextService, owner: Principal) -> None:
    keep_id = _seed_entity(store, "方老师", "person", {"note": "声乐老师"})
    drop_id = _seed_entity(store, "老方", "person", {"note": "周五上课"})
    fid = _seed_fact(store, ctx, "老方建议加强气息训练", entity_ids=[drop_id])
    res = ctx.merge_entities(owner, keep_id, drop_id)
    assert res["kept"] == keep_id and res["merged"] == drop_id
    assert res["propagation"]["calibration_queued"] is True
    kattrs = json.loads(store._query("SELECT attrs FROM ctx_entities WHERE id = ?", (keep_id,))[0][0])
    assert "声乐老师" in kattrs["note"] and "周五上课" in kattrs["note"]
    assert store._query("SELECT statement FROM ctx_facts WHERE id = ?", (fid,))[0][0] == "方老师建议加强气息训练"
    # Old name preserved as confirmed alias
    aliases = [a["alias"] for a in ctx.repo.aliases(keep_id) if a["confirmed"]]
    assert "老方" in aliases


# ---- 3. L3 preview, apply, human protection, glossary, undo ----


def test_l3_term_propagation_respects_human_edits_and_raw_asr(
    store: Store, ctx: ContextService, owner: Principal,
) -> None:
    src_id = _seed_source(store)
    now = utcnow()
    now_iso = to_iso(now)
    f_auto = _seed_fact(store, ctx, "准备购买互汇宝保险", origin="organizer_inferred")
    f_human = _seed_fact(store, ctx, "已确认互汇宝缴费截止日期", origin="user_confirmed")
    _seed_active_insight(store, "ins_l3", "互汇宝提醒", "留意互汇宝自动续费")

    with store._tx() as c:
        sid = int(c.execute(
            "INSERT INTO segments(source_id, started_at, ended_at, text, speaker)"
            " VALUES (?, ?, ?, '明年继续买互汇宝', 'me')",
            (src_id, now_iso, to_iso(now + timedelta(seconds=3))),
        ).lastrowid)
        m_auto = int(c.execute(
            "INSERT INTO memories(source_id, created_at, kind, title, text)"
            " VALUES (?, ?, 'summary', '互汇宝讨论', '讨论互汇宝续费')",
            (src_id, now_iso),
        ).lastrowid)
        m_human = int(c.execute(
            "INSERT INTO memories(source_id, created_at, kind, title, text, edited_at, edited_by)"
            " VALUES (?, ?, 'summary', '手改摘要', '我手改过互汇宝说明', ?, 'owner')",
            (src_id, now_iso, now_iso),
        ).lastrowid)

    prev = preview_term_propagation(store, ctx, owner, old_term="互汇宝", new_term="沪惠保")
    assert prev["counts"]["facts"] == 2
    assert prev["counts"]["memories"] == 2
    assert prev["counts"]["segments"] == 1
    assert prev["counts"]["insights"] == 1
    assert prev["counts"]["human_edited_total"] == 2

    applied = apply_term_propagation(store, ctx, owner, old_term="互汇宝", new_term="沪惠保", include_human_edited=False)
    assert applied["updated"]["facts"] == 1
    assert applied["updated"]["memories"] == 1
    assert applied["updated"]["segments"] == 1
    assert applied["updated"]["insights"] == 1
    assert applied["skipped_human_edited"] == 2

    # Human-edited untouched
    assert "互汇宝" in store._query("SELECT statement FROM ctx_facts WHERE id = ?", (f_human,))[0][0]
    assert "互汇宝" in store._query("SELECT text FROM memories WHERE id = ?", (m_human,))[0][0]
    # Auto updated & raw ASR preserved
    assert "沪惠保" in store._query("SELECT statement FROM ctx_facts WHERE id = ?", (f_auto,))[0][0]
    assert "沪惠保" in store._query("SELECT text FROM memories WHERE id = ?", (m_auto,))[0][0]
    assert store._query("SELECT edited_at FROM memories WHERE id = ?", (m_auto,))[0][0] is None
    assert store._query("SELECT text FROM segments WHERE id = ?", (sid,))[0][0] == "明年继续买互汇宝"
    assert store._query("SELECT reading FROM ctx_transcript_readings WHERE segment_id = ?", (sid,))[0][0] == "明年继续买沪惠保"
    # Glossary learned for future summaries
    assert ("互汇宝", "沪惠保") in store.learned_corrections()

    # Undo restores reading row removal and auto records
    undo_propagation_batch(store, ctx, owner, batch_id=applied["batch_id"])
    assert "互汇宝" in store._query("SELECT statement FROM ctx_facts WHERE id = ?", (f_auto,))[0][0]
    assert store._query("SELECT reading FROM ctx_transcript_readings WHERE segment_id = ?", (sid,)) == []
    assert "互汇宝" in store._query("SELECT summary FROM insight_items WHERE id = 'ins_l3'")[0][0]


# ---- 4. Step 2 closed loop: summary/transcript/speaker -> voice material & insights ----


def test_memory_edit_syncs_polished_and_queues_voice_material(
    store: Store, ctx: ContextService, mem_svc: MemoryService, owner: Principal,
) -> None:
    src_id = _seed_source(store)
    now = utcnow()
    now_iso = to_iso(now)
    with store._tx() as c:
        sid = int(c.execute(
            "INSERT INTO segments(source_id, started_at, ended_at, text, speaker)"
            " VALUES (?, ?, ?, '准备提交互汇宝材料', 'me')",
            (src_id, now_iso, to_iso(now + timedelta(seconds=4))),
        ).lastrowid)
        details = {"polished_transcript": [{"speaker": "我", "text": "准备提交互汇宝材料", "segment_ids": [sid]}]}
        mid = int(c.execute(
            "INSERT INTO memories(source_id, created_at, kind, title, text, details)"
            " VALUES (?, ?, 'summary', '保险沟通', '准备提交互汇宝材料', ?)",
            (src_id, now_iso, json.dumps(details, ensure_ascii=False)),
        ).lastrowid)
        c.execute("INSERT INTO summary_state(memory_id, linked) VALUES (?, 1)", (mid,))
        c.execute("INSERT INTO summary_segments(memory_id, segment_id) VALUES (?, ?)", (mid, sid))
    # Also create another summary mentioning 互汇宝 to verify suggestion return
    with store._tx() as c:
        c.execute(
            "INSERT INTO memories(source_id, created_at, kind, title, text)"
            " VALUES (?, ?, 'summary', '旧记录', '去年也买了互汇宝')",
            (src_id, now_iso),
        )
    _seed_active_insight(store, "ins_mem", "保险", "关于互汇宝")

    updated = mem_svc.update_memory(owner, f"m:{mid}", text="准备提交沪惠保材料", user_edit=True)
    # Polished transcript synced in-place
    assert "沪惠保" in updated["details"]["polished_transcript"][0]["text"]
    # Voice ctx_material queued for downstream organizer
    mat = store._query("SELECT body, organize_state FROM ctx_materials WHERE source_type = 'voice'")[0]
    assert "沪惠保" in mat[0] and mat[1] == "pending"
    # Active insight marked dirty
    assert get_insights_dirty(store) is not None
    # Suggestion returned for remaining historical mention
    assert updated["propagation"]["suggestions"][0]["old_term"] == "互汇宝"


def test_edited_summary_speaker_and_transcript_still_requeue_voice_material(
    store: Store, ctx: ContextService, owner: Principal,
) -> None:
    src_id = _seed_source(store)
    now = utcnow()
    now_iso = to_iso(now)
    with store._tx() as c:
        sid = int(c.execute(
            "INSERT INTO segments(source_id, started_at, ended_at, text, speaker, speaker_label)"
            " VALUES (?, ?, ?, '明天发互汇宝方案', 'other', 'person:说话人1')",
            (src_id, now_iso, to_iso(now + timedelta(seconds=4))),
        ).lastrowid)
        details = {"polished_transcript": [{"speaker": "说话人1", "text": "明天发互汇宝方案", "segment_ids": [sid]}]}
        mid = int(c.execute(
            "INSERT INTO memories(source_id, created_at, kind, title, text, details, edited_at, edited_by)"
            " VALUES (?, ?, 'summary', '方案', '明天发互汇宝方案', ?, ?, 'owner')",
            (src_id, now_iso, json.dumps(details, ensure_ascii=False), now_iso),
        ).lastrowid)
        c.execute("INSERT INTO summary_state(memory_id, linked) VALUES (?, 1)", (mid,))
        c.execute("INSERT INTO summary_segments(memory_id, segment_id) VALUES (?, ?)", (mid, sid))
        mat_id = int(c.execute(
            "INSERT INTO ctx_materials(source_type, source_client, token_name, occurred_at, received_at,"
            " sensitivity, body, organize_state, content_hash)"
            " VALUES ('voice', 'macos', 'voice', ?, ?, 'normal', 'old', 'done', 'dh-voice-1')",
            (now_iso, now_iso),
        ).lastrowid)
        c.execute("INSERT INTO ctx_voice_segments(segment_id, material_id) VALUES (?, ?)", (sid, mat_id))

    store.set_segment_speaker([f"s:{sid}"], "方老师")
    assert store._query("SELECT organize_state FROM ctx_materials WHERE id = ?", (mat_id,))[0][0] == "pending"
    det = json.loads(store._query("SELECT details FROM memories WHERE id = ?", (mid,))[0][0])
    assert det["polished_transcript"][0]["speaker"] == "方老师"

    with store._tx() as c:
        c.execute("UPDATE ctx_materials SET organize_state = 'done' WHERE id = ?", (mat_id,))
    tr_res = decide_transcript(
        ctx, owner, review_id=None, segment_id=sid, action="edit",
        reading="明天发沪惠保方案", expected="明天发互汇宝方案",
    )
    assert tr_res["reading"] == "明天发沪惠保方案"
    assert store._query("SELECT organize_state FROM ctx_materials WHERE id = ?", (mat_id,))[0][0] == "pending"


def test_proactive_insights_dirty_bypasses_cooldown_after_debounce(
    store: Store, owner: Principal,
) -> None:
    clock = [utcnow()]
    ctx = ContextService(store, SH, now_fn=lambda: clock[0])
    fid = _seed_fact(store, ctx, "Alpha 上线准备中", ftype="progress", event_at=clock[0])
    chat = _StubChat({"insights": [{
        "topic_key": "alpha-check",
        "category": "risk",
        "title": "关注上线准备",
        "advice": "检查 Alpha 依赖项。",
        "evidence": [f"F{fid}"],
    }]})
    analyzer = ProactiveInsightAnalyzer(store, lambda: SH, lambda: chat, lambda: True, now_fn=lambda: clock[0])
    assert analyzer.run_once()["ran"] is True
    assert len(chat.calls) == 1

    # Normal cooldown still active without dirty flag
    clock[0] += timedelta(minutes=10)
    assert analyzer.run_once()["skipped"] == "cooldown"

    # Update fact -> marks active insight dirty
    ctx.update_fact(owner, fid, statement="Alpha 已经回滚")
    assert get_insights_dirty(store) is not None
    # Within 20s debounce window -> skipped as debounce
    assert analyzer.run_once()["skipped"] == "debounce"
    # After debounce (and >=60s since last run) -> refreshes immediately and clears dirty flag
    clock[0] += timedelta(seconds=30)
    res = analyzer.run_once()
    assert res["ran"] is True
    assert len(chat.calls) == 2
    assert get_insights_dirty(store) is None


# ---- 5. Step 3: person note calibration & prompt injection ----


def test_person_note_calibration_and_prompt_injection(
    store: Store, ctx: ContextService, owner: Principal,
) -> None:
    src_id = _seed_source(store)
    now = utcnow()
    now_iso = to_iso(now)
    eid = _seed_entity(store, "方老师", "person")
    f_auto = _seed_fact(store, ctx, "周末找方老师沟通课程安排", origin="organizer_inferred", entity_ids=[eid], event_at=now)
    f_human = _seed_fact(store, ctx, "手改：周末去方老师家", origin="user_confirmed", entity_ids=[eid], event_at=now)
    with store._tx() as c:
        m_auto = int(c.execute(
            "INSERT INTO memories(source_id, created_at, kind, title, text)"
            " VALUES (?, ?, 'summary', '周末安排', '提到和方老师确认上课时间')",
            (src_id, now_iso),
        ).lastrowid)
        c.execute("INSERT INTO memory_tags(memory_id, type, value) VALUES (?, 'person', '方老师')", (m_auto,))

    upd = ctx.update_entity(owner, eid, attrs={"note": "我的声乐老师"})
    assert upd["propagation"]["calibration_queued"] is True
    assert store._query("SELECT value FROM app_kv WHERE key = ?", (PERSON_CAL_KEY,))

    # people_directory exposes note
    pdir = people_directory(ctx, owner, 0)
    assert any(item["id"] == eid and item["note"] == "我的声乐老师" for item in pdir["people"])

    # ContextOrganizer._known_entities_block includes note
    org = ContextOrganizer(ctx, None)
    block, _ = org._known_entities_block()
    assert "[备注: 我的声乐老师]" in block

    # Summarizer._matching_person_notes includes note
    summ = Summarizer(store, None, SH)
    from locket_server.store import Segment
    seg = Segment(1, "macos", now, now + timedelta(seconds=3), "zh", "方老师让我练发声", "other", "person:方老师", True)
    assert summ._matching_person_notes([seg], seg.text) == [("方老师", "我的声乐老师")]

    # Run debounced L2 calibration
    cal_chat = _StubChat({
        "fact_updates": [
            {"id": f_auto, "statement": "周末找声乐老师方老师沟通课程安排", "reason": "补充身份"},
            {"id": f_human, "statement": "不应被覆盖", "reason": "测试越界"},
        ],
        "memory_updates": [
            {"id": m_auto, "title": "声乐课安排", "text": "提到和声乐老师方老师确认上课时间", "reason": "补充身份"},
        ],
    })
    assert run_person_calibrations(ctx, cal_chat, now + timedelta(seconds=5), debounce_s=15.0) == 0
    assert run_person_calibrations(ctx, cal_chat, now + timedelta(seconds=20), debounce_s=15.0) == 1
    assert store._query("SELECT statement FROM ctx_facts WHERE id = ?", (f_auto,))[0][0] == "周末找声乐老师方老师沟通课程安排"
    assert store._query("SELECT statement FROM ctx_facts WHERE id = ?", (f_human,))[0][0] == "手改：周末去方老师家"
    mrow = store._query("SELECT title, text, edited_at FROM memories WHERE id = ?", (m_auto,))[0]
    assert mrow[0] == "声乐课安排" and "声乐老师" in mrow[1] and mrow[2] is None
    assert store._query("SELECT value FROM app_kv WHERE key = ?", (PERSON_CAL_KEY,)) == []


# ---- 6. API routes & permission check ----


def test_propagation_api_routes_and_permissions(
    store: Store, ctx: ContextService, mem_svc: MemoryService, owner: Principal, reader: Principal,
) -> None:
    _seed_fact(store, ctx, "需要检查互汇宝保单", origin="organizer_inferred")
    handlers = {(m, path): fn for m, path, fn in context_routes(mem_svc)}
    preview_fn = handlers[("POST", "/context/propagation/preview")]
    apply_fn = handlers[("POST", "/context/propagation/apply")]
    undo_fn = handlers[("POST", "/context/propagation/undo")]

    with pytest.raises(Exception):
        preview_fn(reader, {"old_term": "互汇宝", "new_term": "沪惠保"})
    with pytest.raises(InvalidInput):
        apply_fn(owner, {"old_term": "的", "new_term": "地"})

    prev = preview_fn(owner, {"old_term": "互汇宝", "new_term": "沪惠保"})
    assert prev["counts"]["facts"] == 1
    app = apply_fn(owner, {"old_term": "互汇宝", "new_term": "沪惠保"})
    assert app["updated"]["facts"] == 1
    und = undo_fn(owner, {"batch_id": app["batch_id"]})
    assert und["undone"] is True and und["restored"]["facts"] == 1


def test_review_fixes_retry_hints_and_sensitive_edit_scope(
    store: Store, owner: Principal,
) -> None:
    clock = [utcnow()]
    ctx = ContextService(store, SH, now_fn=lambda: clock[0])

    # 1. Dirty proactive insight within 60s min interval returns debounce + retry_after_s
    fid = _seed_fact(store, ctx, "Alpha 上线准备中", ftype="progress", event_at=clock[0])
    chat = _StubChat({"insights": [{
        "topic_key": "alpha-retry",
        "category": "risk",
        "title": "关注上线准备",
        "advice": "检查依赖。",
        "evidence": [f"F{fid}"],
    }]})
    analyzer = ProactiveInsightAnalyzer(store, lambda: SH, lambda: chat, lambda: True, now_fn=lambda: clock[0])
    assert analyzer.run_once()["ran"] is True
    clock[0] += timedelta(seconds=5)
    ctx.update_fact(owner, fid, statement="Alpha 已暂停")
    clock[0] += timedelta(seconds=25)  # past 20s debounce, still < 60s since last run
    res = analyzer.run_once()
    assert res["ran"] is False
    assert res["skipped"] == "debounce"
    assert res["retry_after_s"] >= 1

    # 2. Pending person calibration reports wait time and ContextOrganizer.tick returns calibration_retry_s
    eid = _seed_entity(store, "林同学", "person")
    _seed_fact(store, ctx, "和林同学确认时间", origin="organizer_inferred", entity_ids=[eid], event_at=clock[0])
    ctx.update_entity(owner, eid, attrs={"note": "毕业论文搭档"})
    wait_s = pending_person_calibration_wait_s(store, clock[0])
    assert wait_s is not None and 0 < wait_s <= 15.0
    org = ContextOrganizer(ctx, _StubChat({"fact_updates": [], "memory_updates": []}))
    tick_res = org.tick(now=clock[0])
    assert tick_res.get("calibration_retry_s", 0) >= 1

    # 3. Admin token without sensitive:edit must NOT modify sensitive facts in L1 or L3
    sens_person = _seed_entity(store, "王医生", "person")
    f_sens = _seed_fact(
        store, ctx, "王医生提醒互汇宝体检", origin="organizer_inferred",
        sensitivity="sensitive", entity_ids=[sens_person], event_at=clock[0],
    )
    f_norm = _seed_fact(
        store, ctx, "王医生约了互汇宝咖啡", origin="organizer_inferred",
        sensitivity="normal", entity_ids=[sens_person], event_at=clock[0],
    )
    limited_admin = Principal(
        name="limited-admin",
        scopes=frozenset({"admin", "work:read", "work:write", "memory:read", "memory:write", "sensitive:read"}),
    )
    ctx.update_entity(limited_admin, sens_person, name="王主任")
    assert "王医生" in store._query("SELECT statement FROM ctx_facts WHERE id = ?", (f_sens,))[0][0]
    assert "王主任" in store._query("SELECT statement FROM ctx_facts WHERE id = ?", (f_norm,))[0][0]

    prev_l3 = preview_term_propagation(store, ctx, limited_admin, old_term="互汇宝", new_term="沪惠保")
    assert prev_l3["counts"]["facts"] == 1
    apply_term_propagation(store, ctx, limited_admin, old_term="互汇宝", new_term="沪惠保")
    assert "互汇宝" in store._query("SELECT statement FROM ctx_facts WHERE id = ?", (f_sens,))[0][0]
    assert "沪惠保" in store._query("SELECT statement FROM ctx_facts WHERE id = ?", (f_norm,))[0][0]


def test_person_notes_in_profile_search_and_organizer_quota(
    store: Store, ctx: ContextService, owner: Principal,
) -> None:
    now = utcnow()
    # 1. Seed 55 projects so a regular top-50 query would push the person out.
    for i in range(55):
        _seed_entity(store, f"项目{i:02d}", "project")

    eid = _seed_entity(store, "方老师", "person", {"note": "我的声乐老师，负责合唱团排练"})
    _seed_fact(store, ctx, "方老师周六上课", origin="organizer_inferred", entity_ids=[eid], event_at=now)
    with store._tx() as c:
        ctx.repo.add_alias(c, eid, "老方", origin="user", confirmed=True)

    # Organizer keeps annotated people even when 55 active projects exist.
    org = ContextOrganizer(ctx, None)
    block, _ = org._known_entities_block()
    assert "方老师" in block and "[备注: 我的声乐老师，负责合唱团排练]" in block

    # Daily profile input includes person notes and note change alone triggers profile write.
    prof_chat = _StubChat({"narrative": "近期跟声乐老师方老师保持合唱团排练。", "facts": []})
    summ = Summarizer(store, prof_chat, SH)
    prof_input = summ._profile_input([], [], now.date())
    assert "## 已知人物与关系备注" in prof_input
    assert "方老师 [别名: 老方]：我的声乐老师，负责合唱团排练" in prof_input
    wrote = summ._write_profile(now, now - timedelta(hours=1), [], [], force=False)
    assert wrote == 1

    # resolve_entity / list_entities / query_facts match relationship terms in attrs.note.
    resolved = ctx.resolve_entity(owner, "声乐老师")
    assert any(cand["id"] == eid for cand in (resolved["resolution"].get("candidates") or []))
    listed = ctx.list_entities(owner, text="声乐老师")
    assert [e["id"] for e in listed["entities"]] == [eid]
    queried = ctx.query_facts(owner, text="声乐老师")
    assert any("方老师周六上课" in h["statement"] for h in queried["hits"])

    # Bounded token must not match facts via person notes.
    proj_id = _seed_entity(store, "BoundedProj", "project")
    _seed_fact(store, ctx, "方老师讨论BoundedProj", ftype="progress", entity_ids=[eid, proj_id], event_at=now)
    bounded = Principal(name="bounded", scopes=frozenset({"work:read"}), projects=frozenset({proj_id}))
    bounded_q = ctx.query_facts(bounded, text="声乐老师")
    assert bounded_q["hits"] == []


def test_phonetics_vocab_glossary_feedback_and_speaker_inference(
    store: Store, ctx: ContextService, owner: Principal,
) -> None:
    from locket_server.audio import write_wav
    from locket_server.context.propagation import (
        get_pending_voiceprint_meta,
        record_auto_glossary_candidate_tx,
        record_rejected_glossary_tx,
    )
    from locket_server.phonetics import is_phonetically_close, suggestions
    from locket_server.store import Segment

    # 1. 2-char fuzzy Mandarin matching restricted strictly to person_terms + multi-candidate homophones
    assert is_phonetically_close("陈默", "陈墨") is True
    assert is_phonetically_close("林楠", "林兰") is True
    assert is_phonetically_close("合同", "苹果") is False
    # Non-person 2-char fuzzy does NOT trigger
    assert suggestions(["去找林兰"], ["林楠"]) == []
    # Person 2-char fuzzy DOES trigger, and multiple homophones return together (<=3)
    person_hits = suggestions(["刚才林兰说要找陈默"], [], person_terms=["林楠", "陈墨", "陈莫"])
    assert ("林兰", "林楠") in person_hits
    assert ("陈默", "陈墨") in person_hits and ("陈默", "陈莫") in person_hits

    # 2. known_vocabulary includes confirmed people, aliases, and projects
    eid_chen = _seed_entity(store, "陈墨", "person", {"note": "法务合伙人", "note_origin": "user"})
    eid_mo = _seed_entity(store, "陈莫", "person", {"note": "前端工程师", "note_origin": "auto"})
    with store._tx() as c:
        c.execute("UPDATE ctx_entities SET confirmed = 1 WHERE id IN (?, ?)", (eid_chen, eid_mo))
        ctx.repo.add_alias(c, eid_chen, "老陈", origin="user", confirmed=True)
    _seed_entity(store, "星海项目", "project")
    vocab = store.known_vocabulary()
    assert "陈墨" in vocab and "老陈" in vocab and "星海项目" in vocab

    # 3. 2-independent-occurrence auto-glossary promotion + rejected_glossary negative feedback
    now = utcnow()
    now_iso = to_iso(now)
    with store._tx() as c:
        assert record_auto_glossary_candidate_tx(c, "陈末", "陈墨", "s:1", now_iso) is False
        assert record_auto_glossary_candidate_tx(c, "陈末", "陈墨", "s:1", now_iso) is False  # same source doesn't count twice
        assert record_auto_glossary_candidate_tx(c, "陈末", "陈墨", "s:2", now_iso) is True
    assert ("陈末", "陈墨") in store.learned_corrections()
    with store._tx() as c:
        record_rejected_glossary_tx(c, "陈末", "陈墨", now_iso)
    assert ("陈末", "陈墨") not in store.learned_corrections()

    # 4. 3-way _person_reference_block distinguishes [人工确认] vs [自动推断]
    summ = Summarizer(store, None, SH)
    seg_ref = Segment(101, "macos", now, now + timedelta(seconds=4), "zh", "跟陈默核对合同", "other", "说话人1", False)
    ref_block = summ._person_reference_block([seg_ref], seg_ref.text, [("陈默", "陈墨"), ("陈默", "陈莫")])
    assert "陈墨 [人工确认]" in ref_block and "法务合伙人" in ref_block
    assert "陈莫 [自动推断]" in ref_block and "前端工程师" in ref_block

    # 5. Speaker inference: applies to polished_transcript & people, protects anchor, enqueues ONLY clean WAV
    src_id = _seed_source(store, "macos")
    clean_rel = "clean_anon.wav"
    mixed_rel = "mixed_anon.wav"
    (store.audio_dir / clean_rel).parent.mkdir(parents=True, exist_ok=True)
    write_wav(store.audio_dir / clean_rel, b"\x00\x00" * 16000 * 6)
    write_wav(store.audio_dir / mixed_rel, b"\x00\x00" * 16000 * 6)
    with store._tx() as c:
        clean_aid = int(c.execute(
            "INSERT INTO audio(source_id, path, started_at, duration_s, voice_source) VALUES (?, ?, ?, 6.0, 'macos')",
            (src_id, clean_rel, now_iso),
        ).lastrowid)
        mixed_aid = int(c.execute(
            "INSERT INTO audio(source_id, path, started_at, duration_s, voice_source) VALUES (?, ?, ?, 6.0, 'macos')",
            (src_id, mixed_rel, now_iso),
        ).lastrowid)
        s_clean = int(c.execute(
            "INSERT INTO segments(source_id, audio_id, started_at, ended_at, text, speaker, speaker_label, speaker_confirmed)"
            " VALUES (?, ?, ?, ?, '我是陈墨，法务合同我来看', 'other', '说话人1', 0)",
            (src_id, clean_aid, now_iso, to_iso(now + timedelta(seconds=6))),
        ).lastrowid)
        s_mixed = int(c.execute(
            "INSERT INTO segments(source_id, audio_id, started_at, ended_at, text, speaker, speaker_label, speaker_confirmed)"
            " VALUES (?, ?, ?, ?, '好的我记下了', 'me', 'me', 1)",
            (src_id, mixed_aid, now_iso, to_iso(now + timedelta(seconds=3))),
        ).lastrowid)
        s_mixed2 = int(c.execute(
            "INSERT INTO segments(source_id, audio_id, started_at, ended_at, text, speaker, speaker_label, speaker_confirmed)"
            " VALUES (?, ?, ?, ?, '我是陈莫，前端我负责', 'other', '说话人2', 0)",
            (src_id, mixed_aid, to_iso(now + timedelta(seconds=3)), to_iso(now + timedelta(seconds=6))),
        ).lastrowid)

    win = [
        Segment(s_clean, "macos", now, now + timedelta(seconds=6), "zh", "我是陈墨，法务合同我来看", "other", "说话人1", False),
        Segment(s_mixed, "macos", now, now + timedelta(seconds=3), "zh", "好的我记下了", "me", "me", True),
        Segment(s_mixed2, "macos", now + timedelta(seconds=3), now + timedelta(seconds=6), "zh", "我是陈莫，前端我负责", "other", "说话人2", False),
    ]
    kind, text, title, details, tags = summ._build_memory_payload({
        "title": "分工沟通",
        "summary": "陈墨和陈莫各自确认职责",
        "speaker_inferences": [
            {"anonymous": "说话人1", "person": "陈墨", "confidence": 0.93, "evidence": "我是陈墨，法务合同我来看"},
            {"anonymous": "说话人2", "person": "陈莫", "confidence": 0.91, "evidence": "我是陈莫，前端我负责"},
            {"anonymous": "me", "person": "陈墨", "confidence": 0.99, "evidence": "尝试覆盖本人锚点"},
        ],
        "polished_transcript": [
            {"speaker": "说话人1", "start_line": 1, "end_line": 1, "text": "我是陈墨，法务合同我来看"},
            {"speaker": "说话人2", "start_line": 3, "end_line": 3, "text": "我是陈莫，前端我负责"},
        ],
    }, win)
    # Confirmed anchor "me" is NEVER overwritten
    assert {inf["person"] for inf in details["speaker_inferences"]} == {"陈墨", "陈莫"}
    assert details["polished_transcript"][0]["speaker"] == "陈墨"
    assert details["polished_transcript"][1]["speaker"] == "陈莫"
    assert "陈墨" in tags["person"] and "陈莫" in tags["person"]

    # Enqueue inferred voiceprints: clean single-speaker WAV enqueued, mixed multi-speaker WAV skipped, voice_samples untouched
    summ._enqueue_inferred_voiceprints(win, details["speaker_inferences"], now)
    assert store.voice_samples() == []
    vps = store.list_pending_voiceprints()
    assert len(vps) == 1 and vps[0]["audio_id"] == clean_aid
    meta = get_pending_voiceprint_meta(store)[str(vps[0]["id"])]
    assert meta["origin"] == "inferred" and meta["suggested_person"] == "陈墨"

    # Real production diarization format: speaker_label="speaker:34" matches LLM anonymous="说话人34"
    diar_clean = "diar_34_clean.wav"
    diar_mixed = "diar_34_mixed.wav"
    diar_full = "diar_34_full.wav"
    for rel in (diar_clean, diar_mixed, diar_full):
        write_wav(store.audio_dir / rel, b"\x00\x00" * 16000 * 5)
    with store._tx() as c:
        d_clean_aid = int(c.execute(
            "INSERT INTO audio(source_id, path, started_at, duration_s, voice_source) VALUES (?, ?, ?, 5.0, 'windows')",
            (src_id, diar_clean, now_iso),
        ).lastrowid)
        d_mixed_aid = int(c.execute(
            "INSERT INTO audio(source_id, path, started_at, duration_s, voice_source) VALUES (?, ?, ?, 5.0, 'windows')",
            (src_id, diar_mixed, now_iso),
        ).lastrowid)
        d_full_aid = int(c.execute(
            "INSERT INTO audio(source_id, path, started_at, duration_s, voice_source) VALUES (?, ?, ?, 5.0, 'macos')",
            (src_id, diar_full, now_iso),
        ).lastrowid)
        s_dclean = int(c.execute(
            "INSERT INTO segments(source_id, audio_id, started_at, ended_at, text, speaker, speaker_label, speaker_confirmed)"
            " VALUES (?, ?, ?, ?, '我是陈莫，这边马上改', 'other', 'speaker:34', 0)",
            (src_id, d_clean_aid, now_iso, to_iso(now + timedelta(seconds=5))),
        ).lastrowid)
        c.execute(
            "INSERT INTO segments(source_id, audio_id, started_at, ended_at, text, speaker, speaker_label, speaker_confirmed)"
            " VALUES (?, ?, ?, ?, '我是陈莫，补充一句', 'other', 'speaker:34', 0)",
            (src_id, d_mixed_aid, now_iso, to_iso(now + timedelta(seconds=2))),
        )
        c.execute(
            "INSERT INTO segments(source_id, audio_id, started_at, ended_at, text, speaker, speaker_label, speaker_confirmed)"
            " VALUES (?, ?, ?, ?, '我来确认下', 'other', 'speaker:35', 0)",
            (src_id, d_mixed_aid, to_iso(now + timedelta(seconds=2)), to_iso(now + timedelta(seconds=5))),
        )
        s_dfull = int(c.execute(
            "INSERT INTO segments(source_id, audio_id, started_at, ended_at, text, speaker, speaker_label, speaker_confirmed)"
            " VALUES (?, ?, ?, ?, '我是陈莫，Mac端测试', 'other', 'speaker:34', 0)",
            (src_id, d_full_aid, now_iso, to_iso(now + timedelta(seconds=5))),
        ).lastrowid)
        # Fill 10 voice samples for (陈莫, macos) to verify enqueue skips when source quota is full
        for i in range(10):
            c.execute(
                "INSERT INTO voice_samples(person, source, label, vector, dim, model, created_at)"
                " VALUES ('陈莫', 'macos', ?, ?, 1, 'm', ?)",
                (f"s{i}", b"\x00\x00\x80?", now_iso),
            )
    diar_win = [
        Segment(s_dclean, "windows", now, now + timedelta(seconds=5), "zh", "我是陈莫，这边马上改", "other", "speaker:34", False),
    ]
    _, _, _, d_details, _ = summ._build_memory_payload({
        "title": "前端确认",
        "summary": "陈莫确认修改",
        "speaker_inferences": [
            {"anonymous": "说话人34", "person": "陈莫", "confidence": 0.92, "evidence": "我是陈莫，这边马上改"},
        ],
        "polished_transcript": [{"speaker": "说话人34", "start_line": 1, "end_line": 1, "text": "我是陈莫，这边马上改"}],
    }, diar_win)
    assert len(d_details["speaker_inferences"]) == 1
    assert d_details["speaker_inferences"][0]["anonymous"] == "说话人34"
    assert d_details["polished_transcript"][0]["speaker"] == "陈莫"

    # Mixed WAV (speaker:34 + speaker:35) is skipped; clean speaker:34 WAV on 'windows' is enqueued
    s_dmixed_only = [
        Segment(s_dclean, "windows", now, now + timedelta(seconds=5), "zh", "我是陈莫，这边马上改", "other", "speaker:34", False),
        Segment(s_dfull, "macos", now, now + timedelta(seconds=5), "zh", "我是陈莫，Mac端测试", "other", "speaker:34", False),
    ]
    summ._enqueue_inferred_voiceprints(s_dmixed_only, [
        {"anonymous": "说话人34", "person": "陈莫", "confidence": 0.92, "evidence": "我是陈莫", "segment_ids": [s_dclean, s_dfull]},
    ], now)
    vps_after = store.list_pending_voiceprints()
    assert {v["audio_id"] for v in vps_after} == {clean_aid, d_clean_aid}
    # macos already has 10 samples for 陈莫 so d_full_aid must NOT be enqueued
    assert d_full_aid not in {v["audio_id"] for v in vps_after}

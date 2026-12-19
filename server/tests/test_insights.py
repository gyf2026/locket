"""Tests for M3 lightweight proactive insight engine (insights.py)."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
import json
from zoneinfo import ZoneInfo

from mcp import Client
import pytest

from locket_server import agent_access, features
from locket_server.app import build_runtime
from locket_server.config import load_config
from locket_server.context import ContextService
from locket_server.context.organizer import ContextOrganizer
from locket_server.features import Selection
from locket_server.inputs import Finding, Inputs
from locket_server.insights import InsightEngine, build_insights_plugin, register_insights_mcp
from locket_server.llm import ChatReply
from locket_server.mcp_server import build_mcp
from locket_server.plugins import default_registry
from locket_server.service import InvalidInput, MemoryService, PermissionDenied
from locket_server.store import Principal, Store
from locket_server.timeutil import to_iso, utcnow

SH = ZoneInfo("Asia/Shanghai")
OWNER = Principal("console", frozenset({"owner"}))
RW_ALL = frozenset({
    *(f"{c}:{a}" for c in ("work", "commitments", "profile", "memory") for a in ("read", "write")),
    "transcript:read",
    "sensitive:read",
    "sensitive:edit",
})


class _EchoChat:
    def __init__(self, items: list[dict]) -> None:
        self.items = items

    def chat(self, messages, tools=None):  # noqa: ANN001
        return ChatReply(json.dumps({"items": self.items}, ensure_ascii=False))

    def describe(self) -> str:
        return "echo"


class _FakeExtractor:
    def __init__(self, items_fn) -> None:  # noqa: ANN001
        self.items_fn = items_fn

    def extract(self, store: Store, *, entity_id: int | None = None, now):  # noqa: ANN001
        return self.items_fn(store, entity_id, now)


def _insert_fact(
    store: Store,
    *,
    ftype: str,
    statement: str,
    state: str = "proposed",
    origin: str = "agent_reported",
    sensitivity: str = "normal",
    topic_key: str = "",
    due_at: str | None = None,
    conflict_of: int | None = None,
    entity_ids: list[int] | None = None,
    now=None,
) -> int:
    svc = ContextService(store, SH, now_fn=lambda: now or utcnow())
    ts = now or utcnow()
    with store._tx() as c:
        mid, _ = svc.repo.insert_material(
            c,
            source_type="agent",
            source_client="test",
            token_name="test",
            occurred_at=ts,
            received_at=ts,
            sensitivity=sensitivity,
            body=statement,
            organize_pending=False,
            dedup_extra=f"{ftype}:{topic_key}:{statement}:{ts.isoformat()}",
        )
        fid = svc.repo.insert_fact(
            c,
            type=ftype,
            statement=statement,
            topic_key=topic_key,
            event_at=ts,
            due_at=svc._time(due_at, "due_at") if due_at else None,
            received_at=ts,
            state=state,
            origin=origin,
            sensitivity=sensitivity,
            supersedes=None,
            conflict_of=conflict_of,
            owner_token="test",
            source_client="test",
            entity_ids=entity_ids or [],
            material_id=mid,
            organized=True,
            now=ts,
            actor="test",
        )
    return fid


def _create_entity(store: Store, name: str, kind: str = "project") -> int:
    repo = ContextService(store, SH).repo
    with store._tx() as c:
        return repo.create_entity(c, kind=kind, name=name, now=utcnow(), confirmed=True)


def _payload(result) -> dict:  # noqa: ANN001
    assert not result.is_error, result.content
    return result.structured_content if result.structured_content is not None else json.loads(result.content[0].text)


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


def test_deterministic_extraction_without_llm_and_handoff_clues(store):
    now = utcnow()
    proj_id = _create_entity(store, "Locket", "project")
    person_id = _create_entity(store, "王总", "person")

    overdue_id = _insert_fact(
        store,
        ftype="todo",
        statement="提交季度预算",
        state="confirmed",
        origin="user_stated",
        topic_key="budget-q4",
        due_at=to_iso(now - timedelta(hours=3)),
        entity_ids=[person_id, proj_id],
        now=now,
    )
    _insert_fact(
        store,
        ftype="todo",
        statement="半年后再看的远期事项",
        state="confirmed",
        origin="user_stated",
        topic_key="far-future",
        due_at=to_iso(now + timedelta(days=30)),
        entity_ids=[proj_id],
        now=now,
    )
    pref_id = _insert_fact(
        store,
        ftype="preference",
        statement="接口文档优先用中文",
        state="confirmed",
        origin="user_confirmed",
        topic_key="doc-lang",
        entity_ids=[proj_id],
        now=now,
    )
    base_dec_id = _insert_fact(
        store,
        ftype="decision",
        statement="采用 SQLite WAL 模式",
        state="disputed",
        origin="agent_reported",
        topic_key="db-mode",
        entity_ids=[proj_id],
        now=now,
    )
    blocker_id = _insert_fact(
        store,
        ftype="blocker",
        statement="等待供应商提供测试密钥",
        state="proposed",
        origin="agent_reported",
        topic_key="vendor-key",
        conflict_of=base_dec_id,
        entity_ids=[proj_id],
        now=now,
    )

    engine = InsightEngine(store, now_fn=lambda: now)
    res = engine.get_insights(OWNER, entity_id=proj_id)
    by_kind = {item["kind"]: item for item in res["items"]}

    assert set(by_kind) == {"commitment_due", "confirmed_preference", "conflict_or_blocker"}
    assert "overdue" in by_kind["commitment_due"]["detail"]
    assert by_kind["commitment_due"]["topic_key"] == "commitment_due:budget-q4"
    assert by_kind["commitment_due"]["evidence"][0] == {
        "kind": "fact",
        "id": overdue_id,
        "digest": by_kind["commitment_due"]["evidence"][0]["digest"],
    }
    assert by_kind["confirmed_preference"]["evidence"][0]["id"] == pref_id
    assert by_kind["confirmed_preference"]["origin"] == "user"
    conflict_ids = {ev["id"] for ev in by_kind["conflict_or_blocker"]["evidence"]}
    assert {blocker_id, base_dec_id} <= conflict_ids
    assert all("远期事项" not in item["summary"] for item in res["items"])

    # Person entity also sees multi-entity fact clues via ctx_fact_entities
    clues = engine.clues_for_handoff(OWNER, person_id)
    assert any(c["summary"] == "提交季度预算" for c in clues)


def test_origin_distinction_and_user_precedence(store):
    now = utcnow()
    svc = ContextService(store, SH, now_fn=lambda: now)

    obs_id = _insert_fact(
        store,
        ftype="decision",
        statement="暂定周三发布",
        state="proposed",
        origin="agent_reported",
        topic_key="release-day",
        now=now,
    )
    inf_id = _insert_fact(
        store,
        ftype="preference",
        statement="推测喜欢深色模式",
        state="proposed",
        origin="organizer_inferred",
        topic_key="theme-pref",
        now=now,
    )
    user_confirmed_id = _insert_fact(
        store,
        ftype="preference",
        statement="不要在晚上发通知",
        state="confirmed",
        origin="agent_reported",
        topic_key="quiet-hours",
        now=now,
    )
    edited_id = _insert_fact(
        store,
        ftype="preference",
        statement="早会改到十点",
        state="proposed",
        origin="organizer_inferred",
        topic_key="standup-time",
        now=now,
    )
    with store._tx() as c:
        svc.repo.log_edit(c, edited_id, "owner", "statement", "九点", "十点", "用户纠错", now)

    extractor = _FakeExtractor(
        lambda _s, _eid, _now: [
            {
                "kind": "confirmed_preference",
                "topic_key": "confirmed_preference:quiet-hours",
                "summary": "旧推测：晚上随便发通知",
                "origin": "user",  # must be forced to inference and blocked by existing user record
                "evidence": [{"kind": "fact", "id": user_confirmed_id}],
            },
            {
                "kind": "confirmed_preference",
                "topic_key": "custom-inferred",
                "summary": "推测用户常在周末整理任务",
                "origin": "user",  # forced to inference
                "evidence": [{"kind": "fact", "id": obs_id}],
            },
        ],
    )
    engine = InsightEngine(store, now_fn=lambda: now, extractor=extractor)
    items = {it["topic_key"]: it for it in engine.get_insights(OWNER)["items"]}

    assert items["confirmed_preference:release-day"]["origin"] == "observation"
    assert items["confirmed_preference:theme-pref"]["origin"] == "inference"
    assert items["confirmed_preference:quiet-hours"]["origin"] == "user"
    assert items["confirmed_preference:quiet-hours"]["summary"] == "不要在晚上发通知"
    assert items["confirmed_preference:standup-time"]["origin"] == "user"
    assert items["custom-inferred"]["origin"] == "inference"
    assert items["custom-inferred"]["evidence"][0]["id"] == obs_id

    # User confirms the inferred theme preference -> becomes origin='user', state='confirmed', preserved on re-sync
    confirmed = engine.respond(OWNER, items["confirmed_preference:theme-pref"]["id"], "confirm", reason="确实如此")
    assert confirmed["origin"] == "user" and confirmed["state"] == "confirmed"
    re_items = {it["topic_key"]: it for it in engine.get_insights(OWNER)["items"]}
    assert re_items["confirmed_preference:theme-pref"]["origin"] == "user"
    assert re_items["confirmed_preference:theme-pref"]["state"] == "confirmed"
    assert inf_id > 0


def test_live_permissions_bounded_and_revocation(store, tmp_path):
    now = utcnow()
    proj_a = _create_entity(store, "Alpha", "project")
    proj_b = _create_entity(store, "Beta", "project")

    f_work_a = _insert_fact(
        store, ftype="blocker", statement="Alpha 接口阻塞", state="confirmed",
        origin="user_stated", topic_key="blk-a", entity_ids=[proj_a], now=now,
    )
    _insert_fact(
        store, ftype="blocker", statement="Beta 机密阻塞", state="confirmed",
        origin="user_stated", topic_key="blk-b", entity_ids=[proj_b], now=now,
    )
    _insert_fact(
        store, ftype="preference", statement="健康敏感偏好", state="confirmed",
        origin="user_stated", sensitivity="sensitive", topic_key="health-pref", now=now,
    )
    _insert_fact(
        store, ftype="todo", statement="提交周报", state="confirmed",
        origin="user_stated", topic_key="weekly-todo", now=now,
    )

    # Create cross-source memory, segment, and input_event evidence
    with store._tx() as c:
        src_id = c.execute("INSERT INTO sources(name, kind) VALUES ('mic', 'mic')").lastrowid
        mem_id = c.execute(
            "INSERT INTO memories(source_id, created_at, kind, text) VALUES (?, ?, 'summary', '跨源会议纪要')",
            (src_id, to_iso(now)),
        ).lastrowid
        seg_id = c.execute(
            "INSERT INTO segments(source_id, started_at, ended_at, text, speaker) VALUES (?, ?, ?, '原话确认方案', 'me')",
            (src_id, to_iso(now), to_iso(now + timedelta(seconds=10))),
        ).lastrowid

    inputs_api = Inputs(store)
    img_dir = tmp_path / "ref"
    img_dir.mkdir()
    (img_dir / "diagram.jpg").write_bytes(b"\xff\xd8\xffsample")
    root_id = inputs_api.register(img_dir)
    inputs_api.scan(root_id)
    job = inputs_api.claim()
    assert job is not None
    inputs_api.finish(job, Finding("JPEG · diagram"))
    ev_id = store._query("SELECT id FROM input_events LIMIT 1")[0]["id"]

    # Link work_a fact to input_event + segment + memory via evidence_links
    with store._tx() as c:
        c.execute(
            "INSERT INTO evidence_links(id, src_kind, src_id, dst_kind, dst_id, relation, origin, state, created_at, actor)"
            " VALUES ('lnk1', 'fact', ?, 'input_event', ?, 'references', 'user', 'confirmed', ?, 'owner')",
            (str(f_work_a), ev_id, to_iso(now)),
        )

    tok_full = store.add_token("agent-full", ["work:read", "work:write", "profile:read", "memory:read", "sensitive:read"])
    p_full = store.verify_token(tok_full)
    assert p_full is not None and p_full.token_id is not None

    # Extractor adds mixed-source inference (fact + memory + segment)
    extractor = _FakeExtractor(
        lambda _s, _eid, _now: [{
            "kind": "confirmed_preference",
            "topic_key": "mixed-source",
            "summary": "跨源推断线索",
            "evidence": [
                {"kind": "memory", "id": mem_id},
                {"kind": "segment", "id": seg_id},
            ],
        }],
    )
    engine = InsightEngine(store, now_fn=lambda: now, extractor=extractor)

    # Without input grant on root_id, f_work_a (linked to ev_id) must NOT appear; without transcript:read, mixed-source must NOT appear;
    # without commitments:read, weekly-todo must NOT appear; with sensitive:read, health-pref DOES appear!
    res1 = engine.get_insights(p_full)
    topics1 = {it["topic_key"] for it in res1["items"]}
    assert "confirmed_preference:health-pref" in topics1
    assert "conflict_or_blocker:blk-a" not in topics1
    assert "mixed-source" not in topics1
    assert "commitment_due:weekly-todo" not in topics1

    # Grant input summary + transcript:read -> both appear immediately
    inputs_api.grant(root_id, p_full.token_id, ["summary"])
    with store._tx() as c:
        c.execute(
            "UPDATE tokens SET scopes=? WHERE id=?",
            ("work:read,work:write,profile:read,memory:read,transcript:read,sensitive:read", p_full.token_id),
        )
    res2 = engine.get_insights(p_full)
    topics2 = {it["topic_key"] for it in res2["items"]}
    assert "conflict_or_blocker:blk-a" in topics2
    assert "mixed-source" in topics2

    # Revoke input grant & sensitive:read while caller STILL holds stale p_full -> vanish immediately!
    inputs_api.grant(root_id, p_full.token_id, [])
    with store._tx() as c:
        c.execute("UPDATE tokens SET scopes=? WHERE id=?", ("work:read,profile:read,memory:read,transcript:read", p_full.token_id))
    res3 = engine.get_insights(p_full)
    topics3 = {it["topic_key"] for it in res3["items"]}
    assert "conflict_or_blocker:blk-a" not in topics3
    assert "confirmed_preference:health-pref" not in topics3
    assert "mixed-source" in topics3

    # Bounded token (project-scoped to proj_b only, and without privacy grant on protected fact)
    tok_bounded = store.add_token("agent-bounded", ["work:read", "work:write", "memory:read", "transcript:read"])
    p_bounded = store.verify_token(tok_bounded)
    assert p_bounded is not None and p_bounded.token_id is not None
    with store._tx() as c:
        c.execute(
            "INSERT INTO agent_access(token_id, projects, revision) VALUES (?, ?, 1)",
            (p_bounded.token_id, json.dumps({str(proj_b): "read"})),
        )
    res_b = engine.get_insights(p_bounded)
    topics_b = {it["topic_key"] for it in res_b["items"]}
    assert "conflict_or_blocker:blk-b" in topics_b
    assert "conflict_or_blocker:blk-a" not in topics_b
    assert "mixed-source" not in topics_b  # bounded tokens cannot see memories/segments

    # Protected fact privacy hides insight until explicit grant
    with store._tx() as c:
        blk_b_id = c.execute("SELECT id FROM ctx_facts WHERE topic_key='blk-b'").fetchone()[0]
        c.execute("INSERT INTO ctx_fact_privacy(fact_id) VALUES (?)", (blk_b_id,))
    assert engine.get_insights(p_bounded)["items"] == []

    # Revoked token raises PermissionDenied
    store.revoke_token("agent-bounded")
    with pytest.raises(PermissionDenied):
        engine.get_insights(p_bounded)


def test_respond_state_machine_dismiss_complete_suppress_cooldown(store):
    clock = [utcnow()]
    _insert_fact(
        store, ftype="todo", statement="归档合同", state="confirmed",
        origin="user_stated", topic_key="t-dismiss", now=clock[0],
    )
    _insert_fact(
        store, ftype="todo", statement="提交报销", state="confirmed",
        origin="user_stated", topic_key="t-complete", now=clock[0],
    )
    _insert_fact(
        store, ftype="todo", statement="续费域名", state="confirmed",
        origin="user_stated", topic_key="t-suppress", now=clock[0],
    )

    engine = InsightEngine(store, now_fn=lambda: clock[0])
    items = {it["topic_key"]: it for it in engine.get_insights(OWNER)["items"]}

    # Read-only principal cannot respond
    ro = Principal("reader", frozenset({"commitments:read"}))
    with pytest.raises(PermissionDenied):
        engine.respond(ro, items["commitment_due:t-dismiss"]["id"], "dismiss")

    # Dismiss & complete never reappear
    d_res = engine.respond(OWNER, items["commitment_due:t-dismiss"]["id"], "dismiss", reason="不需要了")
    assert d_res["state"] == "dismissed" and d_res["reason"] == "不需要了"
    c_res = engine.respond(OWNER, items["commitment_due:t-complete"]["id"], "complete", reason="已提交")
    assert c_res["state"] == "completed"

    # Suppress with 2-hour cooldown
    until = to_iso(clock[0] + timedelta(hours=2))
    s_res = engine.respond(OWNER, items["commitment_due:t-suppress"]["id"], "suppress", suppressed_until=until)
    assert s_res["state"] == "suppressed"

    assert engine.get_insights(OWNER)["items"] == []

    # Advance 1 hour -> still suppressed
    clock[0] += timedelta(hours=1)
    assert engine.get_insights(OWNER)["items"] == []

    # Advance past cooldown -> only t-suppress reappears
    clock[0] += timedelta(hours=2)
    after = engine.get_insights(OWNER)["items"]
    assert [it["topic_key"] for it in after] == ["commitment_due:t-suppress"]
    assert after[0]["state"] == "active"

    # Indefinite suppress (no suppressed_until) keeps it suppressed
    engine.respond(OWNER, after[0]["id"], "suppress", reason="暂不提醒")
    clock[0] += timedelta(days=30)
    assert engine.get_insights(OWNER)["items"] == []


def test_user_correction_prevents_old_inference_reappearance(store):
    now = utcnow()
    svc = ContextService(store, SH, now_fn=lambda: now)

    pref_id = _insert_fact(
        store, ftype="preference", statement="喜欢喝美式咖啡", state="proposed",
        origin="organizer_inferred", topic_key="drink-pref", now=now,
    )
    cancel_id = _insert_fact(
        store, ftype="preference", statement="周末固定加班", state="proposed",
        origin="organizer_inferred", topic_key="weekend-work", now=now,
    )

    stale_extractor = _FakeExtractor(
        lambda _s, _eid, _now: [
            {
                "kind": "confirmed_preference",
                "topic_key": "confirmed_preference:drink-pref",
                "summary": "喜欢喝美式咖啡",
                "evidence": [{"kind": "fact", "id": pref_id}],
            },
            {
                "kind": "confirmed_preference",
                "topic_key": "confirmed_preference:weekend-work",
                "summary": "周末固定加班",
                "evidence": [{"kind": "fact", "id": cancel_id}],
            },
        ],
    )
    engine = InsightEngine(store, now_fn=lambda: now, extractor=stale_extractor)
    initial = {it["topic_key"]: it for it in engine.get_insights(OWNER)["items"]}
    assert initial["confirmed_preference:drink-pref"]["origin"] == "inference"
    assert initial["confirmed_preference:weekend-work"]["origin"] == "inference"

    # User corrects drink preference and cancels wrong weekend inference
    svc.update_fact(OWNER, pref_id, statement="改喝乌龙茶", reason="用户更正")
    svc.update_fact(OWNER, cancel_id, state="cancelled", reason="并非如此")

    after = {it["topic_key"]: it for it in engine.get_insights(OWNER)["items"]}
    assert "confirmed_preference:weekend-work" not in after
    assert after["confirmed_preference:drink-pref"]["summary"] == "改喝乌龙茶"
    assert after["confirmed_preference:drink-pref"]["origin"] == "user"


def test_disabled_switch_rejects_and_plugin_isolation(tmp_path, monkeypatch):
    for k in list(__import__("os").environ):
        if k.startswith("LOCKET_"):
            monkeypatch.delenv(k)
    monkeypatch.chdir(tmp_path)
    cfg_path = tmp_path / "locket.toml"
    cfg_path.write_text('[features]\nscenes=["agent"]\n[search]\nsemantic=false\n')
    cfg = load_config(cfg_path)

    reg = default_registry().clone()
    reg.register(build_insights_plugin(), replace=True)
    rt = build_runtime(cfg, registry=reg)
    try:
        engine = InsightEngine(rt.store, enabled=lambda: rt.enabled("insights"))
        _insert_fact(rt.store, ftype="todo", statement="测试开关隔离", state="confirmed", origin="user_stated")

        assert rt.enabled("insights")
        assert features.runtime_report(rt)["components"]["insights"]["state"] == "running"
        rt.insights_enabled = False
        assert not rt.enabled("insights")
        assert features.runtime_report(rt)["components"]["insights"]["state"] == "off"
        with pytest.raises(InvalidInput) as exc:
            engine.get_insights(OWNER)
        assert exc.value.code == "feature_disabled"
        with pytest.raises(InvalidInput):
            engine.respond(OWNER, "ins_missing", "dismiss")
        assert engine.clues_for_handoff(OWNER, 1) == []

        rt.insights_enabled = True
        assert rt.enabled("insights")
        assert features.runtime_report(rt)["components"]["insights"]["state"] == "running"
        assert len(engine.get_insights(OWNER)["items"]) == 1
    finally:
        rt.store.close()


async def test_register_insights_mcp_end_to_end(store):
    now = utcnow()
    proj_id = _create_entity(store, "M3Project", "project")
    _insert_fact(
        store,
        ftype="todo",
        statement="完成 M3 洞察测试",
        state="confirmed",
        origin="user_stated",
        topic_key="m3-test",
        due_at=to_iso(now + timedelta(hours=6)),
        entity_ids=[proj_id],
        now=now,
    )

    enabled_flag = [True]
    svc = MemoryService(store, SH, now_fn=lambda: now)
    svc.feature_enabled = lambda name: enabled_flag[0] if name == "insights" else True

    # Verify via ContextOrganizer helper too that organizer + insights coexist cleanly
    ContextOrganizer(svc.context, _EchoChat([]))

    agent = Principal("kiro", RW_ALL)
    mcp = build_mcp(svc, store.verify_token, agent)

    async with Client(mcp) as client:
        got = _payload(await client.call_tool("get_insights", {"entity": "M3Project"}))
        assert got["count"] == 1
        ins_id = got["items"][0]["id"]
        assert got["items"][0]["kind"] == "commitment_due"

        resp = _payload(await client.call_tool("respond_insight", {
            "insight_id": ins_id,
            "action": "confirm",
            "reason": "MCP 核对确认",
        }))
        assert resp["state"] == "confirmed" and resp["origin"] == "user"

        done = _payload(await client.call_tool("respond_insight", {
            "insight_id": ins_id,
            "action": "complete",
            "reason": "已收尾",
        }))
        assert done["state"] == "completed"

        after = _payload(await client.call_tool("get_insights", {"entity_id": proj_id}))
        assert after["items"] == []

        enabled_flag[0] = False
        disabled = await client.call_tool("get_insights", {})
        assert disabled.is_error and "feature_disabled" in disabled.content[0].text


def test_failure_clues_require_project_confirmation_and_live_evidence(store):
    a, b = _create_entity(store, "A"), _create_entity(store, "B")
    engine = InsightEngine(store)
    svc = ContextService(store, SH)
    def failure(project, text):
        return _insert_fact(store, ftype="progress", topic_key="failure:import:offline",
                            statement=text, entity_ids=[project])

    first = failure(a, "离线时下载失败")
    second = failure(b, "另一项目的失败")
    assert not engine.get_insights(OWNER)["items"]
    for fid in (first, second):
        svc.confirm_fact(OWNER, fid)
    clue, = engine.get_insights(OWNER, entity_id=a)["items"]
    assert clue["kind"] == "past_failure" and clue["summary"] == "离线时下载失败"
    engine.respond(OWNER, clue["id"], "dismiss")
    assert not engine.get_insights(OWNER, entity_id=a)["items"]
    assert len(engine.get_insights(OWNER, entity_id=b)["items"]) == 1
    svc.update_fact(OWNER, second, state="done")
    assert not engine.get_insights(OWNER)["items"]


def test_overview_only_shows_proactive_advice_with_preview_and_pagination(store):
    from locket_server.proactive_insights import ADVICE_KIND, ProactiveInsightAnalyzer

    now = utcnow()
    proj = _create_entity(store, "Locket", "project")
    f_ids = [
        _insert_fact(store, ftype="blocker", statement=f"阻塞问题 {i}", state="confirmed", entity_ids=[proj], now=now)
        for i in range(4)
    ]
    with store._tx() as c:
        for i in range(3):
            c.execute(
                "INSERT INTO insight_items(id, kind, topic_key, entity_id, summary, detail, origin, state,"
                " confidence, evidence_json, reason, suppressed_until, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,'inference','active',0.9,?,'',NULL,?,?)",
                (
                    f"ins_adv_{i}", ADVICE_KIND, f"{ADVICE_KIND}:risk:topic-{i}", None,
                    f"全局洞察 {i}", f"建议内容 {i}",
                    json.dumps([{"kind": "fact", "id": f_ids[i], "digest": "d"}]),
                    to_iso(now + timedelta(seconds=i)), to_iso(now + timedelta(seconds=i)),
                ),
            )

    engine = InsightEngine(store, now_fn=lambda: now)
    # Deterministic facts alone never pollute overview_tz
    first = engine.get_insights(OWNER, overview_tz=SH, limit=2)
    assert first["total"] == 3 and first["count"] == 2 and first["next_offset"] == 2
    assert [r["summary"] for r in first["items"]] == ["全局洞察 2", "全局洞察 1"]
    assert first["items"][0]["category"] == "risk"
    assert first["items"][0]["evidence_preview"][0]["label"] == "Locket"

    second = engine.get_insights(OWNER, overview_tz=SH, limit=2, offset=first["next_offset"])
    assert second["count"] == 1 and second["next_offset"] is None
    assert second["items"][0]["summary"] == "全局洞察 0"

    # Deterministic clues remain accessible via MCP / non-overview get_insights
    assert len(engine.get_insights(OWNER, kinds=["conflict_or_blocker"])["items"]) == 4

    # Analyzer test stub avoids touching overview with deterministic noise
    assert ProactiveInsightAnalyzer(store, lambda: SH, lambda: None, lambda: True).run_once()["skipped"] == "no_model"


def test_proactive_insight_analyzer_schedule_dedup_dismiss_and_permissions(store):
    from locket_server.proactive_insights import ProactiveInsightAnalyzer

    clock = [utcnow()]
    proj = _create_entity(store, "Alpha", "project")
    f1 = _insert_fact(
        store, ftype="progress", statement="Alpha 刚上线新接口", state="confirmed",
        origin="user_stated", topic_key="alpha-api", entity_ids=[proj], now=clock[0],
    )
    f2 = _insert_fact(
        store, ftype="todo", statement="周五准备演示材料", state="confirmed",
        origin="user_stated", topic_key="demo-prep", due_at=to_iso(clock[0] + timedelta(days=2)), now=clock[0],
    )
    with store._tx() as c:
        src_id = c.execute("INSERT INTO sources(name, kind) VALUES ('mic', 'mic')").lastrowid
        c.execute(
            "INSERT INTO memories(source_id, created_at, kind, text) VALUES (?, ?, 'profile', '偏好简洁高效工作流')",
            (src_id, to_iso(clock[0])),
        )
        seg_id = c.execute(
            "INSERT INTO segments(source_id, started_at, ended_at, text, speaker) VALUES (?, ?, ?, '客户担心演示延时', 'other')",
            (src_id, to_iso(clock[0]), to_iso(clock[0] + timedelta(seconds=5))),
        ).lastrowid

    calls: list[list[dict]] = []

    class _AdviceChat:
        model = "insight-strong-model"
        context_window = 32768
        output_tokens = 4096

        def __init__(self, payload: dict) -> None:
            self.payload = payload

        def chat(self, messages, tools=None):  # noqa: ANN001
            calls.append(messages)
            return ChatReply(json.dumps(self.payload, ensure_ascii=False))

        def describe(self) -> str:
            return self.model

    chat = _AdviceChat({"insights": [
        {
            "topic_key": "demo-api-risk",
            "category": "risk",
            "title": "新接口上线与客户演示延时风险叠加",
            "advice": "你在录音中提到客户担心演示延时，而 Alpha 新接口刚上线，建议演示前先做一次压测并准备降级方案。",
            "evidence": [f"F{f1}", f"F{f2}", f"S{seg_id}"],
        },
        {
            "topic_key": "bad-ref-dropped",
            "category": "connection",
            "title": "无效引用应丢弃",
            "advice": "不应出现。",
            "evidence": ["F999999"],
        },
    ]})

    analyzer = ProactiveInsightAnalyzer(
        store, lambda: SH, lambda: chat, lambda: True, now_fn=lambda: clock[0],
    )
    # First run generates 1 valid advice item and drops hallucinated ref
    res1 = analyzer.run_once()
    assert res1["ran"] is True and res1["generated"] == 1
    assert len(calls) == 1
    user_payload = json.loads(calls[0][1]["content"])
    assert user_payload["profile"] and user_payload["todos"] and user_payload["projects"] and user_payload["voice_and_conversations"]

    # Within 2-hour cooldown -> skipped without calling LLM
    clock[0] += timedelta(hours=1)
    assert analyzer.run_once()["skipped"] == "cooldown"
    assert len(calls) == 1

    # Past 2 hours, data unchanged -> skipped as unchanged
    clock[0] += timedelta(hours=2)
    assert analyzer.run_once()["skipped"] == "unchanged"
    assert len(calls) == 1

    # Check overview visibility & live permission filtering (no transcript:read -> hidden!)
    engine = InsightEngine(store, now_fn=lambda: clock[0])
    owner_items = engine.get_insights(OWNER, overview_tz=SH)["items"]
    assert len(owner_items) == 1
    assert owner_items[0]["category"] == "risk"
    assert len(owner_items[0]["evidence_preview"]) == 3
    no_transcript = Principal("agent-no-tr", frozenset({"work:read", "commitments:read"}))
    assert engine.get_insights(no_transcript, overview_tz=SH)["items"] == []

    # Dismissing an advice prevents force-refresh from resurrecting it
    engine.respond(OWNER, owner_items[0]["id"], "dismiss", reason="已知悉")
    chat.payload = {"insights": [
        {
            "topic_key": "demo-api-risk",
            "category": "risk",
            "title": "新接口上线与客户演示延时风险叠加",
            "advice": "不应复活。",
            "evidence": [f"F{f1}"],
        },
        {
            "topic_key": "reuse-pattern",
            "category": "opportunity",
            "title": "可把演示脚本沉淀为回归用例",
            "advice": "结合你的简洁工作流偏好，可以把这次演示脚本直接复用为冒烟测试。",
            "evidence": [f"F{f1}", f"F{f2}"],
        },
    ]}
    res2 = analyzer.run_once(force=True)
    assert res2["ran"] is True and res2["generated"] == 1
    after = engine.get_insights(OWNER, overview_tz=SH)["items"]
    assert [it["summary"] for it in after] == ["可把演示脚本沉淀为回归用例"]


@pytest.mark.asyncio
async def test_mcp_insights_advisory_notice_and_submit_insight(store):
    from locket_server.proactive_insights import ProactiveInsightAnalyzer

    now = utcnow()
    proj = _create_entity(store, "BetaProj", "project")
    f1 = _insert_fact(
        store, ftype="progress", statement="BetaProj 完成接口重构", state="confirmed",
        origin="user_stated", topic_key="beta-api", entity_ids=[proj], now=now,
    )
    engine = InsightEngine(store, enabled=lambda: True, now_fn=lambda: now)
    svc = MemoryService(store, SH, now_fn=lambda: now)
    svc.insights = engine
    rw_tok = store.add_token("insight-rw", ["work:read", "work:write", "memory:read", "memory:write"])
    ro_tok = store.add_token("insight-ro", ["work:read", "memory:read"])

    async with Client(build_mcp(svc, store.verify_token, stdio_token=rw_tok)) as rw_client:
        tools = {t.name for t in (await rw_client.list_tools()).tools}
        assert {"get_insights", "submit_insight", "respond_insight"} <= tools

        # Submit with explicit evidence
        sub1 = _payload(await rw_client.call_tool("submit_insight", {
            "summary": "建议补充重构回归测试",
            "detail": "BetaProj 刚完成接口重构，建议运行端到端回归以降低风险。",
            "category": "risk",
            "evidence": [{"kind": "fact", "id": f1}],
            "topic_key": "beta-regression",
            "entity_id": proj,
        }))
        assert sub1["advisory_only"] is True
        assert "并非" in sub1["advisory_notice"] or "不代表用户的真实意思表述" in sub1["advisory_notice"]
        assert sub1["origin"] == "inference" and sub1["reason"] == "agent_submitted"

        # Submit without explicit evidence (uses agent_submission ref)
        sub2 = _payload(await rw_client.call_tool("submit_insight", {
            "summary": "跨项目工具复用机会",
            "detail": "可考虑将通用脚本抽离为独立工具包。",
            "category": "opportunity",
        }))
        assert sub2["advisory_only"] is True and sub2["evidence"][0]["kind"] == "agent_submission"

        # Analyzer refresh must NOT wipe active agent_submitted insights
        class _EmptyChat:
            model = "m"
            context_window = 16384
            output_tokens = 2048

            def chat(self, messages, tools=None):  # noqa: ANN001
                return ChatReply('{"insights": []}')

            def describe(self) -> str:
                return self.model

        ProactiveInsightAnalyzer(store, lambda: SH, lambda: _EmptyChat(), lambda: True, now_fn=lambda: now).run_once(force=True)
        got = _payload(await rw_client.call_tool("get_insights", {"kinds": ["proactive_advice"]}))
        assert "不代表用户的真实意思表述" in got["advisory_notice"]
        titles = {it["summary"] for it in got["items"]}
        assert {"建议补充重构回归测试", "跨项目工具复用机会"} <= titles
        assert all(it["advisory_only"] is True for it in got["items"])

        # Dismissed agent submission cannot be resurrected
        await rw_client.call_tool("respond_insight", {"insight_id": sub1["id"], "action": "dismiss", "reason": "不需要"})
        skipped = _payload(await rw_client.call_tool("submit_insight", {
            "summary": "建议补充重构回归测试",
            "detail": "不应复活。",
            "category": "risk",
            "evidence": [{"kind": "fact", "id": f1}],
            "topic_key": "beta-regression",
            "entity_id": proj,
        }))
        assert skipped["skipped"] == "dismissed"

    async with Client(build_mcp(svc, store.verify_token, stdio_token=ro_tok)) as ro_client:
        ro_tools = {t.name for t in (await ro_client.list_tools()).tools}
        assert "get_insights" in ro_tools and "submit_insight" not in ro_tools
        denied = await ro_client.call_tool("submit_insight", {"summary": "越权", "detail": "不应允许"})
        assert denied.is_error


def test_context_organizer_tick_does_not_trigger_proactive_insights(store):
    from locket_server.proactive_insights import ProactiveInsightAnalyzer

    called = []

    class _TrapChat:
        def chat(self, messages, tools=None):  # noqa: ANN001
            called.append(1)
            return ChatReply('{"insights": []}')

        def describe(self) -> str:
            return "trap"

    svc = ContextService(store, SH)
    svc.report(Principal("a", RW_ALL), text="完成一条普通进展。")
    org = ContextOrganizer(svc, _EchoChat([]))
    analyzer = ProactiveInsightAnalyzer(store, lambda: SH, lambda: _TrapChat(), lambda: True)
    org.tick()
    assert called == []
    assert analyzer.last_run_info()["ran_at"] is None


def test_session_task_remains_a_dialogue_until_confirmed(store):
    from locket_server.journal_browse import DIALOGUE_ROWS
    project = _create_entity(store, "Locket MCP接入")
    for action in ("首次配置", "重新接入"):
        fid = _insert_fact(store, ftype="progress", statement=action, state="confirmed", entity_ids=[project])
        with store._tx() as c:
            c.execute("UPDATE ctx_entities SET confirmed=0 WHERE id=?", (project,))
            c.execute("INSERT INTO ctx_agent_report_summaries(material_id,session_id,is_conversation)"
                      " SELECT material_id, ?, 1 FROM ctx_evidence WHERE fact_id=?", (action, fid))
    svc = ContextService(store, SH)
    assert not svc.query_facts(OWNER, journal_projects=True)["hits"]
    assert len(svc.query_facts(OWNER)["hits"]) == 2
    query = "WITH " + DIALOGUE_ROWS + " SELECT projects FROM dialogues"
    assert [r[0] for r in store._query(query, (True,) * 5)] == ["[]", "[]"]
    with store._tx() as c:
        c.execute("UPDATE ctx_entities SET confirmed=1 WHERE id=?", (project,))
    assert len(svc.query_facts(OWNER, journal_projects=True)["hits"]) == 2
    assert all(json.loads(r[0])[0]["id"] == f"entity:{project}" for r in store._query(query, (True,) * 5))


def test_proactive_insight_sliding_window_expiry_without_new_content_skips(store):
    from locket_server.proactive_insights import ProactiveInsightAnalyzer

    clock = [utcnow()]
    proj = _create_entity(store, "Gamma", "project")
    _insert_fact(
        store, ftype="progress", statement="Gamma 启动", state="confirmed",
        origin="user_stated", topic_key="gamma-start", entity_ids=[proj], now=clock[0],
    )
    with store._tx() as c:
        src_id = c.execute("INSERT INTO sources(name, kind) VALUES ('mic', 'mic')").lastrowid
        c.execute(
            "INSERT INTO segments(source_id, started_at, ended_at, text, speaker) VALUES (?, ?, ?, '讨论了上线计划', 'me')",
            (src_id, to_iso(clock[0]), to_iso(clock[0] + timedelta(seconds=5))),
        )
    calls = []

    class _Chat:
        model = "m"
        context_window = 16384
        output_tokens = 2048

        def chat(self, messages, tools=None):  # noqa: ANN001
            calls.append(messages)
            return ChatReply('{"insights": []}')

        def describe(self) -> str:
            return self.model

    analyzer = ProactiveInsightAnalyzer(store, lambda: SH, lambda: _Chat(), lambda: True, now_fn=lambda: clock[0])
    assert analyzer.run_once()["ran"] is True and len(calls) == 1

    # 10 days later the segment falls out of the 7-day window, with NO new content -> skipped
    clock[0] += timedelta(days=10)
    assert analyzer.run_once()["skipped"] == "unchanged" and len(calls) == 1

    # Once new content arrives after cooldown, analysis runs again
    clock[0] += timedelta(hours=2)
    f_new = _insert_fact(
        store, ftype="progress", statement="Gamma 完成验收", state="confirmed",
        origin="user_stated", topic_key="gamma-done", entity_ids=[proj], now=clock[0],
    )
    assert analyzer.run_once()["ran"] is True and len(calls) == 2
    assert f"F{f_new}" in calls[1][1]["content"]


def test_proactive_insights_strip_internal_ref_ids(store):
    from locket_server.proactive_insights import ProactiveInsightAnalyzer, _strip_internal_refs

    assert _strip_internal_refs("通道持续重试（F968）") == "通道持续重试"
    assert _strip_internal_refs("主源降级(F904、F993、F1014)，同时 F968 里提到需要固定索引。") == "主源降级，同时 此前记录中提到需要固定索引。"
    assert _strip_internal_refs("在 MacBook M3 上把文件备份到 S3 并按 F12 检查", {"M3", "S3", "F12"}) == "在 MacBook M3 上把文件备份到 S3 并按 F12 检查"
    assert _strip_internal_refs("通道持续重试（F968），顺便保留 MacBook M3 与 S3 说明。", {"F968"}) == "通道持续重试，顺便保留 MacBook M3 与 S3 说明。"

    now = utcnow()
    proj = _create_entity(store, "Alpha", "project")
    f1 = _insert_fact(
        store, ftype="progress", statement="Alpha 通道连续重试", state="confirmed",
        origin="user_stated", topic_key="alpha-retry", entity_ids=[proj], now=now,
    )

    class _ChatWithRefs:
        model = "m"
        context_window = 16384
        output_tokens = 2048

        def chat(self, messages, tools=None):  # noqa: ANN001
            return ChatReply(json.dumps({
                "insights": [{
                    "topic_key": "retry-pattern",
                    "category": "pattern",
                    "title": f"失效通道仍在重试（F{f1}）",
                    "advice": f"你在记录（见 F{f1}）里遇到多次失败，F{f1} 中建议先加熔断阈值。",
                    "evidence": [f"F{f1}"],
                }],
            }, ensure_ascii=False))

        def describe(self) -> str:
            return self.model

    analyzer = ProactiveInsightAnalyzer(store, lambda: SH, lambda: _ChatWithRefs(), lambda: True, now_fn=lambda: now)
    assert analyzer.run_once(force=True)["generated"] == 1
    row = store._query("SELECT summary, detail, evidence_json FROM insight_items WHERE kind='proactive_advice'")[0]
    assert f"F{f1}" not in row["summary"]
    assert f"F{f1}" not in row["detail"]
    assert "此前记录中" in row["detail"]
    assert json.loads(row["evidence_json"])[0]["id"] == f1

"""上下文整理器:模型只提议,程序校验;失败可重试;语音记忆入材料。"""

from __future__ import annotations

import json
from contextlib import closing
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from locket_server.context import ContextService
from locket_server.context.organizer import ContextOrganizer, sync_voice_memories
from locket_server.llm import ChatReply, LLMError
from locket_server.store import SCHEMA_VERSION, Principal, Store

TZ = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 12, 10, 4, 0, tzinfo=UTC)
A = Principal("agent-a", frozenset({"work:read", "work:write", "memory:read", "memory:write",
                                     "commitments:read", "commitments:write", "profile:read", "profile:write"}))


class FakeChat:
    def __init__(self, payload: object | Exception) -> None:
        self.payload = payload
        self.calls: list[list[dict]] = []

    def chat(self, messages, tools=None):  # noqa: ANN001
        self.calls.append(messages)
        if isinstance(self.payload, Exception):
            raise self.payload
        text = self.payload if isinstance(self.payload, str) else json.dumps(self.payload, ensure_ascii=False)
        return ChatReply(text)

    def describe(self) -> str:
        return "fake"


@pytest.fixture()
def svc(tmp_path) -> ContextService:
    return ContextService(Store(tmp_path / "t.sqlite3", tmp_path / "audio"), TZ, now_fn=lambda: NOW)


def test_organizer_publishes_proposed_only(svc):
    svc.report(A, text="周五晚上和王总吃饭,他说想聊预算。我答应周四前发报价。", occurred_at="2026-12-09T10:00")
    chat = FakeChat({"items": [
        {"type": "appointment", "statement": "周五晚上和王总吃饭", "entities": [{"name": "王总", "kind": "person"}],
         "due_at": "2026-12-11T19:00", "topic_key": "dinner-wang"},
        {"type": "todo", "statement": "周四前发报价给王总", "entities": [{"name": "王总", "kind": "person"}],
         "due_at": "2026-12-10"},
        {"type": "bogus", "statement": "非法类型会被丢弃"},
        {"type": "event", "statement": "   "},
        {"type": "event", "statement": "未来的事件时间被退回", "event_at": "2030-01-01"},
    ]})
    res = ContextOrganizer(svc, chat).run_once()
    assert res == {"organized": 1, "failed": 0, "busy": False}
    hits = svc.query_facts(A, entity="王总")["hits"]
    assert {h["statement"] for h in hits} == {"周五晚上和王总吃饭", "周四前发报价给王总"}
    assert all(h["state"] == "proposed" and h["origin"] == "organizer_inferred" for h in hits)
    ev = svc.query_facts(A, text="未来的事件时间")["hits"][0]
    assert ev["event_at"].startswith("2026-12-09")  # 退回到材料发生时间
    # 材料已整理,不再有 pending 缺口
    assert not any(g["type"] == "pending_organize" for g in svc.query_facts(A)["gaps"])


def test_organizer_never_confirms_and_ambiguous_entity_is_not_bound(svc):
    with svc.store._tx() as c:
        svc.repo.create_entity(c, kind="person", name="小王", now=NOW)
        svc.repo.create_entity(c, kind="person", name="小王", now=NOW)
    svc.report(A, text="小王说周三有空", occurred_at="2026-12-09T10:00")
    chat = FakeChat({"items": [{"type": "event", "statement": "小王说周三有空", "entities": [{"name": "小王"}],
                                "confirmed": True, "state": "confirmed"}]})
    ContextOrganizer(svc, chat).run_once()
    hit = svc.query_facts(A, text="周三有空")["hits"][0]
    assert hit["state"] == "proposed" and hit["entities"] == []  # 歧义对象不绑定


def test_failure_marks_material_and_retry(svc):
    svc.report(A, text="一些需要整理的话", occurred_at="2026-12-09T10:00")
    org = ContextOrganizer(svc, FakeChat(LLMError("boom")))
    assert org.run_once()["failed"] == 1
    assert svc.repo.one("SELECT organize_state FROM ctx_materials")["organize_state"] == "failed"
    # 读取不受影响
    assert svc.query_facts(A)["hits"] == []
    assert org.retry_failed() == 1
    org.chat = FakeChat("不是 JSON")
    assert org.run_once()["failed"] == 1
    org.retry_failed()
    org.chat = FakeChat({"items": []})
    assert org.run_once()["organized"] == 1


def test_no_chat_is_noop(svc):
    svc.report(A, text="x" * 10, occurred_at="2026-12-09T10:00")
    assert ContextOrganizer(svc, None).run_once()["organized"] is None
    assert svc.repo.one("SELECT organize_state FROM ctx_materials")["organize_state"] == "pending"


def test_sensitive_material_stays_sensitive(svc):
    p = Principal("w", frozenset(A.scopes | {"sensitive:write"}))
    svc.report(p, text="今天复查血糖偏高", occurred_at="2026-12-09T10:00", sensitivity="sensitive")
    ContextOrganizer(svc, FakeChat({"items": [{"type": "event", "statement": "复查血糖偏高"}]})).run_once()
    assert svc.query_facts(A, text="血糖")["hits"] == []
    assert svc.query_facts(Principal("r", frozenset(A.scopes | {"sensitive:read"})), text="血糖")["hits"]


def test_voice_memories_become_materials_once(svc):
    store = svc.store
    src = store.ensure_source("desk", "device")
    agent_src = store.ensure_source("kiro", "agent")
    with store._tx() as c:
        c.execute("INSERT INTO memories(source_id, created_at, kind, text) VALUES (?, ?, 'summary', ?)",
                  (src, "2026-12-09T02:00:00.000+00:00", "下午和老板约了周五review"))
        c.execute("INSERT INTO memories(source_id, created_at, kind, text) VALUES (?, ?, 'summary', ?)",
                  (agent_src, "2026-12-09T03:00:00.000+00:00", "agent 的备注不进来"))
    assert sync_voice_memories(svc) == 1
    assert sync_voice_memories(svc) == 0
    m = svc.repo.one("SELECT * FROM ctx_materials")
    assert m["source_type"] == "voice" and m["organize_state"] == "pending" and "review" in m["body"]


def test_organizer_receives_known_entities_and_proposes_attrs_and_aliases(svc):
    with svc.store._tx() as c:
        eid = svc.repo.create_entity(c, kind="project", name="Locket", now=NOW, attrs={"repo": "github.com/x/locket"})
    svc.report(A, text="Locket（也叫小L、LocketApp）现在主要用 Python 重构。", occurred_at="2026-12-09T10:00")
    chat = FakeChat({
        "items": [{
            "type": "progress",
            "statement": "Locket 使用 Python 重构",
            "entities": [{"name": "Locket", "kind": "project",
                          "attrs": {"repo": "overwrite-ignored", "lang": "Python"}, "aliases": ["LocketApp"]}],
        }],
        "alias_proposals": [{"entity": "Locket", "alias": "小L"}],
    })
    assert ContextOrganizer(svc, chat).run_once()["organized"] == 1
    user_msg = chat.calls[0][1]["content"]
    assert "已有活跃对象" in user_msg and "Locket (project)" in user_msg
    ent = svc.repo.entity(eid)
    attrs = json.loads(ent["attrs"])
    assert attrs["repo"] == "github.com/x/locket" and attrs["lang"] == "Python"
    aliases = {(a["alias"], a["origin"], a["confirmed"]) for a in svc.repo.aliases(eid)}
    assert aliases == {("LocketApp", "organizer", 0), ("小L", "organizer", 0)}


def test_structured_report_keeps_project_when_model_downgrades_entity(svc):
    with svc.store._tx() as c:
        wrong = svc.repo.create_entity(c, kind="other", name="Locket", now=NOW)
    statement = "Locket 已发布 1.5.13"
    svc.report(A, items=[
        {"type": "progress", "statement": statement, "entities": [{"name": "Locket项目", "kind": "project"}]},
        {"type": "progress", "statement": "另一项目上线", "entities": [{"name": "另一项目", "kind": "project"}]},
    ])
    chat = FakeChat({"items": [{
        "type": "progress", "statement": "已发布 1.5.13", "snippet": statement,
        "confidence": 0.98, "evidence_kind": "direct",
        "entities": [{"id": wrong, "name": "Locket", "kind": "other"},
                     {"name": "Antigravity", "kind": "other"}],
    }]})
    assert ContextOrganizer(svc, chat).run_once()["organized"] == 1
    hit, = svc.query_facts(A, types=["progress"], states=["confirmed"])["hits"]
    assert {(ref["name"], ref["kind"]) for ref in hit["entities"]} == {
        ("Locket项目", "project"), ("Antigravity", "other"),
    }


def test_v29_migration_restores_evidenced_project_without_confirming_suggestion(svc):
    statement = "Locket 已发布 1.5.13"
    svc.report(A, items=[
        {"type": "progress", "statement": statement, "entities": [{"name": "Locket项目", "kind": "project"}]},
        {"type": "progress", "statement": "另一项目上线", "entities": [{"name": "另一项目", "kind": "project"}]},
    ])
    chat = FakeChat({"items": [
        {"type": "progress", "statement": "核对 1.5.13", "snippet": statement,
         "entities": [{"name": "Locket", "kind": "other"}]},
        {"type": "progress", "statement": "准备发布到测试环境", "snippet": "已上线",
         "entities": [{"name": "未匹配", "kind": "other"}]},
    ]})
    assert ContextOrganizer(svc, chat).run_once()["organized"] == 1
    store = svc.store
    with store._tx() as c:
        wrong = svc.repo.create_entity(c, kind="other", name="Locket", now=NOW)
        c.execute("UPDATE ctx_fact_entities SET entity_id = ? WHERE fact_id = 1", (wrong,))
        c.execute("PRAGMA user_version = 29")
    store.close()
    with closing(Store(store.db_path, store.audio_dir)) as upgraded:
        fixed = ContextService(upgraded, TZ, now_fn=lambda: NOW)
        by_id = {hit["id"]: hit for hit in fixed.query_facts(A, types=["progress"])["hits"]}
        assert by_id[1]["state"] == "proposed"
        assert [(ref["name"], ref["kind"]) for ref in by_id[1]["entities"]] == [("Locket项目", "project")]
        assert [(ref["name"], ref["kind"]) for ref in by_id[2]["entities"]] == [("未匹配", "other")]
        assert upgraded._query("PRAGMA user_version")[0][0] == SCHEMA_VERSION
        assert upgraded._query("PRAGMA foreign_key_check") == []


def test_project_uses_full_repository_across_clients_and_avoids_same_name_collision(svc):
    for name, repo, client, statement in (
        ("落客", "https://github.com/acme/locket.git", "mac", "发布桌面端"),
        ("个人记忆库", "git@github.com:Acme/Locket.git", "win", "发布 Windows 客户端"),
        ("落客", "https://github.com/other/locket.git", "other", "发布无关项目"),
        ("落客", "https://github.com/acme/locket.git", "mac", "发布后端"),
    ):
        svc.report(A, client=client, items=[{
            "type": "progress", "statement": statement,
            "entities": [{"kind": "project", "name": name, "attrs": {"repo": repo}}],
        }])
        chat = FakeChat({"items": [{"type": "progress", "report_index": 0, "statement": statement,
                                    "snippet": statement, "confidence": 1, "evidence_kind": "direct"}]})
        assert ContextOrganizer(svc, chat).run_once()["organized"] == 1
    hits = {row["statement"]: row["entities"][0]["id"] for row in svc.query_facts(A, types=["progress"])["hits"]}
    assert hits["发布桌面端"] == hits["发布 Windows 客户端"] == hits["发布后端"]
    assert hits["发布无关项目"] != hits["发布桌面端"]


def test_v30_reconciles_legacy_display_name_and_context_projects(svc):
    store = svc.store
    legacy = store.add_work_update(source_name="windows", project="旧仓库", summary="历史工作进展", occurred_at=NOW)
    store.update_project_fields(legacy["project_id"], display_name="现在的名字", aliases=["旧称谓"])
    with store._tx() as c:
        old_id = svc.repo.create_entity(c, kind="project", name="旧仓库", now=NOW)
        keep_id = svc.repo.create_entity(c, kind="project", name="现在的名字", now=NOW)
        repo_a = svc.repo.create_entity(c, kind="project", name="月面项目", now=NOW,
                                       attrs={"repo": "github.com/acme/moon"})
        repo_b = svc.repo.create_entity(c, kind="project", name="月面工具", now=NOW,
                                       attrs={"repo": "git@github.com:acme/moon.git"})
        c.execute("PRAGMA user_version = 30")
    store.close()
    with closing(Store(store.db_path, store.audio_dir)) as upgraded:
        context = ContextService(upgraded, TZ)
        assert context.repo.entity(old_id)["id"] == keep_id
        assert context.repo.entity(repo_b)["id"] == repo_a
        row, = upgraded._query("SELECT project_id, name FROM ctx_journal_work_projects WHERE work_id = ?",
                               (legacy["project_id"],))
        assert tuple(row) == (f"entity:{keep_id}", "现在的名字")
        assert {alias["alias"] for alias in context.repo.aliases(keep_id)} >= {"旧仓库", "旧称谓"}


def test_permission_washing_category_blocked(svc):
    """低权令牌的材料不能让整理器写出越权类别的事实(以材料 granted_scopes 为写上限)。"""
    low = Principal("low", frozenset({"work:write"}))
    svc.report(low, items=[{"type": "progress", "statement": "工作进展"}])
    chat = FakeChat({"items": [
        {"type": "progress", "statement": "工作进展"},
        {"type": "preference", "statement": "越权的偏好"},  # profile:write 不在快照内 → 丢弃
    ]})
    assert ContextOrganizer(svc, chat).run_once()["organized"] == 1
    adm = Principal("adm", frozenset({"owner"}))
    stmts = {h["statement"] for h in svc.query_facts(adm, include_closed=True)["hits"]}
    assert "工作进展" in stmts and "越权的偏好" not in stmts


def test_permission_washing_sensitive_blocked(svc):
    """快照没有 sensitive:write 时,整理器抽出的敏感事实必须丢弃。"""
    with svc.store._tx() as c:
        svc.repo.insert_material(
            c, source_type="agent", source_client="low", token_name="low", occurred_at=NOW, received_at=NOW,
            sensitivity="sensitive", body="复查血糖偏高", organize_pending=True,
            granted_scopes=json.dumps(["memory:write"]),
        )
    chat = FakeChat({"items": [{"type": "event", "statement": "复查血糖偏高"}]})
    assert ContextOrganizer(svc, chat).run_once()["organized"] == 1
    adm = Principal("adm", frozenset({"owner"}))
    assert svc.query_facts(adm, include_closed=True)["hits"] == []


def test_organizer_uses_context_rules_as_prompt_base(svc):
    """默认提示词来自 context_rules;用户覆盖会替换/追加到系统提示。"""
    from locket_server.context_rules import DEFAULT_CONTEXT_RULES

    svc.report(A, text="随便说点什么", occurred_at="2026-12-09T10:00")
    chat = FakeChat({"items": []})
    ContextOrganizer(svc, chat, rules={"fact_extraction": "自定义整理基座XYZ"}).run_once()
    system = chat.calls[0][0]["content"]
    assert "自定义整理基座XYZ" in system
    assert DEFAULT_CONTEXT_RULES["fact_extraction"] not in system
    # 未覆盖时使用仓库默认提示词基座
    svc.report(A, text="再来一句", occurred_at="2026-12-09T11:00")
    chat2 = FakeChat({"items": []})
    ContextOrganizer(svc, chat2).run_once()
    assert DEFAULT_CONTEXT_RULES["fact_extraction"] in chat2.calls[0][0]["content"]


def test_system_conversation_backfills_behind_old_voice_cursor(svc):
    system = svc.store.ensure_source("locket", "system")
    svc.store.add_memory(system, "conversation", "录音提到周五验收", created_at=NOW)
    with svc.store._tx() as c:
        c.execute("INSERT INTO ctx_state(key, value) VALUES ('voice_cursor', '9999')")
    assert sync_voice_memories(svc) == 1
    assert sync_voice_memories(svc) == 0
    chat = FakeChat({"items": [{"type": "event", "statement": "周五验收"}]})
    assert ContextOrganizer(svc, chat).run_once()["organized"] == 1
    assert svc.query_facts(A, text="周五验收")["hits"][0]["state"] == "proposed"


def test_agent_conversation_requires_grounding_and_reuses_topic(svc):
    agent = Principal("dialogue-client", frozenset({"read", "write"}))
    first = svc.report(agent, text="周末想在公园散步。")
    chat = FakeChat({"items": [], "conversation": {
        "topic": "周末安排", "summary": "想去公园散步", "snippet": "周末想在公园散步",
    }})
    organizer = ContextOrganizer(svc, chat)
    assert organizer.run_once()["organized"] == 1
    match = svc.repo.one("SELECT topic, summary FROM ctx_agent_conversations WHERE material_id = ?",
                         (first["material_id"],))
    assert tuple(match) == ("周末安排", "想去公园散步")

    svc.report(agent, text="公园可能下雨。")
    other = FakeChat({"items": [], "conversation": {
        "topic": "周末安排", "summary": "继续讨论出游", "snippet": "这句原话不存在",
    }})
    organizer.chat = other
    assert organizer.run_once()["organized"] == 1
    assert "周末安排" in other.calls[0][1]["content"]
    assert len(svc.repo.q("SELECT * FROM ctx_agent_conversations")) == 1


def test_missing_session_metadata_uses_a_grounded_match_from_the_same_agent(svc):
    agent = Principal("windows", frozenset({"work:write"}))
    other = Principal("mac", agent.scopes)
    for reporter, title in ((agent, "Windows 更新验证"), (other, "其他来源的会话")):
        svc.report(reporter, items=[{"type": "progress", "statement": "第一轮验证通过"}],
                   session_id="same-id", session_title=title)
    follow_up = "刚才这轮 Windows 更新验证已通过"
    missing = svc.report(agent, items=[{"type": "progress", "statement": follow_up}], report_kind="conversation")
    chat = FakeChat({"items": [], "conversation": {
        "topic": "验证完成", "summary": "Windows 已通过更新验证。", "snippet": follow_up, "match_index": 0,
    }})
    ContextOrganizer(svc, chat).run_once()
    assert "Windows 更新验证" in chat.calls[-1][1]["content"]
    assert "其他来源的会话" not in chat.calls[-1][1]["content"]
    row = svc.repo.one("SELECT topic_key, topic FROM ctx_agent_conversations WHERE material_id = ?",
                       (missing["material_id"],))
    assert tuple(row) == ("same-id", "Windows 更新验证")

    unrelated = svc.report(agent, items=[{"type": "progress", "statement": "新会话测试"}],
                           report_kind="conversation")
    chat = FakeChat({"items": [], "conversation": {
        "topic": "Windows 更新验证", "summary": "开始了另一轮测试。", "snippet": "新会话测试",
    }})
    ContextOrganizer(svc, chat).run_once()
    row = svc.repo.one("SELECT topic_key FROM ctx_agent_conversations WHERE material_id = ?",
                       (unrelated["material_id"],))
    assert row["topic_key"] != "same-id"


def test_transient_retry_is_bounded_and_manual_retry_is_scoped(svc):
    svc.report(A, text="测试材料甲")
    svc.report(A, text="测试材料乙")
    org = ContextOrganizer(svc, FakeChat(LLMError("POST /chat/completions 返回 HTTP 429: unavailable")))
    assert org.run_once()["failed"] == 2
    assert org.run_once()["failed"] == 0
    for _ in range(3):
        with svc.store._tx() as c:
            c.execute("UPDATE ctx_material_retries SET retry_at = '2000' WHERE retry_at IS NOT NULL")
        assert org.run_once()["failed"] == 2
    assert not svc.repo.q("SELECT * FROM ctx_material_retries WHERE retry_at IS NOT NULL")
    mid = svc.material_stats(org.principal)["failed_samples"][0]["id"]
    assert svc.retry_failed_materials(org.principal, mid)["retried"] == 1
    org.chat = FakeChat({"items": []})
    assert org.run_once()["organized"] == 1
    assert svc.material_stats(org.principal)["failed"] == 1


def test_dismissed_failure_survives_restart_and_skips_all_retries(svc):
    from locket_server.service import InvalidInput, PermissionDenied

    first = svc.report(A, text="保留原文甲")["material_id"]
    second = svc.report(A, text="保留原文乙")["material_id"]
    org = ContextOrganizer(svc, FakeChat(LLMError("无法连接 example: ConnectError")))
    owner = org.principal
    assert not svc.set_material_ignored(owner, first, ignored=True)["changed"]
    assert org.run_once()["failed"] == 2
    with pytest.raises(PermissionDenied):
        svc.set_material_ignored(A, first, ignored=True)
    for bad in [True, None, 0, 1.5, "1"]:
        with pytest.raises(InvalidInput):
            svc.set_material_ignored(owner, bad, ignored=True)
    assert svc.set_material_ignored(owner, first, ignored=True)["changed"]
    assert not svc.set_material_ignored(owner, first, ignored=True)["changed"]
    assert not svc.repo.q("SELECT * FROM ctx_material_retries WHERE material_id = ?", (first,))
    db, audio = svc.store.db_path, svc.store.audio_dir
    svc.store.close()
    with closing(Store(db, audio)) as store:
        ctx = ContextService(store, TZ, now_fn=lambda: NOW)
        org = ContextOrganizer(ctx, FakeChat({"items": []}))
        stats = ctx.material_stats(owner, counts_only=True)
        assert stats["failed"] == 1 and stats["ignored"] == 1 and "failed_samples" not in stats
        assert [row["id"] for row in ctx.material_stats(owner)["failed_samples"]] == [second]
        assert ctx.material_stats(owner, ignored=True)["failed_samples"][0]["preview"] == "保留原文甲"
        assert ctx.retry_failed_materials(owner, first)["retried"] == 0
        assert ctx.retry_failed_materials(owner)["retried"] == 1
        assert org.retry_failed() == 0
        assert org.run_once()["organized"] == 1
        assert ctx.material_stats(owner)["failed"] == 0
        assert ctx.set_material_ignored(owner, first, ignored=False)["changed"]
        assert ctx.material_stats(owner)["failed"] == 1
        assert org.run_once()["organized"] == 0
        assert ctx.retry_failed_materials(owner, first)["retried"] == 1
        assert org.run_once()["organized"] == 1


def test_ignored_failures_do_not_hide_older_pages(svc):
    for i in range(11):
        svc.report(A, text=f"材料 {i}")
    org = ContextOrganizer(svc, FakeChat(LLMError("invalid")))
    assert org.run_once(limit=11)["failed"] == 11
    owner = org.principal
    last = svc.material_stats(owner, offset=10)
    assert len(last["failed_samples"]) == 1
    svc.set_material_ignored(owner, last["failed_samples"][0]["id"], ignored=True)
    assert svc.material_stats(owner, offset=10)["offset"] == 0
    assert len(svc.material_stats(owner)["failed_samples"]) == 10


def test_incidental_voice_tasks_stay_in_recording(svc):
    src = svc.store.ensure_source("home", "device")
    remark = "现场有人表示要写退货码，具体说话人不明"
    actual = "提醒我周五寄回包裹"
    svc.store.add_memory(src, "summary", f"{remark}。{actual}。", created_at=NOW)
    assert sync_voice_memories(svc) == 1
    chat = FakeChat({"items": [{"type":"todo", "statement":text, "snippet":text}
                                for text in [remark, actual]]})
    assert ContextOrganizer(svc, chat).run_once()["organized"] == 1
    assert [r["statement"] for r in svc.repo.q("SELECT statement FROM ctx_facts")] == [actual]
    assert remark in svc.repo.one("SELECT body FROM ctx_materials")["body"]


@pytest.mark.parametrize("restricted,other_repo", [(False, False), (True, False), (False, True)])
def test_organizer_project_update_and_consolidation(svc, restricted, other_repo):
    repo = "github.com/acme/photos"
    with svc.store._tx() as c:
        a, b = [svc.repo.create_entity(c, kind="project", name=name, now=NOW, attrs={"repo": fingerprint, "stage": "立项"})
                for name, fingerprint in [("相册", repo), ("Photos", "github.com/other/photos" if other_repo else repo)]]
    if restricted:
        svc.store.add_token("reader", ["work:read"], projects={str(a): "read"})
    for pid, text in [(a, "进入测试"), (b, "开始联调")]:
        author = Principal(f"writer-{pid}", A.scopes)
        svc.report(author, client=str(pid), text=text, occurred_at=f"2026-12-09T{10 if pid == a else 11}:00")
        project = {"kind": "project", "id": pid, "attrs": {"stage": text}}
        if pid == b:
            project.update(related_project_id=a, merge_reason="相同的仓库")
        chat = FakeChat({"items": [{"type": "progress", "statement": text, "snippet": text, "entities": [project]}]})
        assert ContextOrganizer(svc, chat).run_once()["organized"] == 1
    merged = not restricted and not other_repo
    assert json.loads(svc.repo.entity(a)["attrs"])["stage"] == ("开始联调" if merged else "进入测试")
    assert (svc.repo.one("SELECT status FROM ctx_entities WHERE id=?", (b,))[0] == "merged") == merged
    assert len(svc.get_handoff(A, entity_id=a)["recent_progress"]) == (2 if merged else 1)
    if merged:
        from locket_server.context.review import decide_project
        review = svc.repo.one("SELECT * FROM ctx_project_reviews WHERE status='merged'")
        assert review["decided_by"] == "locket-organizer"
        decide_project(svc, Principal("owner", frozenset({"owner"})), review["id"], "undo")
        assert len(svc.get_handoff(A, entity_id=a)["recent_progress"]) == 1
        assert json.loads(svc.repo.entity(a)["attrs"])["stage"] == "进入测试"
        svc.report(A, text="再次检查项目")
        chat.payload["items"][0].update(statement="再次检查项目", snippet="再次检查项目")
        assert ContextOrganizer(svc, chat).run_once()["organized"] == 1
        assert svc.repo.entity(b)["id"] == b


def test_new_project_pending_wakes_once_and_missing_heartbeat_is_actionable(svc):
    first = svc.report(A, text="准备开始")
    assert first["waiting_for"] == "serve"
    calls = []
    svc.organizer_ready = True
    svc.wake_organizer = lambda: calls.append(True)
    item = {"type": "progress", "statement": "完成初稿", "entities": [{"kind": "project", "name": "新项目"}]}
    for _ in range(2):
        svc.report(A, items=[item])
    assert calls == [True]
    assert "pending_organize" in {g["type"] for g in svc.get_handoff(A, project="新项目")["gaps"]}


def test_voice_dedup_is_per_input_and_organizer_gets_distinct_ids(svc):
    for name in ("windows-desk", "phone-home", "phone-home"):
        src = svc.store.ensure_source(name, "device")
        with svc.store._tx() as c:
            c.execute("INSERT INTO memories(source_id, created_at, kind, text) VALUES (?, ?, 'summary', ?)",
                      (src, "2026-12-09T02:00:00.000+00:00", "完成周报"))
    assert sync_voice_memories(svc) == 2
    chat = FakeChat({"items": []})
    ContextOrganizer(svc, chat).run_once()
    metadata = [json.loads(call[1]["content"].split("来源: ")[-1].splitlines()[0]) for call in chat.calls]
    assert {m["label"] for m in metadata} == {"windows-desk", "phone-home"}
    assert len({m["id"] for m in metadata}) == 2


def test_turn_with_work_fact_keeps_user_input_private_from_work_only_reader(svc):
    result = svc.report(A, report_kind="conversation", session_title="进度核对",
                        turn={"source": "original", "user": "请核对进度，晚饭后再联系我", "reply": "结果：发布完成"},
                        items=[{"type": "progress", "statement": "发布完成"}])
    chat = FakeChat({"items": [{"type": "progress", "statement": "发布完成", "snippet": "发布完成"}]})
    assert ContextOrganizer(svc, chat).run_once()["organized"] == 1
    reader = Principal("work-reader", frozenset({"work:read"}))
    evidence = svc.get_evidence(reader, result["material_id"])
    assert evidence["redacted"] and not evidence["snippets"] and "body" not in evidence
    assert "晚饭后" in svc.get_evidence(A, result["material_id"])["body"]


@pytest.mark.parametrize("bad", [None, "missing", "duplicate", "cross"])
def test_batch_isolates_invalid_rows(svc, bad):
    for n in range(5):
        svc.report(A, text=f"需要核对第{n}项", session_id="batch", report_kind="conversation")
    rows = svc.repo.q("SELECT id, body FROM ctx_materials ORDER BY id")
    results = [{"material_id": r["id"], "items": [
        {"type": "todo", "statement": r["body"], "snippet": r["body"]}]} for r in rows]
    if bad == "missing":
        results.pop()
    if bad == "duplicate":
        results.append(results[-1])
    if bad == "cross":
        results[-1]["items"][0]["snippet"] = rows[0]["body"]

    class BatchChat(FakeChat):
        def chat(self, messages, tools=None):
            self.payload = {"results": results} if not self.calls else {"items": []}
            return super().chat(messages)
    chat = BatchChat(None)
    assert ContextOrganizer(svc, chat).run_once()["organized"] == 5
    assert len(chat.calls) == (2 if bad else 1)
    evidence = svc.repo.q("SELECT m.body, e.snippet FROM ctx_evidence e JOIN ctx_materials m ON m.id=e.material_id")
    assert len(evidence) == (4 if bad else 5)
    assert all(r["body"] == r["snippet"] for r in evidence)


def test_batch_closes_over_current_token_and_session(svc):
    token = svc.store.add_token("batch-agent", ["memory:write", "commitments:write"])
    principal = svc.store.verify_token(token)
    for n in range(2):
        svc.report(principal, text=f"我要核对第{n}项", session_id="batch", report_kind="conversation")
    rows = svc.repo.q("SELECT id, body FROM ctx_materials")
    class RevokingChat(FakeChat):
        def chat(self, messages, tools=None):
            svc.store.revoke_token("batch-agent")
            return super().chat(messages)
    chat = RevokingChat({"results": [{"material_id": r["id"], "items": [
        {"type": "todo", "statement": r["body"], "snippet": r["body"]}]} for r in rows]})
    assert ContextOrganizer(svc, chat).run_once()["failed"] == 2
    assert not svc.repo.q("SELECT id FROM ctx_facts")


@pytest.mark.parametrize(("window", "expected"), [(4096, 100), (1048576, 14)])
def test_window_budget_and_evidence_over_100_inputs(svc, window, expected):
    import re
    for n in range(100):
        svc.report(A, text=f"check item {n:03d}", session_id="benchmark", report_kind="conversation")
    class Echo(FakeChat):
        context_window = window
        def chat(self, messages, tools=None):
            content = messages[-1]["content"]
            def fact(text):
                return {"type": "todo", "statement": text, "snippet": text}
            if '[{"material_id":' in content:
                rows = json.loads(content[content.index('[{"material_id":'):])
                self.payload = {"results": [
                    {"material_id": row["material_id"], "items": [fact(row["body"])],
                     "conversation": {"topic": "Check", "summary": row["body"], "snippet": row["body"]}}
                    for row in rows]}
            else:
                self.payload = {"items": [fact(re.search(r"check item [0-9]+", content)[0])]}
            return super().chat(messages)
    chat = Echo(None)
    org = ContextOrganizer(svc, chat)
    process = org.tick if expected == 14 else org.run_once
    assert [process()["organized"] for _ in range(4)] == [30, 30, 30, 10]
    assert len(chat.calls) == expected
    evidence = svc.repo.q("SELECT m.body, e.snippet FROM ctx_evidence e JOIN ctx_materials m ON m.id=e.material_id")
    assert len(evidence) == 100
    assert all(r["body"] == r["snippet"] for r in evidence)
    if expected == 14:
        assert len(svc.repo.q("SELECT 1 FROM ctx_agent_report_summaries WHERE summary<>''")) == 100


def test_gateway_counts_calls_not_materials_and_resumes(svc):
    from datetime import timedelta
    clock = NOW
    svc._now = lambda: clock
    for n in range(30):
        svc.report(A, text=f"更新模块 {n}")
    chat = FakeChat(LLMError("POST /chat/completions 返回 HTTP 503: gateway"))
    org = ContextOrganizer(svc, chat)
    assert org.tick()["failed"] == 0
    assert org.probe_at == NOW + timedelta(minutes=1)
    assert len(chat.calls) == 3
    assert not svc.repo.q("SELECT * FROM ctx_material_retries")
    assert svc.store.pending_context_material_count() == 30
    org.tick()
    assert len(chat.calls) == 3
    clock += timedelta(minutes=1)
    org.tick()
    assert len(chat.calls) == 4 and chat.calls[-1] == [{"role": "user", "content": "Reply only OK"}]
    assert org.probe_at == clock + timedelta(minutes=5)
    clock += timedelta(minutes=5)
    chat.chat = lambda messages: ChatReply("OK" if len(messages) == 1 else '{"items":[]}')
    assert org.run_once()["organized"] == 30
    assert not org.probe_at and svc.store.pending_context_material_count() == 0


def test_workspace_receipt_direct_write_and_conflict(svc):
    chat = FakeChat(AssertionError("direct report must not use model"))
    org = ContextOrganizer(svc, chat)
    with svc.store._tx() as c:
        pid, other = [svc.repo.create_entity(c, kind="project", name=n, now=NOW) for n in ("One", "Two")]
    ws = dict(workspace_path=r"C:\secret\Client", device_id="win")
    item = {"type": "progress", "statement": "测试通过", "confirmed": True}
    result = svc.report(A, items=[dict(item, entities=[{"kind": "project", "id": pid}])], **ws)
    assert result["project_id"] == pid and result["project_name"] == "One"
    assert result["items"][0]["state"] == "proposed"
    second = svc.report(A, items=[item], workspace_path="c:/secret/client/", device_id="win")
    assert second["organize"] == "done" and second["project_id"] == pid
    retry = svc.report(A, items=[item], **ws)
    assert retry["duplicate"] and retry["project_id"] == pid
    assert org.tick()["organized"] == 0 and not chat.calls
    assert "secret" not in str(svc.repo.one("SELECT workspace_key FROM ctx_material_workspaces")[0])
    different = svc.report(A, items=[item], workspace_path=ws["workspace_path"], device_id="win2")
    assert "project_id" not in different and different["organize"] == "pending"
    conflict = svc.report(A, items=[dict(item, entities=[{"kind": "project", "id": other}])], **ws)
    assert conflict["organize"] == "pending" and "project_id" not in conflict
    assert conflict["warnings"][-1]["code"] == "workspace_conflict"


def test_invalid_json_records_reason_schedules_retry_and_pauses_after_three(svc):
    from datetime import timedelta
    clock = NOW
    svc._now = lambda: clock
    for n in range(5):
        svc.report(A, text=f"bad-json-{n}", sensitivity="normal")
    # Force single-item path (no batch) by mixing sensitivity or using small window
    class BadJsonChat(FakeChat):
        context_window = 4096

    chat = BadJsonChat("not json at all")
    org = ContextOrganizer(svc, chat)
    res = org.run_once()
    # Items 1 & 2 fail immediately; item 3 hits the 3-failure threshold and pauses (stays pending with items 4 & 5)
    assert res["failed"] == 2
    assert org.probe_at == clock + timedelta(minutes=1)
    failed_rows = svc.repo.q(
        "SELECT id, organize_error FROM ctx_materials WHERE organize_state = 'failed' ORDER BY id"
    )
    assert len(failed_rows) == 2
    assert all("LLMError" in r["organize_error"] and "JSON" in r["organize_error"] for r in failed_rows)
    retries = svc.repo.q("SELECT material_id, attempts, retry_at FROM ctx_material_retries ORDER BY material_id")
    assert len(retries) == 2
    assert all(r["attempts"] == 1 and r["retry_at"] is not None for r in retries)
    # Remaining 3 (including the one that tripped the breaker) stay pending untouched
    assert svc.store.pending_context_material_count() == 3


def test_invalid_json_retries_on_fallback_client(svc):
    from locket_server.llm import FallbackChatClient

    svc.report(A, text="需要整理的内容")
    primary = FakeChat("not valid json")
    backup = FakeChat({"items": [{"type": "note", "statement": "已由备用模型整理", "snippet": "需要整理的内容"}]})
    org = ContextOrganizer(svc, FallbackChatClient(primary, backup))
    res = org.run_once()
    assert res["organized"] == 1 and res["failed"] == 0
    assert len(primary.calls) == 1 and len(backup.calls) == 1


def test_retry_failed_materials_supports_ids_clears_retries_and_wakes(svc):
    owner = Principal("owner", frozenset({"owner", "admin", "read", "write"}))
    woken = []
    svc.wake_organizer = lambda: woken.append(True)
    m1 = svc.report(A, text="fail-1")["material_id"]
    m2 = svc.report(A, text="fail-2")["material_id"]
    m3 = svc.report(A, text="fail-3")["material_id"]
    with svc.store._tx() as c:
        for mid in (m1, m2, m3):
            c.execute("UPDATE ctx_materials SET organize_state='failed', organize_error='LLMError: x' WHERE id=?", (mid,))
            c.execute("INSERT OR REPLACE INTO ctx_material_retries VALUES (?, 2, '2026-12-20T12:00:00+00:00')", (mid,))
    svc.set_material_ignored(owner, m3, ignored=True)

    # Retrying selected IDs skips ignored m3 and clears retries for m1 only
    res = svc.retry_failed_materials(owner, ids=[m1, m3])
    assert res == {"retried": 1}
    assert woken == [True]
    assert svc.repo.one("SELECT organize_state FROM ctx_materials WHERE id=?", (m1,))[0] == "pending"
    assert svc.repo.one("SELECT organize_state FROM ctx_materials WHERE id=?", (m2,))[0] == "failed"
    assert svc.repo.one("SELECT organize_state FROM ctx_materials WHERE id=?", (m3,))[0] == "failed"
    assert svc.repo.one("SELECT 1 FROM ctx_material_retries WHERE material_id=?", (m1,)) is None
    assert svc.repo.one("SELECT 1 FROM ctx_material_retries WHERE material_id=?", (m2,)) is not None


def test_workspace_learns_model_project_and_write_only_reuses_id(svc):
    writer = Principal("writer", frozenset({"work:write"}))
    ws = dict(workspace_path="/home/user/my-project", device_id="desk")
    item = {"type": "progress", "statement": "已完成初版"}
    first = svc.report(writer, items=[item], **ws)
    assert first["organize"] == "pending"
    chat = FakeChat({"items": [dict(item, snippet=item["statement"], entities=[{"kind": "project", "name": "Demo"}])]})
    assert ContextOrganizer(svc, chat).run_once()["organized"] == 1
    assert "/home/user" not in str(chat.calls)
    result = svc.report(writer, items=[dict(item, statement="完成第二版")], **ws)
    assert result["organize"] == "done" and "project_name" not in result
    pid = result["project_id"]
    assert svc.report(writer, items=[item], **ws)["project_id"] == pid
    by_id = svc.report(writer, items=[dict(item, entities=[{"kind": "project", "id": pid}])])
    assert by_id["project_id"] == pid and by_id["organize"] == "done"


def test_only_scheduled_structured_success_probe_skips_extraction(svc):
    turn = dict(source="structured", trigger="scheduled", user="桥保活探测",
                reply="PING-OK status_code_expected_200; prompt_tokens=9862")
    report = dict(report_kind="conversation", session_id="check", session_title="保活")
    r = svc.report(A, turn=turn, **report)
    assert r["organize"] == "done" and svc.repo.material(r["material_id"])["body"]
    chat = FakeChat(AssertionError())
    ContextOrganizer(svc, chat).tick()
    assert not chat.calls
    for other in (dict(turn, source="original"), dict(turn, reply="PING-FAIL"), dict(turn, reply="PING-OK 还有进展")):
        assert svc.report(A, turn=other, **report)["organize"] == "pending"


def test_mixed_turn_retains_direct_fact_if_extraction_fails(svc):
    with svc.store._tx() as c:
        pid = svc.repo.create_entity(c, kind="project", name="Demo", now=NOW)
    report = svc.report(A, turn={"source": "original", "user": "还要检查导出"}, report_kind="conversation",
                        session_title="导出", entity_id=pid, items=[{"type": "progress", "statement": "导入测试通过"}])
    assert report["items"][0]["organize"] == "done" and report["organize"] == "pending"
    org = ContextOrganizer(svc, FakeChat(LLMError("offline")))
    assert org.run_once()["failed"] == 1
    assert svc.repo.fact(report["items"][0]["fact_id"])["statement"] == "导入测试通过"


def test_reorganization_replaces_only_on_success(svc):
    svc.report(A, text="已完成导入及导出")
    org = ContextOrganizer(svc, FakeChat({"items": [{"type": "progress", "statement": "已完成导入"}]}))
    assert org.run_once()["organized"] == 1
    with svc.store._tx() as c:
        org.prepare_rebuild(c, mode="preserve_user")
    org.chat = FakeChat(LLMError("offline"))
    assert org.run_once()["failed"] == 1
    assert svc.repo.one("SELECT state FROM ctx_facts")[0] == "proposed"
    org.retry_failed()
    org.chat = FakeChat({"items": [{"type": "progress", "statement": "已完成导入及导出"}]})
    assert org.run_once()["organized"] == 1
    assert [r[0] for r in svc.repo.q("SELECT state FROM ctx_facts ORDER BY id")] == ["superseded", "proposed"]


def test_open_todos_injected_and_resolved_with_guards(svc):
    with svc.store._tx() as c:
        pid = svc.repo.create_entity(c, kind="project", name="Alpha", now=NOW)
        other_pid = svc.repo.create_entity(c, kind="project", name="Beta", now=NOW)
        common = dict(
            type="todo", topic_key="", due_at=None, received_at=NOW, state="confirmed",
            origin="user_stated", sensitivity="normal", supersedes=None, conflict_of=None,
            owner_token="owner", source_client="", material_id=None, organized=True,
            now=NOW, actor="owner",
        )
        t1 = svc.repo.insert_fact(c, statement="升级网关驱动", event_at=NOW - timedelta(days=2), entity_ids=[pid], **common)
        t_future = svc.repo.insert_fact(c, statement="下周压测", event_at=NOW, entity_ids=[pid], **common)
        t_other = svc.repo.insert_fact(c, statement="另一项目待办", event_at=NOW - timedelta(days=2), entity_ids=[other_pid], **common)
        t_reopened = svc.repo.insert_fact(c, statement="人工重开的待办", event_at=NOW - timedelta(days=3), entity_ids=[pid], **common)
        svc.repo.transition(c, t_reopened, "done", actor="owner", now=NOW - timedelta(days=2), can_confirm=True)
        svc.repo.transition(c, t_reopened, "confirmed", actor="owner", now=NOW, can_confirm=True)

    svc.report(
        A,
        turn={"source": "original", "user": "网关驱动已经升级完成并验证。", "reply": "已完成升级"},
        report_kind="conversation",
        entity_id=pid,
        occurred_at=(NOW - timedelta(days=1)).isoformat(),
    )
    chat = FakeChat({
        "items": [],
        "resolves_fact_ids": [t1, t_future, t_other, t_reopened],
    })
    org = ContextOrganizer(svc, chat)
    assert org.run_once()["organized"] == 1
    user_prompt = chat.calls[0][1]["content"]
    assert f"[fact_id={t1}]" in user_prompt
    assert f"[fact_id={t_other}]" not in user_prompt
    assert svc.repo.fact(t1)["state"] == "done"
    assert svc.repo.fact(t_future)["state"] == "confirmed"
    assert svc.repo.fact(t_other)["state"] == "confirmed"
    assert svc.repo.fact(t_reopened)["state"] == "confirmed"

    # Unscoped general todo (no project entity) is also injected and resolved by a later unrelated session.
    with svc.store._tx() as c:
        t_general = svc.repo.insert_fact(
            c, type="todo", statement="给手机续费流量包", topic_key="", event_at=NOW - timedelta(days=2),
            due_at=None, received_at=NOW, state="confirmed", origin="user_stated", sensitivity="normal",
            supersedes=None, conflict_of=None, owner_token="owner", source_client="", entity_ids=[],
            material_id=None, organized=True, now=NOW, actor="owner",
        )
    svc.report(A, text="刚才已经把手机流量包续费好了。", occurred_at=NOW.isoformat())
    chat2 = FakeChat({"items": [], "resolves_fact_ids": [t_general]})
    org2 = ContextOrganizer(svc, chat2)
    assert org2.run_once()["organized"] == 1
    assert f"[fact_id={t_general}]" in chat2.calls[0][1]["content"]
    assert svc.repo.fact(t_general)["state"] == "done"

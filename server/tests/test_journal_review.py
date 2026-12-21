from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from locket_server.context.organizer import ContextOrganizer
from locket_server.context.review import (
    decide_project,
    decide_transcript,
    people_directory,
    reject_selected,
    review_queue,
)
from locket_server.store import Principal
from locket_server.summarize import Summarizer

from test_context_organizer import A, FakeChat, svc

TZ = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 12, 10, 4, 0, tzinfo=UTC)


def test_confident_facts_publish_and_uncertain_relationship_can_be_corrected(svc):
    svc.report(A, text="我答应周四发报价。王明可能是我的新同事。小张也许是设计负责。")
    chat = FakeChat({"items": [
        {"type": "todo", "statement": "周四发报价", "snippet": "我答应周四发报价",
         "confidence": 0.96, "evidence_kind": "direct"},
        {"type": "todo", "statement": "预约新客户", "snippet": "原文没有这句话",
         "confidence": 0.99, "evidence_kind": "direct"},
        {"type": "note", "statement": "王明可能是用户的同事", "snippet": "王明可能是我的新同事",
         "entities": [{"name": "王明", "kind": "person"}], "confidence": 0.5, "evidence_kind": "inferred"},
        {"type": "note", "statement": "小张也许负责设计", "snippet": "小张也许是设计负责",
         "entities": [{"name": "小张", "kind": "person"}], "confidence": 0.75, "evidence_kind": "inferred"},
    ]})
    organizer = ContextOrganizer(svc, chat)
    owner = organizer.principal
    assert organizer.run_once()["organized"] == 1
    confirmed = svc.query_facts(owner, states=["confirmed"])["hits"]
    assert {item["statement"] for item in confirmed} == {"周四发报价", "小张也许负责设计"}
    proposed = review_queue(svc, owner)["facts"]
    # Lean review queue omits plain low-confidence person notes while keeping uncertain todos.
    assert {item["statement"] for item in proposed} == {"预约新客户"}
    assert [f["statement"] for f in people_directory(svc, owner, 0)["facts"]] == ["小张也许负责设计"]
    person = next(item for item in svc.query_facts(owner, states=["proposed"])["hits"] if item["type"] == "note")
    svc.confirm_fact(owner, person["id"], statement="王铭是用户的新同事", person_name="王铭")
    directory = people_directory(svc, owner, 0)["facts"]
    assert {f["entities"][0]["name"] for f in directory} == {"王铭", "小张"}
    assert any(f["statement"] == "王铭是用户的新同事" for f in directory)
    svc.report(A, text="第一次和新同事合作。")
    organizer.chat = FakeChat({"items": []})
    assert organizer.run_once()["organized"] == 1
    prompt = organizer.chat.calls[0][1]["content"]
    assert "王明可能是用户的同事" in prompt and "王铭是用户的新同事" in prompt


def test_transcript_review_preserves_audio_text_and_reuses_human_feedback(svc):
    store = svc.store
    source = store.ensure_source("Desk", "device")
    started = NOW - timedelta(hours=1)
    first = store.add_segment(source, None, started, started + timedelta(seconds=4), "zh", "欢迎来落客开会")
    chat = FakeChat({"skip": True, "transcript_corrections": [
        {"line": 1, "before": "落客", "after": "洛刻", "confidence": 0.97, "reason": "项目名近音"},
    ]})
    summarizer = Summarizer(store, chat, TZ)
    owner = ContextOrganizer(svc, None).principal
    assert summarizer.run_summary(NOW) == 0
    assert store.transcript_readings([first]) == {first: "欢迎来洛刻开会"}
    assert store._query("SELECT text FROM segments WHERE id = ?", (first,))[0][0] == "欢迎来落客开会"
    assert review_queue(svc, owner)["transcripts"] == []
    second_at = started + timedelta(minutes=35)
    second = store.add_segment(source, None, second_at, second_at + timedelta(seconds=2), "zh", "明天去落客开会")
    assert summarizer.run_summary(NOW) == 0
    assert "相关的人工转写校对记录" in chat.calls[-1][1]["content"]
    assert store.transcript_readings([second]) == {second: "明天去洛刻开会"}
    assert all(item["status"] == "automatic" for item in review_queue(svc, owner, history=True)["transcripts"])


def test_project_suggestion_crosses_sources_and_undo_restores_associations(svc):
    svc.report(A, text="项目星图，交付月球地形可视化。")
    chat = FakeChat({"items": [{"type": "goal", "statement": "星图交付月球地形可视化",
                                "entities": [{"name": "星图", "kind": "project"}]}]})
    organizer = ContextOrganizer(svc, chat)
    owner = organizer.principal
    assert organizer.run_once()["organized"] == 1
    assert svc.list_entities(owner, kind="project", formal=True)["entities"] == []
    project_id = svc.list_entities(owner, kind="project")["entities"][0]["id"]
    source = svc.store.ensure_source("Mic", "device")
    started = NOW - timedelta(hours=1)
    svc.store.add_segment(source, None, started, started + timedelta(seconds=4), "zh", "月面导航项目目标也是月球地形可视化")
    Summarizer(svc.store, FakeChat({"summary": "月面导航项目讨论了月球地形可视化目标"}), TZ).run_summary(NOW)
    organizer.chat = FakeChat({"items": [{
        "type": "progress", "statement": "月面导航项目讨论了地形数据",
        "snippet": "月面导航项目目标也是月球地形可视化",
        "entities": [{"name": "月面导航", "kind": "project", "related_project_id": project_id,
                      "merge_reason": "两边描述的是同一份月面可视化交付"}],
    }]})
    assert organizer.run_once()["organized"] == 1
    projects = review_queue(svc, owner)["projects"]
    assert len(projects) == 1
    suggestion = projects[0]
    assert suggestion["keep_evidence"][0]["source_type"] == "agent"
    assert suggestion["drop_evidence"][0]["source_type"] == "voice"
    drop, fact_id = suggestion["drop_id"], suggestion["drop_evidence"][0]["id"]
    decide_project(svc, owner, suggestion["id"], "merge")
    assert svc.repo.fact_entity_ids(fact_id) == [project_id]
    assert {e["name"] for e in svc.list_entities(owner, kind="project")["entities"]} == {"星图"}
    decide_project(svc, owner, suggestion["id"], "undo")
    assert svc.repo.fact_entity_ids(fact_id) == [drop]
    assert {e["name"] for e in svc.list_entities(owner, kind="project")["entities"]} == {"星图", "月面导航"}


def test_reject_selected_checks_snapshot(svc):
    store = svc.store
    source = store.ensure_source("Desk", "device")
    started = NOW - timedelta(hours=1)
    store.add_segment(source, None, started, started + timedelta(seconds=4), "zh", "欢迎来落客开会")
    Summarizer(store, FakeChat({"skip": True, "transcript_corrections": [
        {"line": 1, "before": "落客", "after": "洛刻", "confidence": 0.9, "reason": "专名近音"},
    ]}), TZ).run_summary(NOW)

    svc.report(A, text="下周可能还要再看一次合同。")
    organizer = ContextOrganizer(svc, FakeChat({"items": [
        {"type": "todo", "statement": "下周再看一次合同", "snippet": "下周可能还要再看一次合同",
         "confidence": 0.5, "evidence_kind": "inferred"},
    ]}))
    owner = organizer.principal
    assert organizer.run_once()["organized"] == 1

    before = review_queue(svc, owner)
    assert len(before["transcripts"]) == 0
    assert len(before["facts"]) >= 1

    # For reject_selected snapshot checking, insert a proposed sensitive event with conflict_of=None.
    with svc.store._tx() as c:
        stale_id = svc.repo.insert_fact(
            c, type="event", statement="旧事件",
            origin="organizer_inferred", state="proposed", sensitivity="sensitive",
            event_at=NOW, due_at=None, entity_ids=[], material_id=None,
            topic_key="", received_at=NOW, supersedes=None, conflict_of=None,
            owner_token="", source_client="", organized=True,
            snippet="旧事件", actor="locket-organizer", now=NOW,
        )
    before = review_queue(svc, owner)
    batchable = [item for item in before["facts"] if item.get("version")]
    assert any(item["id"] == stale_id for item in batchable)
    items = [{"kind": "fact", "id": item["id"], "version": item["version"]} for item in batchable]
    assert reject_selected(svc, owner, [{**items[0], "version": "stale"}])["skipped"] == 1
    result = reject_selected(svc, owner, items)
    assert reject_selected(svc, owner, items)["total"] == 0
    assert result["skipped"] == 0
    assert result["total"] == len(batchable)

    after = review_queue(svc, owner)
    assert after["transcripts"] == []
    assert after["projects"] == []
    assert all(not item.get("version") for item in after["facts"])

    hist = review_queue(svc, owner, history=True)
    assert any(item["status"] == "automatic" for item in hist["transcripts"])
    assert any(item["state"] == "retracted" for item in hist["facts"])


def test_minor_corrections_never_need_confirmation(svc):
    store = svc.store
    source = store.ensure_source("Desk", "device")
    started = NOW - timedelta(hours=1)
    ids = [store.add_segment(source, None, started + timedelta(seconds=5*i),
                             started + timedelta(seconds=5*i+4), "zh", text)
           for i, text in enumerate(["我在在开会", "今天真地好", "明天不去", "总价50元", "有个语病"])]
    corrections = [{"line": i+1, "before": old, "after": new, "confidence": confidence, "kind": "minor"}
                   for i, (old, new, confidence) in enumerate([
                       ("在在", "在", .98), ("真地", "真的", .98), ("不去", "去", .99),
                       ("50元", "500元", .99), ("语病", "错误", .70)])]
    Summarizer(store, FakeChat({"skip": True, "transcript_corrections": corrections}), TZ).run_summary(NOW)
    assert store.transcript_readings(ids) == {
        ids[0]: "我在开会", ids[1]: "今天真的好", ids[2]: "明天去", ids[3]: "总价500元", ids[4]: "有个错误"
    }
    owner = ContextOrganizer(svc, None).principal
    assert review_queue(svc, owner)["transcripts"] == []
    assert store._query("SELECT text FROM segments WHERE id = ?", (ids[0],))[0][0] == "我在在开会"


def test_batch_skips_hidden_items_and_preserves_new_suggestions(svc):
    import pytest
    from locket_server.service import InvalidInput

    owner = ContextOrganizer(svc, None).principal
    store = svc.store
    source = store.ensure_source("Desk", "device")
    started = NOW - timedelta(hours=1)
    for i in range(3):
        sid = store.add_segment(source, None, started, started + timedelta(seconds=2), "zh", f"落客{i}")
        with store._tx() as c:
            c.execute("INSERT INTO ctx_transcript_reviews(segment_id, original, before, proposed, status, actor, at)"
                      " VALUES (?, '落客', '落客', '洛刻', 'pending', 'locket-organizer', ?)", (sid, NOW.isoformat()))
        if i == 1:
            selected = review_queue(svc, owner)["transcripts"]
            store.journal_hidden_items("owner", f"s:{sid}", hidden=True)
    items = [{"kind": "transcript", "id": r["id"], "version": r["version"]} for r in selected]
    with pytest.raises(InvalidInput):
        reject_selected(svc, owner, [*items, {}])
    assert len(review_queue(svc, owner)["transcripts"]) == 3
    assert reject_selected(svc, owner, items) == {"total": 1, "skipped": 1}
    assert len(review_queue(svc, owner)["transcripts"]) == 2


def test_existing_minor_review_archived_without_changing_text(svc):
    from locket_server.store import Store, SCHEMA_VERSION

    store = svc.store
    source = store.ensure_source("Desk", "device")
    sid = store.add_segment(source, None, NOW, NOW + timedelta(seconds=3), "zh", "今天真地好")
    with store._tx() as c:
        c.execute("INSERT INTO ctx_transcript_reviews(segment_id, original, before, proposed, old_word, new_word,"
                  " reason, status, actor, at) VALUES (?, '今天真地好', '今天真地好', '今天真的好', '地', '的',"
                  " '普通错别字', 'pending', 'locket-organizer', ?)", (sid, NOW.isoformat()))
        c.execute("DROP TABLE ctx_material_retries")
        c.execute("PRAGMA user_version = 31")
    store.close()
    upgraded = Store(store.db_path, store.audio_dir)
    try:
        assert upgraded.transcript_readings([sid]) == {}
        assert upgraded._query("SELECT status FROM ctx_transcript_reviews")[0][0] == "rejected"
        assert upgraded._query("SELECT * FROM ctx_material_retries") == []
        assert list((store.db_path.parent / "backups").glob(f"before-v{SCHEMA_VERSION}-*.sqlite3"))
    finally:
        upgraded.close()


def test_minor_miscategorization_cannot_rewrite_meaning_or_clutter_inbox():
    from locket_server.context.review import _correction_action

    def action(old, new, confidence=.99):
        return _correction_action(old, new, "错别字", "minor", confidence, False)

    assert action("再见面", "在见面", .6) == "skip"
    assert action("确认", "拒绝") == "automatic"
    assert action("明天", "今天") == "automatic"
    assert action("未付款", "已付款") == "automatic"
    assert action("1,000", "1000") == "skip"
    assert action("teh", "the") == "automatic"
    assert action("我我觉得", "我觉得") == "automatic"
    assert action("你好啊", "你好啊。") == "automatic"
    assert action("在次", "再次") == "automatic"


def test_corrected_recording_owns_tasks_and_rebuilds_in_place(svc):
    from locket_server.context.organizer import sync_voice_memories

    store = svc.store
    source = store.ensure_source("desk", "device")
    start = NOW - timedelta(minutes=30)
    sid = store.add_segment(source, None, start, start + timedelta(seconds=4), "zh", "我来部署侧试环境", "me")
    chat = FakeChat({"summary": "部署环境", "my_todos": ["部署环境", "我需要部署环境。"]})
    runner = Summarizer(store, chat, TZ)
    assert runner.run_summary(NOW) == 1
    memory = store.memories()[0]
    assert "my_todos" not in memory.details
    assert sync_voice_memories(svc) == 0  # Already queued by save_summary.
    organizer = ContextOrganizer(svc, FakeChat({"items": [
        {"type": "todo", "statement": "负责部署", "snippet": "我来部署", "confidence": 0.99, "evidence_kind": "direct"},
    ]}))
    assert organizer.run_once()["organized"] == 1
    assert not svc.repo.q("SELECT id FROM ctx_facts WHERE type='todo'")
    decide_transcript(svc, organizer.principal, review_id=None, segment_id=sid, action="edit",
                      reading="我来部署测试环境", expected="我来部署侧试环境")
    assert store.summary_refresh_count() == 1
    store.set_segment_speaker([f"s:{sid}"], "小周")
    chat.payload = {"summary": "小周负责部署", "my_todos": ["部署环境"], "their_commitments": ["小周负责部署"]}
    assert runner.run_summary(NOW) == 1
    assert "已确认说话人）我来部署测试环境" in chat.calls[-1][1]["content"]
    updated, = store.memories()
    assert updated.id == memory.id and "my_todos" not in updated.details
    assert updated.details["their_commitments"] == ["小周负责部署"]


def test_linked_spelling_edits_preserve_original_and_manual_summary(svc):
    from locket_server.service import MemoryService
    from locket_server.store import Principal

    store = svc.store
    start = NOW - timedelta(minutes=30)
    raw = "我来部署侧试环境"
    sid = store.add_segment(store.ensure_source("desk", "device"), None, start, start + timedelta(seconds=4), "zh", raw)
    runner = Summarizer(store, FakeChat({"summary": "部署侧试环境"}), TZ)
    assert runner.run_summary(NOW) == 1
    memory, = store.memories()
    owner = Principal("owner", frozenset({"owner", "read", "write"}))
    service = MemoryService(store, TZ)
    service.update_memory(owner, memory.id, text="部署测试环境", user_edit=True)
    assert store.transcript_readings([sid])[sid] == "我来部署测试环境"
    assert store.get_items([f"s:{sid}"])[0].text == raw
    assert store.summary_refresh_count() == 0
    service.update_memory(owner, memory.id, text="备注：部署测试环境", user_edit=True)
    decide_transcript(svc, owner, review_id=None, segment_id=sid, action="edit",
                      expected=store.transcript_readings([sid])[sid], reading="我来部署测试环镜")
    assert store.get_items([memory.id])[0].text == "部署测试环镜"
    assert store.memory_history(memory.id)[0]["reason"] == "转写校对"


def test_linked_edits_skip_ambiguous_and_fact_changes():
    from locket_server.context.review import _linked_change

    assert _linked_change("部署侧试", "部署测试", ["部署侧试", "部署侧试"]) is None
    assert _linked_change("周五交付", "周六交付", ["周五交付"]) is None
    assert _linked_change("同意交付", "不同意交付", ["同意交付"]) is None


def test_review_queue_keeps_only_high_impact_items_and_auto_confirms_routine(svc):
    from locket_server.store import Principal

    reporter = Principal("agent-sens", frozenset({*A.scopes, "sensitive:write", "sensitive:read"}))
    svc.report(reporter, text="今天完成例行同步检查。下周发布v2版本。我可能要去上海出差。我银行卡密码改了。")
    chat = FakeChat({"items": [
        {"type": "progress", "statement": "完成例行同步检查", "snippet": "今天完成例行同步检查",
         "confidence": 0.78, "evidence_kind": "inferred"},
        {"type": "event", "statement": "下周发布v2版本", "snippet": "下周发布v2版本",
         "confidence": 0.80, "evidence_kind": "direct"},
        {"type": "todo", "statement": "可能去上海出差", "snippet": "我可能要去上海出差",
         "confidence": 0.55, "evidence_kind": "inferred"},
        {"type": "note", "statement": "用户修改了银行卡密码", "snippet": "我银行卡密码改了",
         "sensitivity": "sensitive", "confidence": 0.96, "evidence_kind": "direct"},
    ]})
    organizer = ContextOrganizer(svc, chat)
    owner = organizer.principal
    assert organizer.run_once()["organized"] == 1
    confirmed = {item["statement"] for item in svc.query_facts(owner, states=["confirmed"])["hits"]}
    assert confirmed == {"完成例行同步检查", "下周发布v2版本", "用户修改了银行卡密码"}
    # Sensitive fact auto-confirms with sensitive tag intact and stays hidden from non-sensitive readers.
    non_sens = {item["statement"] for item in svc.query_facts(A, states=["confirmed"])["hits"]}
    assert "用户修改了银行卡密码" not in non_sens
    queued = review_queue(svc, owner)["facts"]
    assert {item["statement"] for item in queued} == {"可能去上海出差"}


def test_people_clustering_and_delete_misidentified_person(svc):
    from locket_server.context.review import delete_person

    svc.report(A, text="我和张三讨论方案，又找张三确认进度。另外让 Cindy 工具优化调用。")
    chat = FakeChat({"items": [
        {"type": "note", "statement": "和张三讨论方案", "snippet": "我和张三讨论方案",
         "entities": [{"name": "张三", "kind": "person"}], "confidence": 0.95, "evidence_kind": "direct"},
        {"type": "note", "statement": "找张三确认进度", "snippet": "找张三确认进度",
         "entities": [{"name": "张三", "kind": "person"}], "confidence": 0.96, "evidence_kind": "direct"},
        {"type": "note", "statement": "让 Cindy 工具优化调用", "snippet": "让 Cindy 工具优化调用",
         "entities": [{"name": "Cindy", "kind": "person"}], "confidence": 0.95, "evidence_kind": "direct"},
    ]})
    organizer = ContextOrganizer(svc, chat)
    owner = organizer.principal
    assert organizer.run_once()["organized"] == 1

    directory = people_directory(svc, owner, 0)
    by_name = {person["name"]: person for person in directory["people"]}
    assert set(by_name) == {"张三", "Cindy"}
    assert by_name["张三"]["count"] == 2
    assert len(by_name["张三"]["facts"]) == 2

    cindy_id = by_name["Cindy"]["id"]
    assert delete_person(svc, owner, cindy_id) == {"entity_id": cindy_id, "kind": "other", "removed": True}
    after = people_directory(svc, owner, 0)
    assert [person["name"] for person in after["people"]] == ["张三"]
    assert svc.query_facts(owner, text="Cindy")["hits"][0]["entities"][0]["kind"] == "other"

    # Future reports mentioning Cindy as kind=person reuse the non-person entity instead of re-creating a person.
    svc.report(A, text="再次检查 Cindy 调用次数。")
    organizer.chat = FakeChat({"items": [
        {"type": "note", "statement": "再次检查 Cindy 调用次数", "snippet": "再次检查 Cindy 调用次数",
         "entities": [{"name": "Cindy", "kind": "person"}], "confidence": 0.95, "evidence_kind": "direct"},
    ]})
    assert organizer.run_once()["organized"] == 1
    assert [person["name"] for person in people_directory(svc, owner, 0)["people"]] == ["张三"]

    # Frontend edit/merge controls: rename person, add alias, and merge duplicate person entities.
    svc.report(A, text="三哥发来新文档。")
    organizer.chat = FakeChat({"items": [
        {"type": "note", "statement": "三哥发来新文档", "snippet": "三哥发来新文档",
         "entities": [{"name": "三哥", "kind": "person"}], "confidence": 0.95, "evidence_kind": "direct"},
    ]})
    assert organizer.run_once()["organized"] == 1
    people = {p["name"]: p for p in people_directory(svc, owner, 0)["people"]}
    assert set(people) == {"张三", "三哥"}

    zhang_id, sange_id = people["张三"]["id"], people["三哥"]["id"]
    svc.update_entity(owner, zhang_id, name="张三丰")
    assert svc.repo.entity(zhang_id)["confirmed"] == 1
    svc.confirm_alias(owner, zhang_id, "张工")
    svc.merge_entities(owner, zhang_id, sange_id)

    merged_people = people_directory(svc, owner, 0)["people"]
    assert [(p["id"], p["name"], p["count"]) for p in merged_people] == [(zhang_id, "张三丰", 3)]
    assert set(merged_people[0]["aliases"]) == {"张三", "张工", "三哥"}


def test_sequential_progress_no_false_conflict_and_auto_supersede(svc):
    organizer = ContextOrganizer(svc, FakeChat({"items": []}))
    owner = organizer.principal
    svc.report(A, text="Alpha 完成数据库索引重构并上线。")
    organizer.chat = FakeChat({"items": [{
        "type": "progress", "statement": "Alpha 完成数据库索引重构并上线", "snippet": "Alpha 完成数据库索引重构并上线",
        "topic_key": "alpha/progress", "entities": [{"name": "Alpha", "kind": "project"}],
        "confidence": 0.9, "evidence_kind": "direct",
    }]})
    assert organizer.run_once()["organized"] == 1

    svc.report(A, text="Alpha 修复了桥缓存命中率偏低问题。")
    organizer.chat = FakeChat({"items": [{
        "type": "progress", "statement": "Alpha 修复了桥缓存命中率偏低问题", "snippet": "Alpha 修复了桥缓存命中率偏低问题",
        "topic_key": "alpha/progress", "entities": [{"name": "Alpha", "kind": "project"}],
        "confidence": 0.9, "evidence_kind": "direct",
    }]})
    assert organizer.run_once()["organized"] == 1
    assert review_queue(svc, owner)["facts"] == []
    confirmed = [h["statement"] for h in svc.query_facts(owner, states=["confirmed"])["hits"]]
    assert "Alpha 完成数据库索引重构并上线" in confirmed and "Alpha 修复了桥缓存命中率偏低问题" in confirmed

    # Stateful decision: newer automatic update supersedes older automatic record without conflict;
    # human-confirmed record still triggers conflict review with review_reason + conflict_target.
    svc.report(A, text="先采用方案 A。", occurred_at=(NOW - timedelta(hours=2)).isoformat())
    organizer.chat = FakeChat({"items": [{
        "type": "decision", "statement": "采用方案 A", "snippet": "先采用方案 A",
        "topic_key": "plan-choice", "confidence": 0.92, "evidence_kind": "direct",
    }]})
    assert organizer.run_once()["organized"] == 1

    svc.report(A, text="改为采用方案 B。", occurred_at=(NOW - timedelta(hours=1)).isoformat())
    organizer.chat = FakeChat({"items": [{
        "type": "decision", "statement": "改为采用方案 B", "snippet": "改为采用方案 B",
        "topic_key": "plan-choice", "confidence": 0.92, "evidence_kind": "direct",
    }]})
    assert organizer.run_once()["organized"] == 1
    assert review_queue(svc, owner)["facts"] == []
    plan_b = svc.query_facts(owner, states=["confirmed"], text="方案 B")["hits"][0]
    from locket_server.store import Principal
    human = Principal("owner", frozenset({"owner"}))
    svc.update_fact(human, plan_b["id"], statement="本人确认采用方案 B", reason="人工拍板")

    svc.report(A, text="模型推测改为方案 C。", occurred_at=NOW.isoformat())
    organizer.chat = FakeChat({"items": [{
        "type": "decision", "statement": "改为采用方案 C", "snippet": "模型推测改为方案 C",
        "topic_key": "plan-choice", "confidence": 0.9, "evidence_kind": "direct",
    }]})
    assert organizer.run_once()["organized"] == 1
    queued = review_queue(svc, owner)["facts"]
    assert len(queued) == 1
    assert queued[0]["review_kind"] == "conflict"
    assert queued[0]["review_reason"]
    assert queued[0]["conflict_target"]["statement"] == "本人确认采用方案 B"


def test_keepalive_probe_skipped_and_auto_decide_triage(svc):
    from locket_server.context.review import auto_decide_reviews
    from locket_server.store import Principal

    # Routine keepalive scheduled turn is skipped directly on report.
    turn_ok = dict(
        source="structured", trigger="scheduled", user="每5小时桥Hydrogen保活探测",
        reply="本轮向 gemini-4-hydrogen-medium 发送「你好」成功，返回 PING-OK、状态码 200，保活通过。",
    )
    res_ok = svc.report(A, turn=turn_ok, report_kind="conversation", session_id="hb", session_title="保活")
    assert res_ok["organize"] == "done"

    turn_err = dict(
        source="structured", trigger="scheduled", user="每5小时桥Hydrogen保活探测",
        reply="本轮向 gemini-4-hydrogen-medium 发送「你好」报错，没有收到回复。",
    )
    res_err = svc.report(A, turn=turn_err, report_kind="conversation", session_id="hb", session_title="保活")
    assert res_err["organize"] == "pending"

    # Build review queue: one noise todo, one valid todo, one low-confidence sensitive note (also triaged by LLM).
    reporter = Principal("agent-sens", frozenset({*A.scopes, "sensitive:write", "sensitive:read"}))
    svc.report(reporter, text="可能要整理文档。定时心跳通过无需处理。我银行卡号改了。")
    org = ContextOrganizer(svc, FakeChat({"items": [
        {"type": "todo", "statement": "定时心跳通过无需处理", "snippet": "定时心跳通过无需处理",
         "confidence": 0.5, "evidence_kind": "inferred"},
        {"type": "todo", "statement": "可能要整理文档", "snippet": "可能要整理文档",
         "confidence": 0.5, "evidence_kind": "inferred"},
        {"type": "note", "statement": "银行卡号已更新", "snippet": "我银行卡号改了",
         "sensitivity": "sensitive", "confidence": 0.5, "evidence_kind": "inferred"},
    ]}))
    owner = org.principal
    assert org.run_once()["organized"] >= 1
    pending = {f["statement"]: f["id"] for f in review_queue(svc, owner)["facts"]}
    noise_id = pending["定时心跳通过无需处理"]
    todo_id = pending["可能要整理文档"]
    sens_id = pending["银行卡号已更新"]

    triage_chat = FakeChat({"decisions": [
        {"fact_id": noise_id, "action": "reject", "supersede_conflict": False, "reason": "例行心跳噪声"},
        {"fact_id": todo_id, "action": "confirm", "supersede_conflict": False, "reason": "明确待办"},
        {"fact_id": sens_id, "action": "confirm", "supersede_conflict": False, "reason": "原文依据明确"},
    ]})
    out = auto_decide_reviews(svc, owner, triage_chat, limit=30)
    assert out["confirmed"] == 2 and out["rejected"] == 1
    remaining_ids = {f["id"] for f in review_queue(svc, owner)["facts"]}
    assert {sens_id, noise_id, todo_id}.isdisjoint(remaining_ids)
    sens_row = svc.repo.fact(sens_id)
    assert sens_row["state"] == "confirmed" and sens_row["sensitivity"] == "sensitive"


def test_journal_project_overview_todo_sync_and_scheduled_grouping(svc):
    from locket_server import journal_browse, journal_projects
    from locket_server.service import MemoryService

    ms = MemoryService(svc.store, TZ)
    ms.context = svc
    owner = Principal("owner", frozenset({"owner"}))

    # Project overview & preview prefer occurred_at and skip routine keepalive noise over newer received_at.
    with svc.store._tx() as c:
        pid = svc.repo.create_entity(c, kind="project", name="Gateway", now=NOW)
        m1, _ = svc.repo.insert_material(
            c, source_type="agent", source_client="deepseek-harness", token_name="deepseek-harness",
            occurred_at=NOW - timedelta(days=2), received_at=NOW, sensitivity="normal",
            body="完成 magpie 适配验证", organize_pending=False,
        )
        m2, _ = svc.repo.insert_material(
            c, source_type="agent", source_client="deepseek-harness", token_name="deepseek-harness",
            occurred_at=NOW - timedelta(days=1), received_at=NOW, sensitivity="normal",
            body="已创建每5小时桥 Hydrogen 保活探测自动任务（DSH schedule）。", organize_pending=False,
        )
        common = dict(
            topic_key="", due_at=None, received_at=NOW, state="confirmed", origin="user_stated",
            sensitivity="normal", supersedes=None, conflict_of=None, owner_token="owner",
            source_client="deepseek-harness", organized=True, now=NOW, actor="owner",
        )
        svc.repo.insert_fact(c, type="progress", statement="完成 magpie 适配验证",
                             event_at=NOW - timedelta(days=2), entity_ids=[pid], material_id=m1, **common)
        svc.repo.insert_fact(c, type="progress", statement="已创建每5小时桥 Hydrogen 保活探测自动任务（DSH schedule）。",
                             event_at=NOW - timedelta(days=1), entity_ids=[pid], material_id=m2, **common)
        todo_id = svc.repo.insert_fact(c, type="todo", statement="检查证书续期",
                                       event_at=NOW, entity_ids=[], material_id=None, **common)
        svc.repo.transition(c, todo_id, "done", actor="owner", now=NOW, can_confirm=True)
    detail = journal_projects.detail(ms, owner, f"entity:{pid}", 10, 0)
    assert detail["overview"]["total_items"] == 2
    assert "magpie" in detail["clients"][0]["summary"]

    # Timeline ?kind=todo hides done items unless include_done=True.
    open_tl = journal_browse.timeline(
        ms, owner, 20, 0, date="", query="", kind="todo", topic="", person="", source="", recordings=False,
    )
    assert not any(it["id"] == f"f:{todo_id}" for it in open_tl["items"])
    all_tl = journal_browse.timeline(
        ms, owner, 20, 0, date="", query="", kind="todo", topic="", person="", source="", recordings=False,
        include_done=True,
    )
    matched = [it for it in all_tl["items"] if it["id"] == f"f:{todo_id}"]
    assert len(matched) == 1 and matched[0]["fact_state"] == "done"

    # Scheduled runs with different session_ids but the same title aggregate under kind=scheduled and split out of dialogues.
    for i in range(2):
        svc.report(
            A,
            turn={"source": "structured", "trigger": "scheduled", "user": "定时同步", "reply": f"PING-OK status_code_expected_200; prompt_tokens={i}"},
            report_kind="conversation",
            session_id=f"sync-{i}",
            session_title="Locket 定时同步补报",
            occurred_at=(NOW - timedelta(hours=i + 1)).isoformat(),
        )
    svc.report(
        A,
        turn={"source": "original", "user": "帮我看看布局", "reply": "好的"},
        report_kind="conversation",
        session_id="chat-1",
        session_title="讨论网页布局",
        occurred_at=NOW.isoformat(),
    )
    sched = journal_browse.agent_index(ms, owner, 20, 0, agent="", kind="scheduled", topic=None)
    assert len(sched["items"]) == 1 and sched["items"][0]["run_count"] == 2
    assert sched["items"][0]["state"] == "done" and bool(sched["items"][0]["summary"])
    assert all(c["title"] != "Locket 定时同步补报" for c in journal_browse.dialogue_candidates(ms.store, A.name))
    dlgs = journal_browse.agent_index(ms, owner, 20, 0, agent="", kind="dialogue", topic=None, exclude_projects=True)
    assert all(it["title"] != "Locket 定时同步补报" for it in dlgs["items"])
    tl_dlg = journal_browse.timeline(
        ms, owner, 20, 0, date="", query="", kind="dialogue", topic="", person="", source="", recordings=False,
    )
    assert all(it["kind"] == "dialogue" for it in tl_dlg["items"])
    tl_sched = journal_browse.timeline(
        ms, owner, 20, 0, date="", query="", kind="scheduled", topic="", person="", source="", recordings=False,
    )
    assert tl_sched["items"] and all(it["kind"] == "scheduled" for it in tl_sched["items"])
    assert all(bool(it["body"]) for it in tl_sched["items"])


def test_auto_person_note_respects_user_origin_and_voice_scene_badges(svc):
    import json

    organizer = ContextOrganizer(svc, FakeChat({"items": [
        {"type": "note", "statement": "林工是供应商技术负责人", "snippet": "林工是供应商技术负责人",
         "entities": [{"name": "林工", "kind": "person", "attrs": {"note": "供应商技术负责人"}}],
         "confidence": 0.9, "evidence_kind": "direct"},
    ]}))
    owner = organizer.principal
    svc.report(A, text="林工是供应商技术负责人。")
    assert organizer.run_once()["organized"] == 1
    lin_id = svc.list_entities(owner, kind="person")["entities"][0]["id"]
    attrs = json.loads(svc.repo.entity(lin_id)["attrs"])
    assert attrs["note"] == "供应商技术负责人" and attrs["note_origin"] == "auto"

    # User note takes precedence and sets note_origin="user" + confirmed=1
    svc.update_entity(owner, lin_id, attrs={"note": "老王推荐的供应商技术总监"})
    ent = svc.repo.entity(lin_id)
    assert ent["confirmed"] == 1
    assert json.loads(ent["attrs"])["note_origin"] == "user"

    # Subsequent auto inference must NOT overwrite user note
    organizer.chat = FakeChat({"items": [
        {"type": "note", "statement": "林工是外包测试", "snippet": "林工是外包测试",
         "entities": [{"name": "林工", "kind": "person", "attrs": {"note": "外包测试"}}],
         "confidence": 0.92, "evidence_kind": "direct"},
    ]})
    svc.report(A, text="林工是外包测试。")
    assert organizer.run_once()["organized"] == 1
    assert json.loads(svc.repo.entity(lin_id)["attrs"])["note"] == "老王推荐的供应商技术总监"

    # Voice fact without Agent project gets is_voice=True, has_agent_project=False, scene="工作交流"
    store = svc.store
    dev_src = store.ensure_source("macos", "device")
    sys_src = store.ensure_source("locket", "system")
    t0 = NOW - timedelta(minutes=20)
    with store._tx() as c:
        seg_id = int(c.execute(
            "INSERT INTO segments(source_id, started_at, ended_at, text, speaker)"
            " VALUES (?, ?, ?, '讨论合同签约时间', 'me')",
            (dev_src, t0.isoformat(), (t0 + timedelta(seconds=5)).isoformat()),
        ).lastrowid)
        mem_id = int(c.execute(
            "INSERT INTO memories(source_id, created_at, covers_from, kind, title, text, details)"
            " VALUES (?, ?, ?, 'conversation', '合同沟通', '讨论合同签约时间', ?)",
            (sys_src, NOW.isoformat(), t0.isoformat(), json.dumps({"scene": "工作交流"}, ensure_ascii=False)),
        ).lastrowid)
        c.execute("INSERT INTO summary_state(memory_id, linked) VALUES (?, 1)", (mem_id,))
        c.execute("INSERT INTO summary_segments(memory_id, segment_id) VALUES (?, ?)", (mem_id, seg_id))
        vmat_id = int(c.execute(
            "INSERT INTO ctx_materials(source_type, source_client, token_name, occurred_at, received_at,"
            " sensitivity, body, organize_state, content_hash)"
            " VALUES ('voice', 'macos', 'voice', ?, ?, 'normal', '讨论合同签约时间', 'done', 'voice-scene-h1')",
            (t0.isoformat(), NOW.isoformat()),
        ).lastrowid)
        c.execute("INSERT INTO ctx_voice_segments(segment_id, material_id) VALUES (?, ?)", (seg_id, vmat_id))
        pure_proj = svc.repo.create_entity(c, kind="project", name="合同事宜", now=NOW, attrs={}, confirmed=False)
        agent_proj = svc.repo.create_entity(c, kind="project", name="LocketWeb", now=NOW, attrs={}, confirmed=False)
        common_kw = dict(
            due_at=None, topic_key="", received_at=NOW, supersedes=None, conflict_of=None,
            owner_token="", source_client="", organized=True, now=NOW,
        )
        f_voice_only = svc.repo.insert_fact(
            c, type="decision", statement="下周确认合同条款",
            origin="organizer_inferred", state="disputed", sensitivity="normal",
            event_at=t0, entity_ids=[pure_proj], material_id=vmat_id,
            snippet="讨论合同签约时间", actor="locket-organizer", **common_kw,
        )
        # Seed an Agent-reported fact on agent_proj
        amat_id = int(c.execute(
            "INSERT INTO ctx_materials(source_type, source_client, token_name, occurred_at, received_at,"
            " sensitivity, body, organize_state, content_hash)"
            " VALUES ('agent', 'codex', 'codex', ?, ?, 'normal', 'LocketWeb progress', 'done', 'agent-proj-h1')",
            (t0.isoformat(), NOW.isoformat()),
        ).lastrowid)
        svc.repo.insert_fact(
            c, type="progress", statement="LocketWeb 已构建",
            origin="agent_reported", state="confirmed", sensitivity="normal",
            event_at=t0, entity_ids=[agent_proj], material_id=amat_id,
            snippet="LocketWeb 已构建", actor="codex", **common_kw,
        )
        f_voice_agent = svc.repo.insert_fact(
            c, type="decision", statement="LocketWeb 发布前补测",
            origin="organizer_inferred", state="disputed", sensitivity="normal",
            event_at=t0, entity_ids=[agent_proj], material_id=vmat_id,
            snippet="讨论合同签约时间", actor="locket-organizer", **common_kw,
        )
    q_facts = {item["id"]: item for item in review_queue(svc, owner)["facts"]}
    assert q_facts[f_voice_only]["is_voice"] is True
    assert q_facts[f_voice_only]["has_agent_project"] is False
    assert q_facts[f_voice_only]["scene"] == "工作交流"
    assert q_facts[f_voice_agent]["is_voice"] is True
    assert q_facts[f_voice_agent]["has_agent_project"] is True


def test_review_queue_includes_pending_voiceprint_and_audio_preview(svc):
    from locket_server.admin import AdminService
    from locket_server.audio import write_wav

    store = svc.store
    owner = ContextOrganizer(svc, None).principal
    src_id = store.ensure_source("mic", "mic")
    rel = "test_inferred_vp.wav"
    wav_path = store.audio_dir / rel
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    write_wav(wav_path, b"\x00\x00" * 16000 * 4)  # 4s silent 16kHz mono PCM WAV
    with store._tx() as c:
        aid = int(c.execute(
            "INSERT INTO audio(source_id, path, started_at, duration_s, voice_source) VALUES (?, ?, ?, 4.0, 'mic')",
            (src_id, rel, NOW.isoformat()),
        ).lastrowid)
    pid = store.save_inferred_pending_voiceprint(aid, "mic", "mic", 4.0)
    assert pid is not None
    from locket_server.context.propagation import set_pending_voiceprint_meta_tx

    with store._tx() as c:
        set_pending_voiceprint_meta_tx(c, pid, {
            "origin": "inferred", "suggested_person": "张工", "evidence": "我是张工", "confidence": 0.92,
        }, NOW.isoformat())

    q = review_queue(svc, owner)
    assert len(q["voiceprints"]) == 1
    vp = q["voiceprints"][0]
    assert vp["id"] == pid and vp["suggested_person"] == "张工" and vp["audio_available"] is True
    assert vp["evidence"] == "我是张工" and vp["origin"] == "inferred"

    # Non-device pending voiceprint audio preview resolves cleanly
    from locket_server.store import Principal

    class _RT:
        pass
    adm = AdminService(store, _RT())  # type: ignore[arg-type]
    full_owner = Principal("owner", frozenset({"owner", "admin"}))
    assert adm.voice_recording_audio(full_owner, aid) == wav_path.resolve()

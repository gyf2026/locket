from datetime import timedelta

import pytest

from locket_server.llm import FakeChatClient
from locket_server.summarize import PROFILE_REVIEW_JOB
from locket_server.timeutil import utcnow
from test_admin_api import W, isolated, local, remote, rt  # noqa: F401
from test_context_organizer import A, FakeChat
from test_summarize import seg


def test_context_history_requires_explicit_choice_and_respects_scope(rt):
    web = local(rt)
    path = "/api/admin/context_rules"
    ctx = rt.service.context
    co = rt.context_organizer
    for n in range(8):
        ctx.report(A, text=f"项目进展 {n}")
    chat = FakeChat({"items": [{"type": "note", "statement": "项目已经完成"}]})
    co.chat = chat
    assert co.run_once(8)["organized"] == 8
    with rt.store._tx() as c:
        c.execute("UPDATE ctx_materials SET organized_at = NULL WHERE id = 1")
        c.execute("UPDATE ctx_materials SET organize_state = 'failed' WHERE id = 2")
        c.execute("INSERT INTO ctx_material_ignores VALUES (2, 'ignored')")
    body = {"rules": {"fact_extraction": "新的抽取规则"}}
    assert web.post(path, headers=W, json=body).status_code == 200
    assert web.post(path, headers=W, json=dict(body, reorganize_history="false")).status_code == 400
    body["reorganize_history"] = True
    assert remote(rt).post(path, headers=W, json=body).status_code in (401, 403)
    assert co.run_once()["organized"] == 0
    calls = []
    ctx.wake_organizer = lambda: calls.append(True)
    assert web.post(path, headers=W, json=body).status_code == 200
    assert calls == [True]
    co.chat = chat
    count = ctx.repo.one("SELECT count(*) FROM ctx_facts")[0]
    assert co.run_once()["organized"] == 5
    assert co.run_once()["organized"] == 1
    assert co.run_once()["organized"] == 0
    assert "新的抽取规则" in chat.calls[-1][0]["content"]
    assert ctx.repo.one("SELECT count(*) FROM ctx_facts")[0] == count


@pytest.mark.parametrize("endpoint,body", [
    ("memory_rules", {"rules": {"summary": "保留结论"}}),
    ("summarize_rules", {"focus": "保留结论"}),
])
def test_summary_history_refreshes_in_place_and_keeps_edits(rt, endpoint, body):
    web = local(rt)
    now = utcnow()
    for n in range(2):
        seg(rt.store, f"原文 {n}", now - timedelta(hours=3-n))
    s = rt.summarizer
    s.chat = FakeChatClient(["旧摘要", "保留手动编辑"])
    assert s.run_summary(now) == 2
    with rt.store._tx() as c:
        c.execute("UPDATE memories SET edited_at = created_at WHERE text = '保留手动编辑'")
    path = "/api/admin/" + endpoint
    assert web.post(path, headers=W, json=dict(body, reorganize_history=False)).status_code == 200
    assert rt.store.summary_refresh_count() == 0
    assert web.post(path, headers=W, json=dict(body, reorganize_history=True)).status_code == 200
    assert rt.store.summary_refresh_count() == 1
    s.chat = FakeChatClient(["新摘要"])
    assert s.run_summary(now) == 1
    assert rt.store.summary_refresh_count() == 0
    assert {m.text for m in rt.store.memories(kinds=["summary"])} == {"新摘要", "保留手动编辑"}


def test_profile_choice_schedules_review(rt):
    rt.store.set_job(PROFILE_REVIEW_JOB, utcnow(), "split-v1")
    assert local(rt).post("/api/admin/memory_rules", headers=W, json={
        "rules": {"profile": "保留用户偏好"}, "reorganize_history": True,
    }).status_code == 200
    assert rt.summarizer._review_start(PROFILE_REVIEW_JOB, utcnow()) is not None


def test_project_refresh_uses_new_guidance_and_preserves_previous_result_on_failure(rt):
    from locket_server.context.session_summaries import organize_project_summaries

    ctx = rt.service.context
    ctx.report(A, items=[{"type": "progress", "statement": "已经发布",
                          "entities": [{"kind": "project", "name": "发布"}]}])
    co = rt.context_organizer
    co.chat = FakeChat({"items": []})
    assert co.run_once()["organized"] == 1
    organize_project_summaries(rt.store, FakeChat({"topic": "发布", "summary": "旧摘要"}), utcnow())
    co.queue_rule_history(projects=True)
    assert co.run_once()["organized"] == 1
    organize_project_summaries(rt.store, FakeChat({}), utcnow())
    query = "SELECT summary FROM ctx_agent_project_summaries"
    assert ctx.repo.one(query)[0] == "旧摘要"
    chat = FakeChat({"topic": "发布", "summary": "新摘要"})
    organize_project_summaries(rt.store, chat, utcnow() + timedelta(hours=1), "新的项目指引")
    assert "新的项目指引" in chat.calls[0][0]["content"]
    assert ctx.repo.one(query)[0] == "新摘要"


@pytest.mark.parametrize("endpoint,fetch", [
    ("memory_rules", "fetch_repository_rules"),
    ("context_rules", "fetch_context_repository_rules"),
])
def test_reset_one_section_preserves_other_defaults_and_overrides(rt, monkeypatch, endpoint, fetch):
    web = local(rt)
    path = "/api/admin/" + endpoint
    original = web.get(path).json()["rules"]
    first, second, third = list(original)[:3]
    latest = {key: "仓库 " + key for key in original}
    monkeypatch.setattr("locket_server.admin." + fetch, lambda: latest)
    web.post(path, headers=W, json={"rules": {first: "甲", second: "乙"}}).raise_for_status()
    for section in ["", None, "missing"]:
        assert web.post(path + "/reset", headers=W, json={"section": section}).status_code == 400
    partial = web.post(path + "/reset", headers=W, json={"section": first}).json()
    assert partial["custom"] == [second]
    assert partial["rules"] == original | {first: latest[first], second: "乙"}
    full = web.post(path + "/reset", headers=W, json={}).json()
    assert full["custom"] == []
    assert full["rules"] == latest
    latest[first] = "再次更新"
    latest[third] = "不应更新"
    partial = web.post(path + "/reset", headers=W, json={"section": first}).json()
    assert partial["rules"] == full["rules"] | {first: "再次更新"}


def test_reorganize_all_queues_both_workers(rt):
    web = local(rt)
    path = "/api/admin/organize/history"
    assert remote(rt).post(path, headers=W, json={}).status_code in (401, 403)
    assert web.post(path, headers=W, json={}).status_code == 400
    rt.service.context.report(A, text="新增材料")
    co = rt.context_organizer
    co.chat = FakeChat({"items": []})
    assert co.run_once()["organized"] == 1
    rt.summarizer.chat = FakeChatClient([])
    wakes = []
    rt.summarizer.wake_history = lambda: wakes.append("summary")
    rt.service.context.wake_organizer = lambda: wakes.append("context")
    with co.lock:
        assert web.post(path, headers=W, json={}).status_code == 400
    assert rt.store.pending_context_material_count() == 0
    assert web.post(path, headers=W, json={}).json()["queued"]
    assert wakes == ["summary", "context"]
    assert rt.store.pending_context_material_count() == 1
    assert rt.store.get_job(PROFILE_REVIEW_JOB)
    seg(rt.store, "刚收到的转写", utcnow() - timedelta(seconds=10))
    rt.summarizer.chat = FakeChatClient(["新摘要"])
    assert rt.summarizer.tick(utcnow(), run_reviews=False)["summaries"] == 1
    assert not rt.summarizer.flush_next_tick


def test_progress_counts_beyond_single_summary_batch(rt, monkeypatch):
    monkeypatch.setattr("locket_server.summarize.SUMMARY_SEGMENT_LIMIT", 1)
    for i in range(3):
        seg(rt.store, str(i), utcnow())
    assert local(rt).get("/api/admin/organize").json()["pending"] == 3


def test_default_rules_preserve_corrections_and_evidence_boundaries(rt):
    from locket_server.summarize import PROFILE_PROMPT

    prompt = rt.summarizer._guided(PROFILE_PROMPT, "profile")
    assert "只更新冲突部分" in prompt and "实际表达时间" in prompt
    assert "遇到冲突保留已确认的表述" not in prompt
    assert "例行保活" in rt.summarizer.rules["recent_focus"]
    extraction = rt.context_organizer._system_prompt()
    assert "不同材料" in extraction and "历史单次操作不延续授权" in extraction
    assert "重试和例行探测没有新结果时不新增进展" in extraction


def test_rebuild_preserve_user_clears_auto_creates_backup_and_merges_with_llm(rt):
    web = local(rt)
    ctx = rt.service.context
    co = rt.context_organizer
    now = utcnow()
    # 1) 准备两条材料：一条提取多条事实，其中一条将由用户手动编辑并确认；另一条带误识别实体与待确认项。
    m1 = ctx.report(A, text="我和周敏开会讨论 Q3 发布，还要完成接口压测")["material_id"]
    m2 = ctx.report(A, text="让 Cindy 帮我检查日志，临时猜测可能延期")["material_id"]
    co.chat = FakeChat({
        "items": [
            {"type": "progress", "statement": "讨论 Q3 发布", "snippet": "讨论 Q3 发布",
             "confidence": 0.95, "evidence_kind": "direct"},
            {"type": "todo", "statement": "完成接口压测", "snippet": "完成接口压测",
             "confidence": 0.6, "evidence_kind": "inferred"},
        ],
    })
    assert co.run_once(1)["organized"] == 1
    co.chat = FakeChat({
        "items": [
            {"type": "note", "statement": "Cindy 协助查日志", "snippet": "Cindy",
             "confidence": 0.6, "evidence_kind": "inferred",
             "entities": [{"name": "Cindy", "kind": "person"}]},
            {"type": "note", "statement": "可能延期", "snippet": "可能延期",
             "confidence": 0.5, "evidence_kind": "inferred"},
        ],
    })
    assert co.run_once(1)["organized"] == 1

    # 用户手动修改第一条事实，删除误识别人物 Cindy（打上 not_person），并创建一条独立用户事实。
    from locket_server.admin import OWNER
    edited_fact = ctx.repo.one("SELECT id FROM ctx_facts WHERE statement = '讨论 Q3 发布'")["id"]
    ctx.update_fact(OWNER, edited_fact, statement="我已和周敏敲定 Q3 下周五发布", state="confirmed", reason="本人核定")
    cindy = ctx.repo.one("SELECT id FROM ctx_entities WHERE canonical_name = 'Cindy' AND kind = 'person'")["id"]
    from locket_server.context.review import delete_person
    delete_person(ctx, OWNER, cindy)
    manual_fact = ctx.create_manual_fact(OWNER, {"type": "note", "statement": "本人独立手记事实"})["fact_id"]

    # 2) 准备两条录音摘要：一条未修改，一条用户手动修改；另加一条独立手记。
    seg(rt.store, "第一段转写内容", now - timedelta(hours=3))
    seg(rt.store, "第二段转写内容", now - timedelta(hours=1))
    s = rt.summarizer
    s.chat = FakeChatClient(["旧自动摘要", "旧摘要待改"])
    assert s.run_summary(now) == 2
    edited_mem = next(m for m in rt.store.memories(kinds=["summary"]) if m.text == "旧摘要待改")
    rt.store.update_memory(edited_mem.id, "owner", "手动核对", text="用户核定：第二段重点在周敏跟进")
    rt.service.create_note(OWNER, "独立手记内容", kind="observation")

    # 3) 非法 mode 返回 400
    assert web.post("/api/admin/organize/history", headers=W, json={"mode": "invalid"}).status_code == 400

    # 4) 触发「重建记忆库（保留手动修改和确认内容）」
    res = web.post("/api/admin/organize/history", headers=W, json={"mode": "preserve_user"})
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] and body["queued"] and body["mode"] == "preserve_user"
    assert body["backup"].startswith("before-rebuild-preserve-")
    assert (rt.cfg.backups_dir / body["backup"]).is_file()
    # 外键完整性必须通过
    assert rt.store._query("PRAGMA foreign_key_check") == []

    # 检查立即清理与保留结果：未修改的自动事实/自动摘要已清，用户改过/独立创建及 not_person 已保留
    assert ctx.repo.one("SELECT statement FROM ctx_facts WHERE id = ?", (edited_fact,))[0] == "我已和周敏敲定 Q3 下周五发布"
    assert ctx.repo.one("SELECT statement FROM ctx_facts WHERE id = ?", (manual_fact,))[0] == "本人独立手记事实"
    assert ctx.repo.one("SELECT 1 FROM ctx_facts WHERE statement = '可能延期'") is None
    assert ctx.repo.one("SELECT kind, json_extract(attrs, '$.not_person') FROM ctx_entities WHERE id = ?", (cindy,))[:] == ("other", 1)
    assert {m.text for m in rt.store.memories(kinds=["summary"])} == {"用户核定：第二段重点在周敏跟进"}
    assert [m.text for m in rt.store.memories(kinds=["observation"])] == ["独立手记内容"]
    assert rt.store.summary_refresh_count() == 1
    assert s.pending() >= 1

    # 5) 跑整理：验证模型拿到用户修改口径并做补充融合（不重复制造冲突或重复条）
    class FusionContextChat:
        def __init__(self):
            self.calls = []

        def chat(self, messages, **_kw):
            self.calls.append(messages)
            user_text = messages[-1]["content"]
            if f"[fact_id={edited_fact}]" in user_text:
                return type("R", (), {"content": '{"items": ['
                    f'{{"type": "progress", "merge_fact_id": {edited_fact}, '
                    '"statement": "我已和周敏敲定 Q3 下周五发布，同步安排接口压测", '
                    '"snippet": "讨论 Q3 发布", "confidence": 0.95, "evidence_kind": "direct"}, '
                    '{"type": "todo", "statement": "完成接口压测", "snippet": "完成接口压测", '
                    '"confidence": 0.95, "evidence_kind": "direct"}]}'})()
            return type("R", (), {"content": '{"items": []}'})()

    fusion_ctx = FusionContextChat()
    co.chat = fusion_ctx
    # 待整理队列包含 m1、m2，以及保留的用户编辑录音摘要对应的 voice 材料（共 3 条）。
    assert co.run_once(10)["organized"] == 3
    assert any("用户已手动修改或确认的事实" in c[1]["content"] for c in fusion_ctx.calls)
    assert ctx.repo.one("SELECT statement, state FROM ctx_facts WHERE id = ?", (edited_fact,))[:] == (
        "我已和周敏敲定 Q3 下周五发布，同步安排接口压测", "confirmed",
    )
    assert ctx.repo.one("SELECT count(*) FROM ctx_facts WHERE statement LIKE '%敲定 Q3%'")[0] == 1

    # 摘要重建融合：先处理用户编辑的融合队列，再重跑未编辑分段的新摘要
    class FusionSummaryChat:
        def __init__(self):
            self.calls = []

        def chat(self, messages, **_kw):
            self.calls.append(messages)
            user_text = messages[-1]["content"]
            if "用户手动修改后的记忆版本" in user_text:
                return type("R", (), {"content": '{"summary": "用户核定：第二段重点在周敏跟进（补充：已核对转写细节）"}'})()
            return type("R", (), {"content": '{"summary": "全新生成第一段摘要"}'})()

    fusion_sum = FusionSummaryChat()
    s.chat = fusion_sum
    s.run_summary(now)
    assert any("用户手动修改后的记忆版本" in c[1]["content"] for c in fusion_sum.calls)
    texts = {m.text for m in rt.store.memories(kinds=["summary"])}
    assert "用户核定：第二段重点在周敏跟进（补充：已核对转写细节）" in texts
    assert "全新生成第一段摘要" in texts
    # 融合后仍保留用户编辑历史（可回退）且 edited_at 不为空
    updated_row = rt.store._query("SELECT edited_at, edited_by FROM memories WHERE id = ?", (int(edited_mem.id[2:]),))[0]
    assert updated_row[0] is not None and updated_row[1] == "owner"
    assert len(rt.store.memory_history(edited_mem.id)) >= 2
    assert rt.store.summary_refresh_count() == 0

    # 再次保留重建且模型判断「无需补充」时，应保留原用户编辑版本不改动、不新增编辑历史
    res_keep = web.post("/api/admin/organize/history", headers=W, json={"mode": "preserve_user"})
    assert res_keep.status_code == 200 and rt.store.summary_refresh_count() == 1
    history_before = len(rt.store.memory_history(edited_mem.id))
    s.chat = FakeChatClient(['{"keep_existing": true}'])
    s.run_summary(now + timedelta(minutes=5))
    assert any(m.text == "用户核定：第二段重点在周敏跟进（补充：已核对转写细节）" for m in rt.store.memories(kinds=["summary"]))
    assert len(rt.store.memory_history(edited_mem.id)) == history_before
    assert rt.store.summary_refresh_count() == 0


def test_rebuild_full_rebuilds_everything_from_raw_materials(rt):
    web = local(rt)
    ctx = rt.service.context
    co = rt.context_organizer
    now = utcnow()
    from locket_server.admin import OWNER

    ctx.report(A, text="原始项目进展说明")["material_id"]
    co.chat = FakeChat({
        "items": [{"type": "progress", "statement": "旧进展", "snippet": "原始项目进展说明",
                   "confidence": 0.95, "evidence_kind": "direct"}],
    })
    assert co.run_once(5)["organized"] == 1
    fid = ctx.repo.one("SELECT id FROM ctx_facts WHERE statement = '旧进展'")["id"]
    ctx.update_fact(OWNER, fid, statement="用户以前改过的整理事实", state="confirmed", reason="edit")
    manual_fact = ctx.create_manual_fact(OWNER, {"type": "note", "statement": "独立手动事实"})["fact_id"]

    seg(rt.store, "原始录音句子", now - timedelta(hours=2))
    s = rt.summarizer
    s.chat = FakeChatClient(["旧录音摘要"])
    assert s.run_summary(now) == 1
    mid = rt.store.memories(kinds=["summary"])[0].id
    rt.store.update_memory(mid, "owner", "edit", text="用户以前改过的录音摘要")
    rt.service.create_note(OWNER, "独立手动笔记", kind="observation")

    res = web.post("/api/admin/organize/history", headers=W, json={"mode": "full"})
    assert res.status_code == 200
    body = res.json()
    assert body["mode"] == "full" and body["backup"].startswith("before-rebuild-full-")
    assert (rt.cfg.backups_dir / body["backup"]).is_file()
    assert rt.store._query("PRAGMA foreign_key_check") == []

    # 完全重建：清空全部由整理生成的事实与全部系统摘要（含曾修改的），仅保留独立手记/独立事实和原始材料/转写
    assert ctx.repo.one("SELECT 1 FROM ctx_facts WHERE id = ?", (fid,)) is None
    assert ctx.repo.one("SELECT statement FROM ctx_facts WHERE id = ?", (manual_fact,))[0] == "独立手动事实"
    assert rt.store.memories(kinds=["summary"]) == []
    assert [m.text for m in rt.store.memories(kinds=["observation"])] == ["独立手动笔记"]
    assert rt.store.pending_context_material_count() == 1
    assert s.pending() == 1

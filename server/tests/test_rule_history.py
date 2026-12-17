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

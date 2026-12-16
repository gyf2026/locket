"""上下文层核心行为:上报、状态流转、冲突、权限、敏感、对象解析。

上报(items/text)现在一律先进入待整理材料,事实由整理器(模型)复核后生成。
测试用一个回显材料 items 的假模型(EchoChat)在 report 后跑一轮整理,以继续验证原有断言。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from locket_server.context import ContextService, NotFound
from locket_server.context.organizer import ContextOrganizer
from locket_server.llm import ChatReply
from locket_server.service import InvalidInput, PermissionDenied
from locket_server.store import Principal, Store

TZ = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 12, 10, 4, 0, tzinfo=UTC)

RW = frozenset({f"{c}:{a}" for c in ("work", "commitments", "profile", "memory") for a in ("read", "write")})


def P(name: str, *extra: str, base: frozenset[str] = RW) -> Principal:
    return Principal(name, frozenset(base | set(extra)))


class EchoChat:
    """假整理模型:按材料正文回显预先登记的结构化 items。"""

    def __init__(self, registry: dict[str, list[dict]]) -> None:
        self.registry = registry
        self.calls: list[list[dict]] = []

    def chat(self, messages, tools=None):  # noqa: ANN001
        self.calls.append(messages)
        content = messages[-1]["content"]
        for body, items in self.registry.items():
            if body and body in content:
                return ChatReply(json.dumps({"items": items}, ensure_ascii=False))
        return ChatReply(json.dumps({"items": []}))

    def describe(self) -> str:
        return "echo"


def _registry(svc: ContextService) -> dict[str, list[dict]]:
    reg = getattr(svc, "_echo_registry", None)
    if reg is None:
        reg = {}
        svc._echo_registry = reg  # type: ignore[attr-defined]
    return reg


def facts_for(svc: ContextService, material_id: int | None) -> list:
    if not material_id:
        return []
    return svc.repo.q(
        "SELECT f.* FROM ctx_facts f JOIN ctx_evidence e ON e.fact_id = f.id"
        " WHERE e.material_id = ? ORDER BY f.id", (int(material_id),))


def report_items(svc: ContextService, p: Principal, items: list[dict], **kwargs) -> dict:
    """上报 items 后立即用回显整理器整理一轮,返回带 facts 的结果。"""
    res = svc.report(p, items=items, **kwargs)
    mid = res.get("material_id")
    if mid:
        row = svc.repo.one("SELECT body FROM ctx_materials WHERE id = ?", (int(mid),))
        if row is not None:
            _registry(svc)[row["body"]] = items
        ContextOrganizer(svc, EchoChat(_registry(svc))).run_once()
    res["facts"] = facts_for(svc, mid)
    return res


@pytest.fixture()
def clock() -> dict[str, datetime]:
    return {"now": NOW}


@pytest.fixture()
def svc(tmp_path, clock) -> ContextService:
    store = Store(tmp_path / "t.sqlite3", tmp_path / "audio")
    return ContextService(store, TZ, now_fn=lambda: clock["now"])


def report_one(svc, p, **item):
    item.setdefault("type", "event")
    item.setdefault("statement", "测试事实")
    res = report_items(svc, p, [item])
    facts = res["facts"]
    if not facts:
        out = {"index": 0, "stored": False}
        if res.get("items") and res["items"][0].get("error"):
            out["error"] = res["items"][0]["error"]
        return out
    f = facts[0]
    out = {"index": 0, "fact_id": int(f["id"]), "state": f["state"], "stored": True}
    if f["conflict_of"]:
        out["conflict_of"] = int(f["conflict_of"])
    return out


def test_report_creates_proposed_fact_with_evidence(svc):
    a = P("agent-a")
    r = report_items(svc, a, [{"type": "appointment", "statement": "周五和王总吃饭",
                          "entities": [{"name": "王总", "kind": "person"}], "due_at": "2026-12-11T19:00"}])
    assert r["organize"] == "pending" and r["material_id"] is not None
    fact = r["facts"][0]
    assert fact["state"] == "proposed" and fact["origin"] == "organizer_inferred"
    q = svc.query_facts(a, entity="王总")
    assert q["resolution"]["status"] == "resolved"
    hit = q["hits"][0]
    assert hit["evidence_ids"] == [r["material_id"]]
    ev = svc.get_evidence(a, r["material_id"])
    assert "周五和王总吃饭" in ev["body"] and ev["fact_ids"] == [hit["id"]]
    assert ev["snippets"] and "周五和王总吃饭" in ev["snippets"][0]["snippet"]


def test_duplicate_report_is_idempotent(svc):
    a = P("agent-a")
    first = report_items(svc, a, [{"type": "note", "statement": "x 事项"}], occurred_at="2026-12-10T10:00")
    second = svc.report(a, items=[{"type": "note", "statement": "x 事项"}], occurred_at="2026-12-10T10:00")
    assert second["duplicate"] is True and second["material_id"] == first["material_id"]
    assert len(svc.query_facts(a)["hits"]) == 1


def test_historical_report_retry_and_recent_upload(svc, monkeypatch):
    a = P("agent-a")
    item = {
        "type": "progress", "statement": "已完成设置页面的集成测试", "event_at": "2026-12-10T10:00",
        "topic_key": "settings-integration",
    }
    first = svc.report(a, items=[item])
    first_received = svc.store.get_sync_config(a.name)["last_report_at"]
    assert first_received == svc.repo.material(first["material_id"])["received_at"]
    assert svc.repo.material(first["material_id"])["occurred_at"] < first_received
    later = svc._now() + timedelta(seconds=2)
    monkeypatch.setattr(svc, "_now", lambda: later)
    retry = svc.report(a, items=[item])
    assert retry["duplicate"] is True and retry["material_id"] == first["material_id"]
    assert svc.store.get_sync_config(a.name)["last_report_at"] == first_received

    variant = {**item, "statement": "已完成设置页面的集成测试。"}
    second = svc.report(a, items=[variant])
    assert second["material_id"] != first["material_id"]
    registry = {f"[progress] {entry['statement']}": [entry] for entry in (variant, item)}
    ContextOrganizer(svc, EchoChat(registry)).run_once()
    hits = svc.query_facts(a)["hits"]
    assert len(hits) == 1
    assert set(hits[0]["evidence_ids"]) == {first["material_id"], second["material_id"]}


def test_secrets_are_redacted(svc):
    a = P("agent-a")
    report_one(svc, a, type="note", statement="token sk-abcdefghijklmnop1234 在这里")
    assert "sk-abcdefghijklmnop1234" not in svc.query_facts(a)["hits"][0]["statement"]


def test_future_event_at_rejected_but_due_at_allowed(svc):
    a = P("agent-a")
    with pytest.raises(InvalidInput):
        svc.report(a, items=[{"type": "event", "statement": "未来", "event_at": "2027-01-01"}])
    assert report_one(svc, a, type="todo", statement="交报告", due_at="2027-01-01")["stored"]


def test_normal_token_cannot_confirm_but_admin_can(svc):
    a, adm = P("agent-a"), P("admin-agent", "admin")
    fid = report_one(svc, a, type="appointment", statement="周五聚餐")["fact_id"]
    with pytest.raises(PermissionDenied):
        svc.confirm_fact(a, fid)
    assert svc.confirm_fact(adm, fid)["state"] == "confirmed"
    with pytest.raises(PermissionDenied):
        svc.update_fact(a, fid, statement="改掉")  # 已确认内容普通令牌不可改
    assert svc.update_fact(adm, fid, statement="周五晚聚餐")["fact"]["statement"] == "周五晚聚餐"


def test_reschedule_conflict_then_confirm_resolves(svc, clock):
    a, adm = P("agent-a"), P("admin", "admin")
    f1 = report_one(svc, a, type="appointment", statement="周三吃饭", topic_key="dinner-wang",
                    entities=["王总"], event_at="2026-12-08T10:00")["fact_id"]
    svc.confirm_fact(adm, f1)
    clock["now"] = NOW + timedelta(days=1)
    r2 = report_one(svc, a, type="appointment", statement="改到周五吃饭", topic_key="dinner-wang",
                    entities=["王总"], event_at="2026-12-09T10:00")
    assert r2["state"] == "proposed" and r2["conflict_of"] == f1
    q = svc.query_facts(a, entity="王总", types=["appointment"])
    states = {h["id"]: h["state"] for h in q["hits"]}
    # 冲突只提议:旧的已确认事实绝不自动降级为 disputed
    assert states[f1] == "confirmed" and states[r2["fact_id"]] == "proposed"
    assert any("冲突" in lead["why"] for lead in q["leads"])
    svc.confirm_fact(adm, r2["fact_id"])
    q = svc.query_facts(a, entity="王总", types=["appointment"])
    assert [h["statement"] for h in q["hits"]] == ["改到周五吃饭"]


def test_low_priv_conflict_does_not_downgrade_confirmed(svc, clock):
    owner, low = Principal("web", frozenset({"owner"})), P("agent-a")
    f1 = report_one(svc, owner, type="appointment", statement="周三吃饭", topic_key="k",
                    event_at="2026-12-08T10:00")["fact_id"]
    svc.confirm_fact(owner, f1)
    clock["now"] = NOW + timedelta(days=1)
    r2 = report_one(svc, low, type="appointment", statement="改周五", topic_key="k",
                    event_at="2026-12-09T10:00")
    assert r2["state"] == "proposed" and r2["conflict_of"] == f1
    assert svc.repo.fact(f1)["state"] == "confirmed"  # 低权上报不能降级已确认事实


def test_reject_restores_disputed_fact(svc, clock):
    a, adm = P("agent-a"), P("admin", "admin")
    f1 = report_one(svc, a, type="appointment", statement="周三吃饭", topic_key="k", event_at="2026-12-08T10:00")["fact_id"]
    svc.confirm_fact(adm, f1)
    r2 = report_one(svc, a, type="appointment", statement="改周五", topic_key="k", event_at="2026-12-09T10:00")
    svc.confirm_fact(adm, r2["fact_id"], action="reject")
    assert svc.repo.fact(f1)["state"] == "confirmed"


def test_backfilled_old_fact_does_not_override_newer(svc):
    a, adm = P("agent-a"), P("admin", "admin")
    f_new = report_one(svc, a, type="appointment", statement="周五吃饭", topic_key="k", event_at="2026-12-09T10:00")["fact_id"]
    svc.confirm_fact(adm, f_new)
    old = report_one(svc, a, type="appointment", statement="周三吃饭(补录)", topic_key="k", event_at="2026-12-01T10:00")
    # 补录的旧事不得覆盖已确认的新决定;旧事保持未确认(可能成为合并候选)
    assert old["state"] == "proposed"
    assert svc.repo.fact(f_new)["state"] == "confirmed"
    hits = svc.query_facts(a)["hits"]
    assert hits[0]["id"] == f_new and hits[0]["statement"] == "周五吃饭"
    assert all(h["state"] == "proposed" for h in hits if h["id"] != f_new)


def test_invalid_transitions(svc):
    a, adm = P("agent-a"), P("admin", "admin")
    fid = report_one(svc, a)["fact_id"]
    svc.confirm_fact(adm, fid, action="reject")  # retracted
    with pytest.raises(InvalidInput):
        svc.update_fact(adm, fid, state="done")
    with pytest.raises(PermissionDenied):
        svc.update_fact(a, report_one(svc, a, statement="另一条")["fact_id"], state="confirmed")


def test_done_hides_from_default_and_changes_logged(svc):
    a = P("agent-a")
    fid = report_one(svc, a, type="todo", statement="发报价")["fact_id"]
    svc.update_fact(a, fid, state="done")
    assert svc.query_facts(a)["hits"] == []
    assert svc.query_facts(a, states=["done"])["hits"][0]["id"] == fid
    ch = svc.list_changes(a)["changes"]
    assert [c["to"] for c in ch if c["fact_id"] == fid] == ["proposed", "done"]
    seq = ch[-1]["seq"]
    assert svc.list_changes(a, since_seq=seq)["changes"] == []


# ---- 权限与敏感 ----

def test_category_permissions(svc):
    w = P("work-only", base=frozenset({"work:read", "work:write"}))
    with pytest.raises(PermissionDenied):
        svc.report(w, items=[{"type": "preference", "statement": "喜欢茶"}])
    a = P("agent-a")
    report_one(svc, a, type="preference", statement="喜欢乌龙茶")
    assert svc.query_facts(w)["hits"] == []


def test_sensitive_scopes(svc):
    plain = P("plain")
    with pytest.raises(PermissionDenied) as e:
        svc.report(plain, items=[{"type": "event", "statement": "体检血压偏高", "sensitivity": "sensitive"}])
    assert e.value.code == "sensitive_not_allowed"

    w = P("writer", "sensitive:write")
    fid = report_one(svc, w, statement="体检血压偏高", sensitivity="sensitive")["fact_id"]
    # 写权限不含读权限
    assert svc.query_facts(w, text="血压")["hits"] == []
    with pytest.raises(NotFound):
        svc.update_fact(w, fid, state="done")
    r = P("reader", "sensitive:read")
    hits = svc.query_facts(r, text="血压")["hits"]
    assert hits and hits[0]["sensitivity"] == "sensitive"
    # 读不含改
    with pytest.raises(PermissionDenied):
        svc.update_fact(r, fid, statement="改")
    e = P("editor", "sensitive:read", "sensitive:edit")
    assert svc.update_fact(e, fid, statement="体检血压正常")["fact"]["statement"] == "体检血压正常"
    assert svc.update_fact(e, fid, sensitivity="normal")["fact"].get("sensitivity") is None


def test_sensitive_not_leaked_in_evidence_gaps_changes_candidates(svc):
    w = P("writer", "sensitive:write")
    res = report_items(svc, w, [{"type": "event", "statement": "和心理医生约诊", "sensitivity": "sensitive",
                            "entities": [{"name": "李医生", "kind": "person"}]}])
    mid = res["material_id"]
    plain = P("plain")
    with pytest.raises(NotFound):
        svc.get_evidence(plain, mid)
    assert svc.list_changes(plain)["changes"] == []
    q = svc.query_facts(plain, entity="李医生")
    assert q["hits"] == [] and q["resolution"]["status"] == "unmatched" and "candidates" not in q["resolution"]
    assert svc.list_entities(plain)["entities"] == []
    assert svc.query_facts(P("r", "sensitive:read"), entity="李医生")["hits"]


def test_evidence_only_returns_visible_snippets_not_mixed_body(svc):
    """S1:混合类别材料只返回可见事实的 snippet,绝不回整段混合 body。"""
    a = P("agent-a")
    res = report_items(svc, a, [
        {"type": "progress", "statement": "项目进展甲"},
        {"type": "event", "statement": "私人记忆乙"},
    ])
    mid = res["material_id"]
    assert len(res["facts"]) == 2
    reader = P("work-reader", base=frozenset({"work:read"}))
    ev = svc.get_evidence(reader, mid)
    assert ev["fact_ids"] and len(ev["fact_ids"]) == 1
    assert [s["snippet"] for s in ev["snippets"]] == ["项目进展甲"]
    assert "body" not in ev and ev.get("redacted") is True
    assert "私人记忆乙" not in json.dumps(ev, ensure_ascii=False)


def test_delete_permissions(svc):
    a, b = P("agent-a", "delete:own"), P("agent-b", "delete:own")
    fid = report_one(svc, a)["fact_id"]
    with pytest.raises(PermissionDenied):
        svc.delete_fact(b, fid)
    svc.delete_fact(a, fid)
    assert svc.query_facts(a)["hits"] == []
    assert svc.repo.one("SELECT 1 FROM ctx_facts_fts WHERE rowid = ?", (fid,)) is None


# ---- 对象解析 ----

def test_same_name_is_ambiguous_then_context_resolves(svc):
    a = P("agent-a")
    with svc.store._tx() as c:
        p1 = svc.repo.create_entity(c, kind="person", name="小王", now=NOW, attrs={"relation": "同事"})
        p2 = svc.repo.create_entity(c, kind="person", name="小王", now=NOW, attrs={"relation": "邻居"})
        proj = svc.repo.create_entity(c, kind="project", name="Locket", now=NOW)
    report_items(svc, a, [{"type": "event", "statement": "小王评审了 Locket 设计", "entities": [
        {"id": p1}, {"id": proj}]}])
    report_items(svc, a, [{"type": "event", "statement": "小王借了我的梯子", "entities": [{"id": p2}]}])
    q = svc.query_facts(a, entity="小王")
    # 两者近期都有记录,分差不够 → ambiguous,不返回任何事实
    assert q["resolution"]["status"] == "ambiguous" and q["hits"] == []
    assert {c["attrs"]["relation"] for c in q["resolution"]["candidates"]} == {"同事", "邻居"}
    # 带上共现对象后消歧
    q = svc.query_facts(a, entity="小王", with_entities=["Locket"])
    assert q["resolution"]["status"] == "resolved" and q["resolution"]["match"] == "context"
    assert "Locket" in q["hits"][0]["statement"]
    # 上报时遇到歧义,不静默绑定:该条直接作为错误返回
    res = svc.report(a, items=[{"type": "note", "statement": "x 备注", "entities": ["小王"]}])
    assert res["items"][0]["error"] == "ambiguous_entity"


def test_unmatched_does_not_substitute_similar(svc):
    a = P("agent-a")
    report_one(svc, a, statement="王总说周五有空", entities=[{"name": "王总", "kind": "person"}])
    q = svc.query_facts(a, entity="王总监")
    assert q["resolution"]["status"] == "unmatched" and q["hits"] == []
    assert q["resolution"]["candidates"][0]["name"] == "王总"
    assert q["gaps"][0]["type"] == "entity_unmatched"


def test_alias_confirmation_and_merge(svc):
    a, adm = P("agent-a"), P("admin", "admin")
    r1 = report_one(svc, a, statement="老王今天来电", entities=[{"name": "老王", "kind": "person"}])
    r2 = report_one(svc, a, statement="王总邮件", entities=[{"name": "王总", "kind": "person"}])
    ids = {e["name"]: e["id"] for e in svc.list_entities(a)["entities"]}
    # 未确认别名不参与精确层
    with svc.store._tx() as c:
        svc.repo.add_alias(c, ids["王总"], "王叔", confirmed=False)
    assert svc.query_facts(a, entity="王叔")["resolution"]["status"] == "unmatched"
    svc.confirm_alias(adm, ids["王总"], "王叔")
    assert svc.query_facts(a, entity="王叔")["resolution"]["match"] == "alias"
    with pytest.raises(PermissionDenied):
        svc.merge_entities(a, ids["王总"], ids["老王"])
    svc.merge_entities(adm, ids["王总"], ids["老王"])
    q = svc.query_facts(a, entity="老王")
    assert q["resolution"]["entity"]["id"] == ids["王总"] or q["resolution"]["status"] != "ambiguous"
    assert {h["id"] for h in svc.query_facts(a, entity="王总")["hits"]} == {r1["fact_id"], r2["fact_id"]}


# ---- 读取行为 ----

def test_pagination_bounded_and_text_search(svc):
    a = P("agent-a")
    for i in range(30):
        report_one(svc, a, statement=f"第{i}号会议纪要 预算讨论", event_at=f"2026-12-0{1 + i % 9}T10:00")
    q = svc.query_facts(a, limit=10)
    assert len(q["hits"]) == 10 and q["has_more"] and q["next_cursor"] == "o:10"
    q2 = svc.query_facts(a, limit=10, cursor=q["next_cursor"])
    assert {h["id"] for h in q["hits"]}.isdisjoint({h["id"] for h in q2["hits"]})
    assert len(svc.query_facts(a, text="预算讨论", limit=50)["hits"]) == 30
    assert svc.query_facts(a, text="会")["degraded"] == ["keyword_only"]  # 短词走 LIKE,且标注降级
    with pytest.raises(InvalidInput):
        svc.query_facts(a, cursor="bad")


def test_pending_organize_gap_and_handoff(svc):
    a = P("agent-a")
    svc.report(a, text="今天聊了下个版本的计划", client="kiro")
    q = svc.query_facts(a)
    assert any(g["type"] == "pending_organize" for g in q["gaps"])

    with svc.store._tx() as c:
        proj = svc.repo.create_entity(c, kind="project", name="Locket", now=NOW, attrs={"repo": "github.com/x/locket"})
        other = svc.repo.create_entity(c, kind="project", name="Other", now=NOW)
    report_items(svc, a, [
        {"type": "goal", "statement": "做跨 Agent 上下文", "entities": [{"id": proj}]},
        {"type": "blocker", "statement": "等待评测集", "entities": [{"id": proj}]},
        {"type": "next", "statement": "写 resolver", "entities": [{"id": proj}]},
        {"type": "progress", "statement": "完成数据层", "entities": [{"id": proj}]},
        {"type": "progress", "statement": "别的项目的进展", "entities": [{"id": other}]},
    ])
    h = svc.get_handoff(a, repo="https://github.com/x/locket.git")
    assert h["project"]["name"] == "Locket"
    assert h["blockers"][0]["statement"] == "等待评测集" and h["next"][0]["statement"] == "写 resolver"
    assert [x["statement"] for x in h["recent_progress"]] == ["完成数据层"]
    assert svc.get_handoff(a, project="不存在的项目")["gaps"][0]["type"] == "entity_unmatched"
    with pytest.raises(PermissionDenied):
        svc.get_handoff(P("p", base=frozenset({"memory:read"})))


def test_metrics_and_feedback(svc):
    a, adm = P("agent-a"), P("admin", "admin")
    report_one(svc, a, entities=["张三"])
    qid = svc.query_facts(a, entity="张三")["query_id"]
    svc.query_facts(a, entity="不存在")
    svc.mark_feedback(a, qid, "hit")
    s = svc.metrics_summary(adm)["tools"]["query_facts"]
    assert s["count"] == 2 and s["feedback"] == {"hit": 1} and "p95" in s["latency_ms"]
    assert "entity_unmatched" in s["gaps"]
    with pytest.raises(PermissionDenied):
        svc.metrics_summary(a)


def test_owner_has_all_powers(svc):
    owner = Principal("web", frozenset({"owner"}))
    fid = report_one(svc, owner, statement="私人", sensitivity="sensitive")["fact_id"]
    assert svc.confirm_fact(owner, fid)["state"] == "confirmed"
    assert svc.query_facts(owner)["hits"]


def test_delete_fact_appears_in_list_changes_with_visibility(svc):
    owner = Principal("web", frozenset({"owner"}))
    reader = P("reader")
    sens_reader = P("sens-reader", "sensitive:read")
    f_norm = report_one(svc, owner, type="note", statement="要删除的普通手记")["fact_id"]
    f_sens = report_one(svc, owner, type="note", statement="要删除的敏感手记", sensitivity="sensitive")["fact_id"]
    svc.delete_fact(owner, f_norm)
    svc.delete_fact(owner, f_sens)

    plain = svc.list_changes(reader)["changes"]
    assert [(c["fact_id"], c["to"]) for c in plain if c["to"] == "deleted"] == [(f_norm, "deleted")]
    sens = svc.list_changes(sens_reader)["changes"]
    assert {(c["fact_id"], c["to"]) for c in sens if c["to"] == "deleted"} == {
        (f_norm, "deleted"), (f_sens, "deleted")
    }


def test_retry_after_ambiguous_entity_does_not_hit_duplicate(svc):
    a = P("agent-a")
    with svc.store._tx() as c:
        p1 = svc.repo.create_entity(c, kind="person", name="小王", now=NOW, attrs={"role": "同事"})
        svc.repo.create_entity(c, kind="person", name="小王", now=NOW, attrs={"role": "邻居"})
    first = report_items(svc, a, [{"type": "note", "statement": "找小王对齐接口", "entities": [{"name": "小王"}]}],
                         occurred_at="2026-12-10T10:00")
    # 名称歧义在关卡①被拒绝,材料不下沉
    assert first["material_id"] is None and first["items"][0]["error"] == "ambiguous_entity"
    retry = report_items(svc, a, [{"type": "note", "statement": "找小王对齐接口", "entities": [{"id": p1}]}],
                         occurred_at="2026-12-10T10:00")
    assert retry["duplicate"] is False and retry["facts"]
    # 完全相同(含实体 id)的再次上报是幂等的
    again = svc.report(a, occurred_at="2026-12-10T10:00", items=[{
        "type": "note", "statement": "找小王对齐接口", "entities": [{"id": p1}],
    }])
    assert again["duplicate"] is True


def test_multiword_keyword_search_and_relevance_priority(svc):
    adm = P("admin", "admin")
    report_one(svc, adm, type="decision", statement="PostgreSQL 单机部署规范", confirmed=True)
    f_both = report_one(svc, adm, type="note", statement="主库采用 PostgreSQL 配合 Redis 做热点缓存")["fact_id"]
    q = svc.query_facts(adm, text="PostgreSQL Redis")
    assert [h["id"] for h in q["hits"]][0] == f_both


def test_hidden_entity_id_and_supersedes_blocked(svc):
    owner = Principal("web", frozenset({"owner"}))
    plain = P("plain", base=frozenset({"work:read", "work:write"}))
    with svc.store._tx() as c:
        hidden_ent = svc.repo.create_entity(c, kind="person", name="秘密联系人", now=NOW)
    report_one(svc, owner, type="event", statement="仅记忆类别的记录", entities=[{"id": hidden_ent}])
    sens_fid = report_one(svc, owner, type="decision", statement="秘密决定", sensitivity="sensitive")["fact_id"]

    res = svc.report(plain, items=[{"type": "progress", "statement": "试探实体", "entities": [{"id": hidden_ent}]}])
    assert res["items"][0]["error"] == "entity_not_found"
    with pytest.raises(NotFound):
        svc.report(plain, items=[{"type": "decision", "statement": "覆盖", "supersedes": sens_fid}])


def test_material_stats_reports_counts_and_samples(svc):
    adm = P("admin", "admin")
    r_fail = svc.report(adm, text="第一条待整理", occurred_at="2026-12-10T09:00")
    svc.report(adm, text="第二条待整理", occurred_at="2026-12-10T10:00")
    with svc.store._tx() as c:
        c.execute("UPDATE ctx_materials SET organize_state = 'failed', organize_error = 'TimeoutError' WHERE id = ?",
                  (r_fail["material_id"],))
    stats = svc.material_stats(adm)
    assert stats["pending"] == 1 and stats["failed"] == 1
    assert stats["failed_samples"][0]["error"] == "TimeoutError"
    assert stats["last_failed_error"] == "TimeoutError"
    assert stats["organizer_ready"] is False


def test_owner_requirement_survives_later_inference_and_snapshot(svc, tmp_path):
    from contextlib import closing
    from locket_server.recovery import restore_snapshot

    owner = P("console", "owner")
    agent = P("agent", "admin")
    with svc.store._tx() as c:
        pid = svc.repo.create_entity(c, kind="project", name="Album", now=NOW, confirmed=True)
    def submit(text):
        return report_one(svc, agent, type="decision", topic_key="requirement:title",
                          statement=text, entities=[{"kind": "project", "id": pid}])["fact_id"]

    fid = submit("缺标题接收并提醒")
    assert svc.get_fact(agent, fid)["fact"]["requirement_status"] == "review"
    args = dict(project_id=pid, expected="缺标题接收并提醒", condition="普通会话",
                expressed_at="2026-12-01T11:00:00+08:00", reason="用户核对")
    with pytest.raises(PermissionDenied):
        svc.review_requirement(agent, fid, **args)
    for bad in ({"expected": "旧内容"}, {"expressed_at": ""}, {"expressed_at": "2026-12-01"},
                {"project_id": pid + 1}, {"condition": " "}, {"condition": "a"*101}):
        with pytest.raises(InvalidInput):
            svc.review_requirement(owner, fid, **{**args, **bad})
    svc.review_requirement(owner, fid, **args)
    with pytest.raises(PermissionDenied):
        svc.update_fact(agent, fid, state="cancelled")
    opposite = submit("缺标题拒收")
    svc.confirm_fact(agent, opposite)
    h = svc.get_handoff(agent, entity_id=pid)
    assert [(x["id"], x["requirement_status"]) for x in h["requirements"]] == [(fid, "current"), (opposite, "review")]
    assert not h["decisions"] and not h["clues"]
    db = restore_snapshot(svc.store.backup(tmp_path / "backup"), tmp_path / "restored")
    with closing(Store(db, db.parent / "audio")) as restored:
        reopened = ContextService(restored, TZ, now_fn=lambda: NOW)
        assert reopened.get_handoff(owner, entity_id=pid)["requirements"] == h["requirements"]
        reopened.update_fact(owner, fid, statement="已修改，需重核")
        assert reopened.get_fact(owner, fid)["fact"]["requirement_status"] == "review"


def test_deletion_does_not_reassign_evidence_or_edit_history(svc):
    a = P("agent", "delete:own")
    fid = report_one(svc, a, statement="待删除")["fact_id"]
    old_material = svc.get_fact(a, fid)["fact"]["evidence_ids"][0]
    svc.update_fact(a, fid, statement="已修订", reason="私有修订记录")
    svc.delete_fact(a, fid)
    new_id = report_one(svc, a, statement="另一记录")["fact_id"]
    assert new_id != fid
    assert not svc.get_fact_edits(a, new_id)["edits"]
    assert old_material not in svc.get_fact(a, new_id)["fact"]["evidence_ids"]
    with pytest.raises(NotFound):
        svc.get_evidence(a, old_material)


def test_report_model_feedback_and_existing_handoff(svc):
    from locket_server.llm import LLMError

    a = P("agent")
    with svc.store._tx() as c:
        pid = svc.repo.create_entity(c, kind="project", name="Demo", now=NOW)
    items = [
        dict(type="decision", statement="用户要求保留标题", topic_key="requirement:title"),
        dict(type="progress", statement="已保存标题", topic_key="progress:title"),
    ]
    for item in items:
        item["entities"] = [{"kind": "project", "id": pid}]
    chat = EchoChat({"已保存标题": items})
    organizer = ContextOrganizer(svc, chat)
    first = svc.report(a, items=items)
    assert first["organizer_model"] == {"status": "unknown"} and not chat.calls
    assert organizer.run_once()["organized"] == 1
    again = svc.report(a, items=items)
    assert again["duplicate"] and again["organizer_model"]["status"] == "ok"
    assert len(chat.calls) == 1

    class Offline:
        def chat(self, messages):
            raise LLMError("private endpoint")

    organizer.chat = Offline()
    svc.report(a, text="另一条记录")
    assert organizer.run_once()["failed"] == 1
    result = svc.report(a, text="继续上报")
    assert result["organize"] == "pending"
    assert result["organizer_model"]["status"] == "failed"
    assert "private endpoint" not in str(result)
    handoff = svc.get_handoff(a, entity_id=pid)
    assert handoff["requirements"][0]["statement"] == items[0]["statement"]
    assert handoff["recent_progress"][0]["statement"] == items[1]["statement"]
    organizer.chat = chat
    organizer.run_once()
    assert svc.report(a, text="恢复后")["organizer_model"]["status"] == "ok"

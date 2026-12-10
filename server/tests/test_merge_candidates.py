"""P4-WP11:语义去重合并、模型敏感识别、收敛 supersede 的回归测试。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from locket_server.admin_api import admin_routes
from locket_server.context import ContextService
from locket_server.context.organizer import ContextOrganizer
from locket_server.llm import ChatReply
from locket_server.service import MemoryService
from locket_server.store import Principal, Store

TZ = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 12, 10, 4, 0, tzinfo=UTC)
BASE = frozenset({f"{c}:{a}" for c in ("work", "commitments", "profile", "memory") for a in ("read", "write")})
A = Principal("agent-a", BASE)
ADMIN = Principal("admin", BASE | {"admin"})
ENT = [{"name": "Locket", "kind": "project"}]


class EchoChat:
    def __init__(self, registry: dict[str, list[dict]]) -> None:
        self.registry = registry

    def chat(self, messages, tools=None):  # noqa: ANN001
        content = messages[-1]["content"]
        for body, items in self.registry.items():
            if body and body in content:
                return ChatReply(json.dumps({"items": items}, ensure_ascii=False))
        return ChatReply(json.dumps({"items": []}))

    def describe(self) -> str:
        return "echo"


def _reg(svc: ContextService) -> dict[str, list[dict]]:
    reg = getattr(svc, "_merge_registry", None)
    if reg is None:
        reg = {}
        svc._merge_registry = reg  # type: ignore[attr-defined]
    return reg


def sp(
    svc: ContextService, items: list[dict], *, occurred_at: str | None = None, p: Principal = A,
    model_items: list[dict] | None = None, sensitivity: str = "normal",
) -> dict:
    res = svc.report(p, items=items, occurred_at=occurred_at, sensitivity=sensitivity)
    mid = res.get("material_id")
    if mid:
        row = svc.repo.one("SELECT body FROM ctx_materials WHERE id = ?", (int(mid),))
        if row is not None:
            _reg(svc)[row["body"]] = model_items if model_items is not None else items
        ContextOrganizer(svc, EchoChat(_reg(svc))).run_once()
    res["facts"] = svc.repo.q(
        "SELECT f.* FROM ctx_facts f JOIN ctx_evidence e ON e.fact_id = f.id"
        " WHERE e.material_id = ? ORDER BY f.id", (int(mid),)) if mid else []
    return res


def fact_row(svc: ContextService, fid: int):
    return svc.repo.fact(int(fid))


def facts_all(svc: ContextService) -> list:
    return svc.repo.q("SELECT * FROM ctx_facts ORDER BY id")


@pytest.fixture()
def svc(tmp_path) -> ContextService:
    return ContextService(Store(tmp_path / "m.sqlite3", tmp_path / "a"), TZ, now_fn=lambda: NOW)


def _progress(statement: str, event_at: str, entities=ENT) -> dict:
    return {"type": "progress", "statement": statement, "event_at": event_at, "entities": entities}


def test_auto_merge_keeps_latest_event_at_as_canonical(svc):
    first = sp(svc, [_progress("完成数据层与权限", "2026-12-01T10:00")], occurred_at="2026-12-10T09:00")
    second = sp(svc, [_progress("完成数据层与权限", "2026-12-02T10:00")], occurred_at="2026-12-10T09:05")
    ids = sorted(int(r["id"]) for r in facts_all(svc))
    f1, f2 = ids[0], ids[-1]
    rows = {int(r["id"]): r for r in facts_all(svc)}
    assert rows[f2]["state"] == "proposed" and rows[f1]["state"] == "merged"
    assert int(rows[f1]["duplicate_of"]) == f2


def test_mid_similarity_creates_pending_candidate(svc):
    first = sp(svc, [_progress("完成数据层", "2026-12-01T10:00")], occurred_at="2026-12-10T09:00")
    second = sp(svc, [_progress("完成数据层与权限", "2026-12-02T10:00")], occurred_at="2026-12-10T09:05")
    f1, f2 = first["facts"][0]["id"], second["facts"][0]["id"]
    rows = {int(r["id"]): r for r in facts_all(svc)}
    # 未达自动合并阈值:两条都保持打开,写待确认候选
    assert rows[f1]["state"] == "proposed" and rows[f2]["state"] == "proposed"
    cands = svc.list_merge_candidates(ADMIN)["items"]
    assert len(cands) == 1
    assert {cands[0]["fact_a"]["id"], cands[0]["fact_b"]["id"]} == {f1, f2}
    assert cands[0]["similarity"] >= 0.55


def test_confirm_candidate_then_future_similar_auto_merges(svc):
    first = sp(svc, [_progress("完成数据层", "2026-12-01T10:00")], occurred_at="2026-12-10T09:00")
    second = sp(svc, [_progress("完成数据层与权限", "2026-12-02T10:00")], occurred_at="2026-12-10T09:05")
    f1, f2 = first["facts"][0]["id"], second["facts"][0]["id"]
    cand_id = svc.list_merge_candidates(ADMIN)["items"][0]["id"]
    out = svc.confirm_merge_candidate(ADMIN, cand_id)
    assert out["status"] == "confirmed" and out["canonical_fact_id"] == f2
    rows = {int(r["id"]): r for r in facts_all(svc)}
    assert rows[f2]["state"] == "proposed" and rows[f1]["state"] == "merged"
    # 后续相似新事实(相似度 0.8 < 自动阈值)因合并规则而自动合并
    third = sp(svc, [_progress("数据层与权限初步完成", "2026-12-03T10:00")], occurred_at="2026-12-10T09:10")
    f3 = max(int(r["id"]) for r in facts_all(svc))
    rows = {int(r["id"]): r for r in facts_all(svc)}
    open_rows = [r for r in rows.values() if r["state"] in ("proposed", "confirmed", "disputed")]
    assert len(open_rows) == 1
    assert f3 in rows
    assert rows[f3]["state"] == "proposed"  # 最新的成为 canonical
    assert rows[f2]["state"] == "merged"
    # 不应再产生新的待确认候选
    assert svc.list_merge_candidates(ADMIN)["items"] == []


def test_reject_candidate_not_retriggered(svc):
    first = sp(svc, [_progress("完成数据层", "2026-12-01T10:00")], occurred_at="2026-12-10T09:00")
    second = sp(svc, [_progress("完成数据层与权限", "2026-12-02T10:00")], occurred_at="2026-12-10T09:05")
    f1, f2 = first["facts"][0]["id"], second["facts"][0]["id"]
    cand_id = svc.list_merge_candidates(ADMIN)["items"][0]["id"]
    assert svc.reject_merge_candidate(ADMIN, cand_id)["status"] == "rejected"
    assert svc.list_merge_candidates(ADMIN)["items"] == []
    # 同一对不会再次生成候选(直接再记录一次也无效)
    with svc.store._tx() as c:
        svc._record_merge_candidate(c, f1, f2, "work", 0.77, NOW)
    assert svc.repo.one(
        "SELECT COUNT(*) FROM ctx_merge_candidates WHERE (fact_a_id=? AND fact_b_id=?)"
        " OR (fact_a_id=? AND fact_b_id=?)", (f1, f2, f2, f1))[0] == 1
    assert svc.repo.one("SELECT status FROM ctx_merge_candidates WHERE id=?", (cand_id,))["status"] == "rejected"


def test_model_sensitive_dropped_without_sensitive_scope(svc):
    # 上报令牌没有 sensitive:write;材料本身是 normal,但模型判定该条为 sensitive → 丢弃,绝不按 normal 落库
    item = {"type": "event", "statement": "体检血糖偏高"}
    model_item = {**item, "sensitivity": "sensitive"}
    res = sp(svc, [item], occurred_at="2026-12-10T09:00", model_items=[model_item])
    assert res["facts"] == []
    assert facts_all(svc) == []
    # 带 sensitive:write 的令牌则可以落库为 sensitive
    writer = Principal("writer", BASE | {"sensitive:write"})
    res2 = sp(svc, [item], occurred_at="2026-12-10T09:05", p=writer, model_items=[model_item])
    assert res2["facts"] and res2["facts"][0]["sensitivity"] == "sensitive"


def test_material_sensitivity_cannot_be_downgraded_by_model(svc):
    # 材料本身敏感时,模型不输出/输出 normal 也不得降级为 normal
    item = {"type": "event", "statement": "复查结果"}
    model_item = {**item, "sensitivity": "normal"}
    writer = Principal("writer", BASE | {"sensitive:write"})
    res = sp(svc, [item], occurred_at="2026-12-10T09:00", p=writer, model_items=[model_item],
             sensitivity="sensitive")
    assert res["facts"] and res["facts"][0]["sensitivity"] == "sensitive"


def test_complementary_notes_same_topic_not_superseded(svc):
    res1 = sp(svc, [{"type": "note", "statement": "会议纪要:讨论了预算", "topic_key": "weekly"}],
              occurred_at="2026-12-10T09:00")
    res2 = sp(svc, [{"type": "note", "statement": "会议纪要:确认了时间", "topic_key": "weekly"}],
              occurred_at="2026-12-10T09:05")
    f1, f2 = res1["facts"][0]["id"], res2["facts"][0]["id"]
    rows = {int(r["id"]): r for r in facts_all(svc)}
    # 同话题互补信息不得被 supersede
    assert rows[f1]["state"] == "proposed" and rows[f2]["state"] == "proposed"


def test_latest_event_at_wins_regardless_of_received_order(svc):
    newer = sp(svc, [_progress("部署脚本已更新", "2026-12-05T10:00")], occurred_at="2026-12-10T09:00")
    older = sp(svc, [_progress("部署脚本已更新", "2026-12-01T10:00")], occurred_at="2026-12-10T12:00")
    ids = sorted(int(r["id"]) for r in facts_all(svc))
    f_new, f_old = ids[0], ids[-1]
    rows = {int(r["id"]): r for r in facts_all(svc)}
    # 后收到的更早事件,应合并到 event_at 更新的那条,而不是反过来
    assert rows[f_new]["state"] == "proposed"
    assert rows[f_old]["state"] == "merged" and int(rows[f_old]["duplicate_of"]) == f_new


def test_agents_use_reported_completion_time_for_the_same_task(svc):
    agent_b = Principal("agent-b", BASE)

    def status(statement, kind, event_at, occurred_at, agent):
        item = {"type": kind, "statement": statement, "event_at": event_at, "topic_key": "release"}
        model = {"type": kind, "statement": f"发布: {statement}", "report_index": 0,
                 "event_at": "2026-12-09T09:00", "topic_key": "wrong-key"}
        return sp(svc, [item], p=agent, occurred_at=occurred_at, model_items=[model])["facts"][0]

    first = status("测试还没结束", "blocker", "2026-12-03T10:00", "2026-12-10T09:00", A)
    svc.confirm_fact(ADMIN, first["id"])
    latest = status("通过验收并发布", "progress", "2026-12-07T10:00", "2026-12-10T10:00", agent_b)
    late = status("修复了测试", "progress", "2026-12-05T10:00", "2026-12-10T11:00", A)

    assert latest["topic_key"] == "release"
    assert latest["event_at"].startswith("2026-12-07T02:00")
    assert fact_row(svc, first["id"])["state"] == "superseded"
    assert late["state"] == "superseded"
    assert [hit["id"] for hit in svc.query_facts(A)["hits"]] == [latest["id"]]


def test_organizer_processes_full_structured_batch(svc):
    class BatchChat:
        def __init__(self):
            self.sizes = []

        def chat(self, messages):
            statements = [line.removeprefix("[note] ") for line in messages[-1]["content"].splitlines()
                          if line.startswith("[note] ")]
            self.sizes.append(len(statements))
            return ChatReply(json.dumps({"items": [
                {"type": "note", "statement": statement, "report_index": i}
                for i, statement in enumerate(statements)
            ]}))

    items = [{"type": "note", "statement": f"Independent observation {i}"} for i in range(50)]
    report = svc.report(A, items=items)
    chat = BatchChat()
    assert ContextOrganizer(svc, chat).run_once()["organized"] == 1
    assert chat.sizes == [12, 12, 12, 12, 2]
    assert {row["statement"] for row in facts_all(svc)} == {item["statement"] for item in items}
    assert svc.repo.material(report["material_id"])["organize_state"] == "done"


def test_merge_candidates_endpoint_lists_pending(tmp_path):
    store = Store(tmp_path / "e.sqlite3", tmp_path / "a")
    service = MemoryService(store, TZ, now_fn=lambda: NOW)
    svc = service.context
    first = sp(svc, [_progress("完成数据层", "2026-12-01T10:00")], occurred_at="2026-12-10T09:00")
    second = sp(svc, [_progress("完成数据层与权限", "2026-12-02T10:00")], occurred_at="2026-12-10T09:05")
    assert first["facts"] and second["facts"]
    table = {(m, p): fn for m, p, fn in admin_routes(admin=None, service=service)}  # type: ignore[arg-type]
    out = table[("GET", "/context/merge_candidates")](ADMIN, {})
    assert out["items"] and out["items"][0]["similarity"] >= 0.55
    store.close()

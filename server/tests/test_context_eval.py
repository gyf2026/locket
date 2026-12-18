"""合成混合场景评测集:对应设计文档的验收场景。每题有标准答案(应命中的陈述、不应出现的陈述)。

这里只做通过/不通过的回归保护;关键证据排名、误引、字节数等指标由 ctx_metrics 在真实使用中埋点观测,不设阈值。
上报现在异步入材料、由整理器生成事实;测试用回显 items 的假模型在 report 后跑一轮整理。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from locket_server.context import ContextService
from locket_server.context.organizer import ContextOrganizer
from locket_server.llm import ChatReply
from locket_server.store import Principal, Store

TZ = ZoneInfo("Asia/Shanghai")
T0 = datetime(2026, 12, 10, 4, 0, tzinfo=UTC)
BASE = frozenset({f"{c}:{a}" for c in ("work", "commitments", "profile", "memory") for a in ("read", "write")})
AGENT = Principal("kiro", BASE)
OTHER = Principal("claude", BASE)
ADMIN = Principal("admin-agent", BASE | {"admin"})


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
    reg = getattr(svc, "_echo_registry", None)
    if reg is None:
        reg = {}
        svc._echo_registry = reg  # type: ignore[attr-defined]
    return reg


def sp(svc: ContextService, p: Principal, items: list[dict], **kwargs) -> dict:
    """上报并立即整理,返回带 facts 的结果。"""
    res = svc.report(p, items=items, **kwargs)
    mid = res.get("material_id")
    if mid:
        row = svc.repo.one("SELECT body FROM ctx_materials WHERE id = ?", (int(mid),))
        if row is not None:
            _reg(svc)[row["body"]] = items
        ContextOrganizer(svc, EchoChat(_reg(svc))).run_once()
    res["facts"] = svc.repo.q(
        "SELECT f.* FROM ctx_facts f JOIN ctx_evidence e ON e.fact_id = f.id"
        " WHERE e.material_id = ? ORDER BY f.id", (int(mid),)) if mid else []
    return res


def fid_of(res: dict) -> int:
    return int(res["facts"][0]["id"])


@pytest.fixture()
def env(tmp_path):
    clock = {"now": T0}
    svc = ContextService(Store(tmp_path / "e.sqlite3", tmp_path / "a"), TZ, now_fn=lambda: clock["now"])
    return svc, clock


def top_statements(res, n=3):
    return [h["statement"] for h in res["hits"][:n]]


def test_scenario_cross_agent_continuation(env):
    svc, clock = env
    with svc.store._tx() as c:
        a = svc.repo.create_entity(c, kind="project", name="Locket", now=T0, attrs={"repo": "github.com/me/locket"})
        b = svc.repo.create_entity(c, kind="project", name="Locket-Web", now=T0, attrs={"repo": "github.com/me/locket-web"})
    sp(svc, AGENT, [
        {"type": "progress", "statement": "完成数据层与权限", "entities": [{"id": a}]},
        {"type": "blocker", "statement": "评测集还没建", "entities": [{"id": a}]},
        {"type": "next", "statement": "写 resolver", "entities": [{"id": a}]},
        {"type": "progress", "statement": "网页首页改版", "entities": [{"id": b}]},
    ], client="kiro")
    clock["now"] = T0 + timedelta(hours=2)
    sp(svc, OTHER, [{"type": "progress", "statement": "resolver 已完成", "entities": [{"id": a}]}], client="claude")
    h = svc.get_handoff(OTHER, repo="https://github.com/me/locket")
    assert "评测集还没建" in [x["statement"] for x in h["blockers"]]
    progress = [x["statement"] for x in h["recent_progress"]]
    assert progress[0] == "resolver 已完成" and "网页首页改版" not in progress  # 不把别的项目当作当前结果
    assert svc.get_handoff(OTHER, project="Locket-Web")["recent_progress"][0]["statement"] == "网页首页改版"


def test_scenario_latest_confirmed_appointment(env):
    svc, clock = env
    ent = [{"name": "王总", "kind": "person"}]
    f1 = fid_of(sp(svc, AGENT, [{"type": "appointment", "statement": "周三和王总吃饭", "entities": ent,
                                 "topic_key": "dinner", "event_at": "2026-12-01T10:00",
                                 "due_at": "2026-12-09T19:00"}]))
    svc.confirm_fact(ADMIN, f1)
    clock["now"] = T0 + timedelta(days=1)
    f2 = fid_of(sp(svc, AGENT, [{"type": "appointment", "statement": "改到周五和王总吃饭", "entities": ent,
                                 "topic_key": "dinner", "event_at": "2026-12-02T10:00",
                                 "due_at": "2026-12-11T19:00"}]))
    svc.confirm_fact(ADMIN, f2)
    # 当天补录一条更早的旧提议:不得覆盖
    sp(svc, AGENT, [{"type": "appointment", "statement": "周二和王总吃饭(旧提议)", "entities": ent,
                     "topic_key": "dinner", "event_at": "2026-11-20T10:00"}])
    res = svc.query_facts(AGENT, entity="王总", types=["appointment"])
    assert top_statements(res, 1) == ["改到周五和王总吃饭"]
    assert res["hits"][0]["state"] == "confirmed"
    assert all(h["state"] == "proposed" for h in res["hits"][1:])  # 补录旧事未覆盖新决定
    hist = svc.query_facts(AGENT, entity="王总", types=["appointment"], include_closed=True)
    assert len(hist["hits"]) == 3  # 历史可回看,且依据可回查
    assert svc.get_evidence(AGENT, hist["hits"][0]["evidence_ids"][0])["fact_ids"]


def test_scenario_same_name_objects(env):
    svc, _ = env
    with svc.store._tx() as c:
        p1 = svc.repo.create_entity(c, kind="person", name="小李", now=T0, attrs={"relation": "同事"})
        p2 = svc.repo.create_entity(c, kind="person", name="小李", now=T0, attrs={"relation": "房东"})
    sp(svc, AGENT, [{"type": "event", "statement": "小李(同事)评审通过", "entities": [{"id": p1}]}])
    sp(svc, AGENT, [{"type": "event", "statement": "小李(房东)要涨房租", "entities": [{"id": p2}]}])
    res = svc.query_facts(AGENT, entity="小李")
    assert res["resolution"]["status"] == "ambiguous" and res["hits"] == []  # 给出区分信息,不猜
    assert all("relation" in c["attrs"] for c in res["resolution"]["candidates"])
    res = svc.query_facts(AGENT, entity_id=p2)
    assert top_statements(res) == ["小李(房东)要涨房租"]


def test_scenario_preference_and_exception(env):
    svc, _ = env
    f = fid_of(sp(svc, AGENT, [{"type": "preference", "statement": "会议纪要默认用中文,三段式"}]))
    svc.confirm_fact(ADMIN, f)
    sp(svc, AGENT, [{"type": "preference", "statement": "喜欢写英文提交信息"}])  # 仅提议
    res = svc.query_facts(AGENT, types=["preference"])
    assert top_statements(res, 1) == ["会议纪要默认用中文,三段式"]  # 已确认优先于提议
    assert any(h["state"] == "proposed" for h in res["hits"])  # 且提议仍明确标出未确认


def test_scenario_followup_dedup_and_stop(env):
    svc, clock = env
    f = fid_of(sp(svc, AGENT, [{"type": "todo", "statement": "周五前交报价", "due_at": "2026-12-11T18:00"}]))
    seq = svc.list_changes(AGENT)["next_seq"]
    assert svc.list_changes(AGENT, since_seq=seq)["changes"] == []  # 无变化不重复
    clock["now"] = T0 + timedelta(hours=1)
    svc.update_fact(AGENT, f, state="done")
    ch = svc.list_changes(AGENT, since_seq=seq)["changes"]
    assert [c["to"] for c in ch] == ["done"]
    assert svc.query_facts(AGENT, types=["todo"])["hits"] == []  # 已完成不再作为待跟进


def test_scenario_permission_degrade_and_long_history(env):
    svc, _ = env
    for i in range(60):
        sp(svc, AGENT, [{"type": "note", "statement": f"备忘 {i} 项目预算"}], occurred_at=f"2026-12-0{1 + i % 9}T10:00")
    first = svc.query_facts(AGENT, limit=50)
    assert len(first["hits"]) <= 50 and first["has_more"]
    seen = {h["id"] for h in first["hits"]}
    nxt = svc.query_facts(AGENT, limit=50, cursor=first["next_cursor"])
    assert not (seen & {h["id"] for h in nxt["hits"]}) and len(seen) + len(nxt["hits"]) == 60
    no_memory = Principal("limited", frozenset({"work:read"}))
    assert svc.query_facts(no_memory)["hits"] == []
    assert svc.query_facts(no_memory, text="预算")["hits"] == []


def test_scenario_web_correction_syncs_to_mcp_and_records_edits(env):
    svc, _ = env
    web_owner = Principal("web-console", frozenset({"owner"}))
    rep = sp(svc, web_owner, [
        {"type": "appointment", "statement": "周四上午去体检", "entities": ["体检"], "confirmed": True},
    ], source_type="web")
    fid = fid_of(rep)
    assert svc.query_facts(AGENT, entity="体检")["hits"][0]["origin"] == "organizer_inferred"
    svc.update_fact(web_owner, fid, statement="周五上午去体检", reason="改期")
    q = svc.query_facts(AGENT, entity="体检")
    assert top_statements(q, 1) == ["周五上午去体检"]
    edits = svc.get_fact_edits(AGENT, fid)["edits"]
    assert len(edits) == 1 and edits[0]["before"] == "周四上午去体检" and edits[0]["after"] == "周五上午去体检"


def test_scenario_same_name_resolved_after_alias_or_merge(env):
    svc, _ = env
    with svc.store._tx() as c:
        p1 = svc.repo.create_entity(c, kind="person", name="张总", now=T0, attrs={"company": "A"})
        p2 = svc.repo.create_entity(c, kind="person", name="张总", now=T0, attrs={"company": "B"})
    sp(svc, AGENT, [{"type": "event", "statement": "张总(A)确认需求", "entities": [{"id": p1}]}])
    sp(svc, AGENT, [{"type": "event", "statement": "张总(B)发送合同", "entities": [{"id": p2}]}])
    assert svc.query_facts(AGENT, entity="张总")["resolution"]["status"] == "ambiguous"
    svc.confirm_alias(ADMIN, p1, "A公司张总")
    res = svc.query_facts(AGENT, entity="A公司张总")
    assert res["resolution"]["status"] == "resolved" and top_statements(res) == ["张总(A)确认需求"]
    svc.merge_entities(ADMIN, p1, p2)
    merged = svc.query_facts(AGENT, entity="张总")
    assert merged["resolution"]["status"] == "resolved"
    assert len(merged["hits"]) == 2


def test_scenario_technical_verification_separation(env):
    svc, _ = env
    with svc.store._tx() as c:
        proj = svc.repo.create_entity(c, kind="project", name="WinUpdater", now=T0)
    sp(svc, AGENT, [
        {"type": "progress", "statement": "Mac 端检查更新接口返回最新版本信息(已实测)", "entities": [{"id": proj}]},
    ])
    res = svc.query_facts(AGENT, entity="WinUpdater", text="安装并重启")
    assert res["hits"] == [] and any(g["type"] == "no_match" for g in res["gaps"])
    all_hits = svc.query_facts(AGENT, entity="WinUpdater")["hits"]
    assert [h["statement"] for h in all_hits] == ["Mac 端检查更新接口返回最新版本信息(已实测)"]


def test_scenario_sensitive_isolation_across_all_read_paths(env):
    svc, _ = env
    writer = Principal("writer", BASE | {"sensitive:write"})
    rep = sp(svc, writer, [
        {"type": "progress", "statement": "内部合规审计发现项", "sensitivity": "sensitive",
         "entities": [{"name": "SecretProj", "kind": "project"}]},
    ])
    mid = rep["material_id"]
    fid = fid_of(rep)
    assert svc.query_facts(AGENT, entity="SecretProj")["hits"] == []
    assert svc.query_facts(AGENT, entity="SecretProj")["resolution"]["status"] == "unmatched"
    assert svc.resolve_entity(AGENT, "SecretProj")["resolution"]["status"] == "unmatched"
    assert svc.get_handoff(AGENT, project="SecretProj")["gaps"][0]["type"] == "entity_unmatched"
    assert svc.list_changes(AGENT)["changes"] == []
    from locket_server.context import NotFound
    with pytest.raises(NotFound):
        svc.get_evidence(AGENT, mid)
    with pytest.raises(NotFound):
        svc.get_fact_edits(AGENT, fid)
    # 具备 sensitive:read 后可见
    reader = Principal("reader", BASE | {"sensitive:read"})
    assert svc.get_handoff(reader, project="SecretProj")["recent_progress"][0]["id"] == fid


def test_configurable_resolver_weights(tmp_path):
    svc = ContextService(
        Store(tmp_path / "w.sqlite3", tmp_path / "a"), TZ, now_fn=lambda: T0,
        resolver_weights={"source_client": 5.0, "margin": 2.0},
    )
    with svc.store._tx() as c:
        p1 = svc.repo.create_entity(c, kind="person", name="陈工", now=T0)
        p2 = svc.repo.create_entity(c, kind="person", name="陈工", now=T0)
    sp(svc, AGENT, [{"type": "event", "statement": "陈工1", "entities": [{"id": p1}]}], client="kiro")
    sp(svc, AGENT, [{"type": "event", "statement": "陈工2", "entities": [{"id": p2}]}], client="claude")
    res = svc.resolve_entity(AGENT, "陈工", client="kiro")
    assert res["resolution"]["status"] == "resolved" and res["resolution"]["entity"]["id"] == p1


def test_scoped_search_and_complete_pages(env):
    svc, _ = env
    with svc.store._tx() as c:
        a, b = [svc.repo.create_entity(c, kind="project", name=n, now=T0) for n in ("Alpha", "Beta")]
        for i in range(502):
            svc.repo.insert_fact(c, type="progress", statement=f"权限记录{i}", topic_key=str(i),
                                 event_at=T0, due_at=None, received_at=T0, state="confirmed",
                                 origin="agent_reported", sensitivity="normal", supersedes=None,
                                 conflict_of=None, owner_token="kiro", source_client="kiro",
                                 entity_ids=[b if i else a], material_id=None, organized=False, now=T0, actor="kiro")
    assert top_statements(svc.query_facts(AGENT, entity_id=a, text="权限")) == ["权限记录0"]
    for text in ("", "权限", "权限记录"):
        seen, cursor = [], ""
        while True:
            page = svc.query_facts(AGENT, entity_id=b, text=text, limit=50, cursor=cursor)
            seen.extend(h["id"] for h in page["hits"])
            if not page["has_more"]:
                break
            cursor = page["next_cursor"]
            assert cursor and len(seen) <= 501
        assert len(set(seen)) == len(seen) == 501


def test_semantic_limits_apply_inside_permission_boundary(env):
    import numpy as np

    class Encoder:
        name = "fixture"

        def embed(self, texts):
            return [[1., 0.] for _ in texts]

    svc, _ = env
    svc.embedder = Encoder()
    with svc.store._tx() as c:
        for i in range(270):
            fid = svc.repo.insert_fact(c, type="progress", statement=f"事项{i}", topic_key=str(i),
                                       event_at=T0, due_at=None, received_at=T0, state="confirmed",
                                       origin="agent_reported", sensitivity="sensitive" if i else "normal",
                                       supersedes=None, conflict_of=None, owner_token="kiro", source_client="kiro",
                                       entity_ids=[], material_id=None, organized=False, now=T0, actor="kiro")
            vec = np.array([1., 0.] if i else [.6, .8], dtype=np.float32)
            c.execute("INSERT OR REPLACE INTO ctx_vectors(kind,ref_id,dim,vec,model) VALUES('fact',?,2,?,?)",
                      (fid, vec.tobytes(), Encoder.name))
    page = svc.query_facts(AGENT, text="query")
    assert top_statements(page) == ["事项0"] and "semantic_truncated" not in page
    privileged = Principal("all", BASE | {"sensitive:read"})
    assert svc.query_facts(privileged, text="query")["semantic_truncated"]

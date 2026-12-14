"""网页(控制台)使用的上下文接口。上报后由整理模型生成事实。"""

from __future__ import annotations

import json
from zoneinfo import ZoneInfo

import pytest

from locket_server.admin_api import admin_routes
from locket_server.context.organizer import ContextOrganizer
from locket_server.context.service import NotFound
from locket_server.llm import ChatReply
from locket_server.service import MemoryService, PermissionDenied
from locket_server.store import Principal, Store

SH = ZoneInfo("Asia/Shanghai")
OWNER = Principal("console", frozenset({"owner"}))


class _EchoChat:
    def __init__(self, items: list[dict]) -> None:
        self.items = items

    def chat(self, messages, tools=None):  # noqa: ANN001
        return ChatReply(json.dumps({"items": self.items}, ensure_ascii=False))

    def describe(self) -> str:
        return "echo"


@pytest.fixture
def env(tmp_path):
    store = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    svc = MemoryService(store, SH)
    table = {(m, p): fn for m, p, fn in admin_routes(admin=None, service=svc)}  # type: ignore[arg-type]
    yield table, svc
    store.close()


def test_web_flow(env):
    routes, svc = env
    items = [{"type": "appointment", "statement": "周五和王总吃饭", "entities": ["王总"],
              "sensitivity": "sensitive"}]
    rep = routes[("POST", "/context/report")](OWNER, {"items": items})
    assert rep["organize"] == "pending"
    ContextOrganizer(svc.context, _EchoChat(items)).run_once()
    mid = rep["material_id"]
    fid = svc.context.repo.q(
        "SELECT f.id FROM ctx_facts f JOIN ctx_evidence e ON e.fact_id = f.id WHERE e.material_id = ?", (mid,)
    )[0]["id"]
    assert not routes[("GET", "/context/facts")](OWNER, {"filters": '{"type":"decision"}'})["hits"]
    facts = routes[("GET", "/context/facts")](OWNER, {"entity": "王总", "limit": "10", "filters": '{"type":"appointment"}'})
    assert facts["hits"][0]["id"] == fid and facts["hits"][0]["sensitivity"] == "sensitive"  # 网页不折叠,只带标签
    assert routes[("POST", "/context/confirm")](OWNER, {"fact_id": fid})["state"] == "confirmed"
    ev = routes[("GET", "/context/evidence")](OWNER, {"id": str(facts["hits"][0]["evidence_ids"][0])})
    assert "王总" in ev["body"]
    ents = routes[("GET", "/context/entities")](OWNER, {})["entities"]
    assert ents[0]["name"] == "王总"
    routes[("POST", "/context/entity/alias")](OWNER, {"entity_id": ents[0]["id"], "alias": "老王"})
    assert routes[("GET", "/context/facts")](OWNER, {"entity": "老王"})["resolution"]["match"] == "alias"
    routes[("POST", "/context/fact/update")](OWNER, {"fact_id": fid, "sensitivity": "normal"})
    assert "sensitivity" not in routes[("GET", "/context/facts")](OWNER, {"entity": "王总"})["hits"][0]
    assert routes[("GET", "/context/metrics")](OWNER, {})["tools"]["query_facts"]["count"] == 4
    routes[("POST", "/context/fact/delete")](OWNER, {"fact_id": fid})
    assert routes[("GET", "/context/facts")](OWNER, {"entity": "王总"})["hits"] == []


def test_manual_fact_is_readable_by_id_immediately(env):
    routes, svc = env
    create = routes[("POST", "/context/fact")]
    get = routes[("GET", "/context/fact")]
    draft = {"type": "note", "statement": "用户刚写的手记", "sensitivity": "sensitive"}
    with pytest.raises(PermissionDenied):
        create(Principal("agent", frozenset({"memory:write"})), draft)
    created = create(OWNER, draft)
    fid = created["fact_id"]
    fact = get(OWNER, {"fact_id": str(fid)})["fact"]
    assert (fact["statement"], fact["state"], fact["origin"]) == (draft["statement"], "confirmed", "user_stated")
    assert svc.context.repo.material(fact["evidence_ids"][0])["organize_state"] == "done"
    with pytest.raises(NotFound):
        get(Principal("reader", frozenset({"memory:read"})), {"fact_id": fid})
    routes[("POST", "/context/fact/delete")](OWNER, {"fact_id": fid})
    with pytest.raises(NotFound):
        get(OWNER, {"fact_id": fid})

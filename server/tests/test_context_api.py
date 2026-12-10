"""网页(控制台)使用的上下文接口。"""

from __future__ import annotations

from zoneinfo import ZoneInfo

import pytest

from locket_server.admin_api import admin_routes
from locket_server.service import MemoryService
from locket_server.store import Principal, Store

SH = ZoneInfo("Asia/Shanghai")
OWNER = Principal("console", frozenset({"owner"}))


@pytest.fixture
def routes(tmp_path):
    store = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    svc = MemoryService(store, SH)
    table = {(m, p): fn for m, p, fn in admin_routes(admin=None, service=svc)}  # type: ignore[arg-type]
    yield table
    store.close()


def test_web_flow(routes):
    rep = routes[("POST", "/context/report")](OWNER, {"items": [
        {"type": "appointment", "statement": "周五和王总吃饭", "entities": ["王总"], "sensitivity": "sensitive"}]})
    fid = rep["items"][0]["fact_id"]
    facts = routes[("GET", "/context/facts")](OWNER, {"entity": "王总", "limit": "10"})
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
    assert routes[("GET", "/context/metrics")](OWNER, {})["tools"]["query_facts"]["count"] == 3
    routes[("POST", "/context/fact/delete")](OWNER, {"fact_id": fid})
    assert routes[("GET", "/context/facts")](OWNER, {"entity": "王总"})["hits"] == []

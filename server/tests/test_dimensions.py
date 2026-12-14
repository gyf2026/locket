from contextlib import closing
from datetime import UTC, datetime, timedelta
import json

import pytest
from mcp import Client

from locket_server import input_dimensions as dims
from locket_server.context.organizer import ContextOrganizer
from locket_server.dimension_inference import infer
from locket_server.inputs import Inputs
from locket_server.llm import ChatReply
from locket_server.mcp_server import build_mcp
from locket_server.service import MemoryService, InvalidInput
from locket_server.store import Store, Principal

NOW = datetime(2026, 1, 1, tzinfo=UTC)
OWNER = Principal("local", frozenset({"owner"}))
READER = Principal("agent", frozenset({"read", "write"}))
TEXT = "在上海讨论预算"
HINT = {"inferred_subject": "预算"}
BAD = {"inferred_place": "北京", "state": "confirmed", "private": "上海"}


class Chat:
    def chat(self, messages, tools=None):
        self.messages = messages
        return ChatReply(json.dumps({"dimensions": {**HINT, **BAD}, "items": [
            {"type": "event", "statement": TEXT, "snippet": TEXT, "dimensions": {**HINT, **BAD}}
        ]}))

    def describe(self):
        return "test/model"


@pytest.fixture
def service(tmp_path):
    with closing(Store(tmp_path / "db", tmp_path / "audio")) as store:
        yield MemoryService(store, UTC)


def seed(store):
    src = store.ensure_source("desktop", "mic")
    segment = store.add_segment(src, None, NOW, NOW, "zh", TEXT, "me")
    store.add_segment(src, None, NOW + timedelta(hours=1), NOW + timedelta(hours=2), "en", "later")
    memory = store.add_memory(src, "summary", TEXT, created_at=NOW)
    return segment, memory


async def test_transcript_memory_and_facts(service):
    store = service.store
    segment, memory = seed(store)
    for target, key in (("segment", segment), ("memory", memory)):
        assert infer(store, Chat(), target, key) == HINT
    assert len(service.search_memory(OWNER, filters=HINT)) == 2
    result, = service.search_memory(OWNER, filters={"language": "zh", **HINT})
    assert result["id"] == f"s:{segment}"
    assert result["dimensions"] == {"speaker": "me", "language": "zh", "source_kind": "mic", **HINT}
    summary, = service.search_memory(OWNER, filters={"kind": "summary", **HINT})
    assert summary["id"] == f"m:{memory}"
    assert not service.search_memory(OWNER, query="预算", alternatives=["later"], filters={"language": "fr"})
    with pytest.raises(InvalidInput):
        service.search_memory(OWNER, filters={"path": "secret"})
    service.context.report(READER, text=TEXT)
    chat = Chat()
    assert ContextOrganizer(service.context, chat).run_once()["organized"] == 1
    assert "inferred_subject" in chat.messages[0]["content"]
    async with Client(build_mcp(service, store.verify_token, READER)) as client:
        async def read(tool, filters):
            response = await client.call_tool(tool, {"limit": 1, "filters": filters})
            assert not response.is_error, response.content
            return response.structured_content
        page = await read("search_transcript", {"language": "zh", **HINT})
        assert page["items"][0]["id"] == result["id"]
        assert page["available_dimensions"]["language"] == "text"
        facts = await read("query_facts", {"type": "event", **HINT})
        fact, = facts["hits"]
        assert "inferred_place" not in fact["dimensions"] and "_inference" not in fact["dimensions"]
        assert not (await read("query_facts", {"inferred_place": "北京"}))["hits"]
    with store._tx() as c:
        c.execute("UPDATE ctx_facts SET sensitivity='sensitive' WHERE id=?", (fact["id"],))
    assert not service.context.query_facts(Principal("limited", frozenset({"memory:read"})), filters=HINT)["hits"]
    with store._tx() as c:
        c.execute("INSERT INTO ctx_transcript_readings VALUES(?,?)", (segment, "更正"))
        c.execute("UPDATE ctx_facts SET statement='修订' WHERE id=?", (fact["id"],))
        c.execute("DELETE FROM memories WHERE id=?", (memory,))
    for table in ("segment_dimensions", "memory_dimensions", "fact_dimensions"):
        assert not store._query(f"SELECT * FROM {table}")


def test_common_date_extension_and_stale_write(service, monkeypatch):
    store = service.store
    segment, memory = seed(store)
    monkeypatch.setitem(dims.COMMON, "review_day", "date")
    with store._tx() as c:
        for kind, key in (("segment", segment), ("memory", memory)):
            dims.save(c, key, {"review_day": "2026-01-01"}, kind)
    assert len(service.search_memory(OWNER, filters={"review_day": {"lt": "2026-02-01"}})) == 2
    with pytest.raises(InvalidInput):
        service.search_memory(OWNER, filters={"review_day": {"gte": "2026-02-31"}})

    class Changed(Chat):
        def chat(self, messages):
            with store._tx() as c:
                c.execute("UPDATE segments SET text='新内容' WHERE id=?", (segment,))
            return super().chat(messages)
    with pytest.raises(ValueError, match="已变化"):
        infer(store, Changed(), "segment", segment)
    assert not service.search_memory(OWNER, filters=HINT)


def test_image_confirmation_only(service, tmp_path):
    store = service.store
    folder = tmp_path / "photos"
    folder.mkdir()
    (folder / "private.jpg").write_bytes(b"\xff\xd8\xffprivate")
    x = Inputs(store)
    root = x.register(folder)
    p = store.verify_token(store.add_token("reader", ["read"]))
    x.grant(root, p.token_id, ["summary"])
    x.scan(root)
    x.process()
    item, = x.list_events(p)["items"]
    chat = Chat()
    with pytest.raises(ValueError):
        infer(store, chat, "image", item["id"])
    event = x.annotate(item["id"], TEXT)
    assert infer(store, chat, "image", event) == HINT
    assert chat.messages[1]["content"] == TEXT
    assert len(x.list_events(p, filters=HINT)["items"]) == 1
    x.annotate(event, "修订")
    assert not x.list_events(p, filters=HINT)["items"]


def test_model_registration_and_builtin_agent(service, monkeypatch):
    from locket_server import agent, dimension_inference
    from locket_server.llm import FakeChatClient, ToolCall
    monkeypatch.setattr(dims, "INFERRED", dims.INFERRED.copy())
    dims.register("inferred_product", model_hint="产品名")
    with pytest.raises(ValueError):
        dims.register("state", model_hint="状态")
    assert "inferred_product" in dimension_inference.instruction()
    segment, _ = seed(service.store)
    field = {"inferred_product": "预算"}
    responses = FakeChatClient([ChatReply(json.dumps({"dimensions": field}))])
    assert infer(service.store, responses, "segment", segment) == field
    chat = FakeChatClient([ChatReply(None, [ToolCall("lookup", "search_memory", {"filters": field})]), "done"])
    agent.MemoryAgent(service, OWNER, chat).ask("查询")
    tool, = [t["function"] for t in chat.requests[0]["tools"] if t["function"]["name"] == "search_memory"]
    assert "inferred_product" in tool["parameters"]["properties"]["filters"]["properties"]
    result, = json.loads(chat.requests[1]["messages"][-1]["content"])["items"]
    assert result["id"] == f"s:{segment}"


def test_disable_before_and_during_inference(service, tmp_path):
    store = service.store
    x = Inputs(store)
    folder = tmp_path / "pictures"
    folder.mkdir()
    (folder / "sample.jpg").write_bytes(b"\xff\xd8\xffexample")
    root = x.register(folder)
    x.scan(root)
    x.process()
    event = x.annotate(store._query("SELECT id FROM input_events")[0][0], TEXT)
    chat = Chat()
    with pytest.raises(ValueError, match="停用"):
        infer(store, chat, "image", event, enabled=lambda: False)
    assert not hasattr(chat, "messages")
    with pytest.raises(ValueError, match="变化"):
        infer(store, chat, "image", event, enabled=iter([True, False]).__next__)
    assert not store._query("SELECT 1 FROM input_dimensions WHERE name='_inference'")

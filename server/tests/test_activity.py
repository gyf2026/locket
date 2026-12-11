"""活动记录(需求 22):log_activity、find_activity、get_timeline、修改活动、SKILL.md。"""

import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from mcp import Client

from locket_server.mcp_server import build_mcp
from locket_server.service import InvalidInput, MemoryService, PermissionDenied
from locket_server.store import Principal, Store

NOW = datetime(2026, 12, 4, 6, 0, tzinfo=UTC)  # 上海 14:00
KIRO = Principal("kiro", frozenset({"read", "write"}))
CODEX = Principal("codex", frozenset({"read", "write"}))
SKILL = Path(__file__).resolve().parents[2] / "skills" / "locket" / "SKILL.md"


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


@pytest.fixture
def service(store: Store) -> MemoryService:
    return MemoryService(store, ZoneInfo("Asia/Shanghai"), now_fn=lambda: NOW)


def test_log_activity(service: MemoryService) -> None:
    out = service.log_activity(
        KIRO, "给 Locket 加了记忆修改功能", title="记忆修改", where="~/code/locket(分支 main)",
        next_steps=["写活动记录", "推送前问用户"], started="2026-12-04T13:00", topics=["Locket"],
    )  # fmt: skip
    item = service.get_items(KIRO, [out["id"]])[0]
    assert item["kind"] == "activity" and item["source"] == "kiro" and item["title"] == "记忆修改"
    assert item["details"] == {"where": "~/code/locket(分支 main)", "next": ["写活动记录", "推送前问用户"]}
    assert item["time"] == "2026-12-04T13:00:00+08:00" and item["ended"] == "2026-12-04T14:00:00+08:00"
    assert item["text"] == "给 Locket 加了记忆修改功能\n位置:~/code/locket(分支 main)\n下一步:写活动记录;推送前问用户"
    assert item["body"] == "给 Locket 加了记忆修改功能"
    assert service.search_memory(KIRO, "code/locket")[0]["id"] == out["id"]  # 位置也能检索到


def test_english_labels(service: MemoryService) -> None:
    out = service.log_activity(KIRO, "Reviewed the pull request", where="github.com/acme/app/pull/7", next_steps=["merge"])
    assert service.get_items(KIRO, [out["id"]])[0]["text"] == (
        "Reviewed the pull request\nWhere: github.com/acme/app/pull/7\nNext: merge"
    )


def test_log_activity_validates(service: MemoryService) -> None:
    with pytest.raises(PermissionDenied):
        service.log_activity(Principal("r", frozenset({"read"})), "x")
    with pytest.raises(InvalidInput):
        service.log_activity(KIRO, " ")
    with pytest.raises(InvalidInput):
        service.log_activity(KIRO, "x", started="2026-12-04T15:00", ended="2026-12-04T14:00")
    with pytest.raises(InvalidInput):
        service.log_activity(KIRO, "x", where="长" * 501)


def test_find_activity_by_client_and_query(service: MemoryService) -> None:
    service.log_activity(KIRO, "调试手机录音", started="2026-12-03T10:00")
    service.log_activity(CODEX, "重构存储层", started="2026-12-03T11:00")
    service.add_observation(KIRO, "用户在调试手机录音")  # 观察不是活动
    assert [a["source"] for a in service.find_activity(KIRO)] == ["codex", "kiro"]  # 从新到旧
    assert [a["text"] for a in service.find_activity(KIRO, client="kiro")] == ["调试手机录音"]
    assert [a["source"] for a in service.find_activity(KIRO, "手机录音")] == ["kiro"]
    assert service.find_activity(KIRO, since="2026-12-03T10:30") == service.find_activity(KIRO, client="codex")


def test_timeline_and_day(service: MemoryService, store: Store) -> None:
    src = store.ensure_source("locket", "system")
    at = datetime(2026, 12, 4, 1, 0, tzinfo=UTC)  # 上海 09:00
    store.add_memory(src, "conversation", "早会", covers_from=at, covers_to=at + timedelta(minutes=30))
    service.log_activity(KIRO, "写代码", started="2026-12-04T10:00", ended="2026-12-04T12:00")
    service.log_activity(KIRO, "昨天的事", started="2026-12-03T10:00")
    timeline = service.get_timeline(KIRO, "2026-12-04")
    assert [(i["kind"], i["text"]) for i in timeline["items"]] == [("conversation", "早会"), ("activity", "写代码")]
    assert [a["text"] for a in service.get_day(KIRO, "2026-12-04")["activities"]] == ["写代码"]


def test_update_activity_fields(service: MemoryService) -> None:
    out = service.log_activity(KIRO, "写文档", where="docs/README.md", next_steps=["校对"])
    updated = service.update_memory(KIRO, out["id"], where="docs/GUIDE.md", next_steps=[])
    assert updated["details"] == {"where": "docs/GUIDE.md"}
    assert updated["text"] == "写文档\n位置:docs/GUIDE.md"
    with pytest.raises(InvalidInput):
        service.update_memory(KIRO, out["id"], decisions=["活动没有决定"])


async def test_mcp_activity_tools(service: MemoryService, store: Store) -> None:
    mcp = build_mcp(service, store.verify_token, KIRO)
    async with Client(mcp) as client:
        r = await client.call_tool("report", {"items": [
            {"type": "progress", "statement": "接入 Locket (~/proj)", "entities": [{"name": "Locket", "kind": "project"}]},
        ]})
        assert not r.is_error, r.content
        reported = r.structured_content
        assert reported["organize"] == "pending"
        material = service.context.repo.material(reported["material_id"])
        assert "接入 Locket (~/proj)" in material["body"]
        found = await client.call_tool("query_facts", {"entity": "Locket"})
        assert found.structured_content["hits"] == []
        changes = await client.call_tool("list_changes", {"since_seq": 0})
        assert changes.structured_content["changes"] == []


def test_skill_file() -> None:
    """SKILL.md 符合 Agent Skills 格式,提到的工具都真实存在。"""
    text = SKILL.read_text(encoding="utf-8")
    head = re.match(r"---\n(.*?)\n---\n", text, re.S)
    assert head, "缺少 YAML 头"
    fields = dict(line.split(": ", 1) for line in head.group(1).splitlines() if ": " in line)
    assert fields["name"] == SKILL.parent.name == "locket"
    assert 0 < len(fields["description"]) <= 1024
    for tool in ("report", "query_facts", "resolve_entity", "get_evidence", "get_handoff", "list_changes",
                 "update_fact", "confirm_fact", "delete_fact", "search_transcript"):
        assert f"`{tool}`" in text

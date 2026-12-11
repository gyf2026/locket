from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from locket_server.service import InvalidInput, MemoryService, PermissionDenied, parse_user_time
from locket_server.store import Principal, Store

SH = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 11, 24, 10, 0, tzinfo=UTC)  # 上海 18:00
READER = Principal("cursor", frozenset({"read"}))
WRITER = Principal("claude", frozenset({"read", "write"}))
DELETER = Principal("claude", frozenset({"read", "write", "delete"}))
WRITE_ONLY = Principal("device", frozenset({"write"}))


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


@pytest.fixture
def svc(store: Store) -> MemoryService:
    return MemoryService(store, SH, status_fn=lambda: {"serve": {"running": True}}, now_fn=lambda: NOW)


def add_seg(store: Store, text: str, at: datetime) -> int:
    src = store.ensure_source("desk", "device")
    return store.add_segment(src, None, at, at + timedelta(seconds=3), "zh", text)


# --- 范围检查 ---


@pytest.mark.parametrize(
    ("method", "kwargs"),
    [
        ("get_current_context", {}),
        ("search_memory", {"query": "x"}),
        ("get_profile", {}),
        ("get_status", {}),
        ("list_sources", {}),
    ],
)
def test_read_tools_need_read_scope(svc: MemoryService, method: str, kwargs: dict) -> None:
    with pytest.raises(PermissionDenied, match="read"):
        getattr(svc, method)(WRITE_ONLY, **kwargs)
    getattr(svc, method)(READER, **kwargs)


def test_write_tools_need_write_scope(svc: MemoryService) -> None:
    with pytest.raises(PermissionDenied, match="write"):
        svc.add_observation(READER, "用户喜欢咖啡")
    with pytest.raises(PermissionDenied, match="delete"):
        svc.forget(WRITER, ["m:1"])  # 写入不包含删除(需求 25.2)


# --- 读取 ---


def test_current_context_includes_recent_and_profile(svc: MemoryService, store: Store) -> None:
    add_seg(store, "很久以前", NOW - timedelta(hours=3))
    add_seg(store, "刚才说的话", NOW - timedelta(minutes=5))
    sys_src = store.ensure_source("locket", "system")
    store.add_memory(sys_src, "profile", "- 在做 Locket", created_at=NOW - timedelta(days=1))
    ctx = svc.get_current_context(READER, minutes=30)
    assert [i["text"] for i in ctx["items"]] == ["刚才说的话"]
    assert ctx["items"][0]["time"].startswith("2026-11-24T17:55")  # 用户时区
    assert ctx["profile"] == "- 在做 Locket"
    assert ctx["timezone"] == "Asia/Shanghai"


def test_current_context_minutes_bounded(svc: MemoryService) -> None:
    with pytest.raises(InvalidInput):
        svc.get_current_context(READER, minutes=0)
    with pytest.raises(InvalidInput):
        svc.get_current_context(READER, minutes=60 * 24 * 8)


def test_find_activity_project_prefers_structured_membership_over_mentions(svc: MemoryService) -> None:
    web = svc.report_work_progress(
        WRITER, "Verified the production browser build.", project="Recorder Web",
        repo="https://git.example.test/acme/recorder-web",
    )
    svc.report_work_progress(
        WRITER, "Verified installation; Recorder Web was not part of this test.", project="Desktop Sync",
        repo="https://git.example.test/acme/desktop-sync",
    )
    legacy = svc.log_activity(WRITER, "Recorder Web documentation checks passed.")
    found = svc.find_activity_page(READER, project="Recorder Web", limit=10)
    assert {item["id"] for item in found["items"]} == {web["memory_id"], legacy["id"]}


def test_search_with_local_dates(svc: MemoryService, store: Store) -> None:
    add_seg(store, "昨天的预算讨论", datetime(2026, 11, 23, 15, 0, tzinfo=SH))
    add_seg(store, "今天的预算讨论", datetime(2026, 11, 24, 9, 0, tzinfo=SH))
    hits = svc.search_memory(READER, "预算", since="2026-11-24")
    assert [h["text"] for h in hits] == ["今天的预算讨论"]
    hits = svc.search_memory(READER, "预算", until="2026-11-24T00:00")
    assert [h["text"] for h in hits] == ["昨天的预算讨论"]


def test_search_validates(svc: MemoryService) -> None:
    with pytest.raises(InvalidInput):
        svc.search_memory(READER, "   ")
    with pytest.raises(InvalidInput):
        svc.search_memory(READER, "x", since="昨天")
    assert svc.search_memory(READER, "x", limit=1000) == []  # 上限被截断而不是报错


def test_profile_omits_unreviewed_agent_observations(svc: MemoryService, store: Store) -> None:
    sys_src = store.ensure_source("locket", "system")
    store.add_memory(sys_src, "profile", "旧", created_at=NOW - timedelta(days=2))
    store.add_memory(sys_src, "profile", "新", created_at=NOW - timedelta(days=1))
    svc.add_observation(WRITER, "用户是左撇子", kind="profile")
    p = svc.get_profile(READER)
    assert p["profile"] == "新"
    assert p["agent_notes"] == []
    observations = store.pending_profile_observations(NOW)
    assert [(o["statement"], o["source"]) for o in observations] == [("用户是左撇子", "claude")]


def test_status_passthrough(svc: MemoryService) -> None:
    assert svc.get_status(READER) == {"serve": {"running": True}}


def test_list_sources(svc: MemoryService, store: Store) -> None:
    add_seg(store, "x", NOW)
    names = [s["name"] for s in svc.list_sources(READER)]
    assert names == ["desk"]


# --- 写入 ---


def test_observation_source_comes_from_token(svc: MemoryService, store: Store) -> None:
    mid = svc.add_observation(WRITER, "用户今天很累", confidence=0.7)
    item = store.get_items([mid])[0]
    assert item.source == "claude" and item.source_kind == "agent"
    assert item.confidence == 0.7


@pytest.mark.parametrize(
    "kwargs",
    [{"text": ""}, {"text": "x" * 5000}, {"text": "x", "kind": "summary"}, {"text": "x", "confidence": 2}],
)
def test_observation_validation(svc: MemoryService, kwargs: dict) -> None:
    with pytest.raises(InvalidInput):
        svc.add_observation(WRITER, **kwargs)


def test_agent_name_cannot_collide_with_device(svc: MemoryService, store: Store) -> None:
    store.ensure_source("claude", "device")
    with pytest.raises(InvalidInput):
        svc.add_observation(WRITER, "x")


def test_forget(svc: MemoryService, store: Store) -> None:
    sid = add_seg(store, "要删的", NOW)
    with pytest.raises(PermissionDenied, match="delete:any"):
        svc.forget(DELETER, [f"s:{sid}"])
    own_mid = svc.add_observation(DELETER, "自己写的观察")
    assert svc.forget(DELETER, [own_mid]) == {"segments": 0, "memories": 1}
    admin_deleter = Principal("mgr", frozenset({"admin", "delete:any"}))
    assert svc.forget(admin_deleter, [f"s:{sid}"]) == {"segments": 1, "memories": 0}
    with pytest.raises(InvalidInput):
        svc.forget(DELETER, ["bogus"])
    with pytest.raises(InvalidInput):
        svc.forget(DELETER, [])


def test_parse_user_time() -> None:
    assert parse_user_time("2026-11-24", SH) == datetime(2026, 11, 24, tzinfo=SH)
    assert parse_user_time("2026-11-24T08:00:00Z", SH) == datetime(2026, 11, 24, 8, tzinfo=UTC)
    assert parse_user_time(None, SH) is None


def test_device_transcript_source_filters_before_pagination(svc: MemoryService, store: Store) -> None:
    desk = store.ensure_source("desk", "device")
    laptop = store.ensure_source("laptop", "device")
    for index in range(201):
        start = NOW + timedelta(seconds=index)
        store.add_segment(desk, None, start, start + timedelta(seconds=1), "zh", f"Desk {index}")
    target = NOW - timedelta(days=1)
    direct_id = store.add_segment(laptop, None, target, target + timedelta(seconds=1), "zh", "Laptop only")
    shared_id = store.add_segment(desk, None, target, target + timedelta(seconds=1), "zh", "Both devices")
    store.merge_heard_by([shared_id], ["laptop"])

    assert svc.latest_transcript_date(READER, "laptop") == {"date": "2026-11-23"}
    page = svc.transcript_page(READER, "2026-11-23", "2026-11-25", source="laptop")
    assert [item["id"] for item in page["items"]] == [f"s:{direct_id}", f"s:{shared_id}"]
    assert page["has_more"] is False
    assert svc.get_days(READER, "2026-11", source="laptop")["days"] == {
        "2026-11-23": {"memories": 0, "segments": 2},
    }

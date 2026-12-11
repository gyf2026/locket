"""v11 细粒度权限矩阵、删除隔离、看板鉴权与提示词测试。"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from locket_server.config import Config, load_config
from locket_server.connect import agent_prompt
from locket_server.dashboard import dashboard_router
from locket_server.service import InvalidInput, MemoryService, PermissionDenied
from locket_server.status import build_status
from locket_server.store import Principal, Store

SH = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)  # 上海 18:00


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


@pytest.fixture
def svc(store: Store) -> MemoryService:
    return MemoryService(store, SH, status_fn=lambda: {"serve": {"running": True}}, now_fn=lambda: NOW)


def seed_all_categories(store: Store, svc: MemoryService) -> dict[str, Any]:
    dev_src = store.ensure_source("desk", "device")
    sys_src = store.ensure_source("locket", "system")
    t_recent = NOW - timedelta(minutes=5)
    seg_id = store.add_segment(dev_src, None, t_recent, t_recent + timedelta(seconds=3), "zh", "刚说的原始转写")
    sum_id = store.add_memory(
        sys_src,
        "summary",
        "上午讨论了发布计划\n决定: 周五上线\n我的待办: 补全单测",
        created_at=t_recent,
        covers_from=t_recent - timedelta(minutes=10),
        covers_to=t_recent + timedelta(seconds=10),
        title="发布计划",
        source_ids=[dev_src],
        details={"decisions": ["周五上线"], "my_todos": ["补全单测"]},
        tags={"topic": ["发布"], "person": ["老王"]},
    )
    obs_id = store.add_memory(sys_src, "observation", "用户最近很忙", created_at=t_recent)
    prof_id = store.add_memory(sys_src, "profile", "长期画像文本", created_at=t_recent)
    writer = Principal("claude-code", frozenset({"profile:write", "work:write"}))
    upd = svc.report_work_progress(
        writer,
        project="Locket",
        repo="git@github.com:u/locket.git",
        summary="完成了权限模块重构",
        stage="implementing",
        occurred_at=t_recent,
    )
    fact_res = store.upsert_profile_fact(
        category="preference", fact_key="lang", statement="代码讨论用中文",
        source_name=writer.name, is_owner=True, now=NOW,
    )
    return {
        "seg": f"s:{seg_id}",
        "summary": f"m:{sum_id}",
        "observation": f"m:{obs_id}",
        "profile_mem": f"m:{prof_id}",
        "work_update_id": upd["update_id"],
        "work_mem": upd["memory_id"],
        "fact_id": fact_res["fact"]["id"],
    }


def test_category_read_isolation(store: Store, svc: MemoryService) -> None:
    ids = seed_all_categories(store, svc)

    p_profile = Principal("p-reader", frozenset({"profile:read"}))
    prof = svc.get_profile(p_profile)
    assert prof["profile"] == "长期画像文本"
    assert len(prof["facts"]) == 1
    assert svc.search_memory(p_profile, kind="profile", query="画像")
    for fn, args in [
        (svc.list_projects, ()),
        (svc.list_commitments, ()),
        (svc.get_day, ()),
        (svc.get_timeline, ()),
        (svc.list_tags, ("topic",)),
        (svc.transcript_page, ("2026-12-07T00:00", "2026-12-08T00:00")),
        (svc.get_conversation, (ids["summary"],)),
    ]:
        with pytest.raises(PermissionDenied, match="read"):
            fn(p_profile, *args)
    with pytest.raises(PermissionDenied, match="read"):
        svc.search_memory(p_profile, query="发布", kind="summary")
    ctx_prof = svc.get_current_context(p_profile, minutes=30)
    assert ctx_prof["profile"] == "长期画像文本"
    assert {i["kind"] for i in ctx_prof["items"]} == {"profile"}

    p_work = Principal("w-reader", frozenset({"work:read"}))
    assert len(svc.list_projects(p_work)) == 1
    assert svc.get_project_state(p_work, "locket")["project"]["stage"] == "implementing"
    assert len(svc.find_activity(p_work, project="locket")) == 1
    day_w = svc.get_day(p_work, "2026-12-07")
    assert len(day_w["activities"]) == 1
    assert day_w["summaries"] == [] and day_w["conversations"] == [] and day_w["observations"] == []
    assert day_w["utterances"] == {}
    tl_w = svc.get_timeline(p_work, "2026-12-07")
    assert [i["kind"] for i in tl_w["items"]] == ["activity"]
    assert all(i["kind"] == "activity" for i in svc.search_memory(p_work, query="权限"))
    with pytest.raises(PermissionDenied, match="read"):
        svc.get_profile(p_work)
    with pytest.raises(PermissionDenied, match="read"):
        svc.list_commitments(p_work)

    p_comm = Principal("c-reader", frozenset({"commitments:read"}))
    assert len(svc.list_commitments(p_comm)["items"]) == 2
    with pytest.raises(PermissionDenied, match="read"):
        svc.search_memory(p_comm, query="发布")

    p_mem = Principal("m-reader", frozenset({"memory:read"}))
    assert "发布" in {t["name"] for t in svc.list_tags(p_mem, "topic")}
    between_m = svc.list_between(p_mem, "2026-12-07T00:00", "2026-12-08T00:00")
    assert {i["kind"] for i in between_m} <= {"summary", "conversation", "observation"}
    assert svc.memory_history(p_mem, ids["summary"]) == []
    assert svc.preview_delete_range(p_mem, "2026-12-07", "2026-12-08")["counts"]["segments"] == 1
    day_m = svc.get_day(p_mem, "2026-12-07")
    assert len(day_m["summaries"]) == 1 and day_m["activities"] == []
    # memory:read 不再隐式授予 transcript:read；读取原始转写或交谈原话需显式授予 transcript:read
    with pytest.raises(PermissionDenied, match="transcript:read"):
        svc.get_conversation(p_mem, ids["summary"])
    with pytest.raises(PermissionDenied, match="transcript:read"):
        svc.transcript_page(p_mem, "2026-12-07T00:00", "2026-12-08T00:00")

    p_mem_trans = Principal("mt-reader", frozenset({"memory:read", "transcript:read"}))
    conv_m = svc.get_conversation(p_mem_trans, ids["summary"])
    assert conv_m["memory"]["id"] == ids["summary"] and len(conv_m["transcript"]) == 1
    assert len(svc.transcript_page(p_mem_trans, "2026-12-07T00:00", "2026-12-08T00:00")["items"]) == 1

    # 无 transcript:read 的令牌不得读取转写
    with pytest.raises(PermissionDenied, match="transcript:read"):
        svc.transcript_page(p_work, "2026-12-07T00:00", "2026-12-08T00:00")

    p_trans = Principal("t-reader", frozenset({"transcript:read"}))
    assert len(svc.transcript_page(p_trans, "2026-12-07T00:00", "2026-12-08T00:00")["items"]) == 1
    with pytest.raises(PermissionDenied, match="memory:read"):
        svc.get_conversation(p_trans, ids["summary"])


def test_status_and_sources_allow_any_read_or_admin(store: Store, svc: MemoryService) -> None:
    seed_all_categories(store, svc)
    assert svc.get_status(Principal("w", frozenset({"work:read"}))) == {"serve": {"running": True}}
    assert svc.get_status(Principal("a", frozenset({"admin"}))) == {"serve": {"running": True}}
    assert len(svc.list_sources(Principal("w", frozenset({"work:read"})))) >= 1
    with pytest.raises(PermissionDenied, match="read"):
        svc.get_status(Principal("wo", frozenset({"work:write"})))


def test_category_write_isolation_and_future_clock_guard(store: Store, svc: MemoryService) -> None:
    ids = seed_all_categories(store, svc)
    work_only = Principal("codex", frozenset({"work:read", "work:write"}))
    prof_only = Principal("prof", frozenset({"profile:read", "profile:write"}))
    mem_only = Principal("mem", frozenset({"memory:read", "memory:write"}))

    with pytest.raises(PermissionDenied, match="profile:write"):
        svc.add_observation(work_only, "喜欢深色模式", kind="profile")
    with pytest.raises(PermissionDenied, match="memory:write"):
        svc.add_observation(work_only, "今天开会", kind="observation")
    with pytest.raises(PermissionDenied, match="work:write"):
        svc.log_activity(mem_only, "写代码")
    with pytest.raises(PermissionDenied, match="commitments:write"):
        svc.set_commitment_done(work_only, ids["summary"], "decisions", "k", True)
    with pytest.raises(PermissionDenied, match="transcript:write"):
        svc.keep_audio(work_only, [ids["seg"]], True)

    # update_memory / batch_tag 按目标条目类型检查对应 *:write
    with pytest.raises(PermissionDenied, match="memory:write"):
        svc.update_memory(work_only, ids["summary"], title="改标题", reason="测试")
    with pytest.raises(PermissionDenied, match="work:write"):
        svc.update_memory(mem_only, ids["work_mem"], where="~/new", reason="测试")
    with pytest.raises(PermissionDenied, match="profile:write"):
        svc.update_memory(mem_only, ids["profile_mem"], text="改画像", reason="测试")
    with pytest.raises(PermissionDenied, match="work:write"):
        svc.batch_tag(mem_only, [ids["work_mem"]], add_topics=["tag1"])

    updated_act = svc.update_memory(work_only, ids["work_mem"], where="~/locket-v2", reason="更新位置")
    assert updated_act["details"]["where"] == "~/locket-v2"

    # 未来时间防线 (> now + 5min 拒绝; <= now + 5min 允许)
    with pytest.raises(InvalidInput, match="5 分钟"):
        svc.report_work_progress(work_only, summary="未来进展", occurred_at=NOW + timedelta(minutes=6))
    ok_skew = svc.report_work_progress(work_only, summary="略超前进展", occurred_at=NOW + timedelta(minutes=4))
    assert ok_skew["status"] == "created"

    with pytest.raises(InvalidInput, match="5 分钟"):
        svc.report_user_profile(
            prof_only,
            [{"category": "preference", "statement": "未来偏好", "observed_at": NOW + timedelta(minutes=10)}],
        )


def test_delete_own_vs_admin_delete_any(store: Store, svc: MemoryService) -> None:
    ids = seed_all_categories(store, svc)
    claude_own = Principal("claude-code", frozenset({"work:read", "work:write", "profile:write", "delete:own"}))
    other_own = Principal("codex", frozenset({"work:read", "work:write", "delete:own"}))
    admin_any = Principal("ops", frozenset({"admin", "delete:any"}))

    # delete:own 不能删别人创建的 work_update / profile_fact / segment
    with pytest.raises(PermissionDenied, match="delete:any"):
        svc.delete_work_update(other_own, ids["work_update_id"])
    with pytest.raises(PermissionDenied, match="delete:any"):
        svc.delete_profile_fact(other_own, ids["fact_id"])
    with pytest.raises(PermissionDenied, match="delete:any"):
        svc.forget(claude_own, [ids["seg"]])
    with pytest.raises(PermissionDenied, match="delete:any"):
        svc.delete_range(claude_own, "2026-12-07", "2026-12-08")

    # delete:own 可以删自己的
    assert svc.delete_work_update(claude_own, ids["work_update_id"])["deleted"] == 1
    assert svc.delete_profile_fact(claude_own, ids["fact_id"])["deleted"] == 1

    # admin + delete:any 可以跨来源删除与按范围删除
    upd2 = svc.report_work_progress(other_own, project="Locket", summary="codex 提交", occurred_at=NOW)
    assert svc.delete_work_update(admin_any, upd2["update_id"])["deleted"] == 1
    assert svc.forget(admin_any, [ids["seg"]])["segments"] == 1


def test_get_my_permissions_requires_no_read_scope(store: Store, svc: MemoryService) -> None:
    store.upsert_sync_config("bot", sync_on_turn=True, sync_scheduled=True, schedule_times=["12:00", "20:00"])
    p = Principal("bot", frozenset({"work:write"}))
    perms = svc.get_my_permissions(p)
    assert perms["principal"] == "bot"
    assert perms["categories"]["work"] == {"read": False, "write": True}
    assert perms["sync_policy"]["sync_on_turn"] is True
    assert perms["sync_policy"]["schedule_times"] == ["12:00", "20:00"]


def test_dashboard_accepts_any_read_scope_and_filters_items(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("locket_server.status.in_container", lambda: False)
    cfg: Config = load_config()
    store = Store(cfg.db_path, cfg.audio_dir)
    try:
        svc = MemoryService(store, SH, now_fn=lambda: NOW)
        seed_all_categories(store, svc)
        app = FastAPI()
        app.include_router(dashboard_router(store, svc, lambda: build_status(store, cfg)))
        client = TestClient(app, client=("192.168.1.50", 5000))

        work_token = store.add_token("codex", ["work:read"])
        write_token = store.add_token("writer", ["work:write"])
        assert client.get(f"/api/status?token={write_token}").status_code == 401
        assert client.get("/api/status", headers={"Authorization": f"Bearer {work_token}"}).status_code == 200
        mem_resp = client.get("/api/memories", headers={"Authorization": f"Bearer {work_token}"})
        assert mem_resp.status_code == 200
        assert {i["kind"] for i in mem_resp.json()["items"]} == {"activity"}
    finally:
        store.close()


def test_agent_prompt_granular_scopes_and_sync_policy() -> None:
    p = agent_prompt(
        ["work:read", "work:write", "profile:write", "delete:own"],
        sync_policy={
            "sync_on_turn": True,
            "sync_scheduled": True,
            "schedule_times": ["12:00", "18:00"],
            "sync_profile_auto": True,
        },
        timezone="Asia/Shanghai",
    )
    assert "Asia/Shanghai" in p["en"] and "Asia/Shanghai" in p["zh"]
    assert "get_my_permissions" in p["en"] and "get_handoff" in p["en"]
    assert "report" in p["en"] and "event_at" in p["en"]
    assert "query_facts" in p["en"] and "the pending action" in p["en"]
    assert "12:00, 18:00" in p["en"]
    assert "delete:own" in p["en"]
    assert "get_conversation" not in p["en"]

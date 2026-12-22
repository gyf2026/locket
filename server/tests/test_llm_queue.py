"""Tests for concurrent LLM task queue (max 3), async launch, and pause/resume/cancel controls."""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from locket_server.admin import OWNER, AdminService
from locket_server.app import Runtime, build_runtime, create_app
from locket_server.asr import FakeASR
from locket_server.config import load_config
from locket_server.llm import ChatReply, FakeChatClient
from locket_server.llm_queue import LLMTaskQueue, TaskCancelled
from locket_server.timeutil import utcnow


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("locket_server.status.in_container", lambda: False)
    monkeypatch.setattr("locket_server.app.in_container", lambda: False)
    yield


def test_queue_caps_concurrency_at_three_and_runs_fifo() -> None:
    q = LLMTaskQueue(max_concurrency=3)
    lock = threading.Lock()
    active = 0
    max_active = 0
    started: list[str] = []
    release = threading.Event()
    three_running = threading.Event()

    def make_fn(name: str):
        def _fn(ctrl):
            nonlocal active, max_active
            with lock:
                active += 1
                max_active = max(max_active, active)
                started.append(name)
                if active == 3:
                    three_running.set()
            try:
                release.wait(5)
                ctrl.checkpoint()
                return name
            finally:
                with lock:
                    active -= 1

        return _fn

    tasks = [q.submit("reorganize_memory", f"t{i}", make_fn(f"t{i}"), conflicts={f"k{i}"}) for i in range(5)]
    assert all(t is not None for t in tasks)
    assert three_running.wait(5)
    snap = q.snapshot()
    assert snap["max_concurrency"] == 3
    assert snap["running"] == 3
    assert snap["queued"] == 2
    assert max_active == 3

    release.set()
    results = [q.wait(t.id, timeout=5) for t in tasks if t is not None]
    assert results == [f"t{i}" for i in range(5)]
    assert max_active == 3
    q.shutdown()


def test_pause_mid_flight_releases_slot_and_cancel_works() -> None:
    q = LLMTaskQueue(max_concurrency=1)
    t1_at_gate = threading.Event()
    t1_gate = threading.Event()
    t2_ran = threading.Event()

    def fn1(ctrl):
        t1_at_gate.set()
        t1_gate.wait(5)
        ctrl.checkpoint()
        return "done-1"

    def fn2(ctrl):
        t2_ran.set()
        return "done-2"

    t1 = q.submit("a", "first", fn1, conflicts={"a"})
    t2 = q.submit("b", "second", fn2, conflicts={"b"})
    assert t1 is not None and t2 is not None
    assert t1_at_gate.wait(5)
    q.pause_task(t1.id)
    t1_gate.set()
    # t1 pauses at checkpoint and releases slot so t2 can run immediately.
    assert t2_ran.wait(5)
    assert q.wait(t2.id, timeout=5) == "done-2"

    # Resume t1 and verify it finishes.
    q.resume_task(t1.id)
    assert q.wait(t1.id, timeout=5) == "done-1"

    # Cancel a queued task while all_paused.
    q.pause_all()
    t3 = q.submit("c", "third", lambda _c: "done-3", conflicts={"c"})
    assert t3 is not None
    assert q.snapshot()["all_paused"] is True
    q.cancel_task(t3.id)
    with pytest.raises(TaskCancelled):
        q.wait(t3.id, timeout=2)
    q.shutdown()


def test_cancel_all_and_pause_resume_all_endpoints() -> None:
    release = threading.Event()
    in_chat = threading.Event()

    class BlockingChat(FakeChatClient):
        def chat(self, messages, tools=None):  # noqa: ANN001, ANN201
            in_chat.set()
            release.wait(5)
            return ChatReply(json.dumps({"title": "测试", "summary": "内容", "topics": [], "people": [], "keywords": []}, ensure_ascii=False))

    rt = build_runtime(load_config(), asr=FakeASR(), chat=BlockingChat())
    rt.admin = AdminService(rt.store, rt)
    try:
        src = rt.store.ensure_source("macos", "device")
        now = utcnow()
        rt.store.add_segment(src, None, now - timedelta(minutes=20), now - timedelta(minutes=19), "zh", "第一段测试录音")
        from locket_server.context.organizer import ContextOrganizer
        from test_context_organizer import A, FakeChat

        rt.context_organizer = ContextOrganizer(rt.service.context, FakeChat({"items": []}))
        rt.service.context.report(A, text="一条材料")

        client = TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 1))
        h = {"X-Locket-Admin": "1"}

        # Remote without auth is rejected.
        remote = TestClient(create_app(rt), base_url="http://example.com", client=("203.0.113.9", 1))
        assert remote.post("/api/admin/organize/queue/pause", json={"all": True}, headers=h).status_code in (401, 403)

        # Async launches return immediately and run concurrently across domains.
        r1 = client.post("/api/admin/organize", json={"scope": "transcripts", "async": True}, headers=h)
        assert r1.status_code == 200
        assert r1.json()["queued"] is True
        assert in_chat.wait(5)

        r2 = client.post("/api/admin/organize", json={"scope": "materials", "async": True}, headers=h)
        assert r2.status_code == 200
        assert r2.json()["queued"] is True

        status = client.get("/api/admin/organize").json()
        assert status["queue"]["max_concurrency"] == 3
        assert len(status["queue"]["items"]) >= 2

        # Pause all, then resume all, then cancel all.
        rp = client.post("/api/admin/organize/queue/pause", json={"all": True}, headers=h)
        assert rp.status_code == 200 and rp.json()["queue"]["all_paused"] is True

        rr = client.post("/api/admin/organize/queue/resume", json={"all": True}, headers=h)
        assert rr.status_code == 200 and rr.json()["queue"]["all_paused"] is False

        rc = client.post("/api/admin/organize/queue/cancel", json={"all": True}, headers=h)
        assert rc.status_code == 200
        release.set()

        # Unknown task id returns 400.
        assert client.post("/api/admin/organize/queue/pause", json={"id": "q-999999"}, headers=h).status_code == 400
        assert client.post("/api/admin/organize/queue/resume", json={"id": "q-999999"}, headers=h).status_code == 400
        assert client.post("/api/admin/organize/queue/cancel", json={"id": "q-999999"}, headers=h).status_code == 400

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if client.get("/api/admin/organize").json()["queue"]["running"] == 0:
                break
            time.sleep(0.05)
        assert client.get("/api/admin/organize").json()["queue"]["running"] == 0
    finally:
        rt.llm_queue.shutdown()
        rt.store.close()


def test_wait_accepts_task_object_after_recent_eviction() -> None:
    q = LLMTaskQueue(max_concurrency=3)
    gate = threading.Event()
    slow = q.submit("slow", "slow", lambda _c: (gate.wait(5), "slow-ok")[1], conflicts={"slow"})
    fast_tasks = [q.submit("fast", f"f{i}", lambda _c, i=i: f"f-{i}", conflicts={f"f{i}"}) for i in range(12)]
    assert slow is not None and all(t is not None for t in fast_tasks)
    for idx, t in enumerate(fast_tasks):
        assert q.wait(t, timeout=5) == f"f-{idx}"
    gate.set()
    assert q.wait(slow, timeout=5) == "slow-ok"
    # Even if an early fast task was evicted from _recent, passing the LLMTask object still succeeds.
    assert q.wait(fast_tasks[0], timeout=1) == "f-0"
    q.shutdown()


def test_resume_single_task_after_pause_all_keeps_others_paused() -> None:
    q = LLMTaskQueue(max_concurrency=3)
    q.pause_all()
    t1 = q.submit("a", "task-1", lambda _c: "ok-1", conflicts={"a"})
    t2 = q.submit("b", "task-2", lambda _c: "ok-2", conflicts={"b"})
    assert t1 is not None and t2 is not None
    assert t1.status == "paused" and t2.status == "paused"

    q.resume_task(t1.id)
    assert q.wait(t1, timeout=5) == "ok-1"
    snap = q.snapshot()
    assert snap["all_paused"] is False
    t2_snap = next(item for item in snap["items"] if item["id"] == t2.id)
    assert t2_snap["status"] == "paused"

    q.resume_task(t2.id)
    assert q.wait(t2, timeout=5) == "ok-2"
    q.shutdown()


def test_exclusive_task_not_starved_by_later_submissions() -> None:
    q = LLMTaskQueue(max_concurrency=2)
    order: list[str] = []
    order_lock = threading.Lock()
    a_started = threading.Event()
    a_release = threading.Event()

    def fn_a(_c):
        a_started.set()
        a_release.wait(5)
        with order_lock:
            order.append("a")
        return "a"

    def record(name: str):
        def _fn(_c):
            with order_lock:
                order.append(name)
            return name

        return _fn

    ta = q.submit("a", "a", fn_a, conflicts={"a"})
    assert ta is not None and a_started.wait(5)
    t_ex = q.submit("rebuild", "rebuild", record("exclusive"), exclusive=True)
    tb = q.submit("b", "b", record("b"), conflicts={"b"})
    assert t_ex is not None and tb is not None
    # Give dispatcher a moment: b must NOT jump ahead of t_ex while ta is running.
    time.sleep(0.05)
    assert order == []
    a_release.set()
    assert q.wait(ta, timeout=5) == "a"
    assert q.wait(t_ex, timeout=5) == "exclusive"
    assert q.wait(tb, timeout=5) == "b"
    assert order == ["a", "exclusive", "b"]
    q.shutdown()


def test_cancel_running_summary_does_not_pollute_organize_health() -> None:
    in_chat = threading.Event()
    release = threading.Event()

    class BlockingChat(FakeChatClient):
        def chat(self, messages, tools=None):  # noqa: ANN001, ANN201
            in_chat.set()
            release.wait(5)
            return ChatReply(json.dumps({"title": "测试", "summary": "内容"}, ensure_ascii=False))

    rt = build_runtime(load_config(), asr=FakeASR(), chat=BlockingChat())
    try:
        src = rt.store.ensure_source("macos", "device")
        now = utcnow()
        rt.store.add_segment(src, None, now - timedelta(minutes=20), now - timedelta(minutes=19), "zh", "第一段测试录音")
        task = rt.llm_queue.submit(
            "transcripts",
            "整理录音转写",
            lambda ctrl: rt.summarizer.organize_now(now, control=ctrl),
            conflicts={"transcripts"},
        )
        assert task is not None and in_chat.wait(5)
        rt.llm_queue.cancel_task(task.id)
        release.set()
        with pytest.raises(TaskCancelled):
            rt.llm_queue.wait(task, timeout=5)
        health = rt.store.get_status().get("organize_health", {}).get("value", {})
        assert health.get("error") is None
    finally:
        rt.llm_queue.shutdown()
        rt.store.close()


def test_concurrent_fallback_and_single_detect_limits_probe() -> None:
    import httpx
    from locket_server.llm import FallbackChatClient, LLMError, OpenAICompatClient

    probe_count = 0
    probe_lock = threading.Lock()
    fb_active = 0
    fb_max_active = 0
    fb_lock = threading.Lock()
    fb_gate = threading.Barrier(3, timeout=5)

    def primary_handler(request: httpx.Request) -> httpx.Response:
        nonlocal probe_count
        if request.url.path.endswith("/models"):
            with probe_lock:
                probe_count += 1
            time.sleep(0.05)
            return httpx.Response(200, json={"data": [{"id": "primary-m", "context_length": 64000}]})
        return httpx.Response(503, text="primary overloaded")

    def fallback_handler(request: httpx.Request) -> httpx.Response:
        nonlocal fb_active, fb_max_active
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "fallback-m", "context_length": 32000}]})
        with fb_lock:
            fb_active += 1
            fb_max_active = max(fb_max_active, fb_active)
        try:
            fb_gate.wait()
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok-from-fb"}}]})
        finally:
            with fb_lock:
                fb_active -= 1

    primary = OpenAICompatClient(
        "http://primary.local/v1", "primary-m", client=httpx.Client(transport=httpx.MockTransport(primary_handler)),
    )
    fallback = OpenAICompatClient(
        "http://fallback.local/v1", "fallback-m", client=httpx.Client(transport=httpx.MockTransport(fallback_handler)),
    )
    client = FallbackChatClient(primary, fallback)
    try:
        q = LLMTaskQueue(max_concurrency=3)
        # Concurrent detect_limits() probes primary only once.
        probe_tasks = [q.submit("p", f"p{i}", lambda _c: client.effective_context_window(), conflicts={f"p{i}"}) for i in range(3)]
        assert [q.wait(t, timeout=5) for t in probe_tasks if t is not None] == [64000, 64000, 64000]
        assert probe_count == 1

        # Concurrent chat calls fall back simultaneously without blocking each other.
        chat_tasks = [
            q.submit("c", f"c{i}", lambda _c: client.chat([{"role": "user", "content": "hi"}]), conflicts={f"c{i}"})
            for i in range(3)
        ]
        replies = [q.wait(t, timeout=5) for t in chat_tasks if t is not None]
        assert all(r.used_fallback and r.content == "ok-from-fb" and r.serving_model == "fallback-m" for r in replies)
        assert fb_max_active == 3
        q.shutdown()
    finally:
        client.close()


def test_hotswap_close_waits_for_inflight_and_falls_back_after_close() -> None:
    import httpx
    from locket_server.llm import FallbackChatClient, LLMError, OpenAICompatClient

    entered = threading.Event()
    release = threading.Event()

    class TrackingClient(httpx.Client):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.closed_at_count = 0

        def close(self) -> None:
            self.closed_at_count += 1
            super().close()

    def slow_handler(_request: httpx.Request) -> httpx.Response:
        entered.set()
        release.wait(5)
        return httpx.Response(200, json={"choices": [{"message": {"content": "inflight-ok"}}]})

    http_client = TrackingClient(transport=httpx.MockTransport(slow_handler))
    c = OpenAICompatClient("http://primary.local/v1", "m1", client=http_client)
    c._owns_client = True
    result_box: list[object] = []

    def worker() -> None:
        try:
            result_box.append(c.chat([{"role": "user", "content": "hi"}]))
        except BaseException as exc:  # noqa: BLE001
            result_box.append(exc)

    th = threading.Thread(target=worker)
    th.start()
    assert entered.wait(5)
    # Hot-swap closes while request is still in flight; client must stay open until request ends.
    c.close()
    assert http_client.closed_at_count == 0
    # New requests after close raise LLMError (not RuntimeError), allowing FallbackChatClient to recover.
    with pytest.raises(LLMError):
        c.chat([{"role": "user", "content": "after"}])
    release.set()
    th.join(5)
    assert len(result_box) == 1 and getattr(result_box[0], "content", None) == "inflight-ok"
    assert http_client.closed_at_count == 1

    # FallbackChatClient cleanly recovers when primary has been closed.
    fb = FakeChatClient(["recovered"])
    wrapped = FallbackChatClient(c, fb)
    reply = wrapped.chat([{"role": "user", "content": "hi"}])
    assert reply.used_fallback and reply.content == "recovered"


def test_shutdown_unblocks_wait_while_worker_blocked() -> None:
    q = LLMTaskQueue(max_concurrency=2)
    entered = threading.Event()
    release = threading.Event()
    outcome: list[BaseException | object] = []

    def blocked(_c):
        entered.set()
        release.wait(10)
        return "done"

    task = q.submit("materials", "slow-llm", blocked, conflicts={"materials"})
    assert task is not None
    assert entered.wait(5)

    def waiter() -> None:
        try:
            outcome.append(q.wait(task, timeout=30))
        except BaseException as exc:  # noqa: BLE001
            outcome.append(exc)

    th = threading.Thread(target=waiter)
    th.start()
    time.sleep(0.05)
    t0 = time.monotonic()
    q.shutdown()
    try:
        th.join(timeout=2.0)
        elapsed = time.monotonic() - t0
        assert not th.is_alive(), "wait() stayed blocked after shutdown()"
        assert elapsed < 1.0
        assert len(outcome) == 1 and isinstance(outcome[0], TaskCancelled)
    finally:
        release.set()


async def test_app_shutdown_bounded_when_task_hangs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import asyncio
    from types import SimpleNamespace
    from locket_server import app as app_mod
    from locket_server.store import Store

    monkeypatch.setattr(app_mod, "SHUTDOWN_TASKS_TIMEOUT_S", 0.2)
    monkeypatch.setattr(app_mod, "SHUTDOWN_STEP_TIMEOUT_S", 0.2)
    store = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    closed = False
    orig_close = store.close

    def tracking_close() -> None:
        nonlocal closed
        closed = True
        orig_close()

    store.close = tracking_close  # type: ignore[method-assign]

    hang_release = asyncio.Event()

    async def shielded_hang() -> None:
        fut = asyncio.create_task(hang_release.wait())
        try:
            await asyncio.shield(fut)
        except asyncio.CancelledError:
            await fut

    stuck = asyncio.create_task(shielded_hang(), name="stuck-context")
    fake_rt = SimpleNamespace(
        sources=None,
        admin=SimpleNamespace(preparation=None),
        updater=None,
        ingest=SimpleNamespace(shutdown=lambda _timeout: None),
        store=store,
    )
    t0 = time.monotonic()
    try:
        await app_mod._shutdown(fake_rt, [], [stuck])  # type: ignore[arg-type]
        elapsed = time.monotonic() - t0
        assert elapsed < 1.5
        assert closed is True
    finally:
        hang_release.set()
        await asyncio.gather(stuck, return_exceptions=True)

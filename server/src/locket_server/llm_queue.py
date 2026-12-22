"""Thread-safe bounded-concurrency queue for LLM organization tasks."""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

from .timeutil import to_iso, utcnow

log = logging.getLogger(__name__)

DEFAULT_MAX_CONCURRENCY = 3
RECENT_TERMINAL_LIMIT = 8
RECENT_TERMINAL_TTL_S = 300.0
ACTIVE_STATUSES = frozenset({"queued", "running", "paused", "cancelling"})
TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})


class TaskCancelled(Exception):
    """Raised cooperatively when a queued, paused, or running LLM task is cancelled."""


class TaskControl:
    """Cooperative pause/cancel/progress handle passed to running LLM tasks."""

    def __init__(self, queue: LLMTaskQueue, task: LLMTask) -> None:
        self._queue = queue
        self._task = task

    def is_cancelled(self) -> bool:
        with self._queue._lock:
            return self._task.cancelled or self._queue._shutdown

    def is_paused(self) -> bool:
        with self._queue._lock:
            return self._task.paused or self._queue.all_paused

    def set_progress(self, detail: str) -> None:
        with self._queue._lock:
            self._task.detail = str(detail or "")[:160]
        self._queue._notify_change()

    def checkpoint(self) -> None:
        q = self._queue
        t = self._task
        paused_here = False
        resumed_here = False
        with q._cond:
            if t.cancelled or q._shutdown:
                raise TaskCancelled("任务已取消")
            if not (t.paused or q.all_paused):
                return
            # Release the running concurrency slot so unpaused queued work can proceed.
            was_running = t.status == "running"
            if was_running:
                q._running_count = max(0, q._running_count - 1)
            t.status = "paused"
            paused_here = True
            q._dispatch_locked()
            q._cond.notify_all()
            while True:
                if t.cancelled or q._shutdown:
                    raise TaskCancelled("任务已取消")
                if not t.paused and not q.all_paused and q._can_resume_locked(t):
                    t.status = "running"
                    q._running_count += 1
                    resumed_here = True
                    q._cond.notify_all()
                    break
                if paused_here:
                    q._cond.release()
                    try:
                        q._notify_change()
                    finally:
                        q._cond.acquire()
                    paused_here = False
                q._cond.wait(timeout=0.5)
        if resumed_here:
            q._notify_change()


@dataclass
class LLMTask:
    id: str
    kind: str
    label: str
    fn: Callable[[TaskControl], Any]
    conflicts: frozenset[str] = frozenset()
    exclusive: bool = False
    target: str | None = None
    trigger: str = "manual"
    dedupe_active_key: str | None = None
    status: str = "queued"
    paused: bool = False
    cancelled: bool = False
    in_worker: bool = False
    created_at: str = field(default_factory=lambda: to_iso(utcnow()))
    started_at: str | None = None
    finished_at: str | None = None
    finished_mono: float | None = None
    detail: str = ""
    error: str | None = None
    done_event: threading.Event = field(default_factory=threading.Event)
    result: Any = None
    exception: BaseException | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "label": self.label,
            "target": self.target,
            "trigger": self.trigger,
            "status": self.status,
            "paused": self.paused,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "detail": self.detail or None,
            "error": self.error,
        }


class LLMTaskQueue:
    """Schedules LLM jobs with bounded concurrency (default 3) and FIFO overflow."""

    def __init__(self, max_concurrency: int = DEFAULT_MAX_CONCURRENCY) -> None:
        self.max_concurrency = max(1, int(max_concurrency))
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._seq = 0
        self._tasks: dict[str, LLMTask] = {}
        self._queue: deque[str] = deque()
        self._recent: deque[str] = deque()
        self._running_count = 0
        self._active_workers = 0
        self.all_paused = False
        self._shutdown = False
        self._on_change: Callable[[], None] | None = None

    def set_on_change(self, cb: Callable[[], None] | None) -> None:
        with self._lock:
            self._on_change = cb

    def _notify_change(self) -> None:
        cb = self._on_change
        if cb is not None:
            try:
                cb()
            except Exception:  # noqa: BLE001
                log.debug("LLMTaskQueue on_change callback failed", exc_info=True)

    def _conflicts_with_active_worker_locked(self, task: LLMTask, *, exclude_id: str | None = None) -> bool:
        for other in self._tasks.values():
            if other.id == exclude_id or not other.in_worker:
                continue
            if other.exclusive or task.exclusive:
                return True
            if task.conflicts and other.conflicts and (task.conflicts & other.conflicts):
                return True
        return False

    def _can_resume_locked(self, task: LLMTask) -> bool:
        if self._shutdown or self.all_paused or task.paused or task.cancelled:
            return False
        if self._running_count >= self.max_concurrency:
            return False
        if self._conflicts_with_active_worker_locked(task, exclude_id=task.id):
            return False
        return True

    def _can_dispatch_locked(self, task: LLMTask) -> bool:
        if self._shutdown or self.all_paused or task.paused or task.cancelled:
            return False
        if self._running_count >= self.max_concurrency:
            return False
        if task.exclusive and self._active_workers > 0:
            return False
        if self._conflicts_with_active_worker_locked(task):
            return False
        return True

    def _dispatch_locked(self) -> list[LLMTask]:
        dispatched: list[LLMTask] = []
        if self._shutdown or self.all_paused:
            return dispatched
        if self._running_count >= self.max_concurrency:
            return dispatched
        remaining: deque[str] = deque()
        while self._queue and self._running_count < self.max_concurrency:
            tid = self._queue.popleft()
            task = self._tasks.get(tid)
            if task is None or task.status != "queued":
                continue
            if task.cancelled:
                self._finish_locked(task, status="cancelled")
                continue
            if self._can_dispatch_locked(task):
                task.status = "running"
                task.in_worker = True
                task.started_at = to_iso(utcnow())
                self._running_count += 1
                self._active_workers += 1
                dispatched.append(task)
            elif task.exclusive:
                # Preserve FIFO barrier so newer tasks cannot starve an exclusive rebuild.
                remaining.append(tid)
                remaining.extend(self._queue)
                self._queue.clear()
                break
            else:
                remaining.append(tid)
        if remaining:
            self._queue.extendleft(reversed(remaining))
        for task in dispatched:
            thread = threading.Thread(
                target=self._run_worker,
                args=(task,),
                name=f"locket-llm-{task.id}",
                daemon=True,
            )
            thread.start()
        return dispatched

    def _finish_locked(self, task: LLMTask, *, status: str, error: str | None = None) -> None:
        task.status = status
        task.error = error
        task.finished_at = to_iso(utcnow())
        task.finished_mono = time.monotonic()
        self._recent.appendleft(task.id)
        self._prune_recent_locked(task.finished_mono)
        task.done_event.set()

    def _prune_recent_locked(self, now_mono: float) -> None:
        kept: deque[str] = deque()
        for tid in self._recent:
            t = self._tasks.get(tid)
            if t is None or t.finished_mono is None:
                continue
            if now_mono - t.finished_mono > RECENT_TERMINAL_TTL_S or len(kept) >= RECENT_TERMINAL_LIMIT:
                self._tasks.pop(tid, None)
                continue
            kept.append(tid)
        self._recent = kept

    def _run_worker(self, task: LLMTask) -> None:
        control = TaskControl(self, task)
        result: Any = None
        err: BaseException | None = None
        status = "completed"
        err_msg: str | None = None
        try:
            control.checkpoint()
            result = task.fn(control)
            if control.is_cancelled():
                status = "cancelled"
        except TaskCancelled:
            status = "cancelled"
            err = TaskCancelled("任务已取消")
        except BaseException as exc:  # noqa: BLE001
            if control.is_cancelled():
                status = "cancelled"
                err = TaskCancelled("任务已取消")
            else:
                status = "failed"
                err = exc
                err_msg = str(exc)[:200] or type(exc).__name__
        finally:
            with self._cond:
                was_running = task.status in ("running", "cancelling")
                if was_running:
                    self._running_count = max(0, self._running_count - 1)
                task.in_worker = False
                self._active_workers = max(0, self._active_workers - 1)
                task.result = result
                task.exception = err
                self._finish_locked(task, status=status, error=err_msg)
                self._dispatch_locked()
                self._cond.notify_all()
            self._notify_change()

    def submit(
        self,
        kind: str,
        label: str,
        fn: Callable[[TaskControl], Any],
        *,
        conflicts: frozenset[str] | set[str] = frozenset(),
        exclusive: bool = False,
        target: str | None = None,
        trigger: str = "manual",
        dedupe_active_key: str | None = None,
    ) -> LLMTask | None:
        """Enqueue a task. Returns None if shutdown or matching active dedupe_active_key exists."""
        with self._cond:
            if self._shutdown:
                return None
            if dedupe_active_key:
                for existing in self._tasks.values():
                    if existing.dedupe_active_key == dedupe_active_key and existing.status in ACTIVE_STATUSES:
                        return None
            self._seq += 1
            tid = f"q-{self._seq}"
            task = LLMTask(
                id=tid,
                kind=kind,
                label=label,
                fn=fn,
                conflicts=frozenset(conflicts),
                exclusive=exclusive,
                target=target,
                trigger=trigger,
                dedupe_active_key=dedupe_active_key,
                status="paused" if self.all_paused else "queued",
                paused=self.all_paused,
            )
            self._tasks[tid] = task
            self._queue.append(tid)
            self._dispatch_locked()
            self._cond.notify_all()
        self._notify_change()
        return task

    def wait(self, task_or_id: LLMTask | str, timeout: float | None = None) -> Any:
        if isinstance(task_or_id, LLMTask):
            task = task_or_id
        else:
            with self._lock:
                task = self._tasks.get(task_or_id)
            if task is None:
                raise KeyError(f"Unknown task: {task_or_id}")
        with self._cond:
            finished = self._cond.wait_for(
                lambda: task.done_event.is_set() or (self._shutdown and task.cancelled),
                timeout=timeout,
            )
            shutting_down = self._shutdown and task.cancelled and not task.done_event.is_set()
        if not finished:
            raise TimeoutError(f"Task {task.id} timed out")
        if shutting_down:
            raise TaskCancelled("服务正在停止")
        if task.status == "cancelled":
            raise TaskCancelled(task.error or "任务已取消")
        if task.exception is not None:
            raise task.exception
        return task.result

    def pause_task(self, task_id: str) -> dict[str, Any] | None:
        with self._cond:
            task = self._tasks.get(task_id)
            if task is None:
                return None
            if task.status in TERMINAL_STATUSES:
                return task.to_dict()
            task.paused = True
            if task.status == "queued":
                task.status = "paused"
            self._cond.notify_all()
            out = task.to_dict()
        self._notify_change()
        return out

    def resume_task(self, task_id: str) -> dict[str, Any] | None:
        with self._cond:
            task = self._tasks.get(task_id)
            if task is None:
                return None
            if task.status in TERMINAL_STATUSES:
                return task.to_dict()
            # Clear global pause so this specific task can run while other paused tasks stay paused.
            if self.all_paused:
                self.all_paused = False
            task.paused = False
            if task.status == "paused" and not task.in_worker:
                task.status = "queued"
                if task.id not in self._queue:
                    self._queue.append(task.id)
            self._dispatch_locked()
            self._cond.notify_all()
            out = task.to_dict()
        self._notify_change()
        return out

    def cancel_task(self, task_id: str) -> dict[str, Any] | None:
        with self._cond:
            task = self._tasks.get(task_id)
            if task is None:
                return None
            if task.status in TERMINAL_STATUSES:
                return task.to_dict()
            task.cancelled = True
            task.paused = False
            if not task.in_worker:
                try:
                    self._queue.remove(task.id)
                except ValueError:
                    pass
                self._finish_locked(task, status="cancelled")
            elif task.status == "running":
                task.status = "cancelling"
            self._dispatch_locked()
            self._cond.notify_all()
            out = task.to_dict()
        self._notify_change()
        return out

    def pause_all(self) -> dict[str, Any]:
        with self._cond:
            self.all_paused = True
            for task in self._tasks.values():
                if task.status in ACTIVE_STATUSES:
                    task.paused = True
                    if task.status == "queued":
                        task.status = "paused"
            self._cond.notify_all()
            snap = self._snapshot_locked()
        self._notify_change()
        return snap

    def resume_all(self) -> dict[str, Any]:
        with self._cond:
            self.all_paused = False
            for task in self._tasks.values():
                if task.status in ACTIVE_STATUSES and not task.cancelled:
                    task.paused = False
                    if task.status == "paused" and not task.in_worker:
                        task.status = "queued"
                        if task.id not in self._queue:
                            self._queue.append(task.id)
            self._dispatch_locked()
            self._cond.notify_all()
            snap = self._snapshot_locked()
        self._notify_change()
        return snap

    def cancel_all(self) -> dict[str, Any]:
        with self._cond:
            to_finish: list[LLMTask] = []
            for task in list(self._tasks.values()):
                if task.status not in ACTIVE_STATUSES:
                    continue
                task.cancelled = True
                task.paused = False
                if not task.in_worker:
                    to_finish.append(task)
                elif task.status == "running":
                    task.status = "cancelling"
            self._queue.clear()
            for task in to_finish:
                self._finish_locked(task, status="cancelled")
            self._cond.notify_all()
            snap = self._snapshot_locked()
        self._notify_change()
        return snap

    def has_active(self, conflict: str | None = None) -> bool:
        with self._lock:
            for task in self._tasks.values():
                if task.status not in ACTIVE_STATUSES:
                    continue
                if conflict is None or conflict in task.conflicts or task.exclusive:
                    return True
            return False

    def _snapshot_locked(self) -> dict[str, Any]:
        self._prune_recent_locked(time.monotonic())
        active_order = {"running": 0, "cancelling": 1, "paused": 2, "queued": 3}
        active = sorted(
            (t for t in self._tasks.values() if t.status in ACTIVE_STATUSES),
            key=lambda t: (active_order.get(t.status, 9), int(t.id[2:]) if t.id[2:].isdigit() else 0),
        )
        recent = [self._tasks[tid] for tid in self._recent if tid in self._tasks and self._tasks[tid].status in TERMINAL_STATUSES]
        running = sum(1 for t in active if t.status in ("running", "cancelling"))
        queued = sum(1 for t in active if t.status == "queued")
        paused = sum(1 for t in active if t.status == "paused")
        return {
            "max_concurrency": self.max_concurrency,
            "running": running,
            "queued": queued,
            "paused": paused,
            "all_paused": self.all_paused,
            "items": [t.to_dict() for t in [*active, *recent]],
        }

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self._snapshot_locked()

    def shutdown(self) -> None:
        with self._cond:
            self._shutdown = True
            self.all_paused = False
            for task in list(self._tasks.values()):
                if task.status in ACTIVE_STATUSES:
                    task.cancelled = True
                    task.paused = False
                    if not task.in_worker:
                        self._finish_locked(task, status="cancelled")
                    elif task.status == "running":
                        task.status = "cancelling"
            self._queue.clear()
            self._cond.notify_all()

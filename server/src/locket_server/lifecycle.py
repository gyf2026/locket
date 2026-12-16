"""Thread-safe lazy lifecycle wrapper with single-flight loading and deferred release."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Generic, TypeVar

log = logging.getLogger(__name__)
T = TypeVar("T")


class ResourceUnavailable(RuntimeError):
    """Raised when a lazy resource is disabled or invalidated during loading."""


@dataclass
class _Flight:
    gen: int
    done: bool = False
    error: BaseException | None = None


def _dispose(instance: object) -> None:
    for name in ("close", "release"):
        fn = getattr(instance, name, None)
        if callable(fn):
            try:
                fn()
            except Exception:  # noqa: BLE001 - best-effort cleanup during release
                log.warning("释放资源 %s 失败", type(instance).__name__, exc_info=True)
            return


class LazyResource(Generic[T]):
    """Manage single-flight lazy creation, active refcounts, and generation-safe release."""

    def __init__(self, factory: Callable[[], T] | None = None, *, enabled: bool = True) -> None:
        self._cond = threading.Condition(threading.RLock())
        self._last_use = time.monotonic()
        self._factory = factory
        self._enabled = bool(enabled)
        self._instance: T | None = None
        self._inflight: _Flight | None = None
        self._generation = 0
        self._active: dict[int, int] = {}
        self._retired: dict[int, T] = {}

    @property
    def loaded(self) -> bool:
        with self._cond:
            return self._instance is not None

    @property
    def enabled(self) -> bool:
        with self._cond:
            return self._enabled

    @property
    def current(self) -> T | None:
        with self._cond:
            return self._instance

    @property
    def generation(self) -> int:
        with self._cond:
            return self._generation

    @property
    def active_count(self) -> int:
        with self._cond:
            return sum(self._active.values())

    def configure(self, factory: Callable[[], T] | None, enabled: bool = True) -> None:
        with self._cond:
            to_dispose = self._retire_locked()
            self._factory = factory
            self._enabled = bool(enabled)
            self._cond.notify_all()
        if to_dispose is not None:
            _dispose(to_dispose)

    def release_idle(self, seconds: float = 600) -> bool:
        with self._cond:
            if (self._active or self._inflight or self._instance is None
                    or time.monotonic() - self._last_use < seconds):
                return False
            old = self._retire_locked()
        if old is not None:
            _dispose(old)
        return True

    def release(self) -> None:
        with self._cond:
            to_dispose = self._retire_locked()
            self._cond.notify_all()
        if to_dispose is not None:
            _dispose(to_dispose)

    def _retire_locked(self) -> T | None:
        inst = self._instance
        gen = self._generation
        self._instance = None
        self._inflight = None
        self._generation += 1
        if inst is None:
            return None
        if self._active.get(gen, 0) > 0:
            self._retired[gen] = inst
            return None
        return inst

    def _ensure_locked(self) -> tuple[T, int]:
        while True:
            if not self._enabled or self._factory is None:
                raise ResourceUnavailable("资源未启用")
            if self._instance is not None:
                return self._instance, self._generation
            if self._inflight is not None:
                flight = self._inflight
                while not flight.done and flight.gen == self._generation and self._enabled:
                    self._cond.wait()
                if flight.gen != self._generation or not self._enabled:
                    raise ResourceUnavailable("资源配置已变更或停用")
                if flight.error is not None:
                    raise flight.error
                continue
            flight = _Flight(gen=self._generation)
            self._inflight = flight
            factory = self._factory
            self._cond.release()
            try:
                inst = factory()
            except BaseException as exc:
                self._cond.acquire()
                flight.error = exc
                flight.done = True
                if self._inflight is flight:
                    self._inflight = None
                self._cond.notify_all()
                raise
            else:
                self._cond.acquire()
                flight.done = True
                if self._inflight is flight:
                    self._inflight = None
                self._cond.notify_all()
                if flight.gen != self._generation or not self._enabled:
                    self._cond.release()
                    try:
                        _dispose(inst)
                    finally:
                        self._cond.acquire()
                    raise ResourceUnavailable("资源配置已变更或停用")
                self._instance = inst
                return inst, self._generation

    def acquire(self) -> T:
        with self._cond:
            inst, _ = self._ensure_locked()
            self._last_use = time.monotonic()
            return inst

    @contextmanager
    def use(self) -> Iterator[T]:
        with self._cond:
            inst, gen = self._ensure_locked()
            self._active[gen] = self._active.get(gen, 0) + 1
        try:
            yield inst
        finally:
            to_dispose: T | None = None
            with self._cond:
                self._last_use = time.monotonic()
                left = self._active.get(gen, 0) - 1
                if left <= 0:
                    self._active.pop(gen, None)
                    to_dispose = self._retired.pop(gen, None)
                else:
                    self._active[gen] = left
                self._cond.notify_all()
            if to_dispose is not None:
                _dispose(to_dispose)

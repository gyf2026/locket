"""Declarative capability plugin descriptors and registry."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import logging
import os
import threading
from typing import Any

log = logging.getLogger(__name__)

GROUPS = ("capture", "recognition", "memory", "output", "insight")
PACKAGES: dict[str, tuple[str, ...]] = {
    "mic": ("sounddevice",),
    "asr": ("faster_whisper",),
    "voice": ("sherpa_onnx",),
    "sensevoice": ("faster_whisper", "sherpa_onnx"),
    "semantic": ("fastembed",),
    "images": ("PIL",),
}


def _no_extra(_cfg: Any) -> str:
    return ""


def _none_fn(_rt: Any) -> bool | None:
    return None


def release_component(obj: Any) -> None:
    """Release a component cleanly when deactivated or shutting down."""
    release = getattr(obj, "release", None)
    if callable(release):
        release()


@dataclass(frozen=True)
class BackgroundJob:
    interval: float | Callable[[], float]
    fn: Callable[[], Awaitable[None]]
    name: str


@dataclass(frozen=True)
class CapabilityPlugin:
    id: str
    group: str
    requires: tuple[str, ...] = ()
    extra_fn: Callable[[Any], str] = _no_extra
    configured_fn: Callable[[Any], bool | None] = _none_fn
    loaded_fn: Callable[[Any], bool | None] = _none_fn
    worker_fn: Callable[[Any], bool | None] = _none_fn
    selectable: bool = True
    reason_kind: str = ""
    recovery: str = ""
    packages: tuple[str, ...] = ()
    selected_fn: Callable[[Any, frozenset[str]], bool] | None = None
    enabled_fn: Callable[[Any], bool] | None = None
    report_fn: Callable[[Any, dict[str, Any]], None] | None = None
    on_apply: Callable[[Any, Any, Any], None] | None = None
    on_shutdown: Callable[[Any], Any] | None = None
    register_routes: Callable[[Any, Any], None] | None = None
    register_mcp: Callable[[Any, Any], None] | None = None
    background_jobs: Callable[[Any], list[BackgroundJob]] | None = None

    def __post_init__(self) -> None:
        if not self.id or not isinstance(self.id, str):
            raise ValueError("插件 id 不能为空")
        if self.group not in GROUPS:
            raise ValueError(f"未知插件分组: {self.group}")

    def is_selected(self, cfg: Any, active: frozenset[str]) -> bool:
        if self.selected_fn is not None:
            return bool(self.selected_fn(cfg, active))
        return self.id in active


class PluginRegistry:
    """Thread-safe registry of capability plugins."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._plugins: dict[str, CapabilityPlugin] = {}

    def register(self, plugin: CapabilityPlugin, *, replace: bool = False) -> CapabilityPlugin:
        with self._lock:
            if not replace and plugin.id in self._plugins:
                raise ValueError(f"插件已注册: {plugin.id}")
            self._plugins[plugin.id] = plugin
            return plugin

    def unregister(self, plugin_id: str) -> CapabilityPlugin | None:
        with self._lock:
            return self._plugins.pop(plugin_id, None)

    def get(self, plugin_id: str) -> CapabilityPlugin | None:
        with self._lock:
            return self._plugins.get(plugin_id)

    def all(self) -> tuple[CapabilityPlugin, ...]:
        with self._lock:
            return tuple(self._plugins.values())

    def by_group(self, group: str) -> tuple[CapabilityPlugin, ...]:
        with self._lock:
            return tuple(p for p in self._plugins.values() if p.group == group)

    def requires_map(self) -> dict[str, tuple[str, ...]]:
        with self._lock:
            return {p.id: p.requires for p in self._plugins.values() if p.selectable}

    def clone(self) -> PluginRegistry:
        copy = PluginRegistry()
        with self._lock:
            copy._plugins = dict(self._plugins)
        return copy


def _desktop_embedder(rt: Any) -> Any:
    if rt.admin is None or not rt.enabled("voiceprint"):
        return None
    if rt.admin._embedder is not None or not os.environ.get("PYTEST_CURRENT_TEST"):
        return rt.admin.embedder
    return None


def _voiceprint_extractor(rt: Any) -> Any:
    labeler = rt.ingest.pipeline.labeler
    extractor = getattr(labeler, "embedder", None)
    if extractor is not None:
        return extractor
    admin = getattr(rt, "admin", None)
    return getattr(admin, "_embedder", None) if admin is not None else None


def _transcription_extra(cfg: Any) -> str:
    from .asr_models import is_sherpa_asr, recommend_models
    if cfg.asr.provider == "cloud":
        return ""
    model = cfg.asr.model or recommend_models(cfg.asr.language)["primary"]
    return "sensevoice" if is_sherpa_asr(model) else "asr"


def _transcription_loaded(rt: Any) -> bool:
    asr = rt.ingest.pipeline.asr
    loaded = getattr(asr, "loaded", None)
    return bool(loaded) if loaded is not None else getattr(asr, "_model", None) is not None


def _transcription_routes(app: Any, rt: Any) -> None:
    from .ingest import audio_router
    from .recording_api import desktop_recording_router
    app.include_router(audio_router(
        rt.ingest, rt.store, enabled=lambda: rt.cfg.network_enabled and rt.enabled("transcription"),
    ))
    app.include_router(desktop_recording_router(
        rt.store, rt.ingest, lambda: rt.cfg.network_enabled and rt.enabled("transcription"),
        app.state.require_access_token, rt.sources, embedder_fn=lambda: _desktop_embedder(rt),
        tz_fn=lambda: rt.cfg.tzinfo(), voice_enabled=lambda: rt.cfg.network_enabled and rt.enabled("voiceprint"),
    ))


def _devices_routes(app: Any, rt: Any) -> None:
    if not rt.cfg.xiaozhi.enabled:
        return
    from .xiaozhi import DeviceHub, ota_router, tz_offset_minutes
    hub = DeviceHub(
        rt.store, rt.ingest, rt.service, rt.ask_chat if "ask" in rt.cfg.routes else rt.chat, rt.narration,
        rt.cfg.xiaozhi.wake_words, lambda: rt.cfg.xiaozhi.cache_minutes,
        embedder_fn=lambda: _desktop_embedder(rt), enabled=rt.enabled,
    )
    rt.hub = hub
    app.include_router(ota_router(
        rt.store, rt.cfg.xiaozhi.websocket_url, lambda: tz_offset_minutes(rt.cfg.tzinfo()),
        app.state.require_access_token,
    ))
    app.include_router(hub.router())


def _devices_on_apply(rt: Any, old: Any, new: Any) -> None:
    if rt.hub is not None and new.xiaozhi.wake_words != old.xiaozhi.wake_words:
        rt.hub.set_wake_words(new.xiaozhi.wake_words)


def _voiceprint_loaded(rt: Any) -> bool:
    extractor = _voiceprint_extractor(rt)
    if extractor is None:
        return False
    loaded = getattr(extractor, "loaded", None)
    return bool(loaded) if loaded is not None else getattr(extractor, "_extractor", None) is not None


def _voiceprint_configured(rt: Any) -> bool:
    extractor = _voiceprint_extractor(rt)
    return bool(extractor and getattr(extractor, "path", None) and extractor.path.is_file())


def _voiceprint_shutdown(rt: Any) -> None:
    labeler = rt.ingest.pipeline.labeler
    release_component(getattr(labeler, "embedder", None))
    release_component(getattr(labeler, "diarizer", None))
    if rt.admin is not None:
        release_component(getattr(rt.admin, "_embedder", None))


def _tts_configured(rt: Any) -> bool:
    if rt.cfg.tts.provider == "cloud":
        return bool(rt.cfg.tts.cloud.configured)
    from .tts import local_directory
    directory = local_directory(rt.cfg.models_dir, rt.cfg.tts.model_url)
    return all((directory / file).is_file() for file in ("tokens.txt", "model.onnx", "lexicon.txt"))


def _tts_report(rt: Any, item: dict[str, Any]) -> None:
    item.update(provider=rt.cfg.tts.provider, host=rt.cfg.tts.cloud.host if rt.cfg.tts.provider == "cloud" else "")


def _tts_on_apply(rt: Any, old: Any, new: Any) -> None:
    if rt.narration and (new.tts != old.tts or new.features.narrators != old.features.narrators
                         or new.models_dir != old.models_dir):
        if new.tts != old.tts or new.models_dir != old.models_dir:
            from . import app as app_mod
            rt.tts_factory = lambda: app_mod.build_tts(new)
        rt.narration.configure(rt.tts_factory, new.features.narrators)
    if rt.narration and not rt.enabled("tts"):
        release_component(rt.narration)


def _images_report(rt: Any, item: dict[str, Any]) -> None:
    from .input_access import ACTIVE
    failed = rt.store._query("SELECT t.error" + ACTIVE + " JOIN input_tasks t ON t.version=v.id"
                             " WHERE t.state='failed' ORDER BY t.deadline DESC LIMIT 1")
    if failed:
        item.update(last_error="processing_failed", recovery="locket inputs tasks")


def _images_jobs(rt: Any) -> list[BackgroundJob]:
    from .features import installed
    from .inputs import Inputs, RapidOCRProcessor, get_processor
    from .input_worker import InputWorker, database
    from .lifecycle import LazyResource
    inputs = Inputs(rt.store, enabled=lambda: rt.enabled("images"))
    worker = InputWorker(inputs)
    rt.ocr = LazyResource(lambda: get_processor(RapidOCRProcessor.key))

    async def process_ocr():
        if not rt.enabled("images"):
            if rt.ocr.loaded:
                rt.ocr.release()
            return
        for _ in range(4):
            if rt.ingest.pipeline.busy() or not await database(inputs.process_ocr, rt.ocr):
                break

    rt._input_worker_handle = worker
    delay = 3.0

    async def process_inputs() -> None:
        nonlocal delay
        delay = 3.0
        if not await asyncio.to_thread(rt.enabled, "images") or not installed(rt.cfg, "images", registry=rt.registry):
            await worker.close()
            rt.input_worker = False
            return
        try:
            for _ in range(8):
                if not await worker.process(rt.ingest.pipeline.busy):
                    break
            else:
                delay = 0.05
        finally:
            rt.input_worker = worker.child is not None and worker.child.returncode is None

    return [BackgroundJob(lambda: delay, process_inputs, "input-metadata"), BackgroundJob(3, process_ocr, "image-ocr")]


async def _images_shutdown(rt: Any) -> None:
    if getattr(rt, "ocr", None):
        rt.ocr.release()
    worker = getattr(rt, "_input_worker_handle", None)
    if worker is not None:
        await worker.close()
    rt.input_worker = False


def _semantic_loaded(rt: Any) -> bool:
    sem = getattr(rt, "semantic", None)
    if sem is None:
        return False
    loaded = getattr(sem, "loaded", None)
    if loaded is not None:
        return bool(loaded)
    embedder = getattr(sem, "embedder", None)
    return bool(getattr(embedder, "_model", None) is not None or (rt.cfg.search.model_dir and sem.ready()))


def _semantic_on_apply(rt: Any, old: Any, new: Any) -> None:
    if rt.semantic is None:
        return
    if new.search != old.search and new.search.model_dir == old.search.model_dir:
        rt.semantic.configure(new.search.semantic, new.search.min_score)
    if not new.search.semantic:
        release_component(rt.semantic)


def _semantic_jobs(rt: Any) -> list[BackgroundJob]:
    async def index() -> None:
        from .input_worker import database
        if rt.semantic is not None and rt.semantic.ready() and not rt.ingest.pipeline.busy():
            added = await database(rt.semantic.index_pending, 2)
            if added:
                log.info("语义检索:新建 %d 条向量", added)

    return [BackgroundJob(30, index, "index")]


def _build_default_registry() -> PluginRegistry:
    registry = PluginRegistry()
    for plugin in (
        CapabilityPlugin(
            id="transcription", group="recognition", requires=("voiceprint",), extra_fn=_transcription_extra,
            configured_fn=lambda rt: bool(rt.cfg.asr.model or rt.cfg.asr.provider == "cloud"),
            loaded_fn=_transcription_loaded, worker_fn=lambda rt: bool(rt.ingest.pipeline.stats()["alive"]),
            register_routes=_transcription_routes,
            on_shutdown=lambda rt: release_component(rt.ingest.pipeline.asr),
        ),
        CapabilityPlugin(id="mic", group="capture", requires=("transcription",), extra_fn=lambda _c: "mic"),
        CapabilityPlugin(
            id="devices", group="capture", requires=("transcription",),
            enabled_fn=lambda rt: bool(rt.cfg.xiaozhi.enabled and "devices" in rt.selected),
            register_routes=_devices_routes, on_apply=_devices_on_apply,
        ),
        CapabilityPlugin(
            id="voiceprint", group="recognition", extra_fn=lambda _c: "voice",
            configured_fn=_voiceprint_configured, loaded_fn=_voiceprint_loaded, on_shutdown=_voiceprint_shutdown,
        ),
        CapabilityPlugin(
            id="images", group="capture", extra_fn=lambda _c: "images",
            configured_fn=lambda rt: bool(rt.store._query("SELECT 1 FROM input_roots WHERE enabled LIMIT 1")),
            worker_fn=lambda rt: bool(getattr(rt, "input_worker", False)),
            enabled_fn=lambda rt: rt.live_features.enabled("images"), report_fn=_images_report,
            background_jobs=_images_jobs, on_shutdown=_images_shutdown,
        ),
        CapabilityPlugin(
            id="tts", group="output", selectable=False, reason_kind="channel",
            extra_fn=lambda cfg: "" if cfg.tts.provider == "cloud" else "voice",
            configured_fn=_tts_configured, loaded_fn=lambda rt: bool(rt.narration and rt.narration.loaded),
            report_fn=_tts_report, on_apply=_tts_on_apply,
            on_shutdown=lambda rt: release_component(rt.narration),
        ),
        CapabilityPlugin(
            id="semantic", group="memory", selectable=False, reason_kind="search",
            recovery="locket features --semantic-runtime", extra_fn=lambda _c: "semantic",
            selected_fn=lambda cfg, _active: bool(cfg.search.semantic),
            enabled_fn=lambda rt: bool(rt.cfg.search.semantic),
            configured_fn=lambda rt: bool(rt.semantic and rt.semantic.ready()),
            loaded_fn=_semantic_loaded, on_apply=_semantic_on_apply,
            background_jobs=_semantic_jobs, on_shutdown=lambda rt: release_component(rt.semantic),
        ),
        CapabilityPlugin(
            id="insights", group="insight", requires=(),
            selectable=False, reason_kind="core",
            selected_fn=lambda cfg, _active: cfg.features.insights,
            enabled_fn=lambda rt: rt.insights_enabled and rt.live_features.enabled("insights"),
            configured_fn=lambda _rt: True,
            loaded_fn=lambda rt: bool(rt.enabled("insights")),
            worker_fn=lambda rt: bool(rt.enabled("insights")),
        ),
    ):
        registry.register(plugin)
    return registry


_DEFAULT_REGISTRY = _build_default_registry()


def default_registry() -> PluginRegistry:
    return _DEFAULT_REGISTRY

"""组装 serve 进程:音频接入、总结定时任务、录音清理、心跳、看板、MCP HTTP。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
import inspect
import logging
import os
from pathlib import Path
import threading
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__, features, health, model_routes
from .admin import AdminService
from .admin_api import Utf8JSONResponse, admin_router, web_router, web_static
from .asr import ASR, UnconfiguredASR, build_asr
from .config import Config, check_consent, in_container
from .context.organizer import ContextOrganizer, sync_voice_memories
from .dashboard import dashboard_router
from .embed import SemanticSearch
from .errors import ERROR_HEADER, RECORDING_MESSAGES, code_for_status, json_error, recording_message
from .ingest import AudioSource, Ingest, SourceUnavailable
from .input_worker import database
from .llm import ChatClient, build_chat_client
from .llm_queue import LLMTaskQueue, TaskCancelled
from .mcp_server import build_mcp, http_routes
from .oauth_mcp import oauth_router
from .skill_api import skill_router
from .narration import Narration
from .plugins import BackgroundJob, PluginRegistry, default_registry, release_component
from .service import MemoryService
from .sources import SourceManager
from .speaker import SherpaDiarizer, SherpaEmbedder, SpeakerLabeler
from .status import HEARTBEAT_S, build_status, heartbeat, mark_stopped
from .store import RECEIPT_RETENTION_DAYS, Store
from .summarize import Summarizer
from .timeutil import file_stamp, to_iso, utcnow
from .tts import TTS, build_tts
from .updater import UpdateManager
from .work_organizer import WorkOrganizer

log = logging.getLogger(__name__)

PURGE_EVERY_S = 3600
INDEX_EVERY_S = 30
SHUTDOWN_TIMEOUT_S = 20.0
SHUTDOWN_TASKS_TIMEOUT_S = 10.0
SHUTDOWN_STEP_TIMEOUT_S = 5.0

RESTART_FIELDS = ("server", "data_dir")


class _SemanticEmbedder:
    """把语义检索的嵌入模型借给上下文层;模型未就绪时抛错,上下文层据此降级为关键词检索。"""

    def __init__(self, semantic: SemanticSearch) -> None:
        self._semantic = semantic

    @property
    def name(self):
        return self._semantic.embedder.name

    def embed(self, texts: Any) -> Any:
        return self._semantic.embed(texts)


@dataclass
class Runtime:
    cfg: Config
    store: Store
    ingest: Ingest
    service: MemoryService
    summarizer: Summarizer
    chat: ChatClient | None = None
    ask_chat: ChatClient | None = None
    insights_chat: ChatClient | None = None
    tts_factory: Callable[[], TTS] | None = None
    sources: SourceManager | None = None
    hub: Any = None
    admin: AdminService | None = None
    asr_factory: Callable[[Config], ASR] = build_asr
    chat_factory: Callable[[Config], ChatClient | None] = build_chat_client
    started_with: Config | None = None
    restart_hook: Callable[[], None] | None = None  # serve 进程设置;测试和 stdio 模式没有
    restart_requested: bool = False
    restart_mode: str = "reload"
    semantic: SemanticSearch | None = None
    work_organizer: WorkOrganizer | None = None
    context_organizer: ContextOrganizer | None = None
    proactive_insights: Any = None
    updater: UpdateManager | None = None
    mcp_notifier: Any = None

    input_worker: bool = False
    insights_enabled: bool = True
    selected: frozenset[str] = frozenset()
    injected_asr: ASR | None = None
    narration: Narration | None = None
    registry: PluginRegistry = field(default_factory=default_registry)
    llm_queue: LLMTaskQueue = field(default_factory=LLMTaskQueue)

    def __post_init__(self):
        self._apply_lock = threading.RLock()
        self.live_features = features.LiveSelection(self.cfg, self.store)

    def enabled(self, feature: str) -> bool:
        plugin = self.registry.get(feature)
        if plugin is None:
            return False
        if plugin.enabled_fn is not None:
            return bool(plugin.enabled_fn(self))
        return feature in self.selected

    def effective_mic(self):
        return self.cfg.mic if self.enabled("mic") else replace(self.cfg.mic, enabled=False)

    def status(self) -> dict[str, Any]:
        """在 serve 进程里,麦克风、输入源开关和待重启项用当前的值,不等 5 秒一次的心跳。
        其他进程(stdio MCP、命令行)仍然从数据库里的心跳读取。"""
        status = build_status(self.store, self.cfg)
        status["pipeline"] = self.ingest.pipeline.stats()
        if self.sources is not None and self.sources.active:
            status["mic"] = self.sources.status()
            known = {s["name"]: s for s in status.get("sources", [])}
            for live in self.ingest.sources_status():  # 实时的来源和暂停状态,不等心跳
                entry = known.setdefault(live["name"], {**live, "last_audio": None})
                entry.update(online=live["online"], paused=live["paused"], muted=live["muted"], mode=live["mode"])
            status["sources"] = sorted(known.values(), key=lambda s: s["name"])
            status["network_enabled"] = self.cfg.network_enabled
            status["restart_needed"] = self.pending_restart()
        if self.updater is not None:
            status["update"] = self.updater.summary()
        return status

    def apply(self, new: Config) -> list[str]:
        """换成新配置,只重建变化的部分。返回需要重启才能生效的项。先建好新组件再替换,失败时保持原样。"""
        with self._apply_lock:
            return self._apply_locked(new)

    def _apply_locked(self, new: Config) -> list[str]:
        old = self.cfg
        check_consent(new)
        selected = features.resolve(new, self.store, self.injected_asr, registry=self.registry)
        mic_added = "mic" in selected and not self.enabled("mic") and old.features != new.features
        audio_changed = ("transcription" in selected) != self.enabled("transcription")
        asr_changed = new.asr != old.asr or new.models_dir != old.models_dir
        asr = None
        if audio_changed or asr_changed:
            if "transcription" not in selected:
                asr = UnconfiguredASR()
            elif self.injected_asr and not asr_changed:
                asr = self.injected_asr
            else:
                asr = self.asr_factory(new)
                if (not self.injected_asr and new.asr.provider == "local" and new.asr.model
                        and (new.asr.model != old.asr.model or old.asr.provider != "local")):
                    from .asr import validate_local
                    validate_local(asr)
        chat_changed = new.llm != old.llm or new.routes != old.routes
        if chat_changed:
            chat = self.chat_factory(new)
            ask_chat = model_routes.route(new, "ask", chat)
            insights_chat = model_routes.route(new, "insights", chat)
            summary = model_routes.route(new, "summary", chat)
            organizer = model_routes.route(new, "organize", chat)
        labeler = self.ingest.pipeline.labeler
        if (new.speaker != old.speaker or selected != self.selected or new.models_dir != old.models_dir
                or (labeler is None and "voiceprint" in selected)):
            labeler = build_labeler(new, self.store) if "voiceprint" in selected else None
        candidate = None
        if new.search.model_dir != old.search.model_dir:
            candidate = build_semantic(new, self.store)
            if new.search.semantic:
                from .context.service import ContextService
                try:
                    if not candidate.validate():
                        raise ValueError("向量模型未就绪")
                    # Both indexes are keyed by model fingerprint. Keep serving the old one while preparing.
                    ctx = ContextService(self.store, new.tzinfo(), embedder=candidate.embedder)
                    while candidate.index_pending(max_batches=1) or ctx._index_pending(limit=32, strict=True):
                        pass
                    if not candidate.ready() or self.store.vector_pending(candidate.embedder.name, 1):
                        raise ValueError("新索引尚未就绪")
                except Exception:
                    candidate.release()
                    raise
        old_asr = self.ingest.pipeline.asr
        old_labeler = self.ingest.pipeline.labeler
        self.ingest.pipeline.set_enabled("transcription" in selected)
        self.selected = selected
        if self.admin and (
            "voiceprint" not in selected
            or new.speaker.model_url != old.speaker.model_url
            or new.models_dir != old.models_dir
        ):
            release_component(self.admin._embedder)
            self.admin._embedder = None
        if asr is not None:
            self.ingest.pipeline.asr = asr
            if old_asr is not asr:
                release_component(old_asr)
        elif "transcription" not in selected:
            release_component(old_asr)
        self.ingest.pipeline.labeler = labeler
        if old_labeler is not labeler and old_labeler is not None:
            release_component(getattr(old_labeler, "embedder", None))
            release_component(getattr(old_labeler, "diarizer", None))
        if chat_changed:
            old_clients = [
                self.chat,
                self.ask_chat,
                self.insights_chat,
                self.summarizer.chat,
                self.work_organizer.chat if self.work_organizer is not None else None,
                self.context_organizer.chat if self.context_organizer is not None else None,
            ]
            self.chat = chat
            self.ask_chat = ask_chat
            self.insights_chat = insights_chat
            self.summarizer.chat = summary
            if self.work_organizer is not None:
                self.work_organizer.chat = organizer
            if self.context_organizer is not None:
                self.context_organizer.chat = organizer
            new_ids = {id(c) for c in (chat, ask_chat, insights_chat, summary, organizer) if c is not None}
            seen_closed: set[int] = set()
            for old_c in old_clients:
                if old_c is None or id(old_c) in new_ids or id(old_c) in seen_closed:
                    continue
                seen_closed.add(id(old_c))
                closer = getattr(old_c, "close", None)
                if callable(closer):
                    closer()
        if new.merge != old.merge:
            self.ingest.pipeline.merge = new.merge  # 下一段转写开始按新设置合并
        if candidate is not None:
            previous = self.semantic
            self.semantic = self.service.semantic = candidate
            self.service.context.embedder = _SemanticEmbedder(candidate)
            release_component(previous)
        self.cfg = new
        self.live_features = features.LiveSelection(new, self.store)
        for plugin in self.registry.all():
            if plugin.on_apply is not None:
                plugin.on_apply(self, old, new)
        if new.features != old.features and self.mcp_notifier:
            try:
                self.mcp_notifier.notify_changed()
            except Exception:
                log.warning("通知 MCP 刷新功能清单失败")
        self.summarizer.vocabulary = new.summary_vocabulary
        self.summarizer.focus = new.summary_focus
        self.summarizer.ignore = new.summary_ignore
        self.summarizer.rules = new.memory_rules
        self.summarizer.gap = timedelta(minutes=new.summary_gap_minutes)
        self.summarizer.settle = timedelta(minutes=new.summary_settle_minutes)
        if self.context_organizer is not None:
            self.context_organizer.rules = new.context_repository | new.context_rule_overrides
        if self.work_organizer is not None:
            self.work_organizer.project_guidance = "\n" + new.project_guidance
        if old.timezone != new.timezone:
            tz = new.tzinfo()
            self.summarizer.tz = self.service.tz = self.service.context.tz = tz
            if self.work_organizer is not None:
                self.work_organizer.tz = tz
        if self.sources is not None:
            self.sources.apply(self.effective_mic(), startup=mic_added)
        return self.pending_restart()

    def request_restart(self, mode: str = "reload") -> bool:
        """重启 serve（reload=进程内重载，process=退出并拉起新进程，exit=交由外部助手重启）。没有重启能力时返回 False。"""
        if self.restart_hook is None:
            return False
        self.restart_mode = mode if mode in {"reload", "process", "exit"} else "reload"
        self.restart_requested = True
        self.restart_hook()
        return True

    def pending_restart(self) -> list[str]:
        base = self.started_with or self.cfg
        notes = []
        if self.cfg.server != base.server:
            notes.append("监听地址和端口")
        if self.cfg.data_dir != base.data_dir:
            notes.append("数据目录")
        if self.cfg.xiaozhi.enabled != base.xiaozhi.enabled:
            notes.append("ESP32 设备接入开关")
        return notes


resolve = features.resolve


def build_runtime(
    cfg: Config,
    asr: ASR | None = None,
    chat: ChatClient | None = None,
    tts: TTS | None = None,
    mic_disabled_reason: str | None = None,
    *,
    registry: PluginRegistry | None = None,
) -> Runtime:
    """asr、chat、tts 为空时按配置创建;测试里传入假实现。TTS 在第一次说话时才加载。"""
    check_consent(cfg)
    store = Store(cfg.db_path, cfg.audio_dir)
    reg = registry or default_registry()
    injected = asr
    selected = features.resolve(cfg, store, injected, registry=reg)
    asr = (asr or build_asr(cfg)) if "transcription" in selected else UnconfiguredASR()
    chat = chat if chat is not None else build_chat_client(cfg)
    tz = cfg.tzinfo()
    rt_holder: dict[str, Runtime] = {}
    service = MemoryService(store, tz, status_fn=lambda: rt_holder["rt"].status())
    labeler = build_labeler(cfg, store) if "voiceprint" in selected else None
    ingest = Ingest(store, asr, labeler=labeler, merge=cfg.merge)
    ingest.pipeline.set_enabled("transcription" in selected)
    organizer = model_routes.route(cfg, "organize", chat)
    ask_chat = model_routes.route(cfg, "ask", chat)
    insights_chat = model_routes.route(cfg, "insights", chat)
    rt = Runtime(
        cfg,
        store,
        ingest,
        service,
        Summarizer(
            store,
            model_routes.route(cfg, "summary", chat),
            tz,
            gap=timedelta(minutes=cfg.summary_gap_minutes),
            settle=timedelta(minutes=cfg.summary_settle_minutes),
            vocabulary=cfg.summary_vocabulary,
            focus=cfg.summary_focus,
            ignore=cfg.summary_ignore,
            rules=cfg.memory_rules,
        ),
        chat,
        ask_chat=ask_chat,
        insights_chat=insights_chat,
        started_with=cfg, selected=selected, injected_asr=injected, registry=reg,
    )
    rt.tts_factory = (lambda: tts) if tts is not None else (lambda: build_tts(cfg))
    rt.narration = Narration(rt.tts_factory, cfg.features.narrators)
    service.feature_enabled = rt.enabled
    if mic_disabled_reason is None and in_container():
        mic_disabled_reason = "容器中无法访问电脑麦克风,请用流式接入(设备或手机)或文件输入"
    rt.sources = SourceManager(ingest, disabled_reason=mic_disabled_reason)
    rt.semantic = build_semantic(cfg, store)
    rt.work_organizer = WorkOrganizer(store, organizer, tz)
    rt.work_organizer.project_guidance = "\n" + cfg.project_guidance
    rt.context_organizer = ContextOrganizer(service.context, organizer, rules=cfg.context_repository | cfg.context_rule_overrides)
    service.context.unpause_organizer = rt.context_organizer.unpause
    from .proactive_insights import ProactiveInsightAnalyzer
    rt.proactive_insights = ProactiveInsightAnalyzer(
        store,
        lambda: rt.cfg.tzinfo(),
        lambda: rt.insights_chat,
        lambda: rt.enabled("insights"),
        images_enabled=lambda: rt.enabled("images"),
    )
    if rt.semantic is not None:
        service.context.embedder = _SemanticEmbedder(rt.semantic)

    def backup_before_update() -> Path:
        now = utcnow()
        dest = rt.cfg.backups_dir / f"before-update-{file_stamp(now)}-{now.microsecond:06d}.sqlite3"
        return store.backup(dest)

    rt.updater = UpdateManager(
        repo_root=Path(__file__).resolve().parents[3],
        current_version=__version__,
        config_fn=lambda: rt.cfg.updates,
        in_container_fn=in_container,
        store=store,
        backup_fn=backup_before_update,
        extras_fn=lambda: features.runtime_extras(rt.cfg, rt.selected),
        restart_fn=lambda mode="process": rt.request_restart(mode),
        on_rules_updated=lambda: rt.mcp_notifier.notify_changed() if rt.mcp_notifier else None,
        rules_check_fn=lambda ucfg: rt.admin.check_cloud_rules(ucfg) if rt.admin is not None else None,
    )
    service.semantic = rt.semantic
    rt_holder["rt"] = rt
    return rt


def build_semantic(cfg: Config, store: Store) -> SemanticSearch:
    """语义检索。模型放在 models 目录下;未下载时只用关键词检索。"""
    return SemanticSearch(store, cfg.models_dir / "embed", cfg.search.semantic, cfg.search.min_score,
                          model_dir=cfg.search.model_dir)


def build_labeler(cfg: Config, store: Store) -> SpeakerLabeler | None:
    """转写需要说话人区分，未登记声纹时使用临时编号。"""
    if not features.installed(cfg, "voiceprint"):
        return None
    diarizer = (
        SherpaDiarizer(cfg.models_dir, cfg.speaker.segmentation_model_url, cfg.speaker.model_url)
        if cfg.speaker.segmentation_model_url
        else None
    )
    return SpeakerLabeler(
        store,
        SherpaEmbedder(cfg.models_dir, cfg.speaker.model_url),
        cfg.speaker.threshold,
        source_thresholds=cfg.speaker.source_thresholds,
        diarizer=diarizer,
    )


async def _every(seconds, fn, name, store=None, wake=None):
    while True:
        if wake:
            wake.clear()
        try:
            await fn()
            ok = True
        except Exception:
            ok = False
            log.exception("定时任务 %s 出错", name)
        delay = seconds() if callable(seconds) else seconds
        if store and name != "heartbeat":
            try:
                await database(health.task, store, name, ok, delay)
            except Exception:
                log.exception("无法保存任务状态 %s", name)
        if wake:
            try:
                await asyncio.wait_for(wake.wait(), timeout=delay)
            except TimeoutError:
                pass
        else:
            await asyncio.sleep(delay)


async def _run_local_source(rt: Runtime, source: AudioSource) -> None:
    try:
        await rt.ingest.run_source(source)
        log.info("音频来源 %s 已结束", source.name)
    except SourceUnavailable as err:
        log.error("音频来源 %s 不可用: %s", source.name, err)


def create_app(rt: Runtime, local_sources: list[AudioSource] | None = None) -> FastAPI:
    cfg = rt.cfg
    started_at = to_iso(utcnow())
    rt.admin = rt.admin or AdminService(rt.store, rt)
    mcp = build_mcp(rt.service, rt.store.verify_mcp_token, default=None, admin=rt.admin)
    for plugin in rt.registry.all():
        if plugin.register_mcp is not None:
            plugin.register_mcp(mcp, rt)
    rt.mcp_notifier = getattr(mcp, "locket_notifier", None)
    mcp_routes, mcp_session = http_routes(
        mcp,
        rt.store.verify_mcp_token,
        host=cfg.server.host,
        fallback_public_url=lambda: rt.cfg.public_url,
        verify_with_resource=lambda tok, res: rt.store.verify_mcp_token(tok, resource=res),
    )

    context_wake = asyncio.Event()
    summary_wake = asyncio.Event()
    review_wake = asyncio.Event()
    insights_wake = asyncio.Event()
    context_retry_handle: asyncio.TimerHandle | None = None
    insights_retry_handle: asyncio.TimerHandle | None = None
    last_pending = None

    async def beat() -> None:
        nonlocal last_pending
        runtime = {
            "started_at": started_at,
            "listen": f"{cfg.server.host}:{cfg.server.port}",
            "sources": rt.ingest.sources_status(),
            "pipeline": rt.ingest.pipeline.stats(),
            "mic": rt.sources.status() if rt.sources else None,
            "update": rt.updater.summary() if rt.updater else None,
            "network_enabled": rt.cfg.network_enabled,
            "restart_needed": rt.pending_restart(),
            "organizer_ready": rt.service.context.organizer_ready,
            "audio_enabled": rt.enabled("transcription"),
            "preparation": rt.admin.preparation.job.get("state"),
        }
        def persist():
            try:
                heartbeat(rt.store, runtime)
                runtime["summary_error"] = bool(rt.store.get_status().get("organize_health", {}).get("value", {}).get("error"))
                health.sample(rt.store, runtime)
            finally:
                if rt.mcp_notifier:
                    rt.mcp_notifier.notify_health(rt.store)
            if not rt.service.context.organizer_ready:
                return None
            return tuple(rt.store._query(
                "SELECT min(id),max(id),count(*) FROM ctx_materials WHERE organize_state='pending' OR"
                " (organize_state='failed' AND id IN (SELECT material_id FROM ctx_material_retries WHERE retry_at<=?)"
                " AND id NOT IN (SELECT material_id FROM ctx_material_ignores))", (to_iso(utcnow()),))[0])

        pending = await database(persist)
        probe_at = getattr(rt.context_organizer, "probe_at", None)
        if (probe_at and utcnow() >= probe_at) or (pending and pending[0] and pending != last_pending):
            context_wake.set()
        last_pending = pending

    async def flush_uploads() -> None:
        if rt.ingest.pipeline.enabled:
            await database(rt.ingest.pipeline.flush_upload_queue, force=False)

    async def summarize() -> None:
        if rt.ingest.pipeline.enabled:
            await database(rt.ingest.pipeline.flush_upload_queue, force=False)
        if rt.summarizer.chat is None or rt.llm_queue.all_paused:
            return

        def _has_summary_work() -> bool:
            return bool(
                rt.summarizer.flush_next_tick
                or rt.summarizer.pending() > 0
                or rt.store.summary_refresh_count() > 0
                or rt.store.summary_user_merges()
                or rt.store.unorganized_corrections()
            )

        if not await database(_has_summary_work):
            return
        task = rt.llm_queue.submit(
            "transcripts",
            "整理录音转写",
            lambda ctrl: rt.summarizer.tick(utcnow(), run_reviews=False, control=ctrl),
            conflicts={"transcripts"},
            trigger="auto",
            dedupe_active_key="auto:transcripts",
        )
        if task is None:
            return
        try:
            result = await database(rt.llm_queue.wait, task)
        except TaskCancelled:
            return
        if result and result.get("summaries") and await database(rt.store.summary_refresh_count):
            summary_wake.set()
        else:
            review_wake.set()
        if result and result.get("summaries"):
            log.info("整理完成: 新摘要 %s 条", result["summaries"])

    def _schedule_context_retry(delay_s: int) -> None:
        nonlocal context_retry_handle
        if context_retry_handle is not None:
            context_retry_handle.cancel()
        loop = asyncio.get_running_loop()

        def _fire() -> None:
            nonlocal context_retry_handle
            context_retry_handle = None
            context_wake.set()

        context_retry_handle = loop.call_later(max(1, delay_s), _fire)

    def _schedule_insights_retry(delay_s: int) -> None:
        nonlocal insights_retry_handle
        if insights_retry_handle is not None:
            insights_retry_handle.cancel()
        loop = asyncio.get_running_loop()

        def _fire() -> None:
            nonlocal insights_retry_handle
            insights_retry_handle = None
            insights_wake.set()

        insights_retry_handle = loop.call_later(max(1, delay_s), _fire)

    async def organize_context() -> None:
        if rt.context_organizer is None or rt.context_organizer.chat is None or rt.llm_queue.all_paused:
            return
        await database(sync_voice_memories, rt.service.context)

        def _has_context_work() -> bool:
            if rt.context_organizer.probe_at:
                return utcnow() >= rt.context_organizer.probe_at
            if rt.store.pending_context_material_count() > 0:
                return True
            now_iso = to_iso(utcnow())
            due_retry = rt.store._query(
                "SELECT 1 FROM ctx_materials m JOIN ctx_material_retries r ON r.material_id = m.id"
                " WHERE m.organize_state = 'failed' AND r.retry_at <= ?"
                " AND m.id NOT IN (SELECT material_id FROM ctx_material_ignores) LIMIT 1",
                (now_iso,),
            )
            if due_retry:
                return True
            due_session = rt.store._query(
                "SELECT 1 FROM ctx_agent_report_summaries WHERE summary = '' AND (retry_at = '' OR retry_at <= ?) LIMIT 1",
                (now_iso,),
            )
            if due_session:
                return True
            due_proj = rt.store._query(
                "SELECT 1 FROM ctx_agent_project_summaries WHERE retry_at != '' AND retry_at <= ? LIMIT 1",
                (now_iso,),
            )
            return bool(due_proj)

        if not await database(_has_context_work):
            return
        task = rt.llm_queue.submit(
            "materials",
            "整理新材料",
            lambda ctrl: rt.context_organizer.tick(utcnow(), control=ctrl),
            conflicts={"materials"},
            trigger="auto",
            dedupe_active_key="auto:materials",
        )
        if task is None:
            return
        try:
            ctx_res = await database(rt.llm_queue.wait, task)
        except TaskCancelled:
            return
        if not ctx_res:
            return
        if ctx_res.get("organized") or ctx_res.get("failed"):
            context_wake.set()
        elif ctx_res.get("calibration_retry_s"):
            _schedule_context_retry(int(ctx_res["calibration_retry_s"]))
        if ctx_res.get("organized"):
            log.info("上下文整理完成: %s 条材料", ctx_res["organized"])

    async def organize_work() -> None:
        if rt.work_organizer is None or rt.work_organizer.chat is None or rt.llm_queue.all_paused:
            return
        if not await database(rt.store.projects_needing_organize, 1):
            return
        task = rt.llm_queue.submit(
            "projects",
            "整理工作项目",
            lambda ctrl: rt.work_organizer.tick(utcnow(), control=ctrl),
            conflicts={"projects"},
            trigger="auto",
            dedupe_active_key="auto:projects",
        )
        if task is None:
            return
        try:
            work_res = await database(rt.llm_queue.wait, task)
        except TaskCancelled:
            return
        if work_res and (work_res.get("organized") or work_res.get("suggestions")):
            log.info(
                "工作项目整理完成: 更新 %s 个项目, 新合并建议 %s 条",
                work_res.get("organized"),
                work_res.get("suggestions"),
            )

    async def review_projects() -> None:
        from .context.project_review import review_daily
        await database(review_daily, rt.context_organizer, utcnow())

    async def run_proactive_insights() -> None:
        if rt.proactive_insights is None or os.environ.get("PYTEST_CURRENT_TEST") or rt.llm_queue.all_paused:
            return
        task = rt.llm_queue.submit(
            "insights",
            "更新值得留意",
            lambda _ctrl: rt.proactive_insights.run_once(),
            conflicts={"insights"},
            trigger="auto",
            dedupe_active_key="auto:insights",
        )
        if task is None:
            return
        try:
            res = await database(rt.llm_queue.wait, task)
        except TaskCancelled:
            return
        if res and res.get("ran"):
            log.info("全局主动洞察更新完成: %s 条", res.get("generated", 0))
        elif res and res.get("skipped") == "debounce":
            _schedule_insights_retry(int(res.get("retry_after_s") or 21))

    async def review_journal() -> None:
        if profiles := await database(rt.summarizer.review_tick, utcnow()):
            log.info("复核完成: 新画像 %s 条", profiles)

    async def prune_pairings() -> None:
        await database(rt.store.prune_pairing_requests)
        await database(rt.store.prune_oauth)

    async def match_history() -> None:
        from .voice_history import match_batch

        labeler = rt.ingest.pipeline.labeler
        if labeler is not None and await database(match_batch, labeler, rt.cfg.audio_hours):
            summary_wake.set()

    async def purge() -> None:
        hours = rt.cfg.audio_hours
        removed = await database(rt.store.purge_audio, utcnow(), hours)
        if removed:
            log.info("已删除 %d 段超过 %d 小时的录音", removed, hours)
        trash_removed = await database(rt.store.purge_trash, None, utcnow() - timedelta(days=30))
        if trash_removed:
            log.info("已清理 %d 条超过 30 天的回收站记录", trash_removed)
        receipts = await database(
            rt.store.purge_receipts, utcnow() - timedelta(days=RECEIPT_RETENTION_DAYS)
        )
        if receipts:
            log.info("已清理 %d 条超过 %d 天的录音上传回执", receipts, RECEIPT_RETENTION_DAYS)
        audit_removed = await database(rt.store.purge_input_audit, utcnow() - timedelta(days=90))
        if audit_removed:
            log.info("已清理 %d 条超过 90 天的目录访问审计记录", audit_removed)

    async def release_idle() -> None:
        pipeline = rt.ingest.pipeline
        for obj in (
            pipeline.asr,
            getattr(pipeline.labeler, "embedder", None),
            getattr(pipeline.labeler, "diarizer", None),
            getattr(rt.admin, "_embedder", None),
            rt.semantic,
            rt.narration,
        ):
            resource = getattr(obj, "_resource", None)
            if resource:
                await database(resource.release_idle)
        if getattr(rt, "ocr", None):
            await database(rt.ocr.release_idle, 120)

    async def auto_backup() -> None:
        created = await database(
            rt.store.auto_backup, rt.cfg.backups_dir, 7, utcnow(), rt.cfg.tzinfo(),
        )
        if created is not None:
            await database(rt.store.set_status, "last_backup", to_iso(utcnow()))
            log.info("已创建 12 小时自动快照备份: %s", created.name)

    async def check_updates() -> None:
        if rt.updater is not None and rt.cfg.updates.check_enabled and not os.environ.get("PYTEST_CURRENT_TEST"):
            await database(rt.updater.check_now)

    plugin_jobs: list[BackgroundJob] = []
    for plugin in rt.registry.all():
        if plugin.background_jobs is not None:
            plugin_jobs.extend(plugin.background_jobs(rt))

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        rt.admin.preparation.recover_startup()
        loop = asyncio.get_running_loop()
        rt.service.context.wake_organizer = lambda: loop.call_soon_threadsafe(context_wake.set)
        rt.service.context.wake_insights = lambda: loop.call_soon_threadsafe(insights_wake.set)
        rt.summarizer.wake_history = lambda: loop.call_soon_threadsafe(summary_wake.set)

        def periodic(seconds, fn, name, wake=None):
            return asyncio.create_task(_every(seconds, fn, name, rt.store, wake))

        def interval():
            return rt.cfg.summarize_interval_minutes * 60

        if rt.enabled("transcription"):
            rt.ingest.pipeline.enable_upload_coalescing()
            await database(rt.ingest.pipeline.flush_upload_queue, force=False)

        tasks = [
            periodic(HEARTBEAT_S, beat, "heartbeat"),
            periodic(2, flush_uploads, "upload-coalesce"),
            periodic(interval, summarize, "summarize", summary_wake),
            periodic(interval, organize_context, "context", context_wake),
            periodic(interval, organize_work, "work"),
            periodic(900, review_projects, "project-review"),
            periodic(900, run_proactive_insights, "proactive-insights", insights_wake),
            periodic(5, match_history, "voice-history"),
            periodic(60, release_idle, "release-idle"),
            periodic(60, review_journal, "review-journal", review_wake),
            periodic(PURGE_EVERY_S, purge, "purge"),
            periodic(PURGE_EVERY_S, auto_backup, "backup"),
            periodic(60, prune_pairings, "pairing-cleanup"),
            periodic(6 * 3600, check_updates, "update-check"),
            *(periodic(job.interval, job.fn, job.name) for job in plugin_jobs),
        ]
        sources = [asyncio.create_task(_run_local_source(rt, s)) for s in local_sources or []]
        if rt.sources is not None:
            rt.sources.bind(asyncio.get_running_loop())
            local_client = rt.store.active_local_desktop_recorder()
            if local_client:
                rt.sources.set_local_client(local_client)
            rt.sources.apply(rt.effective_mic(), startup=True)
        async with mcp_session:
            try:
                yield
            finally:
                try:
                    rt.service.context.wake_organizer = None
                    rt.service.context.wake_insights = None
                    rt.summarizer.wake_history = None
                    rt.llm_queue.shutdown()
                    if context_retry_handle is not None:
                        context_retry_handle.cancel()
                    if insights_retry_handle is not None:
                        insights_retry_handle.cancel()
                    await _shutdown(rt, sources, tasks, plugins=rt.registry.all())
                except BaseException:
                    raise

    app = FastAPI(title="Locket", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None,
                  default_response_class=Utf8JSONResponse)  # fmt: skip
    app.state.require_access_token = lambda: rt.cfg.require_access_token
    app.state.password_hash = lambda: rt.cfg.password_hash

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> Response:
        """把各模块抛出的 HTTPException 统一成错误码契约;原响应头(如 X-Locket-Error)保留。"""
        headers = {str(k): str(v) for k, v in (exc.headers or {}).items()}
        code = next((v for k, v in headers.items() if k.lower() == ERROR_HEADER.lower()), "") or code_for_status(
            exc.status_code
        )
        message = exc.detail if isinstance(exc.detail, str) else "请求失败"
        if code in RECORDING_MESSAGES:  # 录音通道的说明有中英文两版
            message = recording_message(code, request.headers)
        return json_error(exc.status_code, code, message, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> Response:
        """参数校验失败也带稳定错误码,前端按 invalid_input 提示。"""
        errors = exc.errors()
        loc = errors[0].get("loc", ()) if errors else ()
        field = ".".join(str(part) for part in loc if part != "body")
        return json_error(
            422, "invalid_input", f"参数 {field} 不合法" if field else "参数不合法",
            params={"field": field} if field else None,
        )

    for plugin in rt.registry.all():
        if plugin.register_routes is not None:
            plugin.register_routes(app, rt)
    app.include_router(admin_router(rt.admin, rt.store, rt.service))
    app.include_router(web_router(lambda: rt.cfg.updates))
    app.mount("/web", web_static(), name="web")
    app.include_router(dashboard_router(rt.store, rt.service, rt.status))
    app.include_router(skill_router(mcp, rt.service, rt.store.verify_token))
    app.include_router(oauth_router(
        rt.store,
        rt.admin,
        public_url_fn=lambda: rt.cfg.public_url,
        require_token_fn=lambda: rt.cfg.require_access_token,
        password_hash_fn=lambda: rt.cfg.password_hash,
    ))
    app.router.routes.extend(mcp_routes)
    return app


async def _shutdown(
    rt: Runtime,
    sources: list[asyncio.Task[None]],
    tasks: list[asyncio.Task[None]],
    *,
    plugins: Iterable[Any] = (),
) -> None:
    """先停音频来源,把未完成的分段送去识别,等队列清空与插件退出,再关数据库。"""
    log.info("正在停止:处理剩余的音频…")
    all_tasks = sources + tasks
    for t in all_tasks:
        t.cancel()
    if all_tasks:
        try:
            await asyncio.wait_for(asyncio.gather(*all_tasks, return_exceptions=True), timeout=SHUTDOWN_TASKS_TIMEOUT_S)
        except TimeoutError:
            stuck = [t.get_name() for t in all_tasks if not t.done()]
            log.warning("停止时仍有 %d 个后台任务未在 %.1fs 内退出: %s", len(stuck), SHUTDOWN_TASKS_TIMEOUT_S, ", ".join(stuck))
    if rt.sources is not None:
        try:
            await asyncio.wait_for(rt.sources.shutdown(), timeout=SHUTDOWN_STEP_TIMEOUT_S)
        except TimeoutError:
            log.warning("停止时音频来源关闭超过 %.1fs，继续退出", SHUTDOWN_STEP_TIMEOUT_S)
    prep = getattr(rt.admin, "preparation", None)
    if prep and prep.thread and prep.thread.is_alive():
        prep.cancel.set()
        await asyncio.to_thread(prep.thread.join, SHUTDOWN_STEP_TIMEOUT_S)
    updater = getattr(rt, "updater", None)
    updater_thread = getattr(updater, "_thread", None)
    if updater_thread is not None and updater_thread.is_alive():
        await asyncio.to_thread(updater_thread.join, SHUTDOWN_STEP_TIMEOUT_S)
    try:
        await asyncio.wait_for(asyncio.to_thread(rt.ingest.shutdown, SHUTDOWN_TIMEOUT_S), timeout=SHUTDOWN_TIMEOUT_S + 5.0)
    except TimeoutError:
        log.warning("停止时录音管线刷新超过 %.1fs，继续退出", SHUTDOWN_TIMEOUT_S + 5.0)
    for plugin in plugins:
        if plugin.on_shutdown is not None:
            try:
                res = plugin.on_shutdown(rt)
                if inspect.isawaitable(res):
                    await asyncio.wait_for(res, timeout=SHUTDOWN_STEP_TIMEOUT_S)
            except Exception:
                log.exception("插件 %s 关闭失败", plugin.id)
    try:
        await asyncio.wait_for(asyncio.to_thread(mark_stopped, rt.store), timeout=SHUTDOWN_STEP_TIMEOUT_S)
    except Exception:  # noqa: BLE001
        log.warning("停止时写入停止状态超时或失败，继续关闭数据库")
    try:
        await asyncio.wait_for(asyncio.to_thread(rt.store.close), timeout=SHUTDOWN_STEP_TIMEOUT_S)
    except Exception:  # noqa: BLE001
        log.warning("停止时关闭数据库超时或失败，直接退出")
    log.info("已停止")


def startup_banner(rt: Runtime, now: datetime | None = None) -> list[str]:
    from .config import describe_privacy
    from .i18n import tr
    from .status import storage_check

    cfg = rt.cfg
    lines = [tr("Locket 已启动", "Locket is running"), *describe_privacy(cfg), tr("数据目录: ", "Data folder: ") + str(cfg.data_dir)]
    ok, warning = storage_check(cfg.data_dir)
    if not ok and warning:
        lines.append("!" * 60)
        lines.append(tr("警告: ", "Warning: ") + warning)
        lines.append("!" * 60)
    host = "localhost" if cfg.server.host in {"127.0.0.1", "0.0.0.0", "::"} else cfg.server.host
    lines.append(tr("管理后台: ", "Admin console: ") + f"http://{host}:{cfg.server.port}/")
    lines.append(f"MCP (HTTP): http://{host}:{cfg.server.port}/mcp")
    mic = rt.sources.status() if rt.sources else None
    if mic and mic["state"] == "unavailable":
        lines.append(tr(f"电脑麦克风: 不使用({mic['error']})", "Laptop mic: not used"))
    elif rt.effective_mic().enabled and (not cfg.mic.auto_start or (mic and mic["state"] == "paused")):
        lines.append(tr("电脑麦克风: 已启用(待命未自动监听,在管理后台手动开启)", "Laptop mic: enabled, standby until started in the admin console"))
    elif rt.effective_mic().enabled:
        lines.append(tr("电脑麦克风: 开启,正在记录(在管理后台可以暂停)", "Laptop mic: on and recording (pause it in the admin console)"))
    else:
        lines.append(tr("电脑麦克风: 关闭(在管理后台打开)", "Laptop mic: off (turn it on in the admin console)"))
    if cfg.network_enabled and rt.enabled("transcription"):
        lines.append(tr("设备接入: ", "Device streaming: ") + f"ws://<LAN IP>:{cfg.server.port}/ws/audio")
        if cfg.server.host in {"127.0.0.1", "localhost", "::1"}:
            lines.append(tr("提示: 当前只监听本机。局域网设备要接入,在管理后台「网络接入」页打开「允许局域网设备接入」",
                            "Note: listening on this computer only. To let LAN devices in, turn on \"Allow LAN devices\" on the console's Network access page"))
    if cfg.xiaozhi.enabled:
        lines.append(tr("ESP32 请在控制台生成一次性配网地址", "Generate an ESP32 setup link in the console"))
    if not rt.store.list_tokens():
        lines.append(tr("还没有令牌。设备和 Agent 接入前,在管理后台「Agent 与令牌」页创建,或运行: locket token add <名称> --scope read,write",
                        "No tokens yet. Before connecting devices or agents, create one on the console's Agents & tokens page, or run: locket token add <name> --scope read,write"))
    return lines

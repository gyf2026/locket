"""组装 serve 进程:音频接入、总结定时任务、录音清理、心跳、看板、MCP HTTP。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from fastapi import FastAPI

from .asr import ASR, build_asr
from .config import Config, check_consent
from .dashboard import dashboard_router
from .ingest import AudioSource, Ingest, SourceUnavailable, audio_router
from .llm import ChatClient, build_chat_client
from .mcp_server import build_mcp, http_routes
from .service import MemoryService
from .speaker import SherpaEmbedder, SpeakerLabeler
from .status import HEARTBEAT_S, build_status, heartbeat, mark_stopped
from .store import Store
from .summarize import Summarizer
from .timeutil import to_iso, utcnow
from .tts import TTS, build_tts
from .xiaozhi import DeviceHub, ota_router, tz_offset_minutes

log = logging.getLogger(__name__)

PURGE_EVERY_S = 3600
SHUTDOWN_TIMEOUT_S = 20.0


@dataclass
class Runtime:
    cfg: Config
    store: Store
    ingest: Ingest
    service: MemoryService
    summarizer: Summarizer
    chat: ChatClient | None = None
    tts_factory: Callable[[], TTS] | None = None

    def status(self) -> dict[str, Any]:
        return build_status(self.store, self.cfg)


def build_runtime(
    cfg: Config, asr: ASR | None = None, chat: ChatClient | None = None, tts: TTS | None = None
) -> Runtime:
    """asr、chat、tts 为空时按配置创建;测试里传入假实现。TTS 在第一次说话时才加载。"""
    store = Store(cfg.db_path, cfg.audio_dir)
    asr = asr or build_asr(cfg)
    chat = chat if chat is not None else build_chat_client(cfg)
    tz = cfg.tzinfo()
    rt_holder: dict[str, Runtime] = {}
    service = MemoryService(store, tz, status_fn=lambda: rt_holder["rt"].status())
    check_consent(cfg)
    tts_factory = (lambda: tts) if tts is not None else (lambda: build_tts(cfg))
    ingest = Ingest(store, asr, labeler=build_labeler(cfg, store))
    rt = Runtime(cfg, store, ingest, service, Summarizer(store, chat, tz), chat, tts_factory)
    rt_holder["rt"] = rt
    return rt


def build_labeler(cfg: Config, store: Store) -> SpeakerLabeler | None:
    """配置关闭时不标注。打开时,没有录入声纹也不加载模型、不下载。"""
    if not cfg.speaker.enabled:
        return None
    return SpeakerLabeler(store, SherpaEmbedder(cfg.models_dir, cfg.speaker.model_url), cfg.speaker.threshold)


async def _every(seconds: float, fn: Callable[[], Awaitable[None]], name: str) -> None:
    while True:
        try:
            await fn()
        except Exception:  # noqa: BLE001 - 定时任务出错不能让服务退出
            log.exception("定时任务 %s 出错", name)
        await asyncio.sleep(seconds)


async def _run_local_source(rt: Runtime, source: AudioSource) -> None:
    try:
        await rt.ingest.run_source(source)
        log.info("音频来源 %s 已结束", source.name)
    except SourceUnavailable as err:
        log.error("音频来源 %s 不可用: %s", source.name, err)


def create_app(rt: Runtime, local_sources: list[AudioSource] | None = None) -> FastAPI:
    cfg = rt.cfg
    started_at = to_iso(utcnow())
    mcp = build_mcp(rt.service, rt.store.verify_token, default=None)
    mcp_routes, mcp_session = http_routes(mcp, rt.store.verify_token, host=cfg.server.host)

    async def beat() -> None:
        runtime = {
            "started_at": started_at,
            "listen": f"{cfg.server.host}:{cfg.server.port}",
            "sources": rt.ingest.sources_status(),
            "pipeline": rt.ingest.pipeline.stats(),
        }
        await asyncio.to_thread(heartbeat, rt.store, runtime)

    async def summarize() -> None:
        result = await asyncio.to_thread(rt.summarizer.tick, utcnow())
        if result["summaries"] or result["profiles"]:
            log.info("整理完成: 新摘要 %s 条,新画像 %s 条", result["summaries"], result["profiles"])

    async def purge() -> None:
        removed = await asyncio.to_thread(rt.store.purge_audio, utcnow(), cfg.audio_hours)
        if removed:
            log.info("已删除 %d 段超过 %d 小时的录音", removed, cfg.audio_hours)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        tasks = [
            asyncio.create_task(_every(HEARTBEAT_S, beat, "heartbeat")),
            asyncio.create_task(_every(cfg.summarize_interval_minutes * 60, summarize, "summarize")),
            asyncio.create_task(_every(PURGE_EVERY_S, purge, "purge")),
        ]
        sources = [asyncio.create_task(_run_local_source(rt, s)) for s in local_sources or []]
        async with mcp_session:
            try:
                yield
            finally:
                await _shutdown(rt, sources, tasks)

    app = FastAPI(title="Locket", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    if cfg.network_enabled:
        app.include_router(audio_router(rt.ingest, rt.store))
    if cfg.xiaozhi.enabled:
        hub = DeviceHub(rt.store, rt.ingest, rt.service, rt.chat, rt.tts_factory or (lambda: build_tts(cfg)),
                        cfg.xiaozhi.wake_words)  # fmt: skip
        app.include_router(ota_router(rt.store, cfg.xiaozhi.websocket_url, lambda: tz_offset_minutes(cfg.tzinfo())))
        app.include_router(hub.router())
    app.include_router(dashboard_router(rt.store, rt.service, rt.status))
    app.router.routes.extend(mcp_routes)
    return app


async def _shutdown(rt: Runtime, sources: list[asyncio.Task[None]], tasks: list[asyncio.Task[None]]) -> None:
    """先停音频来源,把未完成的分段送去识别,等队列清空,再关数据库。"""
    log.info("正在停止:处理剩余的音频…")
    for t in sources + tasks:
        t.cancel()
    await asyncio.gather(*sources, *tasks, return_exceptions=True)
    await asyncio.to_thread(rt.ingest.shutdown, SHUTDOWN_TIMEOUT_S)
    await asyncio.to_thread(mark_stopped, rt.store)
    rt.store.close()
    log.info("已停止")


def startup_banner(rt: Runtime, now: datetime | None = None) -> list[str]:
    from .config import describe_privacy
    from .status import storage_check

    cfg = rt.cfg
    lines = ["Locket 已启动", *describe_privacy(cfg), f"数据目录: {cfg.data_dir}"]
    ok, warning = storage_check(cfg.data_dir)
    if not ok and warning:
        lines.append("!" * 60)
        lines.append("警告: " + warning)
        lines.append("!" * 60)
    host = "localhost" if cfg.server.host in {"127.0.0.1", "0.0.0.0", "::"} else cfg.server.host
    lines.append(f"看板: http://{host}:{cfg.server.port}/")
    lines.append(f"MCP (HTTP): http://{host}:{cfg.server.port}/mcp")
    if cfg.network_enabled:
        lines.append(f"设备接入: ws://<本机局域网 IP>:{cfg.server.port}/ws/audio")
        if cfg.server.host in {"127.0.0.1", "localhost", "::1"}:
            lines.append("提示: 当前只监听本机。设备要接入,请把 [server] host 改为 0.0.0.0")
    if cfg.xiaozhi.enabled:
        lines.append(f"小智设备: 配网时把 OTA 地址填成 http://<本机局域网 IP>:{cfg.server.port}/xiaozhi/ota/")
    if not rt.store.list_tokens():
        lines.append("还没有令牌。设备和 Agent 接入前先运行: locket token add <名称> --scope read,write")
    return lines

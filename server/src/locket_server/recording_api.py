"""Short, authenticated PCM uploads shared by desktop recorders and embedded devices."""

from __future__ import annotations

import asyncio
import errno
import logging
import os
import re
import sqlite3
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from . import __version__
from .audio import BYTES_PER_SECOND, duration_s, write_wav
from .errors import ERROR_HEADER, PAUSE_REASONS, RECORDING_MESSAGES, json_error, recording_message
from .ingest import Ingest, RecordingConflict, audio_filename, bearer_token, recording_storage_full
from .network import LOOPBACK, is_local_request
from .permissions import has_scope
from .sources import SourceManager
from .speaker import EnrollError, enroll
from .store import Store
from .timeutil import to_user_iso, tz_name, utcnow

log = logging.getLogger(__name__)
MAX_RECORDING_BYTES = BYTES_PER_SECOND * 60
# 设备时钟偏差超过这个时长时,按设备自己报的"当前时间"校正录音时间。
CLOCK_SKEW_TOLERANCE = timedelta(minutes=1)
MAX_VOICE_CAPTURE_BYTES = 4 * 1024 * 1024
# 声纹录入的朗读文本,由服务端统一维护:桌面端、固件和网页都从这里取,不再各自硬编码(需求 28.7)。
VOICE_SAMPLE_TEXT = (
    "以下是录制声纹，不需要保存到记忆。清晨的风吹过街角，路边的小店刚刚开门。"
    "我沿着河边慢慢走，看见树影落在水面上。走过那座小桥之后，我停下来听了一会儿鸟叫。"
)


def _recording_error(status: int, code: str, headers: Any = None, **extra: Any) -> Response:
    """设备通道的错误。旧客户端和固件只看状态码与 X-Locket-Error 头;body 带统一错误码。"""
    return json_error(
        status, code, recording_message(code, headers), headers={ERROR_HEADER: code}, extra=extra or None,
    )


def save_pending_voice_sample(
    store: Store,
    name: str,
    device_kind: str,
    pcm: bytes,
    embedder_fn: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """Validate raw 16kHz 16-bit mono PCM, extract vector if embedder is ready, save WAV & queue for confirmation."""
    if not pcm or len(pcm) % 2:
        raise ValueError("音频应为 16kHz、16bit 单声道 PCM")
    if len(pcm) > MAX_VOICE_CAPTURE_BYTES:
        raise ValueError("录音太长，请控制在 2 分钟以内")
    seconds = duration_s(pcm)
    embedder = embedder_fn() if embedder_fn is not None else None
    vector_bytes: bytes | None = None
    dim = 0
    model = ""
    if embedder is not None:
        try:
            vector = enroll(pcm, embedder, min_seconds=3.0)
        except EnrollError as err:
            raise ValueError(str(err)) from None
        vector_bytes = vector.astype("<f4").tobytes()
        dim = int(vector.shape[0])
        model = str(embedder.model_name)
    now = utcnow()
    started_at = now - timedelta(seconds=seconds)
    source_id = store.ensure_source(name, "device")
    filename = audio_filename(started_at, name)
    path = store.audio_dir / filename
    try:
        write_wav(path, pcm)
        with path.open("r+b") as saved:
            os.fsync(saved.fileno())
        if os.name != "nt":
            fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        audio_id, pending_id = store.save_pending_voice_capture(
            source_id, filename, started_at, seconds, name, device_kind, vector_bytes, dim, model,
        )
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return {
        "ok": True,
        "pending_id": pending_id,
        "audio_id": audio_id,
        "source": name,
        "duration_s": round(seconds, 2),
        "has_vector": vector_bytes is not None,
    }


def _correct_device_clock(at: datetime, device_now_ms: str) -> datetime:
    """设备时钟不准时,用它上传时自己报的当前时间校正录音时间。

    偏差 = 服务端当前时间 - 设备当前时间。离线补传的旧录音设备时间是对的,偏差接近 0,不会被挪动。
    头缺失或不合法时照旧用设备时间。先校正再校验时间范围,设备时钟偏快也不会被当成非法时间拒绝。
    """
    if not device_now_ms:
        return at
    try:
        device_now = datetime.fromtimestamp(int(device_now_ms) / 1000, UTC)
    except (ValueError, OverflowError, OSError):
        return at
    skew = utcnow() - device_now
    if abs(skew) <= CLOCK_SKEW_TOLERANCE:
        return at
    try:
        corrected = at + skew
    except OverflowError:
        return at
    log.info("设备时钟偏差 %d 秒,已按偏差校正录音时间", round(skew.total_seconds()))
    return corrected


async def save_recording_request(request: Request, ingest: Ingest, name: str) -> Response:
    if ingest.is_paused(name):
        return _recording_error(503, "recording_paused")

    headers = request.headers
    recording_id = headers.get("recording-id", "")
    if not re.fullmatch(r"[a-f0-9]{24}", recording_id):
        return _recording_error(400, "invalid_recording", headers)
    try:
        device_at = datetime.fromtimestamp(int(headers.get("recorded-at-ms", "")) / 1000, UTC)
    except (ValueError, OverflowError, OSError):
        return _recording_error(400, "invalid_recording", headers)
    at = _correct_device_clock(device_at, headers.get("device-now-ms", ""))
    if not datetime(2020, 1, 1, tzinfo=UTC) <= at <= utcnow() + timedelta(minutes=2):
        return _recording_error(400, "invalid_recording", headers)
    pcm = bytearray()
    async for chunk in request.stream():
        if len(pcm) + len(chunk) > MAX_RECORDING_BYTES:
            return _recording_error(413, "recording_too_large", headers)
        pcm.extend(chunk)
    if not pcm or len(pcm) % 2:
        return _recording_error(400, "invalid_recording", headers)
    try:
        saved = await asyncio.to_thread(
            ingest.pipeline.store_recording, name, recording_id, bytes(pcm), at, device_at=device_at,
        )
    except RecordingConflict:
        return _recording_error(409, "recording_conflict", headers)
    except Exception as err:  # The device retains the clip and retries on a non-204 response.
        if (getattr(err, "errno", None) in {errno.ENOSPC, getattr(errno, "EDQUOT", -1)}
                or getattr(err, "winerror", None) in {39, 112}
                or getattr(err, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL):
            ingest.pipeline.store.write_failure = ingest.pipeline.store.write_failure or time.time()
            log.warning("录音存储空间不足，客户端保留原件等待重试")
            return _recording_error(507, "recording_storage_full", headers)
        log.error("录音保存失败: %s", type(err).__name__)
        return _recording_error(503, "recording_unavailable", headers)
    if saved:
        ingest.note_recording_received(name, len(pcm))
    return Response(status_code=204)


def desktop_recording_router(
    store: Store, ingest: Ingest, enabled: Callable[[], bool], require_token: Callable[[], bool],
    sources: SourceManager | None, embedder_fn: Callable[[], Any] | None = None,
    tz_fn: Callable[[], tzinfo] | None = None,
    voice_enabled: Callable[[], bool] = lambda: True,
) -> APIRouter:
    router = APIRouter()
    tz = tz_fn or (lambda: datetime.now().astimezone().tzinfo or UTC)

    async def resolve_source(request: Request) -> str:
        """只做鉴权,不检查开关和暂停:状态接口要能报告暂停原因,而不是只给一个 503。"""
        auth = request.headers.get("authorization")
        peer = request.client.host if request.client else None
        if (
            request.query_params.get("client") != "phone" and not auth and not require_token() and request.url.hostname in LOOPBACK
            and is_local_request(peer, request.headers)
        ):
            platform = {"darwin": "macos", "win32": "windows"}.get(sys.platform, "desktop")
            return f"recorder-local-{platform}"
        token = bearer_token(auth)
        principal = await asyncio.to_thread(store.verify_token, token) if token else None
        if principal is None:
            raise HTTPException(
                401, RECORDING_MESSAGES["recording_unauthorized"], headers={ERROR_HEADER: "recording_unauthorized"},
            )
        if (
            await asyncio.to_thread(store.token_client_type, principal.name) == "desktop-console"
            or not has_scope(principal, "transcript:write")
        ):
            raise HTTPException(
                403, RECORDING_MESSAGES["recording_forbidden"], headers={ERROR_HEADER: "recording_forbidden"},
            )
        return principal.name

    def pause_reason(name: str) -> str | None:
        if not enabled():
            return "recording_disabled"
        return "recording_paused" if ingest.is_paused(name) else None

    async def recording_source(request: Request) -> str:
        """上传通道:鉴权后检查开关和暂停,不可用时抛 503。"""
        name = await resolve_source(request)
        reason = pause_reason(name)
        if reason:
            if reason == "recording_paused":
                ingest.note_recording_contact(name)
            raise HTTPException(503, RECORDING_MESSAGES[reason], headers={ERROR_HEADER: reason})
        return name

    @router.get("/api/recordings/status", include_in_schema=False)
    async def recording_status(request: Request) -> Response:
        """返回 ready、version、paused_reason、source_name、server_time 和 timezone(需求 28.3)。

        暂停或关闭时仍返回 503:旧客户端靠状态码和 X-Locket-Error 头判断,body 里 ready 为 false 并写明原因。
        """
        name = await resolve_source(request)
        reason = pause_reason(name)
        if reason is None and await asyncio.to_thread(recording_storage_full, store, MAX_RECORDING_BYTES):
            reason = "recording_storage_full"
        if reason is None:
            capturing = {"on": True, "off": False}.get(request.query_params.get("capture") or "")
            first_verified = ingest.note_recording_heartbeat(name, capturing=capturing)
            if first_verified:
                await asyncio.to_thread(store.note_recorder_verified, name)
            if sources is not None and await asyncio.to_thread(store.is_local_desktop_token, name):
                sources.set_local_client(name)
        elif reason == "recording_paused":
            ingest.note_recording_contact(name)
        now = utcnow()
        user_tz = tz()
        data: dict[str, Any] = {
            "ready": reason is None,
            "version": __version__,
            "paused_reason": PAUSE_REASONS.get(reason or "", None),
            "source_name": name,
            "server_time": to_user_iso(now, user_tz),
            "server_time_ms": int(now.timestamp() * 1000),
            "timezone": tz_name(user_tz),
        }
        headers = {"Cache-Control": "no-store"}
        if reason is not None:
            return json_error(
                507 if reason == "recording_storage_full" else 503, reason, recording_message(reason, request.headers),
                headers={**headers, ERROR_HEADER: reason}, extra=data,
            )
        return JSONResponse(data, headers=headers)

    @router.post("/api/recordings", include_in_schema=False)
    async def desktop_recording(request: Request) -> Response:
        name = await recording_source(request)
        if await asyncio.to_thread(recording_storage_full, store):
            # Do not write heartbeat metadata on a full volume. The pipeline can
            # still acknowledge an existing receipt without saving another WAV.
            return await save_recording_request(request, ingest, name)
        first_verified = ingest.note_recording_heartbeat(name)
        if first_verified:
            await asyncio.to_thread(store.note_recorder_verified, name)
        if sources is not None and await asyncio.to_thread(store.is_local_desktop_token, name):
            sources.set_local_client(name)
        return await save_recording_request(request, ingest, name)

    @router.get("/api/recordings/voice-sample", include_in_schema=False)
    async def voice_sample_text(request: Request) -> Response:
        """返回声纹录入的朗读文本。鉴权同上传通道,暂停时也可用。"""
        await resolve_source(request)
        return JSONResponse({"sample_text": VOICE_SAMPLE_TEXT}, headers={"Cache-Control": "no-store"})

    @router.post("/api/recordings/voice-sample", include_in_schema=False)
    async def upload_voice_sample(request: Request) -> Response:
        name = await resolve_source(request)
        if not voice_enabled() or ingest.is_paused(name):
            return _recording_error(503, "recording_disabled", request.headers)
        if await asyncio.to_thread(recording_storage_full, store):
            return _recording_error(507, "recording_storage_full", request.headers)
        first_verified = ingest.note_recording_heartbeat(name)
        if first_verified:
            await asyncio.to_thread(store.note_recorder_verified, name)
        if sources is not None and await asyncio.to_thread(store.is_local_desktop_token, name):
            sources.set_local_client(name)
        pcm = bytearray()
        async for chunk in request.stream():
            if len(pcm) + len(chunk) > MAX_VOICE_CAPTURE_BYTES:
                return json_error(413, "payload_too_large", "录音太长，请控制在 2 分钟以内")
            pcm.extend(chunk)
        if not pcm or len(pcm) % 2:
            return json_error(400, "invalid_input", "音频应为 16kHz、16bit 单声道 PCM")
        if await asyncio.to_thread(recording_storage_full, store, len(pcm)):
            return _recording_error(507, "recording_storage_full", request.headers)
        device_kind = (await asyncio.to_thread(store.token_client_type, name)) or "desktop"
        try:
            result = await asyncio.to_thread(
                save_pending_voice_sample, store, name, device_kind, bytes(pcm), embedder_fn,
            )
        except ValueError as err:
            return json_error(400, "invalid_input", str(err))
        ingest.note_recording_heartbeat(name)
        return JSONResponse(result)

    @router.api_route("/api/recordings/local-mic/{lease}", methods=["POST", "DELETE"], include_in_schema=False)
    async def local_mic_handoff(request: Request, lease: str) -> Response:
        peer = request.client.host if request.client else None
        if (
            request.url.hostname not in LOOPBACK or not is_local_request(peer, request.headers)
            or "origin" in request.headers or request.headers.get("x-locket-recorder") != "1"
        ):
            return Response(status_code=403)
        if not re.fullmatch(r"[a-f0-9]{32}", lease):
            return Response(status_code=400)
        if sources is not None:
            if request.method == "DELETE":
                sources.release_desktop(lease)
            elif not await sources.hold_for_desktop(lease):
                return Response(status_code=409)
        return Response(status_code=204)

    @router.post("/api/recordings/phone", include_in_schema=False)
    async def claim_phone(payload: dict) -> Response:
        secret = str(payload.get("secret", ""))
        if not re.fullmatch(r"[A-Za-z0-9_-]{20,80}", secret):
            return _recording_error(404, "pairing_expired")
        return await claim_desktop_pairing(secret, phone=True)

    @router.post("/api/recordings/pair/{secret}", include_in_schema=False)
    async def claim_desktop(secret: str) -> Response:
        return await claim_desktop_pairing(secret, phone=False)

    async def claim_desktop_pairing(secret: str, *, phone: bool) -> Response:
        if not re.fullmatch(r"[A-Za-z0-9_-]{20,80}", secret):
            return _recording_error(404, "pairing_expired")
        claimed = await asyncio.to_thread(store.claim_desktop_pairing_link, secret, phone=phone)
        if claimed is None:
            return _recording_error(404, "pairing_expired")
        try:
            config = await asyncio.to_thread(
                store.issue_desktop_recorder_config,
                platform=claimed["platform"],
                name=claimed["name"],
                base=claimed["base"],
                via=claimed["via"],
                console=claimed["console"],
                require_token=require_token(),
                created_by=claimed["created_by"] or "owner",
            )
        except ValueError:
            return _recording_error(409, "pairing_conflict")
        if claimed["platform"] in {"macos", "windows"} and claimed["via"] == "local" and sources is not None:
            sources.set_local_client(config["name"])
        await asyncio.to_thread(
            store.add_admin_log,
            claimed["created_by"] or "owner",
            "claim_desktop_pairing",
            f"name={config['name']} via={claimed['via']}",
        )
        return JSONResponse(config, headers={"Cache-Control": "no-store"})

    return router

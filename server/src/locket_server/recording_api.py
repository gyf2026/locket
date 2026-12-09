"""Short, authenticated PCM uploads shared by desktop recorders and embedded devices."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from .audio import BYTES_PER_SECOND, duration_s, write_wav
from .ingest import Ingest, RecordingConflict, audio_filename, bearer_token
from .network import LOOPBACK, is_local_request
from .permissions import has_scope
from .sources import SourceManager
from .speaker import EnrollError, enroll
from .store import Store
from .timeutil import utcnow

log = logging.getLogger(__name__)
MAX_RECORDING_BYTES = BYTES_PER_SECOND * 15
MAX_VOICE_CAPTURE_BYTES = 4 * 1024 * 1024


ERROR_HEADER = "X-Locket-Error"


def _recording_error(status: int, code: str) -> Response:
    """Keep the status codes used by older desktop clients and firmware."""
    return Response(status_code=status, headers={ERROR_HEADER: code})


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


async def save_recording_request(request: Request, ingest: Ingest, name: str) -> Response:
    if ingest.is_paused(name):
        return _recording_error(503, "recording_paused")

    headers = request.headers
    recording_id = headers.get("recording-id", "")
    if not re.fullmatch(r"[a-f0-9]{24}", recording_id):
        return _recording_error(400, "invalid_recording")
    try:
        at = datetime.fromtimestamp(int(headers.get("recorded-at-ms", "")) / 1000, UTC)
    except (ValueError, OverflowError, OSError):
        return _recording_error(400, "invalid_recording")
    if not datetime(2020, 1, 1, tzinfo=UTC) <= at <= utcnow() + timedelta(minutes=2):
        return _recording_error(400, "invalid_recording")
    pcm = bytearray()
    async for chunk in request.stream():
        if len(pcm) + len(chunk) > MAX_RECORDING_BYTES:
            return _recording_error(413, "recording_too_large")
        pcm.extend(chunk)
    if not pcm or len(pcm) % 2:
        return _recording_error(400, "invalid_recording")
    try:
        saved = await asyncio.to_thread(ingest.pipeline.store_recording, name, recording_id, bytes(pcm), at)
    except RecordingConflict:
        return _recording_error(409, "recording_conflict")
    except Exception as err:  # The device retains the clip and retries on a non-204 response.
        log.error("录音保存失败: %s", type(err).__name__)
        return _recording_error(503, "recording_unavailable")
    if saved:
        ingest.note_recording_received(name, len(pcm))
    return Response(status_code=204)


def desktop_recording_router(
    store: Store, ingest: Ingest, enabled: Callable[[], bool], require_token: Callable[[], bool],
    sources: SourceManager | None, embedder_fn: Callable[[], Any] | None = None,
) -> APIRouter:
    router = APIRouter()

    async def recording_source(request: Request) -> str:
        auth = request.headers.get("authorization")
        peer = request.client.host if request.client else None
        if (
            request.query_params.get("client") != "phone" and not auth and not require_token() and request.url.hostname in LOOPBACK
            and is_local_request(peer, request.headers)
        ):
            platform = {"darwin": "macos", "win32": "windows"}.get(sys.platform, "desktop")
            name = f"recorder-local-{platform}"
        else:
            token = bearer_token(auth)
            principal = await asyncio.to_thread(store.verify_token, token) if token else None
            if principal is None:
                raise HTTPException(401, "需要录音上传令牌", headers={ERROR_HEADER: "recording_unauthorized"})
            if (
                await asyncio.to_thread(store.token_client_type, principal.name) == "desktop-console"
                or not has_scope(principal, "transcript:write")
            ):
                raise HTTPException(403, "令牌没有录音上传权限", headers={ERROR_HEADER: "recording_forbidden"})
            name = principal.name
        if not enabled():
            raise HTTPException(503, "录音接入已暂停", headers={ERROR_HEADER: "recording_disabled"})
        if ingest.is_paused(name):
            ingest.note_recording_contact(name)
            raise HTTPException(503, "录音接入已暂停", headers={ERROR_HEADER: "recording_paused"})
        return name

    @router.get("/api/recordings/status", include_in_schema=False)
    async def recording_status(request: Request) -> JSONResponse:
        name = await recording_source(request)
        capture = request.query_params.get("capture")
        capturing = {"on": True, "off": False}.get(capture or "")
        first_verified = ingest.note_recording_heartbeat(name, capturing=capturing)
        if first_verified:
            await asyncio.to_thread(store.note_recorder_verified, name)
        if sources is not None and await asyncio.to_thread(store.is_local_desktop_token, name):
            sources.set_local_client(name)
        data: dict[str, bool | str] = {"ready": True}
        if request.query_params.get("client") == "phone":
            data["source_name"] = name
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    @router.post("/api/recordings", include_in_schema=False)
    async def desktop_recording(request: Request) -> Response:
        name = await recording_source(request)
        first_verified = ingest.note_recording_heartbeat(name)
        if first_verified:
            await asyncio.to_thread(store.note_recorder_verified, name)
        if sources is not None and await asyncio.to_thread(store.is_local_desktop_token, name):
            sources.set_local_client(name)
        return await save_recording_request(request, ingest, name)

    @router.post("/api/recordings/voice-sample", include_in_schema=False)
    async def upload_voice_sample(request: Request) -> Response:
        name = await recording_source(request)
        first_verified = ingest.note_recording_heartbeat(name)
        if first_verified:
            await asyncio.to_thread(store.note_recorder_verified, name)
        if sources is not None and await asyncio.to_thread(store.is_local_desktop_token, name):
            sources.set_local_client(name)
        pcm = bytearray()
        async for chunk in request.stream():
            if len(pcm) + len(chunk) > MAX_VOICE_CAPTURE_BYTES:
                return JSONResponse({"error": "录音太长，请控制在 2 分钟以内"}, status_code=413)
            pcm.extend(chunk)
        if not pcm or len(pcm) % 2:
            return JSONResponse({"error": "音频应为 16kHz、16bit 单声道 PCM"}, status_code=400)
        device_kind = (await asyncio.to_thread(store.token_client_type, name)) or "desktop"
        try:
            result = await asyncio.to_thread(
                save_pending_voice_sample, store, name, device_kind, bytes(pcm), embedder_fn,
            )
        except ValueError as err:
            return JSONResponse({"error": str(err)}, status_code=400)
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

    @router.post("/api/recordings/pair/{secret}", include_in_schema=False)
    async def claim_desktop_pairing(secret: str) -> Response:
        if not re.fullmatch(r"[A-Za-z0-9_-]{20,80}", secret):
            return _recording_error(404, "pairing_expired")
        claimed = await asyncio.to_thread(store.claim_desktop_pairing_link, secret)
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
        if claimed["via"] == "local" and sources is not None:
            sources.set_local_client(config["name"])
        await asyncio.to_thread(
            store.add_admin_log,
            claimed["created_by"] or "owner",
            "claim_desktop_pairing",
            f"name={config['name']} via={claimed['via']}",
        )
        return JSONResponse(config, headers={"Cache-Control": "no-store"})

    return router

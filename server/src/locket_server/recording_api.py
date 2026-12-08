"""Short, authenticated PCM uploads shared by desktop recorders and embedded devices."""

from __future__ import annotations

import asyncio
import logging
import re
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from .audio import BYTES_PER_SECOND
from .ingest import Ingest, RecordingConflict, bearer_token
from .network import LOOPBACK, is_local_request
from .permissions import has_scope
from .sources import SourceManager
from .store import Store
from .timeutil import utcnow

log = logging.getLogger(__name__)
MAX_RECORDING_BYTES = BYTES_PER_SECOND * 15


async def save_recording_request(request: Request, ingest: Ingest, name: str) -> Response:
    if ingest.is_paused(name):
        return Response(status_code=503)

    headers = request.headers
    recording_id = headers.get("recording-id", "")
    if not re.fullmatch(r"[a-f0-9]{24}", recording_id):
        return Response(status_code=400)
    try:
        at = datetime.fromtimestamp(int(headers.get("recorded-at-ms", "")) / 1000, UTC)
    except (ValueError, OverflowError, OSError):
        return Response(status_code=400)
    if not datetime(2020, 1, 1, tzinfo=UTC) <= at <= utcnow() + timedelta(minutes=2):
        return Response(status_code=400)
    pcm = bytearray()
    async for chunk in request.stream():
        if len(pcm) + len(chunk) > MAX_RECORDING_BYTES:
            return Response(status_code=413)
        pcm.extend(chunk)
    if not pcm or len(pcm) % 2:
        return Response(status_code=400)
    try:
        saved = await asyncio.to_thread(ingest.pipeline.store_recording, name, recording_id, bytes(pcm), at)
    except RecordingConflict:
        return Response(status_code=409)
    except Exception as err:  # The device retains the clip and retries on a non-204 response.
        log.error("录音保存失败: %s", type(err).__name__)
        return Response(status_code=503)
    if saved:
        ingest.note_recording_received(name, len(pcm))
    return Response(status_code=204)


def desktop_recording_router(
    store: Store, ingest: Ingest, enabled: Callable[[], bool], require_token: Callable[[], bool],
    sources: SourceManager | None,
) -> APIRouter:
    router = APIRouter()

    async def recording_source(request: Request) -> str:
        auth = request.headers.get("authorization")
        peer = request.client.host if request.client else None
        if (
            not auth and not require_token() and request.url.hostname in LOOPBACK
            and is_local_request(peer, request.headers)
        ):
            platform = {"darwin": "macos", "win32": "windows"}.get(sys.platform, "desktop")
            name = f"recorder-local-{platform}"
        else:
            token = bearer_token(auth)
            principal = await asyncio.to_thread(store.verify_token, token) if token else None
            if principal is None:
                raise HTTPException(401, "需要录音上传令牌")
            if not has_scope(principal, "transcript:write"):
                raise HTTPException(403, "令牌没有录音上传权限")
            name = principal.name
        if not enabled() or ingest.is_paused(name):
            raise HTTPException(503, "录音接入已暂停")
        return name

    @router.get("/api/recordings/status", include_in_schema=False)
    async def recording_status(request: Request) -> dict[str, bool]:
        name = await recording_source(request)
        first_verified = ingest.note_recording_heartbeat(name)
        if first_verified:
            await asyncio.to_thread(store.note_recorder_verified, name)
        if sources is not None and await asyncio.to_thread(store.is_local_desktop_token, name):
            sources.set_local_client(name)
        return {"ready": True}

    @router.post("/api/recordings", include_in_schema=False)
    async def desktop_recording(request: Request) -> Response:
        name = await recording_source(request)
        first_verified = ingest.note_recording_heartbeat(name)
        if first_verified:
            await asyncio.to_thread(store.note_recorder_verified, name)
        if sources is not None and await asyncio.to_thread(store.is_local_desktop_token, name):
            sources.set_local_client(name)
        return await save_recording_request(request, ingest, name)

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
            return Response(status_code=404)
        claimed = await asyncio.to_thread(store.claim_desktop_pairing_link, secret)
        if claimed is None:
            return Response(status_code=404)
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
            return Response(status_code=409)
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

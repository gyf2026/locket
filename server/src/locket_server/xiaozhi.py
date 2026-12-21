"""ESP32 HTTP recorder. The firmware derives its upload URL from the legacy WebSocket URL."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response

from .ingest import Ingest, bearer_token
from .permissions import has_scope
from .recording_api import MAX_VOICE_CAPTURE_BYTES, save_pending_voice_sample, save_recording_request
from .store import Principal, Store


def public_base(request: Request) -> tuple[str, str]:
    """推出外部看到的 scheme 和 host,优先使用代理转发头。"""
    h = request.headers
    proto = (h.get("x-forwarded-proto") or request.url.scheme).split(",")[0].strip()
    host = (h.get("x-forwarded-host") or h.get("host") or request.url.netloc).split(",")[0].strip()
    return proto, host


def websocket_url(request: Request, configured: str) -> str:
    if configured:
        return configured
    proto, host = public_base(request)
    return f"{'wss' if proto in {'https', 'wss'} else 'ws'}://{host}/xiaozhi/v1/"


def ota_router(store: Store, ws_url: str, tz_offset_minutes: Callable[[], int]) -> APIRouter:
    router = APIRouter()
    no_store = {"Cache-Control": "no-store"}

    @router.post("/xiaozhi/setup/{setup_secret}/ota/", include_in_schema=False)
    async def ota(request: Request, setup_secret: str) -> JSONResponse:
        url = websocket_url(request, ws_url)
        device_id = (request.headers.get("device-id") or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}", device_id):
            return JSONResponse({"error": "缺少有效的 Device-Id"}, status_code=400)
        client_id = request.headers.get("client-id", "")
        if len(client_id) > 128:
            return JSONResponse({"error": "无效的设备标识"}, status_code=400, headers=no_store)
        version = await _device_version(request)
        body: dict[str, Any] = {
            "server_time": {"timestamp": int(time.time() * 1000), "timezone_offset": tz_offset_minutes()},
            # 与设备当前版本相同:不触发升级,也不让设备去连小智官方服务
            "firmware": {"version": version, "url": ""},
        }
        headers = no_store
        if not re.fullmatch(r"[A-Za-z0-9_-]{32}", setup_secret) or not 0 < len(client_id) <= 128:
            return JSONResponse({"error": "无效的配网地址或设备标识"}, status_code=400, headers=headers)
        ok, token = await asyncio.to_thread(store.redeem_device_setup_link, setup_secret, device_id, client_id)
        if not ok:
            return JSONResponse({"error": "配网地址无效或已经使用，请在 Locket 重新生成"}, status_code=404,
                                headers=headers)
        body["websocket"] = {"url": url}
        if token:
            body["websocket"].update({"token": token, "version": 1})
        return JSONResponse(body, headers=headers)
    return router


async def _ota_json(request: Request) -> dict[str, Any]:
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 64 * 1024:
            raise HTTPException(413, "请求体过大")
        raw.extend(chunk)
    try:
        info = json.loads(raw)
    except ValueError:
        return {}
    return info if isinstance(info, dict) else {}


async def _device_version(request: Request) -> str:
    info = await _ota_json(request)
    app = info.get("application") if isinstance(info, dict) else None
    return str(app.get("version", "0.0.0")) if isinstance(app, dict) else "0.0.0"


class DeviceHub:
    def __init__(
        self, store: Store, ingest: Ingest,
        cache_minutes: Callable[[], int],
        embedder_fn: Callable[[], Any] | None = None,
        enabled: Callable[[str], bool] = lambda _: True,
    ) -> None:
        self.store = store
        self.ingest = ingest
        self.enabled = enabled
        self._cache_minutes = cache_minutes
        self._embedder_fn = embedder_fn

    def router(self) -> APIRouter:
        router = APIRouter()

        @router.get("/xiaozhi/recording/time/", include_in_schema=False)
        async def recording_time() -> Response:
            return PlainTextResponse(str(time.time_ns() // 1_000_000), headers={"Cache-Control": "no-store"})

        @router.get("/xiaozhi/recording/settings/", include_in_schema=False)
        async def recording_settings(request: Request) -> Response:
            principal = await self._recording_principal(request)
            headers = {"Cache-Control": "no-store"}
            if principal is None:
                return Response(status_code=401, headers=headers)
            if not has_scope(principal, "transcript:write"):
                return Response(status_code=403, headers=headers)
            self.ingest.note_recording_contact(principal.name)
            await asyncio.to_thread(self.store.touch_device, (request.headers.get("device-id") or "").strip().lower())
            return PlainTextResponse(str(self._cache_minutes()), headers=headers)

        @router.post("/xiaozhi/recording/voice-sample", include_in_schema=False)
        async def voice_sample_upload(request: Request) -> Response:
            principal = await self._recording_principal(request)
            if principal is None:
                return Response(status_code=401)
            if not has_scope(principal, "transcript:write"):
                return Response(status_code=403)
            if not self.enabled("voiceprint"):
                return Response(status_code=403)
            pcm = bytearray()
            async for chunk in request.stream():
                if len(pcm) + len(chunk) > MAX_VOICE_CAPTURE_BYTES:
                    return JSONResponse({"error": "录音太长，请控制在 2 分钟以内"}, status_code=413)
                pcm.extend(chunk)
            if not pcm or len(pcm) % 2:
                return JSONResponse({"error": "音频应为 16kHz、16bit 单声道 PCM"}, status_code=400)
            try:
                result = await asyncio.to_thread(
                    save_pending_voice_sample, self.store, principal.name, "xiaozhi", bytes(pcm), self._embedder_fn,
                )
            except ValueError as err:
                return JSONResponse({"error": str(err)}, status_code=400)
            self.ingest.note_recording_heartbeat(principal.name)
            await asyncio.to_thread(self.store.touch_device, (request.headers.get("device-id") or "").strip().lower())
            return JSONResponse(result)

        @router.post("/xiaozhi/recording/")
        async def recording(request: Request) -> Response:
            return await self.receive_recording(request)

        return router

    async def _recording_principal(self, request: Request) -> Principal | None:
        if not self.enabled("devices"):
            return None
        headers = request.headers
        device_id = (headers.get("device-id") or "").strip().lower()
        token = bearer_token(headers.get("authorization"))
        principal = await asyncio.to_thread(self.store.verify_token, token) if token else None
        device = await asyncio.to_thread(self.store.device, device_id) if device_id else None
        if device is None or principal is None or not device.approved or principal.name != device.name:
            return None
        return principal

    async def receive_recording(self, request: Request) -> Response:
        principal = await self._recording_principal(request)
        if principal is None:
            return Response(status_code=401)
        if not has_scope(principal, "transcript:write"):
            return Response(status_code=403)
        response = await save_recording_request(request, self.ingest, principal.name)
        if response.status_code != 204:
            return response
        await asyncio.to_thread(self.store.touch_device, (request.headers.get("device-id") or "").strip().lower())
        return Response(status_code=204)


def tz_offset_minutes(tz: Any) -> int:
    offset = datetime.now(tz).utcoffset()
    return int(offset.total_seconds() // 60) if offset else 0


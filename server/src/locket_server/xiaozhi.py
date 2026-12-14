"""小智设备接入。设备运行小智官方固件(不修改),Locket 扮演小智服务器。

- POST /xiaozhi/ota/            设备开机获取配置;新设备返回激活码
- POST /xiaozhi/ota/activate    设备轮询激活结果(202 等待,200 成功)
- WS   /xiaozhi/v1/             音频和对话

协议细节以小智 v2.0.5 源码为准,见 design.md「小智设备接入」。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address, ip_network
from typing import Any

from fastapi import APIRouter, HTTPException, Request, WebSocket
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from starlette.websockets import WebSocketDisconnect

from .permissions import has_any_read, has_scope
from .agent import AgentResult, MemoryAgent
from .network import FORWARD_HEADERS, LOOPBACK, is_local_request
from .recording_api import MAX_VOICE_CAPTURE_BYTES, save_pending_voice_sample, save_recording_request
from .ingest import Ingest, SourceSession, Utterance, bearer_token
from .timeutil import utcnow
from .llm import ChatClient
from .opus import FRAME_MS, TTS_RATE, OpusDecoder, encode_opus
from .service import MemoryService, PermissionDenied
from .store import Principal, Store
from .narration import Narration
from .tts import split_sentences

log = logging.getLogger(__name__)

CONFIRM_WORDS = {"确认", "确定", "是的", "对", "删除", "确认删除", "yes", "confirm"}
PENDING_TTL_S = 90
PREBUFFER_FRAMES = 5
PAIRING_NETWORKS = tuple(ip_network(network) for network in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "fc00::/7", "fe80::/10",
))
PUNCT = re.compile(r"[\s,,。.!!??、;;::\"'“”‘’…~～]+")


def public_base(request: Request | WebSocket) -> tuple[str, str]:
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


def strip_wake_word(text: str, wake_words: tuple[str, ...]) -> str | None:
    """以唤起词开头时返回去掉唤起词后的指令,否则 None。忽略开头的标点、空白和大小写。"""
    head = PUNCT.sub("", text).lower()
    for w in wake_words:
        key = PUNCT.sub("", w).lower()
        if key and head.startswith(key):
            # 在原文里跳过与唤起词对应的字符
            consumed, i = 0, 0
            while i < len(text) and consumed < len(key):
                if not PUNCT.fullmatch(text[i]):
                    consumed += 1
                i += 1
            return PUNCT.sub(" ", text[i:]).strip()
    return None


def is_confirmation(text: str) -> bool:
    return PUNCT.sub("", text).lower() in CONFIRM_WORDS


# ---- OTA 与配对 ----


def _direct_lan(request: Request, require_token: bool) -> bool:
    peer = request.client.host if request.client else ""
    if any(header in request.headers for header in FORWARD_HEADERS):
        return False
    if peer in LOOPBACK:
        return not require_token and request.url.hostname in LOOPBACK
    try:
        peer_ip = ip_address(peer)
        host_ip = ip_address(request.url.hostname or "")
    except ValueError:
        return False
    return any(peer_ip in network for network in PAIRING_NETWORKS) and any(
        host_ip in network for network in PAIRING_NETWORKS
    )


def ota_router(store: Store, ws_url: str, tz_offset_minutes: Callable[[], int],
               require_token: Callable[[], bool] = lambda: False) -> APIRouter:
    router = APIRouter()
    # Each bucket has a fixed one-minute window. Keep bounded state even if local addresses rotate.
    attempts: OrderedDict[str, tuple[float, int]] = OrderedDict()

    def allow_attempt(peer: str) -> bool:
        now = time.monotonic()
        until, count = attempts.get(peer, (0, 0))
        if now >= until:
            until, count = now + 60, 0
        if count >= 12:
            return False
        attempts[peer] = (until, count + 1)
        attempts.move_to_end(peer)
        if len(attempts) > 256:
            attempts.popitem(last=False)
        return True

    no_store = {"Cache-Control": "no-store"}

    @router.post("/xiaozhi/ota/")
    @router.get("/xiaozhi/ota/")
    @router.post("/xiaozhi/setup/{setup_secret}/ota/", include_in_schema=False)
    async def ota(request: Request) -> JSONResponse:
        setup_secret = request.path_params.get("setup_secret")
        url = websocket_url(request, ws_url)
        if setup_secret is None and (request.method == "GET" or not _direct_lan(request, require_token())):
            # Legacy devices keep their stored token. A public request never reads pairing state.
            return JSONResponse({"websocket": {"url": url}}, headers=no_store)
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
        if setup_secret is not None:
            headers = {"Cache-Control": "no-store"}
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

        device = await asyncio.to_thread(store.device, device_id)
        if device and device.approved:
            body["websocket"] = {"url": url}  # 不再下发令牌,设备 NVS 里有
            return JSONResponse(body, headers=no_store)
        peer = request.client.host if request.client else ""
        if not allow_attempt(peer):
            return JSONResponse({"error": "配对请求过多"}, status_code=429,
                                headers={**no_store, "Retry-After": "60"})
        pairing = await asyncio.to_thread(store.start_pairing, device_id, client_id)
        if pairing is None:
            return JSONResponse({"error": "暂时无法发起配对，请使用一次性配网地址"}, status_code=429, headers=no_store)
        log.info("小智设备 %s 请求配对,激活码已显示在设备屏幕上", device_id[-8:])
        body["websocket"] = {"url": url, "token": pairing.token}
        body["activation"] = {
            "code": pairing.code,
            "message": "请在控制台输入设备验证码",
            "challenge": pairing.challenge,
            "timeout_ms": 30000,
        }
        return JSONResponse(body, headers=no_store)

    @router.post("/xiaozhi/ota/activate")
    async def activate(request: Request) -> Response:
        info = await _ota_json(request)
        challenge = info.get("challenge", "")
        if not isinstance(challenge, str) or not re.fullmatch("[a-f0-9]{32}", challenge):
            return Response(status_code=404, headers=no_store)
        state = await asyncio.to_thread(store.pairing_state, challenge) if challenge else None
        if state == "approved":
            return JSONResponse({"status": "ok"}, headers=no_store)
        if state == "pending":
            return Response(status_code=202, headers=no_store)
        return Response(status_code=404, headers=no_store)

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


# ---- WebSocket 会话 ----


@dataclass
class Pending:
    result: AgentResult
    expires: float


@dataclass
class DeviceConnection:
    """一个设备连接:音频进入记忆流程,唤起词开头的话交给 Agent,回答用 TTS 播放。"""

    ws: WebSocket
    loop: asyncio.AbstractEventLoop
    session: SourceSession
    agent: MemoryAgent | None
    narration: Narration
    terminal: str
    wake_words: tuple[str, ...]
    principal: Principal | None = None
    session_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    listening: bool = False
    speaking: asyncio.Task[None] | None = None
    pending: Pending | None = None
    decoder: OpusDecoder = field(default_factory=OpusDecoder)
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _store: Store | None = None
    _embedder_fn: Callable[[], Any] | None = None
    voice_enabled: Callable[[], bool] = lambda: True
    _voice_sample_pcm: bytearray | None = None
    _voice_sample_too_large: bool = False

    # -- 设备 -> 服务端 --

    def on_audio(self, packet: bytes) -> None:
        if self._voice_sample_pcm is not None:
            pcm = self.decoder.decode(packet)
            if pcm:
                if len(self._voice_sample_pcm) + len(pcm) <= MAX_VOICE_CAPTURE_BYTES:
                    self._voice_sample_pcm.extend(pcm)
                else:
                    self._voice_sample_too_large = True
            return
        if not self.listening or self.speaking is not None:
            return
        pcm = self.decoder.decode(packet)
        if pcm:
            self.session.audio(pcm)

    def on_control(self, msg: dict[str, Any]) -> None:
        kind, state = msg.get("type"), msg.get("state")
        if kind == "listen" and state == "start":
            self._set_listening(True)
        elif kind == "listen" and state == "stop":
            self._set_listening(False)
        elif kind == "listen" and state == "detect":
            log.info("设备 %s 检测到唤醒词", self.session.name)
            self._set_listening(True)
        elif kind == "abort" and self.speaking is not None:
            self.speaking.cancel()
        elif kind == "voice_sample":
            if not self.voice_enabled():
                self._voice_sample_pcm = None
                return
            if state == "start":
                self._voice_sample_pcm = bytearray()
                self._voice_sample_too_large = False
            elif state == "cancel":
                self._voice_sample_pcm = None
                self._voice_sample_too_large = False
            elif state == "stop":
                too_large = self._voice_sample_too_large
                pcm = bytes(self._voice_sample_pcm or b"")
                self._voice_sample_pcm = None
                self._voice_sample_too_large = False
                try:
                    self.loop.create_task(self._finish_voice_sample(pcm, too_large=too_large))
                except RuntimeError:
                    pass

    async def _finish_voice_sample(self, pcm: bytes, *, too_large: bool = False) -> None:
        store = self._store or self.session.ingest.store
        try:
            if too_large:
                raise ValueError("录音太长，请控制在 2 分钟以内")
            result = await asyncio.to_thread(
                save_pending_voice_sample,
                store,
                self.session.name,
                "xiaozhi",
                pcm,
                self._embedder_fn,
            )
            self.session.ingest.note_recording_heartbeat(self.session.name)
            await self._send({"type": "voice_sample", "status": "ok", **result})
        except ValueError as err:
            await self._send({"type": "voice_sample", "status": "error", "message": str(err)})
        except Exception as err:  # noqa: BLE001
            log.warning("保存设备声纹样本失败: %s", type(err).__name__)
            await self._send({"type": "voice_sample", "status": "error", "message": "声纹样本保存失败"})

    def _set_listening(self, on: bool) -> None:
        if self.listening and not on:
            self.session.flush()
        self.listening = on
        self._update_mode()

    def _update_mode(self) -> None:
        self.session.state.mode = "speaking" if self.speaking else ("listening" if self.listening else "paused")

    # -- 转写回调(在 ASR 线程中) --

    def on_transcript(self, utterances: list[Utterance]) -> None:
        for u in utterances:
            if u.speaker == "other":
                continue  # 只响应用户本人的指令;没有录入声纹时 speaker 为空,也响应
            command = strip_wake_word(u.text, self.wake_words)
            if command is None and self.pending and is_confirmation(u.text):
                command = u.text
            if command is not None:
                self.loop.call_soon_threadsafe(self._start_command, command)
                return

    def _start_command(self, command: str) -> None:
        if self.speaking is not None or not self.session.ingest.pipeline.enabled or self.terminal not in self.narration.terminals:
            return
        self.speaking = asyncio.ensure_future(self._handle_command(command))
        self.speaking.add_done_callback(self._command_done)
        self._update_mode()

    def _command_done(self, task: asyncio.Task[None]) -> None:
        self.speaking = None
        self._update_mode()
        if not task.cancelled() and task.exception():
            log.error("处理设备指令出错: %s", type(task.exception()).__name__)

    async def _handle_command(self, command: str) -> None:
        await self._send({"type": "stt", "text": command or "(唤起词)"})
        await self._send({"type": "llm", "emotion": "thinking", "text": "🤔"})
        reply = await asyncio.to_thread(self._answer, command)
        await self.speak(reply)

    def _answer(self, command: str) -> str:
        """同步执行:处理待确认的删除,或交给 Agent。"""
        if self.principal is not None and not has_any_read(self.principal):
            return "这台设备只允许上传录音。要使用语音问答，请重新配对并启用语音查询记忆。"
        if self.agent is None:
            return "还没有配置大模型,我只能记录,不能回答。请在电脑上运行 locket llm setup。"
        pending, self.pending = self.pending, None
        if pending and time.monotonic() < pending.expires:
            if is_confirmation(command):
                return _confirm(self.agent, pending.result)
            if not command:
                return "已取消删除。"
        if not command:
            return "我在,请说。"
        result = self.agent.ask(command)
        answer = result.answer or "我没有找到答案。"
        if result.pending_delete or result.pending_range:
            self.pending = Pending(result, time.monotonic() + PENDING_TTL_S)
            answer += " 如果确定删除,请说「确认」。"
        return answer

    # -- 服务端 -> 设备 --

    async def _send(self, msg: dict[str, Any]) -> None:
        async with self.send_lock:
            await self.ws.send_text(json.dumps({"session_id": self.session_id, **msg}, ensure_ascii=False))

    async def speak(self, text: str) -> None:
        """tts start -> 每句 sentence_start + Opus 帧 -> tts stop。被打断时也发 stop。"""
        if self.terminal not in self.narration.terminals:
            return
        await self._send({"type": "tts", "state": "start"})
        try:
            for sentence in split_sentences(text):
                samples, rate = await asyncio.to_thread(self.narration.synthesize, self.terminal, sentence)
                packets = await asyncio.to_thread(encode_opus, samples, rate)
                await self._send({"type": "tts", "state": "sentence_start", "text": sentence})
                await self._send_audio(packets)
        finally:
            await self._send({"type": "tts", "state": "stop"})

    async def _send_audio(self, packets: list[bytes]) -> None:
        """前几帧立即发,之后按略快于实时的速度发,避免设备缓冲溢出。"""
        start = time.monotonic()
        for i, p in enumerate(packets):
            if i >= PREBUFFER_FRAMES:
                due = start + (i - PREBUFFER_FRAMES) * FRAME_MS / 1000 * 0.9
                await asyncio.sleep(max(0.0, due - time.monotonic()))
            if self.terminal not in self.narration.terminals:
                return
            async with self.send_lock:
                await self.ws.send_bytes(p)


def _confirm(agent: MemoryAgent, result: AgentResult) -> str:
    total = 0
    try:
        if result.pending_delete:
            c = agent.confirm_delete(result.pending_delete)
            total += c["segments"] + c["memories"]
        if result.pending_range:
            c = agent.confirm_delete_range(result.pending_range)
            total += c["segments"] + c["memories"]
    except PermissionDenied as err:
        return f"没有权限删除：{err}"
    return f"已删除 {total} 条记忆。"


class DeviceHub:
    """管理小智设备的 WebSocket 连接。"""

    def __init__(
        self,
        store: Store,
        ingest: Ingest,
        service: MemoryService,
        chat: ChatClient | None,
        narration: Narration,
        wake_words: tuple[str, ...],
        cache_minutes: Callable[[], int],
        embedder_fn: Callable[[], Any] | None = None,
        enabled: Callable[[str], bool] = lambda _: True,
    ) -> None:
        self.store = store
        self.ingest = ingest
        self.service = service
        self.chat = chat
        self.narration = narration
        self.enabled = enabled
        self._cache_minutes = cache_minutes
        self.wake_words = wake_words
        self._embedder_fn = embedder_fn
        self.connections: dict[str, DeviceConnection] = {}

    def set_chat(self, chat: ChatClient | None) -> None:
        """换模型:新连接和已连接的设备都用新模型,已连接设备的对话历史清空。"""
        self.chat = chat
        for conn in list(self.connections.values()):
            if conn.principal is not None and has_any_read(conn.principal):
                conn.agent = MemoryAgent(self.service, conn.principal, chat) if chat else None
                conn.pending = None

    def set_wake_words(self, words: tuple[str, ...]) -> None:
        self.wake_words = words
        for conn in list(self.connections.values()):
            conn.wake_words = words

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

        @router.websocket("/xiaozhi/v1/")
        async def xiaozhi_ws(ws: WebSocket) -> None:
            await self.handle(ws)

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

    async def handle(self, ws: WebSocket) -> None:
        device_id = (ws.headers.get("device-id") or "").strip().lower()
        token = bearer_token(ws.headers.get("authorization"))
        principal = await asyncio.to_thread(self.store.verify_token, token) if token else None
        device = await asyncio.to_thread(self.store.device, device_id) if device_id else None
        await ws.accept()
        if not self.enabled("devices"):
            await ws.close(code=4403)
            return
        # 有效令牌本身就是配对的证明;只看令牌,不看 state,避免伪造请求把真设备挡在外面
        if principal is None or device is None or principal.name != device.name or not has_scope(principal, "transcript:write"):
            await ws.close(code=4401, reason="设备未配对或令牌无效")
            return
        if not device.approved:
            await asyncio.to_thread(self.store.restore_device, device_id)
        if not await self._hello(ws):
            await ws.close(code=4400, reason="需要 hello")
            return
        await self._run(ws, device.name, principal)

    async def _hello(self, ws: WebSocket) -> bool:
        try:
            first = json.loads(await asyncio.wait_for(ws.receive_text(), 10))
        except (TimeoutError, ValueError, WebSocketDisconnect, RuntimeError):
            return False
        return isinstance(first, dict) and first.get("type") == "hello"

    async def _run(self, ws: WebSocket, name: str, principal: Principal) -> None:
        decoder = await asyncio.to_thread(OpusDecoder)
        session = self.ingest.open(name, "device")
        can_read = has_any_read(principal)
        agent = MemoryAgent(self.service, principal, self.chat) if self.chat and can_read else None
        conn = DeviceConnection(
            ws, asyncio.get_running_loop(), session, agent, self.narration, "esp32:" + ws.headers["device-id"].strip().lower(), self.wake_words, principal,
            decoder=decoder, _store=self.store, _embedder_fn=self._embedder_fn,
            voice_enabled=lambda: self.enabled("voiceprint"),
        )
        if can_read:
            session.listener = conn.on_transcript
        session.state.mode = "paused"
        self.connections[name] = conn
        await ws.send_text(json.dumps({
            "type": "hello", "transport": "websocket", "session_id": conn.session_id,
            "audio_params": {"format": "opus", "sample_rate": TTS_RATE, "channels": 1, "frame_duration": FRAME_MS},
        }))  # fmt: skip
        try:
            while True:
                msg = await ws.receive()
                if not self.enabled("devices"):
                    await ws.close(code=4403)
                    break
                if msg["type"] == "websocket.disconnect":
                    break
                if msg.get("bytes") is not None:
                    conn.on_audio(msg["bytes"])
                elif msg.get("text") is not None:
                    try:
                        data = json.loads(msg["text"])
                    except ValueError:
                        continue
                    if isinstance(data, dict):
                        conn.on_control(data)
        except WebSocketDisconnect:
            pass
        finally:
            if conn.speaking is not None:
                conn.speaking.cancel()
            # 设备重连时旧连接可能还没被服务端发现:注册表里已经是新连接,不能照名字删
            if self.connections.get(name) is conn:
                del self.connections[name]
            session.close()
            if session.state.connections == 0:
                session.state.mode = None  # 还有别的连接在用这个来源时,状态由那条连接维护
            await asyncio.to_thread(self.store.touch_device, (ws.headers.get("device-id") or "").lower())


def tz_offset_minutes(tz: Any) -> int:
    offset = datetime.now(tz).utcoffset()
    return int(offset.total_seconds() // 60) if offset else 0


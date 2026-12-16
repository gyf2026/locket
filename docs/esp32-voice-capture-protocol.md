# ESP32 / Xiaozhi 声纹样本采集协议说明

本协议适用于小智设备入口。声纹也可以从浏览器、桌面录音客户端或已有录音登记。声纹采集无需 TTS。联调前核对[组件状态与接口](API_CONTRACT.md)及对应板型说明。录制样本与确认说话人是两个步骤。

本文档面向 ESP32（小智固件）与服务端联调，描述 **设备主动发起** 的长按录声纹流程（不进入 ASR / 记忆），以及后续在管理后台「待确认声纹」队列中由用户归属为 `本人` 或 `其他人(备注)` 的交互方式。

---

## 1. 鉴权要求

本页的设备上传和 WebSocket 入口需要设备凭证，管理接口另按控制台权限校验：

- `Authorization: Bearer <device_token>`
- `Device-Id: <lowercase_mac>`（格式如 `02:00:00:00:00:01`）

服务端需启用设备接入与声纹组件。设备令牌必须与设备名匹配并具备有效的 `transcript:write` 权限。HTTP 上传在设备未批准、凭证无效或设备接入关闭时返回 401，在缺少写入权限或声纹组件关闭时返回 403。WebSocket 在设备接入关闭时以 4403 关闭，设备身份或写入权限校验失败时以 4401 关闭。

---

## 2. 音频格式约束

- **WebSocket 模式（推荐）**：上行 Opus 语音帧，服务端实时解码为 16kHz / 16-bit / 单声道 PCM 并在会话内缓冲；不触发 ASR 转写、不写入日常记忆分段。
- **HTTP 上传模式**：原始裸流 PCM（无 WAV 头），16kHz、16-bit signed little-endian、单声道（偶数长度）。
- **时长与大小限制**：
  - 有效语音至少 **3 秒**（提取声纹向量最小有效语音时长 `min_seconds=3.0`）。
  - 单次样本大小上限：`4 * 1024 * 1024` 字节（`4 MiB`，约 2 分钟 16kHz 单声道 PCM；超出返回错误/`413`）。

---

## 3. 方式一：WebSocket 长按采集（`WS /xiaozhi/v1/`）

适用于设备已建立 WebSocket 连接的场景（如长按语音键/专用键录制声纹）。

### 3.1 开始采集（设备 -> 服务端）

```json
{
  "type": "voice_sample",
  "state": "start"
}
```

服务端行为：
- 初始化/清空当前连接的 `_voice_sample_pcm` 缓冲；
- 接下来的二进制 Opus 音频帧全部写入声纹样本缓冲，**不会**送入 `session.audio(...)` / ASR 流水线，即使此时处于对话监听状态也不会作为日常语音入库。

### 3.2 取消采集（设备 -> 服务端）

用户松手前取消（如按键时间过短或滑出取消）：

```json
{
  "type": "voice_sample",
  "state": "cancel"
}
```

服务端清空并丢弃已缓冲音频，不产生待确认记录，也不下发响应。

### 3.3 结束并保存（设备 -> 服务端）

用户松开按键完成录制：

```json
{
  "type": "voice_sample",
  "state": "stop"
}
```

服务端异步保存 WAV 文件（标记为纯声纹样本）、提取声纹向量（若嵌入器就绪）并写入 `pending_voiceprints` 待确认队列，随后通过同一 WebSocket 下发结果：

- 成功响应：

```json
{
  "session_id": "a1b2c3d4e5f6",
  "type": "voice_sample",
  "status": "ok",
  "ok": true,
  "pending_id": 12,
  "audio_id": 88,
  "source": "xiaozhi-000001",
  "duration_s": 5.4,
  "has_vector": true
}
```

- 失败响应（如有效语音不足 3 秒、音频为空或超过 2 分钟上限）：

```json
{
  "session_id": "a1b2c3d4e5f6",
  "type": "voice_sample",
  "status": "error",
  "message": "有效语音约 1 秒,至少需要 3 秒。请靠近麦克风多说一会儿。"
}
```

---

## 4. 方式二：HTTP 直接上传（`POST /xiaozhi/recording/voice-sample`）

适用于未保持 WebSocket 长连接、或设备本地先缓存 PCM 后再上传的场景。

### 请求

```http
POST /xiaozhi/recording/voice-sample
Authorization: Bearer <device_token>
Device-Id: <lowercase_mac>
Content-Type: application/octet-stream

<raw 16kHz 16-bit mono PCM bytes>
```

### 响应

- `200 OK`：

```json
{
  "ok": true,
  "pending_id": 12,
  "audio_id": 88,
  "source": "xiaozhi-000001",
  "duration_s": 5.4,
  "has_vector": true
}
```

- `400 Bad Request`（JSON `{"error": "..."}`）：音频为空、字节数为奇数，或有效语音不足 3 秒。
- `401 Unauthorized` / `403 Forbidden`：设备未配对、令牌无效或缺少有效的 `transcript:write` 权限或组件已停用。
- `413 Payload Too Large`（JSON `{"error": "..."}`）：超过 `4 MiB` 上限。

---

## 5. 控制台确认归属流程

设备上传完成后，样本进入 `待确认声纹` 队列（`GET /api/admin/voice` 中的 `pending_voiceprints`）：

1. 用户可在控制台试听原始录音（`GET /api/admin/voice/recording/{audio_id}`）；
2. 选择归属：
   - **本人**：`POST /api/admin/voice/pending/confirm`，`{"id": <pending_id>, "owner_type": "me", "label": "..."}`
   - **其他人**：`POST /api/admin/voice/pending/confirm`，`{"id": <pending_id>, "owner_type": "other", "person": "张三", "label": "..."}`
   - **忽略删除**：`POST /api/admin/voice/pending/dismiss`，`{"id": <pending_id>}`

---

## 6. 固件实现建议

1. 设备界面提示用户朗读引导文本（可参考控制台 `GET /api/admin/voice` 返回的 `sample_text`，至少说 3~10 秒清晰语音）。
2. 若当前 WebSocket `/xiaozhi/v1/` 已连接，优先发送 `{"type": "voice_sample", "state": "start"}` -> 上行 Opus 帧 -> 发送 `{"type": "voice_sample", "state": "stop"}` 并等待 `type == "voice_sample"` 回调（`status == "ok"` 或 `"error"`）。
3. 若走离线/HTTP 通道，本地采集 16kHz 16-bit mono PCM 后调用 `POST /xiaozhi/recording/voice-sample`，根据 HTTP 200 / 400 在屏幕上显示结果。
4. 兼容保留：`POST /api/admin/voice/capture/start` 与 `POST /xiaozhi/recording/` 的旧式捕获窗口机制仍保留以兼容旧版本测试。

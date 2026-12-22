# 接口契约（HTTP / MCP）

网页、桌面客户端、手机页和 MCP 客户端都按这里的约定实现。接入流程见[上报与取证](#上报与取证)，术语见 [GLOSSARY.md](GLOSSARY.md)。

## 1. 错误响应

所有 JSON 错误响应的形状统一为：

```json
{"error": "人类可读说明", "code": "permission_denied", "params": {"scope": "admin"}, "retry": false}
```

- `code`：稳定的 snake_case 错误码，客户端按它分支和翻译，不依赖 `error` 文本。
- `error`：人类可读说明，保留一个版本以兼容只读它的旧客户端。
- `params`：可选，只放可翻译的插值参数，不放转写内容、令牌或密钥。
- `retry`：是否值得原样重试。

重试规则：

| 情况 | `retry` | 响应头 |
|---|---|---|
| 4xx | `false` | `X-Locket-Retry: no` |
| 5xx、429 | `true` | 无 |
| 503 且 `code` 为 `recording_paused` 或 `recording_disabled` | `false` | 无（靠 `code` 和 `retry` 判断） |

### 通用错误码

| `code` | HTTP | 含义 |
|---|---|---|
| `invalid_input` | 400、422 | 参数或请求体不合法 |
| `invalid_json` | 400 | 请求体不是 JSON 对象 |
| `token_required` | 401 | 访问需要令牌 |
| `token_invalid` | 401 | 令牌无效或已撤销 |
| `unauthorized` | 401 | 未通过鉴权 |
| `permission_denied` | 403 | 权限不足，`params.scope` 给出缺少的范围 |
| `confirm_denied` | 403 | 确认事实需要 `admin` 权限（或网页本人） |
| `sensitive_not_allowed` | 403 | 缺少 `sensitive:write` 或 `sensitive:edit` 权限 |
| `confirmed_readonly` | 403 | 已确认事实的内容仅用户本人或 `admin` 令牌可改 |
| `owner_only` | 403 | 仅限本人（owner）操作 |
| `consent_required` | 400 | 需要用户先同意隐私/云端服务条款（`consent_required: true`） |
| `password_required` | 400 | 批量或范围删除超过 10 条时需要二次输入控制台访问密码 |
| `session_required` | 401 | 已设置控制台密码，需先登录会话或使用 `admin` 令牌 |
| `password_not_set` | 400 | 尚未设置控制台访问密码，需先在本机初始化 |
| `invalid_password` | 401 | 控制台访问密码错误 |
| `host_not_allowed` | 403 | 管理后台要用 `http://localhost:<端口>/` 打开 |
| `csrf_header_missing` | 403 | 缺少 `X-Locket-Admin: 1` 请求头 |
| `cross_origin_denied` | 403 | 跨站请求被拒绝 |
| `local_only` | 403 | 仅限本机操作 |
| `cursor_invalid` | 400 | 分页游标与当前权限或查询范围不一致，需从首页重新查询 |
| `not_found` | 404 | 资源不存在或无权查看（不泄露存在性） |
| `invalid_transition` | 400、422 | 事实状态流转不合法 |
| `method_not_allowed` | 405 | 方法不允许 |
| `conflict` | 409 | 与现有记录冲突 |
| `payload_too_large` | 413 | 请求体过大 |
| `unsupported_media_type` | 415 | 内容类型不支持 |
| `rate_limited` | 429 | 限流 |
| `server_error` | 500 | 服务端内部错误 |
| `upstream_error` | 502 | 上游服务失败 |
| `service_unavailable` | 503 | 服务暂时不可用 |

### 录音通道错误码

| `code` | HTTP | 含义 | `retry` |
|---|---|---|---|
| `recording_unauthorized` | 401 | 需要录音上传令牌 | `false` |
| `recording_forbidden` | 403 | 令牌没有 `transcript:write` 权限 | `false` |
| `invalid_recording` | 400 | `recording-id`、`recorded-at-ms` 或音频数据不合法 | `false` |
| `recording_too_large` | 413 | 单段超过 60 秒 | `false` |
| `recording_conflict` | 409 | 同一 `recording-id` 已保存 | `false` |
| `recording_paused` | 503 | 服务端已暂停接收 | `false` |
| `recording_disabled` | 503 | 录音接入已关闭 | `false` |
| `recording_unavailable` | 503 | 录音服务暂时不可用 | `true` |
| `pairing_expired` | 404 | 配对链接已失效 | `false` |
| `pairing_conflict` | 409 | 签发录音配置冲突 | `false` |

网页另有客户端伪码 `unsupported`，表示浏览器不支持某项能力，由客户端自己生成。

模型调用失败：非流式 `POST /api/admin/ask` 返回 502 `upstream_error`；流式 `POST /api/admin/ask/stream` 发送 `{"type": "error", "message": …}` 事件后结束。

### 客户端处理规则

- 按 `code` 分支和翻译；`retry` 为 `false` 时停止重试并把片段标为失败。
- 英文界面下，服务端返回的 `error` 仍含中文且有 `code` 时，改用该码的英文说明。
- 录音通道的 `error` 说明按请求的 `Accept-Language` 返回中英文（见第 5 节）。

<a id="recordings"></a>

## 2. 录音通道（`/api/recordings*`）

鉴权：`Authorization: Bearer <令牌>`，令牌需要 `transcript:write` 权限且不是 `desktop-console` 类型。未开启令牌鉴权时，本机（loopback）请求可以不带令牌；带 `?client=phone` 的请求始终要令牌。

错误响应同时带 `X-Locket-Error: <code>` 头，旧桌面客户端和固件依赖它。

### `GET /api/recordings/status`

| 字段 | 类型 | 说明 |
|---|---|---|
| `ready` | boolean | 当前能否上传 |
| `version` | string | 服务端版本 |
| `paused_reason` | `null` / `"paused"` / `"disabled"` | 不就绪的原因 |
| `source_name` | string | 令牌对应的来源名 |
| `server_time` | string | 服务端当前时间，带时区偏移的 ISO 8601 |
| `server_time_ms` | number | 毫秒时间戳 |
| `timezone` | string | 服务端时区名 |

就绪时返回 200；暂停或关闭时仍返回 503（旧客户端靠状态码），响应体同上并带 `error`、`code`、`retry: false`。响应带 `Cache-Control: no-store`。可选查询参数 `capture=on|off` 表示客户端是否正在录音。

录音目录或数据库空间不足时，状态接口返回 507、`ready: false`、`code: recording_storage_full` 和 `retry: true`。空间恢复后可继续补传。

### `POST /api/recordings`

上传一段录音。请求体是原始 PCM（16 kHz、16 bit、单声道，字节数为偶数）。

| 请求头 | 说明 |
|---|---|
| `recording-id` | 24 位小写十六进制，客户端生成的片段 ID，重试时保持不变 |
| `recorded-at-ms` | 录音开始时间，毫秒时间戳。校正后须不早于 2020-01-01，且不超过服务端当前时间 2 分钟 |
| `device-now-ms` | 可选。设备上传时的当前时间，毫秒时间戳。设备时钟与服务端相差超过 1 分钟时，服务端按差值校正录音时间；不传或偏差很小则照旧用 `recorded-at-ms` |

| 结果 | 状态码 | 客户端动作 |
|---|---|---|
| 成功 | 204 | 从本地队列删除 |
| `invalid_recording` | 400 | 标为失败，不重试 |
| `recording_too_large` | 413 | 标为失败，不重试 |
| `recording_conflict` | 409 | 同一来源使用相同片段 ID 上传了不同内容或录制时间。标为失败，保留本地原件 |
| `recording_unauthorized` / `recording_forbidden` | 401 / 403 | 停止上传并提示重新授权 |
| `recording_paused` / `recording_disabled` | 503 | 停止上传并提示服务端已暂停 |
| `recording_unavailable` | 503 | 保留片段，稍后重试 |
| `recording_storage_full` | 507 | 提示释放后端磁盘空间，保留原件和原始 ID，恢复后自动重试 |

同一来源重复上传相同片段 ID、原始录制时间和 PCM 时仍返回 204。时间校正只影响首次入库使用的时间。

### `GET /api/recordings/voice-sample`

返回声纹录入的朗读文本：`{"sample_text": "…"}`。鉴权同上传通道，服务端暂停接收时也可用。朗读文本只在服务端定义一处（`recording_api.VOICE_SAMPLE_TEXT`）。

### `POST /api/recordings/voice-sample`

上传声纹样本，请求体是原始 PCM，上限 4 MB。成功返回 `{"ok": true, "pending_id", "audio_id", "source", "duration_s", "has_vector"}`，样本进入控制台的待确认队列。

### `POST /api/recordings/pair/{secret}`

本人在控制台调用 `POST /api/admin/recorders/pair`，提交已启用的 `base` 和可选 `name`，得到 `url` 和 `expires_in_minutes: 10`。自定义客户端向该地址空 POST 一次，持久化返回的 `server`、`name`、`recording_token`。只授予 `transcript:write`。之后使用 `Authorization: Bearer <recording_token>` 向 `server` 的 `/api/recordings` 上传。移除设备后令牌失效。桌面客户端共用兑换接口。已用、无效或过期返回 404，签发配置冲突返回 409。

浏览器配对后在同源 localStorage 保存上传令牌。本人可通过 `POST /api/admin/phone/return` 提交已启用的 HTTPS `base`，获取只含 `/record` 地址的回访二维码，不签发凭证。

## 3. 分页

HTTP 列表接口使用 `limit`（默认 20，上限 100）和 `offset`（默认 0），响应带：

| 字段 | 说明 |
|---|---|
| `items` | 当前页 |
| `has_more` | 是否还有下一页 |
| `next_offset` | 下一页的 `offset`；没有下一页时为 `null` |
| `offset` | 当前页起点（部分接口返回） |

已分页的接口：

- 管理后台：`/api/admin/log`、`/api/admin/trash`、`/api/admin/search`、`/api/admin/segments`
- 仪表盘：`/api/memories`、`/api/commitments`

MCP 的 `list_sources`、`search_transcript`、`list_project_history`、`list_agent_conversations`、`list_todos`、`query_facts`、`recall` 和 `list_changes` 统一用 `cursor`。首调用省略，续读把返回的 `next_cursor` 原样传回，并保留相同筛选条件。普通分页到末尾返回 `next_cursor: null`。`list_changes` 即使 `has_more: false` 也返回续读游标，处理完当前页后可保存供下次同步。`query_facts` 有 24 KB 响应预算。

`/api/admin/projects` 不分页。

## 4. 时间与时区

- 常规时间戳使用带时区的 ISO 8601。目录事件另保留相机当地日期、时间及可用的时区依据。没有偏移时不按服务器时区推算。
- 状态、设置和列表响应在顶层带 `timezone`。
- 网页格式化时间统一走 `web-ui/src/lib/format.ts`，优先用服务端时区。

## 5. 语言

- 录音通道的错误说明按请求的 `Accept-Language` 返回中文或英文（以 `en` 开头时返回英文）。
- 其他接口的错误带稳定 `code`，由客户端按 `code` 翻译。
- MCP 的运行时说明和待办动作按 `lang` 参数（`zh` / `en`）返回；`lang` 省略时，**只有 `_locket_update` 通知**回退到请求的 `Accept-Language`（以 `en` 开头返回英文）。资源 `locket://instructions/{lang}`、`locket://policy/{lang}` 和 Prompt `locket_rules` 同样支持 `lang`。
- 网页（`web-ui/src/lib/lang.ts`）和桌面客户端（`desktop/src/i18n.js`）的每个请求都带 `Accept-Language`。

## 6. 语音识别推荐

前端不维护语言列表和推荐规则，改用后端字段：

| 来源 | 内容 |
|---|---|
| `GET /api/admin/settings` → `asr.language_catalog` | `[{code, label, label_en}]`，含 `other` |
| `GET /api/admin/settings` → `asr.recommended_for_language` | 当前语言的推荐 |
| `GET /api/admin/asr/recommend?language=<code>` | 指定语言的推荐，需要 admin 权限 |

推荐结果：`{"language", "primary", "secondary", "recommended", "unsupported"}`。`language` 为空、`auto`、`zh`、`yue`、`ja`、`ko` 时首选 SenseVoice；`en` 首选 faster-whisper small；其余语言首选 small、备选 medium，`unsupported` 列出所有不支持该语言的本地模型（如 SenseVoice、Paraformer、FunASR-Nano、FireRedASR）。`GET /api/admin/settings` 的 `asr` 字段额外返回 `hardware`（CPU 核数、内存、GPU 名称/显存、CUDA 可用性）、`active_device` 及每个模型的 `min_ram_gb`、`recommended_vram_gb`、`gpu_recommended`、`requirements`、`runtime`、`fit`、`target_device`、`fit_notice`。

## 7. 兼容策略

- `error` 字符串保留一个版本；新客户端按 `code` 处理。
- `X-Locket-Error` 响应头保留，旧桌面客户端和固件依赖它。
- 录音状态接口在暂停或关闭时仍返回 503，旧客户端靠状态码判断。
- 桌面客户端从 `GET /api/recordings/voice-sample` 取朗读文本；旧后端没有这个接口时回退到本地内置文本。


## 8. 跨 Agent 上下文层（MCP 工具与网页接口）

### 上报与取证

1. 用 `get_my_permissions` 核对范围和策略。按需读取，首次基线、历史补报和增量同步分别处理。用 `list_changes` 的游标跟进变化。
2. 不限项目且有 `memory:write` 时，`report_kind="conversation"` 支持单轮 `turn` 对象，不能同时传 `text`。例如 `{"source":"original","user":"请核对进度","reply":"结果：已发布","id":"msg-5"}`。用户原文建议最多 500 字，更长时建议用 `source="structured"` 在 `user` 分项整理；`source="original"` 超过 500 字至 1000 字时仍正常接收并返回 `warnings[].code="turn_user_over_500"`（提示「本次用户输入未压缩到500字以内」），超过 1000 字则报错。可选的 Agent 回复 `reply` 建议最多 500 字（不超过 500 字无需结构化压缩，超过则适度摘要压缩到 500 字以内）；501–1000 字正常接收并返回 `warnings[].code="turn_reply_over_500"`（提示「本次Agent回复未压缩到500字以内」），超过 1000 字则报错。只有历史摘要时用 `{"source":"compressed","summary":"压缩上下文摘要"}` 或 `{"source":"session","summary":"会话摘要"}`。沿用真实 `occurred_at` 和会话标识。同一接入和会话内可选的稳定 `turn.id` 用于重试去重，内容冲突会报错。建议客户端仅在成功后记录回执并推进游标。
   增量补报前必须以客户端当前会话索引为准。可在 `list_agent_conversations` 中传 `client_sessions` 与 `index_complete=true`，将客户端索引与 Locket 已收到的会话比对，返回 `client_index.missing`。该工具只表示 Locket 已收到的记录，不能用来判断客户端没有新增会话。无法读取客户端完整索引时不得确认“无需补报”，应保留待办并说明限制。
   授权同步时，优先在同一次 `report` 中用独立的 `items` 记录用户输入和 Agent 实际进展。返回材料 ID 后检查逐项结果。已匹配项目的完整工作条目可直接形成提议。带对话时逐项结果可为 done，材料本身仍可能 pending。项目受限的有效结构化上报直接形成提议。
3. 接手时用 `get_handoff` 或 `query_facts`，重名先用 `resolve_entity` 核对。按权限用 `get_evidence` 查出处，区分用户表达、助手转述和整理器推断。
4. 详见[开发项目交接](#开发项目交接)、[参考图](#通过-mcp-保存参考图)及[隐私说明](PRIVACY.zh-CN.md)。

### 权限范围补充

- 分类读写：`profile`、`work`、`commitments`、`memory`、`transcript` 各自独立 `read` / `write`（`memory:read` 包含 `transcript:read`）。
- 敏感数据独立权限（默认全关，旧版 `read`/`write` 不展开）：
  - `sensitive:write`：允许上报 `sensitivity="sensitive"` 材料与事实；未授权时整批拒绝并返回 `sensitive_not_allowed`。
  - `sensitive:read`：允许读取敏感事实、实体、变更与依据原文；未授权时对调用方表现为空/`not_found`，不泄露存在性。
  - `sensitive:edit`：允许修改、改标敏感标记或删除敏感事实。
- 确认/修改/删除权限：确认（`confirm`）需 `review:manage` 或 `admin`（或本人）+ 对应类别 `*:read` + `*:write`；修改、删除还要求对应类别读写，敏感事实另需 `sensitive:read` + `sensitive:edit`。普通令牌上报的观察经整理后默认 `proposed`。

### 网页校对与失败恢复

- 单条忽略与恢复。管理员通过 `POST /api/admin/context/materials/ignore` 或 `POST /api/admin/context/materials/restore` 提交 `{"id":123}`。仅失败材料可以忽略，响应的 `changed` 表示状态是否改变。忽略保留原始材料和失败原因，取消计划中的重试，并排除主动重试和批量重试。恢复只重新显示提醒。状态接口的 `failed` 不含已忽略项，`ignored` 单独计数。传入 `ignored=1` 查看已忽略列表，`offset` 用于翻页，每页最多 10 条。

- 管理接口前缀为 \`/api/admin/context\`。旧的 \`POST /review/reject_all\` 已移除，旧页面需刷新。通过 \`GET /review\` 获取当前页，对有 \`version\` 的待处理项按类型提交 \`POST /review/reject_selected\`，例如 \`{"items":[{"kind":"transcript","id":123,"version":"从列表原样取值"}]}\`。仅支持 1–60 项，类型为 \`transcript\` 或 \`fact\`。事实仅允许无冲突、非敏感的提议笔记或事件。返回 \`total\` 和 \`skipped\`，已处理、版本不符和已隐藏的记录跳过。
- 普通转写修正只更新阅读版，保留原始转写。自动校对出现在处理历史中。升级时可明确识别的旧轻微建议转入已忽略，不写入阅读版，也不参与人工反馈学习。
- \`GET /materials/status?counts=1\` 只返回各状态数量。完整状态的最近失败样本含可选的 \`retry_at\`。连接错误和 HTTP 408、502、503、504 最多分别延迟 1、5、30 分钟重排三次，实际执行取决于后台整理周期。\`POST /retry_failed\` 传 \`{"id":123}\` 可重排单条，空对象重排所有失败项。\`retried\` 是重排数量，处理结果以再次查询为准。

### 自然语言与精确查询

问“之前为什么限制智能体的工具权限？”时，可调用 `recall({"query":"之前为什么限制智能体的工具权限？","project":"Locket","intent":"decision"})`。对象有歧义时先核对，核实原话时将 `hits[].evidence_ids` 中的材料编号交给 `get_evidence`。默认模式（`mode="default"`）在有权读取原始对话时同步检索已索引的用户输入，命中非空时返回 `user_inputs`（含 `time_basis` 为 `explicit`/`received_fallback`、重复表达 `occurrences`、来源 `input_source` 与 `organize_state`）及 `more_user_inputs`，不附确认建议。首次查询会话、历史或事实未命中时，可另附最多三条匹配的会话摘要 `conversations`。用返回的 `agent` 和 `topic` 查询 `list_agent_conversations`。事实翻页游标不包含会话。

用户要求重读项目历史输入或检查是否跑偏时，可调用 `recall({"project":"Locket","mode":"user_inputs"})`（`query` 可省略），按时间顺序分页遍历已授权的用户输入或会话摘要（含 `input_source` 为 `original`/`structured`/`compressed`/`session` 及可选 Agent `reply`）；缺少 `memory:read` 或受限接入只返回已授权的结构化记录并在 `gaps` 返回 `user_inputs_unavailable`。响应含 `coverage` 与分离的 `alignment_guidance`（中间页为 `stage="continue_reading"`、`confirm_now=false`；首页空结果或无权无记录为 `stage="no_history"`、`confirm_now=false`；有内容且读到末页为 `stage="summarize_and_confirm"`、`confirm_now=true`；翻页中途权限或范围变化使游标返回 `cursor_invalid`）。

`recall` 默认使用 `auto` 识别意图，也支持 `decision`、`progress`、`failure`、`preference`、`conversation`、`history`。历史默认包含已关闭记录，进展和失败默认还查已完成记录。显式 `include_closed` 优先。核对 `state` 与适用条件后再引用。`query_facts` 的 `intent` 只影响排序，默认不指定。

两种查询都支持将整段检索词包在英文双引号或中文双引号内做精确短语检索，跳过同义扩展和向量匹配。普通查询在授权与筛选范围内合并关键词和可用的向量结果。语义候选超过 50 条时返回 `semantic_truncated: true`，可缩小范围再查。该限制不截断关键词命中。`degraded` 可提示仅用关键词或语义不可用。查询输入最多 2000 字、64 组检索词。

### MCP 工具清单（上下文与读写）

| MCP 工具 | 所需权限 | 契约说明 |
|---|---|---|
| `get_my_permissions` | 无需额外权限 | 返回细粒度权限矩阵（含 `sensitive`）、`allowed_tools`、`sync_policy`、`policy_version`、`pending_actions` 与 `instructions`。 |
| `get_status` / `list_sources` | 分类读取、`system:read` 或 `admin` | 普通接入只返回运行标志、版本（如有），来源列表为空。 |
| `ack_sync_status` | 首次全量读取需要 `sync:initial` 或 `admin`，并需要数据读取权限。首次历史补报需要至少一个可通过 `report` 写入的数据类别。启用定时任务需 `work:write` 或不限项目的 `memory:write`，撤权后仍可单独确认停用既有定时任务。 | 首次全量读取用 `initial_full_sync` 下发。历史补报用 `initial_history_backfill` 下发时间窗（`since`、`until`、`history_backfill_days`）、`write_scopes`、`report_kind` 和 `include_project_progress`。首次及定时补报时，Agent 按客户端状态排除用户已归档或删除的会话，不从其摘要或缓存提取事项，也不将其视为历史缺口。按可追溯轮次补报授权材料，项目受限时只用 `general` 提交可写项目内的结构化事项，省略会话字段。有工作写入权时纳入进行中的项目进展。历史补报确认必须传 `session_index_complete=true`，否则服务端拒绝完成确认。控制台创建和编辑接入可设置 `sync_policy.history_backfill_days`（默认 30，范围 1–3650）。修改天数会重新下发一次补报待办。 |
| `report` | 对应类别 `*:write`；敏感需 `sensitive:write` | 提交观察：结构化 `items`（`goal`/`progress`/`decision`/`blocker`/`next`/`todo`/`commitment`/`appointment`/`preference`/`event`/`note`）与自由文本 `text` 通常先写成待整理材料（`organize_state='pending'`），经整理模型复核后生成事实，待核对内容为 `proposed`，原文依据充分且符合发布条件的内容可直接为 `confirmed`（来源仍为 `organizer_inferred`），**不保证立即可查**。完整的单项目工作条目可直接保存为提议，其他条目仍供模型提取。逐项检查 `items[].organize` 和材料级 `organize`。项目受限接入只接受符合范围的结构化条目，新接收的有效条目直接记为 `proposed`，返回 `organize='done'`。带幂等去重与凭据脱敏；整理阶段沿用上报时的权限快照与显式时间字段。各 Agent 上报同一任务状态时，请沿用 `topic_key` 与对象，并将实际完成时间写入 `event_at`；较晚完成的状态优先。其他已确认事实的冲突可通过 `conflict_of` 核对。会话上报：`report_kind="conversation"` 时按规范提供 `session_title`；带 `turn`（`original`/`structured`/`compressed`/`session`，均可附可选 `reply` ≤ 500 字（不超过 500 字无需结构化压缩，超过适度摘要；`turn.user`/`turn.reply` 在 501–1000 字时正常接收并返回 `turn_user_over_500`/`turn_reply_over_500` 提醒，超过 1000 字报错）；受限客户端无法读取全文时应通过 `compressed`/`session` 尽力上报用户诉求摘要与反馈）时自动写入 `ctx_user_inputs` 索引（待整理时即可查），且可传可选 `project` 或 `entity_id` 绑定材料级项目归属（显式项目、同轮条目项目冲突或未命中时返回警告且不混入项目回顾）。缺少标题仍接收，返回 `warnings[].code="missing_session_title"`。有稳定 `session_id` 时按 ID 归组；只有标题时在同一 Agent 下按标题归组；缺少会话线索时由整理模型判断是否能匹配已有会话。整理模型生成给用户看的摘要；跨会话汇总用 `report_kind="general"` 并省略会话字段。 |
| `recall` | 同 `query_facts`，会话与用户原话另需 `memory:read`，按项目查需 `work:read` | `mode="default"` 传 `query`，可选 `project` / `entity_id`、`since`、`until`、`intent`、`include_closed`、`limit`（默认 5，最多 20）、`cursor`，同时命中授权事实与 `user_inputs`。`mode="user_inputs"` 可省略 `query`，按时间分页遍历已授权用户输入并返回 `coverage` 与 `alignment_guidance`（中间页续读、末页统一总结确认；权限或范围变化使游标返回 `cursor_invalid`）。受限令牌仅返回结构化结果。 |
| `query_facts` | 对应类别 `*:read`；敏感需 `sensitive:read` | 按对象（`entity`/`entity_id`/`with_entities`）、类型、状态、时间、关键词检索事实；读取路径不调用 LLM。返回 `resolution`（`resolved`/`ambiguous`/`unmatched`）、`hits`、`leads`、`gaps`、`scope`、分页游标 `next_cursor` 与观测 `query_id`。对象歧义或未命中时不返回事实且不代入相似对象。 |
| `resolve_entity` | 任意 `*:read` | 单独解析对象（精确 → 已确认别名 → 召回 → 上下文打分），返回唯一命中、`ambiguous` 区分信息或 `unmatched` 候选。 |
| `get_evidence` | 对应类别 `*:read`；敏感需 `sensitive:read` | 按 `material_id` 回查调用方可见事实的原文片段（`snippet`）与材料元信息（`fact_ids`、`organize_state`、`linked_evidence` 等）。跨类别/跨敏感的事实既不列出、也不经正文泄漏；只有该材料下全部事实都可见时才附完整 `body`，否则标 `redacted`。无权与不存在均返回 `not_found`。 |
| `get_handoff` | `work:read` | 按 `project` / `repo` / `entity_id` 恢复整理后的项目目标、有效要求、决定、阻塞、下一步、近期进展、已完成与待核对冲突；`requirements` 按显式表达时间较新者优先（未知发生时间记录排序在后且不覆盖显式要求），将 `next_requirement_offset` 传入 `requirement_offset` 翻页。需要逐轮核对用户输入原文/摘要与 Agent 反馈时改用 `recall(mode="user_inputs")`。附带权限过滤后的跨源关联证据 `linked_evidence` 与项目线索 `clues`（开启 `insights` 时）。有 `commitments:read` 时纳入关联待办，敏感待办另需 `sensitive:read`。 |
| `submit_reference` | `memory:write`（未限定项目）且启用图片组件 | 提交 JPEG/PNG base64 受管参考图到隔离受管库，按 `(actor, idempotency_key)` 幂等去重，显式记录提交者与 `source_kind`（`photo`/`screenshot`/`generated`/`reference`）并可选关联 `fact_id`，不推断为用户亲历或偏好。 |
| `link_evidence` / `list_linked_evidence` | 写入权限 / 任意读取权限 | 在 `fact`/`memory`/`segment`/`input_event` 之间建立关联或查询关联证据；查询仅返回当前令牌实时有权限读取的节点，缺少权限的节点从结果中过滤。 |
| `get_insights` / `respond_insight` | 任意读取权限 / 写入、`review:manage` 或 `admin` | 获取基于当前授权可见依据的轻量主动洞察（`commitment_due`、`confirmed_preference`、`past_failure`、`conflict_or_blocker`），或提交 `confirm`/`dismiss`/`complete`/`suppress` 核对响应；任何依据无权或撤权时整条不返回，暂时抑制按期限生效。反馈时重新检查依据可见性，普通接入还需相关事实的类别写权限、项目写入范围和适用的敏感编辑权限。 |
| `list_changes` | 任意 `*:read` | 增量读取事实状态变化。处理后保存 `next_cursor`，后续用 `cursor` 续读。 |
| `list_todos` | `commitments:read`；敏感待办另需 `sensitive:read` | 直接读取结构化待办与承诺清单，与网页「待办清单」共享同一合并逻辑（含上下文事实与授权范围内的录音摘要待办）。支持 `category`（`my_todos`/`their_commitments`/`all`）、`status`（`open`/`done`/`other`/`all`）、`query`、`project`/`entity_id`、`include_proposed` 与 `cursor` 翻页。自动排除本人隐藏项；项目受限或隐私过滤令牌仅返回授权范围内的结构化待办（`partial: true`）。 |
| `create_todo` | `commitments:write`；敏感待办另需 `sensitive:write` | 直接创建一条结构化待办或他人承诺（同步写入为 `confirmed`，无需等待后台整理，立即可在 `list_todos` 和网页待办清单查询）。支持 `category`、`due_at`（带时区 ISO 8601）、`project`/`entity_id`、`person`、幂等键 `topic_key`、`sensitivity` 与 `note`。项目受限令牌须指定已授权写入的项目且不支持同时绑定人物。 |
| `update_todo` | `commitments:read` + `commitments:write`；敏感待办另需 `sensitive:read` + `sensitive:edit` | 更新 `list_todos` 返回的待办（`fact:...` 或 `todo:m:...`）：传 `done=true/false` 完成或重新打开（1:1 关联的事实与录音待办同步更新）；`fact:...` 还支持改 `statement`/`due_at`（已确认的他人或用户待办正文仅本人或 `admin` 可改，普通令牌可改自己创建的 `agent_reported` 待办或提议待办）。受限令牌不可操作 `todo:m:...`。 |
| `confirm_fact` | `review:manage` 或 `admin`（或本人）+ 对应类别 `*:read` + `*:write`；敏感另需 `sensitive:read` + `sensitive:edit` | 确认（`confirm`）或驳回（`reject`）提议事实；确认会解决冲突的旧记录，驳回可恢复原记录。已确认事实只有本人在网页或 `admin` 可改。 |
| `update_fact` | 对应类别 `*:read` + `*:write`；敏感另需 `sensitive:read` + `sensitive:edit` | 修改 `statement`、`due_at`、`state`（`done`/`cancelled` 等）、`sensitivity`，记录到 `ctx_fact_edits`。已确认事实的内容仅本人或 `admin` 可改。 |
| `delete_fact` | `delete:own` 或 `admin + delete:any`，且对应类别 `*:read` + `*:write`；敏感另需 `sensitive:read` + `sensitive:edit` | 永久删除事实并清理 FTS5/向量及无引用的非 pending 材料。 |
| `search_transcript` | `transcript:read` | 按关键词同时匹配当前校对文本与原始转写，可按来源及发生时间筛选。响应展示校对文本，并用 `original_text` 保留原文。 |
| `list_project_history` | `work:read` | 用 `query` 搜索历史工作项目，或用 `project_id`（历史项目 ID 或 slug）查看按发生时间排序的更新。 |
| `list_agent_conversations` | `memory:read` | 列出 Agent 会话（含与项目相关的会话）的最新摘要，传 `agent` 与 `topic` 查看历史；每条带会话标题 `title` 与整理状态 `state`。混合材料按类别和敏感权限控制，历史工作库中的对话另需 `work:read`。 |
| `get_conversation` | `memory:read` + `transcript:read` | 读取一条交谈或摘要记忆及对应原始转写和说话人。非受限管理身份还会收到需要鉴权的相对路径 `audio_export_path`。 |
| 管理工具示例 | 依操作核对 `allowed_tools` 和资源范围，部分可单独委派 | `get_settings`、`pause_listening`、`set_mic`、`list_audio_devices`、`set_network`、`set_asr`、`use_llm`、`list_llm_models`、`list_devices`、`remove_device`、`forget_voiceprint`、`organize_now`、`get_connection_options`、`create_connection`、`list_connections`、`rotate_connection`、`revoke_connection`、`get_admin_log`。 |

`create_connection` / `update_connection` 的 `scopes` 支持全部细粒度项（各 `*:read` / `*:write`、`sensitive:read` / `sensitive:write` / `sensitive:edit`、`delete:own`）。非 owner 的 Agent 只能授予不超过自身 effective scopes 的子集，且不能授予 `admin` / `delete:any`（带 `admin` 或 `delete:any` 的接入只能由用户本人在控制台创建）。

接入返回两版提示词。`generated_prompt` 提供接入方式和身份核对步骤，引导 Agent 调用 `get_my_permissions` 并回传策略版本，不固化权限列表或同步时间窗。`prompt` 默认与其一致，按语言设置自定义提示词时采用自定义内容。两版都保留用户配置的全局规则。控制台复制的配置与首次同步指令直接引导 Agent 获取运行时策略。授权以服务端实际校验为准。

### 开发项目交接

自动提取新事实需要整理模型。本人 `GET /api/status`、管理 `GET /api/admin/settings` 和 MCP `get_settings` 的 `model_configured` 返回 `organize`、`summary`、`ask` 三个布尔值，按各任务覆盖或默认端点判断是否已填地址和模型，不发起连通测试。Agent 上报材料的回执含 `organizer_model`，仅读取后台最近一次结构化提取调用的结果，不发起探测。`status` 为 `ok` 或 `failed` 时附带调用结果记录时间 `at`，未配置为 `not_configured`，无记录或 stdio 无近期服务心跳时为 `unknown`。它不代表本次材料已整理。遇到失败时提示用户，已收材料无需重发，已有事实仍可查。

例如，已授权项目 12 的一次上报可以只包含以下两项。已知实际发生时间时，各项另填 `event_at`。

```json
{"items":[
  {"type":"decision","topic_key":"requirement:title","statement":"用户要求（转述）保留原标题","entities":[{"kind":"project","id":12}]},
  {"type":"progress","topic_key":"progress:title","statement":"已保存原标题，尚未测试导出","entities":[{"kind":"project","id":12}]}
]}
```

`report.items` 沿用现有的 `type`、`topic_key`、`statement` 和项目实体。项目匹配成功后，`get_handoff` 和管理端项目交接使用以下独立分组，不受近期进展的 `days` 限制。

| 事实类型 | topic_key 示例 | 返回分组 | 每页上限 |
|---|---|---|---|
| decision | `requirement:import` | `requirements` 要求与纠正 | 10 |
| progress | `failure:camera` | `failed_attempts` 失败条件和否定原因 | 5 |
| progress | `verification:local` | `verification` 版本和验证范围 | 5 |

冒号后填写稳定且非空的主题。进展组按事件时间及 ID 降序读取可见的 `proposed`、`confirmed` 和 `done` 记录。已确认且只关联一个活动项目的失败记录可生成 `past_failure` 提醒。重试前核对记录中的条件。忽略或完成提醒后不再主动展示，历史仍可查。关闭事实或失去依据权限后提醒退出。

要求单独展示，不混入 `decisions`。每项只写一条要求，兼容的条款分开记录；写入整理阶段不将纯提问、未获确认的 Agent 建议及定时任务产出写成 `requirement:*`。

同项目、同归一化主题、敏感级别相同的要求按显式用户表达时间（`event_at` / `occurred_at`）自动收敛：较新的明确要求替代同主题旧要求（转为 `superseded`，可用 `query_facts` 指定该状态回看），历史更早时间的补报会立即标为 `superseded`，未提供发生时间的补报（`received_fallback`）不覆盖明确时间要求且在排序时置后。同一时间出现不同说法时保留并存。受限上报禁止指定替代目标。

`requirements` 返回可见的开放记录，优先按显式表达时间降序，再按事件时间和 ID 排序。将 `next_requirement_offset` 作为下次的 `requirement_offset`，直到返回 null。权限或数据变更后从首页重新查询。其他组可能重复展示争议或进展，按事实 ID 去重。接手方自行核对工作区、测试范围和用户验收，必要时通过 `recall(mode="user_inputs")` 遍历历史用户输入与 Agent 进展后在对话中一次性向用户确认。

普通接入上报项目时，可在 `report` 顶层同时提供稳定的 `device_id` 和绝对路径 `workspace_path`（项目根目录）。后端仅将设备与规范化路径的组合摘要作为工作区匹配键。无需额外查询项目。唯一匹配且有相应工作权限时回执含 `project_id`，有工作读取权限时另含 `project_name`。后续在同一工作区沿用 ID，逐轮对话用顶层 `entity_id`，纯条目用 `items[].entities[] = {"kind":"project","id":12}`。未匹配或冲突时不要猜测 ID。异步整理不推送二次回执，后续上报可复用已建立的关联。同一项目的不同开发分支和 worktree 沿用同一个项目 ID，项目实体的 `attrs.repo` 可填仓库根地址。项目合并后旧 ID 可解析到保留项目。项目拆分后，工作区或同一接入的稳定会话、工作区内主题能唯一匹配拆出项目时，后端可校正归属。上报携带单个旧 ID 且发生校正时，回执同时给出 `previous_project_id` 和当前 `project_id`。Agent 仅更新本次工作对应的缓存，无需重报，也不要全局替换仍有效的原项目 ID。

普通接入的 `items` 全为同一已匹配项目的工作条目，均有工作区、项目 ID 或稳定主题，且无额外实体和替代指令时可直接保存为提议。混合上报会继续整理原对话。不要上报正常保活、无变化检查或同步过程本身，保留异常及实际变化。

项目受限的接入使用 `general`，每项绑定一个可写项目 ID，省略会话字段及自由文本。重试请沿用原令牌、相同内容、条目顺序与实际发生时间，显式保留 `occurred_at` 或每项 `event_at`。命中重复材料时返回 `duplicate=true`、原接收时间及材料当前整理状态。逐项检查拒收信息，`done` 仅说明材料处理完毕，事实可见性须重新查询。

### 记忆仓库待办

- `GET /api/admin/journal/tasks` 按 `category=my_todos|their_commitments` 和 `status=open|done|other` 查询，默认返回个人待处理事项。支持 `limit` 和 `offset` 分页。传 `preview=1` 时按录音记忆 ID 分组后分页，每组只展示首项，`additional` 表示同组其余项数（默认 0），`total` 为分组前事项总数。
- `POST /api/admin/journal/tasks/toggle` 传入列表返回的 `id` 和布尔值 `done`。传入 `true` 标记已办，传入 `false` 重新打开或将其他记录移入待办。

### 管理后台上下文接口（`/api/admin/context/*`）

- `GET /api/admin/context/facts`、`/entities`、`/evidence`、`/changes`、`/handoff`、`/duplicates`、`/metrics`、`/materials/status`、`/fact/edits`、`/people`、`/review`
- `POST /api/admin/context/confirm`、`/fact/update`、`/fact/delete`、`/entity/alias`、`/entity/update`、`/entity/merge`、`/person/delete`、`/feedback`、`/report`、`/retry_failed`
- 联动更新（仅管理员）：`POST /api/admin/context/propagation/preview`（参数 `old_term`、`new_term` 及可选排除项 `exclude_memory_id`/`exclude_fact_id`/`exclude_segment_id`，返回命中统计与预览片段）、`POST /api/admin/context/propagation/apply`（可选 `include_human_edited` 默认 `false`、`scopes`），`POST /api/admin/context/propagation/undo`（参数 `batch_id`）。人物改名/合并自动保留旧名别名并同步声纹/说话人/标签/关联事实与摘要，`attrs.note` 变更触发后台防抖校准近期未手改关联记录；编辑/纠正记忆、转写、事实时，如存在安全可替换词对且还有其他历史记录命中，响应附带可选 `propagation` 字段（`batch` / `suggestions` / `calibration_queued`）。`GET /api/admin/context/people` 的人物项新增 `note` 字段。人物备注（`attrs.note`）同时纳入每日画像整理、整理器对象清单保底，以及非受限令牌的 `resolve_entity`、`list_entities` 与 `query_facts` 关系词检索。
- `GET /api/admin/journal/agents` 传 `exclude_projects=1` 时从 `dialogue` 结果中排除关联活跃项目的对话（`GET /api/admin/journal/timeline?kind=dialogue` 同理）。
- 网页端已切换至新版视图（`#/journal/context`、`#/journal/ask`、`#/journal/timeline`），旧版 `projects`/`commitments`/`search` 等路由自动重定向至 `#/journal/context`，快捷手记弹窗（`QuickNoteModal`）直接通过 `POST /api/admin/context/report` 入库；敏感事实**不折叠显示**（仅带「敏感」标签），项目合并可由本人核对，也可由整理器在仓库身份一致且无授权冲突时归并。
- `POST /api/admin/memory_rules`、`/api/admin/context_rules`、`/api/admin/summarize_rules` 保存时可传布尔值 `reorganize_history`，默认 false。true 会在返回前安排相应历史材料的分批处理，返回成功表示已安排，完成时间取决于模型和队列。
- 未指定类型和关键词时，时间线对话可带 `dialogue.progress_ids`，列出本次上报单独支持的可见进展 ID。进展仍独立分页，前端按可见性归组。
- `GET /api/admin/organize` 返回材料模型是否暂停 materials_paused、待整理转写句数 pending、材料数 materials_pending、待刷新的记忆数 refresh_pending、未忽略失败材料数 materials_failed、运行状态及 `queue`（`max_concurrency`、`running`、`queued`、`paused`、`all_paused`、`items`）。`POST /api/admin/organize` 支持可选字段 `scope`（`"all"` 默认、`"materials"` 仅整理新材料并自动解除材料暂停、`"transcripts"` 仅立即整理待整理转写）及 `async`（默认 `false` 同步返回，`true` 立即入队返回 `task` 与 `queue`），不重新排入历史。`POST /api/admin/memories/reorganize` 接受 `id`（`"m:<id>"` 录音摘要记忆）及可选 `async`，重新整理该卡片关联的所有原始转写并记录编辑历史，若包含不同设备或不同场景则按 `items` 拆分为多条独立记忆与语音材料（同步返回 `memory_id`、`memory_ids`、`count`、`split`；异步返回 `queued`、`task`、`queue`）。`POST /api/admin/organize/history` 接受可选字段 `mode`（`"preserve_user"` 默认，或 `"full"`）及可选 `async`，执行前先创建本地数据库安全快照并返回 `backup` 文件名（异步时排入独占队列任务）：`preserve_user` 在保存新结果前保留已有事实和录音摘要，逐条刷新，保留用户手动修改与确认内容及非人物标记，由整理模型自行判断在不冲突前提下补充融合、冲突以用户版本为准；`full` 清空全部自动整理结果与自动摘要后从原始材料、原始转写与独立手记完整重建。`POST /api/admin/organize/queue/pause`、`POST /api/admin/organize/queue/resume`、`POST /api/admin/organize/queue/cancel` 接受可选 `id`（操作单个任务）或 `all: true`（省略 `id` 时默认全部），返回最新 `queue` 快照。大模型整理队列最多 3 个任务并发，超出 FIFO 排队。对应管理 MCP 工具 `rebuild_memory(mode, confirm=True)` 须先征得用户明确同意后传 `confirm=true` 调用。以上操作均需管理员权限。
- `POST /api/admin/memory_rules/reset` 和 `POST /api/admin/context_rules/reset` 可传字符串 section，仅恢复该键的仓库默认值并清除该键的自定义覆盖。省略 section 恢复当前接口的全部分区。空值和未知键会被拒绝。
- 模型整理规则仍通过 `GET/POST /api/admin/memory_rules` 与 `POST /api/admin/memory_rules/reset` 维护，同时作用于传统整理与 `ContextOrganizer`。
- `GET/POST /api/admin/context_rules` 读取与修改材料规则，`project_guidance` 用于项目提取、项目摘要和工作整理。POST 子路径 `/refresh` 更新仓库默认值并保留覆盖，`/reset` 从仓库恢复并清除覆盖。本人 POST `/mcp` 更新同一仓库 main 分支的 `server/src/locket_server/mcp_rules.json`，以内容摘要标识版本。失败保留旧值。
- MCP 规则 schema 1 包含中英文 guidance、project、work、handoff 及 topic_aliases。仅在 Agent 上报时对 decision 的 requirement 和 progress 的 failure、verification 兼容前缀做归一，未知主题照常接收。HTTP 与 stdio 下次读取策略时生效，工具权限、参数类型与传输实现仍由服务端控制。未检测到有效 serve 心跳时，普通 stdio 上报可返回 `waiting_for=serve` 与 `organizer_model.status=heartbeat_missing`，材料已收待整理。

### 令牌、连接与控制台会话接口

- 令牌查看：`GET /api/admin/connections/{name}/token` 返回明文 `token`，仅本机回环的 owner 且带 `X-Locket-Admin: 1` 时可用；旧版仅哈希的令牌返回提示需重新生成。
- 验证连接：`GET/POST /api/admin/connections/verify` 与 MCP 使用相同动态授权计算，回显 `access`、`principal`、`scopes`、`effective_scopes`、`allowed_tools`、`categories`、`delete`、`admin`（POST 可传 `token` 验证任意接入）。
- 孤儿清理：`POST /api/admin/connections/cleanup_orphans` 清理同一 `client` + `via=local` 的重复本机接入令牌。
- 控制台会话与密码：`GET /api/admin/session`（返回 `can_delete_day`、`password_set`）、`POST /api/admin/session/login`、`POST /api/admin/session/logout`、`POST /api/admin/session/set-password`（首次设置仅限本机回环；设置后本机回环也需登录会话或 `admin` 令牌）。
- 来源目录、跨源关联与洞察：`GET/POST /api/admin/inputs`、`POST /api/admin/inputs/{root_id}/{scan,toggle,grant}`、`DELETE /api/admin/inputs/{root_id}`、`GET /api/admin/inputs/{root_id}/events`、`POST /api/admin/inputs/events/{event_id}/confirm`、`GET/POST /api/admin/evidence/links`、`DELETE /api/admin/evidence/links/{link_id}`、`GET /api/admin/insights`、`POST /api/admin/insights/{insight_id}/respond`。写操作需 `X-Locket-Admin` 请求头。登记本地目录、管理来源授权、移除来源等操作限本人。

## v1.6.0 接入授权

- 本人可用 `GET /api/admin/agents/access?name=...` 获取项目、接入状态、MCP 调用统计和指定接入的明细。POST 同路径时提交 `name`、`token_id` 和当前 `revision`。可分别修改 `pause`（hour、day、manual、resume）、`expires_at`（UTC 或 null）、`projects`（项目实体 ID 到 read 或 write 的映射，null 不限制，空对象不允许任何项目）。设置项目前需撤销 admin。本人创建接入或首次 apply_local 时可直接传 projects，与令牌同事务写入。另传 new_project 可同时创建项目，按 work:write 授予读写或只读。省略 projects 沿用未限定项目的默认值。重新配置已有客户端请通过授权管理修改范围。
- 本人可用 `GET /api/admin/agents/sharing?id=事实ID` 查看共享范围。POST 同路径提交 `id` 和 `tokens`。null 沿用分类权限与项目限制，空数组仅本人可见，其他数组为允许的令牌 ID。共享不会增加分类或敏感权限，也不会撤回客户端已有副本。
- 项目受限或存在未共享事实时，禁止未分区原文、会话、历史汇总和可能泄露私密内容的管理操作。基础配置和符合权限条件的授权操作仍可通过 MCP 使用。依据只返回授权事实 ID 与元数据。项目限制要求事实涉及的所有项目均在范围内，独立画像按分类授权。使用 `report` 时项目受限接入须传结构化 items，每项仅绑定一个可写项目实体，独立画像可省略实体。项目事实直接以 proposed 入库。
- `sync:initial` 仅下发一次授权范围内的基线任务，完成确认后收回。它不扩展读取范围。`review:manage` 可在已有读写权限内审核事实。`project:manage` 配合项目读写权限允许 rename_project 与 merge_projects，合并需 confirm=true。`device:manage` 支持暂停或恢复收音、列出输入设备、列出和批准或移除设备。`system:read` 允许读取完整状态与来源。管理事件流仍需 admin 和分类读取权限，每轮重新鉴权。
- 每次工具调用验证令牌。支持长连接的客户端可接收策略通知，普通调用也可携带 `_locket_update`。无状态调用按令牌记录版本。每次 `tools/list` 按当前身份、授权范围与功能开关筛选已注册工具，优先列出权限查询、交接、上报、事实查询和取证。客户端缓存的目录需刷新，实际权限见 `get_my_permissions` 的 `allowed_tools` 与 `access`。旧版 stdio 进程须重启加载升级代码。
- 使用统计始于升级后的 MCP 调用，明细保留 30 天，最多记录 20 个结果标识，不保存调用参数或返回正文。最后使用时间独立保留。

## 健康状态、接入验证与维护

接入详情的 `verification` 分开记录本地写入、活动状态、首次成功、已调用能力和已确认策略版本。客户端通过 `get_my_permissions(known_policy_version=...)` 回传匹配的版本才记录策略确认。权限变化或换令牌后需重新验证。

本人可用 `GET /api/admin/connections/progress?name=...` 查询接入进度。返回 `active`、`connected`（已有成功调用）、`policy_confirmed`、`pending_read`、`pending_write`、`history_days`、`has_receipt`（收到过首次读取或补报回执）。判断剩余任务需分别检查两类待办。接口不返回令牌。

- 无范围限制的 `system:read` 或 `admin` 可用 `get_health(after=null, limit=30, subscribe=null)`。默认列活动故障，传 `after=0` 起查含恢复的变化，按 `cursor` 续查至 `more=false`，每页 1～100 条。每个事件保留最新状态。同一故障升级或恢复会改变版本。
- `subscribe=true` 在支持的会话上尝试订阅 `locket://health/current`，`false` 取消。服务心跳只尝试通知最近明确订阅的会话，15 分钟后过期。客户端仍需主动查询。工具结果可附 `_locket_health`。投递尝试按令牌、版本与渠道去重，`visible_at=null` 表示可见时间未知。
- `respond_health(alert_id, version, action, seconds=3600)` 支持 `ack` 和 `snooze`（1～604800 秒），只影响当前接入。版本过期时重新查询。个人确认不会关闭故障。
- 管理员用 `get_organize_status` 查等待原因，从 `list_failed_materials` 取版本，再用 `retry_material(operation_id, material_id, version)` 重排单条材料。操作编号由调用者生成，仅传同一编号可复查。授权变化或编号冲突会被拒绝。`set_general` 可带 `get_settings` 返回的 `settings_version` 作为 `expected_version`，核对 `desired` 和 `effective`。独立 stdio 的 `config_only` 返回 `effective=null`。
- 管理员用 `plan_components(scenes, enabled, semantic)` 预览。本人用 `POST /api/admin/features/prepare`，默认 `action=preview`，用相同参数及返回的 `version` 请求 `start`。按最近一次的 `operation_id` 请求 `status`、`cancel` 或 `resume`，续办还需计划版本。下载量未知为 null。控制台选场景时自动预览并启动，传 recommended=true，按语言补齐本地转写、声纹及已启用的语义检索模型，保留已有路径和云端选择。models 列出待下载项，current_model 和 failed_models 表示当前下载和失败项。未传 recommended 时主要准备运行依赖，新增声纹依赖时也会准备 speaker。取消在步骤之间生效。Docker 缺依赖时按提示在宿主机重建。
- 本人通过 `POST /api/admin/features/search-model` 提交本地模型目录绝对路径 `directory` 和 `GET /api/admin/features` 返回的 `settings_version`（请求字段 `version`）。候选检索索引完成后再切换。

## 本地后端关闭

`POST /api/admin/desktop/shutdown` 仅接受本机回环请求与本机 Host，要求本人管理权限、`X-Locket-Admin: 1` 和 JSON 请求体 `{}`。容器和正在更新的服务拒绝关闭。返回 `{"stopping":true}` 表示已请求正常退出，调用方仍需确认服务停止监听。

## MCP OAuth 2.1 授权接口

面向仅支持标准 OAuth 的远程 MCP 客户端（如 Gemini 网页版、Claude 网页版、MCP Inspector 等）。原有静态 Bearer 令牌（`lk_...`）在 `/mcp` 上保持兼容。`/mcp` 返回 401 时附带 `WWW-Authenticate: Bearer resource_metadata="<origin>/.well-known/oauth-protected-resource/mcp"`（带无效令牌时附带 `error="invalid_token"`）。

| 接口 | 行为 |
|---|---|
| `GET/OPTIONS /.well-known/oauth-protected-resource/mcp` 及 `/.well-known/oauth-protected-resource` | RFC 9728 受保护资源元数据（支持 CORS）。 |
| `GET/OPTIONS /.well-known/oauth-authorization-server` | RFC 8414 授权服务器元数据（支持 CORS，`S256`、`iss` 参数）。 |
| `POST/OPTIONS /oauth/register` | RFC 7591 动态客户端注册（最多 32 个 `https` 或本机 `http` 无 fragment 的 `redirect_uris`；支持 `none`、`client_secret_post`、`client_secret_basic`）。 |
| `GET/POST /oauth/authorize` | 纯 HTML 授权确认页（CSRF Cookie 保护，不含 `form-action 'self'`）。远端需输入控制台密码或 owner 令牌确认。默认新建 Agent 接入（标准/只读/工作/自定义预设，禁止授予 `owner`、`admin`、`delete:any`），已认证时也可绑定已有非 owner/非设备/非桌面接入。 |
| `POST/OPTIONS /oauth/token` | 支持 `authorization_code`（DCR 与公开客户端强制 PKCE `S256`）与 `refresh_token`（轮换并保留 60 秒宽限窗口；授权码重放会撤销已签发令牌）。兼容 Basic 与表单客户端认证。 |
| `POST/OPTIONS /oauth/revoke` | RFC 7009 撤销 OAuth 访问/刷新令牌。 |
| `GET /api/admin/oauth/clients`、`POST /api/admin/oauth/clients`、`POST /api/admin/oauth/clients/delete` | `owner` 可管理全部，非项目受限 `admin` 管理 Agent 可创建、查看和删除自己创建的客户端（同样提供 MCP 工具 `list_oauth_clients`、`create_oauth_client`、`delete_oauth_client` 和 CLI `locket oauth add/list/delete --json`）：列出手动及持有有效令牌的动态客户端（不回显密钥哈希）、手动创建客户端并返回一次性 `client_secret`、删除客户端并级联吊销令牌。 |

OAuth 访问令牌以 `lko_` 开头，刷新令牌以 `lkr_` 开头，数据库仅保存哈希。`lko_` 令牌仅限 `/mcp` 使用，不被 `/api/admin/*`、`/api/skill/*` 或 `/api/recordings` 接受。撤销、暂停或轮换底层 Agent 接入会立即失效其关联 OAuth 令牌。

## 仅支持 Skill 的 Agent HTTP 兼容接口

面向不支持 MCP 的客户端（如小豆），配套说明位于 [`skills/locket-http/SKILL.md`](../skills/locket-http/SKILL.md)。以下接口仅接受 `Authorization: Bearer <token>`（不接受控制台 Cookie 或本机免密），直接复用 MCP 工具注册表、权限与项目/敏感/结构化边界、`agent_access` 进度记录、`_locket_update` 与 `_locket_health`。

| 接口 | 行为 |
|---|---|
| `GET /skills/{skill_name}/SKILL.md` | 返回托管的 Skill 文档（仅限 `locket-http`、`locket`、`locket-admin`；本地存在时直返 Markdown，否则重定向到仓库 Raw 地址）。 |
| `GET /api/skill/tools` | 列出当前令牌在 `allowed_tools` 内的全部工具描述与 JSON Schema 参数。 |
| `GET /api/skill/permissions?lang=zh&known_policy_version=` | 等价调用 `get_my_permissions`，同步更新连接与策略确认状态。 |
| `POST /api/skill/tools/{tool_name}` | 以 JSON 对象请求体调用指定工具（无参工具允许空体或 `{}`）。 |
| `POST /api/skill/call` | 单入口别名，请求体为 `{"tool": "<tool_name>", "arguments": {...}}`。 |

错误映射：`401`（`token_required`/`token_invalid`）、`403`（`permission_denied`/`owner_only`/`consent_required`）、`404`（`tool_not_found`/`not_found`）、`409`（`conflict`/`version_conflict`）、`400`（`invalid_input`）。

## 远程管理 API

[管理 Skill](../skills/locket-admin/SKILL.md) 使用本人已配置的 HTTPS 服务，以下路径相对 `/api/admin`。每次携带 `Authorization: Bearer <token>`，写操作另需 `X-Locket-Admin: 1` 和 JSON。显式凭据优先于控制台会话与本机免密。令牌失效返回 401，普通或项目受限接入返回 403。本人操作返回 `403 owner_only`，不能通过 `confirm=true` 代替本人登录。

本人创建接入时，`POST /connections` 可传 `{"client":"codex","preset":"manager"}`。该预设与 `scopes` 互斥，公网或自定义地址仍须确认。预设包含五类读写、敏感读写与修改、两种删除、管理及全部细分委派权限，不包括 owner。网页选中管理时预填这些权限，保存时按实际选择提交。CLI 可用 `connect add <client> --manager`。显式权限列表与已有令牌都不会自动扩展。

| 接口 | 行为 |
|---|---|
| `GET /management`、`GET /connections/verify` | 前者返回身份、当前 scopes、owner、运行模式、待重启项及预设 manager_scopes。仅 owner 额外收到 server.name 和 server.platform，分别为服务端主机名和操作系统。后者核对实际 MCP 工具。 |
| `GET /health`、`POST /health/respond` | 分页与 MCP 健康查询一致。提交 id、version、action 及可选 seconds。回执仅影响当前令牌。 |
| `GET /organize/failures?offset=0`、`POST /organize/retry` | 每页最多 10 条，不返回材料正文或错误原文。提交 operation_id、material_id 和 version，复查时只传 operation_id。与 MCP 共用操作记录。 |
| `GET /settings`、`POST /general` | 修改常规设置可传 expected_version，取自 settings_version。过期返回 400。核对 desired、effective、mode 和 restart_needed。 |
| `GET /connections/grants`、`POST /connections/update` | 仅列可管理的普通接入。把 version 作为 grant_version，提交 name 及完整 scopes 或同步策略。过期重新查询。本人可单独提交 name、display_name（去除首尾空白后 1–40 个可打印字符），可带 grant_version。GET /tokens 返回显示名，未设置时沿用 name。仅改显示名不改变 MCP principal、令牌、授权或同步指令。创建接入与本机写入也可传 display_name。自定义名称与在用的 Agent、设备名称及系统保留名冲突时拒绝，按 NFKC 归一、去除首尾空白并忽略大小写。已删除接入的显示名可复用。 |
| `POST /features/prepare` | 管理员可用 preview。selected 和 removed 分别列出场景解析后的组件与将移除的组件，预览不写入配置。任务保存 extras、removed 和 models，完成后可核对运行库安装及停用项。实际安装、取消及续办由本人执行。管理 Agent 可从健康接口查看最近任务、备份时间和更新状态。 |
| `POST /devices/setup`、`POST /devices/setup/status` | 仅 owner。前者提交 base、可选 voice，返回含凭据的 url 与仅供查询的 setup_id。后者请求体仅传 setup_id，返回 state（waiting 附 expires_at、expired、unavailable 或 paired）。配对后返回 name、approved_at、online、audio_received。音频状态取当前进程中配对后收到的音频，不代表转写成功。 |
| `GET /update`、`POST /update/check`、`POST /update/rules` | 查询状态、检查发行版与云端规则（`rules_update`：MCP / 上下文整理 / 记忆整理三组默认规则）；`POST /update/rules` 仅限本人免重启一键同步（可选 `kinds`），保留自定义规则覆盖。安装及回退由本人执行。重连后核对 operation.operation_id、target、state 与 current_version。 |

系统更新的 scope=rules 只更新 Skill 文件。整理规则与 MCP 指引使用独立的 context_rules 接口。重启后核对 operation.operation_id、operation.target、operation.state=verified 和实际运行版本，免重启操作以 completed 和 last_diff.restart_required=false 为准。

Windows 安装目录中，`GET /api/admin/autostart` 可额外返回 `windows_install`（安装根目录），供所有者核对系统卸载项。网页只跳转本机系统设置，不提供远程卸载接口。

原生 POSIX 的完整及核心程序更新需要重启时，启动器等待新服务监听、版本匹配和数据库复查回写，超时为 120 秒。启动失败后仅在同一操作、数据库版本兼容、完整性与文件校验通过时回退程序文件。原更新状态为 error，recovery 为 files_restored 表示已还原文件，仍需核对旧服务是否在线。回退受阻时保留恢复点及现有数据库。Windows 依赖更新使用独立助手，Docker 由宿主机更新镜像。

## 管理 Agent 的 MCP 操作

先调用 `get_my_permissions`，按 `allowed_tools` 操作。管理 Agent 可以直接使用这些工具，不需要服务器文件权限、SSH 或修改运行代码。单独的 `admin` 权限不会自动授予分类读写、敏感信息访问或删除权限。

| 任务 | 调用顺序与边界 |
|---|---|
| 检查运行方式 | `get_settings` 查看 `runtime.mode`。在线 HTTP MCP 为 serve，修改后检查 restart_needed 和设置回读。独立 stdio 为 config_only，配置写入文件，运行中服务需重启才能应用。 |
| 更改设置 | 用 `set_general` 设置整理周期、保留时长、时区。缩短保留时长需确认。用 `set_merge`、`set_search`、`set_speaker` 管理多源去重、语义检索和说话人识别。 |
| 整理规则 | `set_summarize_rules` 调整词表、关注点、忽略范围及分段间隔。用 `get_organization_rules` 查看 memory 或 context 的现有规则，确认后用 `save_organization_rules` 提交变更的键。 |
| 立即整理 | `get_organize_status` 查看队列和运行方式，在线服务调用 `organize_now`，然后复查计数。使用 `list_failed_materials` 查看编号，`manage_failed_material` 每次只操作一个 material_id。ignore 和 restore 都不会重试，retry 仅将未忽略的失败材料排回队列。 |
| 管理记忆 | 结构化事实沿用 `query_facts`、`confirm_fact`、`update_fact`、`delete_fact`。旧记录用 `search_memories` 按类型、时间或关键词查询。对 m: 前缀的摘要、会话、观察、活动可调用 `update_memory`、`memory_history`、`revert_memory`、`delete_memory`。回退和单条删除需确认，不可修改原始转写。 |
| 管理事项 | 用 `list_commitments` 获取 memory_id、category、item_key，传给 `set_commitment_done` 完成或重开。 |
| 创建接入 | `get_connection_options` 查看可用路径，`create_connection` 可同时传 scopes、sync_policy、custom_prompt。结果包含新凭据，只交付给指定接入。 |
| 调整存量授权 | `list_agent_grants` 查看具备管理条件的普通 MCP 接入、权限、同步策略和版本，包括其他人创建的普通接入。向本人说明差异并确认，再调用 `update_connection`。令牌不变，目标下次调用重新鉴权。 |

例如已确认给名为 writer 的接入增加项目写入，同时保留原项目读取和画像读取权限，可以提交以下参数。version 取刚刚查询的结果。

```json
{"name":"writer","version":"<version>","confirm":true,"scopes":["profile:read","work:read","work:write"],"sync_policy":{"sync_on_turn":true}}
```

- scopes 是完整替换，省略时保留。sync_policy 按字段更新。版本变化后重新获取并核对差异。confirm 是调用者对用户已确认的声明，不能替代独立的本人认证。
- 目标的现有权限和拟授权限均不得超过调用者。列表排除自己、本人、设备、管理与委派令牌、跨来源删除令牌及可见更多私密事实的接入。项目限制、到期与停用状态保持不变。修改其他人创建的接入时，不能新增敏感权限、写提示词、取令牌、轮换或吊销。原有 `list_connections` 仍只列出自己创建的接入。
- 密钥、首次云端授权、全局 Agent 指令、授予管理能力、项目访问限制及单条记忆共享保留本人控制。受限 Agent 无法读取旧汇总、旧记忆历史或原始依据。

## 共享检索维度

以下入口接受可选的 `filters` 对象。响应中的 `available_dimensions` 列出已注册的名称与类型，单条结果的 `dimensions` 返回有值的维度。目录和转写、旧记忆返回 `items`，结构化事实返回 `hits`。各入口沿用原有权限和分页规则。翻页时保持相同条件。

| MCP 入口 | 数据 | 可直接查询的维度 |
|---|---|---|
| `search_transcript` | 转写片段 | `language`、`speaker`（me 或 other）、`source_kind` |
| `search_memories` | 管理权限下的记忆与转写 | 记忆有 `kind`、`source_kind`，转写沿用上一行 |
| `query_facts` | Agent 上报、语音整理或手工录入的可见事实 | `type`、`state`、`category`、`origin` |
| `list_input_events` | 另行授权的图片事件 | `format`、`capture_date`、`capture_local`、`capture_offset`、`capture_basis` |

- 同一请求中的多项条件取交集，最多 12 项。文本按完整值匹配，区分大小写。日期支持 YYYY-MM-DD 和含 `gte` 或 `lt` 的范围。缺少对应维度的记录不会命中。未知名称、类型错误和无效日期会报错。筛选先于分页。
- `GET /api/admin/search` 与 `GET /api/admin/context/facts` 使用 URL 编码后的 JSON 对象作为 `filters` 参数。内置问答助手也可在记忆和事实检索中选择已登记的字段。
- 例如调用 `search_transcript` 传入 `{"filters":{"language":"zh","speaker":"me"}}`，调用 `query_facts` 传入 `{"filters":{"category":"work","inferred_subject":"预算"}}`。筛选条件不会授予读取原件、未整理材料或其他类别事实的权限。事实状态仍受 `states` 和 `include_closed` 控制。

### 模型提取的检索线索

所有入口支持 `inferred_subject`（主题）和 `inferred_place`（地点）。这两项是模型推测，须核对正文。整理器在原有的材料整理请求中提取线索，保存时要求值同时出现在事实陈述和原文片段中。只处理实际经过整理器的新事实。没有匹配线索时可去掉推测条件，改用原有关键词或其他条件检索。执行维度筛选本身不调用生成式模型。

本机可用 `locket infer-dimensions <segment|memory|fact|image> <ID>` 为单条记录补充线索。前三类使用数字 ID，例如 `s:42` 对应 `locket infer-dimensions segment 42`。图片使用当前有效的用户确认事件 ID。该操作将经过脱敏处理的正文前 4096 字发送给已配置的大模型，使用云端服务时文字会离开本机。自动脱敏可能遗漏个人信息。图片仅发送用户确认文字，录音仅发送转写文字，优先使用校对版本。原图、音频及本地路径不会作为附件发送。

重新提取有有效结果时替换该条记录原有的模型线索。修改正文或校对转写后旧索引失效，删除原记录时关联索引一并清除。升级不会自动把历史记录批量发送给模型。

## 通过 MCP 保存参考图

`submit_reference` 会在服务端持久保存副本。需要开启图片处理、安装图片运行库，并由未受项目或单条事实限制且具有 `memory:write` 的接入提交。可用性以 `get_my_permissions` 和实际操作校验为准。

| 参数 | 行为 |
|---|---|
| `content_base64` | 必填，JPEG 或 PNG 的标准 Base64 内容，解码后 1 字节至 16 MiB。不要传服务器路径或 data URL 前缀 |
| `source_kind` | 默认为 `reference`，也可标注 `photo`、`screenshot`、`generated`。提交者由令牌确定 |
| `filename`、`note` | 文件名不用于生成服务器路径。说明最长 2000 字，可进入事件正文 |
| `occurred_at`、`time_basis` | 显式时间使用带时区的 ISO 8601，精度最高为毫秒，同时指定 `capture`、`metadata` 或 `user`。未知时省略两项，保留可提取的拍摄信息 |
| `idempotency_key` | 可选，最长 128 字符。同一提交身份以相同键重试相同文件时复用原响应并返回 `deduplicated=true`。更换文件会冲突，重试不能用来修改说明 |
| `fact_id` | 可选，关联调用方可访问的现有事实。关联不会授予额外读取权限 |

响应包含 `source_id`、`source_type="managed"`、`asset_id`、`version_id`、`event_id`、`submitted_by`、`source_kind`、`body` 和 `dimensions` 等。保存后返回 `ocr_state=pending` 或 `not_installed`。后台识别完成后用 `list_input_events` 查询 `done`、`empty`、`failed` 或 `cancelled`。仅成功时追加文字，已纠正或失去授权的旧任务不会覆盖正文。上传会返回本次提交结果，后续列表和取原件仍需独立授权。

受管资料共用来源 `managed:references`。来源授权覆盖该库，不按单次提交或项目自动分隔。副本保存在数据库所在目录下的 `inputs/managed/`。手动、定时和升级前快照包含当前受管图片，恢复后需重新启用来源并授权。移除来源或索引不会自动擦除文件。

## 本地目录文件与 MCP 权限

以下入口处理文件格式、大小、EXIF 拍摄时间和用户确认的文字。暂不提供看图问答、图片语义检索或定时扫描。原图保留在用户目录。完整数据库快照包含路径、授权和文字记录，不包含这些原图。

可在控制台「录音与设备 → 资料来源与授权」管理目录，或在运行服务的机器上使用 `locket inputs`。注册后需手动发起扫描。扫描读取文件并排队，后台提取元数据需服务运行、已选图片组件且已安装 Pillow。手动组合可在控制台勾选「图片目录索引」，然后在原生服务目录执行 `uv run --no-sync locket features --install` 并重启服务。

在 `auto` 模式下，首次登记目录后启用图片组件，移除最后一个目录后取消自动选择。CLI 报告、依赖安装、服务端和 stdio 都会检查已登记目录。手动关闭后，后台处理和 MCP 目录读取停止。本机仍可查看状态、暂停、取消、撤权、纠正、遗忘和移除。登记、扫描、恢复、重新绑定、重试、新授权和图片文字推理需要启用图片组件。要暂停指定来源，请使用 `locket inputs pause <来源ID>`。

服务端串行调度图片元数据子进程，单项默认限时 90 秒。音频忙时让行，超时或子进程异常会按任务重试规则处理。任务不携带 Agent 授权，读取结果时按当前令牌和目录授权检查。每次扫描递归读取普通 JPEG、PNG 文件，跳过符号链接。单文件读取上限 16 MiB。

```sh
locket inputs register "/absolute/path/to/folder"
locket inputs list
locket inputs scan <来源ID>
locket inputs tasks
locket inputs events
locket inputs grant <来源ID> <Agent名称> summary
locket inputs grant <来源ID> <Agent名称> none
```

- 授权级别为 `none`、`summary` 或 `original`，每次替换该来源对指定 Agent 的授权。摘要包含拍摄日期、时间、已知时区偏移和手动确认的文字。原件授权包含摘要及**整个目录下已索引文件的完整字节**，可能包含定位元数据。请只授权专用目录。撤权不会收回已交付的内容。
- Agent 还需要有效的 `memory:read`，受项目或事实范围限制的令牌无法读取。通过 `get_my_permissions` 查看实际权限。旧的聚合读取权限单独使用不会共享目录。
- `list_input_events(cursor="", limit=20, source_id=null, time_field="imported_at", since=null, until=null, filters=null, text="")` 的 `text` 支持最多 200 字符的字面子串，英文字母忽略大小写，可查当前说明、备注和已提取的 OCR 文字。只返回获准的当前版本有效事件，最多 100 条。按所选时间倒序，时间相同时按事件 ID 倒序。返回 `items` 和下一页的 `next`，末页为 null。翻页保持筛选条件不变，数据变化或游标失效时重新查询。
- `source_id` 是目录 ID。目录事件返回 `source_type=directory`，受管事件返回 `source_type=managed`。事件还包含文件实例 `asset_id`、内容版本 `version`、事件 `id`、类别、处理器、置信度与正文。摘要不提供文件路径或内容摘要哈希。
- `time_field` 可选版本首次导入时间 `imported_at`、事件生成或确认时间 `processed_at`、实际发生时间 `occurred_at`。旧字段 `received_at` 等同于 `processed_at`。时间范围包含 `since`，不含 `until`，接受带时区的 ISO 8601 时间，最高毫秒精度，返回 UTC。发生时间未知时为 null，按发生时间排序时排在末尾，限定发生时间范围时排除。`time_basis` 标明时间依据。
- `available_dimensions` 列出已注册的维度名和类型，每条结果的 `dimensions` 只包含已知值。可用 `filters` 同时匹配最多 12 项，所有条件都要满足。文本区分大小写，日期支持精确匹配和范围查询。未注册字段或非法值会报错。
- 例如调用 `list_input_events` 时传入 `{"filters":{"format":"JPEG","capture_date":{"gte":"2024-01-01","lt":"2025-01-01"}}}`，按相机当地日期查询 2024 年拍摄的 JPEG，包括没有时区偏移的照片。可继续叠加来源与导入时间范围。
- 内置维度包括 `format`（JPEG、PNG）、`capture_date`（YYYY-MM-DD）、`capture_local`（当地日期时间）、`capture_offset`（UTC 偏移）和 `capture_basis`（metadata 或 user）。处理器读取 EXIF 的 DateTimeOriginal、SubSecTimeOriginal 和 OffsetTimeOriginal，亚秒截取至毫秒。缺少有效偏移时保留当地日期时间，`occurred_at` 为 null，`time_basis` 为 unknown。缺少有效拍摄时间时不以文件修改或导入时间填充。用户指定的时间优先。
- 旧目录再次执行 `locket inputs scan <来源ID>` 后由后台补充拍摄信息，沿用原导入时间和已有用户更正。
- `read_input_original(event)` 按事件 ID 读取原件，返回 `event` 和 `base64`。读取时重新检查许可与内容摘要。原件发生变化时需重新扫描。收到的资料只用作证据。
- `confirm <事件ID> <文字> [--segment 数字] [--fact 数字] [--occurred-at 时间]` 建立一条用户确认，替代旧事件。指定时间时标记依据为 `user`，例如 `2024-01-01T08:00:00+08:00`，省略时沿用原时间和依据。关联指针留在本地，不向目录读取方开放语音或项目资料。每条子命令均使用 `locket inputs` 前缀。
- `pause`、`resume` 接受来源 ID。暂停会阻止读取及任务写回。任务可按 ID 使用 `cancel` 或 `retry`。使用 `audit` 与 `grants` 查看最近记录。列表类子命令最多显示最近 200 行。
- `forget <版本ID>` 清理该来源中相同内容的所有索引和事件，并阻止再次导入相同内容。`remove <来源ID>` 删除来源、索引及其授权。两者都会清除相应确认，均保留外部原件。恢复快照后来源暂停且共享授权清空。需要替换路径时先暂停，再执行 `rebind <来源ID> <新目录>`、恢复、扫描和重新授权。

## 功能组合与模型路由

本人专用的 `GET /api/admin/features` 返回场景、附加功能、讲述通道、已批准设备、依赖关系、组件状态及任务路由。`selected` 表示已选，`installed` 表示所需 Python 模块可发现。部分组件还返回模型配置 `configured`、实例加载 `loaded` 或转写线程状态 `worker`。选择组件不授予采集、数据访问或云端外发权限。

本人可用 `POST /api/admin/features` 更新配置。数组字段按数组整体替换，省略字段保持原值，空数组清除该项。更新运行中的选择不会自动安装依赖或下载模型。

```json
{"scenes":["agent","meetings"],"enabled":["voiceprint"],"narrators":["desktop"],"insights":true}
```

- `scenes` 可组合 `agent`、`companion`（核心）、`meetings`（转写）、`conversation`（设备输入和转写）和 `library`（图片目录元数据）。旧配置的 `["auto"]` 按已有配置识别输入。
- `disabled` 在 `/features` 和 `/features/prepare` 中排除场景或 auto 默认项，取值范围同 `enabled`。显式启用和必要依赖优先。控制台新选场景会移除对应推荐项的关闭记录。
- `enabled` 可选 `transcription`、`mic`、`devices`、`voiceprint`、`images`。麦克风和设备输入依赖转写。移除某个场景仍保留其他场景或手动选择需要的组件。
- 本人调用 `POST /api/admin/phone` 生成 `/record#pair=…`，10 分钟内手机以 `POST /api/recordings/phone` 和 JSON 字段 secret 一次兑换 recording_token，权限为 transcript:write。失效返回 404。本人以 `POST /api/admin/phone/cancel` 和 secret 取消未兑换链接。已兑换及历史令牌在设备列表中撤销。
- `GET /api/admin/search/sources?q=…&limit=15&offset=0` 返回 items 和 has_more。非受限且拥有全部事实类别读取权限的管理员可查原始材料，敏感材料另需相应授权。本人还可查已启用图片来源的当前事件。记忆及转写仍用 /search。
- 会话上报 turn 可带 trigger=scheduled 标明定时任务。普通对话的定时补传省略该字段。项目详情按授权附上 body 和同一轮的 reports 标识。
- 记忆仓库使用 `GET /api/admin/context/facts?view=projects` 在分页前筛选项目事实，排除仅来自会话的未确认操作类项目。`GET /api/admin/insights?view=overview` 仅返回每 2 小时全局跨来源洞察分析（无新内容时跳过）及授权 Agent 提交的 `proactive_advice`（`state=active`），依据当前权限过滤（不要求文本哈希强一致，但任一引用被删除、撤回或无权限时隐藏），附带 `category`（`connection`/`risk`/`opportunity`/`pattern`）、`evidence_preview`（至多 4 条关联依据摘要）、`advisory_only`、`reference_notice`、`advisory_notice`（声明仅供参考、不代表用户真实意思表述）以及 `last_analyzed_at`、`interval_hours`（2）、`model`。limit 默认 10，限制在 1 到 50，概要卡片请求 3 条。功能开启时 count 为本次返回条数，total 为当前可见总数，next_offset 为下次请求的 offset，末页为 null。省略 view 保留原确定性线索与 `proactive_advice` 查询行为。
- `POST /api/admin/insights/refresh` 手动触发一次全局跨来源洞察分析（`force=true`，不受 2 小时冷却与指纹未变化限制），返回执行结果与最新 `overview` 列表。材料整理不会自动触发该分析；后台独立每 15 分钟检查是否满 2 小时且有新增/更新内容。MCP 侧支持 `get_insights` 查询（返回 `advisory_notice` 与每条 `advisory_only`）和 `submit_insight` 上传参考洞察（`origin='inference'`，不会覆盖人工忽略项，且在周期刷新时保留）。
- `GET /api/admin/context/review` 返回的每条待确认事实附带 `review_kind`（`conflict`/`disputed`/`sensitive`/`person`/`commitment`/`other`）、`review_reason`（中文说明）、`is_voice`、`has_agent_project` 与 `scene`（录音场景标签，仅语音来源且存在时填充），若存在 `conflict_of` 则附带可见的 `conflict_target`（含 `id`、`statement`、`display_statement`、`event_at`、`state`）。待确认队列精简为争议、冲突、敏感信息、存疑待办/承诺、项目合并与声纹确认（不再列入普通未确认人物 `note`）。对 `owner` 作用域同时返回 `voiceprints`（来自 `pending_voiceprints`，合并 `app_kv["pending_voiceprint_meta"]` 中的 `origin`、`suggested_person`、`evidence`、`confidence`、`anonymous`、`memory_id`、`confirmed_person` 与 `audio_available`），`has_more` 同步计入声纹队列。`GET /api/admin/voice/recordings/{audio_id}/audio` 也支持预览与 `pending_voiceprints` 关联的非设备来源录音原件（保留路径校验）。
- `POST /api/admin/context/review/auto_decide` 接受可选 `limit`（1–60，默认 30），使用当前整理模型批量分流非敏感待确认记录：自动驳回保活探测/噪声、自动确认有效记录（非冲突先后进展清除 `conflict_of` 避免覆盖旧记录），保留敏感记录及涉及人工已编辑冲突对象的记录。返回 `{ok, processed, confirmed, rejected, kept, remaining}`。
- `insights` 为独立布尔开关，旧配置默认开启。关闭时 HTTP 和 stdio 的工具列表及 `allowed_tools` 移除洞察工具，已有连接再次调用返回 `feature_disabled`，交接省略 `clues`。管理端查询洞察返回 `available=false` 和空列表。重新开启后按当前授权读取，保留原反馈。仅切换洞察无需重启。
- `narrators` 默认空，支持 `desktop`（本人控制台）。只有选择讲述通道才启用 TTS，首次请求按需加载。同一合成配置下，增减通道复用实例。关闭最后一个通道后，在途任务结束时释放实例，撤权通道不再收到结果。本人通过 `POST /api/admin/narrate` 提交 `{"text":"你好"}`，需启用 desktop，文本限 1 至 500 字，返回 `wav` 字段为 Base64 编码的 WAV。

原生项目在 server 目录执行下列命令。CLI 修改后重启服务。安装使用 uv 的 --inexact 模式保留无关依赖，停用保留已安装库、模型和记忆。

```sh
uv run --no-sync locket features
uv run --no-sync locket features --no-insights
uv run --no-sync locket features --insights
uv run --no-sync locket features --scenes agent meetings --enable voiceprint --install
uv run --no-sync locket features --narrators desktop --install
uv run --no-sync locket features --narrators
uv run --no-sync locket features --semantic-runtime
uv run --no-sync locket model-routes
uv run --no-sync locket model-routes --probe organize
```

容器在构建时指定所需依赖，例如 `LOCKET_EXTRAS="--extra sensevoice --extra semantic" docker compose build`。可用的其他运行库包括 `asr`（Whisper）、`voice`（本地声纹和合成）、`images`（图片元数据）。服务端麦克风使用原生安装。

问答 `[routes.ask]`、摘要与画像 `[routes.summary]`、结构化整理 `[routes.organize]`、显式提取检索维度 `[routes.dimensions]` 与全局主动洞察 `[routes.insights]` 均可独立配置，未覆盖时复用默认 `[llm]`。每个覆盖项支持 `provider`、`base_url`、`model`、`api_key_env`、`consent`、`context_window`、`output_tokens`。云端任务需单独同意 `consent = true`。见 [TOML 示例](../server/locket.example.toml)。控制台可通过以下接口在线编辑并热切换（修改与测试限本人）：
- `POST /api/admin/routes`：`{task, mode: "default"|"same_endpoint"|"custom", provider?, base_url?, api_key?, model?, consent?, context_window?, output_tokens?}`
- `POST /api/admin/routes/models`：`{task, mode, provider?, base_url?, api_key?}`
- `POST /api/admin/routes/test`：`{task, mode, model, provider?, base_url?, api_key?}`

仅查看路由不会调用模型。`--probe` 对指定任务发送三次合成样例请求，分别检查文本响应、JSON 和工具调用格式。远程端点可能计费。探测不传真实记忆，不执行返回的工具调用。失败显示 `unverified`，不会自动改用其他端点。

## 本地模型与数据库升级

- 普通记忆语义排序先限定可读类型、来源、时间、标签和检索维度，再与关键词结果合并并分页。转写原文仅参与关键词检索。后台批量编码占用模型或编码器异常时，普通记忆查询使用关键词。
- 语义检索开关仅控制是否使用模型。控制台应用推荐配置时会准备已启用的检索模型。指定 `[search].model_dir` 时使用本地绝对路径，目录包含独立的 `model.onnx` 和 `tokenizer.json`。CPU 编码器接收 int64 的 `input_ids`，可另接收 `attention_mask` 和 `token_type_ids`。首个输出为批量句向量或逐词元向量，后者按掩码平均。最多 256 个词元。
- 先运行 `locket prepare-search <候选模型目录>` 验证并预建索引。该命令不会更改运行配置。修改目录并重启后切换，恢复原设置并重启可复用原索引。两个模型的索引会分别占用磁盘。配置错误时用关键词检索，模型不会自动上传或下载。
- `GET /api/admin/conversation/audio?id=m:123` 供本人或同时具备 `admin`、`memory:read`、`transcript:read` 的非受限管理 Agent 下载摘要原音。使用控制台会话或 Bearer 鉴权。成功返回不可缓存的 `audio/wav` 附件（16 kHz、16 位单声道），并记录操作。按摘要关联的全部转写查找音频，不受分页影响。旧摘要仅在来源和时间范围明确时按原文查询条件匹配。原音按开始时间顺序拼接，同一文件只取一次，共用文件裁取本卡片关联区间，间隔不补静音。手动保留的录音可在默认保留期后下载。缺少原音、已过期或无法完整读取时返回 410，禁止把错误响应保存成 WAV。下载不改变保留设置。
- 本地转写可将 `[asr].model` 设置为兼容 faster-whisper 的本地目录绝对路径。声纹和语音合成可通过 `[speaker].model_url`、`[speaker].segmentation_model_url` 和 `[tts].model_url` 指定本地 sherpa-onnx 声纹文件、pyannote 分割模型文件与 VITS 目录。`POST /api/admin/speaker` 支持本人传 `model`（预设 ID：`campplus`、`eres2netv2`、`wespeaker-zh-resnet34`、`wespeaker-en-resnet34`）切换声纹模型，切换会重置内存提取器并在后台按需下载缺失权重；更换声纹模型后旧样本保留但标记为不兼容（`GET /api/admin/voice` 返回 `active_model_id`、`active_model_name`、`models`、`segmentation_enabled`、`segmentation_ready`、`compatible_samples`、`total_samples`，每条样本附 `model` 和 `compatible`）。transcription 依赖 voiceprint，包含 mic、devices 间接选择的转写。转写启用期间 POST /api/admin/speaker 不接受 enabled=false。本人启用声纹组件时在后台准备所需模型（声纹及 pyannote 分割模型）。已有文件会复用，指定的本地路径缺失时不自动替换。GET /api/admin/features 的 components.voiceprint.model_state 为 missing、downloading、ready、local_missing 或 failed。本人可对已启用的 speaker 传 background=true 补齐缺失模型，下载失败可同步重试。接口为本人专用的 `POST /api/admin/audio_model/download`，参数 `kind` 为 `speaker` 或 `tts`。下载 TTS 模型需选择本地合成且已启用至少一个讲述通道。请使用可信模型并核对许可。
- 可在 [llm] 或 [routes.organize] 指定 context_window 和 output_tokens，单位为令牌。0 使用保守估算。整理器按路由预算和条数限制组批，超限可回退单条。
- 数据库版本 37。旧程序可能无法正确识别新数据库。升级前停止其他版本的服务和本地 MCP 进程并备份。跨数据库版本回退时保留当前库，在新目录使用匹配版本的程序和升级前快照恢复。加密快照需要 SQLCipher 驱动和原始 `.dbkey`，恢复时可放在快照所在目录，或使用原数据目录下的 `backups/` 布局。密钥应单独保管。

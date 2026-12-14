# 接口契约（HTTP / MCP）

网页、桌面客户端、手机页和 MCP 客户端都按这里的约定实现。需求见 `.kiro/specs/memory-hub/requirements.md` 第 28 条，术语见 [GLOSSARY.md](GLOSSARY.md)。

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
| `pairing_conflict` | 409 | 配对链接已被使用 | `false` |

网页另有客户端伪码 `unsupported`，表示浏览器不支持某项能力，由客户端自己生成。

模型调用失败：非流式 `POST /api/admin/ask` 返回 502 `upstream_error`；流式 `POST /api/admin/ask/stream` 发送 `{"type": "error", "message": …}` 事件后结束。

### 客户端处理规则

- 按 `code` 分支和翻译；`retry` 为 `false` 时停止重试并把片段标为失败。
- 英文界面下，服务端返回的 `error` 仍含中文且有 `code` 时，改用该码的英文说明。
- 录音通道的 `error` 说明按请求的 `Accept-Language` 返回中英文（见第 5 节）。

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

桌面客户端用一次性配对链接换取令牌。链接失效返回 404 `pairing_expired`，已被使用返回 409 `pairing_conflict`。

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

MCP 的 `list_sources`、`search_transcript`、`list_project_history`、`list_agent_conversations`、`query_facts` 和 `list_changes` 统一用 `cursor`。首调用省略，续读把返回的 `next_cursor` 原样传回，并保留相同筛选条件。普通分页到末尾返回 `next_cursor: null`。`list_changes` 即使 `has_more: false` 也返回续读游标，处理完当前页后可保存供下次同步。`query_facts` 有 24 KB 响应预算。

`/api/admin/projects` 不分页。

## 4. 时间与时区

- 响应里的时间一律是带时区偏移的 ISO 8601，按用户时区表示。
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

推荐结果：`{"language", "primary", "secondary", "recommended", "unsupported"}`。`language` 为空、`auto`、`zh`、`yue`、`ja`、`ko` 时首选 SenseVoice；`en` 首选 faster-whisper small；其余语言首选 small、备选 medium，SenseVoice 不支持。

## 7. 兼容策略

- `error` 字符串保留一个版本；新客户端按 `code` 处理。
- `X-Locket-Error` 响应头保留，旧桌面客户端和固件依赖它。
- 录音状态接口在暂停或关闭时仍返回 503，旧客户端靠状态码判断。
- 桌面客户端从 `GET /api/recordings/voice-sample` 取朗读文本；旧后端没有这个接口时回退到本地内置文本。


## 8. 跨 Agent 上下文层（MCP 工具与网页接口）

设计目标与实体解析说明见 [MCP 上下文开发设计](MCP_CONTEXT_DESIGN.zh-CN.md) 与 [整体开发文档](MCP_CONTEXT_DEV_PLAN.zh-CN.md)。

### 权限范围补充

- 分类读写：`profile`、`work`、`commitments`、`memory`、`transcript` 各自独立 `read` / `write`（`memory:read` 包含 `transcript:read`）。
- 敏感数据独立权限（默认全关，旧版 `read`/`write` 不展开）：
  - `sensitive:write`：允许上报 `sensitivity="sensitive"` 材料与事实；未授权时整批拒绝并返回 `sensitive_not_allowed`。
  - `sensitive:read`：允许读取敏感事实、实体、变更与依据原文；未授权时对调用方表现为空/`not_found`，不泄露存在性。
  - `sensitive:edit`：允许修改、改标敏感标记或删除敏感事实。
- 确认/修改/删除权限：确认（`confirm`）需 `admin`（或本人）+ 对应类别 `*:read` + `*:write`；修改、删除还要求对应类别读写，敏感事实另需 `sensitive:read` + `sensitive:edit`。普通令牌上报的观察经整理后默认 `proposed`。

### 网页校对与失败恢复

- 单条忽略与恢复（未发布）。管理员通过 `POST /api/admin/context/materials/ignore` 或 `POST /api/admin/context/materials/restore` 提交 `{"id":123}`。仅失败材料可以忽略，响应的 `changed` 表示状态是否改变。忽略保留原始材料和失败原因，取消计划中的重试，并排除主动重试和批量重试。恢复只重新显示提醒。状态接口的 `failed` 不含已忽略项，`ignored` 单独计数。传入 `ignored=1` 查看已忽略列表，`offset` 用于翻页，每页最多 10 条。

- 管理接口前缀为 \`/api/admin/context\`。旧的 \`POST /review/reject_all\` 已移除，旧页面需刷新。通过 \`GET /review\` 获取当前页，对有 \`version\` 的待处理项按类型提交 \`POST /review/reject_selected\`，例如 \`{"items":[{"kind":"transcript","id":123,"version":"从列表原样取值"}]}\`。仅支持 1–60 项，类型为 \`transcript\` 或 \`fact\`。事实仅允许无冲突、非敏感的提议笔记或事件。返回 \`total\` 和 \`skipped\`，已处理、版本不符和已隐藏的记录跳过。
- 普通转写修正只更新阅读版，保留原始转写。自动校对出现在处理历史中。升级时可明确识别的旧轻微建议转入已忽略，不写入阅读版，也不参与人工反馈学习。
- \`GET /materials/status?counts=1\` 只返回各状态数量。完整状态的最近失败样本含可选的 \`retry_at\`。连接错误和 HTTP 408、502、503、504 最多分别延迟 1、5、30 分钟重排三次，实际执行取决于后台整理周期。\`POST /retry_failed\` 传 \`{"id":123}\` 可重排单条，空对象重排所有失败项。\`retried\` 是重排数量，处理结果以再次查询为准。

### MCP 工具清单（上下文与读写）

| MCP 工具 | 所需权限 | 契约说明 |
|---|---|---|
| `get_my_permissions` | 无需额外权限 | 返回细粒度权限矩阵（含 `sensitive`）、`allowed_tools`、`sync_policy`、`policy_version`、`pending_actions` 与 `instructions`。 |
| `get_status` / `list_sources` | 分类读取、`system:read` 或 `admin` | 普通接入只返回运行标志、版本（如有），来源列表为空。 |
| `ack_sync_status` | 首次全量读取需要 `sync:initial` 或 `admin`，并需要数据读取权限。首次历史补报需要至少一个可通过 `report` 写入的数据类别。启用定时任务需 `work:write`，撤权后仍可单独确认停用既有定时任务。 | 首次全量读取用 `initial_full_sync` 下发。历史补报用 `initial_history_backfill` 下发配置的时间窗和写入类别，完成后传 `mode="initial_history_backfill"` 单独确认。控制台创建和编辑接入可设置 `sync_policy.history_backfill_days`（默认 30，范围 1–3650）。修改天数会重新下发一次补报待办。 |
| `report` | 对应类别 `*:write`；敏感需 `sensitive:write` | 提交观察：结构化 `items`（`goal`/`progress`/`decision`/`blocker`/`next`/`todo`/`commitment`/`appointment`/`preference`/`event`/`note`）与自由文本 `text` **一律先写成待整理材料**（`organize_state='pending'`），经整理模型复核后生成事实，待核对内容为 `proposed`，原文依据充分且符合发布条件的内容可直接为 `confirmed`（来源仍为 `organizer_inferred`），**不保证立即可查**；`items` 只是「强提示」。返回 `material_id` 与 `organize='pending'`（返回值，不是入参）。带幂等去重与凭据脱敏；整理阶段沿用上报时的权限快照与显式时间字段。各 Agent 上报同一任务状态时，请沿用 `topic_key` 与对象，并将实际完成时间写入 `event_at`；较晚完成的状态优先。其他已确认事实的冲突可通过 `conflict_of` 核对。会话上报：`report_kind="conversation"` 时按规范提供 `session_title`。缺少标题仍接收，返回 `warnings[].code="missing_session_title"`。有稳定 `session_id` 时按 ID 归组；只有标题时在同一 Agent 下按标题归组；缺少会话线索时由整理模型判断是否能匹配已有会话。整理模型生成给用户看的摘要；跨会话汇总用 `report_kind="general"` 并省略会话字段。 |
| `query_facts` | 对应类别 `*:read`；敏感需 `sensitive:read` | 按对象（`entity`/`entity_id`/`with_entities`）、类型、状态、时间、关键词检索事实；读取路径不调用 LLM。返回 `resolution`（`resolved`/`ambiguous`/`unmatched`）、`hits`、`leads`、`gaps`、`scope`、分页游标 `next_cursor` 与观测 `query_id`。对象歧义或未命中时不返回事实且不代入相似对象。 |
| `resolve_entity` | 任意 `*:read` | 单独解析对象（精确 → 已确认别名 → 召回 → 上下文打分），返回唯一命中、`ambiguous` 区分信息或 `unmatched` 候选。 |
| `get_evidence` | 对应类别 `*:read`；敏感需 `sensitive:read` | 按 `material_id` 回查调用方可见事实的原文片段（`snippet`）与材料元信息（`fact_ids`、`organize_state` 等）。跨类别/跨敏感的事实既不列出、也不经正文泄漏；只有该材料下全部事实都可见时才附完整 `body`，否则标 `redacted`。无权与不存在均返回 `not_found`。 |
| `get_handoff` | `work:read` | 按 `project` / `repo` / `entity_id` 恢复项目目标、有效决定、阻塞、下一步、近期进展、已完成与待核对冲突。有 `commitments:read` 时纳入关联待办，敏感待办另需 `sensitive:read`。 |
| `list_changes` | 任意 `*:read` | 增量读取事实状态变化。处理后保存 `next_cursor`，后续用 `cursor` 续读。 |
| `confirm_fact` | `review:manage` 或 `admin`（或本人）+ 对应类别 `*:read` + `*:write`；敏感另需 `sensitive:read` + `sensitive:edit` | 确认（`confirm`）或驳回（`reject`）提议事实；确认会解决冲突的旧记录，驳回可恢复原记录。已确认事实只有本人在网页或 `admin` 可改。 |
| `update_fact` | 对应类别 `*:read` + `*:write`；敏感另需 `sensitive:read` + `sensitive:edit` | 修改 `statement`、`due_at`、`state`（`done`/`cancelled` 等）、`sensitivity`，记录到 `ctx_fact_edits`。已确认事实的内容仅本人或 `admin` 可改。 |
| `delete_fact` | `delete:own` 或 `admin + delete:any`，且对应类别 `*:read` + `*:write`；敏感另需 `sensitive:read` + `sensitive:edit` | 永久删除事实并清理 FTS5/向量及无引用的非 pending 材料。 |
| `search_transcript` | `transcript:read` | 按关键词同时匹配当前校对文本与原始转写，可按来源及发生时间筛选。响应展示校对文本，并用 `original_text` 保留原文。 |
| `list_project_history` | `work:read` | 用 `query` 搜索历史工作项目，或用 `project_id`（历史项目 ID 或 slug）查看按发生时间排序的更新。 |
| `list_agent_conversations` | `memory:read` | 列出 Agent 会话（含与项目相关的会话）的最新摘要，传 `agent` 与 `topic` 查看历史；每条带会话标题 `title` 与整理状态 `state`。混合材料按类别和敏感权限控制，历史工作库中的对话另需 `work:read`。 |
| `get_conversation` | `memory:read` + `transcript:read` | 读取一条交谈或摘要记忆及对应原始转写和说话人。 |
| 管理工具（19 个） | `admin` | `get_settings`、`pause_listening`、`set_mic`、`list_audio_devices`、`set_network`、`set_asr`、`use_llm`、`list_llm_models`、`list_devices`、`approve_device`、`remove_device`、`forget_voiceprint`、`organize_now`、`get_connection_options`、`create_connection`、`list_connections`、`rotate_connection`、`revoke_connection`、`get_admin_log`。 |

`create_connection` / `update_connection` 的 `scopes` 支持全部细粒度项（各 `*:read` / `*:write`、`sensitive:read` / `sensitive:write` / `sensitive:edit`、`delete:own`）。非 owner 的 Agent 只能授予不超过自身 effective scopes 的子集，且不能授予 `admin` / `delete:any`（带 `admin` 或 `delete:any` 的接入只能由用户本人在控制台创建）。

接入返回两版提示词：`generated_prompt` 为按客户端与权限自动生成（并拼上全局规则）；实际生效的 `prompt` 在配置了自定义提示词时为「自定义提示词 + 全局规则」，未配置时等于自动生成版。二者随 `sync_config` 一并保存，`_locket_update` 变更时下发。

### 记忆仓库待办

- `GET /api/admin/journal/tasks` 按 `category=my_todos|their_commitments` 和 `status=open|done|other` 查询，默认返回个人待处理事项。支持 `limit` 和 `offset` 分页。传 `preview=1` 时按录音记忆 ID 分组后分页，每组只展示首项，`additional` 表示同组其余项数（默认 0），`total` 为分组前事项总数。
- `POST /api/admin/journal/tasks/toggle` 传入列表返回的 `id` 和布尔值 `done`。传入 `true` 标记已办，传入 `false` 重新打开或将其他记录移入待办。

### 管理后台上下文接口（`/api/admin/context/*`）

- `GET /api/admin/context/facts`、`/entities`、`/evidence`、`/changes`、`/handoff`、`/duplicates`、`/metrics`、`/materials/status`、`/fact/edits`
- `POST /api/admin/context/confirm`、`/fact/update`、`/fact/delete`、`/entity/alias`、`/entity/update`、`/entity/merge`、`/feedback`、`/report`、`/retry_failed`
- 网页端已切换至新版视图（`#/journal/context`、`#/journal/ask`、`#/journal/timeline`），旧版 `projects`/`commitments`/`search` 等路由自动重定向至 `#/journal/context`，快捷手记弹窗（`QuickNoteModal`）直接通过 `POST /api/admin/context/report` 入库；敏感事实**不折叠显示**（仅带「敏感」标签），实体合并只能由用户在网页确认。
- 模型整理规则仍通过 `GET/POST /api/admin/memory_rules` 与 `POST /api/admin/memory_rules/reset` 维护，同时作用于传统整理与 `ContextOrganizer`。
- 上下文材料整理规则通过 `GET/POST /api/admin/context_rules` 与 `POST /api/admin/context_rules/reset` 维护（读/存/一键从仓库重置，失败保留旧值）。

### 令牌、连接与控制台会话接口

- 令牌查看（WP6）：`GET /api/admin/connections/{name}/token` 返回明文 `token`，仅本机回环的 owner 且带 `X-Locket-Admin: 1` 时可用；旧版仅哈希的令牌返回提示需重新生成。
- 验证连接（WP7）：`GET/POST /api/admin/connections/verify` 回显真实 `principal`、`scopes`、`effective_scopes`、`allowed_tools`、`categories`、`delete`、`admin`（POST 可传 `token` 验证任意接入）。
- 孤儿清理（WP6）：`POST /api/admin/connections/cleanup_orphans` 清理同一 `client` + `via=local` 的重复本机接入令牌。
- 控制台会话与密码（WP10）：`GET /api/admin/session`（返回 `can_delete_day`、`password_set`）、`POST /api/admin/session/login`、`POST /api/admin/session/logout`、`POST /api/admin/session/set-password`（首次设置仅限本机回环；设置后本机回环也需登录会话或 `admin` 令牌）。

## v1.6.0 接入授权

- 本人可用 `GET /api/admin/agents/access?name=...` 获取项目、接入状态、MCP 调用统计和指定接入的明细。POST 同路径时提交 `name`、`token_id` 和当前 `revision`。可分别修改 `pause`（hour、day、manual、resume）、`expires_at`（UTC 或 null）、`projects`（项目实体 ID 到 read 或 write 的映射，null 不限制，空对象不允许任何项目）。设置项目前需撤销 admin。新接入默认不限制项目，应在交付令牌前设置范围。
- 本人可用 `GET /api/admin/agents/sharing?id=事实ID` 查看共享范围。POST 同路径提交 `id` 和 `tokens`。null 沿用分类权限与项目限制，空数组仅本人可见，其他数组为允许的令牌 ID。共享不会增加分类或敏感权限，也不会撤回客户端已有副本。
- 项目受限或存在未共享事实时，禁止未分区原文、会话、历史汇总和可能泄露私密内容的管理操作。基础配置和符合权限条件的授权操作仍可通过 MCP 使用。依据只返回授权事实 ID 与元数据。项目限制要求事实涉及的所有项目均在范围内，独立画像按分类授权。使用 `report` 时项目受限接入须传结构化 items，每项仅绑定一个可写项目实体，独立画像可省略实体。项目事实直接以 proposed 入库。
- `sync:initial` 仅下发一次授权范围内的基线任务，完成确认后收回。它不扩展读取范围。`review:manage` 可在已有读写权限内审核事实。`project:manage` 配合项目读写权限允许 rename_project 与 merge_projects，合并需 confirm=true。`device:manage` 支持暂停或恢复收音、列出输入设备、列出和批准或移除设备。`system:read` 允许读取完整状态与来源。管理事件流仍需 admin 和分类读取权限，每轮重新鉴权。
- 每次工具调用验证令牌。支持长连接的客户端可接收策略通知，普通调用也可携带 `_locket_update`。无状态调用按令牌记录版本。工具目录描述服务能力，实际权限见 `get_my_permissions` 的 `allowed_tools` 与 `access`。旧版 stdio 进程须重启加载升级代码。
- 使用统计始于升级后的 MCP 调用，明细保留 30 天，最多记录 20 个结果标识，不保存调用参数或返回正文。最后使用时间独立保留。

## 管理 Agent 的 MCP 操作

先调用 `get_my_permissions`，按 `allowed_tools` 操作。管理 Agent 可以直接使用这些工具，不需要服务器文件权限、SSH 或修改运行代码。管理权限不会自动授予任何类别的记忆读写、敏感信息访问或删除权限。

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

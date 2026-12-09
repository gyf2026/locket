# Locket 功能改进与一致性分析报告（v2）

> 更新日期：2026-12-09 · 代码版本：`b466f84` + 工作区未提交改动
> 上一版：基于 `e6e8b80` 的首版评审（4 路并行评审 + 主审抽查）。本版由主审在当前代码上**逐条核对**首版结论，刷新状态与证据行号，并重排路线图。
> 2026-12-09 追加：§5 由评审结论改写为可执行的三批开发计划（流畅 / 简洁 / 美观），原 Phase 1–4 移入 §9；§7 第 5 批同步。
> 范围：`server/`（Python 后端）、`web-ui/`（React 控制台 / 记忆仓库 / 手机录音页）、`desktop/`（Electron 录音客户端）、`firmware/`（ESP32-S3 / ESP32-C3）
> 工作量约定：**S** ≤ 0.5 天 · **M** 1–2 天 · **L** 3–5 天

## 0. 阅读说明

日常使用与平台支持范围见[当前场景与功能清单](CAPABILITIES.zh-CN.md)。本文保留各批改进的历史评审与实施记录。

### 0.1 状态图例

| 标记 | 含义 |
|---|---|
| ✅ | 已完成：已在当前代码里验证落地，附新证据 |
| 🟡 | 部分完成：主体已做，剩余部分见「剩余」 |
| ⬜ | 仍有效：核对后确认问题仍在 |
| ❓ | 未复核：本轮未逐条验证，实施前需先确认 |

### 0.2 结论摘要（对比首版）

| 维度 | 首版 P0 | 当前状态 |
|---|---|---|
| 后端 | 6 | ✅ 6/6 已完成（B-1 ~ B-6） |
| 前端（功能与一致性） | 7 | ✅ 6/7 已完成（F-1、F-2、F-3、F-4、F-6、F-7）；🟡 F-5 基本完成 |
| 客户端（桌面 / 手机 / 固件） | 5 | ✅ 5/5 已完成（C-1 ~ C-5） |
| 网页端交互与美观 | 4 阶段 + 10 条快速项 | ✅ 2026-12-09 重写为三批（流畅 / 简洁 / 美观）并全部完成，见 §5；原 Phase 1–4 移入 §9 |

首版「最值得优先处理的 8 件事」中，第 1、2、3、5、6 条已处理完，第 4、7 条部分处理，第 8 条（三端语义与文案）剩术语表与个别措辞。**第 1 批「止损」已清空，下一步是第 2 批「契约与术语统一」。**

### 0.3 证据行号的有效范围

自 `e6e8b80` 起变更过的文件，首版行号已失效（结论大多仍成立，位置需重新定位）：

- **后端**：`admin.py`、`admin_api.py`、`app.py`、`cli.py`、`dashboard.py`、`doctor.py`、`ingest.py`、`recording_api.py`、`service.py`、`status.py`、`store.py`、`summarize.py`、`xiaozhi.py`
- **前端**：`App.tsx`、`CopyBox.tsx`、`OnboardingCard.tsx`、`TopBar.tsx`、`AgentsView.tsx`、`CaptureView.tsx`、`ConsoleLoadError.tsx`（新增）、`DevicesView.tsx`、`ModelsView.tsx`、`OrganizeControl.tsx`、`OverviewView.tsx`、`SystemView.tsx`、`consoleHelpers.tsx`、`zh_en.ts`、`AskView.tsx`、`TimelineView.tsx`、`askHistory.ts`（新增）、`copyText.ts`（新增）、`types.ts`、`useLiveStatus.ts`、`RecordApp.tsx`、`recordingApi.ts`（新增）、`recordingQueue.ts`（新增）、`usePhoneRecorder.ts`（新增）
- **桌面端**：`backend.cjs`、`connection.cjs`、`i18n.js`、`index.html`、`main.cjs`、`pcm.js`、`preload.cjs`、`queue.cjs`、`recording-errors.cjs`（新增）、`renderer.js`、`updater.cjs`
- **其他**：`.github/workflows/test.yml`、`install-recorder.sh`、`install-recorder.ps1`、`docs/ARCHITECTURE.md`、`docs/PRIVACY*.md`、`CHANGELOG.md`、`README*.md`

未变更的文件，首版行号仍有效，例如 `mcp_server.py`、`portable.py`、`work_store.py`、`client_detect.py`、`connect.py`、`updater.py`、`asr_models.py`、`agent.py`、`permissions.py`、`MemoryCard.tsx`、`ProfileView.tsx`、`ProjectsView.tsx`、`CommitmentsView.tsx`、`SearchView.tsx`、`SourcesView.tsx`、`TagDirectoryView.tsx`、`CommandPalette.tsx`、`Modal.tsx`、`Drawer.tsx`、`ConfirmDialog.tsx`、`router.ts`、`format.ts`、`api.ts`、`styles/index.css`。

### 0.4 本轮核对方法与局限

- **方法**：对首版全部 P0 与高优 P1 用检索 + 读码逐条核对；P2 与部分 P1 未逐条复核，标 ❓。
- **未覆盖**（与首版一致）：真实设备上的固件运行、Electron 运行时行为、真实 ASR/LLM 模型路径、性能压测、Docker 部署实测。
- **本轮未修改任何项目文件**，唯一产出是本文件；首版原文保留为 `docs/IMPROVEMENT_PLAN.v1.md`。

---

## 1. 跨端一致性问题（改动必须三端协同）

| # | 问题 | 状态 | 当前证据 / 剩余 | 量 |
|---|---|---|---|---|
| X1 | **错误契约三套**：`{error}` / FastAPI `{detail}` / 空 body；无稳定错误码 | ✅ | `errors.py` 统一 body `{"error","code","params","retry"}`；`admin_api.py`/`app.py`/`recording_api.py`/`service.py`/`mcp_server.py` 按稳定码返回；`error` 字符串与 `X-Locket-Error` 头保留一个版本；MCP 错误为 `[code] message`；契约见 `docs/API_CONTRACT.md` | M |
| X2 | **鉴权 scope 语义分叉**：WS / 小智用字面量 `write`/`read` | ✅ | `ingest.py:799,863` 改走 `has_scope(principal, "transcript:write")`；`xiaozhi.py:29,357,454,481,492,535,550,570` 改走 `has_any_read` / `has_scope` | S |
| X3 | **来源名可伪造**：WS 接受 `hello.device` / `?source=` | ✅ | `ingest.py:804` `source = principal.name`；手机页设备名改为只读展示 `web-ui/src/record/RecordApp.tsx:212-218` | S |
| X4 | **「暂停」三端三种语义** | ✅ | 桌面 `main.cjs:75-76`（`paused` / `uploadBlocked`）+ `renderer.js:827 stopWhenBlocked()`；手机 `usePhoneRecorder.ts:167,179` 收到 `recording_paused` / `recording_disabled` 即停麦；文案统一为「暂停接收 / 恢复接收」「服务端已暂停接收」（`TopBar.tsx:116,128,301`、`OverviewView.tsx:126,388`、`DevicesView.tsx:544,586`、`consoleHelpers.tsx:83`、`RecordApp.tsx:87`）。**剩余**：三端状态徽章的颜色与文案对照表（P2） | M |
| X5 | **「删除」可恢复性不一致** | ✅ | 术语三档：「移除」只去标签、记忆保留（`TagDirectoryView.tsx`）；「移入回收站」用于记忆；「永久删除」用于回收站、声纹样本、声纹、画像条目（`SystemView.tsx`/`CaptureView.tsx`/`ProfileView.tsx`）；MCP 描述区分两类（`mcp_server.py:48,532,536,540,619`）；见 `docs/GLOSSARY.md` | M |
| X6 | **状态接口信息过薄** | ✅ | `recording_api.py:182-216` 返回 `{ready, version, paused_reason, source_name, server_time, server_time_ms, timezone}`；暂停或关闭仍 503 并保留 `X-Locket-Error` | S |
| X7 | **术语不统一** | ✅ | `docs/GLOSSARY.md`（中英对照）+ `docs/API_CONTRACT.md`；导航单一数据源 `web-ui/src/lib/nav.tsx`（侧栏、命令面板、页签共用） | M |
| X8 | **i18n 三套词条 + 后端中文消息** | ✅ | 错误码化：`i18n/backend.ts` 的 `ERROR_CODES` + `errorText`；MCP `lang`：`mcp_server.py:73,176`、`work_store.compute_pending_actions`；录音通道 `Accept-Language`：`errors.py` 的 `wants_english`/`recording_message`；网页 `lib/lang.ts`、桌面 `i18n.js` 的 `acceptLanguage` | L |
| X9 | **时间 / 时区口径不一** | ✅ | `timeutil.to_user_iso`/`tz_name`；状态、设置、列表响应顶层带 `timezone`；前端 `format.ts` 优先用服务端时区 | S/M |
| X10 | **分页语义不一** | ✅ | `pagination.py`（默认 20、上限 100、`has_more`/`next_offset`）；管理接口、仪表盘、MCP 统一；`list_projects` 返回键统一为 `items`；`/api/admin/projects` 不分页 | S |
| X11 | **配置 / 规则双写且已分歧** | ✅ | 朗读文本只在 `recording_api.VOICE_SAMPLE_TEXT` 一处，桌面端 `voice-sample.cjs` 从 `GET /api/recordings/voice-sample` 取；ASR 推荐与语言表改用后端（`GET /api/admin/asr/recommend`、`settings.asr.language_catalog`），前端不再硬编码 | M |
| X12 | **版本与更新通道不齐** | 🟡 | CI 已补齐：`.github/workflows/test.yml` 含后端 pytest 矩阵、`web-ui` 的 `npm ci` + `typecheck` + `build`、`desktop` 的 `npm test`。**剩余**：固件 manifest 无 `version`、控制台不展示固件版本 | S |
| X13 | **平台覆盖不一致**（Linux 可下载可更新，但无法配对） | ⬜ | `admin.py:2210` 仍 `if platform not in {"macos", "windows"}`；`:378,1205,2263` 同样只认 macOS / Windows | M |

---

## 2. 后端改进点（`server/`）

### P0（全部已完成）

| # | 改进点 | 状态 | 当前证据 |
|---|---|---|---|
| B-1 | ASR 工作线程遇非识别异常静默死亡 | ✅ | `ingest.py:254-287` `_run` / `_process` 整体兜底（`:274` 注释「任何识别错误都不能让工作线程退出」）；`ingest.py:390-395` `stats()` 暴露 `alive`；`doctor.py:70-73` 新增「转写线程」检查 |
| B-2 | 按时间范围删除误删长期画像与 Agent 活动，且不进回收站 | ✅ | `store.py:2224-2237` `_range_rows` 排除 `kind IN ('profile','activity')`；`store.py:2245-2260` `delete_range` 走 `_snapshot_to_trash` |
| B-3 | 待确认声纹随音频 24h 清理被级联删除 | ✅ | `store.py:123` 新增 `voice_capture_audio`；`store.py:1787` `purge_audio` 排除待确认声纹音频；`store.py:2235` 范围删除同样排除 |
| B-4 | WS / 小智通道用旧版字面量 scope | ✅ | `ingest.py:799,863`；`xiaozhi.py:481,492,535,550` |
| B-5 | `/ws/audio` 允许伪造来源名 | ✅ | `ingest.py:804` `source = principal.name` |
| B-6 | 看板接口未捕获 `PermissionDenied`，窄权限令牌得到 500 | ✅ | `dashboard.py:80-119` 三个路由均捕 `InvalidInput` → 400、`PermissionDenied` → 403 |

### P1

| # | 改进点 | 状态 | 当前证据 / 剩余 | 量 |
|---|---|---|---|---|
| B-7 | 统一错误契约与错误码（X1） | ✅ | 见 X1 | M |
| B-8 | 设备上传「非 204 即重试」会把 400/413 也无限重试 | ✅ | 4xx 不可重试带 `X-Locket-Retry: no` 与 `retry: false`（`errors.py::json_error`）；协议文档 `docs/API_CONTRACT.md` §1、§2 | S |
| B-9 | MCP `search_memory` / `list_commitments` 无分页与 `has_more`（X10） | ✅ | `search_memory`、`list_commitments`、`list_topics`、`list_people`、`list_memory_sources`、`list_projects`、`find_activity` 支持 `offset` 并返回 `has_more`/`next_offset` | S |
| B-10 | MCP 缺 `revert_memory` / `keep_audio` / 回收站 | 🟡 | 已补 `revert_memory`：按 `get_memory_history` 的历史 id 恢复，权限与 `update_memory` 一致并进入 `allowed_mcp_tools`（2026-12-09）。**剩余**：`keep_audio` 与回收站仍只在网页控制台 | M |
| B-11 | 定时整理失败对用户完全不可见 | ✅ | `admin.py:1750-1756` `organize_status` 暴露 `last_attempt_at` / `last_success_at`（及错误字段）；前端 `web-ui/src/console/OrganizeControl.tsx` 展示 | S/M |
| B-12 | 长任务缺进度 / 取消 / 重试（整理、上传、模型下载、更新） | ⬜ | `admin_api.py` 无 `/jobs`；`asr_models.py` 无 `cancel()` | L |
| B-13 | 备份只能创建，没有任何恢复入口 | ✅ | 新增 `server/src/locket_server/recovery.py`；`cli.py:909` `locket backup --restore <快照> --into <目录>`；`server/tests/test_recovery_flow.py` | M |
| B-14 | 迁移档案不含跨客户端项目、画像事实与同步策略 | ⬜ | `portable.py:163-177` sections 仍只有 `settings` / `memories` / `voiceprints`，`version: 1`（无 `schema_version`） | M/L |
| B-15 | SQLite 写锁无重试，跨进程并发直接 500 | ✅ | `store.py` `_begin_immediate`：`BEGIN IMMEDIATE` 遇 `database is locked` 按 0.3 / 0.6 / 1.2 秒退避重试 3 次，其它错误照旧抛出（2026-12-09） | S/M |
| B-16 | `recording_receipts` 永不清理；麦克风缓冲满时静默丢音频 | ✅ | 丢帧已不静默（`ingest.py` `MicSource` 计数、`sources.py` 按秒累计、体检与控制台提示）。回执已定时清理：`store.py` 表加 `created_at`、新增 `purge_receipts`（保留 30 天，按回执写入时间算，离线很久才补传的录音不会被误删），`app.py` `purge()` 调用；数据库版本 18（2026-12-09） | S |
| B-17 | 小智设备重连竞态会误删新连接的注册 | ✅ | `xiaozhi.py` `_run` 收尾只在注册表里还是自己这条连接时才移除（按对象判断，不靠 `session_id` 字符串）；来源状态 `mode` 只在最后一个会话关闭后清空；`server/tests/test_xiaozhi.py::test_reconnect_keeps_the_new_connection_registered`（2026-12-09）。只改服务端，不动固件；新旧连接重叠期间不主动踢旧连接 | S |
| B-18 | 转写失败无重试入口，24h 后录音被清理 | ✅ | `store.py:106` 新增 `transcription_failures`；`ingest.py:224` `retry_transcription`；`admin.py:1738`；`admin_api.py:384` `POST /transcription/retry`；`store.py:1789` 清理时排除失败录音；前端 `web-ui/src/console/TranscriptionFailures.tsx` | M |
| B-19 | MCP 运行时消息不随 `lang` 切换（X8） | ⬜ | `work_store.py:558` `compute_pending_actions` 无 `lang`；`mcp_server.py:171-189` 仅资源 / 提示词带 `lang` | M |
| B-20 | 一键写入客户端配置沿用原文件权限；YAML 整体重写丢注释 | ⬜ | `client_detect.py:648-650,796` 仍 `(path.stat().st_mode & 0o777) or 0o600`；无 `ruamel.yaml` | S/M |
| B-21 | 生成的 stdio 配置用 `LOCKET_TOKEN`，与「专属环境变量」自相矛盾 | ✅ | `connect.py:71-72` `token_env_name()`；`:223,294` 接受 `token_env`；`:309-318,342,365` 按接入生成独立变量名 | S |
| B-22 | CLI 能力明显弱于 Web；两个令牌命令默认值不一致 | 🟡 | `cli.py:909` `backup` 已含恢复；仍无 `update` / `search` / `day` / `trash` / `archive` / `organize` 子命令 | M |
| B-23 | `doctor` 缺运行时健康检查 | ✅ | 已加「转写线程已死」（`doctor.py`）与 `backlog` / `updates` / `voice_pending` 三项（2026-12-09）；更新摘要随心跳落库,体检不发网络请求 | S |
| B-24 | `/api/admin/events` 每 2 秒为每个客户端重算全套状态并 `os.walk` 模型目录 | ✅ | 没在下载模型时 `states()` 不再遍历目录；多条连接共用 1.5 秒内的同一份快照，每条连接仍各自验令牌、吊销后立即断开（2026-12-09） | S/M |
| B-25 | `/api/admin/ask` 把模型失败当 200 正常回答；`int()` 异常原文返回 | ✅ | 复核后只有前半句成立：非流式 `/ask` 模型失败改为 502 `upstream_error`（`agent.py` 的 `AgentResult.error`、`admin.py` 的 `UpstreamError`）；流式 `/ask/stream` 原本已发 `error` 事件；`int()` 原文返回未发现 | S |
| B-26 | `desktop-console` 令牌每次打开数据库被静默升级为 owner | 不做 | owner 只挡「配置云端服务与密钥、创建高权限接入」等操作,本机用户打开网页后台即可完成,权限收紧对本人无意义(2026-12-09 用户判断) | S |
| B-27 | 更新器无取消 / 断点续传；备份失败仍继续；成功后丢弃回滚目录 | ✅ | `updater.py`：替换前的旧文件存到 `.locket-rollback/`（最多留 2 份），`rollback_last()` 一键回退并按需重启；`cancel_update()` 可在下载与替换文件前取消；下载中断后保留 `.locket-update/*.part`，下次用 Range / If-Range 续传；更新前数据备份失败改为中止，不再硬着头皮更新（2026-12-09） | M |

### P2（16 条摘要，❓ 未逐条复核）

时间格式 / 时区（`store.py:644-650`、`admin.py:1228-1244`、`updater.py:412,427`）；分页默认值（X10）；`q` vs `query`（`admin_api.py:334,412` vs `mcp_server.py:233,370`）；隐式响应包装 `{"items": ...}`（`admin_api.py:155`）；文件上传整段进内存无进度（`admin_api.py:782-783`、`ingest.py:594-652`）；内部 Agent 与 MCP 工具定义重复且默认值已分叉（`agent.py:38-180` vs `mcp_server.py:185-502`）；权限判断散落 6 处（X2 完成后 WS / 小智 / 看板已统一到 `permissions.py`，**部分缓解**）；`allowed_mcp_tools` 与 service 层按 kind 再校验导致「工具可见却 403」；超大文件与领域混杂（`store.py` 4900+ 行、`admin.py` 2400+ 行）；私有 API 调用（`connect.py:673-674`、`portable.py:169,313-337`）；测试覆盖缺口（并发写锁、范围删除与回收站、待确认声纹与 purge 的组合）；图片 / 视频 `planned` 缺方向说明（`admin.py:92-96`）。

---

## 3. 前端功能与一致性改进点（`web-ui/`）

### P0

| # | 改进点 | 状态 | 当前证据 / 剩余 | 量 |
|---|---|---|---|---|
| F-1 | 手机录音页令牌被吊销后无限重连 | ✅ | 页面重构为 `record/usePhoneRecorder.ts` + `record/recordingApi.ts`（稳定错误码，如 `recording_unauthorized`）+ `record/recordingQueue.ts`；`usePhoneRecorder.ts:179` 对 `recording_paused` / `recording_disabled` 停麦 | M |
| F-2 | 「问记忆」历史明文常驻 localStorage，退出登录不清除 | ✅ | `journal/AskView.tsx:91,126` 改用 `sessionStorage`；新增 `lib/askHistory.ts` | S |
| F-3 | 来源详情「记忆」范围分页 offset 用过滤后长度，会漏记录 | ✅ | 复核后实际表现是重复拉取与「加载更多」空转（按 id 去重，并不漏记录）；`journal/SourcesView.tsx` 改用已拉取的原始条数 `rawCount` 做 offset | S |
| F-4 | 控制台 6 个视图加载失败后整页空白 | ✅ | 新增 `console/ConsoleLoadError.tsx`（Banner + 「重新加载」），6 个视图全部接入：`ModelsView.tsx:146`、`AgentsView.tsx:1534`、`OverviewView.tsx:144`、`CaptureView.tsx:380`、`DevicesView.tsx`、`SystemView.tsx` | M |
| F-5 | 体检「前往检查」忽略后端 `action`；深链落到错误页签 | 🟡 | 已补 `types.ts:513 action_hash`、`SystemView.tsx:492` 优先用 `action_hash`、`router.ts:42-47,78-110` 补齐 capture / devices / models 映射。**剩余**：深度体检 `probe=1`、CLI 命令用 CopyBox 展示、快速 / 深度体检拆分 | M |
| F-6 | 局域网 HTTP 下所有「复制」按钮必然失败 | ✅ | 新增 `lib/copyText.ts`，`components/CopyBox.tsx:1,21` 统一调用 | S |
| F-7 | 实时状态通道的错误从不展示 | ✅ | `App.tsx:84` 传入 `liveError={!!live.error}` | S |

### P1（按主题归并）

**反馈与错误处理**
- ⬜ F-8 令牌输入错误无反馈，且错误令牌被回填（`TokenPrompt.tsx:14,17-21`；`App.tsx:28-32,63-67`）→ error 态、标红并清空（S）
- ❌ F-9 非 owner 用户看到全部 owner-only 操作 → 复核后基本不用做：控制台里真正只允许 owner 的只有「按时间范围删除」，已由 `can_delete_day` 禁用（2026-12-09）
- ✅ F-10 错误态覆盖不一致 → toast 类已统一走 `showError(err)` → `te(err)`（按 `code` 翻译），加载失败统一 `ConsoleLoadError`。实时状态：复核后技术原文并不显示，真实问题是推送断开后顶栏告警一直不消——现在轮询拿到状态就清掉推送错误，只有推送和轮询都拿不到状态才告警（2026-12-09）（M）
- ✅ F-11 3 处请求竞态无取消 / 序号保护 → 复核成立。`CommitmentsView`、`ProjectsView`（列表与详情）、`MemoryInspectorDrawer`（转写与修改历史）的加载函数加序号保护，只让最后一次请求写回
- ✅ F-12 未保存的编辑被静默丢弃 → 复核成立。记忆抽屉、编辑项目弹窗、接入「权限与提示词」弹窗关闭前对未保存修改弹确认
- ✅ F-13 开关 / 生成类按钮可重复提交 → 复核成立。语义检索开关与下载、手机二维码、保存通用设置加忙碌状态并禁用按钮
- ✅ F-14 数字 / 必填项无前端校验，发出 `NaN` / `null` → 复核后真实缺口只有数字输入（整理间隔、音频保留时长、合并阈值、声纹阈值）；`LlmConfigForm`、`AgentsView` 所列行号处没有该问题。新增 `parseNumber` 在提交前拦截并提示

**一致性（文案、术语、样式）**
- ✅ F-15 「暂停 / 恢复收音」3 套文案 → 已统一为「暂停接收 / 恢复接收」（服务端）与「暂停麦克风 / 恢复麦克风」（本机），证据见 X4
- ✅ F-16 「删除」对应 3 种可恢复性（X5）→ 已统一为「移除 / 移入回收站 / 永久删除」，见 X5 与 `docs/GLOSSARY.md`（M）
- ✅ F-17 破坏性按钮两套样式 → `Button` 新增 `danger-ghost` 变体与 `.lk-btn-danger-ghost`；替换 `SystemView`、`MemoryCard`、`ProfileView` 的手写 ghost + 红字（S）
- ✅ F-18 「编辑 / 修改」两种叫法 → 统一为「编辑」（`MemoryInspectorDrawer.tsx`、`ProfileView.tsx`）（S）
- ✅ F-19 同一麦克风在卡片与表格显示不同状态文案 → `consoleHelpers.inputStatusBadge` 的麦克风行改用 `micStateLabel`/`micStateTone`；Overview 类型列改用 `inputKindLabel`（S）
- ✅ F-20 「立即整理」3 处实现 2 套文案 → `OrganizeControl.tsx`、`JournalApp.tsx`、`TimelineView.tsx` 统一「整理中… / 重试整理 / 立即整理」（S）
- ❓ F-21 网络接入设置在 `DesktopSetup.tsx:148-308` 与 `DevicesView.tsx:242-328,1014-1059` 重复约 200 行 → 抽公共组件（M）
- ✅ F-22 ASR 推荐与语言表前端硬编码且已与后端分歧（X11）→ 前端改用后端 `settings.asr.language_catalog` 与 `GET /api/admin/asr/recommend`，见 X11（M）
- ❓ F-23 命令面板覆盖不全、名称与侧栏不一致、引用废弃 hash、无 ↑/↓ 键盘导航（M）

**功能缺口（后端已有但前端未暴露）**
- ⬜ F-24 `POST /api/admin/voice/capture/start` 零引用（`admin_api.py:366`）→ 每台在线设备加「让设备开始录制」+ 倒计时（M）
- ⬜ F-25 `POST /api/admin/tokens`（通用令牌）未接入（前端只有 `apiGet("/api/admin/tokens")` 与 `/revoke`）→ 「高级 · 自定义音频接入」入口（S）
- ⬜ F-26 `keep:false`（取消保存录音）未接入（`admin_api.py:442`）→ 接入切换并持久化展示（S）
- ⬜ F-27 回收站不支持批量（后端 `ids` 已支持）→ `SystemView.tsx:416,439` 仍单条，多选 + 批量恢复 / 清除（S）
- ❓ F-28 画像事实只能看 `active`（`ProfileView.tsx:112` vs `admin_api.py:350-351`）→ 加「已取代 / 全部」筛选（S）
- ⬜ F-29 `settings.modules`（图片 / 视频「暂未开放」）从未展示 → 在「数据去哪里」列出支持类型（S）
- ❓ F-30 TTS 无配置入口（`ModelsView.tsx:355-362` 只读）→ 补 `POST /api/admin/tts` 或明确标注由 `locket.toml` 决定（S/M）
- ❓ F-31 未选本地模型时无法保存识别语言（`CaptureView.tsx:1127-1131`）（S）
- ❓ F-32 语义检索阈值 `min_score` 只读无入口（S）
- ❓ F-33 列表分页 3 套模式；时间线全量渲染无虚拟滚动（L）
- ❓ F-34 `live.status` 每次变化都触发 `/api/admin/inputs` 重拉，Overview 与 TopBar 合并口径不同（M）
- ❓ F-35 命令面板搜索命中只跳到日期，不定位具体记忆 → `?focus=<id>`（M）
- ⬜ F-36 Modal / Drawer 无焦点陷阱 / 初始焦点 / 滚动锁 / 焦点还原；Esc 会同时关闭两层 → 全仓无 `createPortal` / focus trap（M）
- ❓ F-37 AgentsView 令牌表与审计日志无搜索 / 分页，「标志」译法不一致（S）
- 🟡 F-38 退出登录不清除其它本地偏好 → AskView 已改 `sessionStorage`；`OnboardingCard.tsx` 本轮已改，能否重新显示未复核（S）

### P2（20 条摘要，❓ 未逐条复核）

i18n 以中文原文作 key、缺词静默回退中文（`i18n/index.tsx:60-66`，无 CI 约束）；中文标点半角 / 全角混用；无 `prefers-reduced-motion`；Toast 错误用 `role="status"`；Journal 导航缺 `aria-current`（全仓仅 `ConsoleApp.tsx` 有）；Badge `cloud` tone 语义冲突；排序无控件且升降序不统一；`useJournalReview` 60 秒轮询触发整表重载；时间线空状态标题不含日期；日历无方向键 / `role="grid"`；项目合并 / 撤销合并无确认；「清空对话」无确认；导出 / 导入无进度与体积预检；时区为自由文本；`SegmentedControl` 缺 `tabpanel` / `aria-controls`；「结束日期」两处语义相反；保存按钮层级不统一；手机录音页状态文案硬编码中文未走 `t()`（该页有语言切换按钮）。

---

## 4. 客户端改进点（`desktop/` · 手机录音页 · `firmware/`）

> 桌面端 `node --check` 与 `npm test` 当前为 **28/28 通过**（首版时为 23）。

### P0（全部已完成）

| # | 改进点 | 状态 | 当前证据 |
|---|---|---|---|
| C-1 | 客户端更新与安装的完整性校验可被镜像整体替换 | ✅ | `updater.cjs:86,107` 校验文件用 `findStrictAsset("SHA256SUMS.txt")` 且只认 `github.com`；`backend.cjs:57` 同样构造 `github.com` 期望地址；`install-recorder.sh:53` 强制镜像 HTTPS。**剩余（中期）**：minisign / TUF |
| C-2 | 录音中退出 / 崩溃 / 自动更新丢弃未落盘音频 | ✅ | `main.cjs:333` 向 renderer 发 `recorder:flush`；`before-quit` 先 `flushRecording()` 再退出；`render-process-gone` 走 `stopRecording()` + `queue.recoverPartial()` + reload |
| C-3 | 待上传队列：单条永久失败阻塞整条队列；重新配对后旧录音变孤儿 | ✅ | `queue.cjs:21,36` 新增 `failed/` 死信目录；`:138-147` 400/409/413 入死信并继续，401/403 立即停传并给错误码；`renderer.js:151-154` 显示「待上传 N 段 / 上传失败 N 段（原件已保留）」+「打开失败录音目录」 |
| C-4 | 手机录音页断线期间直接丢帧 | ✅ | 新增 `record/recordingQueue.ts`（IndexedDB，约 5 分钟上限）；`RecordApp.tsx:226,285,290` 提供「补传本机缓存」与说明文案 |
| C-5 | 手机录音页设备名称可伪造来源名 | ✅ | `RecordApp.tsx:212-218` 设备名只读（占位「连接后显示设备名称」）；服务端 `ingest.py:804` 只认 `principal.name` |

### P1

**平台与安装**
- ⬜ C-6 Linux 客户端可下载 / 可更新但无法配对（X13）→ 后端放开 + 控制台入口 + Linux 安装脚本（M）
- ⬜ C-7 桌面端硬编码 `127.0.0.1:8765`（`main.cjs:27`）→ 支持端口输入 / 读取 `locket.toml`、探测常见端口（M）
- 🟡 C-8 安装的本机后端不开机自启；无诊断入口 → 诊断入口已加：桌面端「打开日志目录」（2026-12-09）。**剩余**：开机自启不做（要系统授权,增加安装步骤,对低门槛无帮助）

**录音体验**
- ✅ C-9 服务端暂停 / 关闭网络录音时桌面端仍继续录音并堆缓存 → 已统一：`main.cjs:75-76` 暴露 `paused` / `uploadBlocked`，`renderer.js:827` `stopWhenBlocked()` 停录；手机端 `usePhoneRecorder.ts:167,179` 同样停麦
- ⬜ C-10 桌面端没有暂停 / 继续、录音时长与音量指示（电平与计时只服务声纹：`index.html:79-81`、`renderer.js:465-468`）→ 补主录音的暂停 / 计时 / 电平条（M）
- ✅ A 桌面端每 10 秒一段、服务端单段上限 15 秒 → 服务端上限 60 秒;桌面端在线 30 秒一段、离线 60 秒一段,上传超时 90→180 秒（2026-12-09,用户拍板;记忆出现延迟从约 10 秒变约 30 秒已接受）
- 🟡 C-11 离线缓存上限约 1 小时且无预警 → ✅ 已完成（2026-12-09）：`queue.cjs` 按字节计上限并回报 `pendingBytes` / `maxBytes`,`main.cjs` 加 `set-offline-minutes`（15 / 60 / 180 分钟,默认 60）,界面 80% 提示、满了主动停录且正在录的那一段仍落盘
- 🟡 C-12 录音时间戳用墙钟 + 字节数推算 → ✅ 已完成（2026-12-09）：新增 `desktop/src/clip-time.js` 单调时钟（时钟被改或休眠唤醒后重新对齐）;上传带 `Device-Now-Ms`,服务端校正超过 1 分钟的设备时钟偏差
- ⬜ C-13 声纹录入结果字段被丢弃（`duration_s` / `has_vector`）→ 显示字段与「模型未就绪」提示（S）
- ✅ C-14 声纹朗读文本四处硬编码 → 朗读文本收敛到 `recording_api.VOICE_SAMPLE_TEXT` + `GET /api/recordings/voice-sample`；桌面端 `voice-sample.cjs`；协议文档 `docs/API_CONTRACT.md` §2（S）
- ⬜ C-15 声纹 25 秒自动停止无提示且与后端 120 秒上限不一致（`renderer.js:49 VOICE_MAX_S = 25`）（S）

**错误提示与安全**
- ✅ C-16 麦克风错误一律「请检查权限」；后端响应慢被误报为「后端版本不支持」（`renderer.js:253,431`；`backend.cjs:71-90`）→ 按 `error.name` 分支：权限被拒 / 没有设备 / 被占用 / 被中断 / 其它带原文，中英文都有；`probe` 遇超时按「没连上」处理，不再把刚启动的后端当版本不支持杀掉（2026-12-09）。没做「打开系统麦克风设置」按钮（要新增 IPC 与平台分支）（S/M）
- 🟡 C-17 桌面端把 owner 级控制台令牌写进浏览器 URL 与剪贴板 → `connection.cjs:144-151` 仍把 `console_token` 拼进 URL；`main.cjs:466-468` 复制到剪贴板无自动清空；`store.py:2687` 仍签发 `["owner"]`。**剩余**：签发最小权限 console 令牌、剪贴板 60 秒清空（M）
- ⬜ C-18 令牌落盘未校验安全存储后端（无 `getSelectedStorageBackend()` 检查）→ 不安全则拒绝保存 `console_token`（S）
- 🟡 C-19 局域网 HTTP 明文传输令牌与音频 → `connection.cjs:30-32,100-102` 已校验协议与网段；一次性警告与确认未复核（S）
- ✅ C-20 服务端中文错误在英文界面不翻译 → `errors.py` 的 `RECORDING_MESSAGES_EN`/`recording_message`；桌面端 `withLanguage` 给请求带 `Accept-Language`；网页 `lib/lang.ts`（M）

**可见性与更新**
- ⏸ C-21 配对状态与设备身份在桌面端不可见，也没有「解除配对」→ 已有「重新授权」（`renderer.js:89`）；**暂时不做**（2026-12-09 用户决定）
- ⬜ C-22 客户端更新只能手动检查、只有文字进度、不可取消、失败无指引（`renderer.js:117-118` 文本进度，无 `<progress>`、无取消）（M）
- 🟡 C-23 关闭窗口即退出应用 → `main.cjs:626-631` 录音中关闭改为最小化（不再丢录音）；**剩余** 默认关闭到托盘、托盘 tooltip 反映状态（`main.cjs:130,140` 仍是固定文案）（S/M）
- ❓ C-24 未利用的后端能力（`/api/admin/desktop/config` 兜底、`force=false` 更新检查、自身输入源状态）（S/M）
- ⬜ C-25 `desktop/README.md:9-10` 仍描述已删除的「导入接入配置」流程；`i18n.js` 死词条；`queue.cjs:76` 旧文案（S）

**固件**
- ⬜ C-26 ESP32-C3 测试固件：配置只在 RAM（`main.c` 无 `nvs_get` / `nvs_set`，README 明写「设备重启后需重新配置」）、样本上限 5 秒（`main.c:34 MAX_SECONDS 5`）、上传结果只打日志（`main.c:225`）、屏幕只有线条无文字（`main.c:55-59`）→ NVS 持久化或自助配网、上限提到 15–30 秒并本地校验、解析状态码与 `error` 并在 OLED 显示（M）
- ⬜ C-27 S3 固件只有二进制，无源码与构建说明（目录仅 `locket-recorder.bin` / `README.md` / `SHA256SUMS` / `recover_clock.py`）→ 以 patch / 组件形式入库 + `idf.py` 构建步骤 + 刷机脚本（L）
- ⬜ C-28 `docs/HARDWARE.md:3-29` 与实际固件矛盾（仍写 3.5 寸屏、未确认引脚）→ 拆分为「已支持板型」与「待确认板型」（S）
- ⬜ C-29 两款固件长按手势 / 时长 / 反馈不一致（S3 长按 `+` 1.5 秒、上限 120 秒、有离线排队；C3 按住 BOOT 4–5 秒、上限 5 秒、无排队）→ 统一并加三端对照表（M）

### P2（9 条摘要，❓ 未逐条复核）

死 i18n 词条（桌面 14 条 + Web 6 条）并加「无未使用词条」测试；启动失败对话框与托盘初始语言固定中文；队列 `.tmp` 与空分区不清理；无麦克风设备选择与录音前测试；健康检查固定间隔无退避、无「上次同步时间」；Linux 托盘失败被静默吞掉且无安装脚本；三端状态徽章语义不统一（X4 剩余）。

---

## 5. 网页端交互与美观升级（控制台 + 记忆仓库）

> 2026-12-09 重写，替换原「Phase 1–4」美化计划（原计划移入 §9 附录留档）。
> 范围：网页控制台（`web-ui/src/console/*`）与记忆仓库（`web-ui/src/journal/*`）。不动桌面端、固件、手机录音页；不改路由与接口形状，纯前端。
> 目标：**交互逻辑流畅、界面流畅、降低复杂度、交互自然、整体美观**。
> 顺序：先改交互逻辑（第 1 批），再减结构（第 2 批），最后调视觉（第 3 批）。合计约 6 天。
> 不做：无障碍（焦点陷阱、aria、reduced-motion、标签绑定）；Tailwind 令牌桥接与 800+ 处任意值批量替换；组件库 / 图表库 / 动画库。

### 5.1 现状体检（2026-12-09）

**不够流畅**

| 现象 | 证据 |
|---|---|
| 每点一下按钮要等 5 个请求：动作走统一封装（POST → 提示 → 拉 3 个状态接口），视图自己再拉 2 个；按钮全程禁用，状态徽标最后才变 | `consoleHelpers.tsx` 的 `useConsoleAction`；全站 48 处 `act(` 调用 |
| 切页签等于卸载重装：数据重拉、滚动位置丢失、填了一半的表单没了 | 控制台 5 个视图 / 10 个页签（`ConsoleApp.tsx` 的 switch；`ModelsView` / `DevicesView` / `SystemView` 按 `tab` 条件渲染） |
| 首次加载整块显示「加载中…」，内容闪一下才出现 | 控制台 21 处 `animate-spin`，0 处骨架屏 |
| 录音期间概览页反复刷新 | 服务端每 2 秒比对快照、有变化就推（`admin_api.py:608-626`）；`OverviewView.tsx:60-65` 依赖整个 `live.status`，收到推送就重拉 `/api/admin/inputs` |
| 切换视图后滚动位置保留，落在页面中间 | `router.ts` 只换 hash，不滚动 |

**不够简洁**

| 现象 | 证据 |
|---|---|
| 概览页关键数字埋在底部三张卡里，首屏看不到有没有问题 | `OverviewView.tsx:412-483`（服务 / 数据 / 最近） |
| 网络接入设置有两套 | `DesktopSetup.tsx`（698 行）与 `DevicesView.tsx` 重复约 200 行 |
| 外部 Agent 集成页四大块挤在一页 | `AgentsView.tsx` 2470 行：创建、权限、提示词、已有接入、进度表 |
| 折叠块样式各不相同；控制台没有空状态 | 45 处 `<details>`；控制台 0 处 `EmptyState` |
| 开关型设置用复选框 | 控制台 31 个 `type="checkbox"` |
| 记忆卡正文不限行数与宽度，5 个操作按钮常驻 | `MemoryCard.tsx:214-218,326-361`；记忆仓库 `max-w-[` 0 处 |
| 记忆抽屉的保存按钮在滚动区最底部 | `MemoryInspectorDrawer.tsx:706`；`Drawer` 有 `footer` 但未使用 |
| 搜索页 4 个筛选框常驻占满首屏 | `SearchView.tsx:260-360` |

**不够自然**

| 现象 | 证据 |
|---|---|
| 导航是一堆按钮：激活项整块实心蓝，窄屏折成多行 | `ConsoleApp.tsx:47-65`、`JournalApp.tsx:171-198` |
| 弹窗、抽屉、提示条硬切 | `styles/index.css` 0 个 `@keyframes` |
| 表单没有「未保存」状态，没改也点保存 | `ModelsView.tsx:142-165,342` |

**不够美观**

| 现象 | 证据 |
|---|---|
| 深色模式强调色对比不足（约 3.7:1） | Console Dark `--accent: #2563EB`；`--accent-fg: #60A5FA` 定义了但 tsx 使用 0 处；控制台 25 处 `text-[var(--accent)]` |
| 表格没有行悬停、表头无底色、数字列未统一右对齐 | `.table-wrap` 样式（`styles/index.css:409-434`） |
| 字号档位混乱 | `text-[11px]` 控制台 14 处、记忆仓库 27 处 |
| 卡片无悬停态，页头与页签层次弱 | 控制台 tsx 0 处 `shadow-*`（阴影只在 `.lk-card` 的 `--shadow-sm`） |
| 浏览器标签页没有图标 | `public/` 只有 `pcm-worklet.js`；`index.html` 无 favicon / theme-color |

### 5.2 第 1 批 · 流畅（约 1.5–2 天）

> 进度：已完成（2026-12-09）。验证：`npm run typecheck`、`npm run build`、`uv run pytest tests/test_web.py` 通过；未在浏览器里实跑（本地服务未启动，避免动到真实录音配置）。

1. **视图保活**：首次进入才挂载，之后用 `hidden` 隐藏不卸载；每个视图记住自己最后一次的路由快照，隐藏时不跟着别的视图的路由变化。切页签零等待，滚动位置和草稿保留。
2. **骨架屏**：新增 `.lk-skeleton` 与 `Skeleton` / `SkeletonCard` / `SkeletonRows`；替换列表、卡片、表格的整块「加载中…」。
3. **动作即时反馈**：暂停 / 恢复收音、开启麦克风、切换服务商、语义检索开关先改界面再发请求，失败回滚；推送已连接时动作不再主动全量刷新。
4. **推送降载**：概览页只盯输入源相关字段，录音时表格不再反复刷新。
5. **切换视图 / 页签 / 日期时回到顶部**。
6. **提示降噪**：开关类动作不弹提示（徽标已经变了），只在出错或结果不明显时提示。
7. **表单未保存状态**：有改动才亮主按钮，旁边显示「有未保存的修改」。

验收：连续点开关无等待感；切页签不闪、不重拉、不丢草稿；录音时概览表格不反复刷新；`npm run typecheck` + `npm run build` 通过；`uv run pytest tests/test_web.py` 通过。

### 5.3 第 2 批 · 简洁（约 3 天）

1. **概览页重排**：顶部 4 个数字（转写分段 / 记忆 / 待整理 / 失败），失败和待整理非零时变色并可跳转；底部三张卡合成一张「服务与数据」。
2. **列表式导航**：激活项浅底加左侧色条，窄屏横向滚动一行；控制台和记忆仓库共用一个 `NavList`。
3. **拨动开关**：开关型设置统一换成 `Switch`，表格多选和权限矩阵保留复选框。
4. **网络接入去重**：两套合并为一处，桌面端引导只保留跳转。
5. **外部 Agent 集成页拆分**：页面只留「已有接入」，「添加接入」进抽屉，「Agent 进度」独立页签。
6. **折叠块与空状态统一**：折叠块统一成一种「高级设置」外观；控制台空列表统一用 `EmptyState`。
7. **记忆仓库**：记忆卡正文限 6 行可展开、阅读宽度 68 字符；操作栏收敛为「原文 / 编辑」常驻，其余进「更多」菜单；抽屉的保存 / 取消吸底常驻；搜索筛选折叠成一行并显示结果数。

验收：概览首屏能看到 4 个关键数字；控制台只剩一处网络接入设置；Agent 页首屏只有已有接入列表；记忆卡长文默认折叠；`typecheck` / `build` / `test_web.py` 通过。

进度（2026-12-09）：第 2 批已完成，`typecheck` / `build` / `test_web.py`（8 passed）通过；未在浏览器实跑（本地 Locket 服务未启动，避免触碰真实录音配置）。落地情况：

- 概览页顶部 4 个 KPI，底部三张卡合并为「服务与数据」，失败列表加锚点。
- 新增共用 `NavList`（控制台 + 记忆仓库）；新增 `Switch`，替换 9 处开关型设置（麦克风启用、麦克风自动启动、合并重复转写、标注说话人、语义检索、局域网接入、网络录音、登录后自动运行、自动检查更新）。
- 网络接入只在「设备 · 网络接入」一处设置。桌面端引导删掉内联的开局域网、令牌鉴权、公网地址、Tailscale 等表单，地址没准备好时只给一句说明和「去网络接入设置」按钮（698 行 → 370 行）。
- 外部 Agent 集成页首屏只留「已有接入」，「添加接入」进抽屉，空列表用 `EmptyState`。计划里的「Agent 进度」独立页签：控制台目前没有这个区块，Agent 上报的项目进展已在记忆仓库「项目」页按发生时间汇合，本轮没有新建页签，避免为拆分而加功能。
- 21 处折叠块统一为 `lk-details` 外观；控制台 8 处空列表统一用 `EmptyState`。
- 记忆仓库：记忆卡正文限 6 行可展开、阅读宽度 68 字符；操作栏「原文 / 编辑」常驻，「纠正 / 修改历史 / 删除」进「更多」菜单；记忆抽屉的保存 / 取消吸底；检索页筛选折叠成一行并显示结果数。

### 5.4 第 3 批 · 美观（约 1.5 天）

1. **深色模式强调色**：控制台文字强调色改用 `--accent-fg`（Console Light 补齐同名变量）。
2. **字号统一**：11px 归入 12px；正文、标题、辅助文字固定四档。
3. **表格**：行悬停、表头底色与分隔、数字列右对齐、长文本截断加提示。
4. **动效**：弹窗、抽屉、提示条 150 毫秒淡入 / 滑入。
5. **层级**：可点击卡片加悬停态，页头与页签之间加分隔。
6. **标签页图标与主题色**：`favicon.svg`、`theme-color`、页面描述。

验收：深浅色下强调色文字清晰；同一页面内字号不超过四档；弹窗 / 抽屉 / 提示条有统一过渡；`typecheck` / `build` / `test_web.py` 通过。

进度（2026-12-09）：第 3 批已完成，`typecheck` / `build` / `test_web.py`（8 passed）通过；同样未在浏览器实跑。落地情况：

- 强调色文字：三套主题补齐 `--accent-fg`（Journal Light `#2D5A47`、Journal Dark `#5FB38E`、Console Light `#1D4ED8`，Console Dark 原有 `#60A5FA`），控制台与共享组件共 29 处强调色文字改用该变量。
- 字号：`src` 下 45 处 11px 归入 12px（`text-xs`），2 处 15px 归入 14px（`text-sm`）。
- 表格：表头加底色、行悬停加底色与过渡、末行去掉下边框；外部 Agent 审计日志「内容」列截断并保留 `title` 提示。现有 6 张表没有数字列，操作列原本已右对齐，未做改动。
- 动效：弹窗、抽屉、提示条、Toast 统一 150 毫秒淡入 / 上浮 / 侧滑（`lk-anim-fade` / `lk-anim-rise` / `lk-anim-drawer`）。
- 层级：设备、模型、系统三个页头加下分隔；权限预设卡、服务商卡加悬停边框。
- 标签页：新增 `public/favicon.svg`，控制台与手机录音页补 `theme-color`、页面描述和图标引用。

### 5.5 风险

- 保活后隐藏的视图仍会响应状态推送，要保证隐藏时只渲染、不发请求。
- 即时反馈只用于开关类；涉及权限、重启、删除的动作保持现状。
- 网络接入去重动到两处代码，改完要实际走一遍桌面端配网。
- 记忆卡折叠与 `whitespace-pre-wrap` 组合需要回归长文本。

### 5.6 保留不动的部分

颜色纪律（0 硬编码色值、0 调色板类、0 内联 `style`）；四象限主题结构；组件封装（Button / Card / Badge / Banner / EmptyState / SegmentedControl / Modal / Drawer / Toast / ConfirmDialog / CopyBox）；`router.ts` 旧 hash 兼容层；`lib/diff.ts`；`.font-editorial` 衬线标题。

---

## 6. 能力对等性缺口

### 6.1 后端 API / MCP / CLI

| 能力 | HTTP | MCP | CLI | 缺口（本轮更新） |
|---|---|---|---|---|
| 检索 | ✅（limit / offset / has_more） | ✅（limit / offset / has_more） | ❌ | MCP 分页已补（B-9）；CLI 无直接检索 |
| 记忆修改 / 回滚 | ✅ update / correct / revert / history | ✅ update / revert / history | ❌ | MCP `revert_memory` 已补（B-10）；CLI 全缺 |
| 回收站 | ✅ list / restore / purge | ❌ | ❌ | MCP / CLI 均缺 |
| 保存录音 | ✅ keep | ❌（内部 Agent 有） | ✅ | MCP 缺 |
| 备份恢复 | ✅ | ❌ | ✅ | **已补**：`locket backup --restore`（B-13 完成） |
| 档案导入导出 | ✅ | ❌ | ❌ | CLI / MCP 缺；不含项目数据（B-14） |
| 在线更新 | ✅ | ❌ | ❌ | Docker / 无浏览器用户无法更新（B-22） |
| 立即整理 | ✅ | ⚠️ 仅记忆 | ⚠️ 仅画像 | CLI 不能触发摘要整理 |
| 转写失败重试 | ✅ | ❌ | ❌ | **已补**：`POST /transcription/retry` + 控制台（B-18 完成）；CLI / MCP 未暴露 |
| 声纹 | ✅ 全量 | ⚠️ 仅 forget | ⚠️ 无阈值 | MCP 不能录入 / 查看样本 |
| 语义检索开关 / 下载 | ✅ | ❌ | ❌ | MCP / CLI 缺 |
| 局域网 / Tailscale / 公网 | ✅ | ⚠️ 仅 set_network | ❌ | CLI 缺 |

### 6.2 三端输入能力

| 能力 | 桌面客户端 | 手机浏览器 | ESP32 / Xiaozhi | 缺口（本轮更新） |
|---|---|---|---|---|
| 配对方式 | 一次性链接（10 分钟） | 扫码链接（长期有效） | 一次性配网地址 / 6 位码；C3 无自助配网 | 三套机制三种叫法；手机链接无过期 |
| 令牌作用域 | `transcript:write` + 可选 owner | `write` | `write` / `read,write` | **已统一鉴权判断**（X2）；词汇仍三套；桌面 console_token 权限过大（C-17） |
| 来源身份 | `principal.name` | `principal.name` | 设备令牌 | **已堵住伪造**（X3） |
| 令牌持久化 | safeStorage 加密 | 仅 sessionStorage | S3 存设备；C3 仅 RAM | 手机关标签即失效；C3 重启丢失 |
| 暂停 / 继续 | ❌（无主录音暂停） | ✅（本地 + 服务端推送） | S3 BOOT 静音；C3 无 | 桌面缺失（C-10）；**服务端暂停语义已统一**（X4） |
| 离线缓存与补传 | ✅ 落盘队列 + 死信 | ✅ IndexedDB 约 5 分钟 | S3 microSD；C3 无 | **手机已补**（C-4）；C3 仍缺（C-26） |
| 时钟同步 | 每段 `Recorded-At-Ms` + `Device-Now-Ms` 头 | ✅ 补传带原始时间 | `GET /xiaozhi/recording/time/` | 桌面已改单调时钟,服务端按偏差校正（C-12） |
| 声纹录入 | ✅（25 秒上限） | ❌ | S3（120 秒、离线排队）；C3（5 秒） | 手机缺口；时长 25 / 120 / 5 三套 |
| 声纹结果反馈 | 固定文案，忽略 `has_vector` | — | S3 有文案；C3 无 | 桌面未利用字段（C-13） |
| 客户端自更新 | 手动检查 + 增量 / 全量回退 | 随服务端 | 手动刷机 | 桌面无自动检查 / 进度 / 取消；固件无版本与通道 |
| 解除配对 / 吊销 | ❌（仅「重新授权」） | ❌ | ❌ | 桌面无解除配对入口（C-21） |
| 日志 / 自检 | 仅错误文案给路径 | ❌ | 串口日志 | 客户端无诊断入口（C-8） |
| 平台覆盖 | macOS / Windows / Linux 打包与更新 | 任意现代浏览器（需 HTTPS） | S3 / C3 | 配对仍仅 macOS / Windows（X13） |

### 6.3 后端能力 vs 前端暴露

**未接入**：`POST /api/admin/voice/capture/start`、`POST /api/admin/desktop/config`、`POST /api/admin/tokens`（创建）、`GET /api/admin/doctor?probe=1`、`POST /api/admin/keep {keep:false}`、`settings.asr.recommended_for_language`、`settings.asr.language_catalog`、`settings.modules`、`settings.search.min_score`、`403 {owner_only}`。

**部分接入**：`/api/admin/session`（scope 暴露待确认）、`/trash` 批量 `ids`、`/log?limit=`、`/items` 批量、`/profile/facts?status=`。

**本轮新增已接入**：`POST /transcription/retry`（转写失败重试）、`organize_status` 的失败与时间字段、备份恢复入口。

---

## 7. 实施路线图（按当前代码重排）

> 原则不变：**先止损（数据不丢、线程不死、鉴权一致），再统一契约与术语，最后做体验与美化。** 每批结束应能独立发布。

### 第 1 批 · 止损 —— ✅ 已完成（2026-12-09）

- 后端 B-1 ~ B-6、客户端 C-1 ~ C-5、前端 F-1 / F-6 / F-7 全部落地（证据见 §2 ~ §4）。
- **验收结果**：后端 `uv run pytest` 705 通过 / 1 跳过；`web-ui` `tsc --noEmit` 0 错误；`desktop` `node --test` 28/28 通过。
- **遗留**：第 8 条「三端语义与文案」中的术语表与个别措辞（X5、X7）并入第 2 批。

### 第 2 批 · 契约与术语统一 —— ✅ 已完成（2026-12-09）

- 已落地：X1 错误契约 + 错误码（含 B-7）；B-8 服务端 4xx 重试标记；X6 状态接口补字段；X8 i18n（错误码化、MCP `lang`、客户端 `Accept-Language`）；X9 时间 / 时区；X10 分页（含 B-9）；X5 「删除」术语收尾；X7 `docs/GLOSSARY.md` + `docs/API_CONTRACT.md` + 导航单一数据源；X11 剩余（前端改用后端 ASR 推荐、朗读文本收敛到后端）；F-22。
- 配套：F-10 / F-16 / F-17 / F-18 / F-19 / F-20 文案与样式统一；C-14 / C-20 提示对齐。
- **验收结果**：同一错误在三端按 `code` 显示一致且可操作；同一动作三端同名同义（`docs/GLOSSARY.md`）；`docs/API_CONTRACT.md` 落地；MCP 检索可翻页且返回 `has_more`。后端 `uv run pytest` 717 通过 / 1 跳过；`web-ui` `tsc --noEmit` 0 错误、`vite build` 成功；`desktop` `node --test` 30/30 通过。
- **遗留**：F-10 的实时状态断线提示（`useLiveStatus.ts:70,194`）并入第 3 批（已完成，见下）。

### 第 3 批 · 可观测性与可恢复性（4–6 天）

- **已完成（2026-12-09）**：B-25 `/api/admin/ask` 失败语义；F-3 分页 offset 修正；F-11 ~ F-14 竞态 / dirty / busy / 校验；B-16 丢帧计数与提示；B-23 `doctor` 补 backlog / updates / voice_pending；C-8 桌面端「打开日志目录」；B-17 小智重连竞态。
- **已完成（2026-12-09，第二组）**：B-15 写锁退避重试；B-10 MCP `revert_memory`；B-24 状态推送降载；C-16 麦克风错误分支与 `probe` 超时；F-10 实时状态告警只在拿不到状态时出现。回归：后端 `uv run pytest` 727 通过 / 1 跳过；前端 `tsc --noEmit` 0 错误、构建成功；桌面 32/32。
- **已完成（2026-12-09，第三组）**：B-16 回执定时清理（数据库 v18，保留 30 天）；B-27 更新器保留回滚快照并支持一键回退、取消更新、断点续传，备份失败改为中止。回归：后端 `uv run pytest` 全绿；前端 `tsc --noEmit` 0 错误、构建成功。
- **已完成（2026-12-09，第四组）**：A 录音分段加长（服务端上限 60 秒,桌面在线 30 秒 / 离线 60 秒,上传超时 180 秒）；C-11 离线缓存时长可选（15 分钟 / 1 小时 / 3 小时,默认 1 小时,80% 提示,满了停录不丢数据）；C-12 单调时钟时间戳 + 服务端 `Device-Now-Ms` 偏差校正；记忆修改历史不再裁剪到 20 版；转写失败的录音不再随 24 小时保留期自动删除（除用户主动删除外永久保留）。回归：后端 `uv run pytest` 738 通过 / 1 跳过；桌面 36/36。
- 前端：F-9 复核后基本不用做（已划掉）。
- 客户端：C-21 暂时不做。
- **验收**：`locket doctor` 能发现「转写线程已死 / 积压 / 有更新 / 待确认声纹」；控制台可一键恢复备份（已具备）；范围删除不动画像且可恢复（已具备）。

### 第 4 批 · 便利性补齐（5–8 天）

- 后端：B-10 剩余（MCP `keep_audio` / 回收站）；B-14 档案含项目数据；B-19 MCP `lang`；B-20 配置写入安全；B-22 CLI 补齐。
- 前端：F-24 设备端声纹录制；F-25 通用令牌；F-26 `keep:false`；F-27 回收站批量；F-28 ~ F-32 缺口；F-33 分页与长列表；F-35 深链定位；F-36 对话框无障碍；F-37 搜索分页；F-38 引导卡可恢复。
- 客户端：C-6 Linux 配对；C-7 端口探测；C-10 暂停 / 时长 / 电平；C-13 / C-15 声纹；C-17 最小权限 console 令牌；C-18 安全存储校验；C-19 局域网警告；C-22 更新体验；C-23 关闭到托盘；C-25 文档与死词条。
- **验收**：三端能力对等性表中的缺口清零或明确标注为「设计如此」。

### 第 5 批 · 网页端交互与美观升级 —— ✅ 已完成（2026-12-09）

- 2026-12-09 重写为三批，详见 §5：第 1 批「流畅」（1.5–2 天）→ 第 2 批「简洁」（约 3 天）→ 第 3 批「美观」（约 1.5 天），三批均已落地并各自本地提交。
- 范围是网页控制台与记忆仓库；不做无障碍、令牌桥接与任意值批量替换；原 Phase 1–4 计划作废，移入 §9 留档。
- 每批一次本地提交，不推送。

### 第 6 批 · 固件与工程化（按硬件排期）

- C-26 C3 固件持久化与结果反馈；C-27 S3 源码与构建；C-28 文档拆分；C-29 手势统一。
- X12 剩余：固件 manifest 加 `version` 并在控制台展示。
- C-1 中期：引入 minisign / TUF。

---

## 8. 附录：核对覆盖与局限

- **本轮覆盖**：首版全部 P0（后端 6、前端 7、客户端 5）与跨端一致性 X1–X13 逐条核对；P1 中约 60 条逐条核对，其余标 ❓；P2 摘要未逐条复核。
- **本轮新增证据来源**：`git diff --name-only e6e8b80`（确定行号漂移范围）、后端 `uv run pytest`（705 通过 / 1 跳过）、`web-ui` `tsc --noEmit`（0 错误）、`desktop` `node --test`（28/28）。
- **未覆盖**（与首版一致）：真实设备上的固件运行验证、Electron 运行时行为（未启动应用）、真实 ASR / LLM 模型路径（`-m slow`）、性能压测、Docker 部署实测。
- **已知局限**：标 ❓ 的条目沿用首版结论，实施前需按行号再确认一次；工作量（S / M / L）沿用首版估算，未按已完成部分折算。
- **版本关系**：首版原文保留为 `docs/IMPROVEMENT_PLAN.v1.md`（未纳入 git）；本文件为当前有效版本。

---

## 9. 附录：旧版网页端美化计划（2026-12-09 作废）

> 原 §5，2026-12-09 被三批新计划（§5）替换。保留其中的现状评估数字作参考；「Phase 1 令牌桥接」与无障碍相关项不再实施。

### 9.1 现状评估：设计系统成熟度 **6.5 / 10**（本轮复核，数字未变）

| 维度 | 分 | 依据（括号内为本轮复核值） |
|---|---|---|
| 颜色令牌化 | 9/10 | 全仓 0 个硬编码 `#rrggbb`、0 个 Tailwind 调色板类；4 套主题变量齐备（`styles/index.css:16-145`） |
| 深色模式 | 6/10 | 机制完整，但 Console 深色 `--accent` 作文字仅 ≈3.7:1（AA 失败）；`--accent-fg` 在 css 定义 3 处、**tsx 使用 0 处** |
| 间距 / 圆角 / 字号体系 | 4/10 | 无 spacing / radius / font-size 令牌；`text-[11px]` **46 处**；`.lk-card` / `.lk-btn` 用裸 rem |
| 组件基类 | 6/10 | 有 `.lk-card/.lk-btn/.lk-input/.lk-pill/.lk-banner/.table-wrap`，内嵌面板配方在 tsx 内联重复约 45 次 |
| 排版与信息密度 | 5/10 | 正文无阅读宽度约束（`max-w-[68ch]` **0 处**）；长摘要不截断（`line-clamp` 全仓 7 处，记忆卡正文是否折叠待确认）；时间线没有时间轴结构 |
| 动效与反馈 | 3/10 | `animate-spin` **56 处**、0 个骨架屏；Modal / Drawer / Toast 硬切；`prefers-reduced-motion` **0 处** |
| 响应式 | 5/10 | 断点止于 `xl`；手机导航横向滚动无提示；触控目标普遍 < 44px |
| 无障碍视觉 | 5/10 | 全局 focus ring 被 `CommandPalette.tsx:245` 的 `outline-none` 覆盖（**仍存在**）；Modal / Drawer 无焦点陷阱；多数 `label` 无 `htmlFor` |
| 品牌与数据可视化 | 3/10 | `public/` 只有 `pcm-worklet.js`，**无 favicon / theme-color / description**；Overview 零图表；日历密度只用 1px 圆点 |

**三个全局性问题（决定阶段顺序，均未处理）**

1. **令牌没有桥接到 Tailwind v4 的 `@theme`**（`index.css` 中 `@theme` **0 处**），导致 800+ 处 `text-[var(--…)]` 任意值写法。
   ⚠️ **技术陷阱**：`data-mode` 挂在内层 div（`App.tsx:76`），`data-theme` 挂在 `<html>`（`theme.ts:29`）。直接写 `@theme { --color-canvas: var(--bg-canvas) }` 会让 Console 模式覆盖失效，**必须用 `@theme inline`**，或把 `data-mode` 一并写到 `<html>`。
2. **CSS 变量块 4 份、每份 2 套选择器**（`index.css:13-15,47-49,81-82,114-115`），新增一个语义色要改 4 处。
3. **动效层完全缺失**：无 `@keyframes`、无 `--motion-*`、无 reduced-motion 兜底。

### 9.2 分阶段计划（全部未开始）

#### Phase 1 — 设计令牌与基类（不逐页手改，全局收益）· **M（约 1 天）**

- `styles/index.css` 重写：新增 `@theme inline`（颜色别名 `--color-canvas/-elevated/-secondary/-ink/-muted/-hairline/-accent/-accent-fg/-accent-soft/-ok-*/-warn-*/-bad-*/-cloud-*/-local-*`；`--radius-card/-control/-pill`；`--shadow-card/-overlay/-popover`；`--font-editorial/-mono`；`--text-micro`（取代 46 处 `text-[11px]`）、`--text-body`（取代 `text-[15px]`）；`--ease-out`、`--duration-fast/-base/-slow`）。
- 4 套主题块收敛为 `[data-theme][data-mode]` 双属性挂 `<html>`（`theme.ts` 一起写），每块补齐 `--accent-fg`、`--overlay`、`--origin-*`。
- `.lk-*` 全部改用令牌；新增 `.lk-panel`（替换 45 处内联面板配方）、`.lk-surface-interactive`、`.lk-table`（行 hover + sticky th + `th[scope]`）、`.lk-skeleton`、`.lk-ring`、`.lk-num`（`tabular-nums`）。
- 末尾追加 `@media (prefers-reduced-motion: reduce)` 与 `@media (pointer: coarse)`（最小 44px 命中区）两段兜底。
- 一次性 codemod（脚本，不入库）：8 类高频任意值替换、`text-[11px]`→`text-micro`、`break-all`→`break-words [overflow-wrap:anywhere]`、裸 `shadow-xs/xl/2xl`→语义阴影。
- **验收**：`npm run typecheck` + `npm run build` 通过；4 套主题 × 3 入口（journal / console / record）截图与改动前像素级近似；`text-[var(` < 40 处、`text-[11px]` 与 `break-all` 归零；Console 深色 `text-accent-fg` 对 canvas ≥ 4.5:1。
- **风险**：中。`@theme inline` 用错会静默丢 Console 主题 → 先写最小验证页确认 `bg-canvas` 在 Console 深色下是 `#0F1115`；保留 `data-mode` 双写一周。

#### Phase 2 — 核心页面重做（Journal 时间线 + Console Overview）· **L（2–3 天）**

- Timeline / MemoryCard：阅读列 `max-w-[68ch]`；时间轴（竖线 + 节点 + 按小时 sticky 分段）；正文 `line-clamp-6` + 「展开 / 收起」；操作栏桌面 hover 显隐、移动端收进「⋯」；5 类 callout 由「左边框颜色」改为「图标 + `--callout-*` 令牌」；骨架屏替换 spinner；抽屉历史补「修改后」并复用 `lib/diff.ts` 做行级 diff。
- Overview：管线句子 → 4 个 KPI 卡（`tabular-nums` + 失败率语义色）；`dl` 计数（`OverviewView.tsx:422,441,471`）→ 统计卡；新增「近 14 天记忆量」纯 SVG 柱状图 + 「存储占用」条；加载态 → 骨架。
  > 本轮复核：`OverviewView.tsx:204` 已有 4 列状态卡条，但仍是控制卡（麦克风等），不是 KPI 数字块。
- 日历：1px 圆点 → 4 档密度；加载态 "·" → spinner / 骨架；触屏 44px；移动端底部 sheet。
- 空状态统一走 `EmptyState`。
- **验收**：1440×900 下一屏 ≥ 4 条记忆且摘要行宽 ≤ 75 中文字符；长记忆（>600 字）默认折叠；Overview 首屏 ≥ 3 个大数字 + 1 张趋势图；切换日期无布局跳变。
- **风险**：中。`line-clamp` 与 `whitespace-pre-wrap` 组合需回归；趋势图数据若无按日统计接口，先用 `status.counts` 前端累加或加轻量接口。

#### Phase 3 — 动效 / 响应式 / 无障碍 · **L（2–3 天）**

- 动效层：`@keyframes lk-fade-in/-scale-in/-slide-in-right/-sheet-up/-toast-out/-shimmer/-pulse`，全部受 reduced-motion 兜底；Modal / Drawer / Toast / Popover 加 `data-state` 与退场延迟卸载；Toast 悬停暂停计时；按钮 active / disabled / focus-visible 补齐；列表删除过渡。
- 对话框无障碍：新增 `lib/useDialogFocus.ts`（焦点陷阱 + 初始焦点 + `aria-labelledby` + 背景锁滚 + 焦点还原），三处共用；Esc 用栈只关最上层（与 F-36 合并做）。
- 响应式：手机导航统一为横向滚动 + 渐隐遮罩 + 激活项自动居中；顶栏窄屏把「主题 / 语言 / 退出」收进「⋯」；Drawer `< 640px` 变底部 sheet；表格移动端卡片化；`2xl` 容器放宽到 1440px；录音页安全区留白、输入框与按钮 44px、电平改 rAF 节流 + `role="meter"`、「正在录音」脉冲指示。
- 无障碍补齐：去掉 `CommandPalette.tsx:245` 的 `outline-none` 并补 ↑/↓ + `aria-activedescendant`；`SegmentedControl` 补 roving tabindex / `aria-controls`；Journal 导航补 `aria-current`；Toast 关闭按钮 aria-label 改「关闭提示」；全部 `label` 补 `htmlFor`（约 60 处）；Console 深色 59 处 `text-[var(--accent)]` 迁到 `--accent-fg`。
- **验收**：开启「减少动态效果」后无旋转 / 位移；纯键盘可完成 ⌘K → ↑↓ → Enter → Esc 并还原焦点，Modal / Drawer 内 Tab 不逃逸；375×812 下顶栏单行、抽屉为底部 sheet、录音按钮不被 Home Indicator 遮挡、可点元素 ≥ 44px；axe 扫描 0 个 critical / serious。

#### Phase 4 — 品牌与数据可视化 · **M–L（1.5–2.5 天）**

- `public/favicon.svg` + `apple-touch-icon.png` + `og-image.png`；`index.html` / `record.html` 补 meta；顶栏换新 SVG 标 + 一句话副标题；4 张空状态插画；图标尺寸三档（16/14/12）+ 统一 `stroke-width`；修命令面板 3 个入口共用 `Mic` 的问题；重出 `docs/images/*.png`（截图已过期）。
- 自绘音频播放器（播放键 + 可拖动进度 + 时间 + 波形 / 峰值条），替换被压到 `h-8` 的原生 `<audio controls>`；Overview 趋势图交互（tooltip、7/30 天切换）；日历密度图例；Profile / Projects 占比条。
- **验收**：标签页 / 主屏图标正确、分享有卡片；播放器在三大浏览器深浅色下外观一致且可键盘操作；README 截图与当前 UI 一致。

### 9.3 快速见效清单（单条 < 1 小时，合计约 5 小时；本轮逐条复核）

| # | 项目 | 状态 | 现状证据 | 预估 |
|---|---|---|---|---|
| 1 | Console 深色补用 `--accent-fg #60A5FA`（唯一 WCAG AA 硬失败） | ⬜ | css 定义 3 处，tsx 使用 **0 处** | 10 min |
| 2 | 追加 `prefers-reduced-motion` 与 `pointer: coarse` 两段全局兜底 | ⬜ | `index.css` 中 **0 处** | 10 min |
| 3 | 删掉 `CommandPalette.tsx:245` 的 `outline-none` | ⬜ | 仍存在（1 处） | 2 min |
| 4 | Journal 导航补 `aria-current`、Toast 关闭按钮 aria-label | 🟡 | `aria-current` 仅 `ConsoleApp.tsx` 有，Journal 导航未补 | 10 min |
| 5 | `text-[11px]` → `text-xs`（46 处） | ⬜ | 仍 46 处 | 20 min |
| 6 | `break-all` → `break-words [overflow-wrap:anywhere]`（12 处） | ⬜ | 仍 12 处 | 15 min |
| 7 | 记忆卡正文 `line-clamp-6` + 「展开」 | 🟡 | 全仓 `line-clamp` 7 处，记忆卡正文是否已折叠待确认 | 40 min |
| 8 | 记忆流阅读宽度 `max-w-[68ch]` | ⬜ | **0 处** | 15 min |
| 9 | Overview 管线句子 → 4 个 KPI 数字块 | 🟡 | `OverviewView.tsx:204` 已有 4 卡条，但非 KPI 数字；`dl` 计数仍在 | 45 min |
| 10 | 补 favicon + `theme-color` + description | ⬜ | `public/` 仅 `pcm-worklet.js`；`index.html` 无相关 meta | 30 min |

（备选：给 Modal / Drawer / Toast 加 150ms 淡入 — 40 min）

### 9.4 已经做得好、不要动的部分

颜色纪律极高（0 硬编码色值、0 调色板类、0 内联 `style={{}}`）；`data-theme × data-mode` 四象限主题结构正确；组件封装齐全（Button / Card / Badge / Banner / EmptyState / SegmentedControl / Modal / Drawer / Toast / ConfirmDialog / CopyBox）；`router.ts:42-122` 的旧 hash 兼容层完善；`lib/diff.ts` 已存在可直接复用；`.font-editorial` 衬线标题是有效的品牌抓手。

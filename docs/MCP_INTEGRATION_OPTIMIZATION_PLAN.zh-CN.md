# MCP 与外部 Agent 集成 —— 开发优化方案（已评审版）

> 状态：**决策已确认，待开工**
> 日期：2026-12-10（v2，纳入评审决策）
> 范围：`server/`（Python 后端 + MCP）、`web-ui/`（控制台）、`skills/locket/`、`docs/`
> 依据：四路代码审查（后端权限 / 接入流程 / 前端 UI / 提示词与契约）+ 逐条人工复核；接入格式已对照官方文档；关键代码均已定位到行。

---

## 0. 目标与原则

**目标**：把 MCP / 外部 Agent 集成模块从"可用但存在权限绕过与接入失败风险"，提升到"**单一受权限上限约束的入库管线、接入格式正确、规则由大模型主导且可自定义、变更自动同步、管理面有密码与加密兜底**"。

**设计原则**：

1. **大模型优先、硬规则最少**：材料切分、事实识别、去重归一、冲突识别都交给配置的大模型；代码只保留**安全兜底**（脱敏、越权拒绝、不泄漏存在性、写上限校验）。
2. **两道权限关卡**：① Agent 自报时按自身权限先筛；② 整理模型再按"该令牌**上传时的权限快照**"作为写上限二次整理。整理器本身保持简单，不写复杂规则。
3. **单一入库管线**：`report`（结构化 items / 自由文本）一律进入待整理材料 → 整理模型归一化 → 生成 `proposed` 事实；Agent 只"看到什么报什么"，不预读、不自行判重。
4. **安全默认**：最小权限、敏感默认关、无权限即 not_found；安全护栏应"零成本"落地。
5. **变更可传播**：权限/规则变更进入 `policy_version`，经 `_locket_update` 随下一次工具调用推送，用户无需逐个 Agent 通知。
6. **可观测**：整理是否在跑、失败原因、待整理积压、待确认冲突、孤儿令牌均在控制台可见。

---

## 0.1 已确认的关键决策（评审结论）

| # | 决策 | 落地要点 |
|---|---|---|
| D1 | 令牌**可逆/明文本地存储**，不做复杂加密 | 个人自部署、控制台本机、威胁是 Agent 越权而非人偷看；令牌防越权靠 scope 校验而非保密。`tokens` 增加 `secret` 列；仅回环 owner 可"小眼睛"查看；不入日志、不进 JSON 导出 |
| D2-1 | 权限**保留类别细分**，直接在"配置权限页"展示 | 4 角色作预设 + 5 类 × 读写 + `delete:own/any` + `sensitive:*` 细项同屏展示 |
| D2-2 | 删除权限：协作=`delete:own`，管理=`admin+delete:any`，只上报/只读不可删 | 见 §2 |
| D2-3 | **管理令牌允许做 Owner 级操作**，但配补偿控制 | 每 12h 自动备份、控制台**访问密码**（用户自设）、**记忆数据库加密存储**、批量删除（>10 条）需二次密码 |
| D2-4 | 敏感类单列需特殊同意；**明文密码/令牌/密钥永不入库** | 敏感类=健康/财务/证件身份/亲密关系/账号信息；"密码本身"属禁止项而非"敏感" |
| D3-1 | **不做复杂整理器**，由大模型按权限识别整理 | 每轮整理自动读取"该令牌上传时的权限快照"作为写上限 |
| D3-2 | **所有上报（items + text）必须经整理模型复核** | 统一入库管线；items 降级为"强提示" |
| D-其他-1 | 异步是天然的 | `report` 返回"已接收，整理中"；不保证立即可查 |
| D-其他-2 | 未配置模型时 | 材料留 `pending`，控制台显式提示"N 条待整理" |
| D-其他-3 | **逐条（结构化 items）上报**建议单条 statement ≤ 200 字；自由文本/材料不限字数；均要求准确、要素齐全 | 200 字只是**提示词/工具描述给 Agent 的软标准**，**后端不校验、不拒收、不硬截断**；提示词强调"准确、要素齐全（时间/对象/事件/涉及实体）" |
| D-其他-5 | Agent 面向契约可改 | `report` 语义改为"提交观察"；`INSTRUCTIONS`/工具描述/`_locket_update` 同步 |

---

## 1. 调研结论（支撑本方案的现状事实）

| # | 事实 | 证据 |
|---|---|---|
| F1 | `ContextOrganizer` 只处理 `organize_state='pending'` 的材料；`pending` **仅在 `report(text=...)` 时为 True**。结构化 `items` 直接落库、**从不经过大模型**。 | `context/service.py:177`；`context/organizer.py:69-73` |
| F2 | 一批 `items`（可含多种 category/敏感度）被拼进**同一条 `ctx_materials.body`**，多个 fact 指向同一 `material_id`。 | `context/service.py:156-177` |
| F3 | `get_evidence` 只判断"该材料下至少一条可见 fact"就**原样返回整段 body**，不校验其余 fact 类别 → S1 跨类别/跨敏感泄漏。 | `context/service.py:679-695` |
| F4 | 冲突处理 `confirmed→disputed` 不校验 `can_confirm`，低权 `*:write` 可把他人的已确认事实降级。 | `context/service.py:296-323` |
| F5 | 整理器以 `Principal("locket-organizer", {"owner"})` 调 `_store_item`，而 `_store_item` **不校验上报者类别/敏感权限**（授权在 `_parse_item`，整理路径绕过它）→ 存在**权限洗白**风险。 | `context/organizer.py:53,128-133`；`service.py:211-219,275` |
| F6 | 权限扩展后 `initial_sync_completed_at` 不清空 → 新类别不再补拉基线。 | `service.py:239-255`；`work_store.py:577-637`；`admin.py:954-990` |
| F7 | `rotate_connection` 对非 owner 只校验 `created_by`，不校验 scopes 上界。 | `admin.py:1017-1030` |
| F8 | `apply_local` 写盘后失败不回滚；重复 `apply_local` 产生孤儿令牌；`remove_local` 按 client 误吊销远程同 client 令牌。 | `admin.py:1060-1166` |
| F9 | 一键配置格式错误：WorkBuddy 路径应 `~/.codebuddy/mcp.json`；OpenClaw 应 `mcp.servers`+`transport`；DSH 应顶层数组 `- insert:`+`@deepseek-ai/dsh-mcp-client`+`serverName/transport` 且路径随 profile。 | 官方文档见 §10 |
| F10 | 令牌表只存 `hash`；无法二次显示（D1 改为可逆 `secret`）。 | `store.py:286-289` |
| F11 | 整理规则已有"编辑 + 从仓库重置"范式，可复用给材料整理规则。 | `memory_rules.py`；`admin.py:2340-2355`；`admin_api.py:420-422` |
| F12 | 自动备份已存在，但按"每天最多一份"去重（`auto_backup` 用 `YYYYMMDD`），`keep=7`。 | `store.py:661-677`；`app.py:334-352` |
| F13 | 控制台本机回环即 owner、**无密码**；无数据库加密、无批量删除阈值校验。 | `admin_api.py:77-90` |

---

## 2. 权限范式（4 角色 + 类别细分 + 敏感单列）

### 2.1 角色（配置页预设，底层仍可看/调细项）

| 角色 | 底层 scope | 能做什么 |
|---|---|---|
| **只上报** | 各类别 `*:write`（不含 `*:read`） | 只能上报自己观察到的内容，读不到后端已有信息 |
| **只读取** | 各类别 `*:read`（不含 write） | 只能查询 |
| **协作** | `*:read` + `*:write` + `delete:own` | 能报能查，仅删自己创建的记录 |
| **管理** | `admin`（+ `owner` 级能力，见 §2.3） | 进入管理后台、管理所有信息与数据库 |

- **类别细分保留并在权限页展示**：5 类（profile / work / commitments / memory / transcript）× 读/写，逐项勾选；`memory:read` 仍蕴含 `transcript:read`。
- **删除**：只上报/只读取不可删；协作 `delete:own`；管理 `admin + delete:any`。
- 底层 scope 模型不变（`permissions.py:28-35` 的 `ALL_SCOPES`），4 角色只是 UI 预设层。

### 2.2 敏感信息（正交开关）

- `sensitive:write` / `sensitive:read` / `sensitive:edit`，默认全关，接入时**特殊同意**（二次确认 + 权限页单独小节）。
- 敏感类：健康、财务、证件/身份、亲密关系、账号信息。
- **禁止项**（非"敏感"，而是永不入库）：明文密码、令牌、私钥、API Key、源码大段原文——沿用现有脱敏 `sanitize.py` 与提示词"不写密钥/口令"。

### 2.3 管理令牌 = Owner 级（含补偿控制，见 WP10）

- 管理令牌可做 Owner 级操作（导入导出、按范围删除等原 `_owner` 操作）。
- 补偿控制（WP10）：每 12h 自动备份、控制台访问密码、记忆数据库加密存储、批量删除（>10 条）二次密码。
- 约束：**MCP 管理工具不暴露批量/范围删除**（保持控制台 + 密码路径），避免令牌泄漏即无门清库。

---

## 3. 统一入库管线（S1 + 为什么整理模型必须复核）

```
Agent.report(items?, text?)                         （关卡①：按自身 scope 先筛，越权直接拒）
        │
        ▼ 写 ctx_materials（pending）+ 记录 granted_scopes 快照
   整理模型 _organize（关卡②）
        ├─ 读取 material + 该 material 的 granted_scopes 快照（= 上传时权限上限）
        ├─ 抽取/归一化/去重/实体合并/冲突识别（模型主导，代码只校验）
        ├─ 校验：fact.category ∈ 快照的 *:write 且 sensitive 仅当快照含 sensitive:write，否则丢弃
        ├─ 冲突：只提议 conflict_of，绝不自动降级 confirmed
        └─ 每条 fact 附自己引用的 snippet（原话片段）
        ▼
   ctx_facts（proposed）+ ctx_evidence(snippet)
        ▼
读：query_facts / get_evidence（get_evidence 仅返回可见 fact 的 snippet，绝不再回整段混合正文）
```

**关键点**：
- **权限上限来自"上传时快照"**：`ctx_materials` 增 `granted_scopes`（上报时令牌的 effective scopes JSON）。整理器以它为准，**不是**以 organizer 的 owner 身份为准 → 消除 F5 权限洗白，同时保 D3-1"简单"+D3-2"两道关卡"。
- **S1 的正解 = per-fact snippet**：混合正文材料不再泄露，因为 `get_evidence` 只回"可见 fact 的 snippet 列表"。
- **去重/合并由整理器完成**（owner 视角读全库），因此 Agent 无需预读已有事实（解决"重复劳动 + 权限不足"）。
- **异步**：report 返回 material 状态；整理完成后事实才可查。

---

## 4. 工作项（WP）

> 工作量 S≈0.5d、M≈1–2d、L≈2–4d。

### WP1 — 统一入库管线 + S1 隔离 + 整理真正生效（严重）

- `report()`（`context/service.py:140-209`）：items 与 text 一律写成 `organize_state='pending'` 材料（不再"items 直接入库"）；每批记录 **`granted_scopes` 快照**、`token_name`、`client`；200 字仅作为**提示词给 Agent 的软标准**（后端不校验/不拒收/不截断），自由文本不限字数，提示要求准确、要素齐全。
- 移除 `_parse_item` 里"items 直接定 category 并入库"的直接路径；items 作为**强提示**写入材料正文（带 type/entity 线索），交由整理模型复核。
- `ContextOrganizer._organize`（`context/organizer.py:104-165`）：读取 material 的 `granted_scopes`；`_store_item` 前校验 fact.category 在快照写权限内、敏感需快照 `sensitive:write`，否则丢弃（并计入统计）；`_store_item` 增 `granted_scopes` 参数做校验。
- `ctx_evidence.snippet`：整理器把每条 fact 的原文片段写入；`get_evidence`（`:679-695`）只返回可见 fact 的 snippet + 材料元信息，**不回整段 body**。
- 诊断：`/api/admin/context/materials/status` 增 `organizer_ready`、`pending`、`failed`、最近失败原因；控制台"事实与依据"顶部展示"整理模型：运行中/未配置，N 条待整理"。
- Agent 契约：`INSTRUCTIONS`/`report` 工具描述/`_locket_update` 改为"提交观察、由 Locket 统一整理、不保证立即可查"。

**验收**：混合类别/敏感批次上报后，仅持某类读权限的令牌 `query_facts`/`get_evidence` 只能拿到该类（敏感需 `sensitive:read`）；**权限洗白用例**（低权令牌诱导模型抽出越权类别/敏感事实）被拦截；未配模型时材料 pending 且控制台可见。

### WP2 — 材料整理规则可自定义 + 从仓库重置

- 新增 `context_rules.json` + `context_rules.py`（照 `memory_rules.py`）；`ContextOrganizer` 用规则里的提示词基座，用户覆盖追加。
- 后端 `/api/admin/context_rules`（读/存/`/reset` 从仓库拉取，失败保留旧值）；前端复刻 `MemoryRulesEditor`（编辑 + 保存即生效 + 恢复仓库规则）。
- 规则变更 `mcp_notifier.notify_changed(None)` 并进入 `policy_version`。
- **验收**：改规则后整理按新规则；重置成功/失败行为正确；规则变更触发 `_locket_update`。

### WP3 — 冲突交大模型、确认态不可被低权篡改（M1，简化版）

- 整理器 user 消息注入"相关活跃事实（id/statement/state）"，模型可输出 `conflict_of`；`_store_item` 遇已 confirmed 旧事实**只标新事实 `conflict_of`，绝不 transition 旧 confirmed 为 disputed**。
- 删除 `context/service.py:320-322` 的自动降级；confirmed 仅 admin/owner 可改。
- **验收**：低权上报冲突项后旧 confirmed 保持 confirmed；`test_context_core` 覆盖。

### WP4 — 一键接入配置格式修正（严重）

| 客户端 | 修正 |
|---|---|
| **WorkBuddy** | 路径 `~/.codebuddy/mcp.json`（Win `%USERPROFILE%\.codebuddy\mcp.json`），`mcpServers`+`type` |
| **OpenClaw** | `{ "mcp": { "servers": { "locket": { "url", "transport":"streamable-http", "headers" }}}}`；检测/删除同步用 `mcp.servers` |
| **DeepSeek Harness** | `- insert: [{ id, name:'@deepseek-ai/dsh-mcp-client', config:{ serverName, transport:'streamable-http', url, headers }}]` 追加到顶层数组；路径用活动 profile（`~/.dsh/profiles/<active>/cordis.patch.yml`，无则 `~/.dsh/cordis.patch.yml`）；`transport` 仅 stdio/streamable-http |
| **Claude Desktop 远程** | `command: npx, args:["-y","mcp-remote", url, "--header","Authorization: Bearer <token>"]` 或 UI 提示用 Connectors |
| **Codex 本地** | `stdio=True` 写 `command/args/env`（`uv run --directory ... locket mcp` + `env LOCKET_TOKEN`） |

**验收**：`test_connect_formats.py` 断言各客户端容器键/字段/路径；`_inspect_config` 与写入一致；DSH 合并兼容"空文件/已有数组/同名条目"。

### WP5 — 一键接入前置"权限选择 + 提示词确认"

- 「一键接入并安装 Skill」统一走创建弹窗，强制展示**权限细分页 + 同步策略 + 生成提示词预览（默认展开）**，按钮"确认权限并写入"。
- 默认预设改「只读」；`sync_on_turn` 默认关；高风险项（admin/delete:any/sensitive:*）二次确认。
- **验收**：手动一键路径必过权限+提示词；默认只读；未确认不能写入。

### WP6 — 令牌生命周期（删除语义 / 小眼睛可查 / 孤儿 / 回滚 / 越权）

- **吊销→"删除"**（UI+i18n）：删除后设备无法再连接、已上报记录保留、需重新生成令牌。
- **小眼睛长期显示**：`tokens` 加 `secret` 列（明文/可逆，受 WP10 数据库加密保护）；`GET /api/admin/connections/{name}/token`（回环 owner + `X-Locket-Admin`）返回；前端遮罩+显示/隐藏+复制。令牌不入日志、不进 JSON 导出。
- **轮换越界**：`rotate_connection` 对非 owner 增 `_check_grant` 子集校验；拦截桌面录音令牌。
- **部分失败回滚**：`apply_local` 事务化（写配置/装 Skill 失败→用备份还原+吊销新令牌）。
- **孤儿清理**：`apply_local` 幂等（同 client+local 已有 owner 令牌则 rotate）；`cleanup_orphan_tokens()` + `POST /connections/cleanup_orphans` + 定时。
- **误删**：`remove_local` 仅 `removed=True` 且 `via=="local"` 精确吊销，UI 列出待删令牌名。
- **验收**：删除保留记录、需重新生成；小眼睛仅 owner；重复接入无孤儿；轮换不越权；失败无残留。

### WP7 — 同步完整性：权限扩展重跑基线 + 验证连接（M2/M6）

- `update_connection`/`update_token_scopes` 检测新增读写类别；按类别维护完成状态并生成补拉 `pending_actions`。
- `GET/POST /api/admin/connections/verify` 回显 principal/scopes/allowed_tools；结果卡"测试连接"按钮。
- **验收**：新增 `work:read` 后出现补拉；验证能回显真实权限。

### WP8 — 权限/规则变更经 MCP 自动传播

- `compute_policy_version` 纳入 `context_rules` 哈希、`reporting_guidance` 版本、`allowed_tools`。
- 所有影响 Agent 行为的变更（全局指令、连接权限、context_rules、pause 等）触发 `notify_changed`。
- `_locket_update` 增 `reporting_rules_version` + 简短 `reporting_guidance`（中英）。
- **验收**：改规则/权限后在线 Agent 下次工具调用收到含新指引的 `_locket_update`；离线下次接入同样收到。

### WP9 — 其他 UI/契约/文档收尾

- UI：LAN 明文警告、深链令牌提示、公网确认未勾选禁用主按钮、异步竞态 `AbortController`、请求超时、Modal/Drawer 焦点陷阱与 `aria-*`、骨架屏列数、English 安全句、豆包命名、`applied.note` 渲染、`online_clients` 类型。
- 契约：`SKILL.md:18` 改为"直接用 `_locket_update` 内规则，无需再调 get_my_permissions"；`:43` 去掉 `organize="pending"` 参数（改为返回值）；`API_CONTRACT.md:213-215` 补齐 fact 工具"类别读+写、敏感 read+edit"、错误码加 `consent_required`、`Accept-Language` 描述校正；`create_connection` 描述支持全部细粒度 scope；自定义提示词改"自定义+自动生成+全局规则"拼接；`README:44` 注明基线写不含 transcript。

### WP10 — 安全加固（管理令牌 Owner 级的补偿控制，新增）

1. **控制台访问密码**：首次设置（owner 自设，Argon2id/加盐哈希存配置）；登录颁发 HttpOnly 会话；所有 `/api/admin/*` 需会话或 `admin` 令牌；本机回环不再免密直接 owner。CLI `locket access set-password` 用于找回/重置。
2. **记忆数据库加密存储**：SQLCipher（`sqlcipher3-binary` 作为 `sqlite3` 兼容替换；`PRAGMA key` 在连接建立时设置）。密钥 = 随机 32 字节存 `data/.dbkey`（0600，或系统钥匙串）→ **后台服务/开机自启仍可用**（不依赖人工输密码）。迁移：备份 → 新建加密库 → `sqlcipher_export`/逐表复制 → 校验 → 替换（提供 `locket db encrypt`）。**风险**：需确认 SQLCipher 构建含 FTS5 trigram；若不可行退化为"敏感列应用层加密"。
3. **批量删除需密码**：控制台一次删除 >10 条时要求二次输入控制台密码（服务端校验）；**范围/批量删除仅控制台路径**，MCP 管理工具不暴露。
4. **自动备份每 12 小时**：改 `store.auto_backup` 去重桶为 12 小时（现状按天）；`keep` 按份数配置；备份库同样是加密库。

**验收**：未登录无法进后台；本机也必须密码；数据库文件非明文（直接 sqlite 打开失败）；>10 条删除需密码；12h 自动生成加密备份；管理令牌可行 owner 操作但批量删除仍受密码保护。

---

## 5. 数据与 Schema 迁移

- `SCHEMA_VERSION: 20 → 21+`（可拆多版）。
- 新增/变更：
  - `tokens.secret TEXT`（明文/可逆令牌，受全库加密保护）。
  - `ctx_materials.granted_scopes TEXT`（上传时权限快照 JSON）。
  - `ctx_evidence.snippet TEXT`（per-fact 证据片段）。
  - `ctx_facts.conflict_of INTEGER`（如未存在）。
  - 整理规则存储（复用 `memory_rules` 存法：默认 + 自定义覆盖）。
  - 控制台密码哈希存配置（`[access].password_hash`），非 schema。
- **全库加密**：整文件加密，非 schema 变更；迁移含"明文库→加密库"一次性 `locket db encrypt`。
- 迁移沿用 `_migrate_vNN_to_vNN`：先备份到 `backups/` 再迁移；失败可回滚。旧数据不重建，改造只对新材料生效。
- 兼容：旧 `tokens` 无 `secret` → 显示"旧版仅哈希，无法查看，请重新生成"。

---

## 6. 里程碑

| 阶段 | 内容 | 预估 |
|---|---|---|
| **P0 止血（严重）** | WP1(S1+统一管线)、WP4(接入格式) | 3–4d |
| **P1 权限与生命周期** | WP2、WP3、WP6、WP7 | 4–5d |
| **P1.5 安全加固** | WP10（密码/加密库/批量删除密码/12h 备份） | 3–4d（加密库为 L，风险最高） |
| **P2 体验与传播** | WP5、WP8、WP9(UI) | 3–4d |
| **P3 文档与终验** | WP9(文档)、全量测试、评测集回归 | 1–2d |

每批独立跑 `cd server && uv run --offline pytest -q` 与 `cd web-ui && npm run typecheck && npm run build`。

---

## 7. 测试计划

- **单元/属性**：`test_context_core.py`（S1 不可见、权限洗白拦截、每条 Fact 独立 snippet、冲突不降级 confirmed）；`test_context_eval.py`（规则变更后抽取质量）。
- **MCP 契约**：`test_mcp_server.py`、`test_mcp_dynamic_policy.py`（变更推送含 reporting_guidance）、`test_context_mcp.py`。
- **接入格式**：新增 `test_connect_formats.py`（DSH 数组 / OpenClaw mcp.servers / WorkBuddy .codebuddy / Claude 远程 mcp-remote / Codex stdio）。
- **令牌**：`test_connections.py`/`test_update_rotate_revoke.py`（轮换越界、apply 回滚、孤儿清理、删除保留记录、secret 查看仅 owner）。
- **安全加固**：控制台密码登录、未登录拒绝、加密库打开、>10 条删除需密码、12h 备份。
- **同步**：权限扩展触发补拉、验证连接。
- **端到端**：`test_e2e_multi_agent.py`（低权只读自己类别、变更自动同步、上报→整理→可查）。

---

## 8. 风险与取舍

| 项 | 取舍 | 缓解 |
|---|---|---|
| 统一入库（全部经 LLM） | 时延/成本↑、依赖模型 | 异步 + pending 可见；批量/节流；未配模型显式提示 |
| 权限快照上限 | 材料行数↑ | 索引 `organize_state`；保留旧材料无害 |
| 令牌明文 secret | 弱化"仅哈希" | 全库加密保护 + owner-only + 不入日志/导出 |
| 管理令牌 Owner 级 | 泄漏=全控 | 控制台密码 + 加密库 + 12h 备份 + 批量删除仅控制台+密码 |
| 数据库加密 | 依赖 SQLCipher 构建（FTS5） | 先验证；不可行退化为敏感列加密；迁移前强制备份 |
| 规则可自定义 | 规则质量不稳 | 评测集 + 一键恢复仓库规则 |

---

## 9. Definition of Done

1. S1 跨类别/跨敏感泄漏不可复现；**权限洗白用例被拦截**。
2. 所有上报经整理模型复核；未配模型时 pending 可见；**200 字仅提示词软标准（后端不校验/不拒收/不截断），要求准确、要素齐全**。
3. DSH / OpenClaw / WorkBuddy / Claude Desktop(远程) / Codex(本地) 一键接入真实生效。
4. 一键接入手动路径必经权限细分页 + 提示词确认，默认只读。
5. 令牌小眼睛可查（owner-only）、删除语义清晰、记录保留、孤儿清理、轮换不越界、失败可回滚。
6. 权限扩展触发补拉基线；提供验证连接。
7. 控制台需密码访问；记忆库加密；>10 条删除需密码；12h 自动加密备份。
8. 规则/权限变更经 `_locket_update` 自动传播（含 reporting_guidance）。
9. 文档/契约与代码一致；全量 `pytest` + `npm run build` 通过；评测集无回归。

---

## 10. 参考（外部事实来源）

- WorkBuddy / CodeBuddy MCP：`~/.codebuddy/mcp.json`，`mcpServers`+`type` — https://www.codebuddy.cn/docs/ide/User-guide/MCP 、 https://www.workbuddy.ai/docs/cli/mcp
- OpenClaw MCP：`mcp.servers` + `transport: streamable-http` — https://docs.openclaw.ai/zh-CN/cli/mcp
- DeepSeek Harness：`cordis.patch.yml` 顶层数组 `- insert:` + `@deepseek-ai/dsh-mcp-client` + `serverName/transport` — https://github.com/deepseek-ai/deepseek-harness/discussions/2815

## 11. 内部证据（关键代码定位）

- `context/service.py:140-209`（report）、`:211-248`（_parse_item）、`:275-329`（_store_item/冲突）、`:679-695`（get_evidence）、`:22-25`（MAX_* 常量）
- `context/organizer.py:29-42,69-73,104-165`（整理提示词/触发/校验）
- `service.py:239-255,1206-1304`（policy bundle/_locket_update）、`work_store.py:489-637`
- `admin.py:723-1166`（连接/令牌）、`:2340-2355`（规则）、`admin_api.py:77-90`（控制台认证）
- `connect.py:129-341,661-781`、`client_detect.py:328-557,700-749`
- `mcp_server.py:33-57,177-275,361-470`、`permissions.py:28-187`
- `store.py:286-289,591-677`（tokens/backup）、`app.py:334-352`（定时/备份）
- `web-ui/src/console/AgentsView.tsx`、`MemoryRulesEditor.tsx`

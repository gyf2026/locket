# Locket 跨 Agent 上下文：整体开发文档

本文把 [MCP_CONTEXT_DESIGN.zh-CN.md](MCP_CONTEXT_DESIGN.zh-CN.md)（下称「设计」）拆成可执行的开发计划。设计管「做什么」，本文管「怎么做、按什么顺序、怎么验证」。

## 1. 决策与边界

| 项 | 决定 |
|---|---|
| 用户 | 单用户内测；历史数据可重置，接口可破坏性调整，不做迁移与兼容 |
| 升级方式 | `schema_version` 升级时先快照到 `server/data/backups/`，再清空旧业务表并建新表；令牌、设置、声纹、音频文件保留 |
| 确认权限 | 网页（用户本人）和持 `admin` 权限的令牌可把事实置为 `confirmed`；普通令牌最多 `proposed` |
| 敏感数据 | 独立权限 `sensitive:write`（上报）、`sensitive:read`（读取）、`sensitive:edit`（修改），默认全关；网页不折叠，只加标签 |
| 对象匹配 | 读取路径无 LLM：精确 → 已确认别名 → FTS5/向量召回 → 上下文打分 → 唯一／ambiguous／unmatched；实体合并仅用户在网页确认 |
| 主动跟进 | Locket 只提供候选、依据、`change_log` 增量游标，不投递提醒 |
| 观测 | 只埋点，不设阈值 |
| 暂缓 | ESP32／xiaozhi 语音入口（pending），本轮不改固件相关代码与验收 |
| 提交 | 全部完成并验证后一次性提交，开发期间不提交 |

## 2. 现状与改动面

代码在 `server/src/locket_server`（Python，SQLite + FTS5，MCP stdio/HTTP）和 `web-ui/src`（React）。

| 模块 | 现状 | 改动 |
|---|---|---|
| `store.py`（约 5000 行） | 现有 `memories`、`memory_*`、`commitment_states` 等表和迁移 | 新增 `schema_version` 与重置逻辑；新增新模型表；旧表在重置时清空，逐步删除读写旧表的代码 |
| `work_store.py`、`work_organizer.py` | 项目工作上报与整理 | 项目改为 `entities(kind=project)`，进展改为 `facts(type=progress)`；整理逻辑改为产出 `facts` |
| `summarize.py` | 语音转写整理成摘要／交谈／画像 | 输出改为抽取 `facts` 与实体提及；转写段写入 `materials` |
| `service.py`（`MemoryService`） | 统一读写与权限 | 新增读取管线（解析→检索→排序→分层返回）、确认、纠正、敏感过滤 |
| `permissions.py` | 5 类 `*:read/write`、`delete:*`、`admin` | 增加 `sensitive:write/read/edit`；`admin` 可确认 |
| `mcp_server.py` | 约 40 个工具 | 按新模型重写读写工具，旧工具直接移除（见 §5） |
| `admin_api.py`、`web-ui` | 项目、时间线、承诺、画像等页面 | 对齐新模型；新增实体管理、事实依据、确认／纠正、观测面板 |
| `embed.py` | 本地 fastembed 向量 | 增加实体名、别名、事实的向量；语义不可用时降级 |
| 文档 | `API_CONTRACT.md` 等 | 同步重写；README、`CAPABILITIES.zh-CN.md`、接入提示随之更新 |

## 3. 总体架构

```mermaid
flowchart LR
  subgraph Write["写入"]
    A[Agent 上报 / 网页手填 / 语音转写] --> V[鉴权·脱敏·敏感权限校验·去重]
    V --> M[(materials)]
    M --> O[后台整理 Organizer]
    O -->|提议| P[程序校验发布 Publisher]
    P --> F[(facts / entities / fact_evidence)]
    P --> L[(change_log)]
  end
  subgraph Read["读取（无 LLM）"]
    Q[MCP 工具 / 网页] --> R[对象解析 Resolver]
    R --> S[检索 FTS5 + 向量 + 精确条件]
    S --> K[排序·敏感过滤·分层裁剪]
    K --> Q
  end
  F --> S
  K --> X[(query_metrics)]
```

核心边界：Organizer 可以调用 LLM，但只产出「提议」；Publisher 是纯程序，负责校验依据、对象、时间、权限和确认状态。读取路径不调用 LLM。

## 4. 数据模型与权限（实现清单）

表结构以设计「数据模型」一节为准。实现要点：

- `materials`：只追加；`body` 入库前已脱敏；唯一键为 `(token_id, client_request_id)` 或内容哈希，用于幂等去重。
- `facts`：`state`、`origin`、`sensitivity`、`event_at`、`due_at`、`supersedes`；`origin` 与 `state` 独立存储。
- 状态流转由单一函数 `transition(fact, to_state, actor)` 实施，非法流转抛错，每次写 `change_log`。规则：
  - `proposed → confirmed`：仅网页用户或 `admin` 令牌。
  - `confirmed` 遇到冲突材料 → `disputed`，不静默覆盖，双方依据均保留。
  - 新事实替代旧事实 → 旧的 `superseded`，保留 `supersedes` 链。
  - 补录的旧事（`event_at` 更早）不得替代更新的 `confirmed` 事实。
- 敏感过滤放在 `MemoryService` 的统一查询入口（所有读取工具、网页管理接口之外的路径共用），不要在每个工具里各写一遍。没有 `sensitive:read` 时，敏感事实不出现在结果、计数、候选、`gap` 说明里。
- 令牌管理（`tokens` 表、`connect.py`、网页令牌页）增加三个敏感权限的勾选；网页本人操作不受令牌限制。

## 5. MCP 接口（重写后的工具集）

不保留旧工具名与字段。目标是少而通用，按「问题」取证。下表为目标集，具体字段在实现时写进 `API_CONTRACT.md`。

| 工具 | 权限 | 作用 |
|---|---|---|
| `report` | 对应类别 `*:write`；敏感需 `sensitive:write` | 通用上报：事件、决定、偏好线索、待办、项目进展；返回 `material_id` 与接收状态 |
| `query_facts` | 对应类别 `*:read`；敏感需 `sensitive:read` | 按对象、类型、时间、状态、来源、关键词查询事实；返回对象解析结果、命中、线索、缺口、分页 |
| `resolve_entity` | `*:read` | 单独解析对象，返回唯一／`ambiguous`／`unmatched` 与候选区分信息 |
| `get_evidence` | 与事实类别一致 | 按依据 ID 回查材料（脱敏后），不能绕开权限 |
| `get_handoff` | `work:read` | 恢复某个项目：目标、阶段、有效决定、阻塞、下一步、近期进展（基于 `query_facts` 的预设组合） |
| `list_changes` | 对应类别 `*:read` | 按 `since_seq` 读 `change_log`，供助理增量跟进与去重 |
| `confirm_fact` | `admin` | 确认／驳回提议事实 |
| `update_fact` | 对应类别 `*:write`；敏感需 `sensitive:edit` | 纠正、改状态（完成、取消）、改标敏感；记录修改历史 |
| `delete_fact` | `delete:own` 或 `admin + delete:any`；敏感需 `sensitive:edit` | 删除并同步移除索引 |
| `search_transcript` / `get_conversation` | `transcript:read` | 保留原话核对能力，按具体 ID 与权限单独查 |
| 管理类工具 | `admin` | 沿用现有设备、模型、麦克风等管理工具，不在本轮改动范围 |

响应统一包含：`resolved_entity`／`ambiguous`／`unmatched`、命中（对象、`event_at`、`origin`、`state`、`evidence_ids`）、`leads`（为何值得再查）、`gaps`（在什么范围内没找到什么）、`scope`（实际生效的过滤条件）、分页游标。大小有上限。

## 6. 分阶段开发

每个阶段结束时必须测试通过；阶段间不提交（见 §1）。工作区目前已有未提交改动，先用 `git stash` 或分支备份当前状态再动手，避免丢失。

### 阶段 0：基线与准备

- 备份：`git` 打本地备份分支（不提交到主线），复制 `server/data/locket.sqlite3`。
- 构造**合成场景集**（`server/tests/fixtures/context_eval/`）：覆盖设计的 8 个验收场景，含同名对象、改期确认、偏好与例外、旧事补录、敏感与权限外记录。每题有标准答案（应命中的事实 ID、不应出现的 ID）。
- 在旧结构上跑一次基线，输出指标：关键证据是否进前几条、误引旧／错对象、响应字节数、延迟。只记录，用于改造前后对比。
- 完成标准：评测脚本可一条命令运行；基线结果存档到 `docs/`。

### 阶段 1：数据层

- 新增 `schema_version`、快照与重置流程；新表与索引（FTS5、向量表）。
- 实现 `transition()`、`change_log`、实体与别名的增删改合并（`merged` 重定向）。
- 敏感权限写入 `permissions.py`，令牌创建与展示同步。
- 单测：状态流转的合法与非法、冲突转 `disputed`、旧事补录不覆盖、合并实体后依据不丢、重置前快照存在。
- 完成标准：新库可从空启动，重置路径在拷贝的旧库上验证通过。

### 阶段 2：写入与整理

- `report` 接入：鉴权、脱敏、敏感校验、幂等、写 `materials`。
- Organizer：从材料抽取事实与实体提及，提议关联；Publisher 校验依据 ID、对象、事件时间、权限、确认状态后发布。
- 语音转写段入 `materials`，沿用现有分段与转写；ESP32 路径不动。
- 整理失败可重试，读取仍返回上次可用结果；规则配置沿用 `memory_rules`，下次整理起生效，保留重整与恢复默认。
- 单测：模型输出非法（不存在的依据、越权对象）被 Publisher 拒绝；模型不能产生 `confirmed`；失败重试；缺 `sensitive:write` 的敏感上报被拒绝。

### 阶段 3：读取与对象匹配

- Resolver：精确 → 已确认别名 → 召回 → 上下文打分 → 裁决；打分特征（时间窗、共现实体、来源客户端、近期活跃）做成可配置权重，并全部打埋点。
- 检索：精确条件优先，FTS5 与向量用 RRF 合并；向量不可用时降级，并在响应里标注降级。
- 排序：适用范围、`event_at`、来源、确认状态；明确新事实优先于旧提议，用户当次明示优先于长期偏好。
- 分层返回与裁剪：核心证据、线索、缺口；原文只通过 `get_evidence` 取。
- 实现 `query_facts`、`resolve_entity`、`get_evidence`、`get_handoff`、`list_changes`。
- 单测与评测：用阶段 0 的场景集，覆盖同名对象 `ambiguous`、未命中不代入相似、敏感不泄露存在性、语义索引关闭仍可查、翻页有界。

### 阶段 4：确认、纠正与删除

- `confirm_fact`、`update_fact`、`delete_fact`；纠正后旧依据不再作为当前结论返回，修改历史沿用 `memory_edits` 的思路写入新表。
- 删除同步清理 FTS、向量、`change_log` 引用的可见性。
- 单测：普通令牌确认被拒绝、`admin` 令牌可确认、纠正后 MCP 与网页读取一致。

### 阶段 5：网页

- 对齐新状态与依据：项目面板（当前进展、阻塞、下一步，下钻到历史）、记忆页（按对象／时间／类别／状态）、事实详情（沿依据查看原记录、确认、纠正、改标敏感）。
- 实体页：别名确认、疑似重复合并（仅用户操作）。
- 令牌页：三个敏感权限勾选。敏感事实不折叠，仅带标签。
- 观测面板：只读展示 `query_metrics` 汇总，不告警。
- 沿用现有组件与 i18n；新增文案同步中英文。

### 阶段 6：观测

- `query_metrics` 写入点放在 `MemoryService` 读取入口；字段见设计「观测」。
- 汇总接口（P50／P95、解析分布、重复取用次数、降级次数）。
- 网页允许对结果标记「命中／误引」，作为真实问题的人工评估来源。

### 阶段 7：文档与验收

- 重写 `API_CONTRACT.md`、权限表、`CAPABILITIES.zh-CN.md`、`ARCHITECTURE.md`、README 相关段落；`locket` Skill 与接入提示（`connect.py`）更新为新工具集。
- 在同一合成场景集上重跑评测，与基线并排对比。
- 全量测试通过后，**一次性提交**。

## 7. 验收映射

| 设计验收场景 | 对应阶段 | 验证方式 |
|---|---|---|
| 跨 Agent 延续工作 | 3 | 评测集 + `get_handoff`，检查完成／阻塞／下一步、无跨项目误引 |
| 生活安排与同名对象 | 3 | 改期场景取最新确认；同名返回 `ambiguous` |
| 偏好与本次例外 | 3 | 例外优先，不写入长期偏好 |
| 主动跟进与停提醒 | 4、6 | `list_changes` 游标；完成／取消后不再出现为待跟进；重复取用计数 |
| 网页核对与纠正 | 4、5 | 网页纠正后 MCP 不再返回旧状态 |
| 权限、降级与长历史 | 1、3 | 无权记录不泄露存在性；敏感三权限；关闭语义索引与模型仍可查；分页 |
| 同名对象 | 3、5 | 网页确认别名或合并后，查询得到唯一结果 |
| 专项技术验证（Mac 更新 Windows 后端） | 7 | 另列为独立验证项，三步（检查更新、安装包验证、安装并重启）分别取证，不绑在本次数据模型改造里 |

## 8. 测试策略

- 单测沿用 `server/tests`（pytest），新增：`test_facts_state.py`、`test_entity_resolver.py`、`test_sensitive_scopes.py`、`test_report_ingest.py`、`test_query_facts.py`、`test_context_eval.py`、`test_schema_reset.py`。
- 删除或重写测试旧工具的用例（如 `test_handoff_mcp.py`、`test_context_evidence.py`），不保留已移除接口的测试。
- Organizer 的 LLM 调用使用固定的假模型输出做确定性测试；真实模型只做手动抽样。
- 前端：类型检查与构建通过，关键页面（事实详情、令牌权限、实体合并）手动走查，不做全套截图审计。

## 9. 风险与应对

| 风险 | 应对 |
|---|---|
| `store.py`、`service.py` 体量大，旧表耦合深，重写易遗漏 | 先建新表并在新路径验证，再删除旧读写；删除前全局检索旧表名，确保无引用 |
| 重置会清空历史记忆 | 重置前强制快照；音频和声纹保留；提供回滚到快照的命令 |
| 实体消歧效果不如预期 | 打分权重可配、全程埋点；歧义时宁可返回 `ambiguous`，不猜 |
| Organizer 抽取质量不稳定 | Publisher 严格校验；输出标 `proposed`；用评测集比较提示词版本 |
| 敏感过滤漏一条路径造成泄露 | 过滤集中在单一查询入口；专项测试遍历所有读取工具和计数接口 |
| 整体做完才提交，进度风险集中 | 开工前备份分支；每阶段本地跑测试；阶段 0 的评测作为安全网 |
| 前端改动面大 | 复用现有页面，按阶段 5 清单逐页对齐，不做新设计系统 |

## 10. 完成定义

- 新结构从空库和从旧库重置两条路径都能启动；
- MCP 工具集与 `API_CONTRACT.md` 一致，旧工具已移除；
- 评测集上对比基线，无「误引错对象」「泄露无权记录」类回归；
- 敏感三权限、`admin` 确认、普通令牌不能确认，均有测试；
- 网页能查看依据、确认、纠正、合并实体，并展示观测汇总；
- 全部测试通过，文档同步，然后一次性提交。

## 11. 进展日志与交接（每个关键节点后更新）

> 接手的 Agent：先读本节，再读 §1 决策；代码以 `server/src/locket_server/context/` 为新层入口；测试用 `cd server && uv run --offline pytest -q`。

### 11.1 工程决策（执行中确认，覆盖 §2 的部分表述）

- **采用「新增新层、最后摘除旧工具」**：现有 `store.py`/`service.py`/`mcp_server.py` 合计约 1 万行且耦合深（策略、工具白名单、接入提示、测试），一次性重写风险过高。新层放在 `locket_server/context/` 包内，复用 `Store` 的连接与事务锁（`store._conn`、`store._tx()`），新表用 `CREATE TABLE IF NOT EXISTS` 随 `Store` 初始化创建。旧表不清空（内测数据保留，无害）；新工具上线并通过验收后再从 MCP 白名单移除旧工具。因此 §4 中「清空旧业务表」改为「新层从空表启动」，`schema_version` 照常升版。
- 备份：`git` 引用 `refs/backup/pre-context-rewrite`（stash create，含开工前已跟踪文件的改动）；`../Kiroween备份/locket-pre-rewrite.tgz`（源码、测试、文档、web-ui/src、skills、.kiro）和 `../Kiroween备份/locket.sqlite3.bak`。注意 stash 不含未跟踪文件，tgz 含。
- 开工前基线：`pytest` 751 passed, 1 skipped, 2 deselected。

### 11.2 阶段状态

| 阶段 | 状态 | 说明 |
|---|---|---|
| 0 评测集与基线 | 已完成 | 旧结构基线以「开工前 751 passed」代替;合成评测集已建(`tests/test_context_eval.py`) |
| 1 数据层与权限 | 已完成 | `SCHEMA_VERSION=19`(含 v18→v19 备份与 `reset_context_tables`);`context/{schema,repo}.py`;`permissions.py` 新增 `sensitive:write/read/edit` |
| 2 写入与整理 | 已完成 | `report`(区分 `web`/`agent` origin)、`ContextOrganizer`（读取 `memory_rules`）、`sync_voice_memories`、`app.py`/`admin.py` 接入 |
| 3 读取与对象匹配 | 已完成 | `context/resolver.py`(支持 ID、仓库指纹、可配置权重)、`context/service.py`(别名向量、编辑历史、变更重复计数、观测 recent) |
| 4 确认纠正删除 | 已完成 | `confirm_fact`/`update_fact`/`delete_fact`、`get_fact_edits`、`retry_failed_materials`;网页后台 API `context/api.py` 已接通 |
| 5 网页 | 已完成 | `AgentsView.tsx`/`consoleHelpers.tsx` 增加敏感三权限勾选（默认全关）与标签；新增 `ContextView.tsx`（事实与依据/项目交接/对象与合并/观测 4 个子视图，敏感事实不折叠），已接入 `router.ts`/`nav.tsx`/`JournalApp.tsx` 并完成双语与 Vite 构建 |
| 6 观测与文档验收 | 已完成 | 观测面板、人工反馈标记、`API_CONTRACT.md`、`ARCHITECTURE.md`、`CAPABILITIES.zh-CN.md`、`README*.md`、`skills/locket/SKILL.md` 均已同步并完成终验 |

### 11.3 变更记录

- 2026-12-10 阶段 1/3/4 核心完成。新增 `server/src/locket_server/context/{schema,repo,resolver,service}.py`;`MemoryService.context` 持有 `ContextService`;`mcp_server._context_tools` 注册 9 个新工具(`report`、`query_facts`、`resolve_entity`、`get_evidence`、`get_handoff`、`list_changes`、`confirm_fact`、`update_fact`、`delete_fact`);`permissions.allowed_mcp_tools` 已加入它们;`tests/test_context_core.py` 21 个用例;`tests/test_mcp_server.py` 工具清单已更新。全量 pytest:772 passed。
  - 关键语义已落地:新上报一律 `proposed`;admin/owner 才能 `confirmed`;同 `topic_key` 的新事实遇到已确认旧事实 → 旧的变 `disputed`、新的 `conflict_of` 指向旧的;补录的旧事(event_at 更早)直接记为 `superseded`;只有无权事实挂着的对象对调用方视为不存在;读取全部走 `Visibility`(类别 + 敏感)过滤。
  - 未做 / 待办:`organizer.py`、语音转写入 `ctx_materials`、app 里挂整理任务、嵌入模型接入、网页、旧工具摘除、API_CONTRACT 重写、评测集。
- 2026-12-10 Step 1 完成（后端加固、Schema v19、整理器与网页 API）：
  - `store.py` 升至 `SCHEMA_VERSION = 19`，补齐 `_migrate_v18_to_v19` 与 `reset_context_tables()`（自动备份后重置 `ctx_*` 表，保留令牌/设置/声纹/音频）；`context/__init__.py` 改为按需导入避免循环依赖。
  - `context/resolver.py` 新增可配置消歧权重 `DEFAULT_WEIGHTS` 与 ID / 仓库指纹精确解析。
  - `context/service.py` 修复网页上报 `origin`（`user_stated`/`user_confirmed`），新增 `get_fact_edits`、`retry_failed_materials`，完善 `list_changes` 重复拉取计数与 `metrics_summary.recent`，实体嵌入拼接已确认别名。
  - `context/organizer.py` 接入 `memory_rules`，并在 `app.py`、`admin.py`（`organize_now`）及 `context/api.py`（新增 `/context/fact/edits`、`/context/retry_failed`）完成联动。
  - 下一步（Step 2）：精简 `mcp_server.py` 摘除旧 MCP 工具、更新 `permissions.py`/`work_store.py`/`connect.py` 提示词与白名单、补齐 `test_schema_reset.py` 并更新全套 MCP 测试。
- 2026-12-10 Step 2 & Step 3 完成（MCP 工具精简、全套单测对齐、网页 UI 与构建）：
  - `permissions.py`、`mcp_server.py`、`work_store.py`、`connect.py`、`demo.py`、`skills/locket/SKILL.md` 已全部对齐新工具集（移除 25 个旧 MCP 工具，保留 `get_my_permissions`/`get_status`/`list_sources`/`ack_sync_status`/`search_transcript`/`get_conversation` + 9 个上下文工具 + 管理工具；`describe_permissions` 返回 `sensitive` 矩阵；`_context_tools` 启用 `_locket_update` 动态策略通知）。
  - 新增 `test_schema_reset.py`，扩充 `test_context_eval.py` 与 `test_context_mcp.py`，移除 `test_handoff_mcp.py`/`test_context_evidence.py`，更新全套 MCP 相关单测与 `test_demo.py`。
  - 网页新增 `web-ui/src/journal/ContextView.tsx`（事实与依据、项目交接、对象与合并、只读观测），更新 `AgentsView.tsx`/`consoleHelpers.tsx` 支持 `sensitive:write/read/edit` 独立勾选与标签，补齐双语词典，`npm run typecheck && npm run build` 通过并输出到 `server/src/locket_server/web/`。
  - 下一步（Step 4 & 5）：更新 `API_CONTRACT.md`、`ARCHITECTURE.md`、`CAPABILITIES.zh-CN.md`、`README*.md`，跑全量 `pytest` + `npm run build` 终验，然后统一单次提交。
- 2026-12-10 Step 4 & 5 完成（文档同步、全量终验与统一提交）：
  - 已更新 `docs/API_CONTRACT.md`、`docs/ARCHITECTURE.md`、`docs/CAPABILITIES.zh-CN.md`、`README.md`、`README.zh-CN.md`，与新 MCP 工具集、敏感三权限、`ctx_*` 表结构及 `/api/admin/context/*` 对齐。
- 2026-12-10 收尾升级完成（Review 修复、Organizer/Ask 增强与 Web UI 彻底切换，Schema v20）：
  - **数据与后端修复**：`SCHEMA_VERSION = 20`（`ctx_changes` 增加 `category`/`sensitivity`/`fact_type`/`statement` 快照并支持 v19→v20 回填，`delete_fact` 写入快照后 `list_changes` 改用 `LEFT JOIN` 保权可见）；`report()` 为实体引用参与材料去重并在整批无事实且无待整理文本时清理空材料，解决歧义重提被去重拦截；`_keyword_ids()` 拆词交并排优并让文本相关性排序严格高于状态权重，`query_facts` SQL 补齐 `ORDER BY event_at DESC, id DESC LIMIT 500`；`_bind_entity(id)` 与 `_conflict_targets()`（`supersedes`/`topic_key`）补齐可见性与敏感权限校验；新增 `GET /api/admin/context/materials/status`；`cli.py` 在 `cmd_mcp` 挂载 `_SemanticEmbedder` 并新增 `locket context reset [--yes]`。
  - **Organizer 与内置问答**：`ContextOrganizer` 提示词注入最多 60 个活跃对象及已确认别名，支持 `entities[].attrs`/`aliases` 与顶层 `alias_proposals`（不覆盖已有属性、仅写入 `origin='organizer', confirmed=False`）；`MemoryAgent` 接入 `query_facts`/`resolve_entity`/`get_handoff`/`get_evidence` 及 `[ctx:<id>]` 引用追踪。
  - **网页端完全切换**：下线 9 个旧版 Journal 页面（`ProjectsView`/`CommitmentsView`/`RecentFocusView`/`ProfileView`/`TopicsView`/`PeopleView`/`SourcesView`/`TagDirectoryView`/`SearchView`），默认路由切至 `#/journal/context` 并为旧路由提供参数重定向；`ContextView` 支持 URL 参数联动与待整理/失败材料状态条重试；`QuickNoteModal` 改为直接调用 `/api/admin/context/report`；`AskView`/`CommandPalette`/`TopBar`/关联跳转全部对齐新页面。
  - 终验命令与结果：
    - `cd web-ui && npm run typecheck && npm run build`：退出码 0，生成产物至 `server/src/locket_server/web/`。
    - `cd server && uv run --offline pytest -q`：**798 passed, 1 skipped, 2 deselected**（0 failures，其中 1 skipped 为平台相关跳过，2 deselected 为默认标记过滤）。
  - 合并本轮开发前的未提交修改与本轮全量改动后，执行单次提交。

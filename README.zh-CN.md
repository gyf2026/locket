# Locket

[![test](https://github.com/gyf2026/locket/actions/workflows/test.yml/badge.svg)](https://github.com/gyf2026/locket/actions/workflows/test.yml)
[![release](https://github.com/gyf2026/locket/actions/workflows/release.yml/badge.svg)](https://github.com/gyf2026/locket/actions/workflows/release.yml)

**给所有 AI Agent 共用的本地记忆与跨客户端工作上下文中心。**

Locket 既能听取你的日常语音（电脑麦克风、手机浏览器、ESP32 / 小智硬件或音频文件）并在**你自己的电脑上**完成本地转写与整理，也能汇聚你在多个 AI 编程助手（Kiro、Claude Code、Codex、Cursor、Antigravity 等）里的项目进展、决策与长期画像。所有能力通过标准 **MCP（stdio / Streamable HTTP）** 按细粒度权限提供，换一个助手也不用从头交代背景。

[English](README.md) · [场景与功能](docs/CAPABILITIES.zh-CN.md) · [架构](docs/ARCHITECTURE.md) · [MCP 上下文开发设计](docs/MCP_CONTEXT_DESIGN.zh-CN.md) · [隐私说明](docs/PRIVACY.zh-CN.md) · [接口契约](docs/API_CONTRACT.md) · [术语表](docs/GLOSSARY.md) · [Kiro 使用说明](docs/KIRO.md) · [更新日志](CHANGELOG.md)

> **Kiroween 2026 评审入口。** 请结合已提交的演示视频查看[参赛快照 `kiroween-submission`](https://github.com/gyf2026/locket/tree/kiroween-submission)。`main` 分支持续维护并发布[正式版本](https://github.com/gyf2026/locket/releases)。如需运行当年参赛版本，请检出 `kiroween-submission` 标签并按该版本说明安装。

| 首次配置 | 一天的记忆 |
|---|---|
| ![管理后台:选择服务商](docs/images/console-overview.png) | ![记忆:摘要、待办、主题和人物](docs/images/console-memories.png) |

## 可以用 Locket 做什么

- **采集现实对话**。用电脑麦克风、桌面录音客户端、手机浏览器或小智设备录音，也可导入已有音频。桌面和手机在断网后可缓存并补传。
- **把语音变成可查的记忆**。查看转写和原始录音，按日期、主题、人物或来源找回内容。配置大模型后可自动整理摘要、决定和待办，也可以直接提问。
- **让多个 Agent 接续项目**。通过 MCP 共享目标、进展、决定、阻塞和下一步，也可共享经授权的偏好和记忆。仅使用 Agent 协同时无需开启录音。
- **在自己的设备上维护数据**。支持原生服务和 Docker、SQLite 快照、JSON 档案迁移和回收站。客户端、配置前提与平台边界见[完整场景和功能清单](docs/CAPABILITIES.zh-CN.md)。

## 当前特性与支持总览

| 维度 | 支持情况说明 |
|---|---|
| **运行平台与部署** | **macOS**（Apple Silicon / Intel 原生）、**Windows 11**（原生后台任务，无终端弹窗）、**Linux**（systemd 用户服务）、**Docker**（三平台通用容器部署） |
| **正式发版与在线更新** | GitHub Releases（`v1.0.0` 起）。原生部署支持控制台顶栏与「系统」页**一键检查并更新**（SHA-256 校验、自动备份与失败回滚，保留 `data/`、`locket.toml`、`.env`、`.venv/` 与本地模型，支持配置镜像前缀）；Docker 部署在界面提示对应 `docker compose` 升级命令 |
| **音频输入源** | 电脑麦克风（`sources.mic.auto_start` 默认关闭，按需开启）、手机浏览器（HTTPS 二维码扫码录音）、小智官方固件设备与 ESP32-S3 方盒固件、自定义 PCM WebSocket（`/ws/audio`）、离线音频文件导入；支持多端并发收音、**分输入源单独暂停**与**重叠语音自动去重合并**（`heard_by`） |
| **语音识别与声纹** | 本地 ASR 按需在「语音识别」页下载：**SenseVoiceSmall-int8**（中/粤/英/日/韩自动识别）或 **Faster Whisper** 多语种模型，也支持用户明确确认后的云端 ASR；本地 **CAM++** 声纹识别支持通用样本与设备专用样本 |
| **LLM 与语义检索** | 智谱 GLM、DeepSeek、OpenAI、OpenRouter（API Key 或一键 OAuth 登录）、完全离线的 **Ollama** 本地模型；关键词 FTS5 + 本地多语种向量（`paraphrase-multilingual-MiniLM-L12-v2`）RRF 跨语种混合检索 |
| **MCP 客户端适配** | 内置一键接入向导：**Kiro、Claude Code、Cursor、VS Code、Codex、Antigravity、WorkBuddy、豆包工作台、小豆（Xiaodou）、Muse、OpenClaw、DeepSeek Harness、Hermes、Windsurf、Trae、Gemini CLI、Cherry Studio**，以及**通用 Streamable HTTP / stdio** 标准配置说明 |
| **跨客户端同步与治理** | 5 类信息读写细粒度权限 + `delete:own` / `admin` + `delete:any`；项目指纹归一、严禁未来时间的事件时间重放；服务端入库前密钥/源码片段自动脱敏；控制台下发**全局规则 / 单 Agent 提示词 / 同步策略**并通过 `_locket_update` 自动发现；**首次全量、后续增量**双阶段同步协议 |

## 核心特色

- **耳朵和大脑合一**：既捕获现实生活中的口述与对话（摘要、交谈决定、待办承诺、主题、人物），也汇集各个 AI 客户端的项目进度与技术偏好，统一存放在本机 SQLite 数据库中。
- **录音与核心数据不出本机**：语音转写、声纹向量与语义索引默认全部在本地运行；录音原件默认保留 24 小时，可在「隐私与通用」调整。任何云端 ASR 或云端大模型均需用户明确同意后才启用。
- **一套 MCP，全客户端热同步**：每个 Agent 使用独立令牌与最小权限。你在管理后台修改**全局 Agent 指令**、**单个 Agent 自定义提示词**或**同步策略**后，接入的客户端会在新会话或下次调用 MCP 工具时通过 `_locket_update`、`policy_version` 和 `pending_actions` 自动感知并更新，无需逐个重新复制提示词。
- **首次全量、后续增量同步**：首次使用 Locket MCP 的 Agent（`sync_policy.sync_mode == "initial_full"`）会根据自己实际被授予的**读取范围**（`profile`、`work`、`commitments`、`memory`、`transcript`）先完成一次基线全量同步；**写入侧补录只覆盖 `work`、`profile`、`commitments`、`memory`，不含 `transcript`**。随后调用 `ack_sync_status(mode='initial_full', initial_sync_completed=True)` 确认，自动切换为按 `sync_policy`（`recommended_since` 游标、每轮同步或定时汇总）运行增量同步。
- **跨客户端接着上次做**：`get_handoff` 按仓库规范化指纹解析项目，上下文层按事件时间 `event_at` 与 `due_at` 排序，旧事补录不会覆盖最新已确认决定；读取路径不调用大模型，确定性实体解析在歧义时返回候选而不盲猜。
- **材料 → 事实 → 依据与核对**：Agent 通过 `report` 上报结构化提示或自由文本，经 Locket 整理模型复核后才成为可查询的 `proposed` 事实（不保证立即可查）；`admin` 令牌或网页用户本人通过 `confirm_fact` 确认；在网页「上下文与事实」可沿依据回看原文片段、纠正状态、确认合并同名对象并查看只读观测指标。
- **不需要硬件，也欢迎硬件**：仅电脑麦克风即可使用；手机扫码即可当无线拾音端；支持小智官方固件与刷好录音固件的 ESP32-S3 方盒，可在控制台查看连接方式、分段上传状态并下发离线缓存上限。

## 功能详解

- **管理后台** `http://localhost:8765/`：中英文双语界面，覆盖概览、时间线、上下文与事实（事实与依据、项目交接、对象与合并、观测）、项目与待办、输入源与设备管理、声纹录入、Agent 与令牌、隐私与通用、系统（更新检查、导入导出迁移）。
- **细粒度 MCP 权限模型**：
  - 信息分类独立控制 `read` / `write`：`profile`（用户画像与偏好）、`work`（跨客户端项目与工作进展）、`commitments`（待办、承诺与决定核销）、`memory`（日常摘要、交谈与观察）、`transcript`（原始语音转写与录音）。
  - 敏感数据独立权限：`sensitive:write`（上报）、`sensitive:read`（读取）、`sensitive:edit`（修改），默认全关；网页由用户本人查看，敏感事实不折叠仅加标签。
  - 删除权限两级分离：`delete:own`（仅删当前令牌创建的记录）与 `admin` + `delete:any`（确认后删除任意来源）。
  - 服务端会在写入入库前自动拦截并脱敏常见 Token、API Key、带凭证 URL、私钥与长代码块。
- **MCP 工具、资源与提示词清单**：
  - **上下文与政策发现**：`get_my_permissions`、`get_status`、`list_sources`、`ack_sync_status`；MCP Resources `locket://instructions/{lang}`、`locket://policy/{lang}`；MCP Prompt `locket_rules`。
  - **跨 Agent 上下文、取证与治理**：`report`、`query_facts`、`resolve_entity`、`get_evidence`、`get_handoff`、`list_changes`、`confirm_fact`（需 `admin`）、`update_fact`、`delete_fact`、`search_transcript`、`get_conversation`。
  - **管理能力（需 `admin`）**：`get_settings`、`pause_listening`、`set_mic`、`list_audio_devices`、`set_network`、`set_asr`、`use_llm`、`list_llm_models`、`list_devices`、`approve_device`、`remove_device`、`forget_voiceprint`、`organize_now`、`get_connection_options`、`create_connection`、`list_connections`、`rotate_connection`、`revoke_connection`、`get_admin_log`。
- **档案跨平台导入与导出**：在「系统 → 导入与导出」可按模块或日期导出 UTF-8 JSON 档案，在 macOS、Windows 与 Linux 之间无损迁移记忆、声纹样本和系统配置（密钥、令牌与原始录音需单独保管）。

图片和视频采集仍在规划中，管理后台对应入口保留「暂未开放」标记。

## 快速开始（不需要硬件）

### 一行命令安装

macOS 或 Linux，在终端里运行：

```bash
curl -LsSf https://raw.githubusercontent.com/gyf2026/locket/main/install.sh | sh
```

Windows，在 PowerShell 里运行：

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/gyf2026/locket/main/install.ps1 | iex"
```

脚本会按需安装 [uv](https://docs.astral.sh/uv/)（自带 Python 3.12），将 Locket 下载到 `~/Locket`（无需事先安装 git），安装依赖，询问是否安装登录后后台自启服务，然后启动并打开管理后台。国内网络可选国内模型镜像。再次运行脚本即可升级，数据、配置和密钥全部保留；如需自定义安装目录，可设置 `LOCKET_HOME`。

后台服务管理命令：`uv run locket service install`、`start`、`stop`、`status`、`uninstall`（也可在「隐私与通用」中直接开关）。

### 手动安装（git）

需要安装 [git](https://git-scm.com/downloads) 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。

#### macOS

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh     # 安装 uv（装完新开终端）
git clone https://github.com/gyf2026/locket.git
cd locket/server
uv sync
uv run locket demo      # 样例对话 -> 本地转写 -> 整理 -> MCP 读取演示
uv run locket serve     # 启动服务并打开管理后台
```

首次开启电脑麦克风时，请允许你的终端程序使用麦克风权限。

#### Windows（PowerShell）

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
git clone https://github.com/gyf2026/locket.git
cd locket\server
uv sync
uv run locket demo
uv run locket serve
```

如 Windows 防火墙询问 Python，勾选「专用网络」即可；录不到声音时检查「设置 → 隐私和安全性 → 麦克风」。

#### Linux

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
git clone https://github.com/gyf2026/locket.git
cd locket/server
uv sync --extra mic     # --extra mic 包含电脑麦克风支持；需安装 libportaudio2
uv run locket demo
uv run locket serve
```

不加 `--extra mic` 时除电脑麦克风外其余能力（手机、ESP32、音频文件、多 Agent 工作记忆）均正常可用。

### 接下来

- **启动安全默认**：`sources.mic.auto_start` 与本地 ASR 自动下载默认关闭，启动后不会擅自开麦或占用大量带宽。需要本地转写时，前往控制台「语音识别」页按需选择 **SenseVoiceSmall-int8** 或 **Whisper** 模型下载（国内网络可直接切换 `hf-mirror.com` 镜像或设置 `HF_ENDPOINT=https://hf-mirror.com`）。
- **打开管理后台**：`locket serve` 会打开 **http://localhost:8765/**（支持 `--no-browser`）。在概览页可选择记忆整理大模型（GLM、DeepSeek、OpenAI、OpenRouter 一键登录或本地 Ollama）并确认数据出站范围。
- **声纹录入**：在「声纹」页录制通用样本，或从特定设备录音添加设备专用样本。随时可在页面顶部暂停全部或单个输入源。

## 长期画像、近期关注与整理规则

- **长期画像**保留稳定的偏好、习惯和约束。Agent 上报收到 `pending`，Locket 整理后才进入正式结果。已确认事实由用户管理。原有画像保留历史。
- **跨 Agent 事实与依据层**：读取路径不调用大模型，Agent 用 `query_facts` / `get_handoff` / `get_evidence` 取证，用 `report` 上报结构化事实或自由文本。
- 在「控制台 → 模型与处理 → 大模型整理规则」编辑摘要、长期画像、近期关注和待办复核的内置规则。保存后下一次整理使用新规则。点击「恢复仓库规则」会从官方仓库的 `main` 拉取最新规则，获取失败时继续使用已保存的规则。

## 版本更新与在线升级

- **更新检测范围**：每 6 小时自动检测 GitHub 官方正式发行版（仅跳过预发布/草稿），只发出公开只读请求，**不上传任何个人、设备或使用数据**。
- **一键更新（原生 Windows / macOS / Linux）**：检测到新版本后，控制台右上角显示 `vX.Y.Z 可更新` 提示；在「系统与数据 → 隐私与通用」可查看更新日志并一键升级。更新器会校验发行包并在替换程序文件前备份数据库，保留用户数据、配置与本地模型。下载中断后可续传，替换文件前可取消，也可用保留的快照回退到最近版本。
- **镜像与关闭开关**：支持在「系统」页（或 `[updates]` 配置段）填写 GitHub 下载镜像前缀，也可关闭自动检查。
- **Docker 实例**：系统页会明确提示使用 `docker compose pull && docker compose up -d` 完成升级。

## 接入 Agent（MCP）

### 一键接入与通用配置

在管理后台 **「Agent 与令牌」** 页选择客户端并点击「创建并接入」，Locket 会自动生成独立令牌、客户端专属配置与对应权限的推荐提示词：

- **深链 / 命令一键安装**：Kiro、Cursor、VS Code 提供一键打开链接与 JSON 配置；Claude Code、Codex、Gemini CLI 提供终端安装命令。
- **桌面与国内常见 Agent 客户端**：提供配置文件路径与导入方式，例如 **WorkBuddy / CodeBuddy** 写入 `~/.codebuddy/mcp.json`（`mcpServers` + `type`）、**OpenClaw** 写入 `mcp.servers`（`transport: streamable-http`）、**DeepSeek Harness** 追加到活动 profile 的 `cordis.patch.yml` 顶层数组（`- insert: [{ id, name: "@deepseek-ai/dsh-mcp-client", config: { serverName, transport: "streamable-http", url, headers } }]`），另含 Antigravity、豆包工作台、小豆（Xiaodou）、Muse、Hermes、Windsurf、Trae、Cherry Studio 等。
- **通用配置**：无论你使用什么 Agent 或自研框架，只要支持 **Streamable HTTP**（`http://127.0.0.1:8765/mcp` 或局域网 / Tailscale / 公网地址，带 `Authorization: Bearer <令牌>`）或 **stdio**（`uv run --directory <server目录> locket mcp`，环境变量 `LOCKET_TOKEN=<令牌>`），均可直接按照向导提供的通用模板接入。

没有浏览器时（如 Docker），可用 CLI：`docker compose exec locket locket connect add codex --via tailscale`，也支持 `connect list`、`rotate`、`revoke`、`options`；带 `admin` 的 Agent 可通过 MCP 创建和管理受限的子接入。

### 首次全量同步与后续增量协议

1. **首次连接自检与全量基线同步**：Agent 首次接入并访问 Locket MCP 时，若检测到 `sync_policy.sync_mode == "initial_full"`、`pending_actions` 包含 `initial_full_sync` 或任意工具返回附带 `_locket_update.initial_sync_required == true`，应在授权读取范围内完成一次基线全量同步（拉取授权分类的已有画像/项目/待办/近期记忆，如授权含 `transcript` 也拉取）；写入侧补录只覆盖 `work`、`profile`、`commitments`、`memory` 中的本地非涉密历史进展与偏好，**不含 `transcript`**。
2. **确认并切换增量模式**：首次全量同步完成后，调用 `ack_sync_status(mode="initial_full", initial_sync_completed=True)`，服务端记录 `initial_sync_completed_at`、`initial_sync_scopes` 与基线游标 `last_sync_cursor`，并在控制台展示「增量同步中」。
3. **后续增量与配置热更新**：之后 Agent 按 `sync_policy` 运行增量同步（使用 `recommended_since` 窗口、每轮结束摘要 `turn` 同步、定时 `digest` 补漏或自动画像补充）。你在控制台修改全局规则、单 Agent 提示词或同步时间后，已接入的客户端会在下次调用任意工具时收到 `_locket_update`，自动拉取最新 `instructions` 与 `pending_actions`（如 `configure_schedule`、`update_schedule`、`disable_schedule`）。

### 令牌生命周期、控制台密码、备份与加密

- **删除即吊销**：删除一份接入会吊销其令牌，设备或 Agent 无法再连接，已上报的记录仍然保留，需重新生成令牌才能再接入。控制台可在本机回环的 owner 身份下查看令牌明文以便复制或恢复；令牌不会出现在日志或 JSON 导出里。
- **控制台访问密码**：默认关闭，可在「系统 → 隐私与通用」设置（或运行 `locket access set-password`）。设置后，本机 `localhost` 打开控制台也需密码登录，一次批量删除超过 10 条时会再次要求输入。MCP 管理工具不提供范围或批量删除。
- **自动备份**：每 12 小时自动在 `backups/` 写入一份快照并保留最近几份。快照包含令牌表（含可用令牌），请按机密对待，切勿外传。
- **数据库加密**：运行 `locket db encrypt` 可把 SQLite 数据库迁移为加密的 SQLCipher 文件（密钥存 `data/.dbkey`，权限 0600）。这需要可选依赖 `sqlcipher3-binary`；未安装时 Locket 继续以**明文** SQLite 运行，控制台与诊断会明确提示加密不可用。迁移前请先备份。

### 安装配套 Agent Skill

[`skills/locket/SKILL.md`](skills/locket/SKILL.md) 遵循开放的 [Agent Skills](https://agentskills.io) 规范，定义了首次全量到增量同步协议、工作进展结构化上报、`occurred_at` 时间规则以及只读活动补漏采集规范：

| 客户端 | macOS / Linux | Windows（PowerShell） |
|---|---|---|
| Kiro | `cp -r skills/locket ~/.kiro/skills/` | `Copy-Item -Recurse skills\locket $HOME\.kiro\skills\` |
| Claude Code | `cp -r skills/locket ~/.claude/skills/` | `Copy-Item -Recurse skills\locket $HOME\.claude\skills\` |
| Codex / Antigravity 及其他支持 Agent Skills 的客户端 | `cp -r skills/locket ~/.agents/skills/` | `Copy-Item -Recurse skills\locket $HOME\.agents\skills\` |

## 手机、小智和 ESP32

打开控制台的 **「录音与设备」**：

- **添加手机**：配置 HTTPS 接入后生成扫码录音二维码，在手机浏览器中安全录音并随暂停状态联动关闭麦克风。
- **添加小智**：支持在自定义 OTA 中填入 10 分钟内有效的一次性配网地址，也支持同局域网六位激活码配对；默认仅上传录音，开启语音问答后才授予读取范围。
- **添加 ESP32**：提供[小智方盒 ESP32-S3 16 MB 录音固件及刷机说明](firmware/esp32s3-xingzhi-cube-1.54tft-wifi/)；控制台可实时查看连接方式、上次通信时间、分段上传状态，并可调整设备离线缓存上限（默认最长 360 分钟可调）。
- **自定义音频流**：向 `/ws/audio` 发送 16 kHz、16 位、单声道 PCM（仅需 `write` / `transcript:write` 权限）。

### 公网访问保护

在主机执行 `locket token add console-owner --scope owner` 创建本人令牌，并在「录音与设备 → 网络接入 → 公网访问保护」启用鉴权（或设置 `[access].require_token = true` / `LOCKET_ACCESS_REQUIRE_TOKEN=true`）后再对外开放 Funnel 或反代。开启令牌鉴权后，本机回环请求也必须携带具备相应权限的令牌。

### 常用命令

```bash
uv run locket ask "我答应了 Alice 什么?"          # 自然语言检索；删除前确认
uv run locket ingest 会议.m4a --summarize          # 处理本地音频文件
uv run locket forget --since 2026-11-30T09:00 --until 2026-11-30T10:00
uv run locket backup                               # 在线热备份数据库
uv run locket status                               # 查看运行与模块状态
```

### 恢复数据库快照
从「系统 → 备份与回收站」下载 SQLite 快照。恢复命令会先校验快照，目标目录必须尚不存在。

```sh
uv run locket backup --restore "./backup.sqlite3" --into "./locket-restored"
LOCKET_DATA_DIR="./locket-restored" uv run locket serve --no-browser
```

Windows PowerShell 启动前运行 `$env:LOCKET_DATA_DIR = "./locket-restored"`。旧服务使用同一端口时，先停止旧服务再启动。数据库快照包含转写、记忆和项目数据。原始音频、服务配置和模型文件需单独迁移。

## Docker

安装 [Docker Desktop](https://www.docker.com/products/docker-desktop/)（macOS、Windows）或 Docker Engine（Linux），在仓库根目录运行：

```bash
git clone https://github.com/gyf2026/locket.git && cd locket
cp locket.env.example locket.env      # 可选（Windows: copy locket.env.example locket.env）
docker compose up -d --build
docker compose exec locket locket token add 我 --scope owner
```

打开 `http://localhost:8765/` 并用该 `owner` 令牌登录。数据、模型与配置保存在命名卷 `locket-data` 中（`docker compose down` 保留卷数据）。容器内无物理电脑麦克风，可使用手机、ESP32 或音频文件导入，以及多 Agent MCP 协同记忆。

### Docker 网络与设备配网

- **控制台**：默认发布 `8765` 端口；若映射为其他宿主机端口，浏览器、设备和隧道均使用映射后的端口。
- **局域网配网**：在「录音与设备 → 网络接入 → 局域网接入」填写设备可达的宿主机地址（如 `http://192.168.1.20:8765`），随后即可在「添加小智 / ESP32」生成同局域网一次性配网地址。
- **公网配网**：先启用「公网访问保护」或设置 `LOCKET_ACCESS_REQUIRE_TOKEN=true`，在宿主机配置 Tailscale Funnel（例如 `tailscale funnel --bg --https=8443 http://127.0.0.1:8765`）或 HTTPS 反代并保存公网地址后，手机扫码与远程设备均可使用同一入口。
- **持久化**：控制台保存的地址写入 `/data/locket.toml` 即时生效；也可通过 `locket.env` 中的 `LOCKET_ACCESS_DOCKER_LAN_URL` 与 `LOCKET_ACCESS_PUBLIC_URL` 覆盖。

已实测验证于 macOS（Apple Silicon）、Windows 11 原生与 Windows 11 Docker Desktop。

## 隐私、迁移与纠错

- **隐私边界**：详见 [docs/PRIVACY.zh-CN.md](docs/PRIVACY.zh-CN.md)。音频转写、声纹与检索向量默认全部本机处理；云端服务需逐项确认；服务端入库前自动脱敏敏感凭据；令牌以可逆明文 secret 保存（仅本机 owner 可查看），受全库加密保护；版本更新检查只读且无遥测。
- **加密与备份**：数据库可通过 `locket db encrypt` 迁移为 SQLCipher 加密库（需可选依赖 `sqlcipher3-binary`，否则仍为明文）；每 12 小时的自动快照包含令牌表，请按机密对待、切勿外传。
- **跨平台迁移**：在「系统 → 导入与导出」可按日期导出或分模块迁移记忆、转写、声纹样本和系统配置（UTF-8 JSON，可在 Windows、macOS、Linux 之间互通）。
- **纠错与自动学习**：在「记忆」页点击「纠正」并用一句话指出错误，模型会自动修正记忆并在有依据时记住常用人名、地名与术语，所有修改均有版本历史可一键回退。

## 路线图

- **同步到外部记忆系统**：将 Locket 记忆（含删除变更）同步到 Basic Memory、Graphiti 或 OpenMemory。
- **更多感知入口**：图片与视频采集；Omi 等更多开源可穿戴设备支持。
- **更多云端与协作入口**：完善通过 HTTPS + OAuth 接入托管云端助手的体验。

## 桌面录音客户端

在 **控制台 → 录音与设备** 下载 macOS 或 Windows 客户端。本机模式复用现有后端，也可校验并安装最新正式版。异机模式使用控制台生成的一次性配对链接，可按需额外授权访问管理后台。录音需在客户端手动开始，最小化后可继续。详见 [桌面录音客户端文档](desktop/README.md)。

## 许可证

[Apache License 2.0](LICENSE)

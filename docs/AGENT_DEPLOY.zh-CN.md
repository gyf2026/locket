# 使用 AI Agent 自动部署 Locket

原生后端和 Locket Desktop 均优先使用官方安装脚本。手动下载的安装包可能触发 Windows SmartScreen 或 macOS 签名验证，仅作备用。已有服务先核对，避免重复安装。


[English](AGENT_DEPLOY.md) · [README](../README.zh-CN.md) · [隐私说明](PRIVACY.zh-CN.md) · [接口契约](API_CONTRACT.md)

本说明面向拥有目标主机（或 Docker 宿主机）终端操作权限、且被用户要求部署 **Locket Memory**（仓库名 `locket-memory`）的 AI Agent。

本文提供**推荐的三阶段部署指引**，可根据目标环境和用户的明确要求灵活调整（若用户已提前说明偏好，如仅用 Docker 或跳过客户端，请直接按用户要求执行）：
1. **第一阶段（全自动完成）：** 做前置检测、以非交互方式安装并启动 Locket 后端、执行机器可读验收。本阶段避免反复打断用户确认，也避免启动 GUI 录音客户端安装器。
2. **第二阶段（询问用户）：** 在 macOS / Windows 上询问用户是否通过官方脚本安装可选的 **Locket Desktop** 桌面客户端；Linux、无桌面服务器和 Docker 环境直接跳过。
3. **第三阶段（询问用户）：** 询问用户希望**自行在网页控制台配置**，还是**由 Agent 交互式引导配置**。

> [!IMPORTANT]
> **交互语言：** 无论读取中文还是英文部署指引，全程汇报状态、第二/三阶段询问、云端出站提示与排障说明都建议使用用户当前使用的语言。

---

## Agent 角色分工

| 角色 | 参考入口 | 用途 |
|---|---|---|
| **部署 Agent**（主机 / Docker 终端权限） | 本文档 | 安装、启动、验收后端，按用户选择安装客户端与完成配置 |
| **管理 Agent**（公网 HTTPS API + Skill） | [`../skills/locket-admin/SKILL.md`](../skills/locket-admin/SKILL.md) | 查故障、重试失败材料、调整授权内设置与普通接入（无需 SSH） |
| **普通使用 Agent**（MCP） | [`../skills/locket/SKILL.md`](../skills/locket/SKILL.md) | 接续项目、查询/上报事实、管理待办、核对依据与转写 |

---

## 第一阶段：全自动完成后端部署

一旦用户要求由你部署 Locket，直接自动执行本阶段全部步骤，完成后再进入第二阶段询问。

### 1.1 前置检测

先检测本机是否已有 Locket 服务、安装目录或 `8765` 端口占用：

**macOS / Linux：**

```bash
curl -fsS --max-time 2 http://127.0.0.1:8765/api/status || true
ls -la "${LOCKET_HOME:-$HOME/Locket}" 2>/dev/null || true
if command -v locket >/dev/null 2>&1; then locket service status || true; fi
```

**Windows（PowerShell）：**

```powershell
try { Invoke-RestMethod http://127.0.0.1:8765/api/status -TimeoutSec 2 } catch {}
$target = if ($env:LOCKET_HOME) { $env:LOCKET_HOME } else { Join-Path $HOME "Locket" }
if (Test-Path $target) { Get-ChildItem $target -Force | Select-Object Name }
Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue |
  Select-Object LocalAddress, OwningProcess
```

判断规则：
- **已有 Locket 正常运行：** 汇报当前版本、安装目录和状态；未经用户确认，不要覆盖或重装。
- **通过 git clone 安装**（目录含 `.git`）：在 `server/` 内使用 `git pull` 与 `uv sync --locked --no-dev --inexact` 升级，不要执行 `install.sh` / `install.ps1`。
- **`8765` 端口被未知进程占用：** 汇报 PID 并停止。**严禁按端口强制结束未知进程。**

### 1.2 选择部署方式

- **默认（macOS / Linux / Windows）：** 使用原生后端安装脚本（`install.sh` / `install.ps1`）。第一阶段**不要**运行 `install-recorder.*`。
- **Docker：** 仅当用户明确指定 Docker 或部署在容器环境时使用 Docker Compose。

### 1.3 非交互式安装并启动后端

#### macOS / Linux

> [!IMPORTANT]
> 通过管道传给 `sh` 时，环境变量必须写在 **`sh` 前面**（而不是 `curl` 前面），`install.sh` 才能收到。

```bash
curl -LsSf https://raw.githubusercontent.com/gyf2026/locket-memory/main/install.sh | LOCKET_DEFAULTS=1 LOCKET_NO_START=1 sh
LOCKET_BIN="$HOME/.local/bin/locket"
"$LOCKET_BIN" service install
"$LOCKET_BIN" service start
```

- 非登录 shell 的 `PATH` 可能不含 `~/.local/bin`，请直接调用 `"$HOME/.local/bin/locket"`（或在 `${LOCKET_HOME:-$HOME/Locket}/server` 下执行 `uv run --no-sync locket ...`）。
- 若在无 LaunchAgent / systemd 用户会话的无头环境中 `service install` 或 `service start` 失败，改为后台启动并告知用户：
  ```bash
  nohup "$LOCKET_BIN" serve --no-browser --log-file "${LOCKET_HOME:-$HOME/Locket}/server/data/locket.log" >/dev/null 2>&1 &
  ```
- 中文环境（`zh*`）下 `LOCKET_DEFAULTS=1` 会自动在 `server/.env` 写入 `HF_ENDPOINT=https://hf-mirror.com`（不会下载模型文件）。
- `install.sh` 支持的环境变量：
  - `LOCKET_HOME`：自定义安装目录（默认 `~/Locket`）
  - `LOCKET_REF`：指定分支或标签（默认 `main`）
  - `LOCKET_MIRROR`：HTTPS GitHub 下载镜像前缀（如 `https://ghfast.top`），设为 `none` 可禁用自动镜像回退
  - `LOCKET_SHA256`：校验压缩包 SHA-256
  - `LOCKET_FRESH=1`：归档旧的脚本安装目录并全新安装（仅在用户明确要求时使用）

#### Windows（PowerShell）

```powershell
$env:LOCKET_NO_START = "1"
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/gyf2026/locket-memory/main/install.ps1 | iex"
$LocketBin = Join-Path $HOME ".local\bin\locket.cmd"
& $LocketBin service install
& $LocketBin service start
```

- `install.ps1` 支持的环境变量：
  - `LOCKET_HOME`：自定义安装目录（默认 `%USERPROFILE%\Locket`）
  - `LOCKET_REF`：指定分支或标签（默认 `main`）
  - `LOCKET_MIRROR`：HTTPS GitHub 下载镜像前缀，设为 `none` 可禁用回退
  - `LOCKET_SERVER_PORT`：自定义端口检查（默认 `8765`）
  - `LOCKET_FRESH=1`：归档旧的脚本安装目录并全新安装（仅在用户明确要求时使用）
- 安装脚本会登记 Windows 卸载入口、创建桌面快捷方式，并且首次仅安装核心服务。

#### Docker

```bash
git clone https://github.com/gyf2026/locket-memory.git && cd locket-memory
# 可选：cp locket.env.example locket.env
# 可选扩展组件：export LOCKET_EXTRAS="--extra sensevoice --extra semantic"
docker compose up -d --build
```

- 可选 `LOCKET_EXTRAS`：`--extra sensevoice`、`--extra asr`、`--extra voice`、`--extra semantic`、`--extra images`（容器不支持 `--extra mic`）。
- `docker-compose.yml` 默认绑定 `127.0.0.1:8765:8765`。远程或局域网访问请按需调整端口映射，或前置 Tailscale / HTTPS 反向代理（先开启公网访问保护）。
- 容器仅支持 **Streamable HTTP MCP**（`/mcp`），不支持宿主机 stdio；访问宿主机 Ollama 自动使用 `host.docker.internal:11434`。

### 1.4 机器可读验收

安装启动后自动执行以下检查：

**macOS / Linux：**

```bash
LOCKET_BIN="$HOME/.local/bin/locket"
curl -fsS http://127.0.0.1:8765/api/status
"$LOCKET_BIN" service status
"$LOCKET_BIN" status --json
"$LOCKET_BIN" doctor --json
```

**Windows（PowerShell）：**

```powershell
$LocketBin = Join-Path $HOME ".local\bin\locket.cmd"
Invoke-RestMethod http://127.0.0.1:8765/api/status | ConvertTo-Json -Depth 5
& $LocketBin service status
& $LocketBin status --json
& $LocketBin doctor --json
```

**Docker：**

```bash
docker compose ps
curl -fsS http://127.0.0.1:8765/api/status
docker compose exec locket locket status --json
docker compose exec locket locket doctor --json
```

向用户简明汇报：
- 运行版本与安装目录（或 Docker 容器状态）
- 网页控制台地址（`http://localhost:8765/`）
- `doctor --json` 中的 `warn` / `error`（注：第一阶段刚完成时未配置大模型属于正常现象）

---

## 第二阶段：询问是否安装桌面客户端（脚本安装）

- **在 macOS / Windows 上：** 明确询问用户是否需要安装可选的 **Locket Desktop** 桌面客户端（本地服务安装、语音感知、断网补传和升级管理；若仅用 MCP 跨 Agent 记忆可跳过）。
- **在 Linux、无桌面服务器或 Docker 上：** 说明 Locket Desktop 仅面向 macOS 与 Windows，直接跳过并进入第三阶段。

若用户同意安装，使用官方安装脚本执行（可避免直接双击未签名桌面包被 Gatekeeper / SmartScreen 拦截，且自动校验 SHA-256）：

**macOS：**

```bash
curl -LsSf https://raw.githubusercontent.com/gyf2026/locket-memory/main/install-recorder.sh | sh
```

**Windows（PowerShell）：**

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/gyf2026/locket-memory/main/install-recorder.ps1 | iex"
```

两个脚本均支持以下环境变量：
- `LOCKET_MIRROR`：HTTPS 下载镜像前缀（或 `none`）
- `LOCKET_VERSION`：指定版本标签（默认 `latest`）
- `LOCKET_NO_START=1`：安装后不自动启动客户端
- `LOCKET_FULL_INSTALL=1`：跳过 `app.asar` 增量更新，直接安装完整包

安装完成后提示用户：Locket Desktop 会自动检测本机 `127.0.0.1:8765` 后端；如需连接远程后端，在控制台 **「功能设置 → 终端接入管理 → 添加设备」** 生成一次性授权链接配对。

---

## 第三阶段：询问配置方式（控制台自行配置 / Agent 交互式配置）

第二阶段完成（或跳过）后，明确询问用户选择哪一种方式继续配置：

1. **方式 A：用户自行在网页控制台配置**
   - 提供访问地址 `http://localhost:8765/`。
   - **仅 Docker 部署：** 说明或协助生成登录用的 `owner` 令牌（提醒妥善保存、切勿外传）：
     ```bash
     docker compose exec locket locket token add console-owner --scope owner
     ```
   - 告知三个主要配置入口：
     - **功能设置 → 模型设置 → 快速设置**（按场景补齐可选运行库与推荐模型）
     - **功能设置 → 模型设置 → 记忆整理设置**（配置自动整理、摘要与问答模型）
     - **功能设置 → Agent 接入管理**（为各个 AI 客户端创建最小权限接入）

2. **方式 B：由 Agent 交互式引导配置**

   #### 本机 Admin API 热配置通道

   后端在本机启动后，部署 Agent 可直接调用 `http://127.0.0.1:8765/api/admin/*` 管理绝大多数网页控制台配置（写操作携带 `X-Locket-Admin: 1` 与 `Content-Type: application/json`），无需手改 TOML。该通道复用网页后台的校验、热生效与审计日志：

   - 未设置控制台密码且未开启 `require_token` 时，本机回环请求（`Host: 127.0.0.1:8765` 或 `localhost:8765`）直接以 `OWNER` 身份放行。
   - 若已开启 `require_token = true`（如 Docker / 公网访问保护）或已设置控制台密码，需同时携带 `Authorization: Bearer <owner_token>` 与 `X-Locket-Admin: 1`（创建或使用 `owner` 令牌前请先向用户确认）。

   | 网页控制台模块 | 本机 Admin API / CLI |
   |---|---|
   | 快速设置、场景与推荐模型 | `GET /api/admin/features`、`POST /api/admin/features`、`POST /api/admin/features/prepare`（或 `locket features --install`） |
   | 大模型、备用模型、任务路由与规则 | `POST /api/admin/llm`、`/llm/test`、`/routes`、`/routes/test`、`/summarize_rules`、`/context_rules`、`/memory_rules`、`/update/rules` |
   | 语音转写与语义检索 | `POST /api/admin/asr/local`、`/asr/cloud`、`/asr/mirror`、`/audio_model/download`、`/search_settings`、`/search_settings/download`、`/features/search-model` |
   | 本机客户端检测与一键 MCP 接入 | `GET /api/admin/connections/detect_local`、`POST /api/admin/connections`、`/connections/apply_local`（`install_skill` 默认 `true`）、`/agents/access`、`/agents/global_instructions`、`GET/POST /api/admin/oauth/clients`、`POST /api/admin/oauth/clients/delete`（或 `locket connect add ... --json`、`locket oauth add/list/delete --json`） |
   | 收音、设备配对、ESP32 缓存与播报 | `GET /api/admin/audio/devices`、`POST /api/admin/mic`、`/devices/esp32_cache`、`/devices/setup`、`/desktop/pair`、`/phone`、`/recorders/pair`、`/narrate` |
   | 网络与公网访问 | `GET /api/admin/access`、`POST /api/admin/access/lan`、`/access/tailscale`、`/access/docker_lan_url`、`/access/public_url`、`/access/enable_protection`、`/access/require_token` |
   | 资料目录与系统维护 | `POST /api/admin/inputs`、`/inputs/{id}/scan`、`/inputs/{id}/grant`（或 `locket inputs ...`）；`POST /api/admin/general`、`/autostart`、`/session/set-password`、`/update/check`、`/update/apply`、`/backups/create`、`/archive/export`、`/restart` |

   逐项询问用户并确认后再执行修改：

   **步骤 3.1：可选功能与运行库**
   - 先用 `GET /api/admin/features` 或 `locket features` 查看当前启用项。
   - 默认只装核心服务（已足够支持跨 Agent 记忆、待办和事实查询）。
   - 如用户需要额外能力，可调用 `POST /api/admin/features/prepare`（准备所选场景的运行库与推荐模型），或用 CLI 仅安装运行库：
     ```bash
     locket features --scenes agent meetings --install
     # 可选：--enable mic（Linux 还需 libportaudio2）、voiceprint、devices、images
     #       --semantic-runtime（可选本地语义检索运行库）
     ```
     CLI 安装后重启服务（`locket service stop && locket service start`）。经用户确认后，本地 ASR、声纹和语义模型权重可通过 `/api/admin/audio_model/download`、`/api/admin/search_settings/download` 或网页控制台下载（国内网络可在 `.env` 配置 `HF_ENDPOINT=https://hf-mirror.com`）。

   **步骤 3.2：配置记忆整理与问答大模型（可选）**
   - 说明直接管理待办（`create_todo` / `list_todos` / `update_todo`）和查询已有事实**不需要**大模型；自动整理、摘要和问答才需要配置。
   - 询问用户使用本地 Ollama 还是云端服务商（`glm`、`deepseek`、`openai`、`openrouter`、`custom`）。
   - **启用任何云端服务商前：** 说明待整理的转写与材料将发送到对应端点，并获得用户明确确认（`consent: true`）。
   - **经用户明确确认后，Agent 可以直接代为配置服务商、模型和 API 密钥**：推荐通过 `POST /api/admin/llm/test` + `POST /api/admin/llm` 热生效，或写入权限 `0600` 的 `<server>/.env`（对应 `LOCKET_KEY_GLM`、`LOCKET_KEY_DEEPSEEK`、`LOCKET_KEY_OPENAI`、`LOCKET_KEY_OPENROUTER` 或 `LOCKET_LLM_API_KEY`）与 `locket.toml` 的 `[llm]` 段。若用户不希望在对话中提供密钥，可引导其在 **「控制台 → 功能设置 → 模型设置 → 记忆整理设置」** 填写或在自己的终端运行 `locket llm setup`。切勿在日志/回复摘要中回显密钥或提交到仓库。确认后可用 `POST /api/admin/llm/test` 或 `locket doctor --probe --json` 验证连通性。

   **步骤 3.3：接入 AI 客户端与安装 Skill**
   - 询问用户要接入哪些客户端以及需要的权限级别。
   - 在本机部署时，可直接调用 `GET /api/admin/connections/detect_local` 自动发现已安装客户端，经用户确认后通过 `POST /api/admin/connections/apply_local` 一步写入 MCP 配置并安装配套 Skill。
   - 支持的客户端 ID：`kiro`、`claude-code`、`claude-desktop`、`cursor`、`vscode`、`codex`、`antigravity`、`workbuddy`、`doubao-work`、`xiaodou`、`muse`、`openclaw`、`windsurf`、`trae`、`gemini-cli`、`cherry-studio`、`deepseek-harness`、`hermes`、`other`。
   - 先用 `GET /api/admin/connections/options` 或 `locket connect options` 查看可用地址。
   - **注意默认权限差异：** 网页控制台新建接入默认「仅上报」，而 CLI `locket connect add` 默认 `read,write`，`locket token add` 默认 `read`。请务必显式指定 `--scope`：
     - 无大模型待办交接体验：`--scope commitments:read,commitments:write`
     - 仅上报：`--scope work:write,memory:write`
     - 常规读写：`--scope read,write`
     - 管理预设（需用户明确确认；含敏感读写与跨来源删除，不含 `owner`）：`--manager`
   - 或通过 CLI 生成机器可读配置与提示词：
     ```bash
     locket connect add <client> --scope <scopes> --via local --json
     ```
     （Docker 环境：`docker compose exec locket locket connect add <client> --scope <scopes> --via <via> --json`。）
   - 妥善保管令牌，经用户确认后写入对应客户端配置；若未自动安装 Skill，提示复制：
     - 普通记忆使用：`skills/locket/` → `~/.kiro/skills/`、`~/.claude/skills/` 或 `~/.agents/skills/`
     - 远程管理 Agent（如有）：`skills/locket-admin/` → 同一 skills 目录
   - 接入后让客户端调用 `get_my_permissions`（或无大模型时调用 `create_todo` + `list_todos`）验证。

   **步骤 3.4：远程与公网访问（仅按需开启）**
   - 仅在用户明确要求并确认后开启局域网或公网访问。
   - 开启 `0.0.0.0`、Tailscale Funnel 或 HTTPS 反代前（通过 `POST /api/admin/access/*` 或配置文件），先：
     1. 创建 owner 令牌：`locket token add console-owner --scope owner`
     2. 开启 `[access].require_token = true`（或 `POST /api/admin/access/require_token` / `LOCKET_ACCESS_REQUIRE_TOKEN=true`）
     3. 按需重启服务并确认未授权请求会被拒绝。

---

## 用户确认边界与安全建议

本指引不限制 Agent 协助配置任何受支持的 Locket 选项——敏感、高影响或需用户配合的步骤均**允许由 Agent 完成，只需先获得用户明确确认**（避免静默执行）：

- **用户确认后即可由 Agent 执行：**
  1. **API 密钥与云端出站同意：** 通过 `POST /api/admin/llm`、`POST /api/admin/asr/cloud` 或权限 `0600` 的 `<server>/.env` 写入密钥并开启 `consent: true`（注意不要在日志/回复摘要中回显密钥或提交到仓库）。
  2. **电脑麦克风、大模型下载与任务路由：** 开启 `sources.mic`、下载本地 ASR / 声纹 / 语义模型权重，或修改任务路由与备用模型。
  3. **高权限令牌、控制台密码与外网访问：** 授予 `--manager` 或 `owner` 权限、设置/修改控制台密码，或开启局域网 / Tailscale Funnel / 公网 HTTPS 访问（暴露外网前先建 `owner` 令牌并开启 `require_token = true`）。
  4. **OAuth、配对与物理/系统交互协助：** 协助完成浏览器 OAuth（例如提供 OpenRouter 授权链接并回填回调码）、生成二维码/一次性配对链接（手机、桌面、ESP32），以及引导系统/硬件操作（麦克风权限弹窗、录声纹、扫码），由用户完成实际交互后确认。
- **推荐安全习惯：** 避免按端口强制结束未知进程，未经明确确认不删除已有数据目录，切勿泄露或提交凭据。

## 常见问题排查

- **`8765` 端口被占用：** macOS / Linux 用 `lsof -iTCP:8765 -sTCP:LISTEN`，Windows 用 `Get-NetTCPConnection -LocalPort 8765 -State Listen | Select-Object LocalAddress, OwningProcess` 查看监听进程。前台 Locket 在原终端按 Ctrl+C 停止；客户端托管后端请在客户端内更新。
- **`locket: command not found`：** 改用 `~/.local/bin/locket`（Windows：`%USERPROFILE%\.local\bin\locket.cmd`），或在 `~/Locket/server` 目录运行 `uv run --no-sync locket`。
- **GitHub 下载超时：** 设置 `LOCKET_MIRROR=https://ghfast.top`（或其他可信 HTTPS 镜像前缀）后重跑脚本。
- **无头环境不支持 `service install`：** 使用 `locket serve --no-browser --log-file ...` 配合 systemd 系统服务、tmux 或 Docker 托管。
- **Windows 卸载：** 先备份数据并退出客户端，在「已安装的应用」分别卸载 `Locket Desktop` 或 `Locket Server`（卸载后端保留数据、配置与模型）。

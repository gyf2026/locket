# Locket Memory

> Locket 本地记忆（仓库名 `locket-memory`）——给所有 AI 助手共用的一份本地记忆。

[![test](https://github.com/gyf2026/locket-memory/actions/workflows/test.yml/badge.svg)](https://github.com/gyf2026/locket-memory/actions/workflows/test.yml)
[![release](https://github.com/gyf2026/locket-memory/actions/workflows/release.yml/badge.svg)](https://github.com/gyf2026/locket-memory/actions/workflows/release.yml)

**把项目进展、决定和个人记忆保存在自己的电脑或服务器上，让获授权的 AI 助手接着做。**

## 选择一种安装方式

1. **有能操作本机终端的 AI 助手**，复制下面这段话给它。
2. **自己安装（Windows 11 / macOS）**，先[下载 Locket Desktop](https://github.com/gyf2026/locket-memory/releases/latest)，再点「在本地安装后端」。桌面端提供语音感知、离线补传和升级管理。只用 AI 记忆无需开麦。[选择安装包或脚本](#可选的桌面客户端)
3. **Linux、服务器或 Docker**，查看[远程部署](#远程和云端部署)或[独立安装后端](#后端一键安装脚本)。已有服务可直接[接入助手](#接入-agentmcp)。

```text
请按 https://github.com/gyf2026/locket-memory/blob/main/docs/AGENT_DEPLOY.zh-CN.md
用中文帮我安装 Locket Memory。先检查已有服务，自动部署并验证本机后端，再询问是否安装 Locket Desktop。
引导我选择使用目标并验证第一个结果。授权、录音或发送数据到云端前请先征得我的同意。
```

打开 [本机控制台](http://localhost:8765/) →「开始使用」。想先免费试一次，选「共享待办」，添加助手时选择同名权限预设（允许读写待办、承诺和决定核销）。无需配置模型。

[English](README.md) · [Agent 自动部署](docs/AGENT_DEPLOY.zh-CN.md) · [场景与功能](docs/CAPABILITIES.zh-CN.md) · [架构](docs/ARCHITECTURE.md) · [隐私说明](docs/PRIVACY.zh-CN.md) · [接口契约](docs/API_CONTRACT.md) · [术语表](docs/GLOSSARY.md) · [更新日志](CHANGELOG.md)

### 先试一次跨助手交接

用两个有待办权限的助手就能试，无需给 Locket 配大模型。让助手 A「用 Locket 直接创建待办：周五检查相机电池」，再让助手 B「从 Locket 查一下我的待办」。在「记忆仓库 → 待办」也能核对结果。只接入一个助手时，可以让它自己读回。

| 想做什么 | 从哪里开始 | 后端没接大模型时 |
|---|---|---|
| 直接管理待办 | 授权后使用 `create_todo`、`list_todos`、`update_todo` | 可用，创建后可直接查 |
| 接续已有项目 | 「项目」或 `query_facts`、`get_handoff`、`get_evidence` | 可查已有事实与依据 |
| 把新对话变成项目进展 | Agent 用 `report` 上报，在「整理进度」查看 | 可接收材料，自动提取需要整理模型 |
| 回看录音 | 「录音来源」查看逐句转写 | 转写需独立配置语音识别和说话人处理，生成摘要需摘要模型 |
| 问记忆 | 顶部「问记忆」 | 需问答模型，仍可浏览时间线 |

**部署 Agent** 可参考[三阶段自动部署指引](docs/AGENT_DEPLOY.zh-CN.md)（按用户要求灵活调整）。**管理 Agent** 可按[管理指引](skills/locket-admin/SKILL.md)检查缺少的模型与运行状态。只想使用记忆的助手看[普通接入指引](skills/locket/SKILL.md)。

| 首次配置 | 一天的记忆 |
|---|---|
| ![管理后台:选择服务商](docs/images/console-overview.png) | ![记忆:摘要、待办、主题和人物](docs/images/console-memories.png) |

## 快速开始（不需要硬件）

### 由 AI Agent 自动部署（推荐自动化场景）

把本仓库和 [`docs/AGENT_DEPLOY.zh-CN.md`](docs/AGENT_DEPLOY.zh-CN.md)（[English](docs/AGENT_DEPLOY.md)）交给有终端操作权限的 AI Agent，可参考以下**三阶段部署指引**（非硬性要求，以用户明确指令为准）：

1. **全自动部署并验收后端**：以非交互方式安装并启动服务，用 `/api/status`、`locket status --json`、`locket doctor --json` 做机器可读校验。
2. **询问是否安装桌面客户端**：在 macOS / Windows 上询问是否运行官方脚本（`install-recorder.sh` / `install-recorder.ps1`）安装 Locket Desktop。
3. **询问配置方式**：由你自行打开网页控制台（`http://localhost:8765/`）配置，或由 Agent 通过本机 `/api/admin/*` 接口或 CLI 交互式引导完成配置（敏感或高影响操作经你明确确认后均可由 Agent 代劳）。

全程交互中，Agent 均会使用你当前使用的语言进行汇报和询问。

macOS / Linux 非交互式后端部署命令：

```bash
curl -LsSf https://raw.githubusercontent.com/gyf2026/locket-memory/main/install.sh | LOCKET_DEFAULTS=1 LOCKET_NO_START=1 sh
"$HOME/.local/bin/locket" service install && "$HOME/.local/bin/locket" service start
```

### 各平台使用方式

- **Windows 11 试用**。推荐先在 PowerShell 里运行 `install-recorder.ps1`，用命令行安装并启动 Locket Desktop，再在 Locket Desktop 中点击「在本地安装后端」。这样保留桌面端的一键体验，也避开直接双击未签名安装包可能遇到的 SmartScreen 阻拦。
- **macOS 试用**。推荐先在终端里运行 `install-recorder.sh`，用命令行安装并启动 Locket Desktop，再在 Locket Desktop 中连接或安装本机后端。这样不需要直接打开可能被系统拦截的未签名 `Locket Recorder.app`。
- **Linux 本机使用**。在终端运行下方的原生安装脚本，或按[源码安装](#从源码安装后端git)部署。服务启动后访问 `http://localhost:8765/`。需要电脑麦克风时，按发行版安装音频依赖并在控制台显式开启麦克风。
- **Docker 使用**。安装 Docker Desktop 后按 [Docker](#docker) 部署。容器默认不能读取宿主机麦克风，适合 Agent、手机浏览器、音频文件和兼容设备输入。

Windows 和 macOS 的试用者不需要预装 Git 或 Python。在 Locket Desktop 中确认安装后，客户端会下载并校验本机后端。每位试用者单独安装时，数据默认只保存在自己的电脑上。

### 只接入 Agent

1. 用下方安装脚本或按[源码安装说明](#从源码安装后端git)启动后端，需要自动整理时再配置本地或已获授权的云端模型。可跳过录音组件。
2. 为每个 Agent 单独授权。控制台新接入默认仅上报。会话与日常记忆共用一项权限，允许上报时可包含用户原文，可与项目进展分开勾选。工具列表随权限变化，常用工具排在前面。用 `get_my_permissions` 核对身份和同步策略，接续项目时按需调用 `get_handoff`。
3. 获准同步时，用 `report` 分条提交用户要求和实际进展。`pending` 表示已收待整理，`organizer_model` 返回最近的整理模型状态。模型调用失败时仍可查询已整理的事实。

创建接入时，本人可以直接选定或新建项目。编辑接入时可查看当前授权下的首次成功调用和已实测工具。独立 stdio 上报返回 `waiting_for=serve` 时，请检查后台服务，无需重传。

在「材料整理规则」中编辑「项目整理与归并」，或点击「更新整理规则」。要更新 MCP 指引，请进入「Agent 接入管理」，点击顶部的「更新 MCP 指引」。更新从 Locket 仓库 main 分支读取 JSON，保留本地自定义规则。只有「恢复仓库规则」会清除材料整理的自定义内容。MCP 上报、交接指引和兼容主题别名随策略刷新，新增工具或底层协议变更仍需升级后端。

### 可选的桌面客户端

为兼容旧版升级，应用文件、脚本和下载包保留 Recorder 命名。

Windows 和 macOS 推荐通过命令行安装 Locket Desktop，再由 Locket Desktop 安装本机后端。Windows PowerShell 运行：

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/gyf2026/locket-memory/main/install-recorder.ps1 | iex"
```

macOS 终端运行：

```bash
curl -LsSf https://raw.githubusercontent.com/gyf2026/locket-memory/main/install-recorder.sh | sh
```

打开 Locket Desktop 后，选择「在本地安装后端」或「启动并连接本地后端」，再点击「打开管理后台」。

1. 从 [GitHub 正式发行页](https://github.com/gyf2026/locket-memory/releases/latest) 下载 **Locket Desktop**。macOS 选择 Apple Silicon（`arm64`）或 Intel（`x64`）对应的 ZIP，解压后打开 **Locket Recorder.app**。Windows 运行 `recorder-locket-windows-x64-setup.exe`。
2. 查看「本地后端」状态。已运行时点击「连接本地后端」，已安装但未启动时点击「启动并连接本地后端」。如果未检测到安装，点击「在本地安装后端」并确认安装目录。客户端会下载并校验正式后端包，启动本机服务（`127.0.0.1:8765`）。
3. 在客户端点击「打开管理后台」配置转写、整理模型或 Agent 接入。开启 Funnel 后，客户端可自动授权连接自己安装的本机服务，已设置网页密码时仍需登录。要用客户端录音，点击「开始录音并上传」，按提示授予麦克风权限。控制台的「检查更新」也能获取较新的后端单独发行版。

**让其他人试用**。推荐把本 README 和[最新 Releases](https://github.com/gyf2026/locket-memory/releases/latest)发给对方，让每个人在自己的电脑上安装。若必须让他人访问你这台电脑上的同一个记忆库，请先配置 HTTPS 或 Tailscale，开启公网访问保护，再为每个人创建独立、最小权限的 Agent 接入。不要分享 owner 令牌，也不要直接暴露 `http://127.0.0.1:8765`。

### 远程和云端部署

1. 在目标主机上安装并启动后端。可用下方的原生安装脚本，也可按 [Docker 说明](#docker)部署。
2. 通过设备可达的地址打开控制台。远程接入可配置 Tailscale 或 HTTPS 反向代理。向公网开放前，先启用[公网访问保护](#公网访问保护)。
3. 如需桌面端录音，在后端网页打开「控制台 → 功能设置 → 终端接入管理 → 添加设备 → 添加 Mac」或「添加 Windows」，生成一次性授权链接，有多种连接方式时选择设备可用的一种。在 Locket Desktop 的「连接其他终端」中粘贴链接。只使用 Agent 时，可直接[通过 MCP 接入](#接入-agentmcp)。

### 后端一键安装脚本

从 v1.7.13 起，录音客户端读取最新联合版清单。客户端安装后端和后端在线更新读取独立的[后端版本文件](https://raw.githubusercontent.com/gyf2026/locket-memory/updates/backend.json)，入口不可达时再查询发行列表。常规检查无需 GitHub Token，也不占用 REST API 额度。

适用于独立服务器、Linux 桌面或需要用命令行安装的场景。

macOS 或 Linux，在终端里运行：

```bash
curl -LsSf https://raw.githubusercontent.com/gyf2026/locket-memory/main/install.sh | sh
```

Windows，在 PowerShell 里运行：

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/gyf2026/locket-memory/main/install.ps1 | iex"
```

这是独立安装本机后端的备用入口。若希望先获得桌面端体验，请优先运行上面的 Locket Desktop 安装命令，再在 Locket Desktop 中安装后端。直接运行后端脚本适合服务器、没有桌面环境或桌面包被系统拦截的情况。

脚本会按需安装 [uv](https://docs.astral.sh/uv/)（自带 Python 3.12），将 Locket 下载到 `~/Locket`（无需事先安装 git），安装依赖，然后启动并打开管理后台。Windows 首次只安装核心，后台启动完成后即可关闭终端。到「功能设置 → 模型设置 → 快速设置」选择场景，系统会安装缺少的运行库并准备推荐模型，在控制台设置模型、下载镜像和登录自启。再次运行脚本即可升级，数据、配置和密钥全部保留；如需自定义安装目录，可设置 `LOCKET_HOME`。

**桌面入口**。Windows 和 macOS 安装核心后，双击桌面松鼠图标 **Locket** 即可在浏览器打开控制台。若服务未运行，快捷方式会先在后台启动它。关闭录音客户端窗口后，录音和上传继续。要完全退出，请从 Windows 托盘或 Mac 菜单栏的松鼠菜单选择「退出」。

**Windows 卸载**。录音客户端的「管理后台 → 卸载客户端」和本机控制台的「系统与数据 → 系统维护 → 卸载 Windows 后端」可打开系统的「已安装的应用」。先备份、确认录音已上传并退出客户端，关闭前台服务与 MCP。分别选择 Locket Desktop 或核对目录后选择 Locket Server。卸载后端保留数据、配置与模型。

后台服务管理命令：`uv run --no-sync locket service install`、`start`、`stop`、`status`、`uninstall`（也可在「通用与隐私」中直接开关）。

Windows 更新时若提示端口 8765 被占用，先用 PowerShell 查看监听进程 `Get-NetTCPConnection -LocalPort 8765 -State Listen | Select-Object LocalAddress, OwningProcess`。请勿按端口强制结束进程。前台启动的 Locket 可在原终端按 Ctrl+C 停止。客户端托管的后端请在客户端内更新。如果已登记登录任务，仅最后启动失败，端口释放后在目标安装的 `server` 目录运行 `uv run --no-sync locket service start`，无需重复全新安装。

### 从源码安装后端（git）

需要安装 [git](https://git-scm.com/downloads) 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。

#### macOS

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh     # 安装 uv（装完新开终端）
git clone https://github.com/gyf2026/locket-memory.git
cd locket-memory/server
uv sync --locked --no-dev --inexact
uv run --no-sync locket serve     # 启动服务并打开管理后台
```

首次开启电脑麦克风时，请允许你的终端程序使用麦克风权限。

#### Windows（PowerShell）

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
git clone https://github.com/gyf2026/locket-memory.git
cd locket-memory\server
uv sync --locked --no-dev --inexact
uv run --no-sync locket serve
```

如 Windows 防火墙询问 Python，勾选「专用网络」即可；录不到声音时检查「设置 → 隐私和安全性 → 麦克风」。

#### Linux

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
git clone https://github.com/gyf2026/locket-memory.git
cd locket-memory/server
uv sync --locked --no-dev --inexact
uv run --no-sync locket serve
```

### 按需安装功能

以上命令安装核心服务。需要会议转写时，在 `server` 目录运行 `uv run --no-sync locket features --scenes agent meetings --install`，重启服务后选择本地模型或配置云端转写。电脑麦克风另加 `--enable mic`，Linux 还需安装 `libportaudio2`。加 `--semantic-runtime` 可安装语义检索运行库。这条 CLI 安装命令只准备运行库。可在控制台应用推荐配置补齐模型。

语音讲述默认关闭。在「功能设置 → 终端接入管理 → 播报设置」启用控制台朗读。电脑朗读可独立使用，录音、声纹和设备配对都不会开启讲述。用 `uv run --no-sync locket features` 查看当前选择，详见[组件与模型路由](docs/API_CONTRACT.md#功能组合与模型路由)。

### 首次配置

1. 有目标主机操作权限的部署 Agent 可按上面的安装脚本启动后端，在目标主机检查 `http://localhost:8765/` 和 `locket doctor`。已有服务先检查版本和配置，避免重复安装。只用待办或查旧记录可以先跳过大模型。
2. 本人在「控制台 → 功能设置 → Agent 接入管理 → 添加接入」选运行位置与客户端。做上述演示只需待办读写。接入后让助手调用 `get_my_permissions` 核对工具。管理预设包含敏感读写和删除权限，只给可信助手。
3. 需要自动整理时，在「控制台 → 功能设置 → 模型设置 → 记忆整理设置」测试并启用一个默认模型，整理、摘要和问答都可以复用。已单独指定模型的任务优先使用各自配置。用一条获准上报的内容核对整理结果，收到回执只说明材料已接收。

- **启动安全默认**：`sources.mic.auto_start` 与本地 ASR 自动下载默认关闭，启动后不会擅自开麦或占用大量带宽。需要本地转写时，前往控制台「功能设置 → 模型设置 → 语音转写设置」页按需选择 **SenseVoiceSmall-int8** 或 **Whisper** 模型下载（国内网络可直接切换 `hf-mirror.com` 镜像或设置 `HF_ENDPOINT=https://hf-mirror.com`）。
- **启用整理和问答**。在「记忆整理设置」选择整理模型，例如 GLM、DeepSeek、OpenAI、OpenRouter 或本地 Ollama，使用云端服务时先查看数据出站提示。在没有桌面环境的服务器上手动启动时，使用 `uv run --no-sync locket serve --no-browser`。
- **声纹录入**：在「声纹」页录入样本。同一后端共享兼容样本，先检查当前设备的样本，不同人得分接近时保留匿名编号。随时可在页面顶部暂停全部或单个输入源。

## 可以用 Locket 做什么

- **让多个 Agent 接续项目**。通过 MCP 共享目标、进展、决定、阻塞和下一步，也可共享经授权的偏好和记忆。仅使用 Agent 协同时无需开启录音。
- **按来源和日期找资料**。在本机手动扫描[图片目录](docs/API_CONTRACT.md#本地目录文件与-mcp-权限)，通过 MCP 分别按拍摄日期和导入时间查询。读取原图需单独授权。
- **采集现实对话**。用电脑麦克风、桌面客户端、手机浏览器或 ESP32 录音固件采集，也可导入已有音频。桌面和手机在断网后可缓存并补传。
- **把语音变成可查的记忆**。查看转写和原始录音，按日期、主题、人物或来源找回内容。配置大模型后可自动整理摘要、决定和待办，也可以直接提问。
- **在自己的设备上维护数据**。支持原生服务和 Docker、SQLite 快照、JSON 档案迁移和回收站。客户端、配置前提与平台边界见[完整场景和功能清单](docs/CAPABILITIES.zh-CN.md)。

## 当前特性与支持总览

| 维度 | 支持情况说明 |
|---|---|
| **运行平台与部署** | **macOS**（Apple Silicon / Intel 原生）、**Windows 11**（原生后台任务，无终端弹窗）、**Linux**（systemd 用户服务）、**Docker**（三平台通用容器部署） |
| **正式发版与在线更新** | GitHub Releases（`v1.0.0` 起）。原生部署支持控制台顶栏与「系统」页**一键检查并更新**（SHA-256 校验、升级前备份与回退快照，保留 `data/`、`locket.toml`、`.env`、`.venv/` 与本地模型，支持配置镜像前缀）；Docker 部署在界面提示对应 `docker compose` 升级命令 |
| **音频输入源** | 电脑麦克风（`sources.mic.auto_start` 默认关闭，按需开启）、手机浏览器（HTTPS 二维码扫码录音）、通用录音 HTTP 上传、ESP32-S3 方盒固件、自定义 PCM WebSocket（`/ws/audio`）、离线音频文件导入；支持多端并发收音、**分输入源单独暂停**与**重叠语音自动去重合并**（`heard_by`） |
| **语音识别与声纹** | 转写场景自动准备本地 ASR 和声纹处理。支持 **SenseVoiceSmall-int8**（中/粤/英/日/韩自动识别）、**Faster Whisper** 及可选本地模型（**Paraformer**、**FunASR Nano**、**FireRedASR**），也支持用户明确确认后的云端 ASR；接入多人切分（`pyannote-segmentation-3.0`）与本地 **CAM++** 声纹（另可选 **ERes2NetV2** / **WeSpeaker ResNet34-LM**），支持通用样本与设备专用样本 |
| **模型与检索** | 支持本地或云端兼容模型，按任务指定端点（`ask`、`summary`、`organize`、`dimensions`、`insights`）及可选备用模型。关键词检索可独立使用，语义检索可用推荐编码器或兼容的本地 ONNX 目录。 |
| **Agent 客户端适配** | 内置一键接入向导：**Kiro、Claude Code、Cursor、VS Code、Codex、Antigravity、WorkBuddy、OpenClaw、DeepSeek Harness、Hermes、Windsurf、Trae、Gemini CLI、Cherry Studio**；云端分类支持 **Muse、Today、其他支持 MCP 的 Agent**，以及面向小豆等客户端的 **其他仅支持 Skill 的 Agent**（配套 `skills/locket-http/SKILL.md` 与 `/api/skill/*` HTTPS+JSON 接口） |
| **跨客户端同步与治理** | 5 类信息读写细粒度权限 + `delete:own` / `admin` + `delete:any`；项目指纹归一、严禁未来时间的事件时间重放；服务端入库前密钥/源码片段自动脱敏；控制台下发**全局规则 / 单 Agent 提示词 / 同步策略**并通过 `_locket_update` 自动发现；**按需读取**，具有 `sync:initial` 或 `admin` 的接入支持首次基线同步 |

## 核心特色

- **按任务取证**。助手可按项目、人物和时间查找事实，再按需读取允许访问的依据。已有记录可通过关键词检索，整理新材料和问答需配置大模型。
- **控制数据流向**。语音可在服务端本地转写，录音默认保留 24 小时，已保存或转写失败等片段例外。云端转写、整理和语音合成需分别确认。使用远程服务时，上传的录音会离开采集端。
- **接入策略更新**。每个 Agent 使用独立令牌。控制台修改规则、提示词或同步策略后，服务端通过 `_locket_update` 通知接入方。客户端可核对 `policy_version` 与 `pending_actions`，无需重建接入。
- **首次接入按需读取**。普通 Agent 只查询当前任务需要的数据。有可上报数据类别写权限的接入会收到单独的待办，一次性补报时间窗内已完成且未上报的本地事项（默认最近 30 天）。首次基线可授予 `sync:initial`，完成确认后自动收回，原有 `admin` 仍兼容。
- **跨客户端接续项目**。`get_handoff` 可按仓库指纹解析项目，读取过程无需调用大模型。整理阶段会按明确表达时间自动收敛同主题要求，无需在网页逐条核对；需要全面对齐历史对话时，Agent 可用 `recall(mode="user_inputs")` 按时间分页回看并在对话中一次性向用户确认。重试曾失败的方案前，先检查适用条件。详见[交接字段](docs/API_CONTRACT.md#开发项目交接)。
- **材料、事实与依据**。普通上报先进入待整理队列，项目受限接入提交的有效结构化条目直接形成提议。通过来源和证据核对事实，区分模型整理结果和本人确认。详见[跨 Agent 上下文](docs/API_CONTRACT.md#上报与取证)。
- **按需启用输入和输出**。转写自动区分说话人。未登记或未匹配姓名时按录音标为「说话人1」「说话人2」等。录音、目录元数据处理和语音讲述可以分别选择。讲述默认关闭，录音设备配对不会启用语音回答。

## 功能详解

- **记忆仓库**。本机安装后访问 `http://localhost:8765/`，可浏览时间线、录音、Agent 上报、项目和人物。在「概要」或「待办」页可直接标记完成，再从「已完成」中重新打开。自己的待办和他人的承诺分别管理。
- **跨 Agent 项目历史**。打开「记忆仓库 → 项目」查看各 Agent 客户端的最近上报。把项目拖到要保留的项目上，或点击「合并项目」，核对双方上报后确认。项目详情支持重命名。整理时按项目 ID、完整仓库地址和已确认别名识别项目，客户端沿用旧名称上报也会归到同一个项目。
- **整理与核对**。在「需要确认」查看建议和原文依据。概要会显示整理失败的条目，可逐条重试或暂不提醒。关闭提醒后，原始材料仍可查看。
- **控制台**。配置录音设备、网络接入、转写、声纹、整理模型与规则、Agent 接入、备份和更新。网页支持中英文。
- **细粒度 MCP 权限模型**：
  - 信息分类独立控制 `read` / `write`：`profile`（用户画像与偏好）、`work`（跨客户端项目与工作进展）、`commitments`（待办、承诺与决定核销）、`memory`（日常摘要、交谈与观察）、`transcript`（原始语音转写与录音）。
  - 敏感数据独立权限：`sensitive:write`（上报）、`sensitive:read`（读取）、`sensitive:edit`（修改），普通接入默认全关。网页由用户本人查看，敏感事实不折叠仅加标签。
  - 在「授权与访问记录」可限制 Agent 能访问的项目和单条事实、暂停令牌或设置有效期，并查看 MCP 调用与授权变更。事实复核、项目管理、设备管理等能力可独立授予。
  - 删除权限两级分离：`delete:own`（仅删当前令牌创建的记录）与 `admin` + `delete:any`（确认后删除任意来源）。
  - 服务端会在写入入库前自动拦截并脱敏常见 Token、API Key、带凭证 URL、私钥与长代码块。
- **MCP 工具、资源与提示词清单**：
  - **上下文与政策发现**：`get_my_permissions`、`get_status`、`list_sources`、`ack_sync_status`、`list_agent_conversations`；MCP Resources `locket://instructions/{lang}`、`locket://policy/{lang}`；MCP Prompt `locket_rules`。
  - **跨 Agent 上下文、待办、取证与治理**：`report`、`recall`（含 `mode="user_inputs"`）、`query_facts`、`resolve_entity`、`get_evidence`、`get_handoff`、`list_changes`、`list_todos`、`create_todo`、`update_todo`、`confirm_fact`（需 `review:manage` 或 `admin`）、`update_fact`、`delete_fact`、`search_transcript`、`get_conversation`。
  - **参考资料、证据关联与主动洞察**：`list_input_events`、`read_input_original`、`submit_reference`、`link_evidence`、`list_linked_evidence`、`get_insights`、`submit_insight`、`respond_insight`。
  - **管理工具**覆盖设置、整理规则、设备、单条失败材料、记忆版本、待办、记忆重建（`rebuild_memory`，须 `confirm=true`）和 Agent 授权。可用工具取决于接入当前拥有的权限。令牌轮换与吊销仅限接入创建者或 owner。
- **档案跨平台导入与导出**：在「系统与数据 → 导入与导出」可按模块或日期导出 UTF-8 JSON 档案，在 macOS、Windows 与 Linux 之间迁移记忆、声纹样本和系统配置（不含目录事件、密钥、令牌和原始录音）。

### 把参考资料交给下一个助手

比如，一个助手记录了客户的设计决定，另一个助手需要核对参考图。你可以选择两种方式提供资料。

- **保留原文件位置**。在服务端登记目录并手动扫描。助手按授权查阅图片事件，只有获得原件权限才能读取图片。
- **提交一份副本**。启用图片组件后，符合条件的助手可用 `submit_reference` 提交 JPEG 或 PNG，注明来源并关联可见事实。服务端保存副本。已安装可选 OCR 时，后台提取文字并补入摘要。可通过 `list_input_events` 的 `ocr_state` 核对结果。提交权限与读取权限分开管理。

项目交接会单列按约定标记的要求与纠正、失败原因和验证记录。可在控制台「功能设置 → 模型设置 → 记忆整理设置」切换主动洞察，也可运行 `locket features --no-insights` 关闭或 `locket features --insights` 恢复，HTTP 与 stdio 同步生效。

助手可以在项目交接时核对获准的关联证据，也能查询临期承诺、偏好与冲突等线索。洞察可供核对，执行外部操作仍需用户授权。详见[上报与取证](docs/API_CONTRACT.md#上报与取证)。目前不支持看图问答、图片语义检索或实时拍摄。

## 长期画像、近期关注与整理规则

- **长期画像**保留稳定的偏好、习惯和约束。上报返回 `pending` 时仍需等待整理。查看画像时可核对历史和来源。
- **跨 Agent 事实与依据层**：读取路径不调用大模型，Agent 用 `query_facts` / `get_handoff` / `get_evidence` 取证，用 `report` 上报结构化事实或自由文本。
- 在「记忆仓库 → 整理设置 → 大模型整理规则」编辑摘要、长期画像、近期关注和待办复核的内置规则。保存后下一次整理使用新规则。点击「恢复仓库规则」会从官方仓库的 `main` 拉取最新规则，获取失败时继续使用已保存的规则。

## 体检与组件准备

显式选择场景后，`locket doctor` 按场景检查，`locket doctor --full` 可做完整检查。具有 `system:read` 或 `admin` 且无范围限制的助手可用 `get_health` 查故障，逐条确认或暂缓提醒。桌面通知需在本次会话中主动开启。

管理员可通过 `plan_components` 预览运行依赖。本人可用[管理接口](docs/API_CONTRACT.md)启动安装。原生更新在切换前校验发行包并试运行候选版本。重启后请核对操作编号和运行版本，启动失败时可能需要手动恢复。

## 版本更新与在线升级

- **更新检测范围**：每 6 小时自动检测 GitHub 官方正式发行版（仅跳过预发布/草稿），只发出公开只读请求，**不上传任何个人、设备或使用数据**。
- **一键更新（原生 Windows / macOS / Linux）**：检测到新版本后，控制台右上角显示 `vX.Y.Z 可更新` 提示；在「系统与数据 → 系统维护」可查看更新日志并一键升级。更新器会校验发行包并在替换程序文件前备份数据库，保留用户数据、配置与本地模型。下载中断后可续传，替换文件前可取消，也可用保留的快照回退到最近版本。
- 重启后会复查版本、数据库和控制台及录音页引用的资源。Windows 和 macOS 脚本安装的后端会在复查通过后尝试补建缺失的桌面入口，保留已有快捷方式。
- 旧版 Windows 更新后如果控制台打不开，请先用原安装账户从桌面 Locket 启动，或在任务计划程序里运行已有的 Locket 任务。如果日志显示网页文件拒绝访问，请参阅[旧版 Windows 恢复说明](docs/REINSTALL-1.7.9.md)。
- **镜像与关闭开关**：支持在「系统与数据 → 系统维护」页（或 `[updates]` 配置段）填写 GitHub 下载镜像前缀，也可关闭自动检查。
- **Docker 实例**。使用预构建镜像时拉取对应镜像并重建服务。使用本仓库的 Compose 文件时，更新检出的代码后运行 `docker compose up -d --build`。
- **旧版迁移提示（v1.6.4 / 早期托管安装）**：从 v1.6.4 升级需按[全新安装说明](docs/REINSTALL-1.7.0.md)保留旧目录并重装；Windows 和 macOS 录音客户端用户可[先更新客户端，再重装客户端管理的旧后端](docs/REINSTALL-1.7.1.md)。确认清除前请另行备份。

## 接入 Agent（MCP）

指定可信管理 Agent 时，选择「管理」预设或执行 `locket connect add codex --manager`。预设包含全部可委派权限，包括敏感数据和跨来源删除。网页保存前可逐项取消，已有令牌保持原授权。远程管理使用独立的[管理 Skill](skills/locket-admin/SKILL.md)、本人配置的 HTTPS 地址和专用管理令牌。无需 SSH，创建接入不会开启公网访问。

### 一键接入与通用配置

在管理后台 **「功能设置 → Agent 接入管理」** 页选择客户端并点击「创建并接入」，Locket 会自动生成独立令牌、客户端专属配置与对应权限的推荐提示词：

- **深链 / 命令一键安装**：Kiro、Cursor、VS Code 提供一键打开链接与 JSON 配置；Claude Code、Codex、Gemini CLI 提供终端安装命令。
- **桌面与云端 Agent 客户端**：提供配置文件路径与导入方式，例如 **WorkBuddy** 写入 `~/.workbuddy/mcp.json`（`mcpServers` + `type: streamableHttp`）、**OpenClaw** 写入 `mcp.servers`（`transport: streamable-http`）、**DeepSeek Harness** 追加到活动 profile 的 `cordis.patch.yml` 顶层数组（`- insert: [{ id, name: "@deepseek-ai/dsh-mcp-client", config: { serverName, transport: "streamable-http", url, headers } }]`），另含 Antigravity、Muse、Today、Hermes、Windsurf、Trae、Cherry Studio 等；不支持 MCP、仅支持 Skill 的云端 Agent（如小豆）可使用 [`skills/locket-http/SKILL.md`](skills/locket-http/SKILL.md) 配合无状态 `/api/skill/*` HTTPS+JSON 接口接入（兼容旧版 `xiaodou` / `doubao-work` 令牌）。
- **本机配置路径**。控制台显示实际写入的文件。Windows 上 Claude Desktop 优先使用已初始化的 MSIX 配置目录。TRAE 使用所安装版本的用户级配置，存在多个版本时从目标客户端打开配置后导入。VS Code 支持编辑器管理的配置，也可识别 `COPILOT_HOME` 或已有的 Copilot 用户配置。
- **通用配置**：无论你使用什么 Agent 或自研框架，只要支持 **Streamable HTTP**（`http://127.0.0.1:8765/mcp` 或局域网 / Tailscale / 公网地址，带 `Authorization: Bearer <令牌>`）或 **stdio**（`uv run --no-sync --directory <server目录> locket mcp`，环境变量 `LOCKET_TOKEN=<令牌>`），均可直接按照向导提供的通用模板接入。

没有浏览器时（如 Docker 或 Agent 自动部署），可用 CLI：`locket connect add codex --scope read,write --via local --json`、`docker compose exec locket locket connect add codex --via tailscale`，也支持 `connect list`、`rotate`、`revoke`、`options`；带 `admin` 的 Agent 可通过 MCP 创建和管理受限的子接入。注意 CLI `locket connect add` 默认权限为 `read,write`（不同于网页控制台默认的仅上报），请显式传入 `--scope`。

### 首次接入与后续增量同步

1. **首次接入**。普通接入按需查询。具有 `sync:initial` 或 `admin` 权限的接入收到 `initial_full_sync` 待办后，可在授权范围内全量读取基线数据。
2. **确认并切换增量模式**：首次全量同步完成后，调用 `ack_sync_status(mode="initial_full", initial_sync_completed=True)`，服务端记录 `initial_sync_completed_at`、`initial_sync_scopes` 与基线游标 `last_sync_cursor`，并在控制台展示「增量同步中」。
3. **本地历史补报**。独立的 `initial_history_backfill` 待办列出补报时间窗和授权写入类别。创建或编辑接入时可设置补报天数，默认 30 天。首次和定时补报均跳过用户已归档或删除的会话。不限项目且有 `memory:write` 时按轮补报，用户输入不超过 500 字保留原文，较长输入分项整理；Agent 回复不超过 500 字无需结构化压缩，超过则适度摘要压缩到 500 字以内。缺原文时标明压缩上下文或会话摘要来源。核对授权范围并成功补报后，调用 `ack_sync_status(mode="initial_history_backfill")` 确认。
4. **后续增量与配置更新**。遵循 `sync_policy` 和 `recommended_since` 窗口。工具返回 `_locket_update` 后，接入方应刷新 `instructions` 与 `pending_actions`。定时任务由客户端配置、更新或停用，完成后再确认。

### 令牌生命周期、控制台密码、备份与加密

- **删除即吊销**：删除一份接入会吊销其令牌，设备或 Agent 无法再连接，已上报的记录仍然保留，需重新生成令牌才能再接入。控制台可在本机回环的 owner 身份下查看令牌明文以便复制或恢复；令牌不会出现在日志或 JSON 导出里。
- **控制台访问密码**：默认关闭，可在「系统与数据 → 通用与隐私」设置（或运行 `locket access set-password`）。设置后，本机 `localhost` 打开控制台也需密码登录，一次批量删除超过 10 条时会再次要求输入。MCP 管理工具不提供范围或批量删除。
- **自动备份**：每 12 小时自动在 `backups/` 写入一份快照并保留最近几份。快照包含令牌表（含可用令牌），请按机密对待，切勿外传。
- **数据库加密**：运行 `locket db encrypt` 可把 SQLite 数据库迁移为加密的 SQLCipher 文件（密钥存 `data/.dbkey`，权限 0600）。这需要可选依赖 `sqlcipher3-binary`；未安装时 Locket 继续以**明文** SQLite 运行，控制台与诊断会明确提示加密不可用。迁移前请先备份。

### 安装配套 Agent Skill

[`skills/locket/SKILL.md`](skills/locket/SKILL.md) 遵循开放的 [Agent Skills](https://agentskills.io) 规范，说明按需读取、获准的首次基线和增量同步、工作进展结构化上报、`occurred_at` 时间规则以及只读活动补漏采集规范。若配置远程管理 Agent，请一并复制 [`skills/locket-admin/`](skills/locket-admin/SKILL.md)。

| 客户端 | macOS / Linux | Windows（PowerShell） |
|---|---|---|
| Kiro | `cp -r skills/locket ~/.kiro/skills/` | `Copy-Item -Recurse skills\locket $HOME\.kiro\skills\` |
| Claude Code | `cp -r skills/locket ~/.claude/skills/` | `Copy-Item -Recurse skills\locket $HOME\.claude\skills\` |
| Codex / Antigravity 及其他支持 Agent Skills 的客户端 | `cp -r skills/locket ~/.agents/skills/` | `Copy-Item -Recurse skills\locket $HOME\.agents\skills\` |

## 浏览器、通用录音和 ESP32

打开控制台的 **「功能设置 → 终端接入管理」**：

- **手机或电脑浏览器**。通过 HTTPS 扫码或打开链接，在 10 分钟内完成一次配对。收藏配对后的 `/record`，下次用同一浏览器打开书签或扫描回访码，手动开始录音或补传。更换浏览器或清除站点数据后需重新配对。
- **记忆检索**。在记忆仓库的快速搜索框输入关键词并回车，可查有权查看的事实、记忆、转写、原始材料和已启用来源记录。点击录音摘要可阅读校对稿并对照原始转写。
- **通用录音**。为自定义硬件或脚本生成 10 分钟有效的链接，首次 POST 兑换并保存上传令牌，随后按[录音接口](docs/API_CONTRACT.md#recordings)上传。浏览器和通用设备均可从设备列表移除以撤销权限。
- **添加 ESP32**：建议由 Agent 协助刷入。参考[小智方盒 ESP32-S3 16 MB 录音固件及刷机说明](firmware/esp32s3-xingzhi-cube-1.54tft-wifi/)；控制台可实时查看连接方式、上次通信时间、分段上传状态，并可调整设备离线缓存上限（默认 180 分钟，最多 360 分钟）。
- **自定义音频流**：向 `/ws/audio` 发送 16 kHz、16 位、单声道 PCM（仅需 `write` / `transcript:write` 权限）。

### 公网访问保护

在主机执行 `locket token add console-owner --scope owner` 创建本人令牌，并在「功能设置 → 网络管理 → 公网访问保护」启用鉴权（或设置 `[access].require_token = true` / `LOCKET_ACCESS_REQUIRE_TOKEN=true`）后再对外开放 Funnel 或反代。开启令牌鉴权后，本机回环请求也必须携带具备相应权限的令牌。

### 常用命令

```bash
uv run --no-sync locket ask "我答应了 Alice 什么?"          # 自然语言检索；删除前确认
uv run --no-sync locket ingest 会议.m4a --summarize          # 处理本地音频文件
uv run --no-sync locket forget --since 2026-11-30T09:00 --until 2026-11-30T10:00
uv run --no-sync locket backup                               # 在线热备份数据库
uv run --no-sync locket status                               # 查看运行与模块状态
```

### 恢复数据库快照
从「系统与数据 → 备份与回收站」下载 SQLite 快照。恢复命令会先校验快照，目标目录必须尚不存在。

```sh
uv run --no-sync locket backup --restore "./backup.sqlite3" --into "./locket-restored"
LOCKET_DATA_DIR="./locket-restored" uv run --no-sync locket serve --no-browser
```

Windows PowerShell 启动前运行 `$env:LOCKET_DATA_DIR = "./locket-restored"`。旧服务使用同一端口时，先停止旧服务再启动。从 v1.7.0 起，数据库快照包含转写、记忆、项目和当前已索引的受管图片。原始音频、外部原图、密钥、服务配置和模型文件需另行保管。恢复后核对路径，重新启用来源并授权。

## Docker

默认构建仅安装核心库。可选 `LOCKET_EXTRAS` 包括 `--extra sensevoice`、`--extra asr`、`--extra voice`、`--extra semantic`、`--extra images`（容器不支持宿主机 `--extra mic`）。例如需要本地转写和语义检索时，可在构建前设置 `LOCKET_EXTRAS="--extra sensevoice --extra semantic"`。模型另行选择，已挂载的目录需使用容器内路径。

安装 [Docker Desktop](https://www.docker.com/products/docker-desktop/)（macOS、Windows）或 Docker Engine（Linux），在仓库根目录运行：

```bash
git clone https://github.com/gyf2026/locket-memory.git && cd locket-memory
cp locket.env.example locket.env      # 可选（Windows: copy locket.env.example locket.env）
docker compose up -d --build
docker compose exec locket locket token add 我 --scope owner
```

打开 `http://localhost:8765/` 并用该 `owner` 令牌登录。数据、模型与配置保存在命名卷 `locket-data` 中（`docker compose down` 保留卷数据）。容器内无物理电脑麦克风，可使用手机、ESP32 或音频文件导入，以及多 Agent MCP 协同记忆。

### Docker 网络与设备配网

- **控制台**：默认发布 `8765` 端口；若映射为其他宿主机端口，浏览器、设备和隧道均使用映射后的端口。
- **局域网配网**：在「功能设置 → 网络管理 → 局域网接入」填写设备可达的宿主机地址（如 `http://192.168.1.20:8765`），随后即可在「添加 ESP32」生成同局域网一次性配网地址。
- **公网配网**：先启用「公网访问保护」或设置 `LOCKET_ACCESS_REQUIRE_TOKEN=true`，在宿主机配置 Tailscale Funnel（例如 `tailscale funnel --bg --https=8443 http://127.0.0.1:8765`）或 HTTPS 反代并保存公网地址后，手机扫码与远程设备均可使用同一入口。
- **持久化**：控制台保存的地址写入 `/data/locket.toml` 即时生效；也可通过 `locket.env` 中的 `LOCKET_ACCESS_DOCKER_LAN_URL` 与 `LOCKET_ACCESS_PUBLIC_URL` 覆盖。

## 隐私、迁移与纠错

- **隐私边界**。详见[隐私说明](docs/PRIVACY.zh-CN.md)。服务端可过滤常见凭据，提交前仍需自行去除敏感内容。数据库含可恢复的令牌，默认未加密。
- **加密与备份**：数据库可通过 `locket db encrypt` 迁移为 SQLCipher 加密库（需可选依赖 `sqlcipher3-binary`，否则仍为明文）；每 12 小时的自动快照包含令牌表，请按机密对待、切勿外传。
- **跨平台迁移**：在「系统与数据 → 导入与导出」可按日期导出或分模块迁移记忆、转写、声纹样本和系统配置（UTF-8 JSON，可在 Windows、macOS、Linux 之间互通）。
- **纠错与自动学习**：在「记忆」页点击「纠正」并用一句话指出错误，模型会自动修正记忆并在有依据时记住常用人名、地名与术语，所有修改均有版本历史可一键回退。

## 仓库目录结构

- `server/` Python 服务端（FastAPI、MCP SDK、可选推理运行库）及内置网页控制台构建产物（`src/locket_server/web/`）
- `web-ui/` React + TypeScript + Tailwind 网页控制台源码
- `desktop/` 可选 Electron 桌面客户端（macOS / Windows）
- `firmware/` ESP32-S3 录音固件构建与刷机说明
- `skills/locket/` 面向普通 MCP 客户端的便携 Agent Skill
- `skills/locket-http/` 面向仅支持 Skill 的客户端（如小豆）的 HTTPS+JSON Skill
- `skills/locket-admin/` 面向远程 HTTPS 管理 Agent 的 Skill
- `docs/` 架构、隐私、接口契约、能力说明与 Agent 自动部署指引（`AGENT_DEPLOY.zh-CN.md`、`AGENT_DEPLOY.md`）
- `.kiro/` 工程规范与校验钩子
- `install.sh`、`install.ps1` 原生后端安装脚本；`install-recorder.sh`、`install-recorder.ps1` 桌面客户端安装脚本
- `docker-compose.yml`、`locket.env.example` 容器部署配置；`.github/workflows/` CI 测试与 `release.yml` 自动发版

## 本地开发与测试

```bash
cd server
uv sync --locked --group dev
uv run --no-sync pytest -q
uv run --no-sync pytest -m slow   # 同时运行真实 Whisper 转写慢测
```

## 桌面客户端

客户端和后端可分别更新。在桌面端的「版本与更新」中，「客户端」更新本机录音程序，「后端」更新当前连接的 Locket 服务，后者需要该连接拥有控制台访问权限。详见 [桌面客户端文档](desktop/README.md)。

## 许可证

[Apache License 2.0](LICENSE)

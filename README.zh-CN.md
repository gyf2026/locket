# Locket

[![test](https://github.com/gyf2026/locket/actions/workflows/test.yml/badge.svg)](https://github.com/gyf2026/locket/actions/workflows/test.yml)

**给所有 AI Agent 共用的本地记忆。**

Locket 听取你的日常(电脑麦克风、手机,或一块 ESP32 小设备),在**你自己的电脑上**转写,整理成记忆:摘要、带决定和待办的交谈记录、主题、人物和长期画像。任何 Agent(Kiro、Claude、Cursor 或你自己写的)通过 **MCP** 读取和写入这些记忆。换一个助手,不用从头交代背景。

[English](README.md) · [架构](docs/ARCHITECTURE.md) · [隐私说明](docs/PRIVACY.zh-CN.md) · [Kiro 使用说明](docs/KIRO.md) · [更新日志](CHANGELOG.md)

> **Kiroween 2026 评审入口。** 请结合已提交的演示视频查看[参赛快照 `kiroween-submission`](https://github.com/gyf2026/locket/tree/kiroween-submission)。`main` 分支包含提交后的开发更新。如需运行参赛版本，请检出该标签，按该版本的手动安装步骤操作。

| 首次配置 | 一天的记忆 |
|---|---|
| ![管理后台:选择服务商](docs/images/console-overview.png) | ![记忆:摘要、待办、主题和人物](docs/images/console-memories.png) |

## 特色

- **耳朵和大脑合一**:多数 Agent 记忆工具只记得你在对话框里打的字。Locket 还能听到现实生活中的对话,整理成结构化的记忆:带决定和待办的交谈、主题、人物和每日画像。
- **录音不出家门**:录音、转写和声纹都在你自己的电脑上处理。录音原件默认保留 24 小时，可在「隐私与通用」里调整。云端语音识别和云端大模型必须由你明确同意才会启用。
- **一份记忆,所有 Agent 共用**:记忆通过开放的 MCP 标准提供,Kiro、Claude、Cursor 或你自己写的 Agent 看到的是同一份历史。Agent 也能把观察到的情况写回来。每个 Agent 一个令牌,各有读写范围。
- **分清谁说的**。录入声纹后按姓名标注，未录入的人按录音内的说话人编号标注。
- **不需要硬件,也欢迎硬件**:电脑麦克风即可开始。扫码就能接入手机;也可以接一块运行小智官方固件(不修改)的 ESP32,还能对它语音提问。
- **模型随你选,随时切换**:智谱 GLM、DeepSeek、OpenAI、OpenRouter(一键登录),或完全离线的 Ollama 本地模型。在管理后台或让 Agent 一句话切换,不用重启。
- **接着上次做**:装上附带的 Agent Skill 后,Kiro、Claude Code、Codex 等会记下你在里面完成了什么、在哪里接着做、下一步是什么,之后在任何一个客户端里都能问「上周四我在哪做的这件事」。
- **按意思找,错了能改**:检索用本地小模型按意思匹配,跨语言也能找到。整理错的记忆,你或 Agent 都可以改正,每次修改都有历史。
- **到处都能跑**:macOS、Linux、Windows 一行命令安装,或用 Docker;登录后在后台自动运行;中英文界面;支持世界主要语种的转写。

## 功能

- **采集**:电脑麦克风(macOS、Windows 默认开启)、手机浏览器、运行[小智](https://github.com/78/xiaozhi-esp32)官方固件(不修改)的 ESP32 设备、音频文件。
- **本地转写**。默认 SenseVoiceSmall-int8，自动识别普通话、粤语、英语、日语和韩语。其他语言可选 Whisper Small 等模型，也可配置云端 ASR。
- **在本地标注多个说话人**。同一人能录入多份通用或设备专用声纹。每个人优先使用该设备的样本，没有时使用通用样本。
- **整理记忆**:用你选的大模型。内置智谱 GLM、DeepSeek、OpenAI、OpenRouter(API Key 或一键登录),也可以用 Ollama 本地模型。
- **MCP 接口**(stdio 和 Streamable HTTP):最近上下文,按关键词、主题、人物、日期检索,交谈原文,画像,Agent 写回的观察。每个 Agent 一个令牌,带 `read`、`write`、`admin` 范围。
- **管理后台** `http://localhost:8765/`:配置模型、暂停收音、管理设备、令牌、手机接入,浏览和删除记忆。带 `admin` 范围的 Agent 可以通过 MCP 做日常管理(「暂停录音」「换成 DeepSeek」)。
- **多个输入源同时收音,分别暂停**:电脑麦克风、手机和设备可以同时记录。每个输入源有自己的暂停按钮(另有「全部暂停」),暂停后服务端丢弃它的音频,手机会收到通知并关闭麦克风。两个来源听到同一段话时,Locket 保留较完整的一份转写,并记下还被谁听到(可以在管理后台关闭或调整阈值,或改配置里的 `[sources.merge]`)。
- **语音对话**:对 ESP32 设备说「小智……」,记忆 Agent 用语音回答。
- **按意思检索**:关键词检索加本地多语种向量模型(约 220MB,50 多种语言),两路结果用 RRF 合并。搜 "budget" 能找到说「预算」的交谈。不发送到云端。
- **记忆可以改正**:在管理后台修改摘要、待办、人物和画像,或让 Agent 调用 `update_memory`。每次修改都记录谁改的、为什么改,可以恢复。之后更新画像时沿用你的更正。
- **记录在 AI 客户端里做的事**:Agent 用 `log_activity` 写下活动(做了什么、在哪里接着做、下一步),之后用 `find_activity` 和 `get_timeline` 找回来。
- **默认遗忘**:录音原件默认保留 24 小时，标记保存的录音除外。
- **后台运行**:`locket service install`(或管理后台里的开关)让 Locket 登录后在后台运行,没有终端窗口,异常退出时自动重启。

图片和视频已规划,管理后台里显示「暂未开放」。

## 快速开始(不需要硬件)

### 一行命令安装

macOS 或 Linux,在终端里运行:

```bash
curl -LsSf https://raw.githubusercontent.com/gyf2026/locket/main/install.sh | sh
```

Windows,在 PowerShell 里运行:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/gyf2026/locket/main/install.ps1 | iex"
```

脚本会按需安装 [uv](https://docs.astral.sh/uv/)(它会带上 Python 3.12),把 Locket 下载到 `~/Locket`(不需要 git),安装依赖,问你要不要登录后自动在后台运行,然后启动并打开管理后台。中文系统会问是否用国内镜像下载模型。再次运行就是升级,数据、配置和密钥都会保留。想装到别处,设置 `LOCKET_HOME`。

以后要改成后台运行:`uv run locket service install`(登录后自动运行)和 `uv run locket service start`;另有 `stop`、`status`、`uninstall`。管理后台「隐私与通用」页也有这个开关。

### 手动安装(git)

需要安装 [git](https://git-scm.com/downloads) 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。uv 会自动安装 Python 3.12 和全部依赖,不需要别的。

#### macOS

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh     # 安装 uv(装完新开一个终端)
git clone https://github.com/gyf2026/locket.git
cd locket/server
uv sync
uv run locket demo      # 样例对话 -> 本地转写 -> 整理 -> 另一个进程作为 Agent 通过 MCP 读取
uv run locket serve     # 用电脑麦克风记录,并自动打开管理后台
```

macOS 第一次会请求麦克风权限,给你用的终端程序点允许。

#### Windows(PowerShell)

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"   # 安装 uv(装完新开一个终端)
git clone https://github.com/gyf2026/locket.git
cd locket\server
uv sync
uv run locket demo
uv run locket serve
```

如果 Windows 防火墙询问 Python,勾选「专用网络」即可。录不到声音时检查「设置 → 隐私和安全性 → 麦克风」。

#### Linux

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
git clone https://github.com/gyf2026/locket.git
cd locket/server
uv sync --extra mic     # --extra mic 才包含电脑麦克风;另外需要 sudo apt install libportaudio2
uv run locket demo
uv run locket serve
```

不加 `--extra mic` 时除电脑麦克风外都能用(用手机、ESP32 或音频文件输入)。

### 接下来

- 第一次运行会下载 SenseVoiceSmall-int8 语音识别模型（约 239 MB）。**国内网络**先设置镜像:macOS/Linux 运行 `export HF_ENDPOINT=https://hf-mirror.com`,Windows 运行 `$env:HF_ENDPOINT="https://hf-mirror.com"`;之后下载其他模型时,可以在管理后台「语音识别」页切换下载源。
- `locket serve` 会在浏览器打开 **http://localhost:8765/**(中英文跟随浏览器,右上角可切换)。不想自动打开就加 `--no-browser`。
- 首页会引导你选择记忆整理用的模型(默认 GLM;也可以选 DeepSeek、OpenAI、一键登录的 OpenRouter,或全部本地运行的 Ollama),发送测试消息并确认会发送哪些数据。不配置模型时转写照常保存并可检索,演示会跳过整理这一步。
- 在「声纹」页可用麦克风录入通用样本，或选一段由某人独自发言的设备录音添加设备专用样本。随时可以在管理后台顶部暂停收音。按 Ctrl+C 停止服务。
- 想用 Docker?见下面的 [Docker](#docker) 一节(三个平台都能用,容器里没有电脑麦克风)。

### 接入 Agent

**一键接入**:在管理后台「Agent 与令牌」页选择客户端,点「创建并接入」。Locket 建好令牌,直接给出这个客户端要用的东西,令牌已经填好:

- **Kiro、Cursor、VS Code**:「添加到……」按钮,点了打开应用并请你确认。Kiro 另给一段可以粘贴到 `~/.kiro/settings/mcp.json` 的配置。
- **Claude Code、Codex**:一条命令,复制到终端运行。
- **其他客户端**:HTTP 和 stdio 两种 MCP 配置。

每份接入都附一段**推荐提示词**(中英文),按你给的权限写好,粘贴到 Agent 的规则里即可。接入可以建多份,每份单独设置:

- **权限**:读取、写入(观察、活动、修改记忆、上传音频)、删除、管理。删除和写入分开授权。
- **接入方式**:本机、局域网(`http://局域网IP:8765/mcp`)、Tailscale 私网(`https://机器名.ts.net/mcp`,只有你 tailnet 里的设备能访问)、公网(Tailscale Funnel 或你自己的 HTTPS 隧道)。页面显示哪种已经可用,其余的指向「网络接入」页。Kiro 只接受 https,所以它不能用局域网方式。

在「已有接入」里可以修改权限、重新获取(生成新令牌,旧令牌立即失效)和吊销。没有浏览器时(比如 Docker)用命令行:`docker compose exec locket locket connect add claude-code --via tailscale`,另有 `connect list`、`rotate`、`revoke`、`options`。带 `admin` 的 Agent 也可以通过 MCP(`create_connection` 等)创建接入,但权限不能超过它自己的、不能带管理权限,而且只能管理自己创建的接入。

Locket 不改其他软件的配置文件。也可以运行 `uv run locket token add claude --scope read,write`,会显示可以直接粘贴的 stdio 配置。也可以用 HTTP:`http://localhost:8765/mcp`,请求头 `Authorization: Bearer <令牌>`。

### 记录在各个 AI 客户端里做的事(Agent Skill)

[`skills/locket/SKILL.md`](skills/locket/SKILL.md) 是一个通用的 [Agent Skill](https://agentskills.io)。装上后,接入 Locket 的 Agent 会记下你完成了什么、在哪里接着做、下一步是什么(`log_activity`),也能回答「上周四我在哪做的这件事」(`find_activity`、`get_timeline`)。它不记录密钥、代码和对话原文。在仓库根目录把这个文件夹复制到客户端的 skills 目录:

| 客户端 | macOS / Linux | Windows(PowerShell) |
|---|---|---|
| Kiro | `cp -r skills/locket ~/.kiro/skills/` | `Copy-Item -Recurse skills\locket $HOME\.kiro\skills\` |
| Claude Code | `cp -r skills/locket ~/.claude/skills/` | `Copy-Item -Recurse skills\locket $HOME\.claude\skills\` |
| Codex 和其他支持 Agent Skills 的客户端 | `cp -r skills/locket ~/.agents/skills/` | `Copy-Item -Recurse skills\locket $HOME\.agents\skills\` |

skills 目录不存在时先创建。令牌需要 `read` 和 `write` 范围。活动显示在管理后台的「记忆」页,可以修改和删除。

修改记忆:Agent 发现记忆有错时用 `update_memory` 修改(需要 `write`),你也可以在「记忆」页直接修改。每次修改都记录谁改的、为什么改,可以在修改历史里恢复。

### 手机、小智和 ESP32

打开控制台的「录音与设备」：

- **添加手机**：先配置 HTTPS 接入，生成手机录音二维码，扫码后用浏览器录音。
- **添加小智**：在支持自定义 OTA 的小智固件上填入一次性配网地址。地址须在 10 分钟内首次使用；直连局域网也可用设备上的六位激活码。默认仅上传录音，开启语音查询时额外授予读取权限。
- **添加 ESP32**：使用[小智方盒 ESP32-S3 16 MB 录音固件及刷机说明](firmware/esp32s3-xingzhi-cube-1.54tft-wifi/)。刷机完成后，在这个入口生成一次性配网地址。
- **自定义音频**：通过 `/ws/audio` 发送 16 kHz、16 位、单声道 PCM，使用仅含 `write` 权限的令牌。

#### 公网访问

在运行 Locket 的电脑上用 `locket token add console-owner --scope owner` 创建管理令牌。在「录音与设备 → 网络接入 → 公网访问保护」输入令牌，启用鉴权后再开放 Funnel 或其他 HTTPS 反代。也可在配置中设置 `[access]` 下的 `require_token = true`，或设置 `LOCKET_ACCESS_REQUIRE_TOKEN=true`，然后用该令牌登录。已在用 Funnel 的实例也应开启这项保护。

公网标准 OTA 只返回通用连接配置。新设备走一次性地址，已有设备仍可用原令牌重连。保管好配网地址和管理令牌。使用 HTTPS 反代并保留代理来源头；裸 TCP 转发会让远端连接看起来像本机，不能指望它区分来源。开启令牌鉴权后，本机回环请求也必须带相应权限的令牌。

### 常用命令

```bash
uv run locket ask "我答应了 Alice 什么?"          # 自然语言检索;删除前会确认
uv run locket ingest 会议.m4a --summarize          # 处理一个音频文件
uv run locket forget --since 2026-11-30T09:00 --until 2026-11-30T10:00
uv run locket backup                               # 运行中也能做一致的数据库备份
uv run locket status
```

## Docker

安装 [Docker Desktop](https://www.docker.com/products/docker-desktop/)(macOS、Windows)或 Docker Engine(Linux),然后在仓库根目录运行:

```bash
git clone https://github.com/gyf2026/locket.git && cd locket
cp locket.env.example locket.env      # 可选(Windows:copy locket.env.example locket.env)
docker compose up -d --build
docker compose exec locket locket token add 我 --scope owner
```

打开 `http://localhost:8765/`,用这个令牌登录(宿主机的请求经过 Docker 网关,会被当作远程访问)。数据、模型和配置都在命名卷 `locket-data` 里,`docker compose down` 不会删除。容器里不能用电脑麦克风,请用手机、ESP32 或音频文件。在管理后台填写的密钥保存在卷里的 `/data/.env`(权限 600);不想让密钥进数据卷,就写在 `locket.env` 里。

### Docker 网络与设备配网

- **控制台**默认把容器的 `8765` 端口发布到宿主机的 `8765`。在宿主机打开 `http://localhost:8765/`，用上面创建的 `owner` 令牌登录。改成其他宿主机端口时，浏览器、设备和隧道都使用改后的端口。
- **局域网配网**在「录音与设备 → 网络接入 → 局域网接入」填写设备能访问的宿主机地址，例如 `http://192.168.1.20:8765`。确认宿主机防火墙允许设备访问已发布的端口。保存后进入「添加小智」或「添加 ESP32」，选择「同一局域网」并生成一次性配网地址。这里需要宿主机的局域网 IP 或可解析的主机名。
- **公网配网**先在「公网访问保护」启用令牌鉴权，或在 `locket.env` 中设置 `LOCKET_ACCESS_REQUIRE_TOKEN=true` 并重新创建容器。在宿主机配置 Tailscale Funnel 或其他 HTTPS 隧道，让它转发到 Docker 发布的宿主机端口，默认是 `http://127.0.0.1:8765`。回到「网络接入 → HTTPS 远程接入」保存公网 HTTPS 地址，再去「添加小智」或「添加 ESP32」生成一次性地址。添加手机也会使用这个 HTTPS 地址生成二维码。 Funnel 示例命令是 `tailscale funnel --bg --https=8443 http://127.0.0.1:8765`。请确认宿主机已登录 Tailscale 且有权使用 Funnel，再使用命令返回的 HTTPS 地址（含端口）。[Tailscale Funnel 命令说明](https://tailscale.com/docs/reference/tailscale-cli/funnel)
- **持久化配置**通过页面保存的地址会写入命名卷内的 `/data/locket.toml`，即时生效。也可以在 `locket.env` 设置 `LOCKET_ACCESS_DOCKER_LAN_URL` 和 `LOCKET_ACCESS_PUBLIC_URL`，再运行 `docker compose up -d` 让环境变量生效。环境变量优先于页面保存的配置。

已在 macOS(Apple 芯片)、Windows 11 原生和 Windows 11 的 Docker Desktop 上验证。

## 隐私

录音和转写默认都在你的电脑上完成。记忆整理使用你选的服务商;选云端服务商时,你要先确认转写文本、摘要和画像会发送到哪个服务商。管理后台随时显示哪些在本地、哪些在云端。录音原件默认保留 24 小时，可在「隐私与通用」里调整。声纹只存本机。设备可能录到周围的人,请告知他们,并在需要时暂停。详见 [docs/PRIVACY.zh-CN.md](docs/PRIVACY.zh-CN.md)。

在「系统 → 导入与导出」可以分别迁移记忆与转写、声纹样本及系统配置。记忆可按日期导出。档案使用 UTF-8 JSON，可在 Windows、macOS 与 Linux 之间导入。档案包含敏感内容，应妥善保管。API 密钥、令牌、原始录音、模型文件及本机路径需单独处理。

在「记忆」页点击一条记忆的「纠正」，用一句话指出哪里有误。记忆整理模型会更正内容，并从有依据的改动中学习以后可用的姓名、地名或术语。原始转写可用于核对，更正可在修改历史里撤回。

## 路线图

Locket 既是耳朵也是大脑:采集现实中发生的事,自己就是完整的记忆中心。接下来:

- **同步到你已经在用的记忆中心**:把 Locket 的记忆(和删除)同步到 Basic Memory、Graphiti 或 OpenMemory。
- **更多的耳朵**:图片和视频;Omi 等其他开源采集设备。
- **云端助手**:通过 HTTPS 隧道和 OAuth 接入 Amazon Quick 等托管助手。

## 许可证

MIT

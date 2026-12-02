# Locket

**给所有 AI Agent 共用的本地记忆。**

Locket 听取你的日常(电脑麦克风、手机,或一块 ESP32 小设备),在**你自己的电脑上**转写,整理成记忆:摘要、带决定和待办的交谈记录、主题、人物和长期画像。任何 Agent(Kiro、Claude、Cursor 或你自己写的)通过 **MCP** 读取和写入这些记忆。换一个助手,不用从头交代背景。

[English](README.md) · [架构](docs/ARCHITECTURE.md) · [隐私说明](docs/PRIVACY.zh-CN.md) · [Kiro 使用说明](docs/KIRO.md)

| 首次配置 | 一天的记忆 |
|---|---|
| ![管理后台:选择服务商](docs/images/console-overview.png) | ![记忆:摘要、待办、主题和人物](docs/images/console-memories.png) |

## 功能

- **采集**:电脑麦克风(macOS、Windows 默认开启)、手机浏览器、运行[小智](https://github.com/78/xiaozhi-esp32)官方固件(不修改)的 ESP32 设备、音频文件。
- **本地转写**:faster-whisper,自动识别中文、英文和其他主要语种。可选云端 ASR。
- **分清我和他人**:录入一次自己的声音,之后每句话标注「我」或「他人」。声纹只存在本机。
- **整理记忆**:用你选的大模型。内置智谱 GLM、DeepSeek、OpenAI、OpenRouter(API Key 或一键登录),也可以用 Ollama 本地模型。
- **MCP 接口**(stdio 和 Streamable HTTP):最近上下文,按关键词、主题、人物、日期检索,交谈原文,画像,Agent 写回的观察。每个 Agent 一个令牌,带 `read`、`write`、`admin` 范围。
- **管理后台** `http://localhost:8765/`:配置模型、暂停收音、管理设备、令牌、手机接入,浏览和删除记忆。带 `admin` 范围的 Agent 可以通过 MCP 做日常管理(「暂停录音」「换成 DeepSeek」)。
- **语音对话**:对 ESP32 设备说「小智……」,记忆 Agent 用语音回答。
- **默认遗忘**:录音原件 24 小时后自动删除,除非你标记保存。

图片和视频已规划,管理后台里显示「暂未开放」。

## 快速开始(不需要硬件)

需要安装 [uv](https://docs.astral.sh/uv/getting-started/installation/)(它会自动安装 Python 3.12)。

```bash
git clone <仓库地址> locket && cd locket/server
uv sync
uv run locket demo          # 样例音频 -> 本地转写 -> 整理 -> 另一个进程作为 Agent 通过 MCP 查到
```

第一次运行会下载 Whisper `small` 模型(约 460MB)。国内网络先设置 `HF_ENDPOINT=https://hf-mirror.com`。

正式使用:

```bash
uv run locket serve         # 开始用电脑麦克风记录
```

打开 **http://localhost:8765/**。首页会引导你选择记忆整理用的服务商(默认 GLM)、粘贴 API Key 或登录 OpenRouter、发送测试消息、勾选隐私确认。想全部留在本机就选 Ollama。不配置模型时,转写照常保存并可检索。

macOS 第一次会请求麦克风权限。随时可以在管理后台顶部暂停收音。

### 接入 Agent

在管理后台「Agent 与令牌」页创建令牌,或运行 `uv run locket token add claude --scope read,write`,会显示可以直接粘贴的 MCP 配置。也可以用 HTTP:`http://localhost:8765/mcp`,请求头 `Authorization: Bearer <令牌>`。

### 手机和 ESP32

在管理后台「网络接入」页:

- **手机**:开启 Tailscale Serve(只有你 tailnet 里的设备能访问)或 Funnel(公网,需确认),或填写你自己的 HTTPS 隧道地址;点「添加手机」,手机扫码即可录音。手机浏览器只允许在 HTTPS 下录音。
- **ESP32 / 小智设备**:打开「允许局域网设备接入」,点「重启服务」,按页面列出的地址配置设备。小智设备首次连接时屏幕显示 6 位激活码,在「设备」页输入。其他设备可以向 `ws://<IP>:8765/ws/audio` 发送 16kHz、16bit、单声道 PCM。

所有不是从本机直接发来的请求都需要令牌。

### 常用命令

```bash
uv run locket ask "我答应了 Alice 什么?"          # 自然语言检索;删除前会确认
uv run locket ingest 会议.m4a --summarize          # 处理一个音频文件
uv run locket voice enroll                         # 录入约 15 秒自己的声音
uv run locket forget --since 2026-11-30T09:00 --until 2026-11-30T10:00
uv run locket backup                               # 运行中也能做一致的数据库备份
uv run locket status
```

## Docker

```bash
cp locket.env.example locket.env      # 可选
docker compose up -d --build
docker compose exec locket locket token add 我 --scope owner
```

打开 `http://localhost:8765/`,用这个令牌登录(宿主机的请求经过 Docker 网关,会被当作远程访问)。数据、模型和配置都在命名卷 `locket-data` 里,`docker compose down` 不会删除。容器里不能用电脑麦克风,请用手机、ESP32 或音频文件。在管理后台填写的密钥保存在卷里的 `/data/.env`(权限 600);不想让密钥进数据卷,就写在 `locket.env` 里。

已在 macOS(Apple 芯片)、Windows 11 原生和 Windows 11 的 Docker Desktop 上验证。

## 隐私

录音和转写默认都在你的电脑上完成。记忆整理使用你选的服务商;选云端服务商时,你要先确认转写文本、摘要和画像会发送到哪个服务商。管理后台随时显示哪些在本地、哪些在云端。录音原件 24 小时后删除。声纹只存本机。设备可能录到周围的人,请告知他们,并在需要时暂停。详见 [docs/PRIVACY.zh-CN.md](docs/PRIVACY.zh-CN.md)。

## 路线图

Locket 既是耳朵也是大脑:采集现实中发生的事,自己就是完整的记忆中心。接下来:

- **记录在各个 AI 客户端里做的事**:一个通用的 Agent Skill(`SKILL.md`)加 MCP 工具,让 Claude Code、Codex、Cursor、Hermes、OpenClaw 等记下你做了什么、在哪里做的,之后可以问「上周四我在哪做的这件事」,接着做。
- **同步到你已经在用的记忆中心**:把 Locket 的记忆(和删除)同步到 Basic Memory、Graphiti 或 OpenMemory。
- **更多的耳朵**:图片和视频;Omi 等其他开源采集设备。
- **云端助手**:通过 HTTPS 隧道和 OAuth 接入 Amazon Quick 等托管助手。

## 许可证

MIT

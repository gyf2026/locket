# 演示视频脚本(3 分钟以内)

目标:评委看完知道 Locket 解决什么问题、没有硬件也能跑、隐私怎么处理、Kiro 怎么用的。旁白给中英两版,按提交语言选一版;画面里的字幕用英文。

总时长控制在 2 分 45 秒左右,留出余量。

## 录制前准备

- 用真实的一天或提前录好的对话生成一些记忆(至少一条「交谈」记忆,带决定和待办)。不要出现真实的密钥、Tailscale 域名和他人的隐私内容。
- 管理后台已配置好记忆整理模型;Kiro 已通过 MCP 接入 Locket(`.kiro/settings/mcp.json`,令牌不要出现在画面里)。
- 准备好小智设备(如果真机联调完成);否则这一段换成手机录音。
- 浏览器缩放 125%,终端字号放大。

## 分镜

| 时间 | 画面 | 旁白(中文) | Narration (English) |
|---|---|---|---|
| 0:00–0:15 | 标题卡:Locket · One local memory for all your AI agents。切到桌上的小智设备、电脑、手机。 | 每换一个 AI 助手,都要重新交代一遍自己是谁、在忙什么。Locket 让所有 Agent 共用一份记忆,而且这份记忆在你自己的电脑上。 | Every new AI assistant starts from zero. Locket gives all your agents one shared memory, and it lives on your own computer. |
| 0:15–0:40 | 终端:`uv sync`、`uv run locket serve`。浏览器打开管理后台,首次向导:选 GLM、粘贴 Key、点测试、勾选隐私确认。 | 装好之后一条命令启动,电脑麦克风开始记录。第一次打开管理后台,选一个整理记忆用的模型,可以是云端的 GLM、DeepSeek、OpenRouter,也可以是本地的 Ollama。用云端之前,它会明确告诉你什么数据会发给谁。 | One command starts it, and your laptop mic becomes the input. The first screen picks the model that organizes memories: GLM, DeepSeek, OpenRouter, or a local Ollama model. Before anything goes to the cloud, it tells you exactly what is sent and where. |
| 0:40–1:05 | 对着电脑和另一个人说一段话(约 15 秒,含一个决定、一个待办)。切到「记忆」页:交谈记忆出现,显示决定、我的待办、对方答应;点「原文」看到「我 / 他人」标注。 | 语音在本机转写。录过声纹之后,它能分清哪句是我说的、哪句是别人说的。一段交谈会被整理成一条记忆:做了什么决定,我要做什么,对方答应了什么。 | Speech is transcribed locally. With a voiceprint, it knows which lines are mine and which are someone else's. A conversation becomes one memory: decisions, my to-dos, and what the other person promised. |
| 1:05–1:35 | 切到 Kiro 对话:「我今天下午和设计团队定了什么?」Kiro 调用 `search_memory`、`get_conversation`,回答并标明时间。再说「帮我暂停录音」,Kiro 调用 `pause_listening`,管理后台顶部变成「已暂停收音」。 | 任何 Agent 都能通过 MCP 读取这些记忆。这里是 Kiro。它不仅能查记忆,还能在我允许的范围内管理 Locket,比如暂停录音。填写密钥、开放网络这些事,只有我本人能在管理后台做。 | Any agent reads these memories over MCP. Here it's Kiro. With an admin token it can also manage Locket, like pausing the mic. Keys and network access stay owner-only. |
| 1:35–2:00 | 小智设备:说「小智,我明天要做什么?」屏幕显示问题和回答,设备朗读。(没有真机时:「网络接入」页开启 Tailscale Serve → 添加手机 → 手机扫码录音。) | 硬件是可选的。这块 ESP32 跑的是开源的小智官方固件,一行没改,Locket 在服务端实现了它的协议。对它说「小智」开头的话,记忆 Agent 会用语音回答。 | Hardware is optional. This ESP32 runs the unmodified open-source xiaozhi firmware; Locket speaks its protocol on the server. Start with the wake word and the memory agent answers out loud. |
| 2:00–2:15 | 「隐私与通用」页:本地/云端一览、录音保留 24 小时。「记忆」页点删除。 | 录音 24 小时后自动删除,转写和记忆随时可以删。声纹只存在本机。 | Raw audio is deleted after 24 hours. Transcripts and memories can be removed anytime. The voiceprint never leaves the machine. |
| 2:15–2:40 | 快速切换:`.kiro/specs` 的 requirements、design、tasks(勾选的复选框);`.kiro/hooks` 的设计同步 hook 触发后补任务的对话;Windows、Docker 测试结果。 | 整个项目用 Kiro 的 spec 驱动开发:先写需求和设计,再按任务清单写测试和代码。一个 hook 在每次改设计后自动核对任务清单。Kiro 还通过 SSH 在 Windows 和 Docker 上跑了完整测试,发现并修了只在那些平台上出现的问题。 | We built it spec-first with Kiro: requirements, design, then tests and code task by task. A hook checks the task list whenever the design changes. Kiro also ran the full suite on Windows and Docker over SSH and fixed bugs that only showed up there. |
| 2:40–2:50 | 结尾卡:仓库地址、MIT、`uv run locket demo`。 | 没有硬件,一条命令也能体验完整流程。 | No hardware? `locket demo` runs the whole flow with one command. |

## 备用镜头

- 管理后台「网络接入」页:Tailscale 只增删自己的端口,不动已有配置。
- 终端 `uv run pytest`:约 390 个测试 13 秒跑完。
- `locket demo` 的完整输出(中英混合样例音频)。

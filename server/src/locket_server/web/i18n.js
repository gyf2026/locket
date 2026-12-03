// Locket 界面语言:中文和英文。默认跟随浏览器语言,可以在页面右上角切换。
// UI 的中文原文就是键;BACKEND 和 PATTERNS 翻译服务端返回的说明和错误。没有翻译的内容原样显示。
// 这个文件的词典由脚本生成后人工校对,新增界面文字时在 UI 里补一行。
"use strict";

const LANG_KEY = "locket-lang";
const LANG = (() => {
  const saved = localStorage.getItem(LANG_KEY);
  if (saved === "zh" || saved === "en") return saved;
  return (navigator.language || "").toLowerCase().startsWith("zh") ? "zh" : "en";
})();

const UI = {
 "正在记录": "Recording",
 "已暂停": "Paused",
 "已关闭": "Off",
 "不可用": "Unavailable",
 "不使用": "Not used",
 "正在打开": "Starting",
 "服务未运行": "Service not running",
 "本地": "Local",
 "云端": "Cloud",
 "未启用": "Not set up",
 "。可以在「网络接入」页或概览页点「重启服务」。": ". Use “Restart service” on the Network access page or the Overview page.",
 "需要令牌": "Token required",
 "这个请求不是从本机直接发来的(其他设备、HTTPS 隧道或 Docker),需要令牌。": "This request doesn't come directly from this computer (another device, an HTTPS tunnel, or Docker), so a token is required.",
 "完整管理(填写密钥、确认云端服务、创建令牌):在电脑上运行 ": "Full admin (keys, cloud consent, tokens): on the computer run ",
 "locket token add 我 --scope owner": "locket token add me --scope owner",
 ",Docker 里运行 ": ", or in Docker run ",
 "docker compose exec locket locket token add 我 --scope owner": "docker compose exec locket locket token add me --scope owner",
 "只做日常管理(暂停收音、切换模型):用 ": "Day-to-day only (pause, switch models): use a token with ",
 " 的令牌。": ".",
 "令牌只保存在这个浏览器标签页里,关闭后失效。": "The token is kept in this browser tab only and is gone when you close it.",
 "进入": "Enter",
 "服务没有运行。在电脑上运行 locket serve 启动。": "The service isn't running. Start it with locket serve on the computer.",
 "以下修改需要重启服务才会生效:": "These changes take effect after a restart: ",
 "已暂停收音": "Listening paused",
 "暂停收音": "Pause listening",
 "已恢复收音": "Listening resumed",
 "恢复收音": "Resume listening",
 "电脑麦克风": "Laptop mic",
 "语音识别": "Speech recognition",
 "记忆整理": "Memory organizer",
 "说话人": "Speakers",
 "服务": "Service",
 "状态": "Status",
 "运行中": "Running",
 "未运行": "Stopped",
 "启动于": "Started",
 "版本": "Version",
 "时区": "Time zone",
 "数据": "Data",
 "转写分段": "Transcript segments",
 "交谈 / 摘要": "Conversations / summaries",
 "Agent 观察": "Agent observations",
 "录音": "Audio",
 "{0} 段,{1}(保存 {2} 段)": "{0} clips, {1} ({2} kept)",
 "持久化": "Persistent",
 "是": "Yes",
 "否": "No",
 "最近": "Latest",
 "转写": "Transcript",
 "摘要": "Summary",
 "交谈": "Conversation",
 "画像": "Profile",
 "流式来源与设备": "Streaming sources and devices",
 "名称": "Name",
 "类型": "Type",
 "最近音频": "Last audio",
 "已静音": "Muted",
 "聆听中": "Listening",
 "在线": "Online",
 "离线": "Offline",
 "识别队列 {0},已处理 {1},失败 {2},无语音 {3}": "ASR queue {0}, processed {1}, failed {2}, no speech {3}",
 "概览": "Overview",
 "第一步:配置记忆整理模型": "Step 1: choose the model that organizes your memories",
 "录音在本机转写。整理成摘要、交谈记忆和画像需要一个大模型,默认推荐云端服务商。没有配置时转写仍会保存并可检索。": "Audio is transcribed on this computer. Turning transcripts into summaries, conversations and a profile needs an LLM; a cloud provider is recommended. Without one, transcripts are still saved and searchable.",
 "已保存 {0},留空则不修改": "Saved {0}; leave empty to keep it",
 "粘贴 API Key": "Paste API key",
 "先点「读取模型列表」": "Click “Load models” first",
 "或直接输入模型名": "or type a model name",
 "读取中…": "Loading…",
 "找到 {0} 个模型": "Found {0} models",
 ",推荐 {0}": ", suggested {0}",
 "测试中…": "Testing…",
 "测试成功,模型回复:": "Test passed. Model replied: ",
 "已保存,马上生效": "Saved and active",
 "OpenAI 兼容地址": "OpenAI-compatible URL",
 " · 已有密钥": " · key saved",
 " · 已确认": " · confirmed",
 "地址:": "URL: ",
 "需要先在电脑上安装并运行 Ollama,并拉取一个模型(例如 ollama pull qwen3:4b)。": "Install and run Ollama on this computer first, and pull a model (for example: ollama pull qwen3:4b).",
 "下载 Ollama": "Download Ollama",
 "(可选)": " (optional)",
 "去获取密钥": "Get an API key",
 "用 OpenRouter 账号登录(自动取得密钥)": "Log in with OpenRouter (gets a key automatically)",
 "用令牌访问时不能使用 OpenRouter 登录(Docker 也是这种情况),请在 openrouter.ai 创建 API Key 后粘贴到上面。": "OpenRouter login isn't available when you sign in with a token (also the case with Docker). Create an API key at openrouter.ai and paste it above.",
 "读取模型列表": "Load models",
 "我了解:启用后,转写文本、摘要和画像会发送到 {0}({1}),用于整理记忆和回答问题。录音本身不会发送。": "I understand: transcripts, summaries and my profile will be sent to {0} ({1}) to organize memories and answer questions. Audio is not sent.",
 "发送测试消息": "Send test message",
 "保存并启用": "Save and enable",
 "OpenRouter 登录成功,密钥已保存。请选择模型、测试并保存。": "OpenRouter login worked and the key is saved. Pick a model, test it, and save.",
 "当前": "Current",
 "服务商": "Provider",
 "自定义": "Custom",
 "模型": "Model",
 "位置": "Where",
 "密钥": "Key",
 "无": "None",
 "还没有配置。没有模型时转写照常保存,但不会整理成摘要和交谈记忆。": "Not set up yet. Without a model, transcripts are still saved but not organized into summaries and conversations.",
 "关闭记忆整理?转写会继续保存。": "Turn off the memory organizer? Transcripts will keep being saved.",
 "关闭记忆整理": "Turn off memory organizer",
 "快速切换": "Quick switch",
 "这些服务商已经确认过隐私并保存了密钥,Agent 也可以通过 MCP 的 use_llm 在它们之间切换。": "These providers are already confirmed and have keys. Agents can also switch between them with the MCP tool use_llm.",
 "已切换到 ": "Switched to ",
 "配置服务商": "Set up a provider",
 "留空自动识别,如 zh、en": "Empty = auto-detect, e.g. zh, en",
 "自定义时填写 https://…/v1": "For custom only: https://…/v1",
 "已保存 {0}": "Saved {0}",
 "本地模型(默认,录音不离开电脑)": "Local model (default, audio never leaves this computer)",
 "模型越大越准、越慢。首次使用某个模型时会下载(small 约 460MB)。": "Bigger models are more accurate and slower. A model is downloaded the first time it's used (small is about 460 MB).",
 "语言": "Language",
 "已切换到本地识别": "Switched to local recognition",
 "保存": "Save",
 "切换到本地识别": "Switch to local recognition",
 "云端识别(可选)": "Cloud recognition (optional)",
 "Base URL(自定义时)": "Base URL (custom only)",
 "我了解:启用后,录音会上传到这个服务商做识别。": "I understand: audio will be uploaded to this provider for recognition.",
 "已启用云端识别": "Cloud recognition enabled",
 "保存并启用云端识别": "Save and enable cloud recognition",
 "已切换到云端识别": "Switched to cloud recognition",
 "切回已配置的云端识别": "Switch back to the configured cloud recognition",
 "系统默认输入设备": "System default input",
 "(默认)": " (default)",
 "可用": "Available",
 "暂未开放": "Coming soon",
 "输入源": "Inputs",
 "电脑麦克风(主要输入)": "Laptop microphone (main input)",
 "在容器里运行时无法使用电脑麦克风,请用流式接入或音频文件。": "The laptop mic isn't available inside a container. Use streaming input or audio files.",
 "说明": "Details",
 "已打开麦克风": "Microphone on",
 "已关闭麦克风": "Microphone off",
 "启用电脑麦克风(写入配置,下次启动仍然有效)": "Use the laptop microphone (saved to config, still on after restart)",
 "已切换输入设备": "Input device switched",
 "使用这个设备": "Use this device",
 "已恢复": "Resumed",
 "暂停会关闭音频流,系统的麦克风指示灯随之熄灭;服务重启后按配置恢复。macOS 第一次使用时会请求麦克风权限。": "Pausing closes the audio stream, so the system mic indicator turns off; after a restart the config applies again. macOS asks for microphone permission the first time.",
 "流式接入(ESP32、手机)": "Streaming input (ESP32, phone)",
 "已保存": "Saved",
 "接受流式音频连接": "Accept streaming audio connections",
 "ESP32 或其他设备": "ESP32 or other devices",
 "WebSocket 发送 16kHz、16bit、单声道 PCM。首条消息 {\"type\":\"hello\",\"token\":\"…\"},或用 Authorization: Bearer 请求头。令牌需要 write 范围,在「Agent 与令牌」页创建。": "Send 16 kHz 16-bit mono PCM over WebSocket. First message {\"type\":\"hello\",\"token\":\"…\"}, or use an Authorization: Bearer header. The token needs write scope; create it on the Agents & tokens page.",
 "<电脑的局域网 IP>": "<computer's LAN IP>",
 "局域网设备要先在 ": "LAN devices need “Allow LAN devices” turned on in ",
 "网络接入": "Network access",
 " 页打开「允许局域网设备接入」,那里会列出完整地址。": " first; the full addresses are listed there.",
 "手机": "Phone",
 "手机浏览器只在 HTTPS 下允许录音。在 ": "Mobile browsers only allow recording over HTTPS. Turn on HTTPS access in ",
 " 页开启 HTTPS 访问,再点「添加手机」,用手机扫二维码即可。": ", then click “Add phone” and scan the QR code.",
 "小智设备": "xiaozhi device",
 "设备配网时把 OTA 地址填成 http://<电脑的局域网 IP>:<端口>{0},然后在「设备」页输入屏幕上的激活码。唤起词:{1}": "When setting up Wi-Fi on the device, set the OTA URL to http://<computer's LAN IP>:<port>{0}, then enter the code shown on its screen on the Devices page. Wake words: {1}",
 "小智设备接入已关闭。": "xiaozhi device access is off.",
 "重启服务": "Restart service",
 "重启服务?正在录的一段音频会先转写保存,大约需要几秒。": "Restart the service? The clip being recorded is transcribed and saved first. Takes a few seconds.",
 "局域网接入(ESP32、小智设备)": "LAN access (ESP32, xiaozhi devices)",
 "容器里监听地址固定为 0.0.0.0,局域网设备可以直接访问宿主机的端口。": "In a container the listen address is fixed to 0.0.0.0, so LAN devices can reach the host's port directly.",
 "监听地址被环境变量 LOCKET_SERVER_HOST 固定,这里不能修改。": "The listen address is fixed by the LOCKET_SERVER_HOST environment variable and can't be changed here.",
 "允许局域网设备接入(监听 0.0.0.0)。所有非本机请求仍然需要令牌。改完需要重启服务。": "Allow LAN devices (listen on 0.0.0.0). Every request not from this computer still needs a token. Requires a restart.",
 "本机地址": "This computer",
 "流式音频(ESP32)": "Streaming audio (ESP32)",
 "小智设备 OTA 地址": "xiaozhi OTA URL",
 "没有检测到局域网地址。": "No LAN address found.",
 "打开后这里会列出 ESP32 和小智设备要填的地址。": "Once on, the addresses for ESP32 and xiaozhi devices are listed here.",
 "第一次打开时,Windows 和 macOS 可能弹出防火墙提示,请选择允许(专用网络)。": "The first time, Windows or macOS may show a firewall prompt; allow it (private networks).",
 "容器里不能控制 Tailscale。请在宿主机上运行 tailscale serve,或用下面的「其他隧道」。": "Tailscale can't be controlled from a container. Run tailscale serve on the host, or use “Other tunnels” below.",
 "没有检测到 Tailscale。": "Tailscale not found. ",
 "下载 Tailscale": "Download Tailscale",
 ",登录后刷新这个页面。": ", log in, then reload this page.",
 "Tailscale 没有运行或没有登录。请先打开 Tailscale。": "Tailscale isn't running or isn't logged in. Open Tailscale first.",
 "未开启": "Off",
 "已开启(只有你的 tailnet 设备能访问)": "On (only devices in your tailnet)",
 "已开启 Funnel(公网可以访问)": "Funnel on (reachable from the internet)",
 "设备": "Device",
 "地址": "Address",
 "已开启": "On",
 "Locket 使用 Tailscale 的 HTTPS 端口 {0}。": "Locket uses Tailscale HTTPS port {0}.",
 "Locket 会选一个没有被占用的 HTTPS 端口(优先 8443),不会改动你已有的 Tailscale Serve 和 Funnel 配置。": "Locket picks a free HTTPS port (8443 first) and never changes your existing Tailscale Serve or Funnel entries.",
 "开启 Serve(推荐)": "Turn on Serve (recommended)",
 "关闭": "Turn off",
 "Serve:手机安装 Tailscale 并登录同一个账号后即可访问,外人访问不到。": "Serve: install Tailscale on the phone and log in with the same account. Nobody else can reach it.",
 "公网访问(Funnel)": "Public access (Funnel)",
 "我了解:开启后任何人都能访问这个地址(所有请求仍然需要令牌)。适合手机没有安装 Tailscale 的情况。": "I understand: anyone can reach this address once it's on (every request still needs a token). Useful when the phone doesn't have Tailscale.",
 "Funnel 只能用 8443、10000、443 端口,它们都已经被别的服务使用。": "Funnel only works on ports 8443, 10000 and 443, and they're all used by other services.",
 "开启 Funnel": "Turn on Funnel",
 "这台设备没有 Funnel 权限。需要时在 Tailscale 管理后台的访问策略里允许 funnel。": "This device has no Funnel permission. Allow funnel in your Tailscale access policy if you need it.",
 "HTTPS 访问(手机、外网)": "HTTPS access (phone, outside your network)",
 "手机浏览器只在 HTTPS 下允许录音;设备在外面时也要通过 HTTPS 隧道接入。": "Mobile browsers only allow recording over HTTPS, and devices outside your network also connect through an HTTPS tunnel.",
 "其他隧道(Cloudflare Tunnel 等)": "Other tunnels (Cloudflare Tunnel, etc.)",
 "隧道转发到 http://127.0.0.1:": "Point the tunnel at http://127.0.0.1:",
 ",把它的公网地址填在这里,用于生成手机链接。": " and enter its public URL here; it's used for phone links.",
 "名称,如 iphone": "Name, e.g. iphone",
 "添加手机": "Add phone",
 "生成一个只能上传音频的令牌和录音链接。用手机扫描二维码,在浏览器里打开即可录音。": "Creates an upload-only token and a recording link. Scan the QR code with your phone and open it in the browser to record.",
 "手机录音二维码": "Phone recording QR code",
 "或在手机上打开:": "Or open on the phone:",
 "链接里含有令牌 {0},只显示这一次,不要发给别人。不用时在「Agent 与令牌」页吊销。": "The link contains the token {0}. It's shown only once; don't share it. Revoke it on the Agents & tokens page when you're done.",
 "生成二维码": "Create QR code",
 "先开启上面的 Tailscale 访问,或填写其他隧道的公网地址。": "Turn on Tailscale access above, or enter another tunnel's public URL.",
 "关键词": "Keyword",
 "加载中…": "Loading…",
 "记忆": "Memories",
 "检索": "Search",
 "主题": "Topics",
 "人物": "People",
 "「{0}」的结果": "Results for “{0}”",
 "{0} 的记忆": "Memories about {0}",
 "没有找到。": "Nothing found.",
 "{0}:交谈 {1},摘要 {2},观察 {3}": "{0}: {1} conversations, {2} summaries, {3} observations",
 ";我说了 {0} 句,他人 {1} 句": "; I said {0} lines, others {1}",
 "查看当天的原始转写": "Show this day's raw transcript",
 "这一天还没有整理好的记忆。转写会在对话结束几分钟后整理。": "No organized memories for this day yet. Transcripts are organized a few minutes after a conversation ends.",
 "我": "Me",
 "他人": "Other",
 "原文": "Transcript",
 "已保存录音,不会被自动删除": "Audio kept; it won't be deleted automatically",
 "保存录音": "Keep audio",
 "删除这条记忆?不可恢复。": "Delete this memory? This can't be undone.",
 "已删除": "Deleted",
 "删除": "Delete",
 "观察": "Observation",
 "原始转写已被删除。": "The raw transcript has been deleted.",
 "原始转写({0} 句)": "Raw transcript ({0} lines)",
 "没有转写。": "No transcript.",
 "删除这一天的全部记录": "Delete everything from this day",
 "将删除 {0} 条转写、{1} 条记忆、{2} 段录音,不可恢复。确定?": "This deletes {0} transcript lines, {1} memories and {2} audio clips. It can't be undone. Continue?",
 "名称,如 claude、cursor、phone": "Name, e.g. claude, cursor, phone",
 "读取记忆": "Read memories",
 "写入观察、上传音频": "Write observations, upload audio",
 "管理 Locket": "Manage Locket",
 "Agent 与令牌": "Agents & tokens",
 "新建令牌": "New token",
 "每个 Agent 或设备用一个令牌。admin 范围允许 Agent 暂停收音、切换模型、确认设备;填写密钥和创建令牌始终只能在这里由你完成。": "One token per agent or device. The admin scope lets an agent pause listening, switch models and approve devices; entering keys and creating tokens always stays here, with you.",
 "令牌只显示这一次,请复制保存:": "The token is shown only once. Copy it now:",
 "本机 Agent(stdio)的 MCP 配置:": "MCP config for a local agent (stdio):",
 "HTTP 模式:{0},请求头 Authorization: Bearer <令牌>。管理工具在 HTTP 模式下立即生效。": "HTTP mode: {0} with header Authorization: Bearer <token>. Admin tools take effect immediately over HTTP.",
 "创建": "Create",
 "已有令牌": "Tokens",
 "最近的管理操作": "Recent admin actions",
 "时间": "Time",
 "操作者": "By",
 "操作": "Action",
 "内容": "Details",
 "还没有记录。": "Nothing yet.",
 "范围": "Scopes",
 "创建于": "Created",
 "已吊销": "Revoked",
 "吊销 {0}?使用它的 Agent 或设备会立刻失去访问权限。": "Revoke {0}? Any agent or device using it loses access immediately.",
 "吊销": "Revoke",
 "还没有令牌。": "No tokens yet.",
 "6 位激活码": "6-digit code",
 "确认新设备": "Approve a new device",
 "小智设备第一次连上 Locket 时,屏幕会显示并朗读 6 位激活码。输入后设备才能上传音频。": "The first time a xiaozhi device connects to Locket, its screen shows and reads out a 6-digit code. Enter it here before the device can upload audio.",
 "设备已确认": "Device approved",
 "确认": "Approve",
 "设备列表": "Devices",
 "最近在线": "Last seen",
 "已确认": "Approved",
 "待确认": "Pending",
 "移除 {0}?设备需要重新配对。": "Remove {0}? The device will have to pair again.",
 "已移除": "Removed",
 "移除": "Remove",
 "还没有设备。": "No devices yet.",
 "声纹": "Voiceprint",
 "已录入": "Enrolled",
 "未录入": "Not enrolled",
 "录入于": "Enrolled at",
 "判断阈值": "Threshold",
 "录入自己的声音后,每句转写会标注「我」或「他人」,有他人说话的录音整理成交谈记忆。声纹只保存在本机数据库,不会发给任何服务。": "With your voice enrolled, every transcript line is labeled “me” or “other”, and recordings where others speak become conversations. The voiceprint stays in the local database and is never sent anywhere.",
 "录入:在电脑终端运行 ": "To enroll, run ",
 ",对着麦克风说 15 秒左右。用 ": " in a terminal and speak for about 15 seconds. Calibrate the threshold with ",
 " 校准阈值。": ".",
 "删除声纹?之后不再区分「我」和「他人」。": "Delete the voiceprint? Lines will no longer be labeled “me” or “other”.",
 "已删除声纹": "Voiceprint deleted",
 "删除声纹": "Delete voiceprint",
 "留空使用系统时区,如 Asia/Shanghai": "Empty = system time zone, e.g. Asia/Shanghai",
 "本地 {0}": "Local {0}",
 "云端 {0}:转写文本、摘要和画像会发送到这里": "Cloud {0}: transcripts, summaries and profile are sent here",
 "本地 faster-whisper,录音不离开电脑": "Local faster-whisper; audio never leaves this computer",
 "云端 {0}:录音会上传到这里": "Cloud {0}: audio is uploaded here",
 "隐私与通用": "Privacy & settings",
 "数据去哪里": "Where your data goes",
 "语音合成": "Speech synthesis",
 "云端 {0}": "Cloud {0}",
 "已录入,只存本机": "Enrolled, stored on this computer only",
 "数据目录": "Data folder",
 "配置文件": "Config file",
 "录音原件按下面的时长自动删除,除非你在记忆页标记保存。转写和摘要保留到你删除为止。": "Raw audio is deleted after the time below unless you keep it on the Memories page. Transcripts and summaries stay until you delete them.",
 "以下配置被环境变量覆盖,在这里修改不会生效:": "These settings are overridden by environment variables; changing them here has no effect: ",
 "通用": "General",
 "整理间隔(分钟)": "Organize every (minutes)",
 "录音保留(小时)": "Keep audio for (hours)",
 "出错了": "Something went wrong",
 "● 正在记录": "● Recording",
 "无法连接": "Can't connect",
 "继续": "Continue",
 "暂停": "Pause",
 "令牌无效": "Invalid token",
 "令牌没有 write 权限": "The token has no write scope",
 "电脑上关闭了流式接入": "Streaming input is turned off on the computer",
 "连接失败({0})": "Connection failed ({0})",
 "请先填写令牌。": "Enter a token first.",
 "连接中…": "Connecting…",
 "未开始": "Not started",
 "没有麦克风权限,请在浏览器设置里允许。": "No microphone permission. Allow it in the browser settings.",
 "● 正在录音": "● Recording",
 "已连接,来源名称 {0}。": "Connected as {0}.",
 "已结束": "Finished",
 "录音已结束,电脑会转写最后一段。": "Recording finished. The computer will transcribe the last part.",
 "连接断开,重连中…": "Disconnected, reconnecting…",
 "已从链接读取令牌,点「开始录音」即可。": "Token read from the link. Tap “Start recording”.",
 "已保存。以下项需要重启服务才会生效:": "Saved. These take effect after a restart: ",
 "、": ", ",
 "正在重启…": "Restarting…",
 "服务已重启": "Service restarted",
 "等了 60 秒服务还没有恢复。如果改了端口,请用新端口打开管理后台;否则请查看终端里的错误。": "The service hasn't come back after 60 seconds. If you changed the port, open the console on the new port; otherwise check the terminal for errors.",
 "请先勾选确认": "Tick the box to confirm first",
 "决定": "Decisions",
 "我的待办": "My to-dos",
 "对方答应": "They promised",
 "你填写的地址": "the URL you entered",
 "Locket 管理后台": "Locket admin console",
 "个人记忆中心": "personal memory hub",
 "Locket 手机录音": "Locket phone recorder",
 "手机录音": "phone recorder",
 "这个页面不是通过 HTTPS 打开的,手机浏览器不允许录音。请通过你自己的 HTTPS 隧道(如 Tailscale Funnel、Cloudflare Tunnel)访问 Locket。": "This page wasn't opened over HTTPS, so the mobile browser won't allow recording. Open Locket through your own HTTPS tunnel (e.g. Tailscale Serve or Funnel, Cloudflare Tunnel).",
 "令牌(需要 write 范围,在电脑的管理后台创建)": "Token (needs write scope; create it in the admin console on your computer)",
 "设备名称": "Device name",
 "开始录音": "Start recording",
 "结束": "Stop",
 "音量": "Level",
 "录音以 16kHz 单声道发送到你的电脑,在电脑上转写和整理。暂停时手机停止使用麦克风。令牌只保存在这个浏览器标签页里。": "Audio is sent to your computer as 16 kHz mono and transcribed and organized there. Pausing stops using the phone's microphone. The token is kept in this browser tab only.",
 "今天我想先把手头的工作整理一下,然后和团队开个短会,讨论项目进度、预算和下周的安排。会后我要回几封邮件,下午去看看原型的外壳做得怎么样。晚上回家的路上,顺便买点水果和明天的早饭。": "Today I want to sort out what's on my desk first, then have a short meeting with the team about the project's progress, the budget and next week's plan. After that I'll answer a few emails and, in the afternoon, check how the prototype's case is coming along. On the way home I'll pick up some fruit and something for tomorrow's breakfast.",
 "判断为:{0}。相似度平均 {1},最低 {2},最高 {3}(阈值 {4})。": "Verdict: {0}. Similarity mean {1}, min {2}, max {3} (threshold {4}).",
 "区分「我」和「他人」": "Tell “me” from “other”",
 "声纹已录入,只保存在本机。": "Voiceprint enrolled and stored on this computer only.",
 "录 {0} 秒,看看和声纹的相似度。自己说一次,再请别人说一次:自己的应高于阈值,别人的应低于阈值。": "Record {0} seconds to see how similar it is to your voiceprint. Try once yourself and once with someone else: yours should be above the threshold, theirs below.",
 "录入声纹": "Enroll your voice",
 "重新录入声纹": "Re-enroll your voice",
 "用平常的语气连续说 {0} 秒左右,可以读下面这段话。周围尽量安静,只有你一个人说话。": "Speak naturally for about {0} seconds; you can read the text below. Keep it quiet, with only you speaking.",
 "提前结束": "Stop early",
 "录音测试": "Record a test",
 "测试": "Test",
 "录音中… 还剩 {0} 秒": "Recording… {0} s left",
 "正在处理…(第一次会下载约 28MB 的声纹模型)": "Processing… (the first time downloads a ~28 MB voice model)",
 "这个浏览器不能录音。请在电脑上用 http://localhost 打开管理后台,或通过 HTTPS 访问。": "This browser can't record here. Open the console at http://localhost on the computer, or over HTTPS.",
 "当前生效:{0}": "In effect: {0}",
 "已下载": "downloaded",
 "未下载": "not downloaded",
 "在 CPU 上较慢": "slow on CPU",
 "国内镜像 {0}": "China mirror {0}",
 "Hugging Face 官方": "Hugging Face (official)",
 "这个模型还没下载,保存后会先在后台下载 {0},下载完成后才切换,期间继续用现在的模型。": "This model isn't downloaded yet. Saving downloads {0} in the background and switches only when it's done; the current model keeps working meanwhile.",
 "它在 CPU 上明显慢于 small,连续说话时转写可能跟不上录音。": "It's much slower than small on a CPU; with continuous speech, transcription may fall behind.",
 "正在下载 {0}": "Downloading {0}",
 "下载完成后自动切换": "switches automatically when done",
 "下载 {0} 失败:{1}": "Downloading {0} failed: {1}",
 "国内网络可以把下载源换成国内镜像后再试。": "In mainland China, switch the download source to the mirror and try again.",
 "模型越大越准、越慢。没有下载过的模型会在后台下载,完成后才切换。": "Bigger models are more accurate and slower. Models you haven't downloaded are downloaded in the background first, then switched to.",
 "开始下载 {0},完成后自动切换": "Downloading {0}; it switches automatically when done",
 "模型下载源": "Model download source",
 "保存下载源": "Save download source"
};

const BACKEND = {
 "智谱 GLM": "Zhipu GLM",
 "Ollama(本地)": "Ollama (local)",
 "自定义(OpenAI 兼容)": "Custom (OpenAI-compatible)",
 "OpenAI 语音转写": "OpenAI transcription",
 "音频": "Audio",
 "图片": "Images",
 "视频": "Video",
 "电脑麦克风、流式接入(ESP32、手机)、音频文件": "Laptop mic, streaming (ESP32, phone), audio files",
 "暂未开放": "Coming soon",
 "已关闭": "Off",
 "未录入声纹(locket voice enroll)": "No voiceprint enrolled (locket voice enroll)",
 "未配置,不做总结": "Not set up, no summaries",
 "本次用 --source network 启动,不使用电脑麦克风": "Started with --source network; laptop mic not used",
 "本次用 --source file 启动,不使用电脑麦克风": "Started with --source file; laptop mic not used",
 "容器中无法访问电脑麦克风,请用流式接入(设备或手机)或文件输入": "The laptop mic isn't available in a container; use streaming (device or phone) or files",
 "监听地址和端口": "listen address and port",
 "数据目录": "data folder",
 "小智设备接入开关": "xiaozhi device access",
 "Base URL 应以 http:// 或 https:// 开头": "Base URL must start with http:// or https://",
 "Funnel 会让 Locket 可以从公网访问。所有请求仍然需要令牌。请勾选确认后再开启。": "Funnel makes Locket reachable from the internet. Every request still needs a token. Tick the box to confirm.",
 "Tailscale 没有运行或没有登录。请先打开 Tailscale。": "Tailscale isn't running or isn't logged in. Open Tailscale first.",
 "你的 tailnet 没有给这台设备开启 Funnel 权限。请在 Tailscale 管理后台的访问策略里允许 funnel。": "Your tailnet doesn't allow Funnel for this device. Allow funnel in your Tailscale access policy.",
 "公网地址必须以 https:// 开头": "The public URL must start with https://",
 "名称只能包含字母、数字、下划线和短横线,最多 30 个字符": "Names may only contain letters, digits, _ and -, up to 30 characters",
 "名称只能包含字母、数字、点、下划线和短横线,最多 40 个字符": "Names may only contain letters, digits, ., _ and -, up to 40 characters",
 "当前进程不支持自动重启,请在终端里停止 locket serve 后重新运行": "This process can't restart itself. Stop locket serve in the terminal and run it again.",
 "手机浏览器只能在 HTTPS 下录音。请先开启 Tailscale 访问,或填写其他隧道的公网地址。": "Mobile browsers only record over HTTPS. Turn on Tailscale access or enter another tunnel's public URL first.",
 "没有找到 Tailscale。请先安装并登录:https://tailscale.com/download": "Tailscale not found. Install it and log in: https://tailscale.com/download",
 "没有找到这个激活码。请确认设备屏幕上显示的是最新的激活码。": "Code not found. Make sure it's the latest code on the device screen.",
 "激活码是设备屏幕上显示的 6 位数字": "The code is the 6 digits shown on the device screen",
 "登录已过期(10 分钟),请重新点击登录。": "The login expired (10 minutes). Click log in again.",
 "登录请求不存在或已使用,请重新点击登录。": "This login request doesn't exist or was already used. Click log in again.",
 "监听地址被环境变量 LOCKET_SERVER_HOST 固定(容器里固定为 0.0.0.0),这里不能修改": "The listen address is fixed by LOCKET_SERVER_HOST (0.0.0.0 in containers) and can't be changed here",
 "请选择模型": "Choose a model",
 "没有要修改的项": "Nothing to change",
 "请求体应为 JSON": "The request body must be JSON",
 "请求体应为 JSON 对象": "The request body must be a JSON object",
 "从其他设备访问管理后台需要带 admin 范围的令牌": "Accessing the console from another device needs a token with admin scope",
 "缺少 X-Locket-Admin 请求头": "Missing X-Locket-Admin header",
 "跨站请求被拒绝": "Cross-site request rejected",
 "请用 http://localhost:<端口>/ 打开管理后台": "Open the console at http://localhost:<port>/",
 "ids 应为字符串列表": "ids must be a list of strings",
 "还没有录入声纹": "No voiceprint enrolled yet",
 "声纹由另一个模型生成,请重新录入": "The voiceprint was made with another model; please enroll again",
 "没有检测到语音": "No speech detected",
 "音频应为 16kHz、16bit 单声道 PCM": "Audio must be 16 kHz 16-bit mono PCM",
 "录音太长,请控制在 2 分钟以内": "The recording is too long; keep it under 2 minutes",
 "阈值应为数字": "The threshold must be a number",
 "阈值应在 0.3 到 0.95 之间": "The threshold must be between 0.3 and 0.95",
 "下载源必须是 https:// 开头的地址,留空为 Hugging Face 官方": "The download source must start with https://; leave empty for Hugging Face"
};

const PATTERNS = [
 [
  "^读取模型列表失败: (.*)$",
  "Couldn't load models: $1"
 ],
 [
  "^测试失败: (.*)$",
  "Test failed: $1"
 ],
 [
  "无法连接 ([^:]+): (\\w+)",
  "can't connect to $1: $2"
 ],
 [
  "(GET|POST) (\\S+) 返回 HTTP (\\d+): ",
  "$1 $2 returned HTTP $3: "
 ],
 [
  "^(.+)只能由用户本人在管理后台完成(:(.*))?$",
  "Only the owner can do this ($1), in the admin console $3"
 ],
 [
  "^(.+) 是云端服务,转写文本、摘要和画像会发送到 (.+)。请勾选确认后再保存。$",
  "$1 is a cloud service: transcripts, summaries and profile will be sent to $2. Tick the box to confirm, then save."
 ],
 [
  "^云端 ASR 会把录音发送到 (.+)。请勾选确认后再保存。$",
  "Cloud ASR uploads audio to $1. Tick the box to confirm, then save."
 ],
 [
  "^(.+) 需要 API Key(\\(或先登录\\))?$",
  "$1 needs an API key"
 ],
 [
  "^(.+) 还没有 API Key.*:(.*)$",
  "$1 has no API key yet. Add it in the admin console: $2"
 ],
 [
  "^(.+) 还没有经用户确认隐私风险.*:(.*)$",
  "$1 hasn't been confirmed by the owner yet. Confirm it in the admin console: $2"
 ],
 [
  "^令牌名称 (.+) 已存在$",
  "A token named $1 already exists"
 ],
 [
  "^令牌 (.+) 没有 (\\w+) 权限$",
  "Token $1 has no $2 scope"
 ],
 [
  "^没有找到有效的令牌 (.+)$",
  "No active token named $1"
 ],
 [
  "^没有找到设备 (.+)$",
  "No device named $1"
 ],
 [
  "^新配置无法生效,已恢复原配置: (.*)$",
  "The new settings couldn't be applied; the previous settings were restored: $1"
 ],
 [
  "^Tailscale 的 HTTPS 端口 (.+) 都已经被别的服务使用,Locket 不会覆盖它们。$",
  "Tailscale HTTPS ports $1 are all used by other services; Locket won't overwrite them."
 ],
 [
  "^tailscale 报错: (.*)$",
  "tailscale error: $1"
 ],
 [
  "^OpenRouter 拒绝了授权\\(HTTP (\\d+)\\),请重新登录。$",
  "OpenRouter rejected the authorization (HTTP $1). Log in again."
 ],
 [
  "^已录入声纹,阈值 (.+)$",
  "Voiceprint enrolled, threshold $1"
 ],
 [
  "^未知的时区: (.+)$",
  "Unknown time zone: $1"
 ],
 [
  "^(.+) 应在 (\\d+) 到 (\\d+) 之间$",
  "$1 must be between $2 and $3"
 ],
 [
  "^整理间隔\\(分钟\\)$",
  "organize interval (minutes)"
 ],
 [
  "^录音保留时长\\(小时\\)$",
  "audio retention (hours)"
 ],
 [
  "^范围只能是 (.+) 的组合$",
  "Scopes must be a combination of $1"
 ],
 [
  "^数据目录 (.+) 不是挂载的卷,删除容器后记忆会全部丢失。请用 docker compose 启动,或加上 -v locket-data:/data。$",
  "The data folder $1 is not a mounted volume; all memories are lost when the container is removed. Start with docker compose, or add -v locket-data:/data."
 ],
 [
  "^有效语音约 (\\d+) 秒,至少需要 (\\d+) 秒。请靠近麦克风多说一会儿。$",
  "Only about $1 s of speech was detected; at least $2 s are needed. Move closer to the microphone and speak a little longer."
 ],
 [
  "^本地模型只能是 (.+)$",
  "The local model must be one of $1"
 ]
].map(([re, rep]) => [new RegExp(re), rep]);

function fmt(s, args) {
  return s.replace(/\{(\d+)\}/g, (m, i) => (args[i] === undefined ? m : String(args[i])));
}

// 界面文字。t("找到 {0} 个模型", n)
function t(key, ...args) {
  const s = LANG === "en" && UI[key] !== undefined ? UI[key] : key;
  return fmt(s, args);
}

// 服务端返回的文字:先整句匹配,再按模式替换,最后替换其中的服务商名称
function tb(s) {
  if (LANG !== "en" || typeof s !== "string") return s;
  if (BACKEND[s] !== undefined) return BACKEND[s];
  let out = s;
  for (const [re, rep] of PATTERNS) out = out.replace(re, rep);
  for (const [zh, en] of Object.entries(BACKEND)) if (zh.length > 3 && out.includes(zh)) out = out.split(zh).join(en);
  return out;
}

function setLang(lang) {
  localStorage.setItem(LANG_KEY, lang);
  location.reload();
}

// 静态页面里带 data-t 的元素和 data-tp 的占位符
function translateStatic() {
  document.documentElement.lang = LANG === "en" ? "en" : "zh-CN";
  for (const el of document.querySelectorAll("[data-t]")) el.textContent = t(el.dataset.t || el.textContent.trim());
  for (const el of document.querySelectorAll("[data-tp]")) el.placeholder = t(el.placeholder);
  if (document.title) document.title = t(document.title);
  const btn = document.getElementById("lang-toggle");
  if (btn) {
    btn.textContent = LANG === "en" ? "中文" : "English";
    btn.addEventListener("click", () => setLang(LANG === "en" ? "zh" : "en"));
  }
}

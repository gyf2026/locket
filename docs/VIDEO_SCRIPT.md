# 演示视频脚本(3 分钟以内)

目标:评委看完知道 Locket 解决什么问题、没有硬件也能跑、隐私怎么处理、Kiro 怎么用的。评分五项里「视频表现」单独占 20%,另有 Best Demo 奖。

**规则要求**:少于 3 分钟;YouTube **公开**;不用有版权的音乐和第三方商标;材料要英文(旁白用英文,或中文旁白配英文字幕)。总长控制在 2 分 45 秒左右。

## 录制前准备

1. 重启服务:`cd server && uv run locket serve`,浏览器自动打开管理后台,右上角切到 **English**。
2. 「Speech recognition」页确认模型是 **small**(已下载)。
3. 「Voiceprint」页录入声纹(读页面上的文字 20 秒),再点「Record a test」确认判断为 Me。
4. 「Memory organizer」页确认 GLM 已启用。
5. 找一个人对着电脑聊 1 到 2 分钟,内容包含一个决定、一件你要做的事、一件对方答应的事(例如吊坠原型外壳周五定稿、你订周四的会议室、对方明早发 3D 模型)。等 3 分钟,「Memories」页出现一条 Conversation,点「Transcript」能看到 Me / Other。
6. Kiro 已接入 Locket(`launchctl setenv LOCKET_TOKEN ...` 后重启 Kiro,MCP 面板里 locket 已连接)。先预演一遍要问的问题。
7. 不要出现在画面里:令牌、API Key、Tailscale 域名、终端历史、通知弹窗(开勿扰模式)。
8. 浏览器缩放 125%,终端字号放大;Cmd+Shift+5 录屏。建议先录画面,再单独录旁白配上。

## 分镜

| 时间 | 画面 | 旁白(英文) | 中文参考 |
|---|---|---|---|
| 0:00–0:15 | 标题卡:Locket · One local memory for all your AI agents。切到桌上的电脑、手机、小智设备。 | Every new AI assistant starts from zero, and none of them hear what actually happens in your day. Locket is one memory for all your agents, and it lives on your own computer. | 每个新助手都从零开始,也都听不到你现实中的一天。Locket 让所有 Agent 共用一份记忆,而且在你自己的电脑上。 |
| 0:15–0:35 | 终端 `uv run locket serve`,浏览器自动打开管理后台。Overview 首屏的向导:选 Zhipu GLM、勾选隐私确认(Key 已保存,不用露出)。快速切到 Ollama 卡片示意本地可选。 | One command starts it and opens the console. The laptop mic is the input. Pick the model that organizes your memories: a cloud provider like GLM, DeepSeek or OpenRouter, or a local Ollama model. Before anything goes to the cloud, Locket tells you exactly what is sent and where. | 一条命令启动并打开管理后台;选整理记忆的模型,云端之前明确告知。 |
| 0:35–0:50 | Voiceprint 页:点 Start recording,倒计时和音量条;Record a test 显示 Verdict: Me。 | Enroll your voice once, right in the browser, and Locket can tell your words from everyone else's. The voiceprint never leaves this machine. | 在浏览器里录一次声纹,分清你和别人;声纹不离开电脑。 |
| 0:50–1:15 | 准备好的对话片段(或现场 10 秒)。切到 Memories 页:Conversation 卡片显示 Decisions / My to-dos / They promised、主题和人物标签;点 Transcript 看到 Me / Other。 | Speech is transcribed locally with Whisper. A conversation becomes one memory: what we decided, what I have to do, and what the other person promised, tagged by topic and person. | 本地转写;一段交谈整理成一条记忆:决定、我的待办、对方答应。 |
| 1:15–1:45 | 切到 Kiro:「What did we decide in the meeting this afternoon, and what did they promise?」Kiro 调用 search_memory / get_conversation 并回答。再说「Pause recording」:Kiro 请求确认 pause_listening,确认后管理后台右上角立即变成 Listening paused。 | Any agent reads these memories over MCP. Here it's Kiro. With an admin token it can manage Locket too, like pausing the mic, and it asks first. Keys, cloud consent and network access stay with me. | 任何 Agent 都能通过 MCP 读取;这里是 Kiro,还能在授权内暂停录音;密钥和网络开放只有本人能做。 |
| 1:45–2:05 | 有真机:对小智说「小智,我明天要做什么?」屏幕显示问答并朗读。没有真机:Network access 页点 Turn on Serve → Add phone 出二维码(域名打码)→ 手机扫码录音,Inputs 页显示 phone 在线。 | Hardware is optional. A phone joins by scanning a QR code over your own Tailscale network. An ESP32 running the unmodified open-source xiaozhi firmware works too, and you can ask it questions out loud. | 硬件可选;手机扫码通过 Tailscale 接入;不改固件的小智设备也能用。 |
| 2:05–2:15 | Privacy & settings 页:Where your data goes 一览、音频保留 24 小时;Memories 页点 Delete。 | Raw audio is deleted after 24 hours. Transcripts and memories are yours to delete. Every memory records where it came from. | 录音 24 小时删除,记忆随时可删,每条记录来源。 |
| 2:15–2:40 | 快切:`.kiro/specs` 的 requirements → design → tasks(满屏勾选);`.kiro/hooks`;Kiro 对话里 hook 提醒补任务的那一下;`uv run pytest` 420 个测试 15 秒跑完;一行字幕「Tested on macOS, Windows and Docker」。 | We built it spec-first in Kiro: requirements, design, then tests and code, task by task. Steering kept every session on the same rules, a hook kept the task list in sync with the design, and property-based tests caught a timing bug unit tests missed. Kiro even ran the suite on Windows and Docker over SSH. | Kiro 里先写 spec 再写代码;steering、hook、属性测试;Kiro 还通过 SSH 在 Windows 和 Docker 上跑了测试。 |
| 2:40–2:50 | 结尾卡:github.com/gyf2026/locket · MIT · `uv run locket demo`。 | No hardware? One command runs the whole loop. Locket: the ears and the brain for all your agents. | 没有硬件,一条命令也能体验。Locket:所有 Agent 的耳朵和大脑。 |

## 备用镜头

- Speech recognition 页:选未下载的模型,进度条下载、完成后自动切换。
- 英文 / 中文一键切换。
- `uv run locket demo` 的完整输出。

## 上传

- YouTube 标题:Locket — one local memory for all your AI agents (Kiroween 2026)
- 可见性:**公开**。描述里放仓库链接。
- 上传后用未登录的浏览器打开一次,确认能看。

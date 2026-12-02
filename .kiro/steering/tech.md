# 技术约定

## 电脑端服务(server/)
- Python 3.12,用 uv 管理依赖。`uv run` 运行,`uv run pytest` 测试。
- 音频接入:电脑麦克风(sounddevice)为默认输入;流式输入为 FastAPI WebSocket,接收 16kHz、16bit、单声道 PCM(ESP32、手机浏览器),以及小智协议(Opus)。
- 语音识别:默认 faster-whisper 本地运行。ASR 提供方做成可替换的接口,云端实现按用户配置启用。
- 存储:SQLite(标准库 sqlite3),全文检索用 FTS5。录音文件存在 data/audio/,按时间命名,24 小时后清理。
- MCP:官方 `mcp` Python SDK,暴露读写记忆和管理模块的工具。
- 记忆整理的模型通过 OpenAI 兼容的 HTTP 接口调用。服务商预设(GLM、DeepSeek、OpenAI、OpenRouter、Ollama、自定义)写在 `providers.py`,本地和云端用同一套客户端。默认推荐云端预设。
- 鉴权:API Key 为主;OpenRouter 另支持 OAuth PKCE 登录,回调只接受本机地址。
- 配置用 TOML 文件加环境变量。程序修改配置时用 `tomlkit`,保留用户的注释。密钥只放环境变量或被 git 忽略的 `.env`(权限 600),不写进代码、配置文件和日志,接口只返回「已设置」与末 4 位。
- 配置在运行时修改后立即生效,不需要重启:ASR 在两个分段之间替换,LLM 在下一次调用时替换,麦克风停止或重新打开。
- 核心(切段、转写、入库、总结、MemoryService)不依赖具体的音频来源、ASR、LLM 和平台。外围通过 `AudioSource`、`ASR`、`ChatClient` 接口接入,由配置选择。图片和视频以后通过 `MediaSource` 接入,当前只定义接口。
- 云端 ASR、LLM、TTS 必须在配置里写 `consent = true` 才能启用,否则拒绝启动或拒绝切换。

## 管理后台(网页)
- 静态文件放在 `server/src/locket_server/web/`(HTML、JS、CSS),不使用构建工具,不依赖 CDN,离线可用。不把页面写在 Python 字符串里。
- 网页和 MCP 共用 `admin.py` 业务层,不各写一套。
- 本机回环地址(且没有转发头)访问时身份为「用户本人」(owner),免令牌。其他来源需要带 `admin` 范围的令牌,且不能做 owner 专属操作。
- 界面支持中文和英文:默认跟随浏览器语言,右上角可以切换。界面文字用 `t("中文原文")` 包起来,英文在 `web/i18n.js` 的词典里;服务端返回的说明和错误用 `tb()` 翻译。新增文字必须同时补英文,测试会检查。命令行提示用 `i18n.tr(中文, 英文)`,按 `LOCKET_LANG` 或系统语言选择。
- 写操作必须带请求头 `X-Locket-Admin: 1`,并检查 `Origin`/`Host` 是本机地址,防止 CSRF 和 DNS 重绑定。

## 跨平台(macOS、Windows、Docker)
- 路径用 `pathlib`,文本读写显式 `encoding="utf-8"`,文件名不含冒号。
- `sounddevice` 在 macOS 和 Windows 上默认安装,只在使用麦克风时导入。容器里不支持麦克风,自动跳过并在状态中说明。
- 容器内数据目录固定为 `/data`,必须是命名卷。数据库、录音、模型、配置都放在这里。
- MCP 同时支持 stdio 和 Streamable HTTP。

## 设备
- 设备端使用小智(xiaozhi-esp32)官方固件,不修改。Locket 服务端实现小智的 OTA 配置接口和 WebSocket 协议(版本 1)。
- 依据的协议行为以小智 v2.0.5 源码为准,写在 `design.md` 的「小智设备接入」一节。
- 不提供固件升级,不连接小智官方服务。
- 手机通过浏览器页面 `/record` 录音,经 WebSocket 发送 PCM。手机浏览器只在 HTTPS 下允许录音,需要用户自己的 HTTPS 隧道。
- `firmware/` 只放以后可能做的补丁插件,目前为空。

## 代码风格
- 类型标注必写。函数短小,一个函数做一件事。
- 每个模块有对应的 pytest 测试。外部依赖(麦克风、模型、网络)用接口隔离,测试里用假实现。
- 日志不输出转写内容和密钥。

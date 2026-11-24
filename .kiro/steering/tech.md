# 技术约定

## 电脑端服务(server/)
- Python 3.12,用 uv 管理依赖。`uv run` 运行,`uv run pytest` 测试。
- 音频接入:FastAPI WebSocket,接收 16kHz、16bit、单声道 PCM。
- 语音识别:默认 faster-whisper 本地运行。ASR 提供方做成可替换的接口,云端实现按用户配置启用。
- 存储:SQLite(标准库 sqlite3),全文检索用 FTS5。录音文件存在 data/audio/,按时间命名,24 小时后清理。
- MCP:官方 `mcp` Python SDK,暴露读写记忆的工具。
- 记忆整理 Agent 的模型通过 OpenAI 兼容的 HTTP 接口调用,本地(如 Ollama)和云端都用同一套配置。
- 配置用 TOML 文件加环境变量,密钥只放环境变量,不写进代码和日志。

## 固件(firmware/)
- ESP32-S3,PlatformIO,Arduino 框架。
- I2S 采集麦克风,简单语音活动检测,Wi-Fi WebSocket 发送。断线时缓存到 PSRAM,恢复后补传。
- 屏幕显示状态:聆听中、静音、断线、上传中。

## 代码风格
- 类型标注必写。函数短小,一个函数做一件事。
- 每个模块有对应的 pytest 测试。外部依赖(麦克风、模型、网络)用接口隔离,测试里用假实现。
- 日志不输出转写内容和密钥。

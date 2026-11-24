# 目录结构

```
.kiro/            Kiro 的 steering、specs、hooks(必须提交到仓库)
server/           电脑端服务(Python)
  src/locket_server/
    config.py     配置加载
    store.py      SQLite 存储与 24 小时清理
    asr.py        语音识别接口与 faster-whisper 实现
    ingest.py     音频接入(WebSocket、电脑麦克风、文件)
    summarize.py  转写文本的整理与总结
    agent.py      记忆整理 Agent(检索、删除、问答)
    mcp_server.py MCP 工具
  tests/
firmware/         ESP32-S3 固件(PlatformIO)
docs/             隐私说明、架构说明、提交材料
```

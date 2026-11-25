# 目录结构

```
.kiro/            Kiro 的 steering、specs、hooks(必须提交到仓库)
server/           电脑端服务(Python)
  src/locket_server/
    config.py     配置加载
    store.py      SQLite 存储与 24 小时清理
    asr.py        语音识别接口与 faster-whisper 实现(含词级时间戳)
    speaker.py    声纹录入与「我/他人」标注
    opus.py       Opus 编解码(小智设备音频)
    tts.py        语音合成(本地 MeloTTS、云端)
    xiaozhi.py    小智设备接入(OTA、配对、WebSocket、语音对话)
    audio.py      PCM 与 WAV 工具
    timeutil.py   UTC 时间与文件名时间戳
    segmenter.py  按语音停顿切段(纯逻辑)
    ingest.py     音频接入(WebSocket、电脑麦克风、文件)与 Pipeline
    llm.py        OpenAI 兼容的 chat 客户端
    llm_setup.py  locket llm setup 交互式配置
    summarize.py  转写文本的整理与总结、每日画像
    service.py    业务层(MCP、看板、Agent 共用),令牌范围检查
    agent.py      记忆整理 Agent(检索、删除、问答)
    mcp_server.py MCP 工具(stdio 与 HTTP)
    status.py     运行时心跳与状态汇总
    dashboard.py  状态看板与状态接口
    app.py        组装 serve 进程(定时任务、优雅退出)
    cli.py        命令行入口 locket
    demo.py       locket demo 端到端演示
  tests/
  locket.example.toml
  Dockerfile、docker-compose.yml
firmware/         ESP32-S3 固件(PlatformIO)
docs/             隐私说明、架构说明、提交材料
```

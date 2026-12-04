# 目录结构

```
.kiro/            Kiro 的 steering、specs、hooks(必须提交到仓库)
server/           电脑端服务(Python)
  src/locket_server/
    config.py     配置加载
    store.py      SQLite 存储与 24 小时清理
    asr.py        语音识别接口与 faster-whisper 实现(含词级时间戳)
    asr_models.py 本地语音识别模型目录、是否已下载、后台下载与进度
    speaker.py    声纹录入与「我/他人」标注
    opus.py       Opus 编解码(小智设备音频)
    tts.py        语音合成(本地 MeloTTS、云端)
    xiaozhi.py    小智设备接入(OTA、配对、WebSocket、语音对话)
    audio.py      PCM 与 WAV 工具
    timeutil.py   UTC 时间与文件名时间戳
    i18n.py       命令行提示的语言(中文/英文)
    segmenter.py  按语音停顿切段(纯逻辑)
    ingest.py     音频接入(WebSocket、电脑麦克风、文件)与 Pipeline
    llm.py        OpenAI 兼容的 chat 客户端
    providers.py  大模型和 ASR 服务商预设、OpenRouter OAuth PKCE
    llm_setup.py  locket llm setup 交互式配置
    settings.py   读写配置文件(保留注释)和 .env 密钥,脱敏视图
    sources.py    运行时音频来源管理(麦克风启停、暂停)
    network.py    局域网地址、Tailscale Serve/Funnel 控制
    admin.py      管理业务层(网页和 MCP 共用),admin 与 owner 权限
    admin_api.py  管理后台的 REST 接口、OAuth 回调、CSRF 检查
    web/          管理后台网页(静态 HTML、JS、CSS)和手机录音页;i18n.js 中英文词典
    summarize.py  转写文本的整理与总结、每日画像
    embed.py      语义检索:本地向量模型与内存向量索引
    autostart.py  开机自动运行(LaunchAgent、计划任务、systemd)
    service.py    业务层(MCP、看板、Agent 共用),令牌范围检查
    connect.py    一键接入:各 Agent 客户端的安装链接和命令
    agent.py      记忆整理 Agent(检索、删除、问答)
    mcp_server.py MCP 工具(stdio 与 HTTP)
    status.py     运行时心跳与状态汇总
    dashboard.py  状态与记忆的只读接口(管理后台使用)
    app.py        组装 serve 进程(定时任务、优雅退出)
    cli.py        命令行入口 locket
    demo.py       locket demo 端到端演示
  tests/
  locket.example.toml
  Dockerfile、docker-compose.yml
.github/          持续集成(GitHub Actions)
skills/locket/    通用 Agent Skill(SKILL.md):让各客户端记录活动
install.sh、install.ps1  一行命令安装
firmware/         以后可能做的小智固件补丁插件(目前为空)
docs/             隐私说明、架构说明、提交材料
```

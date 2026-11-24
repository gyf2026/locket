# 设计:个人记忆中心

## 总览

```
[ESP32-S3 设备] --WebSocket(PCM)--> [ingest] -> [VAD 切段] -> [ASR] -> [store: segments]
[电脑麦克风/文件] ------------------^                                        |
                                                                              v
                                                         [summarize 定时任务] -> [store: memories]
                                                                              |
[其他 Agent] <--MCP(令牌+范围)--> [mcp_server] <-> [store] <-> [记忆整理 Agent]
```

## 模块与接口

### config.py
- 读取 `locket.toml`(默认在 `server/` 工作目录,可用 `LOCKET_CONFIG` 指定)和环境变量。环境变量优先。
- 配置项:`asr.provider`(`local`|`cloud`)、`asr.model`(默认 `small`)、`llm.base_url`、`llm.model`、`llm.api_key_env`(只存环境变量名)、`retention.audio_hours`(默认 24)、`tokens`(令牌哈希、名称、范围 `read`/`write`)。
- 启动时打印当前 ASR 和 LLM 是本地还是云端(判断依据:`base_url` 主机是否为 localhost/127.0.0.1/局域网)。

### store.py(SQLite,WAL 模式)
表:
- `sources(id, name, kind)`,kind 为 `device`|`mic`|`file`|`agent`。
- `audio(id, source_id, path, started_at, duration_s, keep INTEGER DEFAULT 0)`。
- `segments(id, source_id, audio_id, started_at, ended_at, language, text)`,配套 FTS5 虚拟表 `segments_fts`。
- `memories(id, source_id, created_at, kind, text, covers_from, covers_to)`,kind 为 `summary`|`observation`|`profile`,配套 FTS5。
- 时间一律存 UTC 的 ISO 8601 字符串。
接口(同步函数,调用方用线程执行):`add_segment`、`add_memory`、`search(query, since, until, limit)`、`recent(minutes)`、`delete(ids)`、`delete_range(since, until)`、`purge_audio(now)`、`set_keep(audio_id, keep)`。

### asr.py
- `class ASR(Protocol): def transcribe(pcm: bytes, sample_rate: int) -> Transcript`,`Transcript` 含 `text`、`language`。
- `FakeASR`(测试用)、`LocalWhisperASR`(faster-whisper,`compute_type="int8"`,language 自动识别)、`CloudASR`(OpenAI 兼容 `/audio/transcriptions`)。
- 默认 `local`。选 `cloud` 之外的任何路径都不得发出网络请求;模型首次下载是唯一例外,README 要说明。

### ingest.py
- WebSocket `/ws/audio?source=<名称>`,使用令牌认证(`Authorization: Bearer`)。
- 协议:二进制帧为 16kHz/16bit/mono PCM;文本帧为 JSON 控制消息,如 `{"type":"mute","on":true}`、`{"type":"hello","device":"..."}`。
- 静音期间收到的音频帧直接丢弃。
- 切段:能量加简单 VAD,静音超过 0.8 秒或片段超过 30 秒就切一段,交给 ASR。原始 PCM 写成 WAV 存到 `data/audio/`。
- 本地输入:`sounddevice` 麦克风和文件输入,复用同一个切段逻辑。

### summarize.py
- 每 N 分钟(默认 10)取上次总结之后的新分段,拼成文本,调用 LLM 生成 1 到 3 句摘要,写入 `memories(kind='summary')`。
- 未配置 LLM 时跳过,不报错。

### agent.py(记忆整理 Agent)
- 输入用户的自然语言,通过工具调用在 `search`、`recent`、`delete` 之间选择。
- 删除是两步:先返回待删除条目的清单,用户确认后才执行。
- 模型使用 OpenAI 兼容的 chat completions 接口,本地(Ollama、LM Studio)和云端同一套代码。

### mcp_server.py
工具:
- 读(需 `read`):`get_current_context(minutes=30)`、`search_memory(query, since?, until?, limit=10)`、`get_profile()`。
- 写(需 `write`):`add_observation(text, confidence?)`,来源取自令牌对应的 Agent 名称,不允许调用者自报。
- 管理(需 `read`):`list_sources()`;`forget(ids)` 需 `write`。
令牌通过环境变量 `LOCKET_TOKEN` 提供给 stdio 模式的 MCP 进程;HTTP 模式使用 Bearer。

## 固件设计(firmware/)
- 硬件:ESP32-S3,16MB 闪存,8MB 八线 PSRAM,3.5 寸非触摸屏幕,4 个实体按键(其中 1 个为拨动开关),板载麦克风。型号和引脚见 `docs/HARDWARE.md`。
- 任务划分:采集(I2S,16kHz)、VAD、网络发送、界面。采集和网络之间用 PSRAM 环形缓冲。
- 按键:拨动开关用作硬件静音,优先级最高,切到静音时停止 I2S 采集并刷新屏幕。
- 断线时写入 PSRAM 缓冲,最多缓存约 10 分钟(16kHz×2 字节×600 秒≈19MB,超过 8MB,所以只缓存检测到语音的部分,并在满时丢弃最旧数据)。

## 错误处理
- ASR 失败的分段保留音频并记一条错误日志,不丢弃。
- LLM 不可用时总结任务跳过本轮,下一轮重试。
- WebSocket 断开不影响已入库的数据。

## 测试策略
- store、config、令牌范围、切段逻辑用纯单元测试。
- ASR 和 LLM 用假实现。真实模型只在一个标记为 `slow` 的集成测试里跑。
- MCP 工具用进程内调用测试,覆盖越权拒绝。

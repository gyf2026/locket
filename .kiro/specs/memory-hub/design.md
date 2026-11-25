# 设计:个人记忆中心

## 总览

```
              ┌──────────── 外围(配置选择)────────────┐
[ESP32 设备] ─WebSocket─┐
[电脑麦克风] ─sounddevice┼─> AudioSource ─> [Pipeline: 切段 -> ASR 队列 -> store.segments]
[音频文件]   ─file───────┘                        ▲ ASR 提供方: local | cloud
                                                   │
                         [summarize 定时任务] -> store.memories(summary / profile)
                                 ▲ LLM 提供方: OpenAI 兼容(本地或云端)

[其他 Agent] <─MCP stdio / HTTP(令牌+范围)─> [MemoryService] <-> [store]
[浏览器]     <─HTTP──────────────────────────> [看板 / status]
[locket ask] ─────────────────────────────────> [记忆整理 Agent] -> MemoryService
```

核心是 `Pipeline`、`store`、`MemoryService`,它们不知道音频从哪来、ASR 和 LLM 在哪。外围只通过三个接口接入:`AudioSource`、`ASR`、`ChatClient`。

## 进程模型

- `locket serve`:常驻进程。运行启用的音频来源、Pipeline、总结定时任务、看板,并在同一端口挂载 MCP Streamable HTTP(`/mcp`)。容器里只运行这一个进程。
- `locket mcp`:stdio 模式的 MCP 进程,给本机 Agent 直接启动。与 `serve` 共用同一个 SQLite 文件(WAL 模式,一写多读,写入用 `busy_timeout` 排队)。
- `serve` 每 5 秒把运行时状态写入 `runtime_status` 表,`mcp` 进程和看板从这里读。心跳超过 30 秒视为 `serve` 未运行。

## 数据目录

按顺序决定:环境变量 `LOCKET_DATA_DIR` > 配置 `data_dir` > `./data`。目录内容:

```
<data>/locket.sqlite3   数据库
<data>/audio/           录音,文件名 20261124T100000Z_<来源>_<id>.wav(不含冒号)
<data>/models/          Whisper 模型缓存(设置 HF_HOME 指向这里)
<data>/backups/         locket backup 的默认输出
```

## 模块与接口

### config.py

- 读取 `locket.toml`:路径按顺序为 `LOCKET_CONFIG` > `<data>/locket.toml` > `./locket.toml`。不存在时使用默认值。环境变量 `LOCKET_<段>_<键>` 覆盖同名配置,例如 `LOCKET_SERVER_HOST`。
- 配置项:

```toml
data_dir = "data"
timezone = ""                 # 空 = 系统时区;容器里用 TZ 环境变量

[server]
host = "127.0.0.1"            # 设备接入时改成 0.0.0.0;容器内固定 0.0.0.0
port = 8765

[sources.mic]
enabled = false               # 只在 Mac / Windows 原生可用
device = ""                   # 空 = 系统默认输入设备

[sources.network]
enabled = true                # WebSocket /ws/audio,所有平台

[asr]
provider = "local"            # local | cloud
model = "small"
language = ""                 # 空 = 自动识别
models_dir = ""               # 空 = <data>/models

[asr.cloud]
base_url = ""                 # OpenAI 兼容 /audio/transcriptions
model = ""
api_key_env = ""              # 只写环境变量名
consent = false               # 必须为 true 才允许启用云端 ASR

[llm]
base_url = ""                 # 空 = 不启用总结和 ask
model = ""
api_key_env = ""
consent = false               # base_url 非本地时必须为 true

[summarize]
interval_minutes = 10

[retention]
audio_hours = 24
```

- 「本地」的判断:主机为 `localhost`、`127.0.0.0/8`、`::1`、`host.docker.internal`,或私有网段地址(10/8、172.16/12、192.168/16)。其余都算云端。
- 云端且 `consent = false` 时抛出 `ConsentRequired`,消息说明会发送什么数据(ASR:录音;LLM:转写文本和摘要)、发往哪个主机。
- 密钥只在调用时从 `api_key_env` 指向的环境变量读取,配置对象的 `repr` 不含密钥。
- 密钥文件:加载配置时读取 `.env`(路径按顺序为 `LOCKET_ENV_FILE` > 配置文件同目录 > 当前目录),把其中的 `KEY=VALUE` 放进环境变量,已存在的环境变量不覆盖。`.env` 被 git 忽略,写入时权限设为 600。容器里用 compose 的 `env_file` 传入,不放进数据卷。

### store.py(SQLite,WAL 模式)

表:
- `sources(id, name UNIQUE, kind)`,kind 为 `device`|`mic`|`file`|`agent`|`system`。`system` 用于总结和画像。
- `audio(id, source_id, path, started_at, duration_s, keep INTEGER DEFAULT 0)`。
- `segments(id, source_id, audio_id, started_at, ended_at, language, text)`,配套 FTS5 虚拟表 `segments_fts`。
- `memories(id, source_id, created_at, kind, text, covers_from, covers_to, confidence)`,kind 为 `summary`|`observation`|`profile`,配套 FTS5。
- `tokens(id, name UNIQUE, hash, scopes, created_at, revoked_at)`。令牌只存 SHA-256 哈希。放数据库而不是 TOML,这样 CLI 增删令牌不需要改写用户的配置文件,容器里也随数据卷持久化。
- `runtime_status(key PRIMARY KEY, value_json, updated_at)`。
- `jobs(name PRIMARY KEY, last_run_at, cursor)`:记录总结进度(最后处理的分段 id)和画像最后提炼的日期。
- 时间一律存 UTC 的 ISO 8601 字符串。

检索:FTS5 使用 `trigram` 分词器,中英文都能做子串匹配。查询少于 3 个字符时退回 `LIKE`。启动时检查 SQLite 是否支持 FTS5 和 trigram(需要 3.34 以上),不支持就报错退出。

接口(同步函数,调用方用线程执行):`add_segment`、`add_memory`、`search(query, since, until, limit)`、`recent(minutes)`、`delete(ids)`、`delete_range(since, until)`、`purge_audio(now)`、`set_keep(audio_id, keep)`、`backup(path)`(使用 sqlite3 在线备份 API)。

### asr.py

- `class ASR(Protocol): def transcribe(pcm: bytes, sample_rate: int) -> Transcript`,`Transcript` 含 `text`、`language`。
- 语言未固定时先用 `detect_language` 识别语言;中文加简体提示词(`initial_prompt`),否则 Whisper 常输出繁体。
- `FakeASR`(测试用)、`LocalWhisperASR`(faster-whisper,`compute_type="int8"`,模型下载到 `<data>/models`,首次调用时才加载;已下载时用 `local_files_only` 离线加载,不向 Hugging Face 检查更新;下载源可用 `HF_ENDPOINT` 指定镜像)、`CloudASR`(OpenAI 兼容 `/audio/transcriptions`,multipart 上传 WAV)。
- `build_asr(config)` 根据配置返回实现。默认 `local`。选 `cloud` 之外的任何路径都不得发出网络请求;模型首次下载是唯一例外,README 要说明。

### ingest.py

- `AudioSource` 接口:异步迭代 `AudioEvent`,事件为 PCM 数据块或静音开关。实现:`NetworkSource`(WebSocket 连接)、`MicSource`、`FileSource`。
- WebSocket `/ws/audio?source=<名称>`,使用带 `write` 范围的令牌认证(`Authorization: Bearer`,或首个文本帧 `{"type":"hello","token":"..."}`,方便固件实现)。
- 协议:二进制帧为 16kHz/16bit/mono PCM;文本帧为 JSON 控制消息:
  - `{"type":"hello","device":"...","token":"..."}`:没有 Authorization 头时,第一条消息必须是带 token 的 hello(5 秒内)。
  - `{"type":"mute","on":true}`:服务端回显当前静音状态。
  - `{"type":"at","t":"<ISO 8601 带时区>"}`:声明接下来音频的真实起始时间,用于断线补传。补传追上实时后自动恢复按到达时间计时。
  - `{"type":"ping"}`:回复 `pong`。
  - 服务端连接成功后发送 `{"type":"ready","source":"..."}`;认证失败关闭码 4401,权限不足 4403。
- 实时音频的时间:相邻数据块首尾相接;与到达时间偏差超过 2 秒时按到达时间重新对齐。
- 静音期间收到的音频帧直接丢弃,正在积累的分段也丢弃。
- `Segmenter`(独立模块 `segmenter.py`):能量 VAD,噪声底只在非语音帧上更新;连续 3 帧(90 毫秒)有声才算开始,保留 0.2 秒前置音频;静音超过 0.8 秒或片段超过 30 秒就切一段;有声部分短于 0.3 秒的丢弃。纯逻辑,单独测试。
- 持续的大噪声会通过切段器,由 `LocalWhisperASR` 打开 faster-whisper 自带的 Silero VAD(随包附带,不联网)过滤,并丢弃 Whisper 判为无语音的片段和常见幻觉文本(如「感谢观看」)。
- `Pipeline`:分段写成 WAV 存到 `<data>/audio/`,放入 ASR 队列,由单独的工作线程转写后入库。识别结果为空时删除这段录音。ASR 失败时保留音频,记错误计数,日志只记录 audio_id 和错误类型。
- `MicSource` 延迟导入 `sounddevice`,它是可选依赖(`uv sync --extra mic`)。导入失败或在容器中运行时给出明确报错。
- `FileSource` 支持 16kHz 单声道 WAV 直接读取;其他格式和采样率用 PyAV(faster-whisper 的依赖)解码并重采样到 16kHz。默认把文件视为刚刚录完,起始时间为当前时间减去时长。

### summarize.py

- 每 N 分钟(默认 10)取上次总结之后的新分段,拼成文本,调用 LLM 生成 1 到 3 句摘要,写入 `memories(kind='summary')`,来源为 `system`。
- 画像:当本地日期变化后,取前一天的摘要和已有画像,让 LLM 输出更新后的画像,写入 `memories(kind='profile')`。`locket profile` 手动触发。`get_profile` 返回最新一条画像以及 Agent 写入的 `profile` 类观察。
- 未配置 LLM 时跳过,不报错。LLM 不可用时本轮跳过,游标不前进,下一轮重试。

### llm.py

- `ChatClient` 接口:`chat(messages, tools?) -> ChatReply`。`OpenAICompatClient` 用 httpx 调用 `/chat/completions`,本地(Ollama、LM Studio)和云端同一套代码。`FakeChatClient` 用于测试。
- `list_models()` 调用 `GET /models`。
- `locket llm setup`:交互式配置。用户输入 Base URL 和密钥(密钥输入不回显),程序列出该服务的模型,按名称选出目标模型(默认 `GLM 5.4`,忽略大小写和标点,多个候选时取最短的),发一条测试消息确认可用。服务为云端时显示隐私说明并要求用户输入 y 确认。确认后把 `[llm]` 段写入配置文件(`api_key_env = "LOCKET_LLM_API_KEY"`,`consent = true`),密钥写入 `.env`。失败时不写任何文件。

### service.py(MemoryService)

- MCP、看板和 Agent 共用的业务层。每个方法接收调用方身份 `Principal(name, scopes)`,先检查范围再调用 store。越权抛 `PermissionDenied`。
- 方法:`get_current_context`、`search_memory`、`get_profile`、`get_status`、`add_observation`、`list_sources`、`forget`。

### agent.py(记忆整理 Agent)

- 输入用户的自然语言,通过工具调用在 `search`、`recent`、`delete` 之间选择。系统提示中给出当前本地时间和时区,工具参数用本地时间,由代码换算成 UTC。
- 删除是两步:模型调用 `propose_delete` 只返回待删除清单;`locket ask` 在命令行里展示清单,用户输入 y 后才执行。
- MCP 的 `forget` 按 id 直接删除,不做二次确认,由调用方 Agent 负责向用户确认。

### mcp_server.py

工具:
- 读(需 `read`):`get_current_context(minutes=30)`、`search_memory(query, since?, until?, limit=10)`、`get_profile()`、`get_status()`、`list_sources()`。
- 写(需 `write`):`add_observation(text, kind="observation"|"profile", confidence?)`,来源取自令牌对应的 Agent 名称,不允许调用者自报;`forget(ids)`。
- stdio 模式:令牌从环境变量 `LOCKET_TOKEN` 读取,启动时校验。HTTP 模式:每个请求带 `Authorization: Bearer`。

### dashboard.py

- `GET /`:单页 HTML(无外部依赖,内联 CSS 和少量 JS),每 5 秒刷新 `/api/status`。
- `GET /api/status`:与 `get_status` 相同的 JSON,含说话人标注状态。`GET /api/memories?limit=20[&topic=|&person=]`:最近的交谈、摘要、观察、画像,可按标签筛选。`GET /api/tags`:主题和人物。`GET /api/day?date=`:某一天的汇总。
- 页面:主题和人物标签可点击筛选;日期选择器按天浏览;交谈显示标题、决定、我的待办、对方答应。
- 回环地址免令牌,其他地址需要 `read` 令牌(Bearer 或 `?token=`)。

### 索引(需求 10)

- 表 `memory_tags(memory_id, type, value)`,type 为 `topic`|`person`|`keyword`,主键 `(memory_id, type, value)`,索引 `(type, value)`。删除记忆时级联删除标签。
- `memories` 增加 `title TEXT`、`details TEXT`(JSON),kind 增加 `conversation`。
- 标签在整理时由 LLM 一起生成(见 summarize.py),不单独调用。生成时把最常用的 30 个主题交给模型,要求优先沿用。
- 按日期查看不另存「当日记录」,由 `get_day(date)` 现场汇总:当天的交谈、摘要、观察,主题和人物的计数,我/他人的分句数。现场汇总不会过期,也不多花一次 LLM 调用。
- `search(query?, since, until, limit, kinds?, topic?, person?)`:query 可以为空,只用筛选;topic、person 精确匹配标签(忽略大小写)。带 topic/person 时只返回记忆,不返回原始分段。

### speaker.py(需求 11)

- 只区分「我」和「他人」,不做多人分离。模型:sherpa-onnx `SpeakerEmbeddingExtractor` + 3D-Speaker CAM++ 中英文模型(28MB,192 维,不依赖 PyTorch,三平台都有安装包)。首次使用时下载到 `<models>/speaker/`,下载源默认 hf-mirror,可用 `[speaker] model_url` 改。
- `SpeakerEmbedder` 接口:`embed(pcm) -> 单位向量`。`SherpaEmbedder` 和测试用的 `FakeEmbedder`。
- 声纹录入:录音按 1.5 秒窗口、0.5 秒步长切开,跳过静音窗口,有效语音不少于 10 秒,取各窗口向量的平均值并归一化。存入表 `voiceprints(name PRIMARY KEY, vector BLOB, dim, model, created_at)`,name 固定为 `me`。
- 打分:对一段录音按同样的窗口计算与声纹的余弦相似度。不足 1.5 秒的整段算一个窗口。
- 标注:每个词取中心离词中点最近的窗口的分数(跨说话人交界的窗口分数居中,取最近窗口受另一人影响最小),分数 ≥ 阈值为「我」,否则为「他人」;相邻同标签的词合并成一句;短于 0.6 秒的句子并入相邻句。ASR 没有词级时间戳时(云端 ASR),整段取平均分。
- 阈值默认 0.7。实测(macOS 合成语音):同一声音 0.79 到 0.93,音色接近的另一声音 0.54 到 0.68,差异明显的 0.25 到 0.43。真实人声需要用户用 `locket voice test` 校准。已知误差:说话人交替时,交界处的一两个字可能归错(Whisper 词级时间戳在交界处不准)。
- 配置:`[speaker] enabled = true`(没有声纹时自动不标注)、`threshold = 0.7`。
- 分段表增加 `speaker TEXT`:`me`|`other`|NULL(未标注)。拆分后的多句共用同一个 audio_id。
- 声纹是生物特征,只存本机,`locket voice forget` 删除。不保存他人的声纹。

### ASR 词级时间戳

- `Transcript` 增加 `words: list[Word(start, end, text)]`,时间相对这段录音开头。`LocalWhisperASR` 打开 `word_timestamps=True`;其他实现返回空列表。

### 交谈记忆(需求 12)

- 整理窗口(按 15 分钟间隔分组,同前)中,「他人」的分句总字数 ≥ 15 时视为交谈,否则为普通摘要。
- 给 LLM 的转写每行标注说话人:`[17:30 我]`、`[17:31 他人]`;未标注时显示来源名称。
- LLM 输出 JSON:`{"title", "summary", "decisions": [], "my_todos": [], "their_commitments": [], "topics": [], "people": [], "keywords": []}`。普通摘要只要求 `title`、`summary` 和三类标签。容忍代码块包裹;解析失败时把原文当作摘要保存、不带标签。
- 存为 `memories(kind='conversation' 或 'summary')`,`text` 为可读的摘要,`title` 和 `details` 存结构化字段,`covers_from/covers_to` 记录时间段。
- `get_conversation(id)` 返回这条记忆和时间段内的原始分句(带说话人)。

### 补缺口(需求 4.6、4.7)

- `locket keep <s:id>... [--off]`:按分段找到对应录音,设置保存标记。
- `locket forget <id>...` 或 `locket forget --since T --until T`:先显示数量(转写、记忆、录音),输入 y 后删除;`--yes` 跳过确认。
- Agent 新增工具 `keep_audio(ids)`(不可逆风险小,直接执行)和 `propose_delete_range(since, until)`(返回数量,由 `locket ask` 确认后执行)。
- `store.count_range(since, until)` 用于确认前显示数量。

### 小智设备接入(需求 13)

方案:**不改小智固件**,Locket 服务端扮演小智服务器。依据小智 v2.0.5 源码(`main/ota.cc`、`main/protocols/websocket_protocol.cc`、`main/application.cc`、`docs/websocket.md`)确认的行为:

- 设备开机向 OTA 地址 POST 系统信息(请求头 `Device-Id` 为 MAC、`Client-Id` 为 UUID),按响应里的 `websocket.url/token` 连接,`server_time.timestamp`(毫秒)和 `timezone_offset`(分钟)用于对时,`firmware.version` 高于当前版本时会升级。响应里的 websocket 字段逐项写入设备 NVS,**缺少的字段保留旧值**。
- 有 `activation.code` 和 `activation.challenge` 时,设备屏幕显示并朗读激活码,反复 POST `<OTA 地址>/activate`(body 含 challenge),返回 202 表示等待、200 表示激活成功,成功后直接使用之前保存的 websocket 配置。
- WebSocket:设备带 `Authorization: Bearer <token>`、`Protocol-Version: 1`、`Device-Id`、`Client-Id`;发送 `hello`(opus,16kHz,单声道,60ms 帧,`features.mcp`),服务端必须回 `{"type":"hello","transport":"websocket","session_id","audio_params"}`。二进制帧是原始 Opus 包。
- 自动聆听模式(`listen state=start mode=auto`)下设备持续上传音频,直到服务端发送 `tts start`;`tts stop` 后设备自动回到聆听。设备在聆听时按键会退出聆听(`listen stop`)或关闭连接。说唤醒词时设备发送 `listen state=detect`。
- 服务端可发 `stt`(显示用户的话)、`llm`(表情)、`tts sentence_start`(显示回答)。

服务端实现(`xiaozhi.py`):

- `POST /xiaozhi/ota/`:按 `Device-Id` 查表 `devices(device_id PK, client_id, name, token_name, state, code, challenge, pending_token_hash, created_at, approved_at, last_seen_at)`。
  - 未配对或需要重新配对:生成新的激活码(6 位数字)、challenge 和令牌,只保存令牌哈希(state=pending),响应带 `activation` 和 `websocket{url, token}`。每次请求都换一组新的,只有屏幕上显示的那组能被确认;别人伪造 `Device-Id` 请求只能拿到自己的激活码。
  - 已配对:响应只带 `websocket{url}`,不再下发令牌(设备 NVS 里有)。
  - 总是带 `server_time` 和与设备当前版本相同的 `firmware.version`(不触发升级)。
- `POST /xiaozhi/ota/activate`:按 challenge 查找,pending 返回 202,已确认返回 200。
- `locket device approve <code>`:把对应的待确认令牌写入 `tokens`(名称 `xiaozhi-<MAC 后 6 位>`,范围 `read,write`),设备 state=approved。`locket device list|remove <名称>`。
- WebSocket `/xiaozhi/v1/`:只认令牌。令牌无效时关闭(4401),并把该设备标记为需要重新配对(设备被重刷导致 NVS 丢失时,下次开机重新显示激活码)。持有效令牌的连接即使设备被标记过也照常接受,并恢复为已配对,所以伪造 `Device-Id` 的请求不能把真设备挡在外面。
- 只有用户本人(speaker 为 me,或没有录入声纹时)的话会触发指令;他人说「小智…」不会。
- 一个连接对应一个 `SourceSession`(kind=device,名称为设备名);Opus 用 PyAV 解码(输出 48kHz,重采样到 16kHz)后交给现有切段流程。`listen stop`、连接断开时 flush。
- WebSocket 的 URL 由 OTA 请求推出:优先 `X-Forwarded-Proto`/`X-Forwarded-Host`,否则用请求的 scheme 和 Host;https 对应 `wss://`。也可用配置 `[xiaozhi] websocket_url` 指定。
- 外网接入(需求 13.9):`is_local_request(request)` 只有在来源是回环地址、且**没有**任何转发头(`X-Forwarded-For`、`X-Forwarded-Host`、`X-Real-IP`、`Forwarded`、`CF-Connecting-IP`、`Tailscale-User-Login`、`Tailscale-Funnel-Request`)时才为真。看板免令牌只对这种请求生效。建议隧道只转发 `/xiaozhi/` 路径。

指令和对话:

- Pipeline 入库后回调会话(`on_transcript`)。转写去掉标点和空白后以任一唤起词开头时,视为指令,去掉唤起词后交给 `MemoryAgent`(每个设备一个,保留对话历史)。唤起词配置 `[xiaozhi] wake_words = ["小智"]`。
- 指令的转写仍然入库(用户说过的话)。Agent 的回答不入库。
- 回答流程:发送 `stt`(问题)→ `llm`(emotion=thinking)→ Agent → `tts start` → 按句切分,每句 `sentence_start` + Opus 帧(24kHz,60ms,按实时速度的约 1.5 倍发送,避免设备缓冲溢出)→ `tts stop`。说话期间设备不上传音频。
- 删除确认:Agent 产生待删除清单时,回答末尾提示「说『确认』删除」;下一条指令(或下一句转写)是「确认」「确定」「是的」时执行,否则取消。
- 设备说唤醒词(`detect`)时服务端只记录,不回话。

### tts.py(需求 14)

- `TTS` 接口:`synthesize(text) -> (pcm_float32, sample_rate)`。`FakeTTS`、`SherpaTTS`(MeloTTS zh_en,`<models>/tts/vits-melo-tts-zh_en/`,首次使用时下载,约 170MB)、`CloudTTS`(OpenAI 兼容 `/audio/speech`,`response_format=pcm`,24kHz)。
- 配置 `[tts] provider = "local"|"cloud"`、`[tts.cloud]`(同 ASR,带 consent)。
- `opus.py`:`OpusDecoder(16kHz 输出)`、`encode_opus(pcm, rate=24000, frame_ms=60) -> list[bytes]`,都基于 PyAV。

### 以后再做(不在本轮)

- 蓝牙配网(小智当前用热点网页配网,配网时需要手动填 OTA 地址)。
- 补丁插件:开机自动聆听、断线缓存补传、Locket 专属屏幕界面。

### cli.py

命令:`locket init`、`locket serve [--source mic|network|file PATH]`、`locket ingest PATH [--summarize]`(一次性处理文件)、`locket demo [--mic 秒]`(端到端演示,临时数据目录,最后由子进程通过 MCP stdio 查询)、`locket mcp`、`locket ask "问题"`、`locket token add|list|revoke`、`locket profile`、`locket backup [PATH]`、`locket status`。`--source` 覆盖配置中的来源选择。

## 跨平台

| 边界 | Mac / Windows 原生 | Docker |
|---|---|---|
| 音频输入 | 麦克风、文件、网络 | 文件、网络 |
| MCP | stdio 或 HTTP | HTTP(`/mcp`) |
| 本地 LLM 地址 | `localhost` | `host.docker.internal` |
| ASR | CPU int8 | CPU int8 |

- 路径一律用 `pathlib`;文本文件读写显式 `encoding="utf-8"`;CLI 启动时把标准输出设为 UTF-8,避免 Windows 控制台中文乱码。
- 容器检测:环境变量 `LOCKET_IN_CONTAINER=1`(Dockerfile 设置)或存在 `/.dockerenv`。

### Docker 持久化

- 镜像:`python:3.12-slim`,uv 安装依赖(不含 mic),非 root 用户运行。设置 `LOCKET_DATA_DIR=/data`、`HF_HOME=/data/models`、`LOCKET_SERVER_HOST=0.0.0.0`。
- `docker-compose.yml` 使用命名卷 `locket-data:/data`,数据库、录音、模型、配置、备份都在其中。不使用宿主机目录绑定挂载:Mac 和 Windows 的绑定挂载经过虚拟化文件系统,SQLite WAL 的文件锁不可靠。
- Dockerfile 不写 `VOLUME`:否则 Docker 自动创建匿名卷,`/data` 总是挂载点,检查失效,而匿名卷不会被新容器复用。
- 启动时若 `/data` 不是挂载点(`os.path.ismount`),日志打印醒目警告,状态中 `persistent=false`,看板顶部显示红色提示。
- 收到 SIGTERM 时:停止接收音频,把当前分段送入 ASR 并等待队列清空(最多 20 秒),执行 WAL checkpoint 后关闭数据库。compose 设置 `stop_grace_period: 30s`。
- 备份:`docker compose exec locket locket backup` 写到 `/data/backups/`;README 给出把卷导出为 tar 的命令。
- 容器配置:仓库根目录的 `locket.env`(被 git 忽略,示例为 `locket.env.example`)通过 compose 的 `env_file` 传入,用 `LOCKET_<段>_<键>` 覆盖配置,密钥也放在这里。不在数据卷里存密钥,备份或导出卷时不会带走密钥。
- 镜像默认命令 `locket serve --source network`;健康检查请求容器内的 `/api/status`(回环地址,免令牌)。
- 容器里看板的请求来自 Docker 网关地址,和局域网设备无法区分,所以从宿主机浏览器访问也需要 `read` 令牌(`?token=`)。未带令牌时返回说明页面。

## 错误处理

- ASR 失败的分段保留音频并记一条错误日志(不含内容),不丢弃。
- LLM 不可用时总结任务跳过本轮,下一轮重试。
- WebSocket 断开不影响已入库的数据。

## 测试策略

- store、config、令牌范围、切段逻辑用纯单元测试。
- ASR 和 LLM 用假实现。真实模型只在一个标记为 `slow` 的集成测试里跑,默认不运行(`uv run pytest -m slow` 才运行)。
- MCP 工具用进程内调用测试,覆盖越权拒绝。
- 跨平台规则(文件名不含冒号、UTF-8)有专门的测试。

## 设备端

设备端使用小智官方固件,不修改,见「小智设备接入」一节。原先计划的自研固件(PlatformIO、拨动开关静音、PSRAM 缓存)已取消;断线缓存等能力留给以后的补丁插件。

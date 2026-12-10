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
- WebSocket `/ws/audio` 使用带 `transcript:write` 或兼容 `write` 范围的令牌认证（Bearer 或首个 hello 帧）。来源由令牌名称确定。已建立的连接也会检查令牌和流式接入开关。
- 手机录音页按约 5 秒存入 IndexedDB，再走现有 `/api/recordings` 上传。录音 ID 和采集时间在重试时保持原样。每个配对最多保留 60 段，打开队列时清理 24 小时前片段。服务端暂停或授权失效后关闭手机和桌面客户端的麦克风，恢复接收后可继续上传已有片段。录音及配对错误沿用原 HTTP 状态码，以 `X-Locket-Error` 附带稳定错误码。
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
- `Pipeline`:分段写成 WAV 存到 `<data>/audio/`,放入 ASR 队列,由单独的工作线程转写后入库。识别结果为空时删除这段录音。ASR 或后续写库失败时保留音频，累计错误计数后继续下一段。日志只记录 audio_id 和错误类型，运行状态报告线程是否存活。
- 转写失败时记录对应录音和失败阶段。概览可将仍有原件的录音重新排队，成功写入转写时清除失败记录。已持久化的设备录音可以确认接收，由服务端负责后续转写重试。整理状态记录最近一次模型或写入故障，沿用「立即整理」入口重试。SQLite 快照先校验再恢复到新目录，包含转写、记忆和项目数据。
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

- 页面已由管理后台(`web/`,见「方案调整」一节)取代,dashboard.py 只保留下面的只读 JSON 接口。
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

### 小智设备以后再做(不在本轮)

- 蓝牙配网(小智当前用热点网页配网,配网时需要手动填 OTA 地址)。
- 补丁插件:开机自动聆听、断线缓存补传、Locket 专属屏幕界面。

### cli.py

命令:`locket init`、`locket serve [--source mic|network|file PATH]`、`locket ingest PATH [--summarize]`(一次性处理文件)、`locket demo [--mic 秒]`(端到端演示,临时数据目录,最后由子进程通过 MCP stdio 查询)、`locket mcp`、`locket ask "问题"`、`locket token add|list|revoke`、`locket profile`、`locket backup [PATH]`、`locket status`。`--source` 覆盖配置中的来源选择。

## 方案调整(2026-11-30):云端优先的记忆整理、运行时配置、管理后台(需求 3.6、3.7、15 到 18)

```
[浏览器 管理后台 web/] ─REST /api/admin/*─┐
[Agent] ─MCP 管理工具(admin 范围)─────────┼─> AdminService(admin.py) ─> settings.py(写 toml/.env)
                                           │                              └> Runtime.apply(新配置)
                                           │                                   ├ Pipeline.asr 替换
                                           │                                   ├ Summarizer/DeviceHub.chat 替换
                                           │                                   └ SourceManager 麦克风启停
```

### providers.py

- 记忆整理(LLM)预设,每项含 `id`、显示名、`base_url`、鉴权方式(`api_key` | `oauth_pkce+api_key` | `none`)、密钥环境变量名、推荐模型名(用 `pick_model` 在模型列表里模糊匹配)、获取密钥的网址:

| id | 名称 | base_url | 鉴权 | 密钥变量 | 推荐模型 |
|---|---|---|---|---|---|
| glm | 智谱 GLM | https://open.bigmodel.cn/api/paas/v4 | API Key | LOCKET_KEY_GLM | GLM 5.4 |
| deepseek | DeepSeek | https://api.deepseek.com/v1 | API Key | LOCKET_KEY_DEEPSEEK | deepseek-chat |
| openai | OpenAI | https://api.openai.com/v1 | API Key | LOCKET_KEY_OPENAI | (列表中选) |
| openrouter | OpenRouter | https://openrouter.ai/api/v1 | API Key 或 OAuth PKCE | LOCKET_KEY_OPENROUTER | (列表中选) |
| ollama | Ollama(本地) | http://localhost:11434/v1 | 无 | — | (已安装的模型中选) |
| custom | 自定义 | 用户填写 | API Key 可选 | LOCKET_LLM_API_KEY | — |

- 默认推荐 `glm`。容器里 Ollama 的地址换成 `http://host.docker.internal:11434/v1`。
- ASR 云端预设:`openai`(`/audio/transcriptions`,LOCKET_KEY_OPENAI,与 LLM 共用密钥)和 `custom`。
- 推荐模型名只是匹配提示,没匹配到时让用户从列表中选,不写死具体模型版本。
- `infer_provider(base_url)`:旧配置没有 `provider` 时按主机名推断,推断不出为 `custom`。
- OpenRouter OAuth PKCE(依据 openrouter.ai/docs/guides/overview/auth/oauth):
  1. `start_openrouter_login(callback_url)`:生成 `code_verifier`(`secrets.token_urlsafe(32)`)、`code_challenge = base64url(sha256(verifier))` 去掉 `=`、随机 `state`;待办登录只保存在服务进程内存里,10 分钟过期。返回 `https://openrouter.ai/auth?callback_url=...&code_challenge=...&code_challenge_method=S256&state=...&key_label=Locket`。
  2. 回调 `GET /oauth/openrouter/callback?code=&state=`(只接受本机请求):按 `state` 取出 verifier,`POST https://openrouter.ai/api/v1/auth/keys` body `{code, code_verifier, code_challenge_method:"S256"}`,取 `key`,写入 `.env` 的 `LOCKET_KEY_OPENROUTER`。state 不匹配或过期返回错误页,不发请求。
  3. 回调页跳回管理后台的记忆整理页,由用户选模型、测试、确认隐私后保存。
  - 回调地址是 `http://localhost:<port>/oauth/openrouter/callback`,OpenRouter 允许 localhost 回调。从其他机器访问管理后台时不提供登录按钮,改为粘贴 API Key。

### 配置项变化

```toml
[sources.mic]
enabled = true                # Mac/Windows 原生默认开启;容器里自动跳过

[llm]
provider = ""                 # glm | deepseek | openai | openrouter | ollama | custom;空 = 按 base_url 推断
base_url = ""
model = ""
api_key_env = ""
consent = false
consented = []                # 用户确认过隐私风险的服务商 id,Agent 只能切换到这些服务商

[asr.cloud]
provider = ""                 # openai | custom
```

- `consent` 仍是当前服务商的启动开关;`consented` 记录历史确认,供 Agent 切换时检查。用户本人保存云端服务商时同时写入两者。
- `sounddevice` 在 macOS 和 Windows 上作为默认依赖(平台标记),Linux 和容器里仍是可选的 `mic`。

### settings.py

- `config_target(cfg)`:要写的配置文件。优先 `cfg.config_path`;没有时写 `<data_dir>/locket.toml`(下次启动按原有查找顺序能找到)。`.env` 在配置文件同目录。
- `patch_config(path, changes: dict[段路径, 值])`:用 `tomlkit` 读出、修改、原子写回(临时文件 + `os.replace`),保留注释和顺序。写之前把修改合并进当前配置跑一遍 `_merge` 和 `_build` 校验,并检查 `check_consent`;失败则抛出 `SettingsError`,不写文件。
- `save_secret(env_path, name, value)`:写 `.env`(600),同时设置当前进程的环境变量,马上可用。`mask(value)` 返回 `••••末4位`。
- `env_overrides()`:列出当前生效的 `LOCKET_*` 配置变量名(不含值),用于界面提示。
- `load_config(path)` 支持显式路径,`Runtime` 重新加载时使用。
- 管理后台写入的密钥在容器里会落在 `/data/.env`(数据卷中,权限 600)。这改变了「容器里密钥不进数据卷」的原则:导出卷时会带走密钥。README 说明,并推荐容器里继续用 `locket.env`。

### Runtime 热切换(app.py、sources.py)

- `Runtime.apply(new_cfg)`:比较新旧配置,只重建变化的部分:
  - ASR 变化:`build_asr(new_cfg)`(本地模型首次转写时才加载),赋给 `Pipeline.asr`。工作线程每段读取一次 `self.asr`,所以切换发生在两个分段之间。
  - LLM 变化:`build_chat_client(new_cfg)`,赋给 `Summarizer.chat`,并调用 `DeviceHub.set_chat`(已连接设备的 Agent 一起替换,对话历史清空)。
  - 麦克风变化:交给 `SourceManager.apply`。
  - 总结间隔、录音保留时长:定时任务每轮读取 `rt.cfg`。
  - 监听地址、端口、数据目录变化需要重启,界面提示,不热切换。
- `SourceManager`:管理电脑麦克风的 asyncio 任务。`start(device)`、`stop()`、`pause()`/`resume()`(暂停 = 停止并关闭音频流,不改配置;恢复 = 按配置重新打开)。不可用(容器、缺依赖、无设备、无权限)时记录原因,不抛出,状态里显示 `error`。`list_devices()` 列出输入设备(名称、默认标记),没有 sounddevice 时返回空列表。
- `serve --source network` 时 `SourceManager` 标记为「本次禁用麦克风」,热加载不会打开它。
- 流式接入 `/ws/audio` 路由总是挂载,按 `rt.cfg.network_enabled` 在握手时决定是否接受(关闭码 4404)。

### admin.py(AdminService)

- 身份:沿用 `Principal`。`SCOPES` 增加 `admin`。管理后台的本机请求身份为 `Principal("owner", {read, write, admin, owner})`。
- `owner` 范围的令牌只能用命令行创建(`locket token add 我 --scope owner`,能在这台机器或容器里执行命令就是本人),网页和 MCP 都不能创建。用途:Docker 里宿主机浏览器的请求来自 Docker 网关,无法判定为本机,用户用这个令牌登录管理后台。owner 令牌自动带上 read、write、admin。用令牌访问时不提供 OpenRouter 登录(回调请求不带令牌),改为粘贴 API Key。
- 只读(需 `admin`):`get_settings()` 返回各模块的当前配置、可选项和状态,密钥只给 `set` 和末 4 位,外加 `env_overrides`、`modules`(audio 可用,image、video 规划中)、最近的管理操作。
- 可由 Agent 做(需 `admin`):`set_mic(enabled?, device?)`、`pause_listening(paused)`、`set_network(enabled)`、`set_asr_local(model, language?)`、`use_asr(provider)`(切到已确认且有密钥的云端 ASR,或切回本地)、`use_llm(provider, model?)`(只能切到 `consented` 中且有密钥的服务商,或本地服务商;不给 model 时用推荐名匹配)、`list_llm_models(provider)`、`approve_device(code)`、`remove_device(name)`、`forget_voiceprint()`。
- 只有本人(需 `owner`):`configure_llm(provider, base_url?, model, api_key?, consent)`、`configure_asr_cloud(...)`、`test_llm(...)`、`disable_llm()`、`add_token`、`revoke_token`、OpenRouter 登录。Agent 调用时抛 `OwnerOnly`,消息给出管理后台地址。
- 每次修改:`settings.patch_config` → `load_config(path)` → `Runtime.apply`。任何一步失败,文件不变、运行中的配置不变。
- 管理操作记录:表 `admin_log(id, at, actor, action, detail)`,`detail` 只写模块和非敏感参数(不含密钥、不含转写)。保留最近 200 条。

### admin_api.py(REST)

- 前缀 `/api/admin/`。读用 GET,写用 POST,body 为 JSON。
- 鉴权:`is_local_request` 为真 → owner;否则 Bearer 令牌需要 `admin`。
- CSRF 和 DNS 重绑定:所有 POST 必须带 `X-Locket-Admin: 1`(跨站表单无法加自定义头,跨站 fetch 会触发预检,服务端不回 CORS 头);owner 请求还要求 `Host` 是 `localhost`、`127.0.0.1` 或 `[::1]`(带端口),`Origin` 存在时必须与 Host 一致。
- 错误:`PermissionDenied` 403,`OwnerOnly` 403(带说明),`SettingsError`/`InvalidInput` 400。
- 记忆管理复用 `MemoryService`:`/api/admin/forget`、`/api/admin/keep`、`/api/admin/segments?since&until`(本人查看原始转写)。

### 管理后台网页(web/)

- `GET /` 返回 `web/index.html`;`/web/app.js`、`/web/style.css` 为静态文件。原看板的 Python 字符串页面删除。
- 单页,用 hash 路由:`#/overview`、`#/memories`、`#/sources`、`#/asr`、`#/llm`、`#/agents`、`#/devices`、`#/voice`、`#/privacy`。
- 从其他地址访问:先显示令牌输入框,令牌存 `sessionStorage`,请求时放在 `Authorization` 头,不放在 URL。
- 首次配置向导(需求 16.5):概览页检测 `llm` 未配置时显示。
- 页面所有文字中文;用 `textContent` 渲染数据,不用 `innerHTML` 拼接用户数据,防止转写内容注入脚本。

### 手机录音页(需求 1.6)

- `GET /record`:静态页。`getUserMedia` 取音频,AudioWorklet 降采样到 16kHz、16bit 单声道,通过 `/ws/audio?source=phone-<名称>` 发送,首帧为带令牌的 hello。页面显示连接和录音状态,可以暂停。
- 浏览器只在 HTTPS 或 localhost 下允许录音;页面检测到不可用时说明需要 HTTPS 隧道。

### 多模态预留(需求 18)

- 接口(只定义,不实现):`MediaSource` 产生 `MediaItem(kind="image"|"video", captured_at, path, mime)`;`Describer` 把图片或视频片段转成文字描述,描述作为一条 `segments` 进入现有整理流程(来源 kind 为 `camera`)。原件按录音同样的规则保留 24 小时。
- 当前版本只在 `get_settings().modules` 中列出 image、video,状态 `planned`,管理后台显示「暂未开放」。

### MCP 管理工具(需求 17)

- `get_settings`、`set_mic`、`pause_listening`、`set_network`、`set_asr`、`use_llm`、`list_llm_models`、`list_devices`、`approve_device`、`remove_device`、`forget_voiceprint`、`get_admin_log`。都需要 `admin`。
- stdio 模式(`locket mcp`)和 serve 不在同一进程,改不了运行中的配置。stdio 下管理工具只写配置文件,并在返回里说明「serve 需要重启才生效」;推荐 Agent 用 HTTP 模式 `/mcp` 做管理。

## 网络接入配置(需求 19)

### 局域网接入与服务内重启

- 管理后台「输入源 → 网络接入」:开关「允许局域网设备接入」写 `server.host`(`0.0.0.0` 或 `127.0.0.1`),属于需要重启的项。
- `network.py`:`lan_addresses()` 返回本机局域网 IPv4 地址。用 UDP socket `connect` 到一个公网地址取出本机出口地址(不发包),再补上 `getaddrinfo(hostname)` 里的私有地址;过滤回环、链路本地和 Tailscale 的 100.64/10。
- 服务内重启:`cli serve` 改为循环。每轮 `load_config` → `build_runtime` → `uvicorn.Server.serve()`。`Runtime.request_restart()` 设置标记,0.5 秒后让 uvicorn 优雅退出(先返回响应);退出后如果有标记就关闭数据库、重新加载配置、进入下一轮,否则结束。Ctrl-C 和 SIGTERM 不带标记,照常退出。同一进程内重启,`uv run` 和 Windows 控制台都不受影响,不需要 `exec`。
- 接口 `POST /api/admin/restart`(本人)。页面在重启后轮询 `/api/status`,恢复后刷新。容器里监听地址被 `LOCKET_SERVER_HOST` 固定,`env_overrides` 包含 `server.host`,开关显示为不可用并说明原因。
- 页面根据 `lan_addresses()` 和端口显示:流式接入 `ws://<IP>:<端口>/ws/audio`、小智 OTA `http://<IP>:<端口>/xiaozhi/ota/`。

### HTTPS 访问(Tailscale Serve、Funnel、其他隧道)

- `network.py` 的 `Tailscale`:通过命令行控制,命令执行器可注入(测试用假实现)。查找顺序:`PATH` 里的 `tailscale`,macOS 的 `/Applications/Tailscale.app/Contents/MacOS/Tailscale`,Windows 的 `C:\Program Files\Tailscale\tailscale.exe`。容器里不检测。
  - `status()`:`tailscale status --json` 取 `BackendState`、`Self.DNSName`、能力里是否有 `funnel`;`tailscale serve status --json` 取 `Web["<域名>:8443"].Handlers["/"].Proxy` 和 `AllowFunnel`。返回 `installed`、`running`、`dns_name`、`mode`(`off`|`serve`|`funnel`|`other`)、`url`、`funnel_allowed`。
  - HTTPS 端口:不覆盖任何已有条目。优先 8443;被占用时 Serve 依次尝试 9443、10443、10000、443,Funnel 只能用 8443、10000、443(Funnel 允许的端口)。都被占用时拒绝开启。实测:Mac 上 443 已给别的服务;Windows 上 443、8443、10000 全被占用,Serve 用 9443。状态里按「代理目标是 Locket 的本地端口」识别 Locket 自己的条目,不论在哪个端口。
  - `enable("serve"|"funnel", port)`:`tailscale serve|funnel --bg --yes --https=<选出的端口> http://127.0.0.1:<端口>`。`disable()`:按当前模式执行 `tailscale serve|funnel --https=<Locket 的端口> off`。只处理 Locket 自己的条目,不用 `reset`,不影响用户其他的 serve 配置。命令超时 20 秒,错误输出截断后返回给页面(例如 tailnet 没有开启 Funnel 权限)。
  - Tailscale 转发到 `127.0.0.1`,并带 `X-Forwarded-For` 和 `Tailscale-*` 头,`is_local_request` 已把这类请求视为外部访问,必须带令牌。所以不需要打开局域网接入。
- 配置 `[access] public_url = ""`:使用其他隧道时由用户填写(如 `https://locket.example.com`)。开启 Tailscale 时页面使用 Tailscale 的地址,否则使用这里的地址。`public_url` 只用于生成链接,不影响鉴权。
- Funnel 开启前,页面要求勾选确认:「Locket 将可以从公网访问。所有请求都需要令牌,但地址会被公开解析」。
- 管理接口:`GET /api/admin/access`(admin):局域网地址、端口、`host`、Tailscale 状态、`public_url`;`POST /api/admin/access/tailscale`(本人)`{mode: off|serve|funnel, confirm}`;`POST /api/admin/access/public_url`(本人)。不提供给 MCP:开放外部访问只能由本人操作。

### 添加手机(需求 19.4)

- `POST /api/admin/phone`(本人)`{name}`:创建令牌 `phone-<名称>`(不填时为 `phone`),范围只有 `write`。名称已被占用(含已吊销的令牌,名称在表里唯一)时依次尝试 `-2`、`-3`……,返回实际使用的名称;返回 `url = <HTTPS 地址>/record#token=<令牌>&name=<名称>` 和二维码 SVG。没有 HTTPS 地址时返回错误,提示先开启 Tailscale 或填写公网地址。
- 二维码用 `segno`(纯 Python,无其他依赖)生成 SVG,页面用 `<img src="data:image/svg+xml;base64,...">` 显示,符合 CSP 的 `img-src data:`。
- 录音页读取 `location.hash` 中的令牌和名称,保存到 `sessionStorage` 后用 `history.replaceState` 清除地址栏里的 `#...`,令牌不留在浏览历史里。`#` 后的内容浏览器不会发给服务器,也不会经过代理日志。
- 令牌列表里可以看到并吊销手机令牌。

## 一键接入 Agent(需求 17.4)
- `connect.py`(纯函数):`client_setups(token, port, server_dir)` 返回每个客户端的接入方式。地址用 `http://127.0.0.1:<端口>/mcp`(有的系统把 localhost 先解析成 ::1,服务只监听 IPv4 时会连不上)。HTTP 配置 `{"url": ..., "headers": {"Authorization": "Bearer <令牌>"}}`。
  - Kiro:安装链接 `https://kiro.dev/launch/mcp/add?name=locket&config=<encodeURIComponent(JSON)>`(kiro.dev/docs/mcp/share),配置带 `autoApprove` 只读工具;另给可粘贴到 `~/.kiro/settings/mcp.json` 的完整 JSON。这个链接经过 kiro.dev 网页,令牌会出现在它的网址里,界面上注明,介意就用复制 JSON 的方式。
  - Cursor:`cursor://anysphere.cursor-deeplink/mcp/install?name=locket&config=<URL 编码的 base64(JSON)>`。
  - VS Code:`vscode:mcp/install?<encodeURIComponent({"name":"locket","type":"http",...})>`。
  - Claude Code:`claude mcp add --transport http locket <地址> --header "Authorization: Bearer <令牌>"`。
  - Codex:`codex mcp add locket --env LOCKET_TOKEN=<令牌> -- uv run --directory "<server 目录>" locket mcp`(stdio;Codex 的 HTTP 模式只能从环境变量读令牌)。
  - 其他:HTTP 配置 JSON 和 stdio 配置 JSON。
- `AdminService.add_token` 返回值增加 `clients`;名称被占用(含已吊销)时用 `_free_token_name` 加序号,返回实际名称。命令行 `locket token add` 保持重名报错。
- 网页「新建令牌」先选客户端,自动填名称(kiro、claude-code……)并勾选 read、write。创建后显示令牌,以及所选客户端的按钮或命令,带「复制」按钮。链接全部由服务端生成,网页脚本里没有外部地址。

## 界面语言(需求 20)

- 网页:`web/i18n.js` 先于页面脚本加载。界面文字的中文原文就是键:`t("找到 {0} 个模型", n)`;英文词典 `UI`。服务端返回的文字用 `tb()`:先整句匹配 `BACKEND`,再按 `PATTERNS` 正则替换,最后替换其中的服务商名称;没有翻译的原样显示。静态 HTML 用 `data-t` 标记。语言保存在 `localStorage`,默认取 `navigator.language`。
- 词典由脚本从源码里提取中文字面量后生成,再人工校对。测试检查:脚本里没有未经 `t()` 的中文字面量、每个键都有英文、占位符一致。
- 命令行:`i18n.tr(中文, 英文)`,语言取 `LOCKET_LANG`,否则看 `LC_ALL`/`LC_MESSAGES`/`LANG` 或 Windows 区域设置,中文环境用中文,其余英文。
- 记忆正文里附加的「决定/我的待办/对方答应」标签按摘要本身的语言选择。
- 英文样例 `samples/demo-en.m4a`:两个 macOS 合成声音的英文对话。

## 网页录入声纹与自动打开管理后台(需求 11.5、16.6)

- 浏览器录音复用手机录音页的 `pcm-worklet.js`(16kHz、16bit 单声道)。录入页面录 20 秒,可以提前结束;测试录 6 秒。录完把 PCM 作为 `application/octet-stream` 上传。
- `POST /api/admin/voice/enroll`(本人)、`POST /api/admin/voice/test`(admin):请求体是原始 PCM,最大 4MB(约 2 分钟),同样要求 `X-Locket-Admin` 和同源检查。录入调用 `speaker.enroll`,有效语音不足 10 秒时返回 400 和原因;测试返回平均、最低、最高相似度和判断结果。声纹模型首次使用时下载(约 28MB),页面提示可能要等一会儿。
- `POST /api/admin/speaker`(admin)`{threshold, enabled}`:阈值 0.3 到 0.95,写入配置并立即生效(重建 labeler)。
- SpeakerLabeler 每次标注都从数据库读声纹,所以网页录入后马上生效,不需要重启。
- 自动打开:`serve` 第一轮启动时开一个后台线程,轮询 `http://127.0.0.1:<端口>/api/status`(最多 30 秒),成功后 `webbrowser.open("http://localhost:<端口>/")`。容器里、标准错误不是终端、或 `--no-browser` 时不打开。

## 我的多份声音样本(需求 11.6)

- 新表 `voice_samples(id, person, label, vector, dim, model, created_at)`,person 目前只有 `me`。打开数据库时,如果旧表 `voiceprints` 里有声纹而新表是空的,把它复制成第一份样本(备注「最初录入」),然后清空旧表。
- 每份样本仍是一次录音里各窗口向量的平均。打分:窗口向量和每份样本的余弦相似度取最大值,所以任何一种状态像你,就判断为「我」。
- 网页「声纹」页:样本列表(备注、录入时间、删除);「添加一份样本」录 20 秒并填写备注;测试显示最接近的样本。`POST /api/admin/voice/enroll?label=...` 增加一份;命令行 `locket voice enroll` 默认替换全部样本,加 `--add` 时增加一份。
- 删除最后一份样本等于删除声纹,之后不再标注说话人。
- 只采集用户本人的声音,不改变「不保存他人声纹」的原则。

## 立即整理(需求 3.8)

- `Summarizer.run_summary(now, settle=None)`:settle 为 0 时最后一段不再等「对话结束 2 分钟」。`Summarizer` 加一把锁,定时任务和手动整理不会同时调用模型;拿不到锁时手动整理等待,定时任务本轮跳过。
- `Summarizer.pending(now)`:还没整理的分段句数(游标之后)。
- `AdminService.organize_now(p)`(admin):没配置模型时报错;否则 `run_summary(now, settle=0)`,再 `run_profile(now, day=今天)`;返回 `{summaries, profile, pending}`,写操作记录。模型调用失败时返回已写入的条数和错误。
- 接口 `POST /api/admin/organize`、`GET /api/admin/organize`(待整理句数);MCP 工具 `organize_now`(admin)。页面:概览的「记忆整理」卡片和「记忆」页各一个按钮,旁边显示待整理句数,整理期间按钮显示「整理中…」。

## 本地语音识别模型的下载(需求 2.5 到 2.7)

- `asr_models.py`:模型目录 `CATALOG`(tiny、base、small、medium、large-v3-turbo、large-v3;约 75MB、145MB、460MB、1.5GB、1.6GB、3GB),每项标注在 CPU 上是否偏慢。仓库 id 沿用 faster-whisper 的对照表。
- `is_downloaded(name, root)`:`faster_whisper.utils.download_model(..., local_files_only=True)` 成功即已下载。
- 下载:`huggingface_hub.snapshot_download(repo, cache_dir=root, allow_patterns=faster-whisper 的文件列表, endpoint=镜像)`。进度按模型目录总字节数的增量估算(不依赖 huggingface_hub 内部的进度回调,xet 存储下回调不可靠),上限是目录里的大小。
- 下载时关闭 huggingface_hub 的 xet 分块传输(`HF_HUB_DISABLE_XET`):实测在国内网络下,不论官方地址还是镜像,xet 下载大文件都会卡住不动,普通 HTTP 能稳定下载(约 0.5MB/s)。
- `ModelDownloads`:每个模型一个后台线程,状态 idle | downloading(已下载字节、总字节)| done | error(原因)。同一模型不会重复下载。
- `AdminService.set_asr_local(model)`:模型已下载时立即切换(原行为);未下载时启动下载、记下「下载完成后切换到哪个模型和语言」,返回 `{downloading: true}`,配置不变。下载成功后在下载线程里执行切换(写配置、Runtime.apply),操作记录写发起人;失败则只记录错误。
- `LocalWhisperASR` 首次加载时如果本地没有模型(例如手工改了配置),也走同一个下载函数和镜像设置。
- 配置 `[asr] mirror = ""`:空为 Hugging Face 官方(或环境变量 HF_ENDPOINT),`https://hf-mirror.com` 为国内镜像。管理后台可以切换。
- 管理后台「语音识别」页:模型列表显示大小、已下载、偏慢提示;下载中每秒刷新进度条;失败时显示原因并建议切换镜像。

## 数据库 v3:记忆修改与活动(需求 21、22)
- 迁移前先用 SQLite 在线备份把原数据库复制到 `data/backups/before-v3-<时间>.sqlite3`。迁移 v2 → v3 重建 memories 表(CHECK 约束要加 `activity`,SQLite 只能重建),新增列 `edited_at`、`edited_by`。新增 `memories_au` 触发器:正文更新时同步 FTS。
- 新表 `memory_edits(id, memory_id → memories ON DELETE CASCADE, at, editor, reason, before_json)`。`before_json` 存修改前的正文、标题、详情和标签。只保留每条记忆最近 20 个版本。
- `Store.update_memory(id, editor, reason, text?, title?, details?, tags?)`:一个事务里写历史、改内容、替换给出的标签类型、删除旧向量。`Store.memory_history(id)`、`Store.revert_memory(id, edit_id, editor)`;恢复本身也记一条历史,可以再恢复回来。
- 转写分段(s:)不能修改。修改 m: 以外的 id 返回错误。

### 修改记忆(需求 21)
- `MemoryService.update_memory(p, id, text, title, decisions, my_todos, their_commitments, topics, people, reason)`,需要 `write`。只改给出的字段;正文 1 到 4000 字;交谈和摘要的正文改动后,决定和待办仍写在正文末尾(沿用 `render_text`)。修改者记为令牌名称。
- 管理后台用本人身份(`本人`)修改;`GET /api/admin/memories/{id}/history`、`POST /api/admin/memories/update`、`POST /api/admin/memories/revert`(本人)。
- MCP 工具 `update_memory`(write)。说明里要求 Agent 先向用户说明要改什么,并填写理由。
- 记忆条目返回 `edited_by`、`edited`(时间)。画像生成时,被修改过的材料行标注「(已更正)」,提示词加一句:标注已更正的内容以它为准,覆盖旧画像中的矛盾说法。被修改过的最新画像就是下一次生成时的「已有画像」。

### 活动记录(需求 22)
- 活动存为 `kind = "activity"` 的记忆:`title` 为一句话标题,`text` 为做了什么,`details` 为 `{"where": ..., "next": [...]}`,`covers_from/covers_to` 为时间段(不给时为写入时刻),标签用 topic 和 keyword。正文末尾追加「位置:」「下一步:」两行(中文或英文标签),关键词检索能找到。来源是 Agent 的令牌名称,即客户端。
- `MemoryService.log_activity(p, what, title?, where?, next?, started?, ended?, topics?)`;`find_activity(p, query, since, until, client?, limit)` 只查活动,`client` 按来源名称筛选;`get_timeline(p, date)` 按开始时间顺序列出当天的活动、交谈、摘要和观察(不含转写原文)。
- `get_day` 增加 `activities`;画像材料加入活动。
- `skills/locket/SKILL.md`(Agent Skills 格式:YAML 头含 name、description)放在仓库根目录。README 写各客户端放置位置。

## 语义检索(需求 23)
- `embed.py`:`Embedder` 协议(`embed(texts) -> np.ndarray`,每行 L2 归一化)、`FastEmbedder`(fastembed + onnxruntime,模型 `Qdrant/paraphrase-multilingual-MiniLM-L12-v2-onnx-Q`,缓存在 `data/models/embed`,加载时只用本地文件)。测试用假的向量模型注入。
- `SemanticSearch`:是否就绪(开启且模型已下载)、后台下载、补索引、查询、状态。serve 进程和 stdio MCP 进程各有一个;只有 serve 进程下载模型和补索引。
- 新表 `memory_vectors(id AUTOINCREMENT, memory_id UNIQUE → memories ON DELETE CASCADE, model, vector BLOB)`。修改记忆时删除它的向量。内存里缓存全部向量(几万条以内直接矩阵乘),表的行数或最大 id 变化时重新加载。
- 索引任务:定时任务每轮给没有向量(或模型不同)的记忆补向量,每批 32 条。嵌入文本为标题加正文。画像不建向量(实测笼统的画像对「爬山」「黄山」这类短查询的相似度高于真正相关的记忆)。
- 检索:有 query 且语义检索就绪时,关键词结果和语义结果用 RRF(k=60)合并,按合并分数排序;语义候选只取余弦相似度不低于阈值(默认 0.35,配置可调;实测相关文本 0.40 到 0.57,无关文本不超过 0.27)的前 50 条,并应用相同的类型、时间、主题、人物筛选。转写分段只参与关键词那一路。没有 query 或语义检索未就绪时,行为和现在一样(按时间从新到旧)。
- 配置 `[search] semantic = true`、`min_score = 0.35`。模型固定,不做配置项。下载用 fastembed 自己的下载(普通 HTTP,不用 xet),下载源用语音识别页设置的镜像;进度按目录字节数估算。serve 启动时开启但未下载就开始下载。管理后台「记忆整理」页加「语义检索」卡片:状态(已关闭、未下载、下载中、就绪)、开关、已索引条数。
- 测试里不下载模型:conftest 把模型当作未下载、拒绝下载;检索测试注入按概念词生成向量的假模型。

## 后台常驻(需求 24.1 到 24.3)
- `autostart.py`,每个平台一个类,接口 `install()`、`uninstall()`、`start()`、`stop()`、`status() -> {"installed", "running"}`。命令直接用当前虚拟环境的 Python 运行 `-m locket_server serve --no-browser --log-file <日志>`,不经过 uv。
  - macOS:`~/Library/LaunchAgents/dev.locket.server.plist`,`RunAtLoad`,`KeepAlive.SuccessfulExit = false`,工作目录为 server 目录。`start` 用 `launchctl bootstrap gui/<uid>`,`stop` 用 `bootout`。日志 `~/Library/Logs/Locket/locket.log`。
  - Windows:计划任务 `Locket`,登录时触发,使用 `pythonw.exe`(无窗口),失败后 1 分钟重启,最多 3 次。用 `schtasks /Create /XML`。日志在 `data/logs/locket.log`。
  - Linux:`~/.config/systemd/user/locket.service`,`Restart=on-failure`,`systemctl --user enable`;`start`/`stop` 用 `systemctl --user`。
- `install` 只登记,不启动;`start` 前检查端口,已被占用时提示先停止正在运行的服务。
- `serve --log-file`:把标准输出和错误输出重定向到文件(按 5MB 轮换,保留 3 份),日志里仍不写转写内容和密钥。
- 管理后台「隐私与通用」页:开机自动运行的开关(本人),`GET/POST /api/admin/autostart`。容器里隐藏。
- 测试:命令和文件内容用假的命令执行器检查,不真正注册。

## 安装脚本(需求 24.4)
- `install.sh`(macOS、Linux,提示按系统语言显示中文或英文)和 `install.ps1`(Windows,只用 ASCII 英文:`irm | iex` 和直接运行文件都不会有编码问题)放在仓库根目录。默认安装到 `~/Locket`(可用 `LOCKET_HOME` 改)。
- 安装目录必须是空目录或带 `.locket-install` 标记(脚本创建),否则拒绝,防止把 `LOCKET_HOME` 误设成已有目录时同步删除别的文件。是 git 仓库时提示用 `git pull`。
- 步骤:没有 uv 时用官方脚本安装;下载 `main` 分支的压缩包(可用 `LOCKET_REF` 指定版本,`LOCKET_ARCHIVE` 指定本地压缩包,用于测试);解压到临时目录后复制到安装目录,保留 `server/data`、`server/locket.toml`、`server/.env`;`uv sync`(Linux 加 `--extra mic`);询问是否开机自动运行;最后 `locket serve` 打开管理后台(已设为开机自动运行时用 `locket service start`)。
- 管道运行时(`curl | sh`)从 `/dev/tty` 读回答;没有终端时默认不开机运行。中文系统会问是否用国内镜像下载模型(设置 `HF_ENDPOINT`,后台服务也带上)。`LOCKET_NO_START=1` 时装完不启动(测试用)。
- 已在后台运行时(升级),装完重启后台服务。

## 持续集成与版本
- `.github/workflows/test.yml`:push 和 pull request 时在 ubuntu、macos、windows 上 `uv sync` 后 `uv run pytest -q`。Linux 安装 `libportaudio2`。
- 版本号仍为 0.1.0,`CHANGELOG.md` 按 Keep a Changelog 格式。打 tag 和发布 Release 由用户决定。

## 输入源分别暂停(需求 26)
- **Ingest**:`_paused: set[str]`(来源名,在 `_lock` 下读写)。`set_paused(name, on)` 更新集合,并让该名字下已打开的会话生效;`open()` 时按集合初始化 `state.paused`。`SourceState` 加 `paused`,`to_dict` 带上。
- **SourceSession**:`audio()` 在 `muted`(设备自己静音)或 `paused`(服务端暂停)时直接丢弃。`set_paused(on)`:暂停时 `segmenter.reset()` 丢弃没切完的音频,并调用 `notify({"type": "pause", "on": on})`。`notify` 由接入方设置,默认没有。
- **WebSocket(/ws/audio)**:连上后给会话设置 `notify`(通过 `call_soon_threadsafe` 放进异步队列,由一个发送任务写到连接上);`ready` 之后如果来源已暂停,立即补发一条 `pause`。小智设备不设置 `notify`。
- **电脑麦克风**:仍由 `SourceManager.pause/resume` 关闭和重新打开音频流(系统指示灯)。它在统一接口里的名字是 `mic`。
- **AdminService**:`input_sources()` 合并 `SourceManager` 状态(`mic`)和 `Ingest` 的各来源,字段:`name, kind, online, paused, muted, mode, last_audio_at`;已知来源 = 数据库里记录过的设备、手机、麦克风来源 ∪ 当前连接 ∪ `mic`。`pause_listening(p, paused, source=None)`:`source` 为空对全部已知来源生效;为 `mic` 走 `SourceManager`;其他名字必须是已知来源,否则报错并列出可选名字。返回 `{"ok", "mic", "sources"}`。
- **接口**:`POST /api/admin/listening {paused, source?}`;`GET /api/admin/inputs` 返回 `input_sources()`;MCP `pause_listening(paused, source=None)`;`get_settings.sources.inputs`。`Runtime.status()` 在 serve 进程里用实时的 `paused`,不等心跳。
- **网页**:概览页和「输入源」页列出每个来源的状态和按钮;顶部状态按「全部暂停 / 部分暂停 / 正在记录」显示。手机录音页处理 `pause` 消息:`on` 时 `serverPaused = true`、关闭麦克风、显示「电脑上已暂停这个输入源」,「继续」按钮提示先在电脑上恢复;`off` 时提示点「继续」重新开始(浏览器要求用户手势才能重新打开麦克风)。

## 多输入源重叠合并(需求 27)
- **配置**:`[sources.merge] enabled = true`、`min_similarity = 0.6`(0.3 到 0.95)。`Runtime.apply` 在它变化时更新 `Pipeline.merge`,立即生效。管理后台「输入源」页有开关和阈值;`AdminService.set_merge(enabled, min_similarity)` 写配置。
- **overlap.py**(纯函数):`normalize(text)` 转小写并去掉所有标点和空白;`coverage(a, b)` = `difflib.SequenceMatcher(autojunk=False)` 的匹配字符数 / 较短文本长度;`is_duplicate(a, b, min_similarity)` 要求两边规范化后都不少于 6 个字符且 `coverage >= min_similarity`;`MERGE_SLACK_S = 3.0`。
- **数据库 v5**:`segments` 加列 `heard_by TEXT`(逗号分隔的来源名,没有时为空)。迁移用 `ALTER TABLE`,不重建。`MemoryItem.heard_by` 返回列表。`Store.overlapping_segments(start, end, exclude_source_id)` 返回时间区间相交的转写行(按 `audio_id` 分组);`merge_heard_by(segment_ids, names)` 追加来源名;`replace_segments(old_ids, new_rows)` 在一个事务里删除旧行、写入新行并删除旧录音。
- **Pipeline._process**:ASR 和说话人标注完成、写库之前:
  1. 合并关闭或没有候选时,按原来的流程写入。
  2. 取其他来源、时间重叠的候选,按 `audio_id` 分组;对每组把文字拼起来算 `is_duplicate`,取覆盖度最高的一组。
  3. 没有重复:原样写入。
  4. 有重复且新的明显更完整(规范化长度大于旧的 1.15 倍)并且旧的还没被整理(最大 id 大于 `summarize` 任务的游标):用新的替换旧的,`heard_by` 为旧来源名加旧的 `heard_by`。
  5. 其他情况:丢弃新的(`discard_audio`),把新来源名加进旧行的 `heard_by`,`counts["merged"] += 1`。
  6. 无论哪种,`job.listener` 照常收到这段转写(小智唤醒词指令不受影响);被丢弃时 `segment_id` 用旧行的 id。
- **展示**:转写分段的 `heard_by` 出现在 MCP 和管理后台的结果里;记忆页的转写原文行显示「还被 X 听到」;`pipeline` 统计里有 `merged`。

## MCP 接入管理(需求 25)
- **权限**:`SCOPES = {read, write, delete, admin}`。`forget`、`delete_range` 需要 `delete`;本人(网页和命令行)、`locket ask` 和小智设备的记忆 Agent 都带 `delete`。数据库 v4:`tokens` 加列 `client`、`via`、`created_by`(默认空字符串,`ALTER TABLE`,不重建);迁移时给已确认的小智设备令牌加上 `delete`,其他令牌不变。确认新设备时令牌为 `read,write,delete`。
- **Host 头**:`http_routes` 一律关闭 MCP SDK 的 DNS 重绑定检查。实测:服务只监听本机时 SDK 只接受 Host 为 localhost,经 Tailscale 和局域网来的请求返回 421。改由 `BearerGuard` 要求每个请求带有效令牌:重绑定攻击的网页拿不到令牌,只会得到 401。
- **接入方式**(`AdminService.connection_options`):
  - `local`:`http://127.0.0.1:<端口>/mcp`,总是可用。
  - `lan`:已打开「允许局域网设备接入」且有局域网地址时可用,`http://<第一个地址>:<端口>/mcp`(其他地址也列出)。容器里不可用(看不到宿主机的地址)。
  - `tailscale`:Tailscale Serve 或 Funnel 已开启时可用,`<ts 地址>/mcp`。
  - `public`:Funnel 已开启或填写了公网地址时可用。
  - 不可用时返回 `reason` 和要去的页面。Kiro 选 `lan` 时返回不支持。
- **connect.py**:`client_setups(token, url, server_dir, stdio)` 按地址生成各客户端的接入方式;`stdio` 只在 `local` 且不在容器里时提供。Codex 远程用 `codex mcp add locket --url <地址> --bearer-token-env-var LOCKET_TOKEN`,并说明先设置环境变量(macOS/Linux 用 `export`,Windows 用 `setx`)。Kiro 配置文件位置同时写 macOS/Linux 和 Windows 的写法。`agent_prompt(scopes)` 返回中英文推荐提示词。
- **AdminService**:`connection_options`、`list_connections`、`create_connection(p, client, scopes, via, name, confirm)`、`update_connection(p, name, scopes)`、`rotate_connection(p, name, via?)`、`revoke_connection(p, name)`。本人不受限;带 `admin` 的 Agent:范围必须是自己范围的子集且不含 `admin`,只能看和操作 `created_by` 是自己的接入。`rotate` 用同名同权限生成新令牌,原地替换哈希,旧令牌立即失效;小智设备的令牌不能在这里重新生成(要重新配对)。原来的 `add_token` 改为调用 `create_connection`(客户端 `other`、方式 `local`)。
- **REST**:`GET /api/admin/connections/options`、`POST /api/admin/connections`、`POST /api/admin/connections/update`、`POST /api/admin/connections/rotate`、`POST /api/admin/connections/revoke`;`GET /api/admin/tokens` 增加 `client`、`via`、`created_by`。
- **MCP 管理工具**:`get_connection_options`、`list_connections`、`create_connection`、`rotate_connection`、`revoke_connection`(都需要 `admin`)。
- **命令行**:`locket connect add <客户端> [--name] [--scope read,write] [--via local|lan|tailscale|public] [--yes]`、`locket connect list`、`locket connect rotate <名称> [--via]`、`locket connect revoke <名称>`,以本人身份运行,输出令牌、地址、所选客户端的接入方式和推荐提示词。
- **网页**:「Agent 与令牌」页的「接入 Agent」卡片增加权限四项和接入方式(显示是否可用和原因);结果里显示令牌、地址、客户端接入方式和推荐提示词(带复制)。「已有接入」表格显示客户端、方式、创建者,可以勾选修改权限、重新获取、吊销。

## 以后再做:打通其他产品的记忆(2026-12-02 讨论)

定位是「耳朵加大脑」:自带的记忆中心保留并作为默认选项,外部系统只做补充。按优先级:

1. 活动记录:新增记忆类型 activity(产品、位置或恢复链接、时间段、做了什么、下一步),MCP 工具 log_activity、find_activity、get_timeline;add_observation 支持指定时间和标签。
2. 通用技能 `locket-memory/SKILL.md`(Agent Skills 开放标准,Claude Code、Codex、Cursor、Hermes 等通用):开始工作前查 Locket,完成工作时写活动记录,问「在哪做的」时查时间线。各产品一页接入说明;Hermes cron、Amazon Quick 定时 Agent 配每日推送模板。
3. 记忆去向接口 MemorySink:写入自带库的同时同步到外部记忆中心,删除也同步。先做 Basic Memory(写 Markdown)和 Graphiti(按事件写入,保留时间线),再看 OpenMemory。
4. 输入源:接收 Omi 等开源采集设备的内容。
5. 云端产品(Amazon Quick、WorkBuddy 云端、Meta Muse):需要公网 HTTPS 和 OAuth,Muse 待官方开放接口。

## 以后再做:识别其他人(2026-12-03 讨论)

1. 经对方同意后录入熟人的声纹,转写和交谈记忆里显示名字而不是「他人」。需要先修改隐私原则(product.md、需求 11.3、隐私说明),设计好同意的记录方式和对方要求删除时的流程。
2. 自动区分没录过的人(「他人 A」「他人 B」):需要说话人分离聚类,准确度明显低于声纹比对,重依赖(见下面的 WhisperX 评估)。放在第 1 步之后再评估。

## 以后再做:WhisperX 作为可选 ASR(2026-11-30 评估)

- WhisperX(BSD-2)= faster-whisper + VAD 批量推理 + wav2vec2 强制对齐 + pyannote 多人分离。
- 本轮不纳入。Locket 已经用 faster-whisper 和 Silero VAD;批量提速针对 GPU 上的长音频,对实时短分段和 CPU 帮助很小;多人分离与「只分我/他人」的决定不符,还要用户注册 Hugging Face 并同意 pyannote 协议。代价是引入 torch、transformers、pyannote(安装体积多出数百 MB 到 1GB 以上,Docker 镜像约翻倍),中文对齐模型为 large 规格。
- 价值在于更准的词级时间戳,能减少说话人交界处一两个字归错。以后作为可选 ASR 提供方接入:`asr.provider = "whisperx"`,依赖放可选组 `uv sync --extra whisperx`,默认仍是 faster-whisper,核心不改。适合有 NVIDIA 显卡、需要整理长录音或会议多人分离的用户。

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

## 接口契约与术语统一(需求 28)

### 错误契约
- 新增 `errors.py`:`STATUS_CODES`(状态码 → 默认错误码)、`RECORDING_MESSAGES`、`error_body(code, message, params, retry)`、`json_error(status, code, message, *, params, retry, headers)`。所有 JSON 错误响应的形状统一为:
  `{"error": "人类可读说明", "code": "permission_denied", "params": {...}, "retry": false}`
  `error` 字符串保留一个版本(旧客户端读它),新客户端读 `code`;`params` 只放可翻译的插值参数,不放转写内容、令牌或密钥。
- **稳定错误码**(三端共用):`invalid_input`、`invalid_json`、`unauthorized`、`token_required`、`permission_denied`、`owner_only`、`consent_required`、`host_not_allowed`、`csrf_header_missing`、`cross_origin_denied`、`not_found`、`conflict`、`payload_too_large`、`unsupported_media_type`、`service_unavailable`、`upstream_error`、`server_error`;录音通道:`recording_unauthorized`、`recording_forbidden`、`recording_paused`、`recording_disabled`、`recording_unavailable`、`invalid_recording`、`recording_too_large`、`recording_conflict`、`pairing_expired`、`pairing_conflict`。
- **重试语义**:`retry` 默认按状态码(4xx 为 false、5xx 为 true),`recording_paused` 和 `recording_disabled` 显式为 false。4xx 同时带 `X-Locket-Retry: no` 头;设备通道保留 `X-Locket-Error: <code>` 头。旧桌面客户端和固件只读状态码与 `X-Locket-Error`,行为不变。
- **落地位置**:`admin_api.py` 的 `ApiError` 增加 `code`,`_error()` 改走 `json_error()`,保留 `need_token`、`owner_only`、`consent_required` 旧字段一个版本;`app.py` 增加 `HTTPException` 与 `RequestValidationError` 处理器,把看板、录音通道和其他模块抛出的异常统一成上面的 body;`mcp_server.py` 的 `ToolError` 文案带错误码(形如 `[permission_denied] 说明`)。

### 状态接口
- `GET /api/recordings/status` 返回 `{ready, version, paused_reason, source_name, server_time, server_time_ms, timezone}`。`paused_reason` 为 `null`、`"paused"` 或 `"disabled"`;`source_name` 对所有客户端返回(不再只给手机);`server_time` 是用户时区的 ISO 8601,`server_time_ms` 是毫秒时间戳。暂停或关闭时仍返回 503,body 里 `ready` 为 false。

### 分页
- 统一参数:`limit`(默认 20,上限 100)、`offset`(默认 0);统一响应:`{"items": [...], "has_more": bool, "next_offset": int | null}`。
- 覆盖 HTTP 接口 `/api/admin/search`、`/api/admin/trash`、`/api/admin/log`、`/api/admin/segments`、`/api/memories`、`/api/commitments`,以及 MCP 的 `search_memory`、`list_commitments`、`list_topics`、`list_people`、`list_sources`、`find_activity`、`list_projects`。已有的 `items` 包装保持字段名不变,只补 `has_more` 与 `next_offset`;MCP 的 `list_projects` 返回键从 `projects` 统一为 `items`。
- 默认值:MCP 检索工具(`search_memory`、`find_activity`)保留 `limit=10`,清单类工具默认 20,上限都是 100。`/api/admin/projects` 是目录型接口(最多 100 条并附带合并建议数),不做分页。
- 存储层对应补 `offset`:`tag_counts`、`source_counts`、`list_projects`、`admin_log`。

### 时间与时区
- 数据库仍存 UTC(不变)。响应里的时间统一为用户时区的 ISO 8601(带偏移),时区取 `cfg.tzinfo()` / `service.tz`;状态、设置、列表响应在顶层带 `timezone`(IANA 名称)。
- 前端 `format.ts` 接受可选时区,优先用服务端 `timezone`,没有时用浏览器时区。

### 语言
- MCP:`compute_pending_actions` 和 `check_policy_update` 按语言生成中英文消息;工具显式传 `lang` 时用它,否则 HTTP 传输看 `Accept-Language`,stdio 默认 `zh`。`_locket_update` 附带的消息同样按语言。
- 错误:统一带 `code`,文案保持服务端语言;录音通道的说明有中英文两版(`RECORDING_MESSAGES` / `RECORDING_MESSAGES_EN`),按 `Accept-Language` 选择。客户端按 `code` 显示本地化文案,未知 code 回退到服务端 `error` 文本。
- 客户端:桌面端和手机录音页请求带 `Accept-Language`。

### 术语
- `docs/GLOSSARY.md`:中英术语表,覆盖导航、动作、状态和错误。
- 导航与命令面板从同一份定义生成,名称和顺序一致。
- 「删除」:可恢复的写「移入回收站」,不可恢复的写「永久删除」并在确认框标注「不可恢复」;MCP 工具描述区分两类。

### 前端不再硬编码
- 语音识别推荐与语言列表改用 `settings.asr.recommended_for_language` 和 `settings.asr.language_catalog`。
- 声纹朗读文本只在后端定义一处,桌面客户端从 `/api/admin/voice` 的 `sample_text` 读取。

## 测试策略

- store、config、令牌范围、切段逻辑用纯单元测试。
- ASR 和 LLM 用假实现。真实模型只在一个标记为 `slow` 的集成测试里跑,默认不运行(`uv run pytest -m slow` 才运行)。
- MCP 工具用进程内调用测试,覆盖越权拒绝。
- 跨平台规则(文件名不含冒号、UTF-8)有专门的测试。

## 设备端

设备端使用小智官方固件,不修改,见「小智设备接入」一节。原先计划的自研固件(PlatformIO、拨动开关静音、PSRAM 缓存)已取消;断线缓存等能力留给以后的补丁插件。

## MCP 上下文按任务取证

- 先确定授权、项目和问题再查；继续或切换项目时带项目标识调用交接。近期录音与对话用当前上下文按需查，不是每次会话的固定前置调用。
- 读取路径使用已入库数据和索引，不调用生成式模型。整理结果携带可追溯依据；按 ID 读取仍须检查相应分类权限，工作依据不等同于录音原文。已有读取字段与权限保持兼容。
- 分阶段实施：先统一读取与依据回查，再验证精确命中和排序，最后扩展通用上报。详见 [MCP 上下文开发设计](../../../docs/MCP_CONTEXT_DESIGN.zh-CN.md)。

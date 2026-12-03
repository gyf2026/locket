# 交接说明

给接手开发的人或模型。读完这份文档加 `.kiro/` 下的文件,就可以继续开发,不需要之前的对话。

## 项目目标
参加 Kiroween 2026 黑客松(kiroween.devpost.com),**提交截止 2026-12-04**(请到 Devpost 核实具体时刻和时区)。单人参赛。项目 Locket:ESP32-S3 设备采集声音,电脑本地转写和总结,通过 MCP 为所有个人 Agent 提供记忆,Agent 也能写入观察。建议参赛分类 Frankenstein,最终以官方规则为准。

## 评审要点(来自 2025 年规则解读,2026 年需对照官方规则)
- 三项等权:潜在价值、Kiro 的使用深度、质量与设计。
- 必须有公开仓库和 OSI 开源许可证(已加 MIT)。
- 仓库根目录必须有 `.kiro/` 且不被 `.gitignore` 忽略(已确认没有忽略)。
- 3 分钟以内的演示视频,评委要能安装并运行项目。
- 需要一份说明,讲清楚怎么用 Kiro 的 specs、hooks、steering、MCP。
- **没有硬件的评委必须能完整体验**,所以电脑麦克风和音频文件输入是必做项。

## 当前状态(2026-11-24)
已完成:
- 工作区初始化,git 仓库已创建。
- `server/`:uv 项目(Python 3.12),依赖已安装:mcp、faster-whisper、fastapi、uvicorn、sounddevice、numpy、httpx、pytest、pytest-asyncio。**还没有任何业务代码。**
- `.kiro/steering/`:product.md、tech.md、structure.md。
- `.kiro/specs/memory-hub/`:requirements.md、design.md、tasks.md(所有任务未开始)。
- 开发板已识别,见 `docs/HARDWARE.md`。
- 根目录 `.venv`:装了 esptool 和 platformio,用于固件烧录。

未开始:全部业务代码、固件、README、演示材料。

## 2026-11-24 用户确认的决定

- 本轮范围:tasks.md 第 0 到 6 项(电脑端、看板、Docker 部署、端到端演示)。固件和提交材料之后再做。
- 跨平台:macOS、Windows 原生和 Docker。Docker 要保证数据持久化。
- Whisper 用 `small`。
- 本地 LLM 是可选支持项,测试阶段全部用云端 LLM。
- 长期画像:每天从前一天的摘要里提炼一次。
- 删除确认放在 `locket ask` 的命令行交互里;MCP 的 `forget` 直接按 id 删除。
- 要做状态看板;Agent 也能通过 MCP 的 `get_status` 读取状态。
- 音频来源和 ASR 提供方都由配置选择。云端 ASR 是用户自选的增强,启用前必须确认隐私风险。

## 当前状态(2026-11-24 晚)

- 任务 0 到 5、6.2 完成,`uv run pytest` 197 个测试通过,`-m slow` 的真实 Whisper 测试通过。
- 已用真实 Whisper small 和 GLM 5.4 跑通:文件输入、WebSocket 设备模拟(含静音)、定时摘要、MCP stdio 与 HTTP、看板、SIGTERM 正常退出。
- 一条命令演示:`cd server && uv run locket demo`(麦克风:`--mic 15`)。
- LLM 配置在 `server/locket.toml`,密钥在 `server/.env`,都不提交。
- Whisper 模型在 `server/data/models`(用 `HF_ENDPOINT=https://hf-mirror.com` 下载)。
- 任务 6.1 已在 Windows 11(Docker Desktop 29.9.3)上验证,2026-11-25,测试目录 `D:\其他AI项目\Kiroween-Locket`:
  - Windows 原生:240 个测试通过;`locket demo` 跑通(中文输出正常,模型经 hf-mirror 下载)。
  - Docker:镜像 1.59GB,健康检查 healthy;宿主机看板无令牌返回说明页(401),带令牌 200;容器内转写 4 条;宿主机经 MCP HTTP 检索和写入正常,无令牌 401;`down` 后 `up` 数据和模型都在;`stop` 0.5 秒正常退出(exit 0);不挂卷启动时打印警告。
  - 实测发现 Dockerfile 的 `VOLUME` 会产生匿名卷让持久化检查失效,已去掉。
  - 环境注意:通过 SSH 登录时 Docker Desktop 的凭据助手报 `A specified logon session does not exist`,无法拉取镜像。需要拉取或构建时要在桌面会话里执行(测试时用一次性计划任务)。`up`、`exec` 等不拉取镜像的命令可以直接在 SSH 里运行。
  - Windows 上 Docker 卷 `locket-data` 里保留了测试数据和 464MB 的模型;测试令牌已吊销。
- 麦克风输入只用假设备测过,真实麦克风需要用户运行 `locket demo --mic 15` 确认(macOS 会请求麦克风权限)。

## 记忆增强(2026-11-25 凌晨,任务 9)

- 索引:主题/人物/关键词标签,按日期 `get_day`,`list_topics`、`list_people`,检索可按标签和类型筛选。
- 区分说话人:只分「我」和「他人」(用户决定先不细分对方是谁)。`locket voice enroll` 录入声纹,模型 sherpa-onnx CAM++(28MB,在 `server/data/models/speaker/`)。
- 交谈记忆:有他人说话时整理成 conversation,含决定、我的待办、对方答应。
- 补缺口:`locket keep`、`locket forget --since --until`。
- 用 macOS 合成语音实测:两人对话 4 句全部标对说话人,GLM 生成的交谈记忆结构正确。**真实人声没测过**,需要用户录入自己的声纹,用 `locket voice test` 校准阈值(默认 0.7)。
- 已知误差:说话人交替处的一两个字可能归错。

## 小智设备接入(2026-11-25,任务 7)

- 方案:设备跑小智官方固件不改,Locket 实现小智 OTA 和 WebSocket 协议(`server/src/locket_server/xiaozhi.py`)。7.1 到 7.6a 完成,用模拟设备(真实 Opus 编解码)测过配对、录音入库、唤起词问答、语音确认删除。
- 真机联调(7.7)进行中:新板(MAC 见用户本地记录),板上是用户自编的小智 2.0.5,开机找不到已保存的 Wi-Fi。
- 刷机前的整片闪存备份:`~/locket-backups/` 下(文件名带设备 MAC)(16MB,不在仓库里)。恢复:`esptool.py --port /dev/cu.usbmodem101 write_flash 0 <备份文件>`。
- 本地 TTS 模型 MeloTTS zh_en 在 `server/data/models/tts/`(182MB)。

## 方案调整与管理后台(2026-11-30,任务 10)
用户决定(详见 steering 和 requirements 需求 15 到 18):
- 产品定位改为通过音频、图片、视频整理日常记忆;本次只交付音频,图片和视频在管理后台和 MCP 里显示「暂未开放」。
- ASR 默认本地 faster-whisper,可选云端。
- 记忆整理默认推荐云端:内置 GLM、DeepSeek、OpenAI、OpenRouter 预设,另有 Ollama 和自定义地址。OpenRouter 支持 OAuth PKCE 登录。云端启用前必须勾选隐私确认。
- 电脑麦克风(Mac、Windows)默认开启,是主要输入;保留流式接入(ESP32、小智、手机浏览器 `/record`)。
- 所有模块可以在管理后台 `http://localhost:8765/` 管理,也可以由带 `admin` 范围的 Agent 通过 MCP 管理。填写密钥、首次确认云端隐私、创建令牌只能由本人完成。Docker 或远程访问时用命令行创建的 `owner` 令牌登录。

已完成(10.1 到 10.9,362 个测试通过):
- `providers.py` 服务商预设与 OpenRouter PKCE;`settings.py` 用 tomlkit 保留注释写配置;`Runtime.apply` 热切换 ASR、LLM、麦克风;`sources.py` 麦克风启停、暂停;`admin.py`、`admin_api.py` 管理业务层与 REST(防 DNS 重绑定和 CSRF);MCP 管理工具;`web/` 管理后台和手机录音页。
- 实测:`locket demo`(真实 Whisper 加 GLM)通过;临时数据目录下启动 serve,用无头 Chrome 截图检查了各页面,用 Chrome 的假麦克风跑通了手机录音页(连接、录音、暂停)。
- 10.10 已在 Windows 11 笔记本(SSH 主机名见用户的 ~/.ssh/config,需要 Mac 上开着 Tailscale;仓库 `D:\其他AI项目\Kiroween-Locket`)验证,2026-11-30:
  - 代码用 git bundle 传过去再快进合并,不经过远程仓库。PowerShell 5 脚本要带 UTF-8 BOM,否则中文路径乱码。
  - Windows 原生:363 个测试通过;`locket demo` 通过;serve 默认打开麦克风(listening),暂停和恢复正常;选择麦克风设备正常。
  - 实测修了两个问题:Windows 上同一麦克风在 MME、DirectSound、WASAPI 下重复出现,按名称打开会报错,改为只列默认接口的设备并用「名称, 接口」选择;JSON 响应补上 `charset=utf-8`,否则 PowerShell 把中文按 Latin-1 解码。
  - Docker:镜像 1.59GB(用一次性计划任务在桌面会话里构建),healthy;宿主机无令牌访问管理接口 401;`owner` 令牌可以配置 Ollama(容器里自动换成 host.docker.internal)和通用设置,写入 `/data/locket.toml`;owner 令牌不能在网页上再创建 owner 令牌(400);`read,admin` 令牌做本人操作 403;通过 MCP HTTP 调用 `set_network` 成功;`down` 后 `up` 配置和旧数据都在;`stop` 0.6 秒,exit 0。测试令牌已吊销,测试配置已恢复。

注意:
- 用户现有的 `server/locket.toml` 没有 `provider` 和 `consented`,`provider` 会按地址推断为 glm;`consented` 为空,所以 Agent 还不能切换到 GLM,用户在管理后台保存一次即可。
- 测试里 `tests/conftest.py` 禁止打开真实麦克风。手工试 serve 时如果不想开麦克风,加 `--source network`。
- 容器里通过管理后台填写的密钥写在 `/data/.env`(数据卷里,权限 600),导出卷时会带走,README 要说明。

## 网络接入配置(2026-11-30,任务 11)
- 管理后台新增「网络接入」页:局域网接入开关(改 `server.host`,用「重启服务」按钮在同一进程内重启)、Tailscale Serve/Funnel 开关、其他隧道的公网地址、「添加手机」(只有 write 的令牌,链接里令牌在 `#` 后,附二维码)。都只有本人能操作,不提供给 MCP。
- Tailscale:不覆盖已有条目、不执行 reset。自动选空闲 HTTPS 端口(优先 8443;Funnel 只能 8443、10000、443)。Mac 的 443 被另一个服务(→ 127.0.0.1:8642)占用;Windows 的 443、8443、10000 都被占用,Serve 实际用 9443,Funnel 不可用。
- 实测:Mac 上开 Serve 后经 `https://<Mac 的 Tailscale 域名>:8443` 访问,无令牌 401;无头 Chrome 打开手机链接,安全上下文、地址栏里的令牌被清除、音频到达服务端;重启按钮正常。Windows 上局域网开关加重启后监听 0.0.0.0,局域网 IP 无令牌 401;Serve 用 9443,开关后原有配置不变。
- 测试结束后两台机器的 Tailscale Serve 配置都已恢复原样。

## 提交材料(2026-11-30,任务 8)
- `README.md`(英文,给评委)和 `README.zh-CN.md`;`docs/ARCHITECTURE.md`(英文,含 mermaid 架构图);`docs/PRIVACY.md`(按当前行为重写);`docs/KIRO.md`(英文,Kiro 使用说明);`docs/VIDEO_SCRIPT.md`(分镜,中英旁白)。
- 截图 `docs/images/` 用 `locket demo` 的样例数据在临时目录生成,不含真实密钥、Tailscale 域名和个人记忆。
- README 里的参赛分类(Frankenstein)、Devpost 规则都要用户核对。

## 定位与路线图(2026-12-02)
- 用户决定定位为「耳朵加大脑」:自带记忆中心保留并作为默认,外部记忆中心和其他产品只做补充。已写进 product.md、design.md「以后再做:打通其他产品的记忆」、README 路线图。
- 调研过的同类开源项目:OpenMemory/mem0、Graphiti、Basic Memory(AGPL-3.0)、ClawMem(MIT);采集侧的直接竞品是 Omi(MIT,开源可穿戴)。这次提交不做,赛后按 design.md 的顺序做。

## 提交前(2026-12-03 晚)
- 截止:2026-12-04 14:00 太平洋时间 = 北京时间 12-05 06:00。建议 12-04 22:00 前提交。
- `docs/DEVPOST.md`:表单各栏的英文草稿,含第三方组件披露和评委测试说明;视频链接和奖励奖项链接待填。
- `docs/VIDEO_SCRIPT.md`:按当前功能更新(网页声纹、自动打开后台、英文界面、Kiro 接入)。
- 12-03 新增:网页录入/测试声纹与阈值、启动自动打开后台、暂停状态即时显示、英文排版修正、语音识别模型后台下载(关闭 xet)。

## 待办(用户)
- [ ] 真手机录音:在管理后台「网络接入」开启 Serve(手机需要装 Tailscale 并登录同一账号),点「添加手机」,用手机扫码录音。
- [ ] 用真实声音测试声纹:`locket voice enroll`、`locket voice test`(自己和别人各一次),根据相似度决定是否调整阈值 0.7。
- [ ] 在浏览器打开管理后台,实际走一遍 OpenRouter 登录(需要 OpenRouter 账号),以及 GLM、DeepSeek 的密钥配置。
- [ ] 真实麦克风:`uv run locket serve`,macOS 会请求麦克风权限;在管理后台暂停和恢复,确认系统麦克风指示灯随之变化。

## 下一步(按顺序)
1. 用户:核对 Devpost 规则和截止时间;决定是否把 Locket 接入 Kiro 的工作区 MCP 配置(视频里要用);录视频;公开仓库。
2. 7.7、7.8 小智真机联调,降为可选项,有时间再做。

## 时间安排建议
- 11-30:任务 10 完成(除 Docker 和 Windows 回归)。
- 12-01:Docker 和 Windows 回归,README 和隐私说明。
- 12-02:Kiro 使用说明、视频脚本、录视频;有余力再做小智真机。
- 12-03:公开仓库(先问用户)、Devpost 提交。留出缓冲。

## 必须遵守的约定
- 所有设计取舍和范围见 `.kiro/steering/` 与 `.kiro/specs/`。改动设计时同步更新 spec,这些文件本身就是 Kiro 使用深度的证据。
- 不要把 `.kiro` 加进 `.gitignore`。
- 不要推送到远程仓库、不要公开仓库、不要修改 MCP 的用户级配置,这些都要先问用户。
- 安装大型依赖、删除文件之前先问用户。
- 日志里不输出转写内容和密钥。

## 需要记录的 Kiro 使用情况(写提交说明用)
- Steering:产品原则、技术约定、目录结构。
- Specs:需求、设计、任务清单,任务驱动开发。
- Hooks:计划加两个,保存 `server/` 下的 Python 文件时自动运行相关测试;修改 `design.md` 时提醒同步 `tasks.md`。尚未创建。
- MCP:项目本身就是一个 MCP 服务器。可以另外在 Kiro 里接入它,演示 Kiro 自己读取记忆。
- 开发过程中遇到的问题和 Kiro 的帮助,随手记在 `docs/KIRO_NOTES.md`(尚未创建)。

## 已知风险
- 时间紧(约 10 天)。
- 固件部分有不确定性:屏幕驱动、麦克风型号和引脚都未确认。
- 本地 Whisper 的首次模型下载需要联网,并且体积较大。测试里不要依赖它。
- `faster-whisper` 在 macOS 上走 CPU,`small` 模型在 M5 上应该够用,但没有实测。若速度不够,换 `base`。
- 官方规则页(kiroween.devpost.com)当时返回 403,没有读到原文。提交前必须由用户核对规则。

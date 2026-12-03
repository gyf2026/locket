# Kiro 使用记录

写提交说明用。记录开发中 Kiro 的哪些功能起了作用、遇到了什么问题。

## Steering

- `product.md`、`tech.md`、`structure.md`、`workflow.md` 每次对话自动加载。新会话不需要重新交代背景。
- 用户确认跨平台部署后,先把约定写进 `tech.md`(pathlib、UTF-8、文件名不含冒号、sounddevice 可选、容器数据目录 `/data`),之后所有模块都按这些约定写,没有再返工。

## Specs

- `requirements.md` → `design.md` → `tasks.md`,按任务顺序开发,每完成一项勾选并提交一次。
- 设计改动都先写进 spec 再改代码。例如:
  - 中文检索:FTS5 默认分词器对中文无效,改用 `trigram`,少于 3 个字时退回 `LIKE`。
  - 令牌存储从 TOML 改为 SQLite,CLI 增删令牌不需要改写用户的配置文件。
  - 新增需求 8(状态看板)和需求 9(跨平台部署)。
  - 密钥除环境变量外允许放 `.env`(权限 600,被 git 忽略),配合 `locket llm setup`。

## Hooks

- `server-tests-on-save`:保存 `server/` 下的 Python 文件后运行快速测试。
- `design-sync-reminder`:修改 `design.md` 或 `requirements.md` 后,提醒核对 `tasks.md`。实际触发了 4 次,每次都发现了需要同步的地方:
  - 切段器拆成独立模块后,任务 3.1 的描述过时。
  - ASR 增加噪声过滤后,任务 2.2 没有体现。
  - 新增 `locket llm setup` 后补了任务 4.1a。
  - Docker 配置方式确定后,任务 6.1 补上 `locket.env` 和令牌说明页,并补上需求编号 8.3。

- 记忆增强(任务 9)前先和用户确认方案:说话人分离的范围从「我/A/B」缩小为「我/他人」,省掉说话人分离模型,只用声纹模型。需求 10 到 12 和设计先写进 spec,hook 提醒后补齐了 tasks.md 的任务 9.1 到 9.7。

## MCP

- 项目本身是 MCP 服务器,提供 7 个工具,支持 stdio 和 Streamable HTTP。
- `locket token add` 会打印可以直接粘贴的 MCP 配置。下一步可以接入 Kiro,演示 Kiro 自己读取记忆(需要用户同意修改 MCP 配置)。

## 开发中遇到的问题

- `mcp` 2.x 把 `FastMCP` 改名为 `MCPServer`。查看已安装 SDK 的源码后按新 API 实现,HTTP 模式的身份从 `Context.headers` 里的 Bearer 令牌解析。
- faster-whisper 的 `decode_audio` 与 PyAV 19 不兼容(`metadata_errors` 参数被移除),改为直接用 PyAV 解码和重采样。
- Hugging Face 下载卡住,改用 `HF_ENDPOINT` 镜像;模型下载完成后改为 `local_files_only` 离线加载。
- Whisper 识别中文常输出繁体。先识别语言,中文时加简体提示词。
- 切段器在开头就是语音时把噪声底估成了语音能量,导致整段漏掉。改为只在非语音帧上更新噪声底;持续的大噪声交给 Whisper 自带的 Silero VAD 过滤。
- 合成语音实测时,说话人交界处的字被归错。按「中点所在窗口的平均分」打分时,交界窗口同时包含两个人的声音,分数被拉向中间;改成取中心最近的窗口后,4 句全部标对。
- 看板页面写在 Python 字符串里,JS 中的 `"\\n"` 被 Python 转成了真换行,页面脚本报语法错误。用 `node --check` 发现,加了测试防止再犯。
- Windows Docker 验证:Kiro 通过 SSH 远程执行 PowerShell。SSH 会话里 Docker 凭据助手不可用,改为用一次性计划任务在用户的桌面会话中构建,执行后删除任务。实测还发现 Dockerfile 里的 `VOLUME` 会让「未挂载卷」的警告失效,已修正。

## 方案调整(2026-11-30)
- 用户调整方向后,先改 steering(product、tech、structure)和 requirements、design,再写代码。新增需求 15 到 18,任务 10.1 到 10.10。
- `design-sync-reminder` hook 又起了作用:设计里补了「owner 令牌」(Docker 里宿主机请求来自网关,无法判定为本人,管理后台没法填密钥),hook 提醒后补了任务 10.5a。
- 服务商鉴权查了 OpenRouter 的官方文档(OAuth PKCE,`POST /api/v1/auth/keys`,允许 localhost 回调,有无回调的复制授权码模式),据此实现网页登录和命令行登录。
- 管理后台的页面放在静态文件里,不再写在 Python 字符串里(之前出过转义 bug)。测试检查:node 语法检查、不用 innerHTML、没有内联脚本和样式(CSP 会拦)、不依赖外部资源。
- 用无头 Chrome 截图检查页面,发现两个渲染 bug(嵌套数组只展开一层、null 被当成文字显示),修复后重新截图确认。用 Chrome 的假麦克风和 DevTools 协议驱动手机录音页,确认音频到达服务端、暂停后标记静音。

## 网络接入与提交材料(2026-11-30)
- 需求 19(网络接入)先写进 spec,hook 提醒后补了任务组 11。Tailscale 的 serve/funnel 命令按官方文档实现;读 `tailscale serve status --json` 时发现用户的 443 已给别的服务用,设计改为不覆盖已有条目。Windows 实测发现 443、8443、10000 都被占用,又改成自动选空闲端口。
- 用户提出是否引入 WhisperX:读了它的 README、pyproject 和对齐代码后评估,结论和理由写进 design.md「以后再做」。
- README 截图用 demo 的样例数据在临时目录生成。截图时发现记忆卡片把待办显示了两遍(存储的文本末尾附带了待办),顺手修复。

## 语音识别模型下载(2026-12-03)
- 用户发现切换到 large-v3 后没有下载过程:模型在第一次转写时才加载,切换只改了配置。改为切换前先在后台下载、显示进度,完成后才切换。
- 实测下载卡在 2MB:huggingface_hub 默认的 xet 分块传输在这台机器的网络下下载 model.bin 不动,官方地址和 hf-mirror 都一样;关闭 xet 后普通 HTTP 稳定下载。用对照实验(官方/镜像 × xet 开/关)和 curl 测速定位,写进 design.md。

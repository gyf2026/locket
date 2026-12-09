# 术语表（GLOSSARY）

界面文字、MCP 工具描述和文档统一用这里的叫法。新增或改名前先改这里，再改代码：

- 网页词条：`web-ui/src/i18n/zh_en.ts`（通用）、`journal_dict.ts`（日志页）、`console_dict.ts`（控制台）
- 桌面端词条：`desktop/src/i18n.js`
- MCP 工具描述：`server/src/locket_server/mcp_server.py`
- 导航名称：`web-ui/src/lib/nav.tsx`（侧栏、命令面板、页签共用同一份）

英文界面使用「English」列；新增界面文字必须同时补英文（`server/tests/test_web.py::test_every_ui_string_has_english` 会检查）。
接口字段和错误码见 [API_CONTRACT.md](API_CONTRACT.md)。

## 删除与恢复

| 中文 | English | 含义 | 用在哪 |
|---|---|---|---|
| 移除 | Remove | 只去掉主题或人物标签，记忆保留 | 日志页 › 主题、人物 |
| 移入回收站 | Move to Trash | 可恢复；回收站保留 30 天，原始录音文件在删除时立即清除 | 记忆、主题或人物的相关记忆、工作进展关联的记忆 |
| 永久删除 | Delete permanently | 不可恢复 | 回收站（单条 / 清空）、声纹样本、声纹、画像条目、工作进展记录 |
| 回收站 | Trash | 存放已删除的记录，可恢复或永久删除 | 系统与数据 › 备份与回收站 |

同一个动作在三端用同一个词：MCP 的 `forget` 是「移入回收站」，`delete_work_update`、`delete_profile_fact`、`forget_voiceprint` 是「永久删除」。

## 录音与麦克风

| 中文 | English | 含义 |
|---|---|---|
| 暂停接收 / 恢复接收 | Pause Receiving / Resume Receiving | 服务端停止 / 恢复接收所有设备上传 |
| 暂停麦克风 / 恢复麦克风 | Pause mic / Resume mic | 本机只暂停电脑麦克风 |
| 电脑麦克风 | Laptop mic | 本机麦克风这一路输入 |
| 正在记录 | Recording | 麦克风状态 |
| 已暂停 | Paused | 麦克风状态 |
| 已关闭 | Off | 麦克风状态 |
| 已启用本地客户端 | Local client active | 麦克风状态：录音由桌面客户端接管 |
| 不可用 | Unavailable | 麦克风状态 |
| 不使用 | Not used | 麦克风状态 |
| 正在打开 | Starting | 麦克风状态 |
| 服务未运行 | Service not running | 麦克风状态 |
| 服务端已暂停接收 | Server reception paused | 输入源表格里非麦克风来源的状态 |

麦克风状态在「电脑麦克风」卡片和输入源表格里用同一套文案（`web-ui/src/lib/format.ts` 的 `micStateLabel`）。

## 整理

| 中文 | English | 含义 |
|---|---|---|
| 立即整理 | Organize now | 手动触发记忆整理 |
| 整理中… | Organizing… | 整理进行中，按钮不可点 |
| 重试整理 | Retry organizing | 上次整理失败后的按钮文字 |
| 待整理 | Pending organize | 有内容等待整理 |

## 数据对象

| 中文 | English | 说明 |
|---|---|---|
| 记忆 | Memory | 整理后的摘要、交谈、观察等条目 |
| 主题 | Topic | 记忆的标签，可移除 |
| 人物 | Person | 记忆里提到的人，可移除 |
| 来源 | Source | 记忆来自哪个设备、麦克风、文件或 Agent |
| 画像条目 | Profile fact | 长期画像里的结构化事实 |
| 声纹 | Voiceprint | 区分「我」和「他人」的说话人模型 |
| 声纹样本 | Voice sample | 录入声纹用的录音 |
| 录音 | Recording | 一段原始音频 |
| 转写 | Transcription | 录音转成的文字 |
| 工作进展 | Work update | Agent 记录的一条项目进展 |
| 项目 | Project | 工作进展所属的项目 |
| 令牌 | Token | 访问令牌，带权限范围 |
| 配对 | Pairing | 桌面客户端通过一次性链接取得令牌 |

## 输入源类型

| 中文 | English |
|---|---|
| 麦克风 | Microphone |
| 设备 | Device |
| 写入 Agent | Writing Agent |
| 系统 | System |

## 导航名称

日志页（`JOURNAL_NAV`）：

| 中文 | English | 分组 |
|---|---|---|
| 时间线 | Timeline | 日常 |
| 待办与决定 | Commitments & Decisions | 日常 |
| 项目进展 | Projects | 日常 |
| 检索 | Search | 探索 |
| 问记忆 | Ask Locket | 探索 |
| 主题 | Topics | 探索 |
| 人物 | People | 探索 |
| 来源 | Source | 探索 |
| 长期画像 | Long-term profile | 我的 |

控制台（`CONSOLE_NAV` 与 `CONSOLE_TABS`）：

| 页面 | English | 页签 |
|---|---|---|
| 概览 | Overview | 无 |
| 录音与设备 | Recording & Devices | 设备列表 Devices · 网络接入 Network access · 收音设置 Recording Settings |
| 模型与处理 | Models & Processing | 记忆整理与问答 Memory Organization & Q&A · 语音转写 Transcription · 声纹 Voiceprint · 检索与播报 Search & Speech |
| 外部Agent集成 | External Agent Integrations | 无 |
| 系统与数据 | System & Data | 隐私与通用 Privacy & settings · 导入与导出 Import and export · 备份与回收站 Backups & Trash |

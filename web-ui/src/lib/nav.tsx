// 导航名称的单一数据源：侧栏、模块栏、命令面板和页签都从这里取名。
import type { ReactNode } from "react";
import {
  Activity,
  BookOpen,
  Bot,
  ClipboardCheck,
  Clock,
  Cpu,
  FileAudio,
  FolderGit2,
  FolderOpen,
  Globe,
  HardDrive,
  Layers,
  LayoutGrid,
  ListTodo,
  MessageSquare,
  Mic,
  Settings2,
  Sparkles,
  Users,
  type LucideIcon,
} from "lucide-react";
import type { ConsoleFeatureModule, ConsoleNavRoot, ConsoleView, JournalView } from "../router";

export interface NavItem<V extends string> {
  view: V;
  /** 中文名称，渲染时用 t() 翻译。 */
  label: string;
  /** 悬停说明，渲染时用 t() 翻译。 */
  description?: string;
  /** 所属分组（日志页的侧栏分组名，命令面板里显示为副标题）。 */
  group: string;
  /** 命令面板的搜索关键词。 */
  keywords: string;
  icon: ReactNode;
  hash: string;
}

export interface NavTab {
  tab: string;
  label: string;
  keywords: string;
  hash: string;
}

const icon = (Icon: LucideIcon) => <Icon className="h-4 w-4" aria-hidden="true" />;

export const JOURNAL_NAV: NavItem<JournalView>[] = [
  { view: "overview", label: "概要", description: "待办、项目进展、值得留意与活动总结", group: "", keywords: "overview highlights digest 概要 重点", icon: icon(Sparkles), hash: "#/journal/overview" },
  { view: "timeline", label: "按时间线", description: "按时间顺序回顾所有类型的记忆", group: "", keywords: "timeline journal date 时间线 日期", icon: icon(BookOpen), hash: "#/journal/timeline" },
  { view: "agents", label: "Agent 来源", description: "按接入的 Agent 查看上报记录与同步状态", group: "按来源", keywords: "agent source materials Agent 来源 上报", icon: icon(Bot), hash: "#/journal/agents" },
  { view: "timeline", label: "录音来源", description: "按设备、按天查看原始录音与逐句转写", group: "按来源", keywords: "recording source audio transcripts 录音 转写 来源", icon: icon(FileAudio), hash: "#/journal/timeline?section=transcript" },
  { view: "todos", label: "待办", description: "我的待办事项与他人承诺", group: "按类型", keywords: "todo commitments tasks 待办 承诺", icon: icon(ListTodo), hash: "#/journal/todos" },
  { view: "projects", label: "项目", description: "跨 Agent 归集的项目进展与交接", group: "按类型", keywords: "projects handoff progress 项目 进展 交接", icon: icon(FolderGit2), hash: "#/journal/projects" },
  { view: "dialogues", label: "对话", description: "未关联具体项目的独立 Agent 对话", group: "按类型", keywords: "dialogues Agent 对话", icon: icon(MessageSquare), hash: "#/journal/dialogues" },
  { view: "scheduled", label: "定时任务", description: "Agent 的定时同步与巡检任务汇总", group: "按类型", keywords: "scheduled cron sync timer 定时 任务 同步 巡检", icon: icon(Clock), hash: "#/journal/scheduled" },
  { view: "conversations", label: "声音转写", description: "录音整理后的摘要与对话时间线", group: "按类型", keywords: "transcripts 交谈 声音转写", icon: icon(FileAudio), hash: "#/journal/conversations" },
  { view: "settings", label: "录音整理设置", description: "调整录音整理周期、语义分片与整理规则", group: "按类型", keywords: "recording organize settings 录音 整理 周期 分片 规则", icon: icon(Settings2), hash: "#/journal/settings" },
  { view: "people", label: "人物", description: "从转写与记忆中提取的人物关系", group: "按类型", keywords: "people relationships 人物 关系", icon: icon(Users), hash: "#/journal/people" },
  { view: "review", label: "需要确认", description: "核对冲突争议、敏感记忆、项目合并与转写校对", group: "记忆管理", keywords: "review approve merge 校对 确认 合并", icon: icon(ClipboardCheck), hash: "#/journal/review" },
  { view: "organize", label: "整理进度", description: "查看待整理数量并手动整理或重建记忆库", group: "记忆管理", keywords: "organize progress 立即整理 历史 重整", icon: icon(Sparkles), hash: "#/journal/organize" },
  { view: "context", label: "上下文与事实", group: "记忆仓库", keywords: "context facts entities evidence metrics projects commitments search 上下文 事实 对象 依据 交接 待办 检索 观测", icon: icon(Layers), hash: "#/journal/context" },
  { view: "ask", label: "问记忆", group: "记忆仓库", keywords: "ask ai chat qa 问答 问记忆", icon: icon(MessageSquare), hash: "#/journal/ask" },
];

/** V7 控制台一级固定为三项：运行概览、功能设置、系统与数据 */
export const CONSOLE_NAV: NavItem<ConsoleNavRoot>[] = [
  {
    view: "overview",
    label: "运行概览",
    group: "控制台",
    keywords: "overview health status alerts console 运行 概览 健康 告警 控制台",
    icon: icon(Activity),
    hash: "#/console/overview",
  },
  {
    view: "features",
    label: "功能设置",
    group: "控制台",
    keywords: "features scenes models agents sources network devices 场景 功能 模型 授权 设备",
    icon: icon(LayoutGrid),
    hash: "#/console/models",
  },
  {
    view: "system",
    label: "系统与数据",
    group: "控制台",
    keywords: "system privacy general autostart transfer export import backup update 系统 隐私 迁移 备份 更新",
    icon: icon(HardDrive),
    hash: "#/console/system",
  },
];

/** 「功能设置」顶部五个模块，顺序从左至右固定 */
export const CONSOLE_FEATURE_MODULES: Array<{
  key: ConsoleFeatureModule;
  view: ConsoleView;
  label: string;
  keywords: string;
  icon: ReactNode;
  hash: string;
}> = [
  {
    key: "models",
    view: "models",
    label: "模型设置",
    keywords: "models scenes components llm organize search tts asr voiceprint 模型 任务 场景 组件 整理 检索 转写",
    icon: icon(Cpu),
    hash: "#/console/models",
  },
  {
    key: "agents",
    view: "agents",
    label: "Agent 接入管理",
    keywords: "agents tokens mcp cursor claude kiro codex permissions 授权 接入 令牌",
    icon: icon(Bot),
    hash: "#/console/agents",
  },
  {
    key: "devices",
    view: "devices",
    label: "终端接入管理",
    keywords: "devices capture mic phone windows mac 设备 采集 录音 手机 桌面 麦克风",
    icon: icon(Mic),
    hash: "#/console/devices",
  },
  {
    key: "network",
    view: "devices",
    label: "网络管理",
    keywords: "network lan tailscale funnel public https remote 网络 接入 局域网 公网",
    icon: icon(Globe),
    hash: "#/console/devices?tab=network",
  },
  {
    key: "sources",
    view: "sources",
    label: "资料管理",
    keywords: "sources folders images vision ocr input roots 资料 目录 图片 视觉 索引",
    icon: icon(FolderOpen),
    hash: "#/console/sources",
  },
];

/** V7 控制台各页面下的页签 */
export const CONSOLE_TABS: Record<"models" | "devices" | "system", NavTab[]> = {
  models: [
    { tab: "scenes", label: "快速设置", keywords: "scenes components features prepare 场景 组件 准备", hash: "#/console/models?tab=scenes" },
    { tab: "organize", label: "记忆整理设置", keywords: "llm organizer rules routes 模型 记忆整理 规则", hash: "#/console/models?tab=organize" },
    { tab: "media", label: "检索设置", keywords: "semantic search 检索", hash: "#/console/models?tab=media" },
    { tab: "asr", label: "语音转写设置", keywords: "asr speech recognition whisper sensevoice 语音识别 转写", hash: "#/console/models?tab=asr" },
  ],
  devices: [
    { tab: "devices", label: "已接入设备", keywords: "clients devices 连接", hash: "#/console/devices" },
    { tab: "add", label: "添加设备", keywords: "pair 配网 配对 添加终端", hash: "#/console/devices?tab=add" },
    { tab: "capture", label: "收音设置", keywords: "mic 录音 麦克风 缓存 合并 上传", hash: "#/console/devices?tab=capture" },
    { tab: "playback", label: "播报设置", keywords: "tts narrate 朗读 语音合成", hash: "#/console/devices?tab=playback" },
  ],
  system: [
    { tab: "general", label: "通用与隐私", keywords: "privacy general autostart 隐私 通用", hash: "#/console/system?tab=general" },
    { tab: "maintenance", label: "系统维护", keywords: "doctor update restart 诊断 体检 重启 更新 卸载", hash: "#/console/system?tab=maintenance" },
    { tab: "transfer", label: "导入与导出", keywords: "transfer export import archive 导入 导出 迁移", hash: "#/console/system?tab=transfer" },
    { tab: "recovery", label: "备份与回收站", keywords: "backup restore trash 备份 恢复 回收站", hash: "#/console/system?tab=recovery" },
  ],
};

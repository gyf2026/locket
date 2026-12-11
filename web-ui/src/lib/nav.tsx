// 导航名称的单一数据源:侧栏、命令面板和页签都从这里取名,避免同一个页面出现两种叫法(需求 28.8)。
import type { ReactNode } from "react";
import {
  BookOpen,
  ClipboardCheck,
  Users,
  Bot,
  Cpu,
  FileAudio,
  FolderGit2,
  HardDrive,
  Layers,
  ListTodo,
  MessageSquare,
  Mic,
  Terminal,
  Settings2,
  Sparkles,
  type LucideIcon,
} from "lucide-react";
import type { ConsoleView, JournalView } from "../router";

export interface NavItem<V extends string> {
  view: V;
  /** 中文名称,渲染时用 t() 翻译。 */
  label: string;
  /** 所属分组(日志页的侧栏分组名,命令面板里显示为副标题)。 */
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
  { view: "overview", label: "概要", group: "", keywords: "overview highlights digest 概要 重点", icon: icon(Sparkles), hash: "#/journal/overview" },
  { view: "timeline", label: "按时间线", group: "", keywords: "timeline journal date 时间线 日期", icon: icon(BookOpen), hash: "#/journal/timeline" },
  { view: "agents", label: "Agent 来源", group: "按来源", keywords: "agent source materials Agent 来源 上报", icon: icon(Bot), hash: "#/journal/agents" },
  { view: "timeline", label: "录音来源", group: "按来源", keywords: "recording source audio transcripts 录音 转写 来源", icon: icon(FileAudio), hash: "#/journal/timeline?section=transcript" },
  { view: "todos", label: "待办", group: "按类型", keywords: "todo commitments tasks 待办 承诺", icon: icon(ListTodo), hash: "#/journal/todos" },
  { view: "projects", label: "项目", group: "按类型", keywords: "projects handoff progress 项目 进展 交接", icon: icon(FolderGit2), hash: "#/journal/projects" },
  { view: "dialogues", label: "对话", group: "按类型", keywords: "dialogues Agent 对话", icon: icon(MessageSquare), hash: "#/journal/dialogues" },
  { view: "conversations", label: "声音转写", group: "按类型", keywords: "transcripts 交谈 声音转写", icon: icon(FileAudio), hash: "#/journal/conversations" },
  { view: "people", label: "人物", group: "按类型", keywords: "people relationships 人物 关系", icon: icon(Users), hash: "#/journal/people" },
  { view: "review", label: "需要确认", group: "记忆管理", keywords: "review approve merge 校对 确认 合并", icon: icon(ClipboardCheck), hash: "#/journal/review" },
  { view: "settings", label: "整理设置", group: "记忆管理", keywords: "llm organizer qa settings 整理 模型 规则 问答 设置", icon: icon(Settings2), hash: "#/journal/settings" },
  { view: "context", label: "上下文与事实", group: "记忆仓库", keywords: "context facts entities evidence metrics projects commitments search 上下文 事实 对象 依据 交接 待办 检索 观测", icon: icon(Layers), hash: "#/journal/context" },
  { view: "ask", label: "问记忆", group: "记忆仓库", keywords: "ask ai chat qa 问答 问记忆", icon: icon(MessageSquare), hash: "#/journal/ask" },
];

export const CONSOLE_NAV: NavItem<ConsoleView>[] = [
  { view: "overview", label: "概览", group: "控制台", keywords: "overview status console 概览 控制台", icon: icon(Terminal), hash: "#/console/overview" },
  { view: "devices", label: "录音与设备", group: "控制台", keywords: "devices xiaozhi esp32 network tailscale funnel lan phone mic 设备 网络 手机 录音", icon: icon(Mic), hash: "#/console/devices" },
  { view: "models", label: "模型与处理", group: "控制台", keywords: "models llm asr voice semantic tts 模型 语音 声纹 检索", icon: icon(Cpu), hash: "#/console/models" },
  { view: "agents", label: "外部Agent集成", group: "控制台", keywords: "agents tokens mcp cursor claude kiro codex 令牌", icon: icon(Bot), hash: "#/console/agents" },
  { view: "system", label: "系统与数据", group: "控制台", keywords: "system privacy general autostart transfer export import backup 系统 隐私 迁移 备份", icon: icon(HardDrive), hash: "#/console/system" },
];

/** 控制台各页面下的页签;概览和外部Agent集成没有页签。 */
export const CONSOLE_TABS: Partial<Record<ConsoleView, NavTab[]>> = {
  devices: [
    { tab: "devices", label: "设备列表", keywords: "devices list 设备 列表", hash: "#/console/devices?tab=devices" },
    { tab: "network", label: "网络接入", keywords: "network lan tailscale funnel 网络 接入", hash: "#/console/devices?tab=network" },
  ],
  models: [
    { tab: "asr", label: "语音转写", keywords: "asr speech recognition whisper sensevoice 语音识别 转写", hash: "#/console/models?tab=asr" },
    { tab: "voice", label: "声纹", keywords: "voiceprint speaker enroll 声纹 说话人", hash: "#/console/models?tab=voice" },
    { tab: "media", label: "检索与播报", keywords: "semantic search tts 检索 播报", hash: "#/console/models?tab=media" },
  ],
  system: [
    { tab: "general", label: "隐私与通用", keywords: "privacy general autostart 隐私 通用", hash: "#/console/system?tab=general" },
    { tab: "transfer", label: "导入与导出", keywords: "transfer export import 导入 导出 迁移", hash: "#/console/system?tab=transfer" },
    { tab: "recovery", label: "备份与回收站", keywords: "backup restore trash 备份 恢复 回收站", hash: "#/console/system?tab=recovery" },
  ],
};

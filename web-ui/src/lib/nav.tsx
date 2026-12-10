// 导航名称的单一数据源:侧栏、命令面板和页签都从这里取名,避免同一个页面出现两种叫法(需求 28.8)。
import type { ReactNode } from "react";
import {
  BookOpen,
  Bot,
  ClipboardCheck,
  ListChecks,
  Cpu,
  FolderKanban,
  HardDrive,
  Hash,
  Layers,
  MessageSquare,
  Mic,
  Search,
  Terminal,
  UserCircle2,
  Users,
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
  { view: "timeline", label: "时间线", group: "日常", keywords: "timeline journal memories 记忆 时间线", icon: icon(BookOpen), hash: "#/journal/timeline" },
  { view: "context", label: "上下文与事实", group: "日常", keywords: "context facts entities evidence metrics 上下文 事实 对象 依据 观测", icon: icon(Layers), hash: "#/journal/context" },
  { view: "commitments", label: "待办与决定", group: "日常", keywords: "commitments todo decisions 待办 决定", icon: icon(ClipboardCheck), hash: "#/journal/commitments" },
  { view: "projects", label: "项目进展", group: "日常", keywords: "projects 项目 进展", icon: icon(FolderKanban), hash: "#/journal/projects" },
  { view: "search", label: "检索", group: "探索", keywords: "search find filter 检索 搜索", icon: icon(Search), hash: "#/journal/search" },
  { view: "ask", label: "问记忆", group: "探索", keywords: "ask ai chat qa 问答 问记忆", icon: icon(MessageSquare), hash: "#/journal/ask" },
  { view: "topics", label: "主题", group: "探索", keywords: "topics tags 主题 标签", icon: icon(Hash), hash: "#/journal/topics" },
  { view: "people", label: "人物", group: "探索", keywords: "people persons 人物", icon: icon(Users), hash: "#/journal/people" },
  { view: "sources", label: "来源", group: "探索", keywords: "sources devices agents origin 来源 设备", icon: icon(Layers), hash: "#/journal/sources" },
  { view: "recent-focus", label: "近期关注", group: "我的", keywords: "recent focus priorities 近期关注", icon: icon(ListChecks), hash: "#/journal/recent-focus" },
  { view: "profile", label: "长期画像", group: "我的", keywords: "profile facts 画像 长期画像", icon: icon(UserCircle2), hash: "#/journal/profile" },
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
    { tab: "capture", label: "收音设置", keywords: "mic input sources merge 收音 输入源 麦克风", hash: "#/console/devices?tab=capture" },
  ],
  models: [
    { tab: "llm", label: "记忆整理与问答", keywords: "llm organizer qa 记忆整理 问答", hash: "#/console/models?tab=llm" },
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

// 导航名称的单一数据源：侧栏、模块栏、命令面板和页签都从这里取名。
import type { ReactNode } from "react";
import {
  Activity,
  BookOpen,
  Bot,
  ClipboardCheck,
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

/** V7 控制台一级固定为三项：运行概览、场景与功能、系统与数据 */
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
    label: "场景与功能",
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

/** V7「场景与功能」顶部六个模块，顺序从左至右固定 */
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
    label: "模型与任务",
    keywords: "models scenes components llm organize search tts asr voiceprint 模型 任务 场景 组件 整理 检索 播报 转写 声纹",
    icon: icon(Cpu),
    hash: "#/console/models",
  },
  {
    key: "agents",
    view: "agents",
    label: "Agent 与授权",
    keywords: "agents tokens mcp cursor claude kiro codex permissions 授权 接入 令牌",
    icon: icon(Bot),
    hash: "#/console/agents",
  },
  {
    key: "sources",
    view: "sources",
    label: "资料目录",
    keywords: "sources folders images vision ocr input roots 资料 目录 图片 视觉 索引",
    icon: icon(FolderOpen),
    hash: "#/console/sources",
  },
  {
    key: "network",
    view: "devices",
    label: "网络接入",
    keywords: "network lan tailscale funnel public https remote 网络 接入 局域网 公网",
    icon: icon(Globe),
    hash: "#/console/devices?tab=network",
  },
  {
    key: "all",
    view: "all",
    label: "全部功能",
    keywords: "all modules features enabled status 全部 功能 模块 状态",
    icon: icon(LayoutGrid),
    hash: "#/console/all",
  },
  {
    key: "devices",
    view: "devices",
    label: "设备与采集",
    keywords: "devices capture mic xiaozhi esp32 phone windows mac 设备 采集 录音 手机 桌面 麦克风",
    icon: icon(Mic),
    hash: "#/console/devices",
  },
];

/** V7 控制台各页面下的页签 */
export const CONSOLE_TABS: Record<"models" | "network" | "system", NavTab[]> = {
  models: [
    { tab: "scenes", label: "场景与组件", keywords: "scenes components features prepare 场景 组件 准备", hash: "#/console/models?tab=scenes" },
    { tab: "organize", label: "记忆整理", keywords: "llm organizer rules routes 模型 记忆整理 规则", hash: "#/console/models?tab=organize" },
    { tab: "media", label: "检索与播报", keywords: "semantic search tts narrate 检索 播报", hash: "#/console/models?tab=media" },
    { tab: "asr", label: "语音转写", keywords: "asr speech recognition whisper sensevoice 语音识别 转写", hash: "#/console/models?tab=asr" },
    { tab: "voice", label: "声纹管理", keywords: "voiceprint speaker enroll pending 声纹 说话人", hash: "#/console/models?tab=voice" },
  ],
  network: [
    { tab: "network", label: "局域网与 Tailscale", keywords: "lan tailscale serve funnel 局域网 私网", hash: "#/console/devices?tab=network" },
    { tab: "public", label: "公网访问", keywords: "public url https token protection 公网 访问 保护", hash: "#/console/devices?tab=public" },
  ],
  system: [
    { tab: "general", label: "隐私与通用", keywords: "privacy general autostart doctor update 隐私 通用 诊断 更新", hash: "#/console/system?tab=general" },
    { tab: "transfer", label: "导入与导出", keywords: "transfer export import archive 导入 导出 迁移", hash: "#/console/system?tab=transfer" },
    { tab: "recovery", label: "备份与回收站", keywords: "backup restore trash 备份 恢复 回收站", hash: "#/console/system?tab=recovery" },
  ],
};

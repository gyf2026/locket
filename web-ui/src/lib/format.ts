import type { Lang } from "../i18n";
import type { MemoryItem, MicState } from "./types";

export type TranslateFn = (key: string, ...args: Array<string | number>) => string;

export function fmtTime(iso: string | null | undefined, lang: Lang = "zh"): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(lang === "en" ? "en-US" : "zh-CN", { hour12: false });
}

export function fmtClock(iso: string | null | undefined, lang: Lang = "zh"): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleTimeString(lang === "en" ? "en-US" : "zh-CN", {
    hour12: false,
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function fmtDurationClock(totalSeconds: number): string {
  const s = Math.max(0, Math.floor(totalSeconds));
  const hrs = Math.floor(s / 3600);
  const mins = Math.floor((s % 3600) / 60);
  const secs = s % 60;
  const pad = (n: number) => String(n).padStart(2, "0");
  return hrs > 0 ? `${pad(hrs)}:${pad(mins)}:${pad(secs)}` : `${pad(mins)}:${pad(secs)}`;
}

export function fmtBytes(bytes: number | null | undefined): string {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let value = bytes;
  let i = 0;
  while (value >= 1024 && i < units.length - 1) {
    value /= 1024;
    i++;
  }
  return `${value.toFixed(i ? 1 : 0)} ${units[i]}`;
}

export function todayStr(timeZone?: string): string {
  const d = new Date();
  if (timeZone) {
    try {
      const parts = new Intl.DateTimeFormat("en", { timeZone, year: "numeric", month: "2-digit", day: "2-digit" })
        .formatToParts(d);
      return ["year", "month", "day"].map((type) => parts.find((part) => part.type === type)?.value).join("-");
    } catch {
      // A server without an IANA timezone can still use the browser's calendar.
    }
  }
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

export function shiftDate(dateStr: string, deltaDays: number): string {
  const parts = dateStr.split("-").map(Number);
  if (parts.length !== 3 || parts.some((n) => Number.isNaN(n))) {
    return todayStr();
  }
  const d = new Date(parts[0], parts[1] - 1, parts[2] + deltaDays);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

export function splitTags(input: string): string[] {
  return input
    .split(/[,，、]/)
    .map((s) => s.trim())
    .filter(Boolean);
}

export function splitLines(input: string): string[] {
  return input
    .split(/\r?\n/)
    .map((s) => s.trim())
    .filter(Boolean);
}

export function kindLabel(kind: string, t: TranslateFn): string {
  const map: Record<string, string> = {
    conversation: t("交谈"),
    summary: t("摘要"),
    observation: t("观察"),
    profile: t("画像"),
    segment: t("转写"),
    activity: t("活动"),
  };
  return map[kind] ?? kind;
}

export function speakerName(item: Pick<MemoryItem, "speaker" | "speaker_label">, t: TranslateFn): string {
  const label = item.speaker_label || "";
  if (label.startsWith("speaker:")) return t("说话人{0}", label.slice(8));
  if (label.startsWith("person:")) return label.slice(7);
  if (item.speaker === "me") return t("我");
  if (item.speaker === "other") return t("他人");
  return "";
}

export function editorName(name: string, t: TranslateFn): string {
  return name === "owner" ? t("你") : name;
}

export function micStateLabel(state: MicState, t: TranslateFn): string {
  const map: Record<string, string> = {
    listening: t("正在记录"),
    paused: t("已暂停"),
    disabled: t("已关闭"),
    local_client: t("已启用本地客户端"),
    error: t("不可用"),
    unavailable: t("不使用"),
    starting: t("正在打开"),
    stopped: t("服务未运行"),
  };
  return map[state] ?? state;
}

/** 输入源类型的中文名:表格里不再直接显示后端的 kind 值。 */
export function inputKindLabel(kind: string, t: TranslateFn): string {
  if (kind === "mic") return t("麦克风");
  const category = sourceCategory(kind);
  return category === "agent" ? t("Agent") : category === "system" ? t("系统") : t("设备");
}

export type SourceCategory = "device" | "agent" | "system";

export function sourceCategory(kind: string): SourceCategory {
  if (kind === "agent") return "agent";
  if (kind === "system") return "system";
  return "device";
}

export function sourceDisplayName(name: string, kind: string, t: TranslateFn, alias?: string): string {
  if (alias?.trim()) return alias.trim();
  if (name === "mic") return t("电脑麦克风");
  if (name === "web") return t("网页手记");
  if (kind === "file" && name.startsWith("file:")) return name.slice(5);
  if (kind === "system" && name === "locket") return "Locket";
  return name;
}

export function sourceKindLabel(name: string, kind: string, t: TranslateFn): string {
  if (name === "web") return t("网页手记");
  if (kind === "mic") return t("麦克风");
  if (kind === "device") return name.startsWith("phone") ? t("浏览器录音") : name.startsWith("recorder-") ? t("通用录音") : t("硬件设备");
  if (kind === "file") return t("音频文件");
  if (kind === "agent") return t("写入 Agent");
  if (kind === "system") return t("系统");
  return kind;
}

const CLIENT_KEY_ALIASES: Record<string, string> = {
  kiro: "Kiro",
  "claude-code": "Claude Code",
  claudecode: "Claude Code",
  "claude-desktop": "Claude Desktop",
  cursor: "Cursor",
  vscode: "VS Code",
  "vs-code": "VS Code",
  codex: "Codex",
  antigravity: "Antigravity",
  workbuddy: "WorkBuddy",
  "deepseek-harness": "DeepSeek Harness",
  hermes: "Hermes",
  muse: "Muse",
  today: "Today",
  openclaw: "OpenClaw",
  windsurf: "Windsurf",
  trae: "Trae",
  "gemini-cli": "Gemini CLI",
  "cherry-studio": "Cherry Studio",
};

export function clientLabel(id: string, t: TranslateFn): string {
  const trimmed = (id || "").trim();
  if (!trimmed) return "—";
  const key = trimmed.toLowerCase().replace(/[\s_]+/g, "-");
  if (key in CLIENT_KEY_ALIASES) return CLIENT_KEY_ALIASES[key];
  const localized: Record<string, string> = {
    "doubao-work": t("豆包工作台"),
    xiaodou: t("小豆"),
    "skill-agent": t("其他仅支持 Skill 的 Agent"),
    other: t("其他支持 MCP 的 Agent"),
    xiaozhi: t("ESP32 设备"),
  };
  return localized[key] ?? trimmed;
}

/**
 * 把输入框文本转成有限数字;空串或不是数字时返回 null,由调用方提示后不再提交。
 */
export function parseNumber(text: string): number | null {
  const trimmed = text.trim();
  if (!trimmed) return null;
  const value = Number(trimmed);
  return Number.isFinite(value) ? value : null;
}

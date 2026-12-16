import { useCallback } from "react";
import { Badge, type BadgeTone } from "../components/Badge";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiPost } from "../lib/api";
import { micStateLabel, type TranslateFn } from "../lib/format";
import type { InputSourceStatus, MicState, PrivacyMode, TokenInfo } from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";

export interface RestartNeededResult {
  restart_needed?: string[];
}

/**
 * Shared mutation helper for Console actions:
 * - runs the async action
 * - surfaces restart_needed banner-style toast if returned
 * - otherwise shows optional okText toast
 * - refreshes live status
 */
export function useConsoleAction(live: LiveStatusState) {
  const { t, tb } = useI18n();
  const { toast, showError } = useToast();

  return useCallback(
    async <T,>(fn: () => Promise<T>, okText?: string): Promise<T | null> => {
      try {
        const result = await fn();
        const maybeRestart = result as RestartNeededResult | null | undefined;
        if (maybeRestart?.restart_needed && maybeRestart.restart_needed.length > 0) {
          toast(
            t("已保存。以下项需要重启服务才会生效:") +
              maybeRestart.restart_needed.map((item) => tb(item)).join(t("、")) +
              t("。可以在「网络接入」页或概览页点「重启服务」。"),
          );
        } else if (okText) {
          toast(okText);
        }
        // 推送已连接时服务端会在 2 秒内推来新状态，不必每个动作都全量重拉。
        if (!live.connected) await live.refreshNow();
        return result;
      } catch (err) {
        if (err instanceof Error && "status" in err && (err as { status?: number }).status === 401) {
          return null;
        }
        showError(err);
        return null;
      }
    },
    [live, showError, t, tb, toast],
  );
}

export function postConsoleAction<T>(path: string, body: unknown = {}): Promise<T> {
  return apiPost<T>(path, body);
}

export function modeBadge(mode: PrivacyMode | string, t: TranslateFn) {
  if (mode === "local") return <Badge tone="local">{t("本地")}</Badge>;
  if (mode === "cloud") return <Badge tone="cloud">{t("云端")}</Badge>;
  return <Badge tone="warn">{t("未启用")}</Badge>;
}

export function micStateTone(state: MicState): BadgeTone {
  switch (state) {
    case "listening":
      return "ok";
    case "local_client":
      return "local";
    case "paused":
    case "unavailable":
    case "starting":
      return "warn";
    case "error":
    case "stopped":
      return "bad";
    default:
      return "neutral";
  }
}

export function inputStatusBadge(item: InputSourceStatus, t: TranslateFn) {
  // 电脑麦克风与「电脑麦克风」卡片用同一套状态文案,避免同一条记录在两处显示不同文字。
  if (item.kind === "mic" && item.state) {
    return <Badge tone={micStateTone(item.state)}>{micStateLabel(item.state, t)}</Badge>;
  }
  if (item.paused) return <Badge tone="warn">{t("服务端已暂停接收")}</Badge>;
  if (item.kind === "mic" && !item.enabled) return <Badge>{t("已关闭")}</Badge>;
  if (!item.online && item.last_contact_at) return <Badge>{t("分段上传")}</Badge>;
  if (!item.online) return <Badge>{item.kind === "mic" ? t("未连接") : t("无实时连接")}</Badge>;
  if (item.muted || item.mode === "mic_off") return <Badge tone="warn">{t("麦克风已关闭")}</Badge>;
  if (item.mode === "paused") return <Badge>{t("待命")}</Badge>;
  if (item.mode === "speaking") return <Badge>{t("正在播报")}</Badge>;
  return <Badge tone="ok">{item.mode === "listening" || item.kind === "mic" ? t("正在收音") : t("已连接")}</Badge>;
}

export function isPhoneToken(token: TokenInfo): boolean {
  return token.client === "phone" ||
    (!token.client && token.name.startsWith("phone") && token.scopes.length === 1 && token.scopes[0] === "write");
}

export function isDesktopToken(token: TokenInfo): boolean {
  return token.client === "macos" || token.client === "windows" || token.client === "desktop-console";
}

export function inputDisplayName(name: string, t: TranslateFn): string {
  return name === "mic" ? t("电脑麦克风") : name;
}

export { clientLabel } from "../lib/format";

export const INFO_CATEGORIES = [
  "profile",
  "work",
  "commitments",
  "memory",
  "transcript",
] as const;

export type InfoCategory = (typeof INFO_CATEGORIES)[number];

export const SENSITIVE_SCOPES = [
  "sensitive:write",
  "sensitive:read",
  "sensitive:edit",
] as const;

export const DELEGATED_SCOPES = ["sync:initial", "review:manage", "project:manage", "device:manage", "system:read"];
export const MANAGER_SCOPES = [
  ...INFO_CATEGORIES.flatMap(category => [category + ":read", category + ":write"]),
  ...SENSITIVE_SCOPES, ...DELEGATED_SCOPES, "delete:own", "delete:any", "admin",
];

export interface PermissionPreset {
  id: string;
  label: string;
  description: string;
  scopes: string[];
}

export const PERMISSION_PRESETS: PermissionPreset[] = [
  {
    id: "readonly",
    label: "只读",
    description: "仅读取画像、项目进展、待办与日常记忆，不写入也不删除",
    scopes: ["profile:read", "work:read", "commitments:read", "memory:read"],
  },
  { id: "coding", label: "编程助手", description: "只读画像，读写项目进展", scopes: ["profile:read", "work:read", "work:write"] },
  { id: "project", label: "项目协作", description: "读写项目与待办", scopes: ["work:read", "work:write", "commitments:read", "commitments:write"] },
  { id: "personal", label: "私人助理", description: "读写画像、日常和待办，只读项目", scopes: ["profile:read", "profile:write", "memory:read", "memory:write", "commitments:read", "commitments:write", "work:read"] },
  { id: "organizer", label: "记忆整理", description: "审核日常记忆与待办", scopes: ["memory:read", "memory:write", "commitments:read", "commitments:write", "review:manage"] },
  {
    id: "collab",
    label: "协作",
    description: "读写画像、项目进展、待办与日常记忆，仅删除自己创建的记录",
    scopes: [
      "profile:read",
      "profile:write",
      "work:read",
      "work:write",
      "commitments:read",
      "commitments:write",
      "memory:read",
      "memory:write",
      "delete:own",
    ],
  },
  {
    id: "admin",
    label: "管理",
    description: "默认授予全部可委派权限，含敏感数据和跨来源删除，可逐项取消",
    scopes: MANAGER_SCOPES,
  },
];

/** Expand legacy coarse scopes (`read`/`write`/`delete`) to granular permissions for the matrix editor. */
export function expandScopesForEditor(rawScopes: string[]): string[] {
  const out = new Set<string>();
  for (const sc of rawScopes) {
    if (sc === "owner") {
      for (const cat of INFO_CATEGORIES) {
        out.add(`${cat}:read`);
        out.add(`${cat}:write`);
      }
      out.add("delete:own");
      out.add("delete:any");
      out.add("admin");
      out.add("sensitive:read");
      out.add("sensitive:write");
      out.add("sensitive:edit");
    } else if (sc === "read") {
      for (const cat of INFO_CATEGORIES) out.add(`${cat}:read`);
    } else if (sc === "write") {
      for (const cat of INFO_CATEGORIES) out.add(`${cat}:write`);
    } else if (sc === "delete") {
      out.add("delete:own");
    } else {
      out.add(sc);
    }
  }
  return Array.from(out);
}

export function scopeLabel(id: string, t: TranslateFn): string {
  const map: Record<string, string> = {
    read: t("读取全部记忆(旧)"),
    write: t("写入全部记忆(旧)"),
    delete: t("删除自己创建的记录(旧)"),
    "sync:initial": t("一次性基线同步"),
    "review:manage": t("审核记忆"),
    "project:manage": t("项目改名与合并"),
    "device:manage": t("管理设备"),
    "system:read": t("读取系统详情"),
    admin: t("管理 Locket"),
    owner: t("所有者"),
    "profile:read": t("画像:读"),
    "profile:write": t("画像:写"),
    "work:read": t("项目进展:读"),
    "work:write": t("项目进展:写"),
    "commitments:read": t("待办决定:读"),
    "commitments:write": t("待办决定:写"),
    "memory:read": t("日常记忆:读"),
    "memory:write": t("日常记忆:写"),
    "transcript:read": t("原始转写:读"),
    "transcript:write": t("原始转写:写"),
    "delete:own": t("仅删自己创建的记录"),
    "delete:any": t("删任意来源记录"),
    "sensitive:write": t("敏感数据:上报"),
    "sensitive:read": t("敏感数据:读取"),
    "sensitive:edit": t("敏感数据:修改"),
  };
  return map[id] ?? id;
}

export function categoryLabel(cat: InfoCategory, t: TranslateFn): { title: string; hint: string } {
  const map: Record<InfoCategory, { title: string; hint: string }> = {
    profile: { title: t("画像与偏好"), hint: t("长期画像、技术栈、工作流偏好") },
    work: { title: t("项目与工作进展"), hint: t("读取近期关注和项目进展，或上报工作记录") },
    commitments: { title: t("待办与决定"), hint: t("待办事项、承诺与决定核销") },
    memory: { title: t("日常记忆与观察"), hint: t("整理摘要、交谈记忆与观察笔记") },
    transcript: { title: t("原始录音与转写"), hint: t("读取原始录音与转写依据，或上传录音材料") },
  };
  return map[cat];
}

export function viaLabel(id: string, t: TranslateFn): string {
  const map: Record<string, string> = {
    local: t("本机"),
    lan: t("局域网"),
    tailscale: t("Tailscale 私网"),
    public: t("Tailscale Funnel（公网）"),
    custom: t("自定义公网 HTTPS"),
  };
  return map[id] ?? (id || "—");
}

import { useCallback } from "react";
import { Badge, type BadgeTone } from "../components/Badge";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiPost } from "../lib/api";
import type { TranslateFn } from "../lib/format";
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
        await live.refreshNow();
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
  if (item.paused) return <Badge tone="warn">{t("已暂停")}</Badge>;
  if (item.kind === "mic" && !item.enabled) return <Badge>{t("已关闭")}</Badge>;
  if (!item.online && item.last_contact_at) return <Badge>{t("分段上传")}</Badge>;
  if (!item.online) return <Badge>{item.kind === "mic" ? t("未连接") : t("无实时连接")}</Badge>;
  if (item.muted) return <Badge tone="warn">{t("设备端静音")}</Badge>;
  if (item.mode === "paused") return <Badge>{t("待命")}</Badge>;
  if (item.mode === "speaking") return <Badge>{t("正在播报")}</Badge>;
  return <Badge tone="ok">{item.mode === "listening" || item.kind === "mic" ? t("正在收音") : t("已连接")}</Badge>;
}

export function isPhoneToken(token: TokenInfo): boolean {
  return token.client === "phone" ||
    (!token.client && token.name.startsWith("phone") && token.scopes.length === 1 && token.scopes[0] === "write");
}

export function inputDisplayName(name: string, t: TranslateFn): string {
  return name === "mic" ? t("电脑麦克风") : name;
}

export function clientLabel(id: string, t: TranslateFn): string {
  const map: Record<string, string> = {
    kiro: "Kiro",
    "claude-code": "Claude Code",
    cursor: "Cursor",
    vscode: "VS Code",
    codex: "Codex",
    other: t("其他客户端"),
    xiaozhi: t("小智设备"),
  };
  return map[id] ?? (id || "—");
}

export function scopeLabel(id: string, t: TranslateFn): string {
  const map: Record<string, string> = {
    read: t("读取记忆"),
    write: t("写入(观察、活动、修改记忆、上传音频)"),
    delete: t("删除记忆"),
    admin: t("管理 Locket"),
  };
  return map[id] ?? id;
}

export function viaLabel(id: string, t: TranslateFn): string {
  const map: Record<string, string> = {
    local: t("本机"),
    lan: t("局域网"),
    tailscale: t("Tailscale 私网"),
    public: t("公网"),
  };
  return map[id] ?? (id || "—");
}

import { useEffect, useState } from "react";
import { Sparkles } from "lucide-react";
import { Button } from "../components/Button";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import type { OrganizeStatus } from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";

export interface OrganizeControlProps {
  enabled: boolean;
  live: LiveStatusState;
  onOrganized?: () => void;
}

export function OrganizeControl({ enabled, live, onOrganized }: OrganizeControlProps) {
  const { t } = useI18n();
  const { toast, showError } = useToast();
  const [fallbackOrg, setFallbackOrg] = useState<OrganizeStatus | null>(null);
  const [running, setRunning] = useState(false);

  useEffect(() => {
    if (live.organize || !enabled) return;
    let cancelled = false;
    apiGet<OrganizeStatus>("/api/admin/organize")
      .then((res) => {
        if (!cancelled) setFallbackOrg(res);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [enabled, live.organize]);

  const org = live.organize ?? fallbackOrg;
  const pending = org?.pending ?? 0;
  const refreshPending = org?.refresh_pending ?? 0;
  const isBusy = running || Boolean(org?.busy);

  const countParts = [
    pending > 0 ? t("{0} 句待整理", pending) : "",
    refreshPending > 0 ? t("{0} 条记忆待重新整理", refreshPending) : "",
  ].filter(Boolean);

  const statusText = !enabled
    ? t("先配置记忆整理模型")
    : isBusy
      ? t("正在整理…")
      : countParts.length > 0
        ? countParts.join(" · ")
        : t("没有待整理的内容");

  const handleOrganize = async () => {
    setRunning(true);
    try {
      const res = await apiPost<{ summaries: number; profile?: boolean }>("/api/admin/organize", {});
      toast(
        t("已整理 {0} 条记忆", res.summaries ?? 0) + (res.profile ? t(",画像已更新") : ""),
      );
      await live.refreshNow();
      onOrganized?.();
    } catch (err) {
      showError(err);
    } finally {
      setRunning(false);
    }
  };

  return (
    <div className="flex flex-wrap items-center gap-2.5">
      <Button
        size="sm"
        variant={countParts.length > 0 && enabled ? "primary" : "default"}
        disabled={!enabled || isBusy || (org ? countParts.length === 0 : false)}
        onClick={handleOrganize}
      >
        <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
        <span>{isBusy ? t("整理中…") : t("立即整理")}</span>
      </Button>
      <span className="text-xs tabular-nums text-[var(--text-muted)]">{statusText}</span>
    </div>
  );
}

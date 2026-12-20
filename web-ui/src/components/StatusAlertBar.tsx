import { useState } from "react";
import { AlertCircle, AlertTriangle, Info } from "lucide-react";
import { useI18n } from "../i18n";
import { pickTopAlert, readSnoozedAlerts, snoozeAlertKey } from "../lib/setupModel";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { navigateTo, type AppMode } from "../router";
import { Button } from "./Button";

export function StatusAlertBar({
  mode,
  live,
  pendingReviewCount,
  hasVoiceSource,
}: {
  mode: AppMode;
  live: LiveStatusState;
  pendingReviewCount: number;
  hasVoiceSource: boolean;
}) {
  const { t, tb } = useI18n();
  const [snoozedKeys, setSnoozedKeys] = useState<Set<string>>(() => readSnoozedAlerts());

  const alert = pickTopAlert({
    mode,
    status: live.status,
    organize: live.organize,
    liveError: Boolean(live.error),
    pendingReviewCount,
    hasVoiceSource,
    snoozedKeys,
  });

  if (!alert) return null;

  const toneStyles =
    alert.tone === "bad"
      ? "border-[var(--bad-border)] bg-[var(--bad-bg)] text-[var(--bad-fg)]"
      : alert.tone === "warn"
        ? "border-[var(--warn-border)] bg-[var(--warn-bg)] text-[var(--warn-fg)]"
        : "border-[var(--border-hairline)] bg-[var(--bg-secondary)] text-[var(--text-primary)]";

  const Icon = alert.tone === "bad" ? AlertCircle : alert.tone === "warn" ? AlertTriangle : Info;
  const text =
    alert.key === "storage_warning"
      ? tb(alert.message)
      : t(alert.message, ...(alert.messageArgs ?? []));

  return (
    <div className="mx-auto w-full max-w-[1360px] px-4 pt-2 sm:px-6">
      <div
        role={alert.tone === "bad" ? "alert" : "status"}
        className={`flex flex-wrap items-center justify-between gap-2 rounded-xl border px-3.5 py-2 text-xs sm:flex-nowrap sm:text-sm ${toneStyles}`}
      >
        <span className="flex min-w-0 flex-1 items-center gap-2">
          <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
          <span className="min-w-0 truncate">{text}</span>
        </span>
        <span className="flex shrink-0 items-center gap-1.5">
          <Button
            size="sm"
            variant={alert.tone === "info" ? "primary" : "default"}
            onClick={() => {
              if (alert.action === "refresh") {
                void live.refreshNow();
              } else if (alert.hash) {
                navigateTo(alert.hash);
              }
            }}
          >
            {t(alert.actionLabel)}
          </Button>
          {alert.snoozable && (
            <Button
              size="sm"
              variant="ghost"
              onClick={() => setSnoozedKeys(snoozeAlertKey(alert.key))}
            >
              {t("稍后")}
            </Button>
          )}
        </span>
      </div>
    </div>
  );
}

import { useCallback, useEffect, useRef, useState } from "react";
import { RefreshCw } from "lucide-react";
import { useConfirm } from "../components/ConfirmDialog";
import { Modal } from "../components/Modal";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import type { StatusResponse } from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";

const RESTART_TIMEOUT_SECONDS = 60;

export interface RestartOptions {
  previousVersion?: string;
  targetVersion?: string;
}

export interface RestartController {
  restarting: boolean;
  restartMode: "reload" | "process";
  elapsedSeconds: number;
  triggerRestart: (mode?: "reload" | "process", options?: RestartOptions) => Promise<void>;
}

export function useRestartServer(
  live: LiveStatusState,
  onRestarted?: () => void,
): RestartController {
  const { t } = useI18n();
  const confirm = useConfirm();
  const { toast, showError } = useToast();
  const [restarting, setRestarting] = useState(false);
  const [restartMode, setRestartMode] = useState<"reload" | "process">("reload");
  const [elapsedSeconds, setElapsedSeconds] = useState(0);
  const cancelledRef = useRef(false);
  const liveRef = useRef(live);
  liveRef.current = live;

  useEffect(() => {
    cancelledRef.current = false;
    return () => {
      cancelledRef.current = true;
    };
  }, []);

  const triggerRestart = useCallback(async (mode: "reload" | "process" = "reload", options?: RestartOptions) => {
    if (restarting) return;
    const isProcess = mode === "process";
    const accepted = await confirm({
      title: isProcess ? t("完整重启进程") : t("重载服务"),
      message: isProcess
        ? t("结束当前进程并拉起新实例？适合代码更新或深层状态重置，正在录的一段音频会先保存。")
        : t("重启服务?正在录的一段音频会先转写保存,大约需要几秒。"),
      confirmLabel: isProcess ? t("完整重启进程") : t("重启服务"),
    });
    if (!accepted) return;

    const currentLive = liveRef.current;
    const beforeStarted = currentLive.status?.serve.started ?? null;
    const beforePid = currentLive.status?.serve.pid ?? null;
    try {
      await apiPost("/api/admin/restart", { mode });
    } catch (err) {
      showError(err);
      return;
    }

    setRestartMode(mode);
    setRestarting(true);
    setElapsedSeconds(0);
    const startedAt = Date.now();

    while (!cancelledRef.current) {
      await new Promise((resolve) => window.setTimeout(resolve, 1000));
      if (cancelledRef.current) return;
      const elapsed = Math.floor((Date.now() - startedAt) / 1000);
      setElapsedSeconds(Math.min(elapsed, RESTART_TIMEOUT_SECONDS));
      try {
        const nextStatus = await apiGet<StatusResponse>("/api/status", AbortSignal.timeout(2500));
        const reconnected =
          nextStatus.serve.running &&
          (nextStatus.serve.started !== beforeStarted ||
            (isProcess && beforePid !== null && nextStatus.serve.pid !== beforePid));
        if (reconnected) {
          if (options?.previousVersion || options?.targetVersion) {
            const nextVersion = nextStatus.serve.version;
            const prevVersion = options.previousVersion;
            const targetVersion = options.targetVersion;
            const targetDiffersFromPrev = Boolean(targetVersion && prevVersion && targetVersion !== prevVersion);
            const versionOk =
              (Boolean(prevVersion) && Boolean(nextVersion) && nextVersion !== prevVersion) ||
              (Boolean(targetVersion) && nextVersion === targetVersion && (!prevVersion || targetDiffersFromPrev));
            if (!versionOk) {
              setRestarting(false);
              toast(
                t("服务已恢复，但仍在运行旧版本 v{0}，更新未生效。", nextVersion || prevVersion || "?"),
                true,
              );
              await liveRef.current.refreshNow();
              return;
            }
          }
          setRestarting(false);
          toast(isProcess ? t("服务已重启") : t("服务已重载"));
          await liveRef.current.refreshNow();
          onRestarted?.();
          return;
        }
      } catch {
        // Connection errors during restart are expected.
      }
      if (elapsed >= RESTART_TIMEOUT_SECONDS) break;
    }

    if (!cancelledRef.current) {
      setRestarting(false);
      toast(
        t("等了 60 秒服务还没有恢复。如果改了端口,请用新端口打开管理后台;否则请查看终端里的错误。"),
        true,
      );
    }
  }, [confirm, onRestarted, restarting, showError, t, toast]);

  return { restarting, restartMode, elapsedSeconds, triggerRestart };
}

export function RestartProgressModal({
  open,
  mode = "reload",
  elapsedSeconds,
}: {
  open: boolean;
  mode?: "reload" | "process";
  elapsedSeconds: number;
}) {
  const { t } = useI18n();

  return (
    <Modal
      open={open}
      onClose={() => {}}
      hideCloseButton
      title={mode === "process" ? t("正在重启进程…") : t("正在重启…")}
      maxWidthClass="max-w-sm"
    >
      <div className="space-y-4 py-1">
        <div className="flex items-center gap-3">
          <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-[var(--accent-soft)] text-[var(--accent-fg)]">
            <RefreshCw className="h-4 w-4 animate-spin" aria-hidden="true" />
          </span>
          <div className="min-w-0 flex-1 space-y-1">
            <div className="text-sm font-medium text-[var(--text-primary)]">
              {t("正在等待服务恢复连接…")}
            </div>
            <div className="text-xs tabular-nums text-[var(--text-muted)]">
              {t("已等待 {0} / {1} 秒", elapsedSeconds, RESTART_TIMEOUT_SECONDS)}
            </div>
          </div>
        </div>
        <progress
          className="lk-progress w-full"
          max={RESTART_TIMEOUT_SECONDS}
          value={Math.min(elapsedSeconds, RESTART_TIMEOUT_SECONDS)}
        />
      </div>
    </Modal>
  );
}

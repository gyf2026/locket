import { useCallback, useEffect, useRef, useState } from "react";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiPost } from "../lib/api";
import type { OrganizeQueueItem, OrganizeQueueState } from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";

export type OrganizeMode = "new" | "materials" | "transcripts" | "preserve_user" | "full";

export interface OrganizeController {
  /** 本地正在提交整理请求。 */
  organizing: boolean;
  /** 服务端正在运行整理任务。 */
  busy: boolean;
  /** 仅在未配置模型时禁用，不因队列运行中而阻止用户继续启动新任务。 */
  disabled: boolean;
  /** 按钮文案。 */
  label: string;
  run: (mode?: OrganizeMode) => Promise<void>;
  pauseAll: () => Promise<void>;
  resumeAll: () => Promise<void>;
  cancelAll: () => Promise<void>;
  pauseTask: (id: string) => Promise<void>;
  resumeTask: (id: string) => Promise<void>;
  cancelTask: (id: string) => Promise<void>;
}

const TERMINAL_STATUSES = new Set(["completed", "failed", "cancelled"]);

/**
 * 「立即整理」「重建记忆库」与队列控制（全部/逐个暂停、恢复、取消）的唯一实现：
 * 支持最多 3 个大模型任务并发、超过自动排队，不阻止用户持续发起新任务。
 */
export function useOrganize(live: LiveStatusState, onDone?: () => void): OrganizeController {
  const { t } = useI18n();
  const { toast, showError } = useToast();
  const [submitting, setSubmitting] = useState(false);
  const seenCompleted = useRef<Set<string>>(new Set());
  const initialized = useRef(false);

  const org = live.organize;
  const queue = org?.queue;
  const runningCount = queue?.running ?? 0;
  const queuedCount = queue?.queued ?? 0;
  const busy = Boolean(org?.busy) || runningCount > 0;
  const disabled = !org?.enabled;

  // Watch queue items for newly finished tasks so timeline/overview auto-refresh.
  useEffect(() => {
    const items = queue?.items;
    if (!items) return;
    if (!initialized.current) {
      for (const item of items) {
        if (TERMINAL_STATUSES.has(item.status)) seenCompleted.current.add(item.id);
      }
      initialized.current = true;
      return;
    }
    let hasNewlyFinished = false;
    for (const item of items) {
      if (TERMINAL_STATUSES.has(item.status) && !seenCompleted.current.has(item.id)) {
        seenCompleted.current.add(item.id);
        hasNewlyFinished = true;
      }
    }
    if (hasNewlyFinished) {
      onDone?.();
    }
  }, [onDone, queue?.items]);

  const run = useCallback(async (mode: OrganizeMode = "new") => {
    if (!org?.enabled) return;
    setSubmitting(true);
    try {
      if (mode === "preserve_user" || mode === "full") {
        const res = await apiPost<{
          ok: boolean;
          queued: boolean;
          mode: string;
          task?: OrganizeQueueItem;
          queue?: OrganizeQueueState;
        }>("/api/admin/organize/history", { mode, async: true });
        if (res.queue?.all_paused) {
          toast(t("队列已暂停，任务已加入队列"));
        } else if (res.task?.status === "queued") {
          toast(t("已加入整理队列，排队等待执行"));
        } else {
          toast(
            mode === "full"
              ? t("已开始完全重建（自动备份后从原始材料重新生成）")
              : t("已开始重建记忆库（自动备份后保留手动修改并重新生成）"),
          );
        }
        await live.refreshNow();
        return;
      }
      const res = await apiPost<{
        ok: boolean;
        queued?: boolean;
        task?: OrganizeQueueItem;
        queue?: OrganizeQueueState;
      }>("/api/admin/organize", mode === "materials" || mode === "transcripts" ? { scope: mode, async: true } : { async: true });
      if (res.queue?.all_paused) {
        toast(t("队列已暂停，任务已加入队列"));
      } else if (res.task?.status === "queued") {
        toast(t("已加入整理队列，排队等待执行"));
      } else {
        toast(
          mode === "materials"
            ? t("已开始整理新材料")
            : mode === "transcripts"
              ? t("已开始整理录音转写")
              : t("已开始整理"),
        );
      }
      await live.refreshNow();
    } catch (err) {
      showError(err);
    } finally {
      setSubmitting(false);
    }
  }, [live, org?.enabled, showError, t, toast]);

  const pauseAll = useCallback(async () => {
    try {
      await apiPost("/api/admin/organize/queue/pause", { all: true });
      toast(t("已暂停全部整理任务"));
      await live.refreshNow();
    } catch (err) {
      showError(err);
    }
  }, [live, showError, t, toast]);

  const resumeAll = useCallback(async () => {
    try {
      await apiPost("/api/admin/organize/queue/resume", { all: true });
      toast(t("已恢复整理队列"));
      await live.refreshNow();
    } catch (err) {
      showError(err);
    }
  }, [live, showError, t, toast]);

  const cancelAll = useCallback(async () => {
    try {
      await apiPost("/api/admin/organize/queue/cancel", { all: true });
      toast(t("已取消全部整理任务"));
      await live.refreshNow();
    } catch (err) {
      showError(err);
    }
  }, [live, showError, t, toast]);

  const pauseTask = useCallback(async (id: string) => {
    try {
      await apiPost("/api/admin/organize/queue/pause", { id });
      toast(t("已暂停该任务"));
      await live.refreshNow();
    } catch (err) {
      showError(err);
    }
  }, [live, showError, t, toast]);

  const resumeTask = useCallback(async (id: string) => {
    try {
      await apiPost("/api/admin/organize/queue/resume", { id });
      toast(t("已恢复该任务"));
      await live.refreshNow();
    } catch (err) {
      showError(err);
    }
  }, [live, showError, t, toast]);

  const cancelTask = useCallback(async (id: string) => {
    try {
      await apiPost("/api/admin/organize/queue/cancel", { id });
      toast(t("已取消该任务"));
      await live.refreshNow();
    } catch (err) {
      showError(err);
    }
  }, [live, showError, t, toast]);

  const label = busy
    ? (queuedCount > 0 ? t("立即整理（排队 {0}）", queuedCount) : t("立即整理"))
    : t(org?.error ? "重试整理" : "立即整理");

  return {
    organizing: submitting,
    busy,
    disabled,
    label,
    run,
    pauseAll,
    resumeAll,
    cancelAll,
    pauseTask,
    resumeTask,
    cancelTask,
  };
}

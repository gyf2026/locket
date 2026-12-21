import { Squirrel } from "../components/Squirrel";
import { useEffect } from "react";
import { Loader2, Pause, Play, XCircle } from "lucide-react";
import { Badge, type BadgeTone } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { useConfirm } from "../components/ConfirmDialog";
import { useI18n } from "../i18n";
import { fmtClock, fmtTime } from "../lib/format";
import type { OrganizeQueueItem } from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";
import type { OrganizeController } from "./useOrganize";

const ACTIVE_STATUSES = new Set(["queued", "running", "paused", "cancelling"]);

function queueStatusMeta(item: OrganizeQueueItem, t: (k: string, ...args: (string | number)[]) => string): {
  label: string;
  tone: BadgeTone;
} {
  switch (item.status) {
    case "running":
      return { label: t("运行中"), tone: "ok" };
    case "cancelling":
      return { label: t("取消中…"), tone: "warn" };
    case "paused":
      return { label: t("已暂停"), tone: "warn" };
    case "queued":
      return { label: t("排队中"), tone: "cloud" };
    case "completed":
      return { label: t("已完成"), tone: "neutral" };
    case "cancelled":
      return { label: t("已取消"), tone: "neutral" };
    case "failed":
      return { label: t("失败"), tone: "bad" };
    default:
      return { label: item.status, tone: "neutral" };
  }
}

export function OrganizeProgress({ live, organize }: {
  live: LiveStatusState;
  organize: OrganizeController;
}) {
  const { t, lang } = useI18n();
  const confirm = useConfirm();
  const { organize: org, refreshNow } = live;
  useEffect(() => { void refreshNow(); }, [refreshNow]);
  const preserveLabel = t("重建记忆库（保留手动修改和确认内容）");
  const fullLabel = t("完全重建（重新对原始材料做完整重建）");
  const pending = Boolean(org && (org.pending || org.materials_pending || org.refresh_pending));
  const materialsPending = Boolean(org && (org.materials_pending ?? 0) > 0);
  const transcriptsPending = Boolean(org && org.pending > 0);
  const queue = org?.queue;
  const maxConc = queue?.max_concurrency ?? 3;
  const runningCount = queue?.running ?? 0;
  const queuedCount = queue?.queued ?? 0;
  const pausedCount = queue?.paused ?? 0;
  const allPaused = Boolean(queue?.all_paused);
  const queueItems = queue?.items ?? [];
  const activeCount = queueItems.filter((item) => ACTIVE_STATUSES.has(item.status)).length;

  const status = !org ? t("正在获取整理进度…")
    : !org.enabled ? t("先配置记忆整理模型")
    : allPaused ? t("整理队列已全部暂停")
    : org.materials_paused ? t("材料整理模型暂时不可用，{0} 条材料等待整理。恢复后会自动继续。", org.materials_pending ?? 0)
    : runningCount > 0 && queuedCount > 0 ? t("正在整理（并发 {0}/{1}，排队 {2}）", runningCount, maxConc, queuedCount)
    : runningCount > 0 ? t("正在整理（并发 {0}/{1}）", runningCount, maxConc)
    : pausedCount > 0 ? t("有 {0} 个任务已暂停", pausedCount)
    : organize.busy ? t("正在整理…")
    : pending ? t("等待整理") : t("没有待整理的内容");

  async function rebuildPreserve() {
    if (await confirm({
      title: preserveLabel,
      message: t("将先自动备份当前数据库，再按当前规则逐条更新。新结果保存前保留已有事实和录音摘要。你手动修改和确认的内容会保留；重新生成时模型会自行判断，有补充时允许融合，有冲突时以你修改过的版本为准。可能产生较多模型调用费用。"),
      confirmLabel: t("确认重建记忆库"),
    })) await organize.run("preserve_user");
  }

  async function rebuildFull() {
    if (await confirm({
      title: fullLabel,
      message: t("将先自动备份当前数据库，再清空所有自动整理结果（含之前修改或确认过的整理事实与自动摘要），仅保留原始录音、转写、Agent 原始材料和独立手记，从头重新完整整理。此操作不可撤销（可通过备份恢复）且可能产生较多模型调用费用。"),
      confirmLabel: t("确认完全重建"),
      danger: true,
    })) await organize.run("full");
  }

  async function handleCancelAll() {
    if (activeCount <= 0) return;
    if (await confirm({
      title: t("全部取消"),
      message: t("将取消队列中全部 {0} 个运行中、暂停中或排队中的整理任务。已保存的结果会保留。", activeCount),
      confirmLabel: t("确认取消全部"),
      danger: true,
    })) await organize.cancelAll();
  }

  return (
    <div className="max-w-4xl space-y-4">
      <h1 className="font-editorial m-0 border-b border-[var(--border-hairline)] pb-3 text-2xl font-semibold"><Squirrel pose="read" busy={organize.busy} />{t("整理进度")}</h1>
      <Card title={<span className="flex items-center gap-2" role="status">
        {organize.busy && !allPaused && <Loader2 className="h-4 w-4 motion-safe:animate-spin" aria-hidden />}
        {status}
      </span>}>
        {org && <div className="space-y-3">
          <div className="my-4 grid grid-cols-1 gap-3 sm:grid-cols-3">
            <div className="flex flex-col justify-between gap-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5">
              <div>
                <div className="text-sm text-[var(--text-muted)]">{t("待整理材料（条）")}</div>
                <div className="mt-1 text-2xl font-semibold tabular-nums">{org.materials_pending ?? "—"}</div>
              </div>
              <Button variant="primary" size="sm" className="w-full" disabled={organize.disabled || !materialsPending} onClick={() => void organize.run("materials")}>
                {t("立即整理新材料")}
              </Button>
            </div>
            <div className="flex flex-col justify-between gap-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5">
              <div>
                <div className="text-sm text-[var(--text-muted)]">{t("待整理转写（句）")}</div>
                <div className="mt-1 text-2xl font-semibold tabular-nums">{org.pending}</div>
              </div>
              <Button variant="primary" size="sm" className="w-full" disabled={organize.disabled || !transcriptsPending} onClick={() => void organize.run("transcripts")}>
                {t("立即整理")}
              </Button>
            </div>
            <div className="flex flex-col justify-between gap-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5">
              <div>
                <div className="text-sm text-[var(--text-muted)]">{t("待重整记忆（条）")}</div>
                <div className="mt-1 text-2xl font-semibold tabular-nums">{org.refresh_pending}</div>
              </div>
              <div className="flex flex-col gap-2">
                <Button size="sm" className="w-full whitespace-normal text-center leading-snug" disabled={organize.disabled} onClick={() => void rebuildPreserve()}>
                  {preserveLabel}
                </Button>
                <Button variant="danger" size="sm" className="w-full whitespace-normal text-center leading-snug" disabled={organize.disabled} onClick={() => void rebuildFull()}>
                  {fullLabel}
                </Button>
              </div>
            </div>
          </div>
          {org.last_success_at && <div className="text-sm text-[var(--text-muted)]">{t("上次成功整理转写")} · {fmtTime(org.last_success_at, lang)}</div>}
          {org.error && (
            <Banner tone="bad">
              {t(org.error === "model" ? "上次整理失败，请检查整理模型连接后重试。" : "上次整理结果未能保存，请重试。")}
            </Banner>
          )}
          <div className="flex flex-wrap gap-3 text-sm">
            {!!org.materials_failed && <a className="text-[var(--accent-fg)] hover:underline" href="#/journal/overview">{t("{0} 条材料整理失败", org.materials_failed)}</a>}
            {!org.enabled && <a className="text-[var(--accent-fg)] hover:underline" href="#/journal/settings">{t("查看整理设置")}</a>}
          </div>
        </div>}
        {live.error && (
          <Banner tone="bad" className="mt-3" actions={<Button size="sm" onClick={() => void refreshNow()}>{t("刷新状态")}</Button>}>
            {t("整理进度可能已过时，请检查连接。")}
          </Banner>
        )}
      </Card>

      {org && (
        <Card
          title={
            <span className="flex flex-wrap items-center gap-2">
              <span>{t("整理队列")}</span>
              <Badge tone={runningCount > 0 ? "ok" : allPaused ? "warn" : "neutral"}>
                {t("并发 {0}/{1}", runningCount, maxConc)}
              </Badge>
              {queuedCount > 0 && <Badge tone="cloud">{t("排队 {0}", queuedCount)}</Badge>}
              {pausedCount > 0 && <Badge tone="warn">{t("暂停 {0}", pausedCount)}</Badge>}
            </span>
          }
          actions={
            <div className="flex flex-wrap items-center gap-2">
              {allPaused ? (
                <Button size="sm" variant="primary" onClick={() => void organize.resumeAll()}>
                  <Play className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{t("全部恢复")}</span>
                </Button>
              ) : (
                <Button size="sm" variant="default" onClick={() => void organize.pauseAll()}>
                  <Pause className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{t("全部暂停")}</span>
                </Button>
              )}
              <Button size="sm" variant="danger-ghost" disabled={activeCount === 0} onClick={() => void handleCancelAll()}>
                <XCircle className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{t("全部取消")}</span>
              </Button>
            </div>
          }
        >
          {queueItems.length === 0 ? (
            <p className="m-0 py-4 text-sm text-[var(--text-muted)]">
              {t("当前没有运行中或排队中的整理任务（最多支持 {0} 个大模型任务并发）", maxConc)}
            </p>
          ) : (
            <ul className="m-0 list-none divide-y divide-[var(--border-hairline)] p-0">
              {queueItems.map((item) => {
                const meta = queueStatusMeta(item, t);
                const isActive = ACTIVE_STATUSES.has(item.status);
                const isPaused = item.status === "paused" || item.paused;
                const isCancelling = item.status === "cancelling";
                const ts = item.finished_at ?? item.started_at ?? item.created_at;
                return (
                  <li key={item.id} className="flex flex-wrap items-center justify-between gap-3 py-2.5">
                    <div className="min-w-0 flex-1 space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge tone={meta.tone}>
                          {item.status === "running" && <Loader2 className="h-3 w-3 motion-safe:animate-spin" aria-hidden="true" />}
                          <span>{meta.label}</span>
                        </Badge>
                        <span className="truncate text-sm font-medium text-[var(--text-primary)]">{item.label}</span>
                        <Badge tone="neutral">{item.trigger === "auto" ? t("自动") : t("手动")}</Badge>
                        <span className="text-xs tabular-nums text-[var(--text-muted)]">{fmtClock(ts, lang)}</span>
                      </div>
                      {(item.detail || item.error) && (
                        <div className={`text-xs ${item.error ? "text-[var(--bad-fg)]" : "text-[var(--text-muted)]"}`}>
                          {item.error ?? item.detail}
                        </div>
                      )}
                    </div>
                    {isActive && (
                      <div className="flex shrink-0 items-center gap-1.5">
                        {!isCancelling && (
                          isPaused ? (
                            <Button size="sm" variant="ghost" onClick={() => void organize.resumeTask(item.id)}>
                              <Play className="h-3.5 w-3.5" aria-hidden="true" />
                              <span>{t("恢复")}</span>
                            </Button>
                          ) : (
                            <Button size="sm" variant="ghost" onClick={() => void organize.pauseTask(item.id)}>
                              <Pause className="h-3.5 w-3.5" aria-hidden="true" />
                              <span>{t("暂停")}</span>
                            </Button>
                          )
                        )}
                        <Button size="sm" variant="danger-ghost" disabled={isCancelling} onClick={() => void organize.cancelTask(item.id)}>
                          <XCircle className="h-3.5 w-3.5" aria-hidden="true" />
                          <span>{t("取消")}</span>
                        </Button>
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </Card>
      )}
    </div>
  );
}

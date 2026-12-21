import { useEffect, useState } from "react";
import { ChevronDown, ChevronUp, Loader2, RotateCcw } from "lucide-react";
import { Badge } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiPost } from "../lib/api";
import type { PropagationBatchResult, PropagationInfo, PropagationSuggestion } from "../lib/types";

interface PropagationBarProps {
  info: PropagationInfo | null;
  onDismiss: () => void;
  onChanged?: () => void;
  compact?: boolean;
  excludeMemoryId?: string;
  excludeFactId?: number;
  excludeSegmentId?: number;
}

function summarizeCounts(
  updated: { facts?: number; memories?: number; segments?: number; insights?: number; voice_samples?: number },
  t: (k: string, ...args: (string | number)[]) => string,
): string {
  const parts: string[] = [];
  if (updated.facts) parts.push(t("{0} 条事实", updated.facts));
  if (updated.memories) parts.push(t("{0} 条摘要", updated.memories));
  if (updated.segments) parts.push(t("{0} 段转写", updated.segments));
  if (updated.insights) parts.push(t("{0} 条洞察", updated.insights));
  if (updated.voice_samples) parts.push(t("{0} 条声纹", updated.voice_samples));
  return parts.join("、");
}

function sampleKindLabel(kind: string, t: (k: string) => string): string {
  switch (kind) {
    case "fact": return t("事实");
    case "memory": return t("摘要");
    case "segment": return t("转写");
    case "insight": return t("洞察");
    default: return kind;
  }
}

export function PropagationBar({
  info,
  onDismiss,
  onChanged,
  compact = false,
  excludeMemoryId,
  excludeFactId,
  excludeSegmentId,
}: PropagationBarProps) {
  const { t } = useI18n();
  const { toast, showError } = useToast();
  const [appliedBatches, setAppliedBatches] = useState<Record<string, PropagationBatchResult>>({});
  const [undoneIds, setUndoneIds] = useState<Record<string, boolean>>({});
  const [dismissedKeys, setDismissedKeys] = useState<Record<string, boolean>>({});
  const [expandedKeys, setExpandedKeys] = useState<Record<string, boolean>>({});
  const [includeHuman, setIncludeHuman] = useState<Record<string, boolean>>({});
  const [batchDismissed, setBatchDismissed] = useState(false);
  const [calDismissed, setCalDismissed] = useState(false);
  const [busyKey, setBusyKey] = useState<string | null>(null);

  useEffect(() => {
    setAppliedBatches({});
    setUndoneIds({});
    setDismissedKeys({});
    setExpandedKeys({});
    setIncludeHuman({});
    setBatchDismissed(false);
    setCalDismissed(false);
  }, [info]);

  if (!info) return null;

  const batch = !batchDismissed && info.batch && info.batch.batch_id && info.batch.updated.total > 0 ? info.batch : null;
  const showCalibration = !calDismissed && Boolean(info.calibration_queued);
  const suggestions = (info.suggestions ?? []).filter((s) => {
    const key = `${s.old_term}=>${s.new_term}`;
    return s.counts.total > 0 && !dismissedKeys[key];
  });

  if (!batch && !showCalibration && suggestions.length === 0) return null;

  const handleUndo = async (batchId: string) => {
    if (busyKey) return;
    setBusyKey(`undo:${batchId}`);
    try {
      await apiPost("/api/admin/context/propagation/undo", { batch_id: batchId });
      setUndoneIds((prev) => ({ ...prev, [batchId]: true }));
      toast(t("已撤销联动更新"));
      onChanged?.();
    } catch (err) {
      showError(err);
    } finally {
      setBusyKey(null);
    }
  };

  const handleApply = async (s: PropagationSuggestion) => {
    const key = `${s.old_term}=>${s.new_term}`;
    if (busyKey) return;
    setBusyKey(`apply:${key}`);
    try {
      const res = await apiPost<PropagationBatchResult>("/api/admin/context/propagation/apply", {
        old_term: s.old_term,
        new_term: s.new_term,
        include_human_edited: Boolean(includeHuman[key]),
        exclude_memory_id: excludeMemoryId,
        exclude_fact_id: excludeFactId,
        exclude_segment_id: excludeSegmentId,
      });
      setAppliedBatches((prev) => ({ ...prev, [key]: res }));
      if (res.updated.total > 0) {
        toast(t("已同步更新 {0} 条关联记录", res.updated.total));
        onChanged?.();
      } else {
        toast(t("没有可更新的自动记录"));
      }
    } catch (err) {
      showError(err);
    } finally {
      setBusyKey(null);
    }
  };

  return (
    <div className={compact ? "space-y-1.5" : "space-y-2"}>
      {batch && batch.batch_id && (
        <Banner
          tone={undoneIds[batch.batch_id] ? "info" : "ok"}
          actions={
            undoneIds[batch.batch_id] ? (
              <Button size="sm" variant="ghost" onClick={() => {
                setBatchDismissed(true);
                if (!showCalibration && suggestions.length === 0) onDismiss();
              }}>{t("关闭")}</Button>
            ) : (
              <div className="flex items-center gap-1.5">
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={busyKey === `undo:${batch.batch_id}`}
                  onClick={() => void handleUndo(batch.batch_id!)}
                >
                  {busyKey === `undo:${batch.batch_id}`
                    ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                    : <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />}
                  <span>{t("撤销")}</span>
                </Button>
                <Button size="sm" variant="ghost" onClick={() => {
                  setBatchDismissed(true);
                  if (!showCalibration && suggestions.length === 0) onDismiss();
                }}>{t("关闭")}</Button>
              </div>
            )
          }
        >
          {undoneIds[batch.batch_id]
            ? t("已撤销联动更新")
            : t("已联动更新 {0}", summarizeCounts(batch.updated, t))}
        </Banner>
      )}

      {showCalibration && (
        <Banner tone="info" actions={<Button size="sm" variant="ghost" onClick={() => {
          setCalDismissed(true);
          if (!batch && suggestions.length === 0) onDismiss();
        }}>{t("关闭")}</Button>}>
          {t("已加入后台队列，将结合新备注校准近期关联记录")}
        </Banner>
      )}

      {suggestions.map((s) => {
        const key = `${s.old_term}=>${s.new_term}`;
        const applied = appliedBatches[key];
        const isUndone = applied?.batch_id ? Boolean(undoneIds[applied.batch_id]) : false;
        const expanded = Boolean(expandedKeys[key]);

        if (applied) {
          return (
            <Banner
              key={key}
              tone={isUndone || applied.updated.total === 0 ? "info" : "ok"}
              actions={
                <div className="flex items-center gap-1.5">
                  {applied.batch_id && !isUndone && (
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={busyKey === `undo:${applied.batch_id}`}
                      onClick={() => void handleUndo(applied.batch_id!)}
                    >
                      <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
                      <span>{t("撤销")}</span>
                    </Button>
                  )}
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => setDismissedKeys((prev) => ({ ...prev, [key]: true }))}
                  >
                    {t("关闭")}
                  </Button>
                </div>
              }
            >
              {isUndone
                ? t("已撤销联动更新")
                : applied.updated.total > 0
                  ? t("已同步更新 {0}", summarizeCounts(applied.updated, t))
                  : t("没有可更新的自动记录")}
            </Banner>
          );
        }

        return (
          <Banner
            key={key}
            tone="info"
            actions={
              <div className="flex flex-wrap items-center gap-1.5">
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => setExpandedKeys((prev) => ({ ...prev, [key]: !expanded }))}
                >
                  {expanded
                    ? <ChevronUp className="h-3.5 w-3.5" aria-hidden="true" />
                    : <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" />}
                  <span>{t("查看预览")}</span>
                </Button>
                <Button
                  size="sm"
                  variant="primary"
                  disabled={busyKey === `apply:${key}`}
                  onClick={() => void handleApply(s)}
                >
                  {busyKey === `apply:${key}` && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
                  <span>{t("一并更新")}</span>
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={busyKey !== null}
                  onClick={() => setDismissedKeys((prev) => ({ ...prev, [key]: true }))}
                >
                  {t("忽略")}
                </Button>
              </div>
            }
          >
            <div className="space-y-2">
              <div className="text-sm">
                {t(
                  "发现还有 {0} 条关联记录包含「{1}」，是否一并更新为「{2}」？",
                  s.counts.total,
                  s.old_term,
                  s.new_term,
                )}
              </div>
              {s.counts.human_edited_total > 0 && (
                <label className="flex cursor-pointer items-center gap-2 text-xs text-[var(--text-muted)]">
                  <input
                    type="checkbox"
                    checked={Boolean(includeHuman[key])}
                    onChange={(e) => setIncludeHuman((prev) => ({ ...prev, [key]: e.target.checked }))}
                  />
                  <span>{t("同时更新我手动编辑过的记录（{0} 条）", s.counts.human_edited_total)}</span>
                </label>
              )}
              {expanded && s.samples.length > 0 && (
                <ul className="m-0 max-h-48 list-none space-y-1.5 overflow-y-auto rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-1)] p-2 text-xs">
                  {s.samples.map((sample) => (
                    <li key={`${sample.kind}:${sample.id}`} className="space-y-0.5">
                      <div className="flex items-center gap-1.5">
                        <Badge tone="neutral">{sampleKindLabel(sample.kind, t)}</Badge>
                        {sample.human_edited && <Badge tone="warn">{t("已手改")}</Badge>}
                      </div>
                      <div className="text-[var(--text-muted)] line-through wrap-anywhere">{sample.before}</div>
                      <div className="text-[var(--text-primary)] wrap-anywhere">{sample.after}</div>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </Banner>
        );
      })}
    </div>
  );
}

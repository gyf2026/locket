import { useCallback, useRef, useEffect, useState } from "react";
import { ArrowRight, Check, CheckCheck, Lightbulb, X } from "lucide-react";
import { Badge, type BadgeTone } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { useViewActive } from "../components/KeepAlive";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import type { InsightItem, InsightsResponse } from "../lib/types";

function parseEvidenceCount(item: InsightItem): number {
  if (Array.isArray(item.evidence)) return item.evidence.length;
  if (Array.isArray(item.evidence_json)) return item.evidence_json.length;
  if (typeof item.evidence_json === "string" && item.evidence_json.trim()) {
    try {
      const parsed: unknown = JSON.parse(item.evidence_json);
      if (Array.isArray(parsed)) return parsed.length;
    } catch {
      return 0;
    }
  }
  return 0;
}

function originMeta(item: InsightItem, t: (k: string) => string): { label: string; tone: BadgeTone } {
  if (item.origin === "user" || item.state === "confirmed") {
    return { label: t("已确认"), tone: "ok" };
  }
  if (item.origin === "inference") {
    return { label: t("推断"), tone: "warn" };
  }
  return { label: t("观察"), tone: "neutral" };
}

export function InsightsCard({ refreshSignal }: { refreshSignal: number }) {
  const { t } = useI18n();
  const { toast, showError } = useToast();
  const active = useViewActive();

  const request = useRef(0);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState<number | null>(null);
  const [items, setItems] = useState<InsightItem[]>([]);
  const [available, setAvailable] = useState(true);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [retry, setRetry] = useState(0);

  const loadInsights = useCallback(
    async (signal?: AbortSignal) => {
      const id = ++request.current;
      setLoading(true);
      setFailed(false);
      try {
        const res = await apiGet<InsightsResponse & { total: number }>(
          `/api/admin/insights?view=overview&limit=${page === null ? 3 : 20}&offset=${page ?? 0}`, signal);
        if (signal?.aborted || id !== request.current) return;
        setTotal(res.total ?? 0);
        if (page && page >= res.total) setPage(Math.max(0, page - 20));
        setAvailable(res.available !== false);
        setItems(res.items ?? []);
      } catch {
        if (signal?.aborted || id !== request.current) return;
        setFailed(true);
      } finally {
        if (!signal?.aborted && id === request.current) setLoading(false);
      }
    },
    [page],
  );

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    void loadInsights(controller.signal);
    return () => controller.abort();
  }, [active, refreshSignal, retry, loadInsights]);

  const handleRespond = async (item: InsightItem, action: "confirm" | "complete" | "dismiss") => {
    setBusyId(item.id);
    try {
      await apiPost(`/api/admin/insights/${encodeURIComponent(item.id)}/respond`, { action });
      request.current++;
      setRetry(n => n + 1);
      toast(action === "confirm" ? t("已确认线索") : action === "complete" ? t("已标记完成") : t("已忽略线索"));
    } catch (err) {
      showError(err);
    } finally {
      setBusyId(null);
    }
  };

  if (!failed && (!available || !items.length)) return null;

  return (
    <section className="lk-card">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="m-0 flex items-center gap-2 text-sm font-semibold sm:text-base">
          <Lightbulb className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />
          <span>{t("值得留意")}</span>
          {items.length > 0 && <Badge tone="neutral">{total}</Badge>}
        </h2>
        {total > 3 && page === null && (
          <Button size="sm" variant="ghost" onClick={() => setPage(0)}>
            {t("查看全部")}
            <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
          </Button>
        )}
        {page !== null && (
          <div className="flex flex-wrap items-center gap-1.5">
            <Button size="sm" disabled={!page} onClick={() => setPage(page - 20)}>{t("上一页")}</Button>
            <Button size="sm" disabled={page + 20 >= total} onClick={() => setPage(page + 20)}>{t("下一页")}</Button>
            <Button size="sm" onClick={() => setPage(null)}>{t("收起")}</Button>
          </div>
        )}
      </header>

      {failed ? (
        <div className="py-2.5 px-2">
          <Banner
            tone="warn"
            actions={
              <Button size="sm" onClick={() => setRetry((n) => n + 1)}>
                {t("重试")}
              </Button>
            }
          >
            {t("主动线索加载失败")}
          </Banner>
        </div>
      ) : loading && items.length === 0 ? (
        <p className="m-0 px-2 py-3 text-sm text-[var(--text-muted)]">{t("读取中…")}</p>
      ) : items.length === 0 ? (
        <p className="m-0 px-2 py-3 text-sm text-[var(--text-muted)]">{t("暂无待核对的主动线索")}</p>
      ) : (
        <ul className="m-0 list-none p-0">
          {items.map((item) => {
            const origin = originMeta(item, t);
            const evidenceCount = parseEvidenceCount(item);
            const busy = busyId === item.id;
            return (
              <li key={item.id} className="flex flex-col gap-2">
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    {item.kind === "past_failure" && <Badge tone="warn">{t("历史失败，请核对当前条件")}</Badge>}
                    <Badge tone={origin.tone}>{origin.label}</Badge>
                    <span className="text-xs text-[var(--text-muted)]">
                      {t("{0} 条依据", evidenceCount)}
                    </span>
                  </div>
                  <p className="m-0 wrap-anywhere text-sm font-medium leading-snug text-[var(--text-primary)]">
                    {item.summary}
                  </p>
                  {item.detail && (
                    <p className="m-0 line-clamp-2 wrap-anywhere text-xs leading-relaxed text-[var(--text-muted)]">
                      {item.detail}
                    </p>
                  )}
                </div>
                <div className="flex shrink-0 flex-wrap items-center justify-end gap-1.5 pt-0.5">
                  {item.state !== "confirmed" && (
                    <Button
                      size="sm"
                      variant="primary"
                      disabled={busy}
                      onClick={() => void handleRespond(item, "confirm")}
                    >
                      <Check className="h-3.5 w-3.5" aria-hidden="true" />
                      <span>{t("确认")}</span>
                    </Button>
                  )}
                  <Button
                    size="sm"
                    disabled={busy}
                    onClick={() => void handleRespond(item, "complete")}
                  >
                    <CheckCheck className="h-3.5 w-3.5" aria-hidden="true" />
                    <span>{t("已完成")}</span>
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={busy}
                    onClick={() => void handleRespond(item, "dismiss")}
                  >
                    <X className="h-3.5 w-3.5" aria-hidden="true" />
                    <span>{t("忽略")}</span>
                  </Button>
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

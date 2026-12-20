import { useCallback, useRef, useEffect, useState } from "react";
import { ArrowRight, Lightbulb, RefreshCw, ThumbsUp, X } from "lucide-react";
import { Badge, type BadgeTone } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { useViewActive } from "../components/KeepAlive";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import { fmtTime } from "../lib/format";
import type { InsightItem, InsightsResponse } from "../lib/types";

const INTERNAL_REF_PAREN_RE = /[（(\[]\s*(见|参考|来源|依据|如)?\s*([FMS]\d+(?:\s*[、,，/]\s*[FMS]\d+)*)\s*[）)\]]/g;
const INTERNAL_REF_TOKEN_RE = /[FMS]\d+/g;
const INTERNAL_REF_LOC_RE = /(?<![A-Za-z0-9_])([FMS]\d+)\s*(?:里|中)/g;
const INTERNAL_REF_INLINE_RE = /(?<![A-Za-z0-9_])([FMS]\d+)(?![A-Za-z0-9_])/g;
const COMMON_TECH_TOKENS = new Set([
  "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F10", "F11", "F12",
  "M1", "M2", "M3", "M4", "S3", "S24",
]);

function evidenceRefTags(item: InsightItem): Set<string> {
  const tags = new Set<string>();
  const prefixFor = (kind?: string) => (kind === "fact" ? "F" : kind === "memory" ? "M" : kind === "segment" ? "S" : "");
  const addRef = (kind?: string, id?: number | string) => {
    const prefix = prefixFor(kind);
    if (prefix && id !== undefined && id !== null) tags.add(`${prefix}${id}`);
  };
  for (const ev of item.evidence_preview ?? []) addRef(ev.kind, ev.id);
  const rawEv = Array.isArray(item.evidence)
    ? item.evidence
    : Array.isArray(item.evidence_json)
      ? item.evidence_json
      : typeof item.evidence_json === "string" && item.evidence_json.trim()
        ? (() => { try { const parsed: unknown = JSON.parse(item.evidence_json); return Array.isArray(parsed) ? parsed : []; } catch { return []; } })()
        : [];
  for (const ev of rawEv) {
    if (ev && typeof ev === "object" && "kind" in ev && "id" in ev) {
      addRef(String((ev as { kind?: unknown }).kind ?? ""), (ev as { id?: number | string }).id);
    }
  }
  return tags;
}

function cleanInsightText(text: string, refs: Set<string>): string {
  const hasRefs = refs.size > 0;
  return text
    .replace(INTERNAL_REF_PAREN_RE, (full, prefix: string | undefined, list: string) => {
      const tokens = list.match(INTERNAL_REF_TOKEN_RE) ?? [];
      if (!tokens.length) return full;
      if (hasRefs && tokens.every((tok) => refs.has(tok))) return "";
      if (prefix || tokens.some((tok) => !COMMON_TECH_TOKENS.has(tok))) return "";
      return full;
    })
    .replace(INTERNAL_REF_LOC_RE, (full, tok: string) => {
      if (hasRefs && refs.has(tok)) return "此前记录中";
      if (!hasRefs && tok.startsWith("F") && !COMMON_TECH_TOKENS.has(tok)) return "此前记录中";
      return full;
    })
    .replace(INTERNAL_REF_INLINE_RE, (full, tok: string) => {
      if (!hasRefs || !refs.has(tok) || COMMON_TECH_TOKENS.has(tok)) return full;
      return "";
    })
    .replace(/[（(]\s*[、,，/：:\s]*[）)]/g, "")
    .replace(/\s{2,}/g, " ")
    .replace(/\s+([，。、；：！？」）)\]])/g, "$1")
    .trim();
}

function parseEvidenceCount(item: InsightItem): number {
  if (typeof item.evidence_count === "number") return item.evidence_count;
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

function categoryMeta(category: string | undefined, t: (k: string) => string): { label: string; tone: BadgeTone } {
  switch (category) {
    case "risk":
      return { label: t("风险提醒"), tone: "warn" };
    case "opportunity":
      return { label: t("推进建议"), tone: "ok" };
    case "pattern":
      return { label: t("模式观察"), tone: "accent" };
    case "connection":
    default:
      return { label: t("跨源关联"), tone: "accent" };
  }
}

export function InsightsCard({ refreshSignal }: { refreshSignal: number }) {
  const { t, lang } = useI18n();
  const { toast, showError } = useToast();
  const active = useViewActive();

  const request = useRef(0);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState<number | null>(null);
  const [items, setItems] = useState<InsightItem[]>([]);
  const [available, setAvailable] = useState(true);
  const [lastAnalyzedAt, setLastAnalyzedAt] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [failed, setFailed] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [retry, setRetry] = useState(0);
  const pendingDismissRef = useRef<Map<string, { item: InsightItem; timer: number }>>(new Map());

  useEffect(() => {
    const pendingMap = pendingDismissRef.current;
    return () => {
      for (const [id, entry] of pendingMap.entries()) {
        window.clearTimeout(entry.timer);
        void apiPost(`/api/admin/insights/${encodeURIComponent(id)}/respond`, { action: "dismiss" }).catch(() => {});
      }
      pendingMap.clear();
    };
  }, []);

  const loadInsights = useCallback(
    async (signal?: AbortSignal) => {
      const id = ++request.current;
      setLoading(true);
      setFailed(false);
      try {
        const res = await apiGet<InsightsResponse>(
          `/api/admin/insights?view=overview&limit=${page === null ? 3 : 20}&offset=${page ?? 0}`, signal);
        if (signal?.aborted || id !== request.current) return;
        const nextTotal = res.total ?? res.items?.length ?? 0;
        setTotal(nextTotal);
        if (page && page >= nextTotal) setPage(Math.max(0, page - 20));
        setAvailable(res.available !== false);
        setItems(res.items ?? []);
        setLastAnalyzedAt(res.last_analyzed_at ?? null);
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

  const handleRespond = async (item: InsightItem, action: "confirm" | "dismiss") => {
    if (action === "dismiss") {
      if (pendingDismissRef.current.has(item.id)) return;
      setItems((prev) => prev.filter((x) => x.id !== item.id));
      setTotal((prev) => Math.max(0, prev - 1));
      const timer = window.setTimeout(() => {
        pendingDismissRef.current.delete(item.id);
        void apiPost(`/api/admin/insights/${encodeURIComponent(item.id)}/respond`, { action: "dismiss" })
          .then(() => {
            request.current++;
            setRetry((n) => n + 1);
          })
          .catch((err) => {
            setItems((prev) => (prev.some((x) => x.id === item.id) ? prev : [item, ...prev]));
            setTotal((prev) => prev + 1);
            showError(err);
          });
      }, 5000);
      pendingDismissRef.current.set(item.id, { item, timer });
      toast(t("已忽略建议"), false, {
        label: t("撤销"),
        onClick: () => {
          const entry = pendingDismissRef.current.get(item.id);
          if (!entry) return;
          window.clearTimeout(entry.timer);
          pendingDismissRef.current.delete(item.id);
          setItems((prev) => (prev.some((x) => x.id === entry.item.id) ? prev : [entry.item, ...prev]));
          setTotal((prev) => prev + 1);
          toast(t("已撤销忽略"));
        },
      });
      return;
    }
    setBusyId(item.id);
    try {
      await apiPost(`/api/admin/insights/${encodeURIComponent(item.id)}/respond`, { action });
      request.current++;
      setRetry((n) => n + 1);
      toast(t("已标记为有帮助"));
    } catch (err) {
      showError(err);
    } finally {
      setBusyId(null);
    }
  };

  const handleRefresh = async () => {
    if (refreshing) return;
    setRefreshing(true);
    try {
      const res = await apiPost<InsightsResponse & { ran?: boolean; generated?: number; skipped?: string }>(
        "/api/admin/insights/refresh", {},
      );
      if (res.available === false) {
        setAvailable(false);
        return;
      }
      setLastAnalyzedAt(res.last_analyzed_at ?? null);
      setRetry((n) => n + 1);
      if (res.ran) {
        toast(t("已完成全局分析，生成 {0} 条建议", res.generated ?? 0));
      } else if (res.skipped === "no_data") {
        toast(t("暂无足够材料生成建议"));
      }
    } catch (err) {
      showError(err);
    } finally {
      setRefreshing(false);
    }
  };

  if (!failed && (!available || !items.length)) return null;

  return (
    <section className="lk-card">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <h2 className="m-0 flex items-center gap-2 text-sm font-semibold sm:text-base">
            <Lightbulb className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />
            <span>{t("值得留意")}</span>
            {items.length > 0 && <Badge tone="neutral">{total}</Badge>}
          </h2>
          {lastAnalyzedAt && (
            <span className="text-xs text-[var(--text-muted)]">
              {t("更新于 {0}", fmtTime(lastAnalyzedAt, lang))}
            </span>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <Button
            size="sm"
            variant="ghost"
            disabled={refreshing}
            aria-label={t("立即分析一次")}
            onClick={() => void handleRefresh()}
          >
            <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`} aria-hidden="true" />
            <span>{refreshing ? t("分析中…") : t("刷新")}</span>
          </Button>
          {total > 3 && page === null && (
            <Button size="sm" variant="ghost" onClick={() => setPage(0)}>
              {t("查看全部")}
              <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
            </Button>
          )}
          {page !== null && (
            <>
              <Button size="sm" disabled={!page} onClick={() => setPage(page - 20)}>{t("上一页")}</Button>
              <Button size="sm" disabled={page + 20 >= total} onClick={() => setPage(page + 20)}>{t("下一页")}</Button>
              <Button size="sm" onClick={() => setPage(null)}>{t("收起")}</Button>
            </>
          )}
        </div>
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
      ) : (
        <ul className="m-0 list-none p-0">
          {items.map((item) => {
            const cat = categoryMeta(item.category, t);
            const evidenceCount = item.evidence_preview?.length || parseEvidenceCount(item);
            const refTags = evidenceRefTags(item);
            const busy = busyId === item.id;
            return (
              <li key={item.id} className="flex flex-col gap-2">
                <div className="min-w-0 flex-1 space-y-1.5">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Badge tone={cat.tone}>{cat.label}</Badge>
                    {evidenceCount > 0 && (
                      <span className="text-xs text-[var(--text-muted)]">
                        {t("关联 {0} 条线索", evidenceCount)}
                      </span>
                    )}
                  </div>
                  <p className="m-0 wrap-anywhere text-sm font-semibold leading-snug text-[var(--text-primary)]">
                    {cleanInsightText(item.summary, refTags)}
                  </p>
                  {item.detail && (
                    <p className="m-0 whitespace-pre-wrap wrap-anywhere text-sm leading-relaxed text-[var(--text-muted)]">
                      {cleanInsightText(item.detail, refTags)}
                    </p>
                  )}
                  {item.evidence_preview && item.evidence_preview.length > 0 && (
                    <details className="pt-0.5 text-xs text-[var(--text-muted)]">
                      <summary className="cursor-pointer select-none hover:text-[var(--text-primary)]">
                        {t("查看关联依据（{0} 条）", item.evidence_preview.length)}
                      </summary>
                      <ul className="m-0 mt-1.5 list-none space-y-1 border-l-2 border-[var(--border-hairline)] pl-2.5">
                        {item.evidence_preview.map((ev, idx) => (
                          <li key={`${ev.kind}:${ev.id}:${idx}`} className="leading-snug">
                            <span className="font-medium text-[var(--text-primary)]">{ev.label}</span>
                            {ev.text ? ` · ${ev.text}` : ""}
                          </li>
                        ))}
                      </ul>
                    </details>
                  )}
                </div>
                <div className="flex shrink-0 flex-wrap items-center justify-end gap-1.5 pt-0.5">
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={busy}
                    onClick={() => void handleRespond(item, "confirm")}
                  >
                    <ThumbsUp className="h-3.5 w-3.5" aria-hidden="true" />
                    <span>{t("有帮助")}</span>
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

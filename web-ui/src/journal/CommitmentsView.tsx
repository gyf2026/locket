import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ArrowRight, CheckCircle2, ClipboardCheck, Handshake, Loader2, RefreshCw } from "lucide-react";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { EmptyState } from "../components/EmptyState";
import { SegmentedControl } from "../components/SegmentedControl";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import { fmtTime, kindLabel, sourceDisplayName } from "../lib/format";
import type {
  CommitmentItem,
  CommitmentsResponse,
  MemoryItem,
  SourceCountItem,
  SourcesResponse,
} from "../lib/types";
import { navigateTo } from "../router";
import { useJournalReview } from "./useJournalReview";
import type { InspectorTab } from "./MemoryInspectorDrawer";

export interface CommitmentsViewProps {
  updatedMemory: MemoryItem | null;
  onInspect: (item: MemoryItem, tab: InspectorTab) => void;
}

type StatusFilter = "open" | "all" | "done";

const PAGE_SIZE = 60;

export function CommitmentsView({ updatedMemory, onInspect }: CommitmentsViewProps) {
  const { t, lang } = useI18n();
  const { toast, showError } = useToast();
  const reviewedAt = useJournalReview("commitments");

  const [statusFilter, setStatusFilter] = useState<StatusFilter>("open");
  const [sourceFilter, setSourceFilter] = useState("");
  const [personInput, setPersonInput] = useState("");
  const [personFilter, setPersonFilter] = useState("");
  const [sources, setSources] = useState<SourceCountItem[]>([]);

  const [items, setItems] = useState<CommitmentItem[]>([]);
  const [counts, setCounts] = useState<{ open: number; done: number }>({ open: 0, done: 0 });
  const [hasMore, setHasMore] = useState(false);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [togglingKey, setTogglingKey] = useState<string | null>(null);
  const [inspectingId, setInspectingId] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    apiGet<SourcesResponse>("/api/sources", controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) setSources(res.sources || []);
      })
      .catch(() => {});
    return () => controller.abort();
  }, []);

  // 筛选条件变化时会连续发起多次加载;只让最后一次请求写回,避免旧结果盖掉新结果。
  const loadSeq = useRef(0);

  const loadCommitments = useCallback(
    async (offset = 0, append = false) => {
      const seq = ++loadSeq.current;
      if (append) {
        setLoadingMore(true);
      } else {
        setLoading(true);
      }
      try {
        const qs = new URLSearchParams({
          status: statusFilter,
          limit: String(PAGE_SIZE),
          offset: String(offset),
        });
        if (sourceFilter) qs.set("source", sourceFilter);
        if (personFilter.trim()) qs.set("person", personFilter.trim());
        const res = await apiGet<CommitmentsResponse>(`/api/commitments?${qs.toString()}`);
        if (seq !== loadSeq.current) return;
        setItems((prev) => (append ? [...prev, ...(res.items || [])] : res.items || []));
        setCounts(res.counts || { open: 0, done: 0 });
        setHasMore(Boolean(res.has_more));
      } catch (err) {
        if (seq !== loadSeq.current) return;
        showError(err);
      } finally {
        if (seq === loadSeq.current) {
          setLoading(false);
          setLoadingMore(false);
        }
      }
    },
    [statusFilter, sourceFilter, personFilter, showError],
  );

  useEffect(() => {
    void loadCommitments(0, false);
  }, [loadCommitments, reviewedAt]);

  useEffect(() => {
    if (!updatedMemory) return;
    void loadCommitments(0, false);
  }, [updatedMemory, loadCommitments]);

  const groups = useMemo(() => {
    return {
      myTodos: items.filter((i) => i.category === "my_todos"),
      theirCommitments: items.filter((i) => i.category === "their_commitments"),
      decisions: items.filter((i) => i.category === "decisions"),
      nextSteps: items.filter((i) => i.category === "next"),
    };
  }, [items]);

  const entryKey = (entry: CommitmentItem) => `${entry.memory_id}:${entry.category}:${entry.item_key}`;

  const handleToggle = async (entry: CommitmentItem) => {
    const key = entryKey(entry);
    if (togglingKey) return;
    const nextDone = !entry.done;
    setTogglingKey(key);
    setItems((prev) => prev.map((it) => (entryKey(it) === key ? { ...it, done: nextDone } : it)));
    setCounts((prev) => ({
      open: Math.max(0, prev.open + (nextDone ? -1 : 1)),
      done: Math.max(0, prev.done + (nextDone ? 1 : -1)),
    }));
    try {
      await apiPost("/api/admin/commitments/toggle", {
        memory_id: entry.memory_id,
        category: entry.category,
        item_key: entry.item_key,
        done: nextDone,
      });
      toast(nextDone ? t("已标记为完成") : t("已恢复为待办"));
      if (statusFilter !== "all") {
        setItems((prev) => prev.filter((it) => entryKey(it) !== key));
      }
    } catch (err) {
      showError(err);
      void loadCommitments(0, false);
    } finally {
      setTogglingKey(null);
    }
  };

  const openSource = async (memoryId: string) => {
    setInspectingId(memoryId);
    try {
      const res = await apiGet<{ items: MemoryItem[] }>(
        `/api/admin/items?${new URLSearchParams({ ids: memoryId })}`,
      );
      const mem = res.items?.[0];
      if (!mem) {
        toast(t("没有找到该记忆"), true);
        return;
      }
      const tab: InspectorTab =
        mem.kind === "conversation" || mem.kind === "summary" ? "transcript" : "edit";
      onInspect(mem, tab);
    } catch (err) {
      showError(err);
    } finally {
      setInspectingId(null);
    }
  };

  const renderSection = (
    title: string,
    icon: React.ReactNode,
    entries: CommitmentItem[],
    emptyText: string,
    borderClass: string,
  ) => (
    <Card
      title={
        <span className="inline-flex items-center gap-2 font-editorial text-lg">
          {icon}
          <span>{title}</span>
          <Badge>{t("共 {0} 项", entries.length)}</Badge>
        </span>
      }
    >
      {entries.length === 0 ? (
        <p className="m-0 text-sm text-[var(--text-muted)]">{emptyText}</p>
      ) : (
        <div className="space-y-2.5">
          {entries.map((entry) => {
            const key = entryKey(entry);
            const people = entry.people ?? [];
            return (
              <div
                key={key}
                className={`flex flex-col gap-2 rounded-lg border border-[var(--border-hairline)] border-l-4 ${borderClass} bg-[var(--bg-canvas)] p-3.5 sm:flex-row sm:items-start sm:justify-between ${
                  entry.done ? "opacity-70" : ""
                }`}
              >
                <div className="flex min-w-0 flex-1 items-start gap-2.5">
                  <input
                    type="checkbox"
                    checked={entry.done}
                    disabled={togglingKey === key}
                    aria-label={entry.text}
                    onChange={() => void handleToggle(entry)}
                    className="mt-1 h-4 w-4 shrink-0 rounded accent-[var(--accent)] cursor-pointer"
                  />
                  <div className="min-w-0 flex-1 space-y-1.5">
                    <div
                      className={`text-sm font-medium leading-relaxed text-[var(--text-primary)] ${
                        entry.done ? "line-through text-[var(--text-muted)]" : ""
                      }`}
                    >
                      {entry.text}
                    </div>
                    <div className="flex flex-wrap items-center gap-1.5 text-xs text-[var(--text-muted)]">
                      <Badge>{kindLabel(entry.memory_kind, t)}</Badge>
                      <span>{fmtTime(entry.time, lang)}</span>
                      {entry.source && <span>· {sourceDisplayName(entry.source, entry.source_kind || "", t)}</span>}
                      {entry.memory_title && (
                        <span className="truncate font-medium text-[var(--text-primary)]/80">
                          · {entry.memory_title}
                        </span>
                      )}
                    </div>
                    {entry.review && (
                      <div className="flex flex-wrap items-center gap-1.5 text-xs">
                        <Badge tone="warn">
                          {entry.review.status === "completed" ? t("建议标为完成") : t("可能已被替代或取消")}
                        </Badge>
                        <Button
                          size="sm"
                          variant="ghost"
                          disabled={inspectingId === entry.review.evidence_id}
                          onClick={() => entry.review && void openSource(entry.review.evidence_id)}
                        >
                          {t("查看复核依据")}
                        </Button>
                      </div>
                    )}
                    {people.length > 0 && (
                      <div className="flex flex-wrap gap-1 pt-0.5">
                        {people.map((person) => (
                          <button
                            key={person}
                            type="button"
                            onClick={() =>
                              navigateTo(`#/journal/search?${new URLSearchParams({ person })}`)
                            }
                            className="rounded-full bg-[var(--accent-soft)]/60 px-2 py-0.5 text-[11px] text-[var(--accent)] hover:underline cursor-pointer"
                          >
                            @{person}
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                </div>

                <Button
                  size="sm"
                  variant="ghost"
                  disabled={inspectingId === entry.memory_id}
                  onClick={() => void openSource(entry.memory_id)}
                  className="shrink-0 self-start"
                >
                  <span>{t("查看来源记忆")}</span>
                  <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                </Button>
              </div>
            );
          })}
        </div>
      )}
    </Card>
  );

  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-start justify-between gap-3 border-b border-[var(--border-hairline)] pb-4">
        <div>
          <h1 className="font-editorial m-0 text-2xl font-semibold text-[var(--text-primary)]">
            {t("待办与决定")}
          </h1>
          <p className="mt-1 text-xs text-[var(--text-muted)]">
            {reviewedAt ? t("最近自动复核：{0}", fmtTime(reviewedAt, lang)) : t("每 6 小时复核")}
          </p>
          <p className="mt-1 mb-0 text-sm text-[var(--text-muted)]">
            {t("从记忆中提取的待办、承诺、决定与后续计划，支持勾选完成与筛选。")}
          </p>
        </div>

        <Button size="sm" onClick={() => void loadCommitments(0, false)} disabled={loading}>
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />
          <span>{t("刷新")}</span>
        </Button>
      </header>

      {/* Filter toolbar */}
      <div className="flex flex-wrap items-center gap-3">
        <SegmentedControl<StatusFilter>
          value={statusFilter}
          onChange={setStatusFilter}
          options={[
            { value: "open", label: t("未完成 ({0})", counts.open) },
            { value: "all", label: t("全部 ({0})", counts.open + counts.done) },
            { value: "done", label: t("已完成 ({0})", counts.done) },
          ]}
        />

        <select
          aria-label={t("来源")}
          value={sourceFilter}
          onChange={(e) => setSourceFilter(e.target.value)}
          className="lk-select w-40 text-sm"
        >
          <option value="">{t("全部来源")}</option>
          {sources.map((src) => (
            <option key={src.name} value={src.name}>
              {sourceDisplayName(src.name, src.kind, t, src.alias)}
            </option>
          ))}
        </select>

        <form
          onSubmit={(e) => {
            e.preventDefault();
            setPersonFilter(personInput);
          }}
          className="flex items-center gap-1.5"
        >
          <input
            type="text"
            value={personInput}
            onChange={(e) => {
              setPersonInput(e.target.value);
              if (!e.target.value.trim()) setPersonFilter("");
            }}
            placeholder={t("按人物筛选…")}
            className="lk-input w-36 text-sm"
          />
          {personInput.trim() && (
            <Button size="sm" type="submit">
              {t("筛选")}
            </Button>
          )}
        </form>
      </div>

      {loading ? (
        <div className="flex items-center gap-2 py-12 text-sm text-[var(--text-muted)]">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
          <span>{t("加载中…")}</span>
        </div>
      ) : items.length === 0 ? (
        <EmptyState
          icon={<ClipboardCheck className="h-5 w-5" aria-hidden="true" />}
          title={t("待办与决定")}
          description={
            statusFilter === "open"
              ? t("当前没有未完成的待办或决定。")
              : t("还没有符合条件的待办或决定。")
          }
        />
      ) : (
        <div className="space-y-5">
          {renderSection(
            t("我的待办"),
            <CheckCircle2 className="h-4 w-4 text-[var(--ok-fg)]" aria-hidden="true" />,
            groups.myTodos,
            t("暂无待办事项。"),
            "border-l-[var(--ok-fg)]",
          )}
          {renderSection(
            t("对方答应"),
            <Handshake className="h-4 w-4 text-[var(--cloud-fg)]" aria-hidden="true" />,
            groups.theirCommitments,
            t("暂无对方答应事项。"),
            "border-l-[var(--cloud-fg)]",
          )}
          {renderSection(
            t("决定"),
            <ClipboardCheck className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />,
            groups.decisions,
            t("暂无决定记录。"),
            "border-l-[var(--accent)]",
          )}
          {groups.nextSteps.length > 0 &&
            renderSection(
              t("下一步"),
              <ArrowRight className="h-4 w-4 text-[var(--warn-fg)]" aria-hidden="true" />,
              groups.nextSteps,
              t("暂无后续计划。"),
              "border-l-[var(--warn-fg)]",
            )}

          {hasMore && (
            <div className="flex justify-center pt-2">
              <Button
                size="sm"
                disabled={loadingMore}
                onClick={() => void loadCommitments(items.length, true)}
              >
                {loadingMore && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
                <span>{loadingMore ? t("加载中…") : t("加载更多")}</span>
              </Button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

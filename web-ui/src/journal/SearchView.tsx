import { useEffect, useState } from "react";
import { CheckSquare, Loader2, Search as SearchIcon, Sparkles, Tags, Trash2, X } from "lucide-react";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { useConfirm } from "../components/ConfirmDialog";
import { EmptyState } from "../components/EmptyState";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { shiftDate, sourceDisplayName } from "../lib/format";
import { Banner } from "../components/Banner";
import { SkeletonList } from "../components/Skeleton";
import { apiGet, apiPost } from "../lib/api";
import type { LiveStatusState } from "../lib/useLiveStatus";
import type { MemoryItem, SourceCountItem, SourcesResponse } from "../lib/types";
import { navigateTo } from "../router";
import { BatchTagModal } from "./BatchTagModal";
import { MemoryCard } from "./MemoryCard";
import type { InspectorTab } from "./MemoryInspectorDrawer";

export interface SearchViewProps {
  params: URLSearchParams;
  live: LiveStatusState;
  updatedMemory: MemoryItem | null;
  onInspect: (item: MemoryItem, tab: InspectorTab) => void;
}

export function SearchView({ params, live, updatedMemory, onInspect }: SearchViewProps) {
  const { t } = useI18n();
  const confirm = useConfirm();
  const { toast, showError } = useToast();

  const urlQ = params.get("q") || "";
  const urlTopic = params.get("topic") || "";
  const urlPerson = params.get("person") || "";
  const urlSource = params.get("source") || "";
  const urlKind = params.get("kind") || "";
  const urlSince = params.get("since") || "";
  const urlUntil = params.get("until") || "";

  const [qInput, setQInput] = useState(urlQ);
  const [topicInput, setTopicInput] = useState(urlTopic);
  const [personInput, setPersonInput] = useState(urlPerson);
  const [sourceInput, setSourceInput] = useState(urlSource);
  const [kindInput, setKindInput] = useState(urlKind);
  const [sinceInput, setSinceInput] = useState(urlSince);
  const [untilInput, setUntilInput] = useState(urlUntil);
  const [availableSources, setAvailableSources] = useState<SourceCountItem[]>([]);

  const [items, setItems] = useState<MemoryItem[]>([]);
  const [hasMore, setHasMore] = useState(false);
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [batchMode, setBatchMode] = useState(false);
  const [selectedIds, setSelectedIds] = useState<Record<string, boolean>>({});
  const [batchTagOpen, setBatchTagOpen] = useState(false);
  const [batchDeleting, setBatchDeleting] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    apiGet<SourcesResponse>("/api/sources", controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) setAvailableSources(res.sources || []);
      })
      .catch(() => {});
    return () => controller.abort();
  }, []);

  // Sync controlled inputs whenever hash params change
  useEffect(() => {
    setQInput(urlQ);
    setTopicInput(urlTopic);
    setPersonInput(urlPerson);
    setSourceInput(urlSource);
    setKindInput(urlKind);
    setSinceInput(urlSince);
    setUntilInput(urlUntil);
  }, [urlQ, urlTopic, urlPerson, urlSource, urlKind, urlSince, urlUntil]);

  const hasAnyUrlFilter = Boolean(
    urlQ.trim() || urlTopic.trim() || urlPerson.trim() || urlSource.trim() || urlKind || urlSince || urlUntil,
  );

  const [attempt, setAttempt] = useState(0);
  const [failed, setFailed] = useState(false);
  const invalidDates = Boolean(urlSince && urlUntil && urlSince > urlUntil);
  useEffect(() => {
    const controller = new AbortController();
    setFailed(false);
    setSelectedIds({});
    if (!hasAnyUrlFilter || invalidDates) {
      setItems([]);
      setHasMore(false);
      setLoading(false);
      return;
    }
    setLoading(true);
    const qs = new URLSearchParams({ limit: "30", offset: "0" });
    if (urlQ.trim()) qs.set("q", urlQ.trim());
    if (urlTopic.trim()) qs.set("topic", urlTopic.trim());
    if (urlPerson.trim()) qs.set("person", urlPerson.trim());
    if (urlSource.trim()) qs.set("source", urlSource.trim());
    if (urlKind) qs.set("kind", urlKind);
    if (urlSince) qs.set("since", urlSince);
    if (urlUntil) qs.set("until", /^\d{4}-\d{2}-\d{2}$/.test(urlUntil) ? shiftDate(urlUntil, 1) : urlUntil);
    apiGet<{ items: MemoryItem[]; has_more?: boolean }>(`/api/admin/search?${qs}`, controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) {
          setItems(res.items || []);
          setHasMore(Boolean(res.has_more));
        }
      })
      .catch((err) => {
        if (controller.signal.aborted) return;
        setFailed(true);
        showError(err);
      })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [attempt, hasAnyUrlFilter, invalidDates, urlQ, urlTopic, urlPerson, urlSource, urlKind, urlSince, urlUntil, showError]);

  const handleLoadMore = async () => {
    if (loadingMore || !hasMore) return;
    setLoadingMore(true);
    try {
      const qs = new URLSearchParams({ limit: "30", offset: String(items.length) });
      if (urlQ.trim()) qs.set("q", urlQ.trim());
      if (urlTopic.trim()) qs.set("topic", urlTopic.trim());
      if (urlPerson.trim()) qs.set("person", urlPerson.trim());
      if (urlSource.trim()) qs.set("source", urlSource.trim());
      if (urlKind) qs.set("kind", urlKind);
      if (urlSince) qs.set("since", urlSince);
      if (urlUntil) qs.set("until", /^\d{4}-\d{2}-\d{2}$/.test(urlUntil) ? shiftDate(urlUntil, 1) : urlUntil);
      const res = await apiGet<{ items: MemoryItem[]; has_more?: boolean }>(`/api/admin/search?${qs}`);
      setItems((prev) => {
        const seen = new Set(prev.map((m) => m.id));
        return [...prev, ...(res.items || []).filter((m) => !seen.has(m.id))];
      });
      setHasMore(Boolean(res.has_more));
    } catch (err) {
      showError(err);
    } finally {
      setLoadingMore(false);
    }
  };

  const selectedList = items.filter((m) => selectedIds[m.id]).map((m) => m.id);
  const selectedMemoryList = selectedList.filter((id) => id.startsWith("m:"));

  const handleBatchDelete = async () => {
    if (selectedList.length === 0 || batchDeleting) return;
    const ok = await confirm({
      title: t("批量删除"),
      message: t("将选中的 {0} 条记忆移入回收站？（30 天内可在控制台恢复）", selectedList.length),
      confirmLabel: t("删除"),
      danger: true,
    });
    if (!ok) return;
    setBatchDeleting(true);
    try {
      await apiPost("/api/admin/forget", { ids: selectedList });
      toast(t("已移入回收站"));
      const removed = new Set(selectedList);
      setItems((prev) => prev.filter((m) => !removed.has(m.id)));
      setSelectedIds({});
      await live.refreshNow();
    } catch (err) {
      showError(err);
    } finally {
      setBatchDeleting(false);
    }
  };

  useEffect(() => {
    if (!updatedMemory) return;
    setItems((prev) => prev.map((m) => (m.id === updatedMemory.id ? updatedMemory : m)));
  }, [updatedMemory]);

  const pushParams = (next: {
    q?: string;
    topic?: string;
    person?: string;
    source?: string;
    kind?: string;
    since?: string;
    until?: string;
  }) => {
    const qs = new URLSearchParams();
    if (next.q?.trim()) qs.set("q", next.q.trim());
    if (next.topic?.trim()) qs.set("topic", next.topic.trim());
    if (next.person?.trim()) qs.set("person", next.person.trim());
    if (next.source?.trim()) qs.set("source", next.source.trim());
    if (next.kind) qs.set("kind", next.kind);
    if (next.since) qs.set("since", next.since);
    if (next.until) qs.set("until", next.until);
    const queryStr = qs.toString();
    navigateTo(queryStr ? `#/journal/search?${queryStr}` : "#/journal/search");
  };

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    pushParams({
      q: qInput,
      topic: topicInput,
      person: personInput,
      source: sourceInput,
      kind: kindInput,
      since: sinceInput,
      until: untilInput,
    });
  };

  const handleClear = () => {
    setQInput("");
    setTopicInput("");
    setPersonInput("");
    setSourceInput("");
    setKindInput("");
    setSinceInput("");
    setUntilInput("");
    navigateTo("#/journal/search");
  };

  const semanticReady = live.searchSettings?.enabled && live.searchSettings?.state === "ready";
  const activeFilterCount = [kindInput, sourceInput, topicInput, personInput, sinceInput, untilInput].filter(
    (v) => v.trim() !== "",
  ).length;
  const [filtersOpen, setFiltersOpen] = useState(activeFilterCount > 0);
  const hasResults = hasAnyUrlFilter && !invalidDates && !failed && !loading && items.length > 0;

  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-hairline)] pb-4">
        <div className="flex flex-wrap items-center gap-2.5">
          <h1 className="font-editorial m-0 text-2xl font-semibold text-[var(--text-primary)]">
            {t("检索")}
          </h1>
          <Badge tone={semanticReady ? "ok" : "neutral"}>
            <Sparkles className="h-3 w-3" aria-hidden="true" />
            <span>{semanticReady ? t("语义检索已就绪") : t("仅关键词检索")}</span>
          </Badge>
        </div>
      </header>

      {/* Filter Form */}
      <form
        onSubmit={handleSubmit}
        className="lk-card space-y-3 p-4 sm:p-5"
      >
        {/* 一行：搜索框 + 检索 + 结果数 + 清除 */}
        <div className="flex flex-wrap items-center gap-2.5">
          <div className="relative min-w-48 flex-1">
            <SearchIcon
              className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-[var(--text-muted)]"
              aria-hidden="true"
            />
            <input
              type="text"
              aria-label={t("搜索")}
              value={qInput}
              onChange={(e) => setQInput(e.target.value)}
              placeholder={t("搜索正文、标题、决定或待办…")}
              className="lk-input w-full pl-9 text-sm"
            />
          </div>
          <Button type="submit" variant="primary">
            <SearchIcon className="h-4 w-4" aria-hidden="true" />
            <span>{t("检索")}</span>
          </Button>
          {(hasAnyUrlFilter || qInput || topicInput || personInput || sourceInput || kindInput || sinceInput || untilInput) && (
            <Button type="button" variant="ghost" onClick={handleClear}>
              <X className="h-4 w-4" aria-hidden="true" />
              <span>{t("清除筛选")}</span>
            </Button>
          )}
          {hasResults && (
            <span className="text-xs text-[var(--text-muted)]">
              {t("已加载 {0} 条结果", items.length)}
            </span>
          )}
        </div>

        <details
          className="lk-details"
          open={filtersOpen}
          onToggle={(e) => setFiltersOpen(e.currentTarget.open)}
        >
          <summary>
            <span className="inline-flex items-center gap-2">
              <span>{t("筛选条件")}</span>
              {activeFilterCount > 0 && <Badge tone="accent">{activeFilterCount}</Badge>}
            </span>
          </summary>
          <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-3">
          <div className="space-y-1">
            <label htmlFor="search-kind" className="block text-[11px] font-medium text-[var(--text-muted)]">
              {t("类型")}
            </label>
            <select
              id="search-kind"
              value={kindInput}
              onChange={(e) => setKindInput(e.target.value)}
              className="lk-input w-full text-sm"
            >
              <option value="">{t("全部类型")}</option>
              <option value="conversation">{t("交谈")}</option>
              <option value="summary">{t("摘要")}</option>
              <option value="activity">{t("活动")}</option>
              <option value="observation">{t("观察")}</option>
              <option value="profile">{t("画像")}</option>
              <option value="segment">{t("转写")}</option>
            </select>
          </div>

          <div className="space-y-1">
            <label htmlFor="search-source" className="block text-[11px] font-medium text-[var(--text-muted)]">
              {t("来源筛选")}
            </label>
            <select
              id="search-source"
              value={sourceInput}
              onChange={(e) => setSourceInput(e.target.value)}
              className="lk-input w-full text-sm"
            >
              <option value="">{t("全部来源")}</option>
              {sourceInput && !availableSources.some((s) => s.name === sourceInput) && (
                <option value={sourceInput}>{sourceInput}</option>
              )}
              {availableSources.map((src) => (
                <option key={src.name} value={src.name}>
                  {sourceDisplayName(src.name, src.kind, t, src.alias)}
                </option>
              ))}
            </select>
          </div>

          <div className="space-y-1">
            <label htmlFor="search-topic" className="block text-[11px] font-medium text-[var(--text-muted)]">
              {t("主题筛选")}
            </label>
            <input
              type="text"
              id="search-topic"
              value={topicInput}
              onChange={(e) => setTopicInput(e.target.value)}
              placeholder={t("主题")}
              className="lk-input w-full text-sm"
            />
          </div>

          <div className="space-y-1">
            <label htmlFor="search-person" className="block text-[11px] font-medium text-[var(--text-muted)]">
              {t("人物筛选")}
            </label>
            <input
              type="text"
              id="search-person"
              value={personInput}
              onChange={(e) => setPersonInput(e.target.value)}
              placeholder={t("人物")}
              className="lk-input w-full text-sm"
            />
          </div>

          <div className="space-y-1">
            <label htmlFor="search-since" className="block text-[11px] font-medium text-[var(--text-muted)]">
              {t("开始日期")}
            </label>
            <input
              type="date"
              max={untilInput || undefined}
              id="search-since"
              value={sinceInput}
              onChange={(e) => setSinceInput(e.target.value)}
              className="lk-input w-full text-sm"
            />
          </div>

          <div className="space-y-1">
            <label htmlFor="search-until" className="block text-[11px] font-medium text-[var(--text-muted)]">
              {t("结束日期（含当天）")}
            </label>
            <input
              type="date"
              min={sinceInput || undefined}
              id="search-until"
              value={untilInput}
              onChange={(e) => setUntilInput(e.target.value)}
              className="lk-input w-full text-sm"
            />
          </div>
          </div>
        </details>
      </form>

      {/* Results */}
      {!hasAnyUrlFilter ? (
        <EmptyState
          icon={<SearchIcon className="h-5 w-5" aria-hidden="true" />}
          title={t("检索")}
          description={t("输入关键词或选择筛选条件来查找记忆。")}
        />
      ) : invalidDates ? (
        <Banner tone="warn">{t("结束日期不能早于开始日期。")}</Banner>
      ) : failed ? (
        <Banner tone="bad" actions={<Button size="sm" onClick={() => setAttempt(n => n + 1)}>{t("重新加载")}</Button>}>
          {t("搜索失败，请重试。")}
        </Banner>
      ) : loading ? (
        <SkeletonList />
      ) : items.length === 0 ? (
        <EmptyState title={t("没有找到。")} />
      ) : (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-end gap-2">
            <Button
              size="sm"
              variant={batchMode ? "primary" : "ghost"}
              onClick={() => {
                setBatchMode((v) => !v);
                setSelectedIds({});
              }}
            >
              <CheckSquare className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{batchMode ? t("退出批量") : t("批量管理")}</span>
            </Button>
          </div>

          {batchMode && (
            <div className="flex flex-wrap items-center gap-2 rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-3.5 py-2.5">
              <Button
                size="sm"
                onClick={() => {
                  if (selectedList.length === items.length) {
                    setSelectedIds({});
                  } else {
                    const next: Record<string, boolean> = {};
                    for (const item of items) next[item.id] = true;
                    setSelectedIds(next);
                  }
                }}
              >
                {selectedList.length === items.length ? t("取消全选") : t("全选")}
              </Button>
              <span className="text-xs text-[var(--text-muted)]">
                {t("已选 {0} 条", selectedList.length)}
              </span>
              <div className="ml-auto flex flex-wrap items-center gap-2">
                <Button
                  size="sm"
                  disabled={selectedMemoryList.length === 0}
                  onClick={() => setBatchTagOpen(true)}
                >
                  <Tags className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{t("批量打标签")}</span>
                </Button>
                <Button
                  size="sm"
                  variant="danger"
                  disabled={selectedList.length === 0 || batchDeleting}
                  onClick={() => void handleBatchDelete()}
                >
                  <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{t("批量删除")}</span>
                </Button>
              </div>
            </div>
          )}

          {items.map((item) => (
            <MemoryCard
              key={item.id}
              item={item}
              showDate
              selectable={batchMode}
              selected={Boolean(selectedIds[item.id])}
              onToggleSelect={(id, checked) =>
                setSelectedIds((prev) => ({ ...prev, [id]: checked }))
              }
              onInspect={onInspect}
              onDeleted={(id) => setItems((prev) => prev.filter((m) => m.id !== id))}
              onTagClick={(type, name) =>
                pushParams({
                  q: qInput,
                  topic: type === "topic" ? name : topicInput,
                  person: type === "person" ? name : personInput,
                  source: sourceInput,
                  kind: kindInput,
                  since: sinceInput,
                  until: untilInput,
                })
              }
              onSourceClick={(name) =>
                pushParams({
                  q: qInput,
                  topic: topicInput,
                  person: personInput,
                  source: name,
                  kind: kindInput,
                  since: sinceInput,
                  until: untilInput,
                })
              }
            />
          ))}

          {hasMore && (
            <div className="flex justify-center pt-2">
              <Button size="sm" disabled={loadingMore} onClick={() => void handleLoadMore()}>
                {loadingMore && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
                <span>{loadingMore ? t("加载中…") : t("加载更多")}</span>
              </Button>
            </div>
          )}
        </div>
      )}

      <BatchTagModal
        open={batchTagOpen}
        ids={selectedMemoryList}
        onClose={() => setBatchTagOpen(false)}
        onUpdated={(updated) => {
          const map = new Map(updated.map((m) => [m.id, m]));
          setItems((prev) => prev.map((m) => map.get(m.id) ?? m));
          setSelectedIds({});
        }}
      />
    </div>
  );
}

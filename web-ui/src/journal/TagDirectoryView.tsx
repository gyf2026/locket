import { useCallback, useEffect, useMemo, useState } from "react";
import { ArrowUpRight, Hash, Loader2, Search, User, X } from "lucide-react";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { EmptyState } from "../components/EmptyState";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet } from "../lib/api";
import { fmtTime } from "../lib/format";
import type { MemoryItem, TagCount, TagsResponse } from "../lib/types";
import { navigateTo } from "../router";
import { MemoryCard } from "./MemoryCard";
import type { InspectorTab } from "./MemoryInspectorDrawer";

export interface TagDirectoryViewProps {
  kind: "topic" | "person";
  selectedParam: string | null;
  updatedMemory: MemoryItem | null;
  onInspect: (item: MemoryItem, tab: InspectorTab) => void;
}

export function TagDirectoryView({
  kind,
  selectedParam,
  updatedMemory,
  onInspect,
}: TagDirectoryViewProps) {
  const { t, lang } = useI18n();
  const { showError } = useToast();

  const [tags, setTags] = useState<TagCount[]>([]);
  const [loadingTags, setLoadingTags] = useState(true);
  const [filterText, setFilterText] = useState("");
  const [items, setItems] = useState<MemoryItem[]>([]);
  const [hasMore, setHasMore] = useState(false);
  const [loadingItems, setLoadingItems] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);

  const selected = selectedParam?.trim() || "";
  const routeBase = kind === "topic" ? "#/journal/topics" : "#/journal/people";
  const heading = kind === "topic" ? t("主题") : t("人物");

  useEffect(() => {
    let cancelled = false;
    setLoadingTags(true);
    apiGet<TagsResponse>("/api/tags")
      .then((res) => {
        if (!cancelled) {
          setTags(kind === "topic" ? res.topics || [] : res.people || []);
        }
      })
      .catch((err) => {
        if (!cancelled) showError(err);
      })
      .finally(() => {
        if (!cancelled) setLoadingTags(false);
      });
    return () => {
      cancelled = true;
    };
  }, [kind, showError]);

  const loadMatches = useCallback(
    async (tagName: string, offset = 0, append = false) => {
      if (!tagName) {
        setItems([]);
        setHasMore(false);
        return;
      }
      if (append) {
        setLoadingMore(true);
      } else {
        setLoadingItems(true);
      }
      try {
        const qs = new URLSearchParams({ [kind]: tagName, limit: "30", offset: String(offset) });
        const res = await apiGet<{ items: MemoryItem[]; has_more?: boolean }>(
          `/api/admin/search?${qs.toString()}`,
        );
        setItems((prev) => (append ? [...prev, ...(res.items || [])] : res.items || []));
        setHasMore(Boolean(res.has_more));
      } catch (err) {
        showError(err);
        if (!append) setItems([]);
      } finally {
        setLoadingItems(false);
        setLoadingMore(false);
      }
    },
    [kind, showError],
  );

  useEffect(() => {
    void loadMatches(selected, 0, false);
  }, [selected, loadMatches]);

  useEffect(() => {
    if (!updatedMemory) return;
    setItems((prev) => prev.map((m) => (m.id === updatedMemory.id ? updatedMemory : m)));
  }, [updatedMemory]);

  const filteredTags = useMemo(() => {
    const q = filterText.trim().toLowerCase();
    if (!q) return tags;
    return tags.filter((tag) => tag.name.toLowerCase().includes(q));
  }, [tags, filterText]);

  const selectTag = (name: string) => {
    if (!name) {
      navigateTo(routeBase);
      return;
    }
    navigateTo(`${routeBase}?${new URLSearchParams({ selected: name })}`);
  };

  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-hairline)] pb-4">
        <div className="flex items-center gap-2.5">
          <h1 className="font-editorial m-0 text-2xl font-semibold text-[var(--text-primary)]">
            {heading}
          </h1>
          <Badge>{t("共 {0} 项", tags.length)}</Badge>
        </div>

        <div className="relative w-full sm:w-64">
          <Search
            className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[var(--text-muted)]"
            aria-hidden="true"
          />
          <input
            type="text"
            value={filterText}
            onChange={(e) => setFilterText(e.target.value)}
            placeholder={kind === "topic" ? t("筛选主题…") : t("筛选人物…")}
            className="lk-input w-full pl-8 text-sm"
          />
        </div>
      </header>

      {loadingTags ? (
        <div className="flex items-center gap-2 py-8 text-sm text-[var(--text-muted)]">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
          <span>{t("加载中…")}</span>
        </div>
      ) : tags.length === 0 ? (
        <EmptyState
          icon={
            kind === "topic" ? (
              <Hash className="h-5 w-5" aria-hidden="true" />
            ) : (
              <User className="h-5 w-5" aria-hidden="true" />
            )
          }
          title={heading}
          description={
            kind === "topic" ? t("还没有提取到主题标签。") : t("还没有识别出人物标签。")
          }
        />
      ) : filteredTags.length === 0 ? (
        <EmptyState title={t("没有找到。")} />
      ) : (
        <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-3">
          {filteredTags.map((tag) => {
            const active = tag.name === selected;
            return (
              <button
                key={tag.name}
                type="button"
                onClick={() => selectTag(active ? "" : tag.name)}
                className={`flex flex-col gap-1.5 rounded-xl border p-3.5 text-left transition-colors cursor-pointer ${
                  active
                    ? "border-[var(--accent)] bg-[var(--accent-soft)]/50"
                    : "border-[var(--border-hairline)] bg-[var(--bg-elevated)] hover:border-[var(--text-muted)]/40"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate font-editorial text-base font-semibold text-[var(--text-primary)]">
                    {kind === "topic" ? `# ${tag.name}` : tag.name}
                  </span>
                  <Badge tone={active ? "accent" : "neutral"}>{t("共 {0} 条", tag.count)}</Badge>
                </div>
                {tag.last && (
                  <div className="text-xs text-[var(--text-muted)]">
                    {t("最近活跃：{0}", fmtTime(tag.last, lang))}
                  </div>
                )}
              </button>
            );
          })}
        </div>
      )}

      {/* Selected tag detail panel */}
      {selected ? (
        <section className="space-y-4 border-t border-[var(--border-hairline)] pt-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="font-editorial m-0 text-xl font-semibold text-[var(--text-primary)]">
              {kind === "topic" ? t("「{0}」的结果", selected) : t("{0} 的记忆", selected)}
            </h2>
            <div className="flex items-center gap-2">
              <Button
                size="sm"
                onClick={() =>
                  navigateTo(`#/journal/search?${new URLSearchParams({ [kind]: selected })}`)
                }
              >
                <ArrowUpRight className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{t("在检索页打开")}</span>
              </Button>
              <Button size="sm" variant="ghost" onClick={() => selectTag("")}>
                <X className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{t("清除选择")}</span>
              </Button>
            </div>
          </div>

          {loadingItems ? (
            <div className="flex items-center gap-2 py-8 text-sm text-[var(--text-muted)]">
              <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
              <span>{t("加载中…")}</span>
            </div>
          ) : items.length === 0 ? (
            <EmptyState title={t("没有找到。")} />
          ) : (
            <div className="space-y-4">
              {items.map((item) => (
                <MemoryCard
                  key={item.id}
                  item={item}
                  showDate
                  onInspect={onInspect}
                  onDeleted={(id) => setItems((prev) => prev.filter((m) => m.id !== id))}
                />
              ))}
              {hasMore && (
                <div className="flex justify-center pt-2">
                  <Button
                    size="sm"
                    disabled={loadingMore}
                    onClick={() => void loadMatches(selected, items.length, true)}
                  >
                    {loadingMore && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
                    <span>{loadingMore ? t("加载中…") : t("加载更多")}</span>
                  </Button>
                </div>
              )}
            </div>
          )}
        </section>
      ) : (
        tags.length > 0 && (
          <p className="m-0 text-center text-xs text-[var(--text-muted)]">
            {kind === "topic" ? t("选择一个主题查看相关记忆") : t("选择一位人物查看相关记忆")}
          </p>
        )
      )}
    </div>
  );
}

import { useEffect, useMemo, useState } from "react";
import {
  ArrowLeft,
  ArrowUpRight,
  Bot,
  Cpu,
  FileAudio,
  Layers,
  Loader2,
  Mic,
  PenLine,
  Pencil,
  Search,
  Smartphone,
  Sparkles,
} from "lucide-react";
import { Badge } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { EmptyState } from "../components/EmptyState";
import { Modal } from "../components/Modal";
import { SegmentedControl } from "../components/SegmentedControl";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import {
  fmtTime,
  sourceCategory,
  sourceDisplayName,
  sourceKindLabel,
  type SourceCategory,
} from "../lib/format";
import type { MemoryItem, SourceCountItem, SourcesResponse } from "../lib/types";
import { navigateTo } from "../router";
import { MemoryCard } from "./MemoryCard";
import type { InspectorTab } from "./MemoryInspectorDrawer";

export interface SourcesViewProps {
  selectedParam: string | null;
  updatedMemory: MemoryItem | null;
  onInspect: (item: MemoryItem, tab: InspectorTab) => void;
}

type CategoryFilter = "all" | SourceCategory;
type DetailScope = "memories" | "segments" | "all";

function SourceIcon({ name, kind, className = "h-4 w-4" }: { name: string; kind: string; className?: string }) {
  if (kind === "mic") return <Mic className={className} aria-hidden="true" />;
  if (kind === "device") {
    return name.startsWith("phone") ? (
      <Smartphone className={className} aria-hidden="true" />
    ) : (
      <Cpu className={className} aria-hidden="true" />
    );
  }
  if (kind === "file") return <FileAudio className={className} aria-hidden="true" />;
  if (kind === "agent") return <Bot className={className} aria-hidden="true" />;
  if (name === "web") return <PenLine className={className} aria-hidden="true" />;
  return <Sparkles className={className} aria-hidden="true" />;
}

export function SourcesView({ selectedParam, updatedMemory, onInspect }: SourcesViewProps) {
  const { t, lang } = useI18n();
  const { toast, showError } = useToast();

  const [sources, setSources] = useState<SourceCountItem[]>([]);
  const [loadingSources, setLoadingSources] = useState(true);
  const [sourcesFailed, setSourcesFailed] = useState(false);
  const [sourcesAttempt, setSourcesAttempt] = useState(0);
  const [filterText, setFilterText] = useState("");
  const [category, setCategory] = useState<CategoryFilter>("all");
  // 已从服务端拉取的原始条数。「记忆」范围会在客户端过滤掉对话片段,翻页要按原始条数算,否则会重复拉取。
  const [rawCount, setRawCount] = useState(0);

  const [detailScope, setDetailScope] = useState<DetailScope>("memories");
  const [items, setItems] = useState<MemoryItem[]>([]);
  const [hasMore, setHasMore] = useState(false);
  const [loadingItems, setLoadingItems] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [itemsFailed, setItemsFailed] = useState(false);
  const [itemsAttempt, setItemsAttempt] = useState(0);

  // Alias & note edit modal
  const [metaOpen, setMetaOpen] = useState(false);
  const [metaAlias, setMetaAlias] = useState("");
  const [metaNote, setMetaNote] = useState("");
  const [savingMeta, setSavingMeta] = useState(false);

  const selected = selectedParam || "";

  useEffect(() => {
    const controller = new AbortController();
    setLoadingSources(true);
    setSourcesFailed(false);
    apiGet<SourcesResponse>("/api/sources", controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) setSources(res.sources || []);
      })
      .catch((err) => {
        if (controller.signal.aborted) return;
        setSourcesFailed(true);
        showError(err);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingSources(false);
      });
    return () => controller.abort();
  }, [sourcesAttempt, showError]);

  useEffect(() => {
    setDetailScope("memories");
  }, [selected]);

  useEffect(() => {
    if (!selected) {
      setItems([]);
      setRawCount(0);
      setHasMore(false);
      setItemsFailed(false);
      setLoadingItems(false);
      return;
    }
    const controller = new AbortController();
    setLoadingItems(true);
    setItemsFailed(false);
    const qs = new URLSearchParams({ source: selected, limit: "40", offset: "0" });
    if (detailScope === "segments") qs.set("kind", "segment");
    apiGet<{ items: MemoryItem[]; has_more?: boolean }>(`/api/admin/search?${qs.toString()}`, controller.signal)
      .then((res) => {
        if (controller.signal.aborted) return;
        const raw = res.items || [];
        setItems(detailScope === "memories" ? raw.filter((m) => m.kind !== "segment") : raw);
        setRawCount(raw.length);
        setHasMore(Boolean(res.has_more));
      })
      .catch((err) => {
        if (controller.signal.aborted) return;
        setItemsFailed(true);
        showError(err);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingItems(false);
      });
    return () => controller.abort();
  }, [selected, detailScope, itemsAttempt, showError]);

  const handleLoadMore = async () => {
    if (!selected || loadingMore || !hasMore) return;
    setLoadingMore(true);
    try {
      const qs = new URLSearchParams({ source: selected, limit: "40", offset: String(rawCount) });
      if (detailScope === "segments") qs.set("kind", "segment");
      const res = await apiGet<{ items: MemoryItem[]; has_more?: boolean }>(`/api/admin/search?${qs.toString()}`);
      const raw = res.items || [];
      const next = detailScope === "memories" ? raw.filter((m) => m.kind !== "segment") : raw;
      setRawCount((prev) => prev + raw.length);
      setItems((prev) => {
        const seen = new Set(prev.map((m) => m.id));
        return [...prev, ...next.filter((m) => !seen.has(m.id))];
      });
      setHasMore(Boolean(res.has_more));
    } catch (err) {
      showError(err);
    } finally {
      setLoadingMore(false);
    }
  };

  useEffect(() => {
    if (!updatedMemory) return;
    setItems((prev) => prev.map((m) => (m.id === updatedMemory.id ? updatedMemory : m)));
  }, [updatedMemory]);

  const filteredSources = useMemo(() => {
    const q = filterText.trim().toLowerCase();
    return sources.filter((src) => {
      if (category !== "all" && sourceCategory(src.kind) !== category) return false;
      if (!q) return true;
      const display = sourceDisplayName(src.name, src.kind, t, src.alias).toLowerCase();
      return (
        src.name.toLowerCase().includes(q) ||
        display.includes(q) ||
        (src.note || "").toLowerCase().includes(q)
      );
    });
  }, [sources, category, filterText, t]);

  const grouped = useMemo(() => {
    const groups: Array<{ key: SourceCategory; title: string; list: SourceCountItem[] }> = [
      { key: "device", title: t("输入设备"), list: [] },
      { key: "agent", title: t("写入 Agent"), list: [] },
      { key: "system", title: t("系统"), list: [] },
    ];
    const map = new Map(groups.map((g) => [g.key, g]));
    for (const src of filteredSources) {
      map.get(sourceCategory(src.kind))?.list.push(src);
    }
    return groups.filter((g) => g.list.length > 0);
  }, [filteredSources, t]);

  const selectedMeta = useMemo(
    () => sources.find((s) => s.name === selected) ?? null,
    [sources, selected],
  );

  const selectSource = (name: string) => {
    if (!name) {
      navigateTo("#/journal/sources");
      return;
    }
    navigateTo(`#/journal/sources?${new URLSearchParams({ selected: name })}`);
  };

  const openMetaEditor = () => {
    setMetaAlias(selectedMeta?.alias || "");
    setMetaNote(selectedMeta?.note || "");
    setMetaOpen(true);
  };

  const handleSaveMeta = async () => {
    if (!selected || savingMeta) return;
    setSavingMeta(true);
    try {
      const updated = await apiPost<{ name: string; alias: string; note: string }>(
        "/api/admin/sources/meta",
        { name: selected, alias: metaAlias.trim(), note: metaNote.trim() },
      );
      setSources((prev) =>
        prev.map((s) =>
          s.name === selected ? { ...s, alias: updated.alias, note: updated.note } : s,
        ),
      );
      toast(t("已更新来源备注"));
      setMetaOpen(false);
    } catch (err) {
      showError(err);
    } finally {
      setSavingMeta(false);
    }
  };

  if (selected) {
    const kind = selectedMeta?.kind ?? (selected.startsWith("file:") ? "file" : selected === "mic" ? "mic" : "device");
    const displayName = sourceDisplayName(selected, kind, t, selectedMeta?.alias);
    return (
      <div className="space-y-6">
        <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-hairline)] pb-4">
          <div className="flex flex-wrap items-center gap-2.5">
            <Button size="sm" variant="ghost" onClick={() => selectSource("")}>
              <ArrowLeft className="h-4 w-4" aria-hidden="true" />
              <span>{t("返回全部来源")}</span>
            </Button>
            <div className="flex flex-wrap items-center gap-2">
              <span className="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-[var(--accent-soft)] text-[var(--accent)]">
                <SourceIcon name={selected} kind={kind} className="h-4 w-4" />
              </span>
              <div>
                <h1 className="font-editorial m-0 text-2xl font-semibold text-[var(--text-primary)]">
                  {displayName}
                </h1>
                {selectedMeta?.note && (
                  <p className="m-0 text-xs text-[var(--text-muted)]">{selectedMeta.note}</p>
                )}
              </div>
              <Badge tone="neutral">{sourceKindLabel(selected, kind, t)}</Badge>
              {selectedMeta && (
                <Badge tone="accent">
                  {t("{0} 条记忆 · {1} 句转写", selectedMeta.memories, selectedMeta.segments)}
                </Badge>
              )}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" variant="ghost" onClick={openMetaEditor}>
              <Pencil className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{t("编辑别名")}</span>
            </Button>
            <SegmentedControl<DetailScope>
              value={detailScope}
              onChange={setDetailScope}
              ariaLabel={t("来源内容范围")}
              options={[
                { value: "memories", label: t("记忆") },
                { value: "segments", label: t("原始转写") },
                { value: "all", label: t("全部") },
              ]}
            />
            <Button
              size="sm"
              onClick={() =>
                navigateTo(`#/journal/search?${new URLSearchParams({ source: selected })}`)
              }
            >
              <ArrowUpRight className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{t("在检索页打开")}</span>
            </Button>
          </div>
        </header>

        {itemsFailed ? (
          <Banner
            tone="bad"
            actions={
              <Button size="sm" onClick={() => setItemsAttempt((n) => n + 1)}>
                {t("重新加载")}
              </Button>
            }
          >
            {t("加载该来源的记录失败。")}
          </Banner>
        ) : loadingItems ? (
          <div className="flex items-center gap-2 py-12 text-sm text-[var(--text-muted)]">
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
            <span>{t("加载中…")}</span>
          </div>
        ) : items.length === 0 ? (
          <EmptyState
            icon={<Layers className="h-5 w-5" aria-hidden="true" />}
            title={displayName}
            description={t("该来源下暂无符合条件的记录。")}
          />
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
                <Button size="sm" disabled={loadingMore} onClick={() => void handleLoadMore()}>
                  {loadingMore && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
                  <span>{loadingMore ? t("加载中…") : t("加载更多")}</span>
                </Button>
              </div>
            )}
          </div>
        )}

        <Modal
          open={metaOpen}
          onClose={() => !savingMeta && setMetaOpen(false)}
          title={t("编辑来源别名与备注")}
          maxWidthClass="max-w-md"
          footer={
            <>
              <Button onClick={() => setMetaOpen(false)} disabled={savingMeta}>
                {t("取消")}
              </Button>
              <Button variant="primary" onClick={() => void handleSaveMeta()} disabled={savingMeta}>
                {savingMeta && <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />}
                <span>{t("保存")}</span>
              </Button>
            </>
          }
        >
          <div className="space-y-3">
            <div className="text-xs text-[var(--text-muted)]">
              {t("原始标识：")}
              <span className="font-mono">{selected}</span>
            </div>
            <label className="block space-y-1">
              <span className="text-xs font-medium text-[var(--text-muted)]">{t("显示别名（留空恢复默认）")}</span>
              <input
                type="text"
                value={metaAlias}
                onChange={(e) => setMetaAlias(e.target.value)}
                maxLength={60}
                placeholder={t("例如：书房录音麦、Kiro 助手")}
                className="lk-input w-full text-sm"
              />
            </label>
            <label className="block space-y-1">
              <span className="text-xs font-medium text-[var(--text-muted)]">{t("备注说明（可选）")}</span>
              <textarea
                rows={2}
                value={metaNote}
                onChange={(e) => setMetaNote(e.target.value)}
                maxLength={300}
                placeholder={t("记录这个设备或 Agent 的用途…")}
                className="lk-input w-full resize-y text-sm"
              />
            </label>
          </div>
        </Modal>
      </div>
    );
  }

  const renderCard = (src: SourceCountItem) => {
    const displayName = sourceDisplayName(src.name, src.kind, t, src.alias);
    const cat = sourceCategory(src.kind);
    return (
      <button
        key={src.name}
        type="button"
        onClick={() => selectSource(src.name)}
        className="flex flex-col gap-2 rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4 text-left transition-colors hover:border-[var(--text-muted)]/40 cursor-pointer"
      >
        <div className="flex items-start justify-between gap-2">
          <div className="flex min-w-0 items-center gap-2.5">
            <span className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-[var(--accent-soft)] text-[var(--accent)]">
              <SourceIcon name={src.name} kind={src.kind} className="h-4 w-4" />
            </span>
            <div className="min-w-0">
              <div className="truncate font-editorial text-base font-semibold text-[var(--text-primary)]">
                {displayName}
              </div>
              {displayName !== src.name && (
                <div className="truncate font-mono text-[11px] text-[var(--text-muted)]">
                  {src.name}
                </div>
              )}
            </div>
          </div>
          <Badge tone={cat === "agent" ? "cloud" : cat === "device" ? "local" : "neutral"}>
            {sourceKindLabel(src.name, src.kind, t)}
          </Badge>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--text-muted)]">
          <span>
            {src.memories > 0 && src.segments > 0
              ? t("{0} 条记忆 · {1} 句转写", src.memories, src.segments)
              : src.memories > 0
                ? t("共 {0} 条记忆", src.memories)
                : t("共 {0} 句转写", src.segments)}
          </span>
          {src.last && <span>{t("最近活跃：{0}", fmtTime(src.last, lang))}</span>}
        </div>
      </button>
    );
  };

  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-hairline)] pb-4">
        <div className="flex items-center gap-2.5">
          <h1 className="font-editorial m-0 text-2xl font-semibold text-[var(--text-primary)]">
            {t("来源")}
          </h1>
          <Badge>{t("共 {0} 项", sources.length)}</Badge>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <SegmentedControl<CategoryFilter>
            value={category}
            onChange={setCategory}
            ariaLabel={t("来源分类")}
            options={[
              { value: "all", label: t("全部") },
              { value: "device", label: t("输入设备") },
              { value: "agent", label: t("写入 Agent") },
              { value: "system", label: t("系统") },
            ]}
          />
          <div className="relative w-full sm:w-56">
            <Search
              className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[var(--text-muted)]"
              aria-hidden="true"
            />
            <input
              type="text"
              value={filterText}
              onChange={(e) => setFilterText(e.target.value)}
              placeholder={t("筛选来源…")}
              className="lk-input w-full pl-8 text-sm"
            />
          </div>
        </div>
      </header>

      {sourcesFailed ? (
        <Banner
          tone="bad"
          actions={
            <Button size="sm" onClick={() => setSourcesAttempt((n) => n + 1)}>
              {t("重新加载")}
            </Button>
          }
        >
          {t("加载记忆来源失败。")}
        </Banner>
      ) : loadingSources ? (
        <div className="flex items-center gap-2 py-8 text-sm text-[var(--text-muted)]">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
          <span>{t("加载中…")}</span>
        </div>
      ) : sources.length === 0 ? (
        <EmptyState
          icon={<Layers className="h-5 w-5" aria-hidden="true" />}
          title={t("来源")}
          description={t("还没有记录到任何记忆来源（设备、音频文件或写入 Agent）。")}
        />
      ) : filteredSources.length === 0 ? (
        <EmptyState title={t("没有找到。")} />
      ) : category === "all" ? (
        <div className="space-y-6">
          {grouped.map((group) => (
            <section key={group.key} className="space-y-2.5">
              <div className="flex items-center gap-2">
                <h2 className="m-0 text-sm font-semibold text-[var(--text-muted)]">
                  {group.title}
                </h2>
                <Badge>{group.list.length}</Badge>
              </div>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
                {group.list.map(renderCard)}
              </div>
            </section>
          ))}
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {filteredSources.map(renderCard)}
        </div>
      )}
    </div>
  );
}

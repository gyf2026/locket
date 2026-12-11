import { useEffect, useRef, useState, type ReactNode } from "react";
import { ArrowRight, Eye, EyeOff, FileAudio, FolderGit2, ListTodo, PenLine, Sparkles } from "lucide-react";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { useViewActive } from "../components/KeepAlive";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import { fmtTime } from "../lib/format";
import type { CommitmentItem, MemoryItem } from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { navigateTo } from "../router";
import {
  factHash, FOCUS_PATH, HIDDEN_PATH, memoryPreview, PROJECTS_HASH, TODO_FACTS_PATH, TRANSCRIPT_HASH,
  type FocusItem, type InspectMemory, type JournalFact, type OpenMemory,
} from "./journalContent";

interface OverviewItem {
  id: string;
  title: string;
  excerpt?: string;
  time: string;
  source?: string;
  open: () => void;
}

interface OverviewData {
  commitments: CommitmentItem[];
  facts: JournalFact[];
  focus: FocusItem[];
  projectFacts: (JournalFact & { entities: { id: number; name: string; kind: string }[] })[];
  summaries: MemoryItem[];
}

type OverviewResults = Partial<OverviewData>;

export function JournalOverview({ live, refreshSignal, onOpenQuickNote, onInspect, onOpenMemory }: {
  live: LiveStatusState;
  refreshSignal: number;
  onOpenQuickNote?: () => void;
  onInspect: InspectMemory;
  onOpenMemory: OpenMemory;
}) {
  const { t, lang } = useI18n();
  const { showError } = useToast();
  const active = useViewActive();
  const [data, setData] = useState<OverviewResults>({});
  const [loadState, setLoadState] = useState<"loading" | "ready" | "failed">("loading");
  const [refresh, setRefresh] = useState(0);
  const [hiddenIds, setHiddenIds] = useState<string[] | null>(null);
  const [hiddenError, setHiddenError] = useState(false);
  const [showHidden, setShowHidden] = useState(false);
  const [saving, setSaving] = useState(false);
  const hiddenRequest = useRef(0);
  const visibilityPending = useRef(false);

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    const signal = controller.signal;
    setLoadState("loading");
    void (async () => {
      const [commitments, facts, focus, projectFacts, summaries, conversations] = await Promise.allSettled([
        apiGet<{ items: CommitmentItem[] }>("/api/commitments?status=open&limit=32", signal),
        apiGet<{ hits: JournalFact[] }>(`${TODO_FACTS_PATH}&states=confirmed&limit=24`, signal),
        apiGet<{ items: FocusItem[] }>(FOCUS_PATH, signal),
        apiGet<{ hits: OverviewData["projectFacts"] }>("/api/admin/context/facts?types=progress,decision,blocker&states=confirmed&limit=36", signal),
        apiGet<{ items: MemoryItem[] }>("/api/admin/search?kind=summary&limit=20", signal),
        apiGet<{ items: MemoryItem[] }>("/api/admin/search?kind=conversation&limit=20", signal),
      ]);
      if (signal.aborted) return;
      setData((previous) => ({
        commitments: commitments.status === "fulfilled" ? commitments.value.items : previous.commitments,
        facts: facts.status === "fulfilled" ? facts.value.hits : previous.facts,
        focus: focus.status === "fulfilled" ? focus.value.items : previous.focus,
        projectFacts: projectFacts.status === "fulfilled" ? projectFacts.value.hits : previous.projectFacts,
        summaries: summaries.status === "rejected" && conversations.status === "rejected" ? previous.summaries
          : [
            ...(summaries.status === "fulfilled" ? summaries.value.items : []),
            ...(conversations.status === "fulfilled" ? conversations.value.items : []),
          ].sort((a, b) => b.time.localeCompare(a.time)),
      }));
      setLoadState([commitments, facts, focus, projectFacts, summaries, conversations].some((r) => r.status === "rejected") ? "failed" : "ready");
    })();
    return () => controller.abort();
  }, [active, refreshSignal, refresh]);

  useEffect(() => {
    if (!active) return;
    const signal = new AbortController();
    const request = ++hiddenRequest.current;
    setHiddenError(false);
    apiGet<{ ids: string[] }>(HIDDEN_PATH, signal.signal)
      .then(({ ids }) => {
        if (request === hiddenRequest.current && !signal.signal.aborted) setHiddenIds(ids);
      })
      .catch(() => { if (!signal.signal.aborted) setHiddenError(true); });
    return () => signal.abort();
  }, [active, refresh]);

  const setItemHidden = async (item: OverviewItem, hidden: boolean) => {
    if (visibilityPending.current) return;
    visibilityPending.current = true;
    setSaving(true);
    const request = ++hiddenRequest.current;
    try {
      const result = await apiPost<{ ids: string[] }>(HIDDEN_PATH, { id: item.id, hidden });
      if (request === hiddenRequest.current) setHiddenIds(result.ids);
    } catch (err) {
      showError(err);
    } finally {
      visibilityPending.current = false;
      setSaving(false);
    }
  };

  const todoItems: OverviewItem[] = [
    ...(data.commitments ?? []).filter((item) => item.category === "my_todos" || item.category === "their_commitments").map((item) => ({
      id: `todo:${item.memory_id}:${item.category}:${item.item_key}`,
      title: item.text,
      time: item.time,
      source: item.source,
      excerpt: item.review?.status === "completed" ? t("模型建议核对完成状态") : undefined,
      open: () => void onOpenMemory(item.memory_id),
    })),
    ...(data.facts ?? []).map((item) => ({
      id: `fact:${item.id}`,
      title: item.statement,
      time: item.event_at,
      open: () => navigateTo(factHash(item.id)),
    })),
  ].sort((a, b) => b.time.localeCompare(a.time));
  const projectItems: OverviewItem[] = [
    ...(data.focus ?? []).map((item) => ({
      id: `focus:${item.project_id}:${item.report_id}`,
      title: item.project,
      excerpt: item.summary,
      time: item.occurred_at,
      source: item.source,
      open: () => navigateTo(`${PROJECTS_HASH}?id=${item.project_id}`),
    })),
    ...(data.projectFacts ?? []).flatMap((item) => {
      const project = item.entities.find((entity) => entity.kind === "project");
      if (!project) return [];
      return [{
        id: `fact:${item.id}`,
        title: project.name,
        excerpt: item.statement,
        time: item.event_at,
        open: () => navigateTo(factHash(item.id)),
      }];
    }),
  ].sort((a, b) => b.time.localeCompare(a.time));
  const summaryItems = (data.summaries ?? []).map((item): OverviewItem => ({
    id: `memory:${item.id}`,
    ...memoryPreview(item),
    time: item.time,
    open: () => onInspect(item, "transcript"),
  }));
  const allItems = [...todoItems, ...projectItems, ...summaryItems];
  const hidden = new Set(hiddenIds ?? []);
  const hiddenItems = allItems.filter((item) => hidden.has(item.id));

  const renderItem = (item: OverviewItem, restore = false) => (
    <li className="group flex items-start gap-2 border-b border-[var(--border-hairline)] py-3 last:border-b-0 last:pb-0" key={item.id}>
      <button type="button" onClick={item.open}
        className="min-w-0 flex-1 cursor-pointer rounded text-left focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent)]">
        <span className="block whitespace-pre-wrap break-words text-sm font-medium leading-relaxed">{item.title}</span>
        {item.excerpt && <span className="mt-1 block whitespace-pre-wrap break-words text-sm leading-relaxed text-[var(--text-muted)]">{item.excerpt}</span>}
        <span className="mt-1 block text-xs text-[var(--text-muted)]">
          {fmtTime(item.time, lang)}{item.source ? ` · ${item.source}` : ""}
        </span>
      </button>
      <button
        type="button"
        disabled={saving || hiddenIds === null}
        title={t(restore ? "恢复到概要" : "从概要隐藏")}
        aria-label={t(restore ? "恢复到概要" : "从概要隐藏")}
        onClick={() => void setItemHidden(item, !restore)}
        className={`lk-btn lk-btn-ghost shrink-0 p-1.5 text-[var(--text-muted)] ${restore ? "" : "[@media(hover:hover)]:opacity-0 [@media(hover:hover)]:group-hover:opacity-100 focus-visible:opacity-100"}`}
      >
        {restore ? <Eye className="h-4 w-4" aria-hidden="true" /> : <EyeOff className="h-4 w-4" aria-hidden="true" />}
      </button>
    </li>
  );

  const section = (title: string, icon: ReactNode, href: string, items: OverviewItem[], empty: string, span = "") => {
    const visible = hiddenIds === null ? [] : items.filter((item) => !hidden.has(item.id)).slice(0, 4);
    return (
      <Card className={`min-w-0 ${span}`}
        title={<span className="flex items-center gap-2">{icon}{t(title)}</span>}
        actions={<Button size="sm" variant="ghost" onClick={() => navigateTo(href)}>
          {t("查看全部")}<ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
        </Button>}>
        {visible.length > 0 ? <ul className="m-0 list-none p-0">{visible.map((item) => renderItem(item))}</ul>
          : <p className="m-0 py-3 text-sm text-[var(--text-muted)]">
            {loadState === "loading" || (hiddenIds === null && !hiddenError) ? t("读取中…")
              : hiddenIds === null ? t("无法读取概要显示设置") : t(empty)}
          </p>}
      </Card>
    );
  };

  return (
    <div className="space-y-5">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-hairline)] pb-4">
        <h1 className="font-editorial m-0 text-2xl font-semibold">{t("概要")}</h1>
        <div className="flex flex-wrap items-center gap-2">
          {hiddenItems.length > 0 && <Button size="sm" variant="ghost" onClick={() => setShowHidden(!showHidden)} aria-expanded={showHidden}>
            <EyeOff className="h-4 w-4" aria-hidden="true" />{t("已隐藏 {0} 条", hiddenItems.length)}
          </Button>}
          {onOpenQuickNote && <Button size="sm" onClick={onOpenQuickNote}><PenLine className="h-4 w-4" aria-hidden="true" />{t("记一条")}</Button>}
        </div>
      </header>
      {(loadState === "failed" || hiddenError) && <Banner tone="warn"
        actions={<Button size="sm" onClick={() => setRefresh((n) => n + 1)}>{t("重试")}</Button>}>{t("部分概要内容加载失败")}</Banner>}
      <div className="grid gap-4 lg:grid-cols-2">
        {section("最近待办", <ListTodo className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />,
          "#/journal/todos", todoItems, "暂无待办")}
        {section("最新项目进展", <FolderGit2 className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />,
          PROJECTS_HASH, projectItems, "暂无整理后的项目进展")}
        {section("最近活动总结", <Sparkles className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />,
          "#/journal/conversations", summaryItems, "暂无整理后的活动总结", "lg:col-span-2")}
      </div>
      {(live.status?.counts.segments ?? 0) > 0 && <Button size="sm" variant="ghost" onClick={() => navigateTo(TRANSCRIPT_HASH)}>
        <FileAudio className="h-4 w-4" aria-hidden="true" />{t("查看录音转写")}<ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
      </Button>}
      {showHidden && hiddenItems.length > 0 && <Card title={t("概要中已隐藏的记录")}>
        <ul className="m-0 list-none p-0">{hiddenItems.map((item) => renderItem(item, true))}</ul>
      </Card>}
    </div>
  );
}

import { useEffect, useState, type ReactNode } from "react";
import { ArrowRight, ClipboardCheck, FileAudio, FolderGit2, ListTodo, PenLine, Sparkles } from "lucide-react";
import { Banner } from "../components/Banner";
import { Badge, type BadgeTone } from "../components/Badge";
import { Button } from "../components/Button";
import { useViewActive } from "../components/KeepAlive";
import { useI18n } from "../i18n";
import { apiGet } from "../lib/api";
import { fmtTime } from "../lib/format";
import type { CommitmentItem, MemoryItem } from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { navigateTo } from "../router";
import { HideMemoryButton, useMemoryVisibility } from "./MemoryVisibility";
import {
  commitmentEntryId, factDisplayText, factHash, FOCUS_PATH, journalEntryId, memoryPreview, memoryTone, PROJECTS_HASH, projectUpdateEntryId, recordingHeading, TODO_FACTS_PATH, TRANSCRIPT_HASH,
  type FocusItem, type InspectMemory, type JournalFact, type OpenMemory,
} from "./journalContent";

interface OverviewItem {
  id: string;
  title: string;
  kind: string;
  legacyId?: string;
  recordingDevice?: string;
  excerpt?: string;
  time: string;
  source?: string;
  due?: string;
  note?: { label: string; tone: BadgeTone };
  open: () => void;
}

interface OverviewData {
  commitments: CommitmentItem[];
  facts: (JournalFact & { due_at?: string })[];
  focus: FocusItem[];
  projectFacts: (JournalFact & { type: string; entities: { id: number; name: string; kind: string }[] })[];
  summaries: MemoryItem[];
}

type OverviewResults = Partial<OverviewData>;

const compactTime = (value: string, lang: "zh" | "en") => {
  const time = new Date(value);
  if (Number.isNaN(time.getTime())) return value;
  return time.toLocaleString(lang === "en" ? "en-US" : "zh-CN", {
    month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  });
};

export function JournalOverview({ live, refreshSignal, onOpenQuickNote, onInspect, onOpenMemory }: {
  live: LiveStatusState;
  refreshSignal: number;
  onOpenQuickNote?: () => void;
  onInspect: InspectMemory;
  onOpenMemory: OpenMemory;
}) {
  const { t, lang } = useI18n();
  const { isHidden } = useMemoryVisibility();
  const active = useViewActive();
  const [data, setData] = useState<OverviewResults>({});
  const [loadState, setLoadState] = useState<"loading" | "ready" | "failed">("loading");
  const [refresh, setRefresh] = useState(0);
  const [failedMaterials, setFailedMaterials] = useState(0);
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    const check = async () => {
      try {
        const stats = await apiGet<{ failed: number }>("/api/admin/context/materials/status?counts=1", controller.signal);
        if (!controller.signal.aborted) setFailedMaterials(stats.failed);
      } catch { /* The next refresh can recover. */ }
    };
    void check();
    const timer = window.setInterval(check, 60_000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [active, refreshSignal, refresh]);
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    const signal = controller.signal;
    setLoadState("loading");
    void (async () => {
      const [commitments, facts, focus, projectFacts, summaries, conversations] = await Promise.allSettled([
        apiGet<{ items: CommitmentItem[] }>("/api/commitments?status=open&limit=32", signal),
        apiGet<{ hits: OverviewData["facts"] }>(`${TODO_FACTS_PATH}&states=confirmed&limit=24`, signal),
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

  const todoItems: OverviewItem[] = [
    ...(data.commitments ?? []).filter((item) => item.category === "my_todos" || item.category === "their_commitments").map<OverviewItem>((item) => ({
      id: commitmentEntryId(item),
      kind: "todo",
      title: item.text,
      time: item.time,
      source: item.source,
      note: item.review?.status === "completed"
        ? { label: t("核对完成状态"), tone: "warn" as const } : undefined,
      open: () => void onOpenMemory(item.memory_id),
    })),
    ...(data.facts ?? []).map((item) => ({
      id: `fact:${item.id}`,
      kind: "todo",
      title: factDisplayText(item, t("暂无整理后的摘要")),
      time: item.event_at,
      due: item.due_at,
      open: () => navigateTo(factHash(item.id)),
    })),
  ].sort((a, b) => (
    (Date.parse(a.due ?? "") || Infinity) - (Date.parse(b.due ?? "") || Infinity)
    || b.time.localeCompare(a.time)
  ));
  const projectItems: OverviewItem[] = [
    ...(data.focus ?? []).map((item) => ({
      id: projectUpdateEntryId(item.report_id, item.memory_id),
      legacyId: `focus:${item.project_id}:${item.report_id}`,
      kind: "project",
      title: item.project,
      excerpt: item.summary,
      time: item.occurred_at,
      source: item.source,
      open: () => navigateTo(`${PROJECTS_HASH}?${new URLSearchParams({ id: item.journal_project_id ?? String(item.project_id) })}`),
    })),
    ...(data.projectFacts ?? []).flatMap((item) => {
      const project = item.entities.find((entity) => entity.kind === "project");
      if (!project) return [];
      return [{
        id: `fact:${item.id}`,
        kind: "project",
        title: project.name,
        excerpt: factDisplayText(item, t("暂无整理后的摘要")),
        time: item.event_at,
        note: item.type === "blocker" ? { label: t("阻塞"), tone: "warn" as const }
          : item.type === "decision" ? { label: t("决定"), tone: "accent" as const } : undefined,
        open: () => navigateTo(factHash(item.id)),
      }];
    }),
  ].sort((a, b) => b.time.localeCompare(a.time));
  const summaryItems = (data.summaries ?? []).map((item): OverviewItem => {
    const { devices, title } = recordingHeading(item, t);
    return {
      id: journalEntryId(item.id),
      kind: "recording",
      title,
      recordingDevice: devices,
      excerpt: memoryPreview(item).excerpt,
      time: item.time,
      open: () => onInspect(item, "transcript"),
    };
  });
  const visible = (items: OverviewItem[]) => items.filter((item) => !isHidden(item.id) && !(item.legacyId && isHidden(item.legacyId)));
  const newestProjects = new Map<string, OverviewItem>();
  for (const item of visible(projectItems)) {
    const key = item.title.normalize("NFKC").trim().toLowerCase();
    if (!newestProjects.has(key)) newestProjects.set(key, item);
  }
  const now = Date.now();

  const renderItem = (item: OverviewItem, layout: "list" | "activity" = "list") => {
    const activity = layout === "activity";
    const overdue = item.due && Date.parse(item.due) < now;
    const title = item.recordingDevice ? `${t("录音记忆")} · ${item.recordingDevice} · ${item.title}` : item.title;
    return (
      <li className={`flex min-w-0 items-start gap-2 pr-2 ${activity
        ? "rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-elevated)]"
        : "border-b border-[var(--border-hairline)] last:border-b-0"}`} key={item.id}>
        <button type="button" onClick={item.open} title={title}
          className={`block min-w-0 flex-1 cursor-pointer rounded-lg transition-colors hover:bg-[var(--bg-secondary)] text-left focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-[var(--accent)] ${activity ? "p-3" : "px-2 py-2.5"}`}>
          <span className="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-1">
            {item.kind !== "recording" && <Badge tone={memoryTone(item.kind)}>
              {t(item.kind === "todo" ? "待办" : "项目")}
            </Badge>}
            <span className="min-w-0 wrap-anywhere text-sm font-medium leading-snug">
              {item.recordingDevice && <><Badge tone={memoryTone("recording")}>{t("录音记忆")}</Badge> · {item.recordingDevice} · </>}
              {item.title}
            </span>
            {item.note && <Badge tone={item.note.tone} className="shrink-0">{item.note.label}</Badge>}
          </span>
          {item.excerpt && <span className="mt-1 line-clamp-2 wrap-anywhere text-sm leading-snug text-[var(--text-muted)]">{item.excerpt}</span>}
          <span className="mt-1 flex min-w-0 items-center gap-2 text-xs leading-4 text-[var(--text-muted)]">
            {item.due
              ? <time dateTime={item.due} title={fmtTime(item.due, lang)} className={`shrink-0 ${overdue ? "font-medium text-[var(--bad-fg)]" : ""}`}>
                {t(overdue ? "逾期 · {0}" : "截止 · {0}", compactTime(item.due, lang))}
              </time>
              : <time className="shrink-0" dateTime={item.time} title={fmtTime(item.time, lang)}>{compactTime(item.time, lang)}</time>}
            {item.source && <span className="truncate" title={item.source}>{item.source}</span>}
          </span>
        </button>
        <div className="pt-2.5"><HideMemoryButton id={item.id} label={title} /></div>
      </li>
    );
  };

  const section = (title: string, icon: ReactNode, href: string, items: OverviewItem[], empty: string, activity = false) => {
    const preview = items.slice(0, activity ? 3 : 4);
    return (
      <section className={activity ? "min-w-0" : "lk-card min-w-0 px-3 sm:px-4"}>
        <header className={`flex flex-wrap items-center justify-between gap-2 ${activity ? "mb-2" : "border-b border-[var(--border-hairline)] px-2 py-2.5"}`}>
          <h2 className="m-0 flex items-center gap-2 text-sm font-semibold sm:text-base">{icon}{t(title)}</h2>
          <Button size="sm" variant="ghost" aria-label={`${t("查看全部")} · ${t(title)}`} onClick={() => navigateTo(href)}>
            {t("查看全部")}<ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
          </Button>
        </header>
        {preview.length > 0 ? (
          <ul className={`m-0 list-none p-0 ${activity ? "grid gap-2" : ""}`}>
            {preview.map((item) => renderItem(item, activity ? "activity" : "list"))}
          </ul>
        ) : <p className={`m-0 py-3 text-sm text-[var(--text-muted)] ${activity ? "px-0" : "px-2"}`}>
            {loadState === "loading" ? t("读取中…") : t(empty)}
          </p>}
      </section>
    );
  };

  return (
    <div className="space-y-4">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-hairline)] pb-3">
        <h1 className="font-editorial m-0 text-2xl font-semibold">{t("概要")}</h1>
        <div className="flex flex-wrap items-center gap-2">
          {(live.status?.counts.segments ?? 0) > 0 && <Button size="sm" variant="ghost" onClick={() => navigateTo(TRANSCRIPT_HASH)}>
            <FileAudio className="h-4 w-4" aria-hidden="true" />{t("录音转写")}
          </Button>}
          <Button size="sm" variant="ghost" onClick={() => navigateTo("#/journal/review")}>
            <ClipboardCheck className="h-4 w-4" aria-hidden="true" />{t("需要确认")}
          </Button>
          {onOpenQuickNote && <Button size="sm" variant="primary" onClick={onOpenQuickNote}><PenLine className="h-4 w-4" aria-hidden="true" />{t("记一条")}</Button>}
        </div>
      </header>
      {failedMaterials > 0 && <Banner tone="warn" actions={
        <Button size="sm" onClick={() => navigateTo("#/journal/context?tab=facts")}>{t("查看并重试")}</Button>}>
        {t("{0} 条材料整理失败，原始记录已保留。", failedMaterials)}
      </Banner>}
      {loadState === "failed" && <Banner tone="warn"
        actions={<Button size="sm" onClick={() => setRefresh((n) => n + 1)}>{t("重试")}</Button>}>{t("部分概要内容加载失败")}</Banner>}
      <div className="grid items-start gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.15fr)]">
        {section("待处理事项", <ListTodo className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />,
          "#/journal/todos", visible(todoItems), "暂无待办")}
        {section("最新项目进展", <FolderGit2 className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />,
          PROJECTS_HASH, [...newestProjects.values()], "暂无整理后的项目进展")}
      </div>
      {section("最近活动总结", <Sparkles className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />,
        "#/journal/conversations", visible(summaryItems), "暂无整理后的活动总结", true)}
    </div>
  );
}

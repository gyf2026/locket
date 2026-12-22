import { groupTimelineProgress } from "./timelineProgress";
import { useEffect, useState, type ReactNode } from "react";
import { BookOpen, FileAudio } from "lucide-react";
import { AudioPlayer } from "../components/AudioPlayer";
import { Badge, type BadgeTone } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { DeviceSourceBadges } from "../components/DeviceSourceBadges";
import { EmptyState } from "../components/EmptyState";
import { useViewActive } from "../components/KeepAlive";
import { SkeletonList } from "../components/Skeleton";
import { useI18n } from "../i18n";
import { apiGet } from "../lib/api";
import { speakerName } from "../lib/format";
import type { MemoryItem, OrganizeQueueItem } from "../lib/types";
import { navigateTo } from "../router";
import { AgentDialogueCard, AgentSummary } from "./AgentDialogueCard";
import { AudioUploadModal } from "./AudioUploadModal";
import { FactEvidenceInline } from "./FactEvidenceInline";
import { useJournalNav } from "./JournalNavContext";
import { MemoryCard } from "./MemoryCard";
import { TranscriptReading } from "./TranscriptReading";
import { HideMemoryButton, useMemoryVisibility } from "./MemoryVisibility";
import { journalEntryId, memoryTone, PROJECTS_HASH, recordingHeading, type InspectMemory, type JournalPage } from "./journalContent";

type Collection = { id: string; name: string };
type FeedEntry = {
  id: string;
  occurred_at: string;
  kind: string;
  body?: string;
  source?: string;
  agent?: Collection;
  projects?: Collection[];
  memory?: MemoryItem;
  dialogue?: { progress_ids?: string[]; topic: string; title: string; state: string };
  fact_state?: string;
  fact_type?: string;
};

function factTypeBadgeMeta(factType: string | undefined, kind: string | undefined, t: (k: string) => string): { label: string; tone: BadgeTone } {
  switch (factType) {
    case "progress":
      return { label: t("进展"), tone: "ok" };
    case "decision":
      return { label: t("决策"), tone: "accent" };
    case "blocker":
      return { label: t("阻塞"), tone: "bad" };
    case "goal":
      return { label: t("目标"), tone: "cloud" };
    case "next":
      return { label: t("下一步"), tone: "warn" };
    case "todo":
    case "commitment":
    case "appointment":
      return { label: t("待办"), tone: "warn" };
    default:
      if (kind === "person") return { label: t("人物"), tone: memoryTone("person") };
      if (kind === "note") return { label: t("手记"), tone: memoryTone("note") };
      return { label: t("整理结论"), tone: "agent" };
  }
}

function ProjectTags({ projects }: { projects: Collection[] }) {
  const { drillHref } = useJournalNav();
  if (!projects.length) return null;
  return <>
    {projects.map((project) => (
      <a key={project.id}
        href={drillHref(`${PROJECTS_HASH}?${new URLSearchParams({ id: project.id })}`)}
        className="inline-flex focus-visible:outline-2 focus-visible:outline-[var(--accent)]">
        <Badge tone={memoryTone("project")} className="hover:underline">{project.name}</Badge>
      </a>
    ))}
  </>;
}

function CollectionHeading({ agent, projects = [], source, factType, kind }: {
  agent?: Collection; projects?: Collection[]; source?: string; factType?: string; kind?: string;
}) {
  const { t } = useI18n();
  const { drillHref } = useJournalNav();
  const meta = factType || agent ? factTypeBadgeMeta(factType, kind, t) : null;
  return <span className="inline-flex flex-wrap items-center gap-x-1.5 gap-y-1 break-words text-sm">
    <ProjectTags projects={projects} />
    {meta && <Badge tone={meta.tone}>{meta.label}</Badge>}
    {agent ? <a className="text-xs font-medium text-[var(--text-muted)] hover:text-[var(--accent-fg)] hover:underline"
      href={drillHref(`#/journal/agents?${new URLSearchParams({ agent: agent.id })}`)}>
      {agent.name}
    </a> : source && <span className="text-xs text-[var(--text-muted)]">{source}</span>}
  </span>;
}
const LIMIT = 30;
const kinds = [
  ["", "全部类型"], ["project", "项目"], ["dialogue", "对话"], ["scheduled", "定时任务"],
  ["recording", "录音记忆"], ["todo", "待办"], ["person", "人物"], ["note", "手记"],
];

export function TimelineRail<T extends { id: string; occurred_at: string }>({
  entries, render, toneOf, stickyDays = false,
}: { entries: T[]; render: (entry: T) => ReactNode; toneOf?: (entry: T) => string | undefined; stickyDays?: boolean }) {
  const { lang } = useI18n();
  const dayLabel = new Intl.DateTimeFormat(lang === "zh" ? "zh-CN" : "en-US", { dateStyle: "full", timeZone: "UTC" });
  // 连续同一天的记录归成一组：日期标题在组内吸顶，滚动长列表时始终知道自己在哪一天。
  const days: { date: string; items: T[] }[] = [];
  for (const entry of entries) {
    const date = entry.occurred_at.slice(0, 10);
    const last = days[days.length - 1];
    if (last?.date === date) last.items.push(entry);
    else days.push({ date, items: [entry] });
  }
  return <div className="lk-rail" data-sticky={stickyDays || undefined}>
    {days.map((day, index) => {
      const parsed = new Date(`${day.date}T12:00:00Z`);
      const formattedDay = Number.isNaN(parsed.getTime())
        ? day.date
        : dayLabel.format(parsed).replace(/日星期/, "日 星期");
      return <section key={`${day.date}:${index}`} className="lk-rail-day" aria-label={formattedDay}>
        <h2 className="lk-rail-day-title">{formattedDay}</h2>
        <ol className="lk-rail-list">
          {day.items.map((entry) => <li key={entry.id} className="lk-rail-item" data-tone={toneOf?.(entry)}>
            <time dateTime={entry.occurred_at} className="lk-rail-time">
              {entry.occurred_at.slice(11, 16)}
            </time>
            {render(entry)}
          </li>)}
        </ol>
      </section>;
    })}
  </div>;
}

export function JournalTimeline({ view, params, refreshSignal, queueItems, onRefreshQueue, onInspect, onOpenQuickNote }: {
  view: string; params: URLSearchParams; refreshSignal: number;
  queueItems?: OrganizeQueueItem[]; onRefreshQueue?: () => void;
  onInspect: InspectMemory; onOpenQuickNote?: () => void;
}) {
  const { t } = useI18n();
  const { drillTo } = useJournalNav();
  const active = useViewActive();
  const { isHidden } = useMemoryVisibility();
  const recordingMode = view === "conversations" || params.get("section") === "transcript";
  const filterKey = params.toString();
  const date = params.get("date") ?? "";
  const source = params.get("source") ?? "";
  const [draft, setDraft] = useState(params.get("q") ?? "");
  const [page, setPage] = useState<{ items: FeedEntry[]; has_more: boolean; key: string } | null>(null);
  const [offset, setOffset] = useState(0);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [loadMoreFailed, setLoadMoreFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [taskVersion, setTaskVersion] = useState(0);
  const [sources, setSources] = useState<{ name: string; alias?: string }[]>([]);
  const [uploadOpen, setUploadOpen] = useState(false);

  useEffect(() => {
    const refresh = () => setTaskVersion((n) => n + 1);
    window.addEventListener("locket:task-changed", refresh);
    return () => window.removeEventListener("locket:task-changed", refresh);
  }, []);

  useEffect(() => {
    setOffset(0);
    setDraft(params.get("q") ?? "");
    setLoadMoreFailed(false);
  }, [filterKey]);

  useEffect(() => {
    setOffset(0);
  }, [refreshSignal, taskVersion, attempt]);

  function setFilters(values: Record<string, string>) {
    const next = new URLSearchParams(params);
    for (const [key, value] of Object.entries(values)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    const query = next.toString();
    navigateTo(`#/journal/${view}${query ? `?${query}` : ""}`);
  }

  useEffect(() => {
    if (!active) return;
    const abort = new AbortController();
    const target = new URLSearchParams(filterKey);
    target.delete("nav");
    // Request just the selected page. The filters always apply to the whole store.
    target.set("limit", String(LIMIT));
    target.set("offset", String(offset));
    if (recordingMode) target.set("kind", "recording");
    setLoading(true);
    if (offset > 0) setLoadMoreFailed(false);
    else setFailed(false);
    void apiGet<JournalPage<FeedEntry>>(`/api/admin/journal/timeline?${target}`, abort.signal)
      .then((res) => {
        if (abort.signal.aborted) return;
        setPage((previous) => {
          if (!offset || previous?.key !== filterKey) return { ...res, key: filterKey };
          const seen = new Set(previous.items.map((item) => item.id));
          return { ...res, key: filterKey, items: [...previous.items, ...res.items.filter((item) => !seen.has(item.id))] };
        });
      })
      .catch(() => {
        if (abort.signal.aborted) return;
        if (offset > 0) setLoadMoreFailed(true);
        else setFailed(true);
      })
      .finally(() => { if (!abort.signal.aborted) setLoading(false); });
    return () => abort.abort();
  }, [active, attempt, filterKey, recordingMode, refreshSignal, offset, taskVersion]);

  useEffect(() => {
    if (!recordingMode || !active) return;
    const abort = new AbortController();
    void apiGet<{ sources: { name: string; alias?: string; kind: string; segments: number }[] }>("/api/sources", abort.signal)
      .then((res) => {
        if (!abort.signal.aborted) setSources(res.sources.filter((row) =>
          row.segments > 0 || ["device", "file", "mic"].includes(row.kind)));
      })
      .catch(() => undefined);
    return () => abort.abort();
  }, [active, recordingMode, refreshSignal]);

  const searching = Boolean(params.get("q")?.trim());
  const visible = page?.key === filterKey ? page.items.filter((entry) => searching || !isHidden(journalEntryId(entry.id))) : [];
  const { items, groups } = groupTimelineProgress(visible);
  const title = view === "conversations" ? t("声音转写") : recordingMode ? t("录音来源") : t("按时间线");
  const hasFilters = ["q", "date", "source", "kind", "topic", "person", "include_done"].some((key) => params.has(key));
  const includeDone = params.get("include_done") === "1";
  const showFilterChips = !recordingMode || params.has("topic") || params.has("person");

  function manageDay(day: string, device = source) {
    const query = new URLSearchParams({ manage: "1" });
    if (day) query.set("date", day);
    if (recordingMode) query.set("section", "transcript");
    if (device) query.set("source", device);
    drillTo(`#/journal/timeline?${query}`);
  }

  return <div className="space-y-5">
    <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-hairline)] pb-4">
      <div className="min-w-0">
        <h1 className="font-editorial m-0 text-2xl font-semibold">{title}</h1>
        {view === "conversations" && (
          <p className="m-0 mt-1 text-xs text-[var(--text-muted)]">
            {t("录音整理后的摘要与对话时间线（查看原始录音请前往「录音来源」）")}
          </p>
        )}
        {recordingMode && (
          <p className="m-0 mt-1 text-xs text-[var(--text-muted)]">
            {t("按设备、按天查看原始录音与逐句转写（查看整理后摘要请前往「声音转写」）")}
          </p>
        )}
      </div>
      <div className="flex flex-wrap gap-2">
        {!recordingMode && onOpenQuickNote && <Button size="sm" onClick={onOpenQuickNote}>{t("记一条")}</Button>}
        <Button size="sm" onClick={() => setUploadOpen(true)}>{t("上传音频")}</Button>
        {recordingMode
          ? <Button size="sm" onClick={() => manageDay(date)}>{date ? t("标记说话人") : t("按天查看录音")}</Button>
          : date && <Button size="sm" onClick={() => manageDay(date)}>{t("管理当天记录")}</Button>}
      </div>
    </header>
    <form className="lk-filter-bar flex flex-wrap items-end gap-3" onSubmit={(event) => { event.preventDefault(); setFilters({ q: draft.trim() }); }}>
      <label className="min-w-44 flex-1 text-xs text-[var(--text-muted)]">{t("关键词")}
        <input type="search" value={draft} onChange={(event) => setDraft(event.target.value)}
          className="lk-input mt-1 block w-full text-sm"
          placeholder={view === "conversations" ? t("搜索录音摘要") : recordingMode ? t("搜索原始录音转写") : t("搜索时间线")} />
      </label>
      <label className="text-xs text-[var(--text-muted)]">{t("日期")}
        <input type="date" className="lk-input mt-1 block text-sm" value={date}
          onChange={(event) => setFilters({ date: event.target.value })} />
      </label>
      {recordingMode && <label className="text-xs text-[var(--text-muted)]">{t("设备")}
        <select aria-label={t("设备")} className="lk-input mt-1 block max-w-48 text-sm" value={source}
          onChange={(event) => setFilters({ source: event.target.value })}>
          <option value="">{t("全部录音来源")}</option>
          {source && !sources.some((item) => item.name === source) && <option>{source}</option>}
          {sources.map((item) => <option key={item.name} value={item.name}>{item.alias || item.name}</option>)}
        </select>
      </label>}
      <Button type="submit" variant="primary">{t("搜索")}</Button>
      {hasFilters && <Button onClick={() => setFilters({ q: "", date: "", source: "", kind: "", topic: "", person: "", include_done: "" })}>{t("清除筛选")}</Button>}
    </form>
    {showFilterChips && <div className="flex flex-wrap items-center gap-2">
      {["topic", "person"].map((key) => {
        const value = params.get(key);
        return value && <button type="button" className="lk-filter-chip" aria-pressed="true" key={key} onClick={() => setFilters({ [key]: "" })}>
          {key === "topic" ? "#" : "@"}{value} ×
        </button>;
      })}
      {!recordingMode && kinds.map(([key, label]) => {
        const activeKind = params.get("kind") ?? "";
        return <button type="button" key={`kind:${key}`} className="lk-filter-chip"
          data-tone={key ? memoryTone(key) : undefined}
          aria-pressed={activeKind === key}
          onClick={() => setFilters({ kind: key, ...(key === "todo" ? {} : { include_done: "" }) })}>
          {t(label)}
        </button>;
      })}
      {!recordingMode && params.get("kind") === "todo" && (
        <button type="button" className="lk-filter-chip" data-tone="ok" aria-pressed={includeDone}
          onClick={() => setFilters({ include_done: includeDone ? "" : "1" })}>
          {t("含已完成")}
        </button>
      )}
    </div>}
    {failed ? <Banner tone="warn" actions={<Button onClick={() => setAttempt((n) => n + 1)}>{t("重试")}</Button>}>
      {t("时间线加载失败。")}
    </Banner> : loading && !items.length ? <SkeletonList count={3} /> : !items.length ?
      <EmptyState icon={recordingMode ? <FileAudio /> : <BookOpen />} title={t("没有匹配的记录")} /> :
      <TimelineRail entries={items} stickyDays
        toneOf={(entry) => entry.dialogue ? memoryTone(entry.kind === "scheduled" ? "scheduled" : "dialogue")
          : entry.memory?.kind === "segment" ? memoryTone("recording")
          : entry.projects?.length ? memoryTone("project") : memoryTone(entry.kind)}
        render={(entry) => {
        const visibilityId = journalEntryId(entry.id);
        const progress = groups.get(entry.id);
        if (entry.dialogue && entry.agent) return <AgentDialogueCard
          id={visibilityId} agent={entry.agent.id} source={entry.agent.name} topic={entry.dialogue.topic}
          title={entry.dialogue.title} summary={entry.body} state={entry.dialogue.state}
          kind={entry.kind === "scheduled" ? "scheduled" : "dialogue"}
          projects={entry.projects}>
          {progress && <details className="mt-3 border-t border-[var(--border-hairline)] pt-2 text-sm">
            <summary className="cursor-pointer text-[var(--accent-fg)]">{t("关联项目进展（{0}）", progress.length)}</summary>
            {progress.map(fact => <div key={fact.id} className="mt-3 space-y-1">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <CollectionHeading projects={fact.projects ?? []} source={fact.source} factType={fact.fact_type} kind={fact.kind} />
                <HideMemoryButton id={journalEntryId(fact.id)} label={fact.body || fact.source || t("项目")} />
              </div>
              <AgentSummary summary={fact.body} />
              <FactEvidenceInline factId={Number(fact.id.slice(2))} compact />
            </div>)}
          </details>}
        </AgentDialogueCard>;
        const item = entry.memory;
        const projects = entry.projects ?? [];
        const agent = entry.agent ?? (item?.source_kind === "agent" && item.source
          ? { id: item.source, name: item.source }
          : undefined);
        const heading = (agent || projects.length > 0 || entry.fact_type) ?
          <CollectionHeading agent={agent} projects={projects} source={entry.source}
            factType={entry.fact_type} kind={entry.kind} /> : undefined;
        if (item?.kind === "segment") {
          const who = speakerName(item, t);
          const { kind, devices, deviceList, title } = recordingHeading(item, t);
          return <Card title={<span className="inline-flex flex-wrap items-center gap-x-1.5 gap-y-1">
            <Badge tone={memoryTone("recording")}>{kind}</Badge>
            <span>{title}</span>
            <DeviceSourceBadges devices={deviceList} />
          </span>}
            subtitle={who}
            actions={<>
              <Button size="sm" variant="ghost" onClick={() => manageDay(entry.occurred_at.slice(0, 10), source || item.source)}>
                {t("当天录音与声纹")}
              </Button>
              <HideMemoryButton id={visibilityId} label={item.text || `${devices} · ${title}`} />
            </>}>
            <TranscriptReading segment={item} />
            {item.has_audio && <AudioPlayer segmentId={item.id} compact />}
          </Card>;
        }
        if (item) {
          const reorgTask = queueItems?.find(
            (q) => q.target === item.id && (q.status === "queued" || q.status === "running" || q.status === "paused" || q.status === "cancelling"),
          );
          return <MemoryCard item={item} onInspect={onInspect} showHiddenTasks={searching}
            timelineHeading={heading} projectNames={projects.map((project) => project.name)}
            transcriptLabel={recordingMode ? t("整理后文字记录") : undefined}
            reorganizeStatus={reorgTask?.status}
            onSourceClick={recordingMode ? (name) => setFilters({ source: name }) : undefined}
            onTagClick={(key, value) => setFilters({ [key]: value })}
            onReorganized={() => { onRefreshQueue?.(); setAttempt((n) => n + 1); }}
            onDeleted={() => {
              setPage((previous) => previous ? { ...previous, items: previous.items.filter((entry) => entry.memory?.id !== item.id && entry.id !== item.id) } : previous);
              setAttempt((n) => n + 1);
            }} />;
        }
        const isDoneTodo = entry.kind === "todo" && entry.fact_state === "done";
        const fallbackKindLabel = entry.kind === "agent"
          ? t("Agent 事务")
          : t(kinds.find(([key]) => key === entry.kind)?.[1] ?? "记忆");
        return <Card title={heading} subtitle={heading ? undefined : entry.source}
          actions={<>
            {isDoneTodo && <Badge tone="ok">{t("已完成")}</Badge>}
            {(!heading || (!(entry.fact_type || agent) && projects.length === 0)) && (
              <Badge tone={memoryTone(entry.kind)}>{fallbackKindLabel}</Badge>
            )}
            <HideMemoryButton id={visibilityId} label={entry.body || entry.source || t("记忆")} />
          </>}>
          <div className={isDoneTodo ? "line-through text-[var(--text-muted)]" : ""}>
            <AgentSummary summary={entry.body} />
          </div>
          {entry.id.startsWith("f:") && <FactEvidenceInline factId={Number(entry.id.slice(2))} />}
        </Card>;
      }} />}
    {loadMoreFailed && (
      <Banner tone="warn" actions={<Button size="sm" onClick={() => setAttempt((n) => n + 1)}>{t("重试")}</Button>}>
        {t("时间线加载失败。")}
      </Banner>
    )}
    {page?.key === filterKey && page.has_more && <div className="flex justify-center">
      <Button size="sm" disabled={loading || loadMoreFailed} onClick={() => setOffset((n) => n + LIMIT)}>{t("加载更早的记录")}</Button>
    </div>}
    <AudioUploadModal open={uploadOpen} onClose={() => setUploadOpen(false)}
      onUploaded={() => setAttempt((n) => n + 1)} />
  </div>;
}

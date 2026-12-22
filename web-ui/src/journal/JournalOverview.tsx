import { useDesktop } from "../lib/desktop";
import { ForestFriend } from "../components/Squirrel";
import { Grove } from "../components/Scenery";
import "./overview.css";
import { TaskPanel } from "./JournalCatalogs";
import { InsightsCard } from "./InsightsCard";
import { MaterialFailures } from "./MaterialFailures";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { ArrowRight, ClipboardCheck, FileAudio, FolderGit2, PenLine, Sparkles } from "lucide-react";
import { Banner } from "../components/Banner";
import { Badge, type BadgeTone } from "../components/Badge";
import { DeviceSourceBadges } from "../components/DeviceSourceBadges";
import type { DeviceSourceEntry } from "../lib/deviceBadge";
import { Button } from "../components/Button";
import { useViewActive } from "../components/KeepAlive";
import { SetupChecklist } from "../components/SetupChecklist";
import { SkeletonList } from "../components/Skeleton";
import { useI18n } from "../i18n";
import { apiGet, apiGetSilent } from "../lib/api";
import { fmtTime } from "../lib/format";
import type { OverviewMetrics } from "../lib/setupModel";
import type { MemoryItem } from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { navigateTo } from "../router";
import { useJournalNav } from "./JournalNavContext";
import { HideMemoryButton, useMemoryVisibility } from "./MemoryVisibility";
import {
  factDisplayText, FOCUS_PATH, journalEntryId, memoryPreview, memoryTone, PROJECTS_HASH, projectUpdateEntryId, recordingHeading, SCENE_CLASS, TRANSCRIPT_HASH,
  type FocusItem, type InspectMemory, type JournalFact, type OpenMemory,
} from "./journalContent";

interface OverviewItem {
  id: string;
  title: string;
  kind: string;
  projectId?: string;
  legacyId?: string;
  recordingDevice?: string;
  recordingDevices?: DeviceSourceEntry[];
  scene?: string;
  excerpt?: string;
  time: string;
  source?: string;
  note?: { label: string; tone: BadgeTone };
  open: () => void;
}

interface OverviewData {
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

function Welcome() {
  const { lang, t } = useI18n();
  const active = useViewActive();
  const desktop = useDesktop();
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    if (!active || !desktop) return;
    let timer: number | undefined;
    function update() {
      window.clearTimeout(timer);
      if (document.hidden) return;
      setNow(new Date());
      timer = window.setTimeout(update, 60000);
    }
    update();
    document.addEventListener("visibilitychange", update);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", update);
    };
  }, [active, desktop]);
  if (!desktop) return null;
  return <div className="lk-welcome">
    <Grove />
    <ForestFriend />
    <div>
      <time dateTime={now.toISOString()}>{now.toLocaleDateString(lang === "zh" ? "zh-CN" : "en-US",
        { month: "long", day: "numeric", weekday: "long" }).replace(/日星期/, "日 星期")}</time>
      <strong className="font-editorial">{t("从录音、笔记或 Agent 上报开始，把重要的事留在自己的小窝里。")}</strong>
    </div>
  </div>;
}

function OverviewGrid({ children }: { children: ReactNode }) {
  const grid = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const container = grid.current;
    if (!container || typeof ResizeObserver === "undefined") return;
    // Each slot spans its natural height plus a gutter in 4px grid rows.
    const sync = (slot: Element, measured?: number) => {
      const el = slot as HTMLElement;
      const height = measured ?? el.getBoundingClientRect().height;
      if (!Number.isFinite(height) || height <= 0) {
        el.style.removeProperty("--rows");
        return;
      }
      const parsedGap = Number.parseFloat(getComputedStyle(container).columnGap);
      const gutter = Number.isFinite(parsedGap) ? parsedGap : 16;
      el.style.setProperty("--rows", String(Math.ceil((height + gutter) / 4)));
    };
    const observer = new ResizeObserver((entries) => {
      for (const entry of entries) {
        sync(entry.target, entry.borderBoxSize?.[0]?.blockSize ?? entry.contentRect.height);
      }
    });
    for (const slot of container.children) {
      sync(slot);
      observer.observe(slot);
    }
    return () => observer.disconnect();
  }, []);
  return <div className="overview-board"><div className="overview-grid" ref={grid}>{children}</div></div>;
}

export function JournalOverview({
  live,
  refreshSignal,
  pendingReviewCount = 0,
  pendingReviewHasMore = false,
  onOpenQuickNote,
  onInspect,
  onOpenMemory,
}: {
  live: LiveStatusState;
  refreshSignal: number;
  pendingReviewCount?: number;
  pendingReviewHasMore?: boolean;
  onOpenQuickNote?: () => void;
  onInspect: InspectMemory;
  onOpenMemory: OpenMemory;
}) {
  const { t, lang } = useI18n();
  const { drillTo } = useJournalNav();
  const { isHidden } = useMemoryVisibility();
  const active = useViewActive();
  const [data, setData] = useState<OverviewResults>({});
  const [overviewStats, setOverviewStats] = useState<OverviewMetrics | null>(null);
  const [openTodoCount, setOpenTodoCount] = useState<number | null>(null);
  const [loadState, setLoadState] = useState<"loading" | "ready" | "failed">("loading");
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    const signal = controller.signal;
    setLoadState("loading");
    void (async () => {
      const [focus, projectFacts, summaries, conversations, ovRes, todoRes] = await Promise.allSettled([
        apiGet<{ items: FocusItem[] }>(FOCUS_PATH, signal),
        apiGet<{ hits: OverviewData["projectFacts"] }>("/api/admin/context/facts?types=progress,decision,blocker&states=confirmed&limit=36&view=projects", signal),
        apiGet<{ items: MemoryItem[] }>("/api/admin/search?kind=summary&limit=20", signal),
        apiGet<{ items: MemoryItem[] }>("/api/admin/search?kind=conversation&limit=20", signal),
        apiGetSilent<OverviewMetrics>("/api/admin/overview", signal),
        apiGetSilent<{ total: number }>("/api/admin/journal/tasks?category=my_todos&status=open&limit=1", signal),
      ]);
      if (signal.aborted) return;
      setData((previous) => ({
        focus: focus.status === "fulfilled" ? focus.value.items : previous.focus,
        projectFacts: projectFacts.status === "fulfilled" ? projectFacts.value.hits : previous.projectFacts,
        summaries: summaries.status === "rejected" && conversations.status === "rejected" ? previous.summaries
          : [
            ...(summaries.status === "fulfilled" ? summaries.value.items : []),
            ...(conversations.status === "fulfilled" ? conversations.value.items : []),
          ].sort((a, b) => b.time.localeCompare(a.time)),
      }));
      if (ovRes.status === "fulfilled") setOverviewStats(ovRes.value);
      if (todoRes.status === "fulfilled" && typeof todoRes.value?.total === "number") {
        setOpenTodoCount(todoRes.value.total);
      }
      setLoadState([focus, projectFacts, summaries, conversations].some((r) => r.status === "rejected") ? "failed" : "ready");
    })();
    return () => controller.abort();
  }, [active, refreshSignal, refresh]);

  const projectItems: OverviewItem[] = [
    ...(data.focus ?? []).map((item) => ({
      id: projectUpdateEntryId(item.report_id, item.memory_id),
      legacyId: `focus:${item.project_id}:${item.report_id}`,
      kind: "project",
      projectId: item.journal_project_id ?? String(item.project_id),
      title: item.project,
      excerpt: item.summary,
      time: item.occurred_at,
      source: item.source,
      open: () => drillTo(`${PROJECTS_HASH}?${new URLSearchParams({ id: item.journal_project_id ?? String(item.project_id), report: "w:" + item.report_id })}`),
    })),
    ...(data.projectFacts ?? []).flatMap((item) => {
      return item.entities.filter(entity => entity.kind === "project").map(project => ({
        projectId: `entity:${project.id}`,
        id: `fact:${item.id}`,
        kind: "project",
        title: project.name,
        excerpt: factDisplayText(item, t("暂无整理后的摘要")),
        time: item.event_at,
        note: item.type === "blocker" ? { label: t("阻塞"), tone: "warn" as const }
          : item.type === "decision" ? { label: t("决定"), tone: "accent" as const } : undefined,
        open: () => drillTo(`${PROJECTS_HASH}?id=entity:${project.id}&report=fact:${item.id}`),
      }));
    }),
  ].sort((a, b) => b.time.localeCompare(a.time));
  const summaryItems = (data.summaries ?? []).map((item): OverviewItem => {
    const { devices, deviceList, scene, title } = recordingHeading(item, t);
    return {
      id: journalEntryId(item.id),
      kind: "recording",
      title,
      recordingDevice: devices,
      recordingDevices: deviceList,
      scene,
      excerpt: memoryPreview(item).excerpt,
      time: item.time,
      open: () => onInspect(item, "transcript"),
    };
  });
  const visible = (items: OverviewItem[]) => items.filter((item) => !isHidden(item.id) && !(item.legacyId && isHidden(item.legacyId)));
  const newestProjects = new Map<string, OverviewItem>();
  for (const item of visible(projectItems)) {
    const key = item.projectId ?? item.id;
    if (!newestProjects.has(key)) newestProjects.set(key, item);
  }

  const renderItem = (item: OverviewItem) => {
    const title = item.recordingDevice
      ? `${t("录音记忆")} · ${item.title}${item.scene ? ` · ${t(item.scene)}` : ""} · ${item.recordingDevice}`
      : item.title;
    return (
      <li className="flex min-w-0 items-start gap-2" key={item.projectId ? item.projectId + ":" + item.id : item.id}>
        <button type="button" onClick={item.open} title={title}
          className="block min-w-0 flex-1 cursor-pointer rounded-lg text-left focus-visible:outline-2 focus-visible:outline-[var(--accent)]">
          <span className="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-1">
            {item.kind !== "recording" && <Badge tone={memoryTone(item.kind)}>
              {t("项目")}
            </Badge>}
            {item.kind === "recording" && <Badge tone={memoryTone("recording")}>{t("录音记忆")}</Badge>}
            <span className="min-w-0 wrap-anywhere text-sm font-semibold leading-snug">
              {item.title}
            </span>
            {item.scene && SCENE_CLASS[item.scene] && (
              <Badge className={`${SCENE_CLASS[item.scene]} shrink-0`}>{t(item.scene)}</Badge>
            )}
            {item.recordingDevices && item.recordingDevices.length > 0 && (
              <DeviceSourceBadges devices={item.recordingDevices} />
            )}
            {item.note && <Badge tone={item.note.tone} className="shrink-0">{item.note.label}</Badge>}
          </span>
          {item.excerpt && <span className="mt-1 line-clamp-2 wrap-anywhere text-sm leading-relaxed text-[var(--text-muted)]">{item.excerpt}</span>}
          <span className="mt-1 flex min-w-0 items-center gap-2 text-xs leading-4 text-[var(--text-muted)]">
            <time className="shrink-0" dateTime={item.time} title={fmtTime(item.time, lang)}>{compactTime(item.time, lang)}</time>
            {item.source && <span className="truncate" title={item.source}>{item.source}</span>}
          </span>
        </button>
        <div className="shrink-0"><HideMemoryButton id={item.id} label={title} /></div>
      </li>
    );
  };

  const section = (title: string, icon: ReactNode, href: string, items: OverviewItem[], empty: string, activity = false) => {
    const preview = items.slice(0, activity ? 3 : 4);
    return (
      <section className="lk-card">
        <header className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="m-0 flex items-center gap-2 text-sm font-semibold sm:text-base">{icon}{t(title)}</h2>
          <Button size="sm" variant="ghost" aria-label={`${t("查看全部")} · ${t(title)}`} onClick={() => navigateTo(href)}>
            {t("查看全部")}<ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
          </Button>
        </header>
        {preview.length > 0 ? (
          <ul className="m-0 list-none p-0">{preview.map(renderItem)}</ul>
        ) : loadState === "loading" ? (
          <div className="px-4 py-3">
            <SkeletonList count={3} />
          </div>
        ) : (
          <p className="m-0 px-4 py-4 text-sm text-[var(--text-muted)]">{t(empty)}</p>
        )}
      </section>
    );
  };

  return (
    <div className="space-y-4">
      <header className="lk-overview-head flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-hairline)] pb-3">
        <h1 className="font-editorial m-0 text-2xl font-semibold">{t("概要")}</h1>
        <Welcome />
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
      {live.organize?.materials_paused
        ? <Banner tone="warn">{t("材料整理模型暂时不可用，{0} 条材料等待整理。恢复后会自动继续。", live.organize.materials_pending ?? 0)}</Banner>
        : <MaterialFailures refreshSignal={refreshSignal} />}
      {loadState === "failed" && <Banner tone="warn"
        actions={<Button size="sm" onClick={() => setRefresh((n) => n + 1)}>{t("重试")}</Button>}>{t("部分概要内容加载失败")}</Banner>}
      <SetupChecklist live={live} overview={overviewStats} onOpenQuickNote={onOpenQuickNote} />
      <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
        {[
          {
            ink: "overview-projects",
            label: t("近 24h Agent 同步"),
            value: overviewStats?.agents.syncs_24h ?? null,
            emptyText: t("暂无 · 去接入"),
            href: overviewStats?.agents.syncs_24h ? "#/journal/agents" : "#/console/agents",
          },
          {
            ink: "overview-activity",
            label: t("近 24h 录音转写"),
            value: overviewStats?.transcripts.segments_24h ?? null,
            emptyText: t("暂无 · 去配置"),
            href: overviewStats?.transcripts.segments_24h ? TRANSCRIPT_HASH : "#/console/models?tab=asr",
          },
          {
            ink: "overview-tasks",
            label: t("待处理待办"),
            value: openTodoCount,
            emptyText: t("已清空"),
            href: "#/journal/todos",
          },
          {
            ink: "overview-insights",
            label: t("待确认事项"),
            value: pendingReviewCount,
            valueText: pendingReviewCount > 0 && pendingReviewHasMore ? `${pendingReviewCount}+` : undefined,
            emptyText: t("无需处理"),
            href: "#/journal/review",
          },
        ].map((metric) => (
          <button
            key={metric.label}
            type="button"
            onClick={() => navigateTo(metric.href)}
            className={`lk-metric ${metric.ink}`}
          >
            <span className="lk-metric-head">
              <span className="lk-metric-label">{metric.label}</span>
              <ArrowRight className="lk-metric-arrow h-3.5 w-3.5" aria-hidden="true" />
            </span>
            {metric.value === null ? (
              <span className="lk-skeleton mt-1 h-6 w-14" aria-label={t("加载中…")} />
            ) : metric.value > 0 ? (
              <span className="lk-metric-value">
                {metric.valueText ?? metric.value}
              </span>
            ) : (
              <span className="lk-metric-empty">{metric.emptyText}</span>
            )}
          </button>
        ))}
      </div>
      <OverviewGrid>
        <div className="overview-tasks">
          <TaskPanel preview refreshSignal={refreshSignal} onOpenMemory={onOpenMemory} />
        </div>
        <div className="overview-projects">
          {section("最新项目进展", <FolderGit2 aria-hidden="true" />,
            PROJECTS_HASH, [...newestProjects.values()], "暂无整理后的项目进展")}
        </div>
        <div className="overview-insights">
          <InsightsCard refreshSignal={refreshSignal} />
        </div>
        <div className="overview-activity">
          {section("最近活动总结", <Sparkles aria-hidden="true" />,
            "#/journal/conversations", visible(summaryItems), "暂无整理后的活动总结", true)}
        </div>
      </OverviewGrid>
    </div>
  );
}

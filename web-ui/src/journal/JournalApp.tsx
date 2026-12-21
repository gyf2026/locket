import { lazy, Suspense, useCallback, useEffect, useMemo, useState } from "react";
import { AdminSessionGate } from "../console/AdminSessionGate";
import { ChunkErrorBoundary } from "../components/ChunkErrorBoundary";
import { KeepAlive } from "../components/KeepAlive";
import { NavList, type NavListGroup } from "../components/NavList";
import { SkeletonList } from "../components/Skeleton";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet } from "../lib/api";
import { JOURNAL_NAV } from "../lib/nav";
import type { MemoryItem } from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { navigateTo, activeJournalNavKey, type JournalNavKey, type ParsedRoute } from "../router";
import { JournalNavProvider } from "./JournalNavContext";
import { JournalTodos } from "./JournalCatalogs";
import { JournalOverview } from "./JournalOverview";
import type { InspectorTab } from "./MemoryInspectorDrawer";
import { useMemoryVisibility } from "./MemoryVisibility";
import { useOrganize } from "./useOrganize";

const AgentMaterialsView = lazy(() => import("./AgentMaterialsView").then((m) => ({ default: m.AgentMaterialsView })));
const AskView = lazy(() => import("./AskView").then((m) => ({ default: m.AskView })));
const ContextView = lazy(() => import("./ContextView").then((m) => ({ default: m.ContextView })));
const JournalProjects = lazy(() => import("./JournalProjects").then((m) => ({ default: m.JournalProjects })));
const JournalPeople = lazy(() => import("./JournalReview").then((m) => ({ default: m.JournalPeople })));
const JournalReview = lazy(() => import("./JournalReview").then((m) => ({ default: m.JournalReview })));
const JournalSearch = lazy(() => import("./JournalSearch").then((m) => ({ default: m.JournalSearch })));
const JournalTimeline = lazy(() => import("./JournalTimeline").then((m) => ({ default: m.JournalTimeline })));
const MemoryInspectorDrawer = lazy(() =>
  import("./MemoryInspectorDrawer").then((m) => ({ default: m.MemoryInspectorDrawer })),
);
const OrganizeProgress = lazy(() => import("./OrganizeProgress").then((m) => ({ default: m.OrganizeProgress })));
const OrganizeSettingsView = lazy(() =>
  import("./OrganizeSettingsView").then((m) => ({ default: m.OrganizeSettingsView })),
);
const TimelineView = lazy(() => import("./TimelineView").then((m) => ({ default: m.TimelineView })));

export interface ModeAppProps {
  route: ParsedRoute;
  live: LiveStatusState;
  externalRefreshSignal?: number;
  pendingReviewCount?: number;
  pendingReviewHasMore?: boolean;
  onOpenQuickNote?: () => void;
  onAuthenticated?: () => void;
}

const JOURNAL_VIEWS = [...new Set<string>(JOURNAL_NAV.map((item) => item.view))];
const SIDEBAR_NAV = JOURNAL_NAV.filter((item) => item.view !== "ask" && item.view !== "context");

/** 日期、转写来源和声纹深链决定当前时间线的数据集合。 */
function timelineKey(route: ParsedRoute): string {
  const p = route.params;
  return `${p.get("date") ?? ""}|${p.get("section") ?? ""}|${p.get("enroll") ?? ""}|${p.get("source") ?? ""}`;
}

export function JournalApp({
  route,
  live,
  externalRefreshSignal = 0,
  pendingReviewCount = 0,
  pendingReviewHasMore = false,
  onOpenQuickNote,
  onAuthenticated,
}: ModeAppProps) {
  const { t } = useI18n();
  const { toast, showError } = useToast();
  const { entries, failed: visibilityFailed } = useMemoryVisibility();
  const loadingVisibility = !entries && !visibilityFailed;
  const [inspectedItem, setInspectedItem] = useState<MemoryItem | null>(null);
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>("transcript");
  const [updatedMemory, setUpdatedMemory] = useState<MemoryItem | null>(null);
  const [refreshSignal, setRefreshSignal] = useState(0);
  const currentView = JOURNAL_VIEWS.includes(route.view) ? route.view : "overview";
  const [viewRoutes, setViewRoutes] = useState<Record<string, ParsedRoute>>({ [currentView]: route });
  const combinedRefresh = refreshSignal + externalRefreshSignal;
  const activeNav = activeJournalNavKey(route);

  useEffect(() => {
    setViewRoutes((prev) => ({ ...prev, [currentView]: route }));
  }, [route, currentView]);

  const handleInspect = useCallback((item: MemoryItem, tab: InspectorTab) => {
    setInspectedItem(item);
    setInspectorTab(tab);
  }, []);

  const openMemory = useCallback(async (id: string) => {
    try {
      const query = new URLSearchParams({ ids: id });
      const response = await apiGet<{ items: MemoryItem[] }>(`/api/admin/items?${query}`);
      const item = response.items.find((candidate) => candidate.id === id);
      if (item) handleInspect(item, item.kind === "conversation" || item.kind === "summary" || item.kind === "segment" ? "transcript" : "edit");
      else toast(t("该记录已不存在。"), true);
    } catch (err) {
      showError(err);
    }
  }, [handleInspect, showError, t, toast]);

  const handleUpdated = useCallback((updated: MemoryItem) => {
    const fresh = { ...updated };
    setInspectedItem(fresh);
    setUpdatedMemory(fresh);
    setRefreshSignal((n) => n + 1);
  }, []);

  const org = live.organize;
  const onOrganized = useCallback(() => setRefreshSignal((n) => n + 1), []);
  const organize = useOrganize(live, onOrganized);

  const navGroups = useMemo(() => {
    const groups: NavListGroup[] = [];
    for (const item of SIDEBAR_NAV) {
      let group = groups.find((g) => g.key === item.group);
      if (!group) {
        group = { key: item.group, label: item.group ? t(item.group) : undefined, items: [] };
        groups.push(group);
      }
      const itemNavKey = (
        item.view === "timeline" && item.hash.includes("section=transcript") ? "transcript" : item.view
      ) as JournalNavKey;
      group.items.push({
        key: item.hash,
        label: t(item.label),
        title: item.description ? t(item.description) : undefined,
        badge:
          item.view === "review" && pendingReviewCount > 0
            ? pendingReviewHasMore
              ? `${pendingReviewCount}+`
              : pendingReviewCount
            : undefined,
        icon: item.icon,
        active: activeNav === itemNavKey,
        onClick: () => navigateTo(item.hash),
      });
    }
    return groups;
  }, [activeNav, pendingReviewCount, pendingReviewHasMore, t]);

  const renderView = (view: string, r: ParsedRoute) => {
    switch (view) {
      case "timeline":
        if (r.params.get("global") === "1") return <JournalSearch key={r.hash} params={r.params} openMemory={openMemory} />;
        if (["manage", "enroll", "failures"].some((key) => r.params.get(key) === "1")) return <TimelineView
          key={timelineKey(r)}
          openTranscript={r.params.get("section") === "transcript"}
          openEnroll={r.params.get("enroll") === "1"}
          openFailures={r.params.get("failures") === "1"}
          dateParam={r.params.get("date")}
          source={r.params.get("source")}
          live={live}
          updatedMemory={updatedMemory}
          refreshSignal={combinedRefresh}
          organize={organize}
          onInspect={handleInspect}
          onOpenQuickNote={onOpenQuickNote}
        />;
        return <JournalTimeline key={r.hash} view={r.view} params={r.params} refreshSignal={combinedRefresh}
          queueItems={live.organize?.queue?.items} onRefreshQueue={() => void live.refreshNow()}
          onInspect={handleInspect} onOpenQuickNote={onOpenQuickNote} />;
      case "ask":
        return <AskView live={live} onInspect={handleInspect} />;
      case "context":
        return <ContextView params={r.params} refreshSignal={combinedRefresh} />;
      case "agents":
      case "dialogues":
      case "scheduled":
        return <AgentMaterialsView key={r.hash} params={r.params} mode={view}
          refreshSignal={combinedRefresh} onOpenMemory={openMemory} />;
      case "todos":
        return <JournalTodos refreshSignal={combinedRefresh} onOpenMemory={openMemory} />;
      case "projects":
        return <JournalProjects key={r.hash} projectId={r.params.get("id")} refreshSignal={combinedRefresh}
          onOpenMemory={openMemory} onChange={onOrganized} />;
      case "conversations":
        return <JournalTimeline key={r.hash} view={r.view} params={r.params} refreshSignal={combinedRefresh}
          queueItems={live.organize?.queue?.items} onRefreshQueue={() => void live.refreshNow()}
          onInspect={handleInspect} />;
      case "people":
        return <JournalPeople refreshSignal={combinedRefresh} />;
      case "review":
        return <JournalReview key={`${r.params.get("status") ?? ""}|${r.params.get("project") ?? ""}`}
          history={r.params.get("status") === "history"}
          projectFilter={r.params.get("project") ?? ""}
          refreshSignal={combinedRefresh} onChange={onOrganized} />;
      case "organize":
        return <AdminSessionGate onAuthenticated={onAuthenticated}>
          <OrganizeProgress live={live} organize={organize} />
        </AdminSessionGate>;
      case "settings":
        return <OrganizeSettingsView route={r} live={live} onAuthenticated={onAuthenticated} />;
      default:
        return <JournalOverview live={live} refreshSignal={combinedRefresh}
          pendingReviewCount={pendingReviewCount}
          pendingReviewHasMore={pendingReviewHasMore}
          onOpenQuickNote={onOpenQuickNote}
          onInspect={handleInspect} onOpenMemory={openMemory} />;
    }
  };

  const visitedViews = { ...viewRoutes, [currentView]: route };
  return (
    <div className="mx-auto w-full max-w-[1360px] px-4 py-6 sm:px-6">
      <div className="flex flex-col gap-6 md:flex-row md:items-start">
        <aside className="sticky top-[var(--lk-topbar-h)] z-[var(--lk-z-sticky)] flex shrink-0 flex-col gap-3 bg-[var(--surface-glass)] backdrop-blur-md will-change-transform md:top-[calc(var(--lk-topbar-h)+1.25rem)] md:w-52 md:bg-transparent md:backdrop-blur-none">
          <NavList label={t("记忆仓库")} groups={navGroups} />
          {org && ((org.pending ?? 0) > 0 || (org.refresh_pending ?? 0) > 0 || (org.materials_pending ?? 0) > 0) && (
            <button
              type="button"
              onClick={() => navigateTo("#/journal/organize")}
              className="hidden w-full cursor-pointer space-y-1 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/60 px-3 py-2 text-left text-xs text-[var(--text-muted)] transition-colors hover:border-[var(--accent)] hover:text-[var(--text-primary)] md:block"
              aria-live="polite"
            >
              {org.pending > 0 && <div>{t("{0} 句待整理", org.pending)}</div>}
              {(org.materials_pending ?? 0) > 0 && <div>{t("{0} 条材料待整理", org.materials_pending ?? 0)}</div>}
              {org.refresh_pending > 0 && <div>{t("{0} 条记忆待重新整理", org.refresh_pending)}</div>}
              <div className="pt-0.5 font-medium text-[var(--accent-fg)]">{t("查看整理进度")} →</div>
            </button>
          )}
        </aside>
        <main className="min-w-0 flex-1 pb-12">
          {loadingVisibility && <SkeletonList />}
          <div hidden={loadingVisibility}>
            {Object.entries(visitedViews).map(([view, viewRoute]) => (
              <KeepAlive key={view} active={view === currentView}>
                <JournalNavProvider route={viewRoute}>
                  <ChunkErrorBoundary resetKey={viewRoute.hash}>
                    <Suspense fallback={<SkeletonList />}>{renderView(view, viewRoute)}</Suspense>
                  </ChunkErrorBoundary>
                </JournalNavProvider>
              </KeepAlive>
            ))}
          </div>
        </main>
      </div>
      {inspectedItem && (
        <ChunkErrorBoundary resetKey={inspectedItem.id}>
          <Suspense fallback={null}>
            <MemoryInspectorDrawer
              item={inspectedItem}
              tab={inspectorTab}
              onTabChange={setInspectorTab}
              onClose={() => setInspectedItem(null)}
              onUpdated={handleUpdated}
            />
          </Suspense>
        </ChunkErrorBoundary>
      )}
    </div>
  );
}

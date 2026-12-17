import { JournalSearch } from "./JournalSearch";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Loader2, Sparkles } from "lucide-react";
import { KeepAlive } from "../components/KeepAlive";
import { NavList, type NavListGroup } from "../components/NavList";
import { SkeletonList } from "../components/Skeleton";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet } from "../lib/api";
import { JOURNAL_NAV } from "../lib/nav";
import type { MemoryItem } from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { navigateTo, type ParsedRoute } from "../router";
import { AgentMaterialsView } from "./AgentMaterialsView";
import { AskView } from "./AskView";
import { ContextView } from "./ContextView";
import { JournalTodos } from "./JournalCatalogs";
import { JournalProjects } from "./JournalProjects";
import { JournalPeople, JournalReview } from "./JournalReview";
import { JournalOverview } from "./JournalOverview";
import { MemoryInspectorDrawer, type InspectorTab } from "./MemoryInspectorDrawer";
import { OrganizeSettingsView } from "./OrganizeSettingsView";
import { JournalTimeline } from "./JournalTimeline";
import { TimelineView } from "./TimelineView";
import { useMemoryVisibility } from "./MemoryVisibility";
import { useOrganize } from "./useOrganize";

export interface ModeAppProps {
  route: ParsedRoute;
  live: LiveStatusState;
  externalRefreshSignal?: number;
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
  const showTranscript = route.params.get("section") === "transcript";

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
      if (item.view === "settings") {
        group.items.push({
          key: "organize",
          label: organize.busy ? t("正在整理…") : t("立即整理"),
          icon: organize.busy
            ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
            : <Sparkles className="h-4 w-4" aria-hidden="true" />,
          active: false,
          disabled: organize.busy || !org,
          onClick: () => {
            if (!org?.enabled) navigateTo("#/journal/settings");
            else void organize.run();
          },
        });
      }
      group.items.push({
        key: item.hash,
        label: t(item.label),
        icon: item.icon,
        active: currentView === item.view && (item.view !== "timeline" || item.hash.includes("?") === showTranscript),
        onClick: () => navigateTo(item.hash),
      });
    }
    return groups;
  }, [currentView, org, organize.busy, organize.run, showTranscript, t]);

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
          onInspect={handleInspect} onOpenQuickNote={onOpenQuickNote} />;
      case "ask":
        return <AskView live={live} onInspect={handleInspect} />;
      case "context":
        return <ContextView params={r.params} refreshSignal={combinedRefresh} />;
      case "agents":
      case "dialogues":
        return <AgentMaterialsView key={r.hash} params={r.params} dialoguesOnly={view === "dialogues"}
          refreshSignal={combinedRefresh} onOpenMemory={openMemory} />;
      case "todos":
        return <JournalTodos refreshSignal={combinedRefresh} onOpenMemory={openMemory} />;
      case "projects":
        return <JournalProjects key={r.hash} projectId={r.params.get("id")} refreshSignal={combinedRefresh}
          onOpenMemory={openMemory} onChange={onOrganized} />;
      case "conversations":
        return <JournalTimeline key={r.hash} view={r.view} params={r.params} refreshSignal={combinedRefresh}
          onInspect={handleInspect} />;
      case "people":
        return <JournalPeople refreshSignal={combinedRefresh} />;
      case "review":
        return <JournalReview key={r.params.get("status")} history={r.params.get("status") === "history"}
          refreshSignal={combinedRefresh} onChange={onOrganized} />;
      case "settings":
        return <OrganizeSettingsView route={r} live={live} onAuthenticated={onAuthenticated} />;
      default:
        return <JournalOverview live={live} refreshSignal={combinedRefresh} onOpenQuickNote={onOpenQuickNote}
          onInspect={handleInspect} onOpenMemory={openMemory} />;
    }
  };

  const visitedViews = { ...viewRoutes, [currentView]: route };
  return (
    <div className="w-full px-4 py-6 sm:px-6">
      <div className="flex flex-col gap-6 md:flex-row md:items-start">
        <aside className="sticky top-[var(--lk-topbar-h)] z-[var(--lk-z-sticky)] flex shrink-0 flex-col gap-3 bg-[var(--bg-canvas)] md:top-[calc(var(--lk-topbar-h)+1.25rem)] md:w-52 md:bg-transparent">
          <NavList label={t("记忆仓库")} groups={navGroups} />
          {org && ((org.pending ?? 0) > 0 || (org.refresh_pending ?? 0) > 0 || (org.materials_pending ?? 0) > 0) && (
            <div className="hidden space-y-1 px-3 text-xs text-[var(--text-muted)] md:block" aria-live="polite">
              {org.pending > 0 && <div>{t("{0} 句待整理", org.pending)}</div>}
              {(org.materials_pending ?? 0) > 0 && <div>{t("{0} 条材料待整理", org.materials_pending ?? 0)}</div>}
              {org.refresh_pending > 0 && <div>{t("{0} 条记忆待重新整理", org.refresh_pending)}</div>}
            </div>
          )}
        </aside>
        <main className="min-w-0 flex-1 pb-12">
          {loadingVisibility && <SkeletonList />}
          <div hidden={loadingVisibility}>
            {Object.entries(visitedViews).map(([view, viewRoute]) => (
              <KeepAlive key={view} active={view === currentView}>
                {renderView(view, viewRoute)}
              </KeepAlive>
            ))}
          </div>
        </main>
      </div>
      <MemoryInspectorDrawer
        item={inspectedItem}
        tab={inspectorTab}
        onTabChange={setInspectorTab}
        onClose={() => setInspectedItem(null)}
        onUpdated={handleUpdated}
      />
    </div>
  );
}

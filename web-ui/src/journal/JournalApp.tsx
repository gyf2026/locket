import { useCallback, useEffect, useMemo, useState } from "react";
import { Loader2, Sparkles } from "lucide-react";
import { Button } from "../components/Button";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiPost } from "../lib/api";
import { JOURNAL_NAV } from "../lib/nav";
import type { MemoryItem } from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { navigateTo, type JournalView, type ParsedRoute } from "../router";
import { AskView } from "./AskView";
import { CommitmentsView } from "./CommitmentsView";
import { MemoryInspectorDrawer, type InspectorTab } from "./MemoryInspectorDrawer";
import { PeopleView } from "./PeopleView";
import { ProfileView } from "./ProfileView";
import { ProjectsView } from "./ProjectsView";
import { SearchView } from "./SearchView";
import { SourcesView } from "./SourcesView";
import { TimelineView } from "./TimelineView";
import { TopicsView } from "./TopicsView";

export interface ModeAppProps {
  route: ParsedRoute;
  live: LiveStatusState;
  externalRefreshSignal?: number;
  onOpenQuickNote?: () => void;
}

/** 时间线只在日期或深链参数变化时重挂载；其它参数变化不该丢掉滚动位置和筛选。 */
function timelineKey(route: ParsedRoute): string {
  const p = route.params;
  return `${p.get("date") ?? ""}|${p.get("section") ?? ""}|${p.get("enroll") ?? ""}`;
}

export function JournalApp({
  route,
  live,
  externalRefreshSignal = 0,
  onOpenQuickNote,
}: ModeAppProps) {
  const { t } = useI18n();
  const { toast, showError } = useToast();

  const [inspectedItem, setInspectedItem] = useState<MemoryItem | null>(null);
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>("transcript");
  const [updatedMemory, setUpdatedMemory] = useState<MemoryItem | null>(null);
  const [organizing, setOrganizing] = useState(false);
  const [refreshSignal, setRefreshSignal] = useState(0);

  // 视图保活：首次进入才挂载，之后隐藏不卸载。切回时不再重拉数据，滚动位置和填了一半的表单都保留。
  const [visited, setVisited] = useState<string[]>([route.view]);
  // 每个视图记住自己最后一次的路由，隐藏时不跟着别的视图的路由变化。
  const [viewRoutes, setViewRoutes] = useState<Record<string, ParsedRoute>>({});

  useEffect(() => {
    setVisited((prev) => (prev.includes(route.view) ? prev : [...prev, route.view]));
    setViewRoutes((prev) => ({ ...prev, [route.view]: route }));
  }, [route]);

  const routeFor = (view: string): ParsedRoute =>
    view === route.view ? route : (viewRoutes[view] ?? route);

  const navGroups = useMemo(() => {
    const groups: Array<{
      key: string;
      label: string;
      items: Array<{ view: JournalView; label: string; icon: React.ReactNode }>;
    }> = [];
    for (const item of JOURNAL_NAV) {
      let group = groups.find((g) => g.key === item.group);
      if (!group) {
        group = { key: item.group, label: t(item.group), items: [] };
        groups.push(group);
      }
      group.items.push({ view: item.view, label: t(item.label), icon: item.icon });
    }
    return groups;
  }, [t]);

  const handleInspect = useCallback((item: MemoryItem, tab: InspectorTab) => {
    setInspectedItem(item);
    setInspectorTab(tab);
  }, []);

  const handleUpdated = useCallback((updated: MemoryItem) => {
    const fresh = { ...updated };
    setInspectedItem(fresh);
    setUpdatedMemory(fresh);
  }, []);

  const org = live.organize;
  const pendingCount = org?.pending ?? 0;
  const refreshPendingCount = org?.refresh_pending ?? 0;
  const organizeDisabled =
    organizing ||
    !org?.enabled ||
    org.busy ||
    (!pendingCount && !refreshPendingCount);

  const handleRailOrganize = async () => {
    setOrganizing(true);
    try {
      const res = await apiPost<{
        ok: boolean;
        summaries: number | null;
        profile?: boolean;
      }>("/api/admin/organize", {});
      const count = res.summaries ?? 0;
      toast(t("整理完成:新增 {0} 条记忆", count) + (res.profile ? t(",画像已更新") : ""));
      setRefreshSignal((n) => n + 1);
      await live.refreshNow();
    } catch (err) {
      showError(err);
    } finally {
      setOrganizing(false);
    }
  };

  const renderView = (view: string) => {
    const r = routeFor(view);
    switch (view) {
      case "projects":
        return (
          <ProjectsView
            selectedParam={r.params.get("selected")}
            refreshSignal={refreshSignal + externalRefreshSignal}
          />
        );
      case "topics":
        return (
          <TopicsView
            selectedParam={r.params.get("selected")}
            updatedMemory={updatedMemory}
            onInspect={handleInspect}
          />
        );
      case "people":
        return (
          <PeopleView
            selectedParam={r.params.get("selected")}
            updatedMemory={updatedMemory}
            onInspect={handleInspect}
          />
        );
      case "sources":
        return (
          <SourcesView
            selectedParam={r.params.get("selected")}
            updatedMemory={updatedMemory}
            onInspect={handleInspect}
          />
        );
      case "commitments":
        return <CommitmentsView updatedMemory={updatedMemory} onInspect={handleInspect} />;
      case "search":
        return (
          <SearchView
            params={r.params}
            live={live}
            updatedMemory={updatedMemory}
            onInspect={handleInspect}
          />
        );
      case "ask":
        return <AskView live={live} onInspect={handleInspect} />;
      case "profile":
        return <ProfileView updatedMemory={updatedMemory} onInspect={handleInspect} />;
      case "timeline":
      default:
        return (
          <TimelineView
            key={timelineKey(r)}
            openTranscript={r.params.get("section") === "transcript"}
            openEnroll={r.params.get("enroll") === "1"}
            dateParam={r.params.get("date")}
            live={live}
            updatedMemory={updatedMemory}
            refreshSignal={refreshSignal + externalRefreshSignal}
            onInspect={handleInspect}
            onOpenQuickNote={onOpenQuickNote}
          />
        );
    }
  };

  // 未知视图（手输的 hash）排到最后，由 renderView 的默认分支兜底。
  const knownViews: string[] = JOURNAL_NAV.map((item) => item.view);
  const visitedViews = [
    ...knownViews.filter((view) => visited.includes(view)),
    ...visited.filter((view) => !knownViews.includes(view)),
  ];

  return (
    <div className="mx-auto max-w-7xl px-4 py-6 sm:px-6">
      <div className="flex flex-col gap-6 md:flex-row md:items-start">
        {/* Responsive Left Rail */}
        <aside className="flex shrink-0 flex-col gap-4 md:sticky md:top-20 md:w-56">
          <nav
            aria-label={t("记忆仓库")}
            className="flex gap-1.5 overflow-x-auto pb-1 md:flex-col md:gap-3 md:overflow-visible md:pb-0"
          >
            {navGroups.map((group) => (
              <div key={group.key} className="contents md:flex md:flex-col md:gap-1">
                <div className="hidden px-3 pt-1 pb-0.5 text-[11px] font-medium tracking-wider text-[var(--text-muted)] md:block">
                  {group.label}
                </div>
                {group.items.map((item) => {
                  const active = route.view === item.view;
                  return (
                    <button
                      key={item.view}
                      type="button"
                      onClick={() => navigateTo(`#/journal/${item.view}`)}
                      className={`lk-btn justify-start px-3 py-2 text-sm whitespace-nowrap ${
                        active ? "lk-btn-primary" : "lk-btn-ghost"
                      }`}
                    >
                      {item.icon}
                      <span>{item.label}</span>
                    </button>
                  );
                })}
              </div>
            ))}
          </nav>

          {/* Subtle bottom rail organize status card */}
          <div className="hidden rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5 text-xs space-y-2.5 md:block">
            <div className="flex items-center justify-between gap-2 font-medium text-[var(--text-primary)]">
              <span className="inline-flex items-center gap-1.5">
                <Sparkles className="h-3.5 w-3.5 text-[var(--accent)]" aria-hidden="true" />
                <span>{t("记忆整理")}</span>
              </span>
            </div>

            <div className="space-y-0.5 text-[var(--text-muted)]">
              {!org?.enabled ? (
                <div>{t("先配置记忆整理模型")}</div>
              ) : org.busy || organizing ? (
                <div>{t("正在整理…")}</div>
              ) : pendingCount > 0 || refreshPendingCount > 0 ? (
                <>
                  {pendingCount > 0 && <div>{t("{0} 句待整理", pendingCount)}</div>}
                  {refreshPendingCount > 0 && (
                    <div>{t("{0} 条记忆待重新整理", refreshPendingCount)}</div>
                  )}
                </>
              ) : (
                <div>{t("没有待整理的内容")}</div>
              )}
            </div>

            <Button
              size="sm"
              className="w-full"
              disabled={organizeDisabled}
              onClick={handleRailOrganize}
            >
              {(org?.busy || organizing) && (
                <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
              )}
              <span>{org?.busy || organizing ? t("整理中…") : t(org?.error ? "重试整理" : "立即整理")}</span>
            </Button>
          </div>
        </aside>

        {/* Main editorial workspace */}
        <main className="min-w-0 flex-1 pb-12">
          {visitedViews.map((view) => (
            <div key={view} hidden={view !== route.view}>
              {renderView(view)}
            </div>
          ))}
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

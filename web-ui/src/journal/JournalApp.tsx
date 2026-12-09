import { useCallback, useState } from "react";
import {
  BookOpen,
  ClipboardCheck,
  FolderKanban,
  Hash,
  Layers,
  Loader2,
  MessageSquare,
  Search,
  Sparkles,
  UserCircle2,
  Users,
} from "lucide-react";
import { Button } from "../components/Button";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiPost } from "../lib/api";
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

  const navGroups: Array<{
    key: string;
    label: string;
    items: Array<{ view: JournalView; label: string; icon: React.ReactNode }>;
  }> = [
    {
      key: "daily",
      label: t("日常"),
      items: [
        { view: "timeline", label: t("时间线"), icon: <BookOpen className="h-4 w-4" aria-hidden="true" /> },
        {
          view: "commitments",
          label: t("待办与决定"),
          icon: <ClipboardCheck className="h-4 w-4" aria-hidden="true" />,
        },
        { view: "projects", label: t("项目进展"), icon: <FolderKanban className="h-4 w-4" aria-hidden="true" /> },
      ],
    },
    {
      key: "explore",
      label: t("探索"),
      items: [
        { view: "search", label: t("检索"), icon: <Search className="h-4 w-4" aria-hidden="true" /> },
        { view: "ask", label: t("问记忆"), icon: <MessageSquare className="h-4 w-4" aria-hidden="true" /> },
        { view: "topics", label: t("主题"), icon: <Hash className="h-4 w-4" aria-hidden="true" /> },
        { view: "people", label: t("人物"), icon: <Users className="h-4 w-4" aria-hidden="true" /> },
        { view: "sources", label: t("来源"), icon: <Layers className="h-4 w-4" aria-hidden="true" /> },
      ],
    },
    {
      key: "mine",
      label: t("我的"),
      items: [
        {
          view: "profile",
          label: t("长期画像"),
          icon: <UserCircle2 className="h-4 w-4" aria-hidden="true" />,
        },
      ],
    },
  ];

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

  const renderView = () => {
    switch (route.view) {
      case "projects":
        return (
          <ProjectsView
            selectedParam={route.params.get("selected")}
            refreshSignal={refreshSignal + externalRefreshSignal}
          />
        );
      case "topics":
        return (
          <TopicsView
            selectedParam={route.params.get("selected")}
            updatedMemory={updatedMemory}
            onInspect={handleInspect}
          />
        );
      case "people":
        return (
          <PeopleView
            selectedParam={route.params.get("selected")}
            updatedMemory={updatedMemory}
            onInspect={handleInspect}
          />
        );
      case "sources":
        return (
          <SourcesView
            selectedParam={route.params.get("selected")}
            updatedMemory={updatedMemory}
            onInspect={handleInspect}
          />
        );
      case "commitments":
        return <CommitmentsView updatedMemory={updatedMemory} onInspect={handleInspect} />;
      case "search":
        return (
          <SearchView
            params={route.params}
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
            key={route.params.toString()}
            openTranscript={route.params.get("section") === "transcript"}
            openEnroll={route.params.get("enroll") === "1"}
            dateParam={route.params.get("date")}
            live={live}
            updatedMemory={updatedMemory}
            refreshSignal={refreshSignal + externalRefreshSignal}
            onInspect={handleInspect}
            onOpenQuickNote={onOpenQuickNote}
          />
        );
    }
  };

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
              <span>{org?.busy || organizing ? t("正在整理…") : t("立即整理")}</span>
            </Button>
          </div>
        </aside>

        {/* Main editorial workspace */}
        <main className="min-w-0 flex-1 pb-12">{renderView()}</main>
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

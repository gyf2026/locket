import { Calendar, MessageSquare, Search, Sparkles } from "lucide-react";
import { Card } from "../components/Card";
import { EmptyState } from "../components/EmptyState";
import { useI18n } from "../i18n";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { navigateTo, type ParsedRoute } from "../router";

export interface ModeAppProps {
  route: ParsedRoute;
  live: LiveStatusState;
}

export function JournalApp({ route, live }: ModeAppProps) {
  const { t } = useI18n();

  const navItems = [
    { view: "timeline", label: t("时间线"), icon: <Sparkles className="h-4 w-4" aria-hidden="true" /> },
    { view: "ask", label: t("AI 问答"), icon: <MessageSquare className="h-4 w-4" aria-hidden="true" /> },
    { view: "search", label: t("搜索"), icon: <Search className="h-4 w-4" aria-hidden="true" /> },
    { view: "calendar", label: t("日历"), icon: <Calendar className="h-4 w-4" aria-hidden="true" /> },
  ];

  return (
    <div className="mx-auto max-w-5xl px-4 py-6 sm:px-6 space-y-5">
      <nav aria-label={t("记忆手记")} className="flex flex-wrap items-center gap-2">
        {navItems.map((item) => {
          const active = route.view === item.view;
          return (
            <button
              key={item.view}
              type="button"
              onClick={() => navigateTo(`#/journal/${item.view}`)}
              className={`lk-btn px-3 py-1.5 text-sm ${active ? "lk-btn-primary" : ""}`}
            >
              {item.icon}
              <span>{item.label}</span>
            </button>
          );
        })}
      </nav>

      <Card
        title={<span className="font-editorial text-xl">{t("记忆手记")}</span>}
        subtitle={
          live.status
            ? `${t("转写分段")}: ${live.status.counts.segments} · ${t("摘要")}: ${live.status.counts.summaries}`
            : t("加载中…")
        }
      >
        <EmptyState
          icon={<Sparkles className="h-5 w-5" aria-hidden="true" />}
          title={`${t("记忆手记")} · ${route.view}`}
          description={t("还没有写入任何记忆。")}
        />
      </Card>
    </div>
  );
}

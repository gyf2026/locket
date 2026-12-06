import { Bot, Cpu, HardDrive, Mic, Network, Terminal } from "lucide-react";
import { Card } from "../components/Card";
import { EmptyState } from "../components/EmptyState";
import { useI18n } from "../i18n";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { navigateTo, type ParsedRoute } from "../router";

export interface ConsoleAppProps {
  route: ParsedRoute;
  live: LiveStatusState;
}

export function ConsoleApp({ route, live }: ConsoleAppProps) {
  const { t } = useI18n();

  const navItems = [
    { view: "overview", label: t("概览"), icon: <Terminal className="h-4 w-4" aria-hidden="true" /> },
    { view: "models", label: t("模型与检索"), icon: <Cpu className="h-4 w-4" aria-hidden="true" /> },
    { view: "capture", label: t("采集与声纹"), icon: <Mic className="h-4 w-4" aria-hidden="true" /> },
    { view: "agents", label: t("Agent 与令牌"), icon: <Bot className="h-4 w-4" aria-hidden="true" /> },
    { view: "devices", label: t("设备与网络"), icon: <Network className="h-4 w-4" aria-hidden="true" /> },
    { view: "system", label: t("系统与迁移"), icon: <HardDrive className="h-4 w-4" aria-hidden="true" /> },
  ];

  return (
    <div className="mx-auto max-w-7xl px-4 py-6 sm:px-6">
      <div className="flex flex-col gap-6 md:flex-row">
        <nav aria-label={t("控制台")} className="flex shrink-0 gap-1.5 overflow-x-auto md:w-52 md:flex-col">
          {navItems.map((item) => {
            const active = route.view === item.view;
            return (
              <button
                key={item.view}
                type="button"
                onClick={() => navigateTo(`#/console/${item.view}`)}
                className={`lk-btn justify-start px-3 py-2 text-sm whitespace-nowrap ${
                  active ? "lk-btn-primary" : "lk-btn-ghost"
                }`}
              >
                {item.icon}
                <span>{item.label}</span>
              </button>
            );
          })}
        </nav>

        <main className="min-w-0 flex-1 space-y-4">
          <Card
            title={t("控制台")}
            subtitle={
              live.status
                ? `${t("版本")}: ${live.status.serve.version} · ${
                    live.status.serve.running ? t("运行中") : t("未运行")
                  }`
                : t("加载中…")
            }
          >
            <EmptyState
              icon={<Terminal className="h-5 w-5" aria-hidden="true" />}
              title={`${t("控制台")} · ${route.view}`}
              description={t("加载中…")}
            />
          </Card>
        </main>
      </div>
    </div>
  );
}

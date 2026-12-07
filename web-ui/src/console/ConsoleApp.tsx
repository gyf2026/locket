import { Bot, Cpu, HardDrive, Mic, Network, RefreshCw, Terminal } from "lucide-react";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { useI18n } from "../i18n";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { navigateTo, type ConsoleView, type ParsedRoute } from "../router";
import { AgentsView } from "./AgentsView";
import { CaptureView } from "./CaptureView";
import { DevicesView } from "./DevicesView";
import { ModelsView } from "./ModelsView";
import { OverviewView } from "./OverviewView";
import { RestartProgressModal, useRestartServer } from "./RestartHelper";
import { SystemView } from "./SystemView";

export interface ConsoleAppProps {
  route: ParsedRoute;
  live: LiveStatusState;
}

export function ConsoleApp({ route, live }: ConsoleAppProps) {
  const { t, tb } = useI18n();
  const restart = useRestartServer(live);

  const navItems: Array<{ view: ConsoleView; label: string; icon: React.ReactNode }> = [
    { view: "overview", label: t("概览"), icon: <Terminal className="h-4 w-4" aria-hidden="true" /> },
    { view: "capture", label: t("采集与声纹"), icon: <Mic className="h-4 w-4" aria-hidden="true" /> },
    { view: "models", label: t("模型与检索"), icon: <Cpu className="h-4 w-4" aria-hidden="true" /> },
    { view: "agents", label: t("Agent 与令牌"), icon: <Bot className="h-4 w-4" aria-hidden="true" /> },
    { view: "devices", label: t("设备与网络"), icon: <Network className="h-4 w-4" aria-hidden="true" /> },
    { view: "system", label: t("系统与迁移"), icon: <HardDrive className="h-4 w-4" aria-hidden="true" /> },
  ];

  const status = live.status;

  const renderView = () => {
    switch (route.view) {
      case "capture":
        return <CaptureView route={route} live={live} />;
      case "models":
        return <ModelsView route={route} live={live} />;
      case "agents":
        return <AgentsView live={live} />;
      case "devices":
        return <DevicesView route={route} live={live} onRestart={restart.triggerRestart} />;
      case "system":
        return <SystemView route={route} live={live} onRestart={restart.triggerRestart} />;
      case "overview":
      default:
        return <OverviewView live={live} />;
    }
  };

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
                aria-current={active ? "page" : undefined}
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
          {status && !status.storage.persistent && status.storage.warning && (
            <Banner tone="bad">{tb(status.storage.warning)}</Banner>
          )}

          {status && !status.serve.running && (
            <Banner tone="warn">
              {t("服务没有运行。在电脑上运行 locket serve 启动。")}
            </Banner>
          )}

          {status && status.restart_needed && status.restart_needed.length > 0 && (
            <Banner
              tone="warn"
              actions={
                <Button
                  size="sm"
                  variant="primary"
                  disabled={restart.restarting}
                  onClick={() => void restart.triggerRestart("reload")}
                >
                  <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{t("重启服务")}</span>
                </Button>
              }
            >
              {t("以下修改需要重启服务才会生效:")}
              {status.restart_needed.map((item) => tb(item)).join(t("、"))}
            </Banner>
          )}

          {renderView()}
        </main>
      </div>

      <RestartProgressModal
        open={restart.restarting}
        mode={restart.restartMode}
        elapsedSeconds={restart.elapsedSeconds}
      />
    </div>
  );
}

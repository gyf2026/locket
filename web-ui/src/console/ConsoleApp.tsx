import { useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { useI18n } from "../i18n";
import { CONSOLE_NAV } from "../lib/nav";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { navigateTo, type ParsedRoute } from "../router";
import { AgentsView } from "./AgentsView";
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

  const navItems = CONSOLE_NAV.map((item) => ({ ...item, label: t(item.label) }));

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

  const status = live.status;

  const renderView = (view: string) => {
    const r = routeFor(view);
    switch (view) {
      case "models":
        return <ModelsView route={r} live={live} />;
      case "agents":
        return <AgentsView live={live} />;
      case "devices":
        return <DevicesView route={r} live={live} onRestart={restart.triggerRestart} />;
      case "system":
        return <SystemView route={r} live={live} onRestart={restart.triggerRestart} />;
      case "overview":
      default:
        return <OverviewView live={live} />;
    }
  };

  // 未知视图（手输的 hash）排到最后，由 renderView 的默认分支兜底。
  const knownViews: string[] = CONSOLE_NAV.map((item) => item.view);
  const visitedViews = [
    ...knownViews.filter((view) => visited.includes(view)),
    ...visited.filter((view) => !knownViews.includes(view)),
  ];

  return (
    <div className="mx-auto max-w-7xl px-4 py-6 sm:px-6">
      <div className="flex flex-col gap-6 md:flex-row">
        <nav aria-label={t("控制台")} className="flex shrink-0 flex-wrap gap-1.5 md:w-52 md:flex-col md:flex-nowrap">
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

          <div>
            {visitedViews.map((view) => (
              <div key={view} hidden={view !== route.view}>
                {renderView(view)}
              </div>
            ))}
          </div>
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

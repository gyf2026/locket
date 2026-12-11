import { useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { KeepAlive } from "../components/KeepAlive";
import { NavList } from "../components/NavList";
import { useI18n } from "../i18n";
import { CONSOLE_NAV } from "../lib/nav";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { navigateTo, type ParsedRoute } from "../router";
import { AdminSessionGate } from "./AdminSessionGate";
import { AgentsView } from "./AgentsView";
import { DevicesView } from "./DevicesView";
import { ModelsView } from "./ModelsView";
import { OverviewView } from "./OverviewView";
import { RestartProgressModal, useRestartServer } from "./RestartHelper";
import { SystemView } from "./SystemView";

export interface ConsoleAppProps {
  route: ParsedRoute;
  live: LiveStatusState;
  /** 登录成功后回调，用于通知外层恢复实时状态。 */
  onAuthenticated?: () => void;
}

export function ConsoleApp({ route, live, onAuthenticated }: ConsoleAppProps) {
  return (
    <AdminSessionGate onAuthenticated={onAuthenticated}>
      <ConsoleShell route={route} live={live} />
    </AdminSessionGate>
  );
}

function ConsoleShell({ route, live }: { route: ParsedRoute; live: LiveStatusState }) {
  const { t, tb } = useI18n();
  const restart = useRestartServer(live);

  const navItems = CONSOLE_NAV.map((item) => ({ ...item, label: t(item.label) }));

  // 视图保活：首次进入才挂载，之后隐藏不卸载。切回时不再重拉数据，填了一半的表单和组件状态都保留。
  // （滚动位置不按视图保留：router 每次换视图或页签都会滚回顶部。）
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
        return <ModelsView route={r} live={live} active={view === route.view} />;
      case "agents":
        return <AgentsView live={live} />;
      case "devices":
        return <DevicesView route={r} live={live} onRestart={restart.triggerRestart} />;
      case "system":
        return <SystemView route={r} live={live} onRestart={restart.triggerRestart} />;
      case "overview":
      default:
        return <OverviewView />;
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
        {/* 吸顶必须是这个 flex 行容器的直接子元素：窄屏贴在顶栏下方，桌面再往下留一点间距。 */}
        <div className="sticky top-[var(--lk-topbar-h)] z-[var(--lk-z-sticky)] bg-[var(--bg-canvas)] md:top-[calc(var(--lk-topbar-h)+1.25rem)] md:self-start md:bg-transparent">
          <NavList
            label={t("控制台")}
            groups={[
              {
                key: "console",
                items: navItems.map((item) => ({
                  key: item.view,
                  label: item.label,
                  icon: item.icon,
                  active: route.view === item.view,
                  onClick: () => navigateTo(`#/console/${item.view}`),
                })),
              },
            ]}
          />
        </div>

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
              <KeepAlive key={view} active={view === route.view}>
                {renderView(view)}
              </KeepAlive>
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

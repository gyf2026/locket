import { useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { KeepAlive } from "../components/KeepAlive";
import { ModuleBar } from "../components/ModuleBar";
import { NavList } from "../components/NavList";
import { useI18n } from "../i18n";
import { CONSOLE_FEATURE_MODULES, CONSOLE_NAV } from "../lib/nav";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { consoleFeatureModule, consoleNavRoot, navigateTo, type ParsedRoute } from "../router";
import { AdminSessionGate } from "./AdminSessionGate";
import { AgentsView } from "./AgentsView";
import { AllModulesView } from "./AllModulesView";
import { useConsole } from "./ConsoleContext";
import { DevicesView } from "./DevicesView";
import { ModelsView } from "./ModelsView";
import { OverviewView } from "./OverviewView";
import { RestartProgressModal, useRestartServer } from "./RestartHelper";
import { SourcesView } from "./SourcesView";
import { SystemView } from "./SystemView";

export interface ConsoleAppProps {
  route: ParsedRoute;
  live: LiveStatusState;
  /** 登录成功后回调，用于通知外层恢复实时状态。 */
  onAuthenticated?: () => void;
}

const DEVICES_CHILD_TABS = new Set(["capture", "desktop", "phone", "xiaozhi", "esp32", "manage"]);

export function ConsoleApp({ route, live, onAuthenticated }: ConsoleAppProps) {
  return (
    <AdminSessionGate onAuthenticated={onAuthenticated}>
      <ConsoleShell route={route} live={live} />
    </AdminSessionGate>
  );
}

function ConsoleShell({ route, live }: { route: ParsedRoute; live: LiveStatusState }) {
  const { t, tb } = useI18n();
  const { confirmLeaveIfDirty, hasDirty, announcement } = useConsole();
  const restart = useRestartServer(live);

  const navRoot = consoleNavRoot(route);
  const featureModule = consoleFeatureModule(route);
  const inDevicesChild =
    route.view === "devices" && DEVICES_CHILD_TABS.has(route.params.get("tab") ?? "");

  const navItems = CONSOLE_NAV.map((item) => ({ ...item, label: t(item.label) }));
  const moduleItems = CONSOLE_FEATURE_MODULES.map((mod) => ({
    key: mod.key,
    label: t(mod.label),
    hash: mod.hash,
  }));

  // 视图保活：首次进入才挂载，之后隐藏不卸载，保留未提交输入。
  const [visited, setVisited] = useState<string[]>([route.view]);
  const [viewRoutes, setViewRoutes] = useState<Record<string, ParsedRoute>>({});

  useEffect(() => {
    setVisited((prev) => (prev.includes(route.view) ? prev : [...prev, route.view]));
    setViewRoutes((prev) => ({ ...prev, [route.view]: route }));
  }, [route]);

  useEffect(() => {
    if (!hasDirty) return;
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [hasDirty]);

  const routeFor = (view: string): ParsedRoute =>
    view === route.view ? route : (viewRoutes[view] ?? route);

  const status = live.status;

  const navigateWithGuard = (hash: string) => {
    confirmLeaveIfDirty(() => navigateTo(hash));
  };

  const renderView = (view: string) => {
    const r = routeFor(view);
    switch (view) {
      case "models":
        return <ModelsView route={r} live={live} active={view === route.view} />;
      case "agents":
        return <AgentsView live={live} />;
      case "sources":
        return <SourcesView />;
      case "all":
        return <AllModulesView />;
      case "devices":
        return <DevicesView route={r} live={live} onRestart={restart.triggerRestart} />;
      case "system":
        return <SystemView route={r} live={live} onRestart={restart.triggerRestart} />;
      case "overview":
      default:
        return <OverviewView live={live} />;
    }
  };

  const knownViews = ["overview", "models", "agents", "sources", "all", "devices", "system"];
  const visitedViews = [
    ...knownViews.filter((view) => visited.includes(view)),
    ...visited.filter((view) => !knownViews.includes(view)),
  ];

  const pageHeading =
    navRoot === "overview"
      ? t("运行概览")
      : navRoot === "system"
        ? t("系统与数据")
        : inDevicesChild
          ? null
          : t("场景与功能");

  return (
    <div className="mx-auto max-w-7xl px-4 py-6 sm:px-6">
      <div className="flex flex-col gap-6 md:flex-row">
        {/* V7 一级侧栏固定 3 项，桌面端 205px 宽，窄屏吸顶横向排布 */}
        <div className="sticky top-[var(--lk-topbar-h)] z-[var(--lk-z-sticky)] bg-[var(--bg-canvas)] md:top-[calc(var(--lk-topbar-h)+1.25rem)] md:w-[205px] md:shrink-0 md:self-start md:bg-transparent">
          <NavList
            label={t("控制台")}
            groups={[
              {
                key: "console",
                items: navItems.map((item) => ({
                  key: item.view,
                  label: item.label,
                  icon: item.icon,
                  active: navRoot === item.view,
                  onClick: () => navigateWithGuard(item.hash),
                })),
              },
            ]}
          />
        </div>

        <main className="min-w-0 flex-1 space-y-4">
          <div className="sr-only" aria-live="polite" role="status">
            {announcement}
          </div>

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

          {pageHeading && (
            <div className="space-y-3">
              <h1 className="m-0 text-2xl font-semibold tracking-tight">{pageHeading}</h1>
              {navRoot === "features" && (
                <ModuleBar
                  active={featureModule}
                  ariaLabel={t("场景与功能模块")}
                  items={moduleItems.map((m) => ({ key: m.key, label: m.label }))}
                  onSelect={(modKey) => {
                    const target = moduleItems.find((m) => m.key === modKey);
                    if (target) navigateWithGuard(target.hash);
                  }}
                />
              )}
            </div>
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

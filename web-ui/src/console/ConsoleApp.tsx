import { useEffect, useState } from "react";
import { KeyRound, Loader2, LockKeyhole, RefreshCw, ShieldCheck } from "lucide-react";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { NavList } from "../components/NavList";
import { useI18n } from "../i18n";
import { apiGetSilent, apiPost, clearAdminToken, onUnauthorized, setAdminToken } from "../lib/api";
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
  /** 登录成功后回调，用于通知外层恢复实时状态。 */
  onAuthenticated?: () => void;
}

type AuthPhase = "checking" | "login" | "setup" | "ready";

/**
 * 控制台入口(WP10)：先探测是否已设置访问密码 / 已有会话，再决定是否显示登录页。
 * 密码登录走 /session/login；首次使用走 /session/set-password；任何 401 触发登录页。
 */
export function ConsoleApp({ route, live, onAuthenticated }: ConsoleAppProps) {
  const { t } = useI18n();
  const [phase, setPhase] = useState<AuthPhase>("checking");

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const ses = await apiGetSilent<{ password_set?: boolean }>(
          "/api/admin/session",
          AbortSignal.timeout(8000),
        );
        if (cancelled) return;
        setPhase(ses.password_set ? "ready" : "setup");
      } catch (err) {
        if (cancelled) return;
        const status = err && typeof err === "object" && "status" in err ? (err as { status?: number }).status : undefined;
        // 需要登录；后端不可用时不挡住控制台，交给子视图显示具体错误。
        setPhase(status === 401 ? "login" : "ready");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => onUnauthorized(() => setPhase("login")), []);

  if (phase === "checking") {
    return (
      <div className="flex min-h-[40vh] items-center justify-center gap-2 text-sm text-[var(--text-muted)]">
        <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
        <span>{t("正在检查登录状态…")}</span>
      </div>
    );
  }

  if (phase === "login" || phase === "setup") {
    return (
      <ConsoleAuthScreen
        initialMode={phase}
        onDone={() => {
          setPhase("ready");
          onAuthenticated?.();
        }}
      />
    );
  }

  return <ConsoleShell route={route} live={live} />;
}

function ConsoleAuthScreen({
  initialMode,
  onDone,
}: {
  initialMode: "login" | "setup";
  onDone: () => void;
}) {
  const { t, te } = useI18n();
  const [mode, setMode] = useState<"login" | "setup">(initialMode);
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [tokenMode, setTokenMode] = useState(false);
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const submitPassword = async () => {
    setError("");
    if (!password) {
      setError(t("请输入密码"));
      return;
    }
    if (mode === "setup") {
      if (password.length < 6) {
        setError(t("密码至少 6 位"));
        return;
      }
      if (password !== confirm) {
        setError(t("两次输入的密码不一致"));
        return;
      }
    }
    setBusy(true);
    try {
      if (mode === "setup") {
        await apiPost("/api/admin/session/set-password", { password });
      } else {
        await apiPost("/api/admin/session/login", { password });
      }
      onDone();
    } catch (err) {
      const code = err && typeof err === "object" && "code" in err ? (err as { code?: string }).code : "";
      if (code === "invalid_password") {
        setError(t("密码错误，请重新输入"));
      } else if (code === "password_not_set") {
        setMode("setup");
        setError(t("尚未设置控制台密码，请先设置。"));
      } else {
        setError(te(err));
      }
    } finally {
      setBusy(false);
    }
  };

  const submitToken = async () => {
    setError("");
    if (!token.trim()) {
      setError(t("请输入 admin 令牌"));
      return;
    }
    setBusy(true);
    setAdminToken(token.trim());
    try {
      await apiGetSilent("/api/admin/session", AbortSignal.timeout(8000));
      onDone();
    } catch {
      clearAdminToken();
      setError(t("令牌无效或没有 admin 权限"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mx-auto w-full max-w-md px-4 py-10">
      <Card>
        <div className="space-y-4">
          <div className="flex items-center gap-2">
            <span className="flex h-9 w-9 items-center justify-center rounded-full bg-[var(--accent-soft)] text-[var(--accent-fg)]">
              <LockKeyhole className="h-4 w-4" aria-hidden="true" />
            </span>
            <div>
              <h1 className="m-0 text-base font-semibold">
                {mode === "setup" ? t("设置控制台访问密码") : t("登录控制台")}
              </h1>
              <p className="m-0 mt-0.5 text-xs text-[var(--text-muted)]">
                {mode === "setup"
                  ? t("首次使用请设置访问密码，之后每次打开控制台都需要输入。")
                  : t("请输入控制台访问密码继续。")}
              </p>
            </div>
          </div>

          {error && <Banner tone="bad">{error}</Banner>}

          {!tokenMode ? (
            <form
              className="space-y-3"
              onSubmit={(e) => {
                e.preventDefault();
                void submitPassword();
              }}
            >
              <label className="block space-y-1">
                <span className="text-xs font-medium text-[var(--text-muted)]">{t("访问密码")}</span>
                <input
                  type="password"
                  autoComplete={mode === "setup" ? "new-password" : "current-password"}
                  className="lk-input w-full text-sm"
                  value={password}
                  autoFocus
                  onChange={(e) => setPassword(e.target.value)}
                />
              </label>
              {mode === "setup" && (
                <label className="block space-y-1">
                  <span className="text-xs font-medium text-[var(--text-muted)]">{t("确认密码")}</span>
                  <input
                    type="password"
                    autoComplete="new-password"
                    className="lk-input w-full text-sm"
                    value={confirm}
                    onChange={(e) => setConfirm(e.target.value)}
                  />
                </label>
              )}
              <div className="flex flex-wrap items-center gap-2">
                <Button type="submit" variant="primary" disabled={busy}>
                  {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
                  <span>{mode === "setup" ? t("设置密码并进入") : t("登录")}</span>
                </Button>
                <Button type="button" variant="ghost" size="sm" onClick={() => setTokenMode(true)}>
                  <KeyRound className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{t("改用 admin 令牌登录")}</span>
                </Button>
              </div>
            </form>
          ) : (
            <form
              className="space-y-3"
              onSubmit={(e) => {
                e.preventDefault();
                void submitToken();
              }}
            >
              <label className="block space-y-1">
                <span className="text-xs font-medium text-[var(--text-muted)]">{t("admin 令牌")}</span>
                <input
                  type="password"
                  autoComplete="off"
                  className="lk-input w-full text-sm"
                  value={token}
                  autoFocus
                  onChange={(e) => setToken(e.target.value)}
                />
              </label>
              <div className="flex flex-wrap items-center gap-2">
                <Button type="submit" variant="primary" disabled={busy}>
                  {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
                  <span>{t("登录")}</span>
                </Button>
                <Button type="button" variant="ghost" size="sm" onClick={() => setTokenMode(false)}>
                  <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{t("改用访问密码登录")}</span>
                </Button>
              </div>
            </form>
          )}
        </div>
      </Card>
    </div>
  );
}

function ConsoleShell({ route, live }: { route: ParsedRoute; live: LiveStatusState }) {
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
        return <ModelsView route={r} live={live} active={view === route.view} />;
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

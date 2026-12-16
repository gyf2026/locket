import { useEffect, useState, type ReactNode } from "react";
import { KeyRound, Loader2, LockKeyhole, RefreshCw, ShieldAlert, ShieldCheck, WifiOff } from "lucide-react";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { useI18n } from "../i18n";
import {
  ApiError,
  apiGetSilent,
  apiPost,
  clearAdminToken,
  isPermissionDenied,
  isSessionRequired,
  isTokenRequired,
  onUnauthorized,
  setAdminToken,
} from "../lib/api";
import type { ManagementInfo, SessionInfo } from "../lib/types";
import { ConsoleProvider } from "./ConsoleContext";

type AuthPhase = "checking" | "login" | "token" | "denied" | "unreachable" | "ready";

/**
 * 授权后才挂载管理视图，控制台和整理设置共用同一会话与身份边界。
 */
export function AdminSessionGate({ children, onAuthenticated }: {
  children: ReactNode;
  onAuthenticated?: () => void;
}) {
  const { t } = useI18n();
  const [phase, setPhase] = useState<AuthPhase>("checking");
  const [probeAttempt, setProbeAttempt] = useState(0);
  const [deniedMessage, setDeniedMessage] = useState("");
  const [session, setSession] = useState<SessionInfo | null>(null);
  const [management, setManagement] = useState<ManagementInfo | null>(null);

  useEffect(() => {
    let cancelled = false;
    setPhase("checking");
    setDeniedMessage("");
    (async () => {
      try {
        const [sess, mgmt] = await Promise.all([
          apiGetSilent<SessionInfo>("/api/admin/session", AbortSignal.timeout(8000)),
          apiGetSilent<ManagementInfo>("/api/admin/management", AbortSignal.timeout(8000)).catch(() => null),
        ]);
        if (cancelled) return;
        setSession(sess);
        setManagement(mgmt);
        setPhase("ready");
      } catch (err) {
        if (cancelled) return;
        setSession(null);
        setManagement(null);
        if (isTokenRequired(err)) {
          setPhase("token");
        } else if (isSessionRequired(err) || (err instanceof ApiError && err.status === 401)) {
          setPhase("login");
        } else if (isPermissionDenied(err)) {
          const scope = err instanceof ApiError && typeof err.params.scope === "string" ? err.params.scope : "";
          setDeniedMessage(
            scope
              ? t("当前身份缺少所需权限（{0}），或请求来源受限。", scope)
              : err instanceof ApiError
                ? err.message
                : t("当前身份无权访问管理后台。"),
          );
          setPhase("denied");
        } else {
          setPhase("unreachable");
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [probeAttempt, t]);

  useEffect(
    () =>
      onUnauthorized(() => {
        setSession(null);
        setManagement(null);
        setPhase("login");
      }),
    [],
  );

  if (phase === "checking") {
    return (
      <div className="flex min-h-[40vh] items-center justify-center gap-2 text-sm text-[var(--text-muted)]">
        <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
        <span>{t("正在检查登录状态…")}</span>
      </div>
    );
  }

  if (phase === "unreachable") {
    return (
      <div className="mx-auto w-full max-w-md px-4 py-10">
        <Card>
          <div className="space-y-4">
            <div className="flex items-center gap-2">
              <span className="flex h-9 w-9 items-center justify-center rounded-full bg-[var(--bad-bg)] text-[var(--bad-fg)]">
                <WifiOff className="h-4 w-4" aria-hidden="true" />
              </span>
              <div>
                <h1 className="m-0 text-base font-semibold">
                  {t("服务连接失败")}
                </h1>
                <p className="m-0 mt-0.5 text-xs text-[var(--text-muted)]">
                  {t("无法连接到 Locket 服务。请确认服务正在运行、网络正常后重试。")}
                </p>
              </div>
            </div>

            <Button variant="primary" onClick={() => setProbeAttempt((n) => n + 1)}>
              <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{t("重试")}</span>
            </Button>
          </div>
        </Card>
      </div>
    );
  }

  if (phase === "denied") {
    return (
      <div className="mx-auto w-full max-w-md px-4 py-10">
        <Card>
          <div className="space-y-4">
            <div className="flex items-center gap-2">
              <span className="flex h-9 w-9 items-center justify-center rounded-full bg-[var(--bad-bg)] text-[var(--bad-fg)]">
                <ShieldAlert className="h-4 w-4" aria-hidden="true" />
              </span>
              <div>
                <h1 className="m-0 text-base font-semibold">{t("权限不足")}</h1>
                <p className="m-0 mt-0.5 text-xs text-[var(--text-muted)]">
                  {deniedMessage}
                </p>
              </div>
            </div>
            <div className="flex flex-wrap gap-2">
              <Button
                variant="primary"
                onClick={() => {
                  clearAdminToken();
                  setPhase("token");
                }}
              >
                <KeyRound className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{t("更换令牌")}</span>
              </Button>
              <Button onClick={() => setProbeAttempt((n) => n + 1)}>
                <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{t("重试")}</span>
              </Button>
            </div>
          </div>
        </Card>
      </div>
    );
  }

  if (phase === "login" || phase === "token") {
    return (
      <AdminAuthScreen
        initialTokenMode={phase === "token"}
        onDone={() => {
          setProbeAttempt((n) => n + 1);
          onAuthenticated?.();
        }}
      />
    );
  }

  return (
    <ConsoleProvider session={session} management={management}>
      {children}
    </ConsoleProvider>
  );
}

function AdminAuthScreen({
  initialTokenMode,
  onDone,
}: {
  initialTokenMode: boolean;
  onDone: () => void;
}) {
  const { t, te } = useI18n();
  const [password, setPassword] = useState("");
  const [tokenMode, setTokenMode] = useState(initialTokenMode);
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const submitPassword = async () => {
    setError("");
    if (!password) {
      setError(t("请输入密码"));
      return;
    }
    setBusy(true);
    try {
      await apiPost("/api/admin/session/login", { password });
      onDone();
    } catch (err) {
      const code = err && typeof err === "object" && "code" in err ? (err as { code?: string }).code : "";
      if (code === "invalid_password") {
        setError(t("密码错误，请重新输入"));
      } else if (code === "password_not_set") {
        setTokenMode(true);
        setError(te(err));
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
    } catch (err) {
      clearAdminToken();
      if (isPermissionDenied(err)) {
        setError(t("该令牌没有 admin 权限"));
      } else {
        setError(t("令牌无效或没有 admin 权限"));
      }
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
                {t("登录控制台")}
              </h1>
              <p className="m-0 mt-0.5 text-xs text-[var(--text-muted)]">
                {tokenMode ? t("请输入 admin 令牌") : t("请输入控制台访问密码继续。")}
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
                  autoComplete="current-password"
                  className="lk-input w-full text-sm"
                  value={password}
                  autoFocus
                  onChange={(e) => setPassword(e.target.value)}
                />
              </label>
              <div className="flex flex-wrap items-center gap-2">
                <Button type="submit" variant="primary" disabled={busy}>
                  {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
                  <span>{t("登录")}</span>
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

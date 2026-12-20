import { useDesktop } from "./lib/desktop";
import "./styles/desktop.css";
import { Scenery } from "./components/Scenery";
import { lazy, Suspense, useEffect, useState } from "react";
import { ChunkErrorBoundary } from "./components/ChunkErrorBoundary";
import { CommandPalette } from "./components/CommandPalette";
import { ConfirmProvider } from "./components/ConfirmDialog";
import { SkeletonList } from "./components/Skeleton";
import { ToastProvider } from "./components/Toast";
import { TokenPrompt } from "./components/TokenPrompt";
import { TopBar } from "./components/TopBar";
import { I18nProvider, useI18n } from "./i18n";
import { HiddenMemoriesButton, MemoryVisibilityProvider } from "./journal/MemoryVisibility";
import { QuickNoteModal } from "./journal/QuickNoteModal";

const ConsoleApp = lazy(() => import("./console/ConsoleApp").then((m) => ({ default: m.ConsoleApp })));
const JournalApp = lazy(() => import("./journal/JournalApp").then((m) => ({ default: m.JournalApp })));
import { bootstrapTokenFromHash, clearAdminToken, apiPost, onUnauthorized } from "./lib/api";
import { clearAskHistory, clearLegacyAskHistory } from "./lib/askHistory";
import { MotionRoot } from "./lib/motion";
import { useTheme } from "./lib/theme";
import { useLiveStatus } from "./lib/useLiveStatus";
import { useHashRoute } from "./router";

function AppShell() {
  const desktop = useDesktop();
  const { t } = useI18n();
  const route = useHashRoute();
  const { themePreference, resolvedTheme, cycleTheme } = useTheme();
  const [needsToken, setNeedsToken] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [quickNoteOpen, setQuickNoteOpen] = useState(false);
  const [externalRefreshSignal, setExternalRefreshSignal] = useState(0);
  const [tokenRevision, setTokenRevision] = useState(0);

  const live = useLiveStatus(!needsToken, tokenRevision);

  useEffect(() => {
    clearLegacyAskHistory();
    return onUnauthorized(() => {
      clearAskHistory();
      setNeedsToken(true);
    });
  }, []);

  useEffect(() => {
    const onHashChange = () => {
      if (bootstrapTokenFromHash()) {
        clearAskHistory();
        setNeedsToken(false);
        setTokenRevision((n) => n + 1);
      }
    };
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  useEffect(() => {
    document.title =
      route.mode === "console"
        ? `Locket · ${t("控制台")}`
        : `Locket · ${t("记忆仓库")}`;
  }, [route.mode, t]);

  useEffect(() => {
    document.documentElement.dataset.mode = route.mode;
    const themeColor =
      route.mode === "console"
        ? resolvedTheme === "dark"
          ? "#0B0D11"
          : "#F5F5F7"
        : resolvedTheme === "dark"
          ? "#111110"
          : "#FBFBF9";
    document.querySelector('meta[name="theme-color"]')?.setAttribute("content", themeColor);
  }, [route.mode, resolvedTheme]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPaletteOpen((prev) => !prev);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const handleTokenSubmitted = () => {
    setNeedsToken(false);
    setTokenRevision((n) => n + 1);
  };

  const handleSignOut = async () => {
    clearAskHistory();
    clearAdminToken();
    await apiPost("/api/admin/session/logout", {}).catch(() => {});
    setNeedsToken(false);
    setTokenRevision((n) => n + 1);
  };

  return (
    <MemoryVisibilityProvider key={tokenRevision} enabled={route.mode === "journal" && !needsToken}>
      <div data-mode={route.mode} className="lk-app lk-desktop flex flex-col">
        {desktop && <Scenery />}
        <TopBar
          savedCount={desktop ? externalRefreshSignal : undefined}
          mode={route.mode}
          currentView={route.view}
          status={live.status}
          liveConnected={live.connected}
          liveError={!!live.error}
          statusUpdatedAt={live.lastUpdatedAt}
          themePreference={themePreference}
          onCycleTheme={cycleTheme}
          onOpenQuickNote={desktop && route.mode === "journal" && !needsToken ? () => setQuickNoteOpen(true) : undefined}
          onOpenCommandPalette={() => setPaletteOpen(true)}
          onRefreshStatus={live.refreshNow}
          onSignOut={handleSignOut}
          journalActions={route.mode === "journal" && !needsToken ? <HiddenMemoriesButton /> : undefined}
        />

        <div className="flex-1">
          <ChunkErrorBoundary resetKey={route.hash}>
            <Suspense
              fallback={
                <div className="mx-auto w-full max-w-[1360px] px-4 py-6 sm:px-6">
                  <SkeletonList />
                </div>
              }
            >
              {needsToken && route.mode !== "console" && route.view !== "settings" ? (
                <TokenPrompt onSubmitted={handleTokenSubmitted} />
              ) : route.mode === "console" ? (
                <ConsoleApp
                  key={tokenRevision}
                  route={route}
                  live={live}
                  onAuthenticated={() => {
                    setNeedsToken(false);
                    setTokenRevision((n) => n + 1);
                  }}
                />
              ) : (
                <JournalApp
                  key={tokenRevision}
                  route={route}
                  live={live}
                  externalRefreshSignal={externalRefreshSignal}
                  onOpenQuickNote={desktop ? undefined : () => setQuickNoteOpen(true)}
                  onAuthenticated={handleTokenSubmitted}
                />
              )}
            </Suspense>
          </ChunkErrorBoundary>
        </div>

        <CommandPalette
          open={paletteOpen}
          onClose={() => setPaletteOpen(false)}
          onNewNote={() => setQuickNoteOpen(true)}
        />
        <QuickNoteModal
          open={quickNoteOpen}
          onClose={() => setQuickNoteOpen(false)}
          onCreated={() => {
            setExternalRefreshSignal((n) => n + 1);
            void live.refreshNow();
          }}
        />
      </div>
    </MemoryVisibilityProvider>
  );
}

export function App() {
  return (
    <MotionRoot>
      <I18nProvider>
        <ToastProvider>
          <ConfirmProvider>
            <AppShell />
          </ConfirmProvider>
        </ToastProvider>
      </I18nProvider>
    </MotionRoot>
  );
}

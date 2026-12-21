import { Squirrel } from "./Squirrel";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowUpCircle,
  Languages,
  LogOut,
  MessageSquare,
  Mic,
  MicOff,
  Monitor,
  Moon,
  Pause,
  PenLine,
  Play,
  Search,
  Sun,
} from "lucide-react";
import { useI18n } from "../i18n";
import { apiGet, apiPost, getAdminToken } from "../lib/api";
import { fmtTime } from "../lib/format";
import { useOverlayLayer } from "../lib/overlay";
import type { ThemePreference } from "../lib/theme";
import type { InputSourceStatus, StatusResponse } from "../lib/types";
import { navigateTo, type AppMode } from "../router";
import { inputStatusBadge } from "../console/consoleHelpers";
import { Badge, type BadgeTone } from "./Badge";
import { Button } from "./Button";
import { LocketLogo } from "./LocketLogo";
import { SegmentedControl } from "./SegmentedControl";
import { useToast } from "./Toast";

export interface TopBarProps {
  mode: AppMode;
  currentView?: string;
  status: StatusResponse | null;
  liveConnected: boolean;
  liveError: boolean;
  statusUpdatedAt: number | null;
  themePreference: ThemePreference;
  onCycleTheme: () => void;
  onOpenQuickNote?: () => void;
  onOpenCommandPalette: () => void;
  onRefreshStatus: () => Promise<void>;
  onSignOut?: () => void;
  savedCount?: number;
  journalActions?: React.ReactNode;
}

export function TopBar({
  mode,
  currentView,
  status,
  liveConnected,
  liveError,
  statusUpdatedAt,
  themePreference,
  onCycleTheme,
  onOpenQuickNote,
  onOpenCommandPalette,
  onRefreshStatus,
  onSignOut,
  savedCount,
  journalActions,
}: TopBarProps) {
  const { t, lang, toggleLang } = useI18n();
  const { toast, showError } = useToast();
  const [popoverOpen, setPopoverOpen] = useState(false);
  const [inputs, setInputs] = useState<InputSourceStatus[]>([]);
  const [loadingInputs, setLoadingInputs] = useState(false);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [scrolled, setScrolled] = useState(false);
  const popoverRef = useRef<HTMLDivElement | null>(null);
  const headerRef = useRef<HTMLElement | null>(null);
  const isMac = typeof navigator !== "undefined" && /Mac|iPhone|iPad/i.test(navigator.userAgent);

  useEffect(() => {
    const onScroll = () => setScrolled(window.scrollY > 8);
    onScroll();
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);

  // 顶栏会换行：把实测高度写进 --lk-topbar-h，吸顶的侧栏、滚动落点、轻提示都跟着走。
  useEffect(() => {
    const header = headerRef.current;
    if (!header) return;
    const apply = () => {
      document.documentElement.style.setProperty("--lk-topbar-h", `${header.offsetHeight}px`);
    };
    apply();
    const observer = new ResizeObserver(apply);
    observer.observe(header);
    return () => observer.disconnect();
  }, []);

  // 气泡也进浮层栈：上面叠着弹窗或抽屉时，Esc 先关最上面那层。
  useOverlayLayer(popoverOpen, () => setPopoverOpen(false));

  const loadInputs = useCallback(async () => {
    setLoadingInputs(true);
    try {
      const res = await apiGet<{ items: InputSourceStatus[] }>("/api/admin/inputs");
      setInputs(res.items || []);
    } catch {
      // Fall back to status snapshot if inputs endpoint is unreachable
      setInputs([]);
    } finally {
      setLoadingInputs(false);
    }
  }, []);

  useEffect(() => {
    if (!popoverOpen) return;
    void loadInputs();
    const onPointerDown = (e: MouseEvent) => {
      if (popoverRef.current && !popoverRef.current.contains(e.target as Node)) {
        setPopoverOpen(false);
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
    };
  }, [popoverOpen, loadInputs]);

  const statusBadge = useMemo<{ label: string; tone: BadgeTone; recording: boolean }>(() => {
    if (liveError) return { label: t("实时状态连接中断"), tone: "warn", recording: false };
    if (!status) {
      return { label: t("连接中…"), tone: "neutral", recording: false };
    }
    if (!status.serve.running) {
      return { label: t("服务未运行"), tone: "bad", recording: false };
    }
    const mic = status.mic;
    const activeInputs = [
      ...(mic && (mic.state === "listening" || mic.state === "paused")
        ? [{ paused: mic.state === "paused", receiving: mic.state === "listening" }]
        : []),
      ...(status.sources || []).filter((s) => s.name !== "mic" && (s.online || s.paused)).map((source) => ({
        paused: !!source.paused,
        receiving: source.online && !source.muted && source.mode === "listening",
      })),
    ];
    const receiving = activeInputs.some((input) => input.receiving && !input.paused);
    const paused = activeInputs.filter((input) => input.paused).length;
    if (paused && paused === activeInputs.length) {
      return { label: t("服务端已暂停接收"), tone: "warn", recording: false };
    }
    if (paused) return { label: t("部分暂停"), tone: "warn", recording: receiving };
    if (receiving) return { label: t("正在收音"), tone: "ok", recording: true };
    return { label: t("等待收音"), tone: "neutral", recording: false };
  }, [liveError, status, t]);

  const toggleSourcePause = async (paused: boolean, source?: string) => {
    const key = source ?? "__all__";
    setBusyKey(key);
    try {
      await apiPost("/api/admin/listening", source ? { paused, source } : { paused });
      toast(paused ? t("服务端已暂停接收") : t("已恢复接收"));
      await Promise.all([loadInputs(), onRefreshStatus()]);
    } catch (err) {
      showError(err);
    } finally {
      setBusyKey(null);
    }
  };

  const handleEnableMic = async () => {
    setBusyKey("__enable_mic__");
    try {
      await apiPost("/api/admin/mic", { enabled: true });
      toast(t("已打开麦克风"));
      await Promise.all([loadInputs(), onRefreshStatus()]);
    } catch (err) {
      showError(err);
    } finally {
      setBusyKey(null);
    }
  };

  const hasToken = Boolean(getAdminToken());
  const canEnableMicFromPopover =
    Boolean(status?.mic) &&
    !status?.mic.enabled &&
    status?.mic.state !== "local_client" &&
    !status?.storage?.in_container;

  const usableInputs = inputs.filter((i) => i.kind !== "mic" || i.enabled);
  const canPauseAll = usableInputs.some((i) => !i.paused);
  const canResumeAll = usableInputs.some((i) => i.paused);

  const themeLabel =
    themePreference === "system"
      ? t("主题：跟随系统")
      : themePreference === "light"
        ? t("主题：浅色")
        : t("主题：深色");

  const themeIcon =
    themePreference === "system" ? (
      <Monitor className="h-4 w-4" aria-hidden="true" />
    ) : themePreference === "light" ? (
      <Sun className="h-4 w-4" aria-hidden="true" />
    ) : (
      <Moon className="h-4 w-4" aria-hidden="true" />
    );

  return (
    <header
      ref={headerRef}
      className={`sticky top-0 z-[var(--lk-z-header)] will-change-transform border-b bg-[var(--surface-glass)] backdrop-blur-md backdrop-saturate-180 transition-[border-color,box-shadow] ${scrolled ? "border-[var(--border-hairline)] shadow-xs" : "border-transparent"}`}
    >
      <div className="mx-auto flex max-w-[1360px] flex-wrap items-center justify-between gap-3 px-4 py-2.5 sm:px-6">
        <div className="flex items-center gap-3 sm:gap-5">
          <a
            href="#/journal/overview"
            className="flex items-center gap-2 text-base font-semibold tracking-tight text-[var(--text-primary)] no-underline"
          >
            {savedCount === undefined ? <LocketLogo className="h-7 w-7 shrink-0" /> : (
              <span className="lk-brand">
                <Squirrel key={savedCount} pose={savedCount ? "saved" : "rest"} />
              </span>
            )}
            <span>Locket</span>
          </a>

          <SegmentedControl<AppMode>
            value={mode}
            role="group"
            ariaLabel={t("Locket 管理后台")}
            onChange={(nextMode) => {
              navigateTo(nextMode === "console" ? "#/console/overview" : "#/journal/overview");
            }}
            options={[
              { value: "journal", label: t("记忆仓库") },
              { value: "console", label: t("控制台") },
            ]}
          />
        </div>

        <div className="flex min-w-0 flex-wrap items-center gap-2">
          {mode === "journal" && (
            <button
              type="button"
              aria-current={currentView === "ask" ? "page" : undefined}
              className={`lk-btn lk-btn-primary order-last inline-flex min-h-8 items-center gap-1.5 px-2.5 py-1.5 text-xs font-medium sm:order-none ${
                currentView === "ask" ? "ring-2 ring-[var(--accent)]/45 ring-offset-1 ring-offset-[var(--bg-canvas)]" : ""
              }`}
              onClick={() => navigateTo("#/journal/ask")}
            >
              <MessageSquare className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{t("问记忆")}</span>
              {currentView === "ask" && (
                <span className="h-1.5 w-1.5 rounded-full bg-current opacity-85" aria-hidden="true" />
              )}
            </button>
          )}
          {status?.update?.available && status.update.latest_version && (
            <button
              type="button"
              onClick={() => navigateTo("#/console/system?tab=maintenance")}
              className="inline-flex cursor-pointer items-center gap-1 rounded-full border border-[var(--accent)]/40 bg-[var(--accent-soft)] px-2.5 py-1 text-xs font-medium text-[var(--accent-fg)] transition-opacity hover:opacity-85"
              title={t("发现正式新版本 v{0}，点击前往更新", status.update.latest_version)}
            >
              <ArrowUpCircle className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{t("v{0} 可更新", status.update.latest_version)}</span>
            </button>
          )}
          {!status?.update?.available && status?.update?.rules_update?.available && (
            <button
              type="button"
              onClick={() => navigateTo("#/console/system?tab=maintenance")}
              className="inline-flex cursor-pointer items-center gap-1 rounded-full border border-[var(--accent)]/40 bg-[var(--accent-soft)] px-2.5 py-1 text-xs font-medium text-[var(--accent-fg)] transition-opacity hover:opacity-85"
              title={t("发现云端规则更新，点击前往免重启同步")}
            >
              <ArrowUpCircle className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{t("规则可更新")}</span>
            </button>
          )}
          <div className="relative" ref={popoverRef}>
            <button
              type="button"
              onClick={() => setPopoverOpen((prev) => !prev)}
              aria-expanded={popoverOpen}
              aria-haspopup="dialog"
              className="cursor-pointer border-0 bg-transparent p-0"
            >
              <Badge tone={statusBadge.tone} className="py-1 px-2.5 hover:opacity-90">
                {statusBadge.recording ? (
                  <>
                    <span className="h-2 w-2 rounded-full bg-[var(--ok-fg)] motion-safe:animate-pulse" aria-hidden="true" />
                    <Mic className="h-3 w-3" aria-hidden="true" />
                  </>
                ) : (
                  <MicOff className="h-3 w-3" aria-hidden="true" />
                )}
                <span>{statusBadge.label}</span>
              </Badge>
            </button>

            {popoverOpen && (
              <div
                role="dialog"
                aria-label={t("收音控制")}
                className="lk-card lk-anim-rise absolute right-0 z-[var(--lk-z-popover)] mt-2 max-h-[calc(100vh-var(--lk-topbar-h)-1rem)] w-80 max-w-[calc(100vw-2rem)] overflow-y-auto p-3.5 shadow-xl"
              >
                <div className="mb-2.5 flex items-center justify-between">
                  <span className="text-sm font-semibold">{t("收音控制")}</span>
                  <Badge tone={liveConnected ? "ok" : "neutral"}>
                    {liveConnected ? t("实时连接") : t("轮询中")}
                  </Badge>
                </div>

                {(status?.pipeline?.alive === false || status?.privacy?.asr?.mode === "off") && (
                  <div className="mb-2.5 flex items-center justify-between gap-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/60 px-2.5 py-2 text-xs">
                    <Badge tone="warn">
                      {status?.pipeline?.alive === false ? t("转写服务：已停止") : t("语音转写：未开启")}
                    </Badge>
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => {
                        setPopoverOpen(false);
                        navigateTo("#/console/models?tab=asr");
                      }}
                    >
                      {t(status?.pipeline?.alive === false ? "语音转写设置" : "去开启")} →
                    </Button>
                  </div>
                )}
                {statusUpdatedAt !== null && (
                  <p className="mb-2 text-xs text-[var(--text-muted)]">
                    {t("状态更新于 {0}", new Date(statusUpdatedAt).toLocaleTimeString(lang))}
                  </p>
                )}

                {loadingInputs && inputs.length === 0 ? (
                  <p className="my-2 text-xs text-[var(--text-muted)]">{t("加载中…")}</p>
                ) : inputs.length === 0 ? (
                  <p className="my-2 text-xs text-[var(--text-muted)]">
                    {t("当前没有活跃输入源")}
                  </p>
                ) : (
                  <div className="space-y-2">
                    {inputs.map((item) => {
                      const label = item.name === "mic" ? t("服务端麦克风") : item.name;
                      const isMicDisabled = item.kind === "mic" && !item.enabled;
                      const showEnableMic =
                        isMicDisabled &&
                        item.state !== "local_client" &&
                        status?.mic?.state !== "local_client" &&
                        !status?.storage?.in_container;
                      return (
                        <div
                          key={item.name}
                          className="flex items-center justify-between gap-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-2.5 py-2"
                        >
                          <div className="min-w-0 flex-1">
                            <div className="truncate text-xs font-medium">{label}</div>
                            <div className="mt-1">{inputStatusBadge(item, t)}</div>
                            {(item.last_audio_at || item.transcribed_at) && (
                              <div className="mt-1 truncate text-[11px] text-[var(--text-muted)]">
                                {t("最近收音")} · {fmtTime(item.last_audio_at || item.transcribed_at || "", lang)}
                              </div>
                            )}
                          </div>
                          {showEnableMic ? (
                            <Button
                              size="sm"
                              variant="primary"
                              disabled={busyKey !== null}
                              onClick={() => void handleEnableMic()}
                            >
                              <Mic className="h-3 w-3" aria-hidden="true" />
                              <span>{t("开启麦克风")}</span>
                            </Button>
                          ) : (
                            !isMicDisabled && (
                              <Button
                                size="sm"
                                variant={item.paused ? "primary" : "default"}
                                disabled={busyKey !== null}
                                onClick={() => toggleSourcePause(!item.paused, item.name)}
                              >
                                {item.paused ? (
                                  <Play className="h-3 w-3" aria-hidden="true" />
                                ) : (
                                  <Pause className="h-3 w-3" aria-hidden="true" />
                                )}
                                <span>{item.paused ? t("恢复接收") : t("暂停接收")}</span>
                              </Button>
                            )
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}

                {inputs.length === 0 && canEnableMicFromPopover && (
                  <div className="mt-2">
                    <Button
                      size="sm"
                      variant="primary"
                      className="w-full"
                      disabled={busyKey !== null}
                      onClick={() => void handleEnableMic()}
                    >
                      <Mic className="h-3 w-3" aria-hidden="true" />
                      <span>{t("开启麦克风")}</span>
                    </Button>
                  </div>
                )}

                {inputs.some((item) => item.kind === "device") && (
                  <p className="mb-0 mt-3 text-xs leading-relaxed text-[var(--text-muted)]">
                    {t("手机和桌面客户端收到暂停状态后会关闭麦克风。硬件设备请在设备端确认录音是否停止。")}
                  </p>
                )}
                {usableInputs.length > 0 && (
                  <div className="mt-3 flex items-center gap-2 border-t border-[var(--border-hairline)] pt-2.5">
                    <Button
                      size="sm"
                      className="flex-1"
                      disabled={!canPauseAll || busyKey !== null}
                      onClick={() => toggleSourcePause(true)}
                    >
                      {t("全部暂停")}
                    </Button>
                    <Button
                      size="sm"
                      variant="primary"
                      className="flex-1"
                      disabled={!canResumeAll || busyKey !== null}
                      onClick={() => toggleSourcePause(false)}
                    >
                      {t("全部恢复")}
                    </Button>
                  </div>
                )}
              </div>
            )}
          </div>

          {journalActions}
          <div className="flex items-center gap-1">
            {onOpenQuickNote && (
              <Button size="sm" variant="ghost" className="min-h-8" onClick={onOpenQuickNote}>
                <PenLine className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{t("记一条")}</span>
              </Button>
            )}
            <Button
              size="sm"
              variant="ghost"
              className="min-h-8"
              onClick={onOpenCommandPalette}
              title={t("快速跳转或搜索") + (isMac ? " (⌘K)" : " (Ctrl+K)")}
              aria-label={t("快速跳转或搜索")}
            >
              <Search className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{t("查询")}</span>
              <kbd className="hidden rounded border border-[var(--border-hairline)] bg-[var(--bg-secondary)] px-1 py-0.5 font-sans text-[10px] leading-none text-[var(--text-muted)] sm:inline">
                {isMac ? "⌘K" : "Ctrl+K"}
              </kbd>
            </Button>
          </div>

          <Button
            size="sm"
            variant="ghost"
            className="min-h-8 min-w-8"
            onClick={onCycleTheme}
            title={themeLabel}
            aria-label={themeLabel}
          >
            {themeIcon}
          </Button>

          <Button
            size="sm"
            variant="ghost"
            className="min-h-8 min-w-8"
            onClick={toggleLang}
            title={t("切换语言")}
            aria-label={t("切换语言")}
          >
            <Languages className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{lang === "en" ? "中文" : "EN"}</span>
          </Button>

          {hasToken && onSignOut && (
            <Button
              size="sm"
              variant="ghost"
              className="min-h-8 min-w-8"
              onClick={onSignOut}
              title={t("退出登录")}
              aria-label={t("退出登录")}
            >
              <LogOut className="h-3.5 w-3.5" aria-hidden="true" />
              <span className="hidden sm:inline">{t("退出")}</span>
            </Button>
          )}
        </div>
      </div>
    </header>
  );
}

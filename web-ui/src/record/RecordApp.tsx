import { useEffect, useRef, useState } from "react";
import {
  Eye,
  EyeOff,
  Languages,
  Lock,
  Mic,
  Monitor,
  Moon,
  Pause,
  Play,
  Square,
  Sun,
} from "lucide-react";
import { AudioLevelMeter } from "../components/AudioLevelMeter";
import { Badge, type BadgeTone } from "../components/Badge";
import { LocketLogo } from "../components/LocketLogo";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { I18nProvider, useI18n } from "../i18n";
import { fmtDurationClock, fmtTime } from "../lib/format";
import { MotionRoot } from "../lib/motion";
import { useTheme } from "../lib/theme";
import { usePhoneRecorder } from "./usePhoneRecorder";

const RECORD_TOKEN_KEY = "locket-record-token";

interface RecorderStatus {
  text: string;
  tone: BadgeTone;
}

function RecordScreen() {
  const { t, te, lang, toggleLang } = useI18n();
  const { themePreference, resolvedTheme, cycleTheme } = useTheme();

  const [saved, setSaved] = useState(() => {
    try { return localStorage.getItem(RECORD_TOKEN_KEY) || ""; } catch { return ""; }
  });
  const generation = useRef(0);
  const [token, setToken] = useState<string>(() => {
    try {
      return saved || sessionStorage.getItem(RECORD_TOKEN_KEY) || "";
    } catch {
      return "";
    }
  });
  const [showToken, setShowToken] = useState(false);
  const [confirmDeleteClipId, setConfirmDeleteClipId] = useState<string | null>(null);
  const recorder = usePhoneRecorder();
  const { phase, levelRef, lostSeconds, pending, uploading, remoteError, notice, wakeLockActive } = recorder;
  const connecting = phase === "starting";
  const running = phase === "recording" || phase === "paused";
  const paused = phase === "paused";
  const serverPaused = remoteError?.code === "recording_paused" || remoteError?.code === "recording_disabled";
  const offline = remoteError?.code === "recording_unavailable" || remoteError?.code === "recording_storage_full";
  const isSecure = Boolean(window.isSecureContext && navigator.mediaDevices && window.AudioWorkletNode);

  useEffect(() => {
    document.title = "Locket · " + t("浏览器录音");
  }, [t]);

  useEffect(() => {
    document.documentElement.dataset.mode = "journal";
    document.querySelector('meta[name="theme-color"]')?.setAttribute(
      "content",
      resolvedTheme === "dark" ? "#111110" : "#FBFBF9",
    );
  }, [resolvedTheme]);

  const [pairing, setPairing] = useState(false);
  const [pairError, setPairError] = useState(false);
  useEffect(() => {
    const loadPairingLink = async () => {
      const params = new URLSearchParams(window.location.hash.slice(1));
      const secret = params.get("pair");
      let linkToken = params.get("token");
      if (!secret && !linkToken) return;
      const request = ++generation.current;
      window.history.replaceState(null, "", window.location.pathname + window.location.search);
      recorder.stop();
      setPairError(false);
      setPairing(Boolean(secret));
      if (secret) {
        try {
          const res = await fetch("/api/recordings/phone", {
            method: "POST", headers: { "Content-Type": "application/json" },
            cache: "no-store", redirect: "error", credentials: "omit",
            body: JSON.stringify({ secret }), signal: AbortSignal.timeout(15000),
          });
          if (!res.ok) throw new Error();
          linkToken = (await res.json()).recording_token;
          if (!linkToken) throw new Error();
        } catch {
          if (request === generation.current) setPairError(true);
          return;
        } finally {
          if (request === generation.current) setPairing(false);
        }
      }
      if (request !== generation.current || !linkToken) return;
      setToken(linkToken);
      if (secret) {
        // Persist only credentials issued by our upload-only pairing endpoint.
        try {
          localStorage.setItem(RECORD_TOKEN_KEY, linkToken);
          setSaved(linkToken);
          try { sessionStorage.removeItem(RECORD_TOKEN_KEY); } catch { /* private mode */ }
          return;
        } catch { setSaved(""); }
      }
      try { sessionStorage.setItem(RECORD_TOKEN_KEY, linkToken); } catch { /* private mode */ }
    };
    loadPairingLink();
    window.addEventListener("hashchange", loadPairingLink);
    return () => window.removeEventListener("hashchange", loadPairingLink);
  }, []);

  function forget() {
    if (!window.confirm(lang === "en"
      ? "Pending recordings need the original token. Upload or export them first. Forget this browser pairing?"
      : "未上传的录音需要原令牌才能访问，请先补传或导出。确定忘记此浏览器的配对？")) return;
    recorder.stop();
    try {
      localStorage.removeItem(RECORD_TOKEN_KEY);
      sessionStorage.removeItem(RECORD_TOKEN_KEY);
    } catch { return; }
    setSaved("");
    setToken("");
    setPairError(false);
  }

  function begin(capture: boolean) {
    try {
      if (token.trim() !== saved) sessionStorage.setItem(RECORD_TOKEN_KEY, token.trim());
    } catch {
      // Recording still works when session storage is unavailable.
    }
    void recorder.begin(token, capture);
  }

  let status: RecorderStatus = { text: "麦克风已关闭", tone: "neutral" };
  if (connecting) status = { text: "连接中…", tone: "neutral" };
  else if (serverPaused) status = { text: "服务端已暂停接收", tone: "warn" };
  else if (phase === "recording") {
    status = offline ? { text: "正在本机录音并缓存", tone: "warn" } : { text: "正在录音", tone: "ok" };
  } else if (phase === "paused") status = { text: "已暂停", tone: "warn" };
  else if (remoteError && !offline) status = { text: "录音不可用", tone: "bad" };

  const themeIcon =
    themePreference === "system" ? (
      <Monitor className="h-4 w-4" aria-hidden="true" />
    ) : themePreference === "light" ? (
      <Sun className="h-4 w-4" aria-hidden="true" />
    ) : (
      <Moon className="h-4 w-4" aria-hidden="true" />
    );

  const displayedInfo = notice || (remoteError ? te(remoteError) : "");

  return (
    <div data-mode="journal" className="lk-app flex min-h-screen flex-col">
      <header className="sticky top-0 z-[var(--lk-z-header)] border-b border-[var(--border-hairline)] bg-[var(--bg-elevated)]/95 px-4 py-3 backdrop-blur-sm">
        <div className="mx-auto flex max-w-md items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <LocketLogo className="h-7 w-7 shrink-0" />
            <div>
              <div className="text-sm font-semibold leading-tight">Locket</div>
              <div className="text-xs text-[var(--text-muted)]">{t("浏览器录音")}</div>
            </div>
          </div>

          <div className="flex items-center gap-1.5">
            <Button
              size="sm"
              variant="ghost"
              className="min-h-11 min-w-11"
              onClick={cycleTheme}
              aria-label={t("切换主题")}
            >
              {themeIcon}
            </Button>
            <Button
              size="sm"
              variant="ghost"
              className="min-h-11 min-w-11"
              onClick={toggleLang}
              aria-label={t("切换语言")}
            >
              <Languages className="h-4 w-4" aria-hidden="true" />
              <span>{lang === "en" ? "中文" : "EN"}</span>
            </Button>
          </div>
        </div>
      </header>

      <main className="mx-auto flex w-full max-w-md flex-1 flex-col justify-between gap-4 px-4 py-5">
        {pairing && <Banner tone="info">{t("正在配对，请稍候…")}</Banner>}
        {saved && token === saved && !pairing && (
          <Banner tone="info">
            {lang === "en" ? "Paired. Bookmark this page to record again in this browser." : "已配对。收藏本页，下次用同一浏览器打开即可录音。"}
            <Button size="sm" variant="ghost" disabled={running || connecting || uploading} onClick={forget}>
              {lang === "en" ? "Forget this browser" : "忘记此浏览器配对"}
            </Button>
          </Banner>
        )}
        {!saved && token && !pairing && <Banner tone="warn">{lang === "en" ? "This token is not saved for future visits." : "当前令牌未持久保存，关闭页面后可能需要重新配对。"}</Banner>}
        {pairError && saved && <Banner tone="warn">{lang === "en" ? "Link unavailable. Kept the previous pairing." : "链接已使用或不可用，保留原有配对。"}</Banner>}
        {pairError && !saved && <Banner tone="bad">{lang === "en" ? "Pairing failed or expired. Generate a new QR code and scan again." : "配对失败或已过期，请在控制台重新生成二维码并扫码。"}</Banner>}
        <div className="space-y-4">
          {!isSecure && (
            <Banner tone="warn">
              {t(
                "这个页面不是通过 HTTPS 打开的,手机浏览器不允许录音。请通过你自己的 HTTPS 隧道(如 Tailscale Funnel、Cloudflare Tunnel)访问 Locket。",
              )}
            </Banner>
          )}


          <Card className="space-y-4">
            <div className="flex flex-col items-center justify-center rounded-xl bg-[var(--bg-secondary)]/65 py-6 text-center">
              <div className="mb-2 flex items-center gap-2">
                {phase === "recording" && (
                  <span
                    className="h-2 w-2 rounded-full bg-[var(--ok-fg)] motion-safe:animate-pulse"
                    aria-hidden="true"
                  />
                )}
                <Badge tone={status.tone}>{t(status.text)}</Badge>
              </div>
              <div className="text-xs font-medium text-[var(--text-muted)]">
                {t("录音时长")}
              </div>
              <div className="mt-1 font-mono text-4xl font-semibold tracking-wider tabular-nums">
                {fmtDurationClock(recorder.seconds)}
              </div>
              <div className="mt-4 flex w-full max-w-xs items-center gap-2.5 px-4">
                <span className="text-xs text-[var(--text-muted)] shrink-0">
                  {t("音量")}
                </span>
                <AudioLevelMeter
                  levelRef={levelRef}
                  active={phase === "recording"}
                  ariaLabel={t("音量")}
                  className="flex-1"
                />
              </div>
              {phase === "recording" && (
                <div className="mt-2.5 inline-flex items-center gap-1.5 text-xs text-[var(--text-muted)]">
                  <Lock className="h-3 w-3" aria-hidden="true" />
                  <span>
                    {wakeLockActive ? t("屏幕常亮已开启") : t("屏幕常亮不可用")}
                  </span>
                </div>
              )}
            </div>

            {(() => {
              const fields = (
                <div className="space-y-3">
                  <label className="block space-y-1">
                    <span className="block text-xs font-medium text-[var(--text-muted)]">
                      {t("录音令牌（由控制台配对链接提供）")}
                    </span>
                    <div className="relative flex items-center">
                      <input
                        type={showToken ? "text" : "password"}
                        value={token}
                        onChange={(e) => setToken(e.target.value)}
                        disabled={running || connecting}
                        autoComplete="off"
                        placeholder="lk_…"
                        className="lk-input w-full pr-12"
                      />
                      <button
                        type="button"
                        onClick={() => setShowToken((prev) => !prev)}
                        aria-label={showToken ? t("隐藏令牌") : t("显示令牌")}
                        className="lk-btn lk-btn-ghost absolute right-0.5 min-h-11 min-w-11 rounded p-2"
                      >
                        {showToken ? (
                          <EyeOff className="h-4 w-4" aria-hidden="true" />
                        ) : (
                          <Eye className="h-4 w-4" aria-hidden="true" />
                        )}
                      </button>
                    </div>
                  </label>

                  <label className="block space-y-1">
                    <span className="block text-xs font-medium text-[var(--text-muted)]">
                      {t("设备名称")}
                    </span>
                    <input
                      type="text"
                      value={recorder.source}
                      readOnly
                      placeholder={t("连接后显示设备名称")}
                      className="lk-input w-full"
                    />
                  </label>
                </div>
              );

              if (token.trim() && !pairing) {
                return (
                  <details className="lk-details">
                    <summary>
                      <span>{recorder.source ? `${t("设备名称")} · ${recorder.source}` : t("配对与设备信息")}</span>
                    </summary>
                    <div className="px-3.5 pb-3.5 pt-1">{fields}</div>
                  </details>
                );
              }
              return fields;
            })()}

            {(pending > 0 || uploading) && (
              <p role="status" className="m-0 text-xs text-[var(--text-muted)]">
                {uploading ? t("正在补传录音") : t("待上传录音")} · {t("{0} 段", pending)}
              </p>
            )}
            {pending + recorder.failedClips.length >= 60 && (
              <Banner tone="warn">{t("缓存已满，请先导出并删除失败片段或完成补传。")}</Banner>
            )}
            {recorder.failedClips.length > 0 && <details className="rounded-lg border border-[var(--warn-border)] p-3 text-sm">
              <summary className="cursor-pointer">{t("上传失败，已保留 {0} 段原件", recorder.failedClips.length)}</summary>
              <p>{t("本机缓存自录音起保留 24 小时，请及时导出。")}</p>
              {recorder.failedClips.map(clip => <div key={clip.id} className="space-y-2 border-t border-[var(--border-hairline)] py-2">
                <p className="m-0 text-xs text-[var(--text-muted)]">{fmtTime(new Date(clip.at).toISOString(), lang)} · {clip.seconds.toFixed(1)}s · HTTP {clip.failure}</p>
                <div className="flex flex-wrap items-center gap-2">
                  <Button size="sm" onClick={() => void recorder.manageClip(clip.id, "download")}>{t("导出 WAV")}</Button>
                  <Button size="sm" disabled={pending >= 60} onClick={() => void recorder.manageClip(clip.id, "retry")}>{t("重试")}</Button>
                  {confirmDeleteClipId === clip.id ? (
                    <>
                      <Button
                        size="sm"
                        variant="danger"
                        onClick={() => {
                          setConfirmDeleteClipId(null);
                          void recorder.manageClip(clip.id, "delete");
                        }}
                      >
                        {t("确认删除")}
                      </Button>
                      <Button size="sm" variant="ghost" onClick={() => setConfirmDeleteClipId(null)}>
                        {t("取消")}
                      </Button>
                    </>
                  ) : (
                    <Button size="sm" variant="danger-ghost" onClick={() => setConfirmDeleteClipId(clip.id)}>
                      {t("删除")}
                    </Button>
                  )}
                </div>
              </div>)}
            </details>}
            {lostSeconds > 0 && (
              <Banner tone="warn">{t("约 {0} 秒音频未上传。", Math.ceil(lostSeconds))}</Banner>
            )}
            {displayedInfo && (
              <p
                role="status"
                className="m-0 rounded-lg bg-[var(--bg-secondary)]/70 px-3 py-2 text-xs leading-relaxed text-[var(--text-primary)]"
              >
                {notice ? t(notice) : displayedInfo}
              </p>
            )}
          </Card>
        </div>

        <div className="sticky bottom-0 z-[var(--lk-z-sticky)] space-y-3 bg-[var(--surface-glass)] pt-2 pb-[calc(1rem+env(safe-area-inset-bottom))] backdrop-blur-xl">
          {!running ? (
            <Button
              variant="primary"
              size="lg"
              disabled={pairing || !isSecure || connecting || pending + recorder.failedClips.length >= 60}
              onClick={() => begin(true)}
              className="w-full py-4 text-base font-semibold shadow-md"
            >
              <Mic className="h-5 w-5" aria-hidden="true" />
              <span>{connecting ? t("连接中…") : t("开始录音")}</span>
            </Button>
          ) : (
            <div className="grid grid-cols-2 gap-3">
              <Button
                variant={paused ? "primary" : "default"}
                size="lg"
                disabled={paused && ((!offline && Boolean(remoteError)) || pending + recorder.failedClips.length >= 60)}
                onClick={() => paused ? void recorder.resume() : recorder.pause()}
                className="py-4 text-base font-semibold"
              >
                {paused ? (
                  <Play className="h-5 w-5" aria-hidden="true" />
                ) : (
                  <Pause className="h-5 w-5" aria-hidden="true" />
                )}
                <span>{paused ? t("继续录音") : t("暂停录音")}</span>
              </Button>
              <Button
                variant="danger"
                size="lg"
                onClick={recorder.stop}
                className="py-4 text-base font-semibold"
              >
                <Square className="h-4 w-4" aria-hidden="true" />
                <span>{t("结束")}</span>
              </Button>
            </div>
          )}

          {!running && !connecting && token.trim() && (
            <Button className="w-full" disabled={pairing || !isSecure || uploading} onClick={() => begin(false)}>
              {t("补传或查看本机缓存")}
            </Button>
          )}
          <p className="m-0 text-center text-xs leading-relaxed text-[var(--text-muted)]">
            {t(
              "暂停录音会关闭麦克风。短时断网时，手机最多在本机缓存约 5 分钟，连接恢复后自动补传。",
            )}
          </p>
        </div>
      </main>
    </div>
  );
}

export function RecordApp() {
  return (
    <MotionRoot>
      <I18nProvider>
        <RecordScreen />
      </I18nProvider>
    </MotionRoot>
  );
}

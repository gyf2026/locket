import { useEffect, useState } from "react";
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
import { Badge, type BadgeTone } from "../components/Badge";
import { LocketLogo } from "../components/LocketLogo";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { I18nProvider, useI18n } from "../i18n";
import { fmtDurationClock } from "../lib/format";
import { useTheme } from "../lib/theme";
import { usePhoneRecorder } from "./usePhoneRecorder";

const RECORD_TOKEN_KEY = "locket-record-token";

interface RecorderStatus {
  text: string;
  tone: BadgeTone;
}

function RecordScreen() {
  const { t, te, lang, toggleLang } = useI18n();
  const { themePreference, cycleTheme } = useTheme();

  const [token, setToken] = useState<string>(() => {
    try {
      return sessionStorage.getItem(RECORD_TOKEN_KEY) || "";
    } catch {
      return "";
    }
  });
  const [showToken, setShowToken] = useState(false);
  const recorder = usePhoneRecorder();
  const { phase, level, lostSeconds, pending, uploading, remoteError, notice, wakeLockActive } = recorder;
  const connecting = phase === "starting";
  const running = phase === "recording" || phase === "paused";
  const paused = phase === "paused";
  const serverPaused = remoteError?.code === "recording_paused" || remoteError?.code === "recording_disabled";
  const offline = remoteError?.code === "recording_unavailable" || remoteError?.code === "recording_storage_full";
  const isSecure = Boolean(window.isSecureContext && navigator.mediaDevices && window.AudioWorkletNode);

  useEffect(() => {
    document.title = t("Locket 手机录音");
  }, [t]);

  const [pairError, setPairError] = useState(false);
  useEffect(() => {
    let generation = 0;
    const loadPairingLink = async () => {
      const params = new URLSearchParams(window.location.hash.slice(1));
      const secret = params.get("pair");
      let linkToken = params.get("token");
      if (!secret && !linkToken) return;
      const request = ++generation;
      window.history.replaceState(null, "", window.location.pathname + window.location.search);
      recorder.stop();
      setToken("");
      setPairError(false);
      try { sessionStorage.removeItem(RECORD_TOKEN_KEY); } catch { /* private mode */ }
      if (secret) {
        try {
          const res = await fetch("/api/recordings/phone", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ secret }), signal: AbortSignal.timeout(15000),
          });
          if (!res.ok) throw new Error();
          linkToken = (await res.json()).recording_token;
          if (!linkToken) throw new Error();
        } catch {
          if (request === generation) setPairError(true);
          return;
        }
      }
      if (request !== generation || !linkToken) return;
      setToken(linkToken);
      try { sessionStorage.setItem(RECORD_TOKEN_KEY, linkToken); } catch { /* private mode */ }
    };
    loadPairingLink();
    window.addEventListener("hashchange", loadPairingLink);
    return () => window.removeEventListener("hashchange", loadPairingLink);
  }, []);

  function begin(capture: boolean) {
    try {
      sessionStorage.setItem(RECORD_TOKEN_KEY, token.trim());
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
  } else if (remoteError && !offline) status = { text: "录音不可用", tone: "bad" };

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
              <div className="text-xs text-[var(--text-muted)]">{t("手机录音")}</div>
            </div>
          </div>

          <div className="flex items-center gap-1.5">
            <Badge tone={status.tone}>{t(status.text)}</Badge>
            <Button
              size="sm"
              variant="ghost"
              onClick={cycleTheme}
              aria-label={t("切换主题")}
            >
              {themeIcon}
            </Button>
            <Button
              size="sm"
              variant="ghost"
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
        {pairError && <Banner tone="bad">{lang === "en" ? "Pairing failed or expired. Generate a new QR code and scan again." : "配对失败或已过期，请在控制台重新生成二维码并扫码。"}</Banner>}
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
                <progress
                  className="lk-progress flex-1"
                  max={1}
                  value={level}
                  aria-label={t("音量")}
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
                    className="lk-input w-full pr-10"
                  />
                  <button
                    type="button"
                    onClick={() => setShowToken((prev) => !prev)}
                    aria-label={showToken ? t("隐藏令牌") : t("显示令牌")}
                    className="lk-btn lk-btn-ghost absolute right-1 rounded p-1.5"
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

            {(pending > 0 || uploading) && (
              <p role="status" className="m-0 text-xs text-[var(--text-muted)]">
                {uploading ? t("正在补传录音") : t("待上传录音")} · {t("{0} 段", pending)}
              </p>
            )}
            {pending + recorder.failedClips.length >= 60 && (
              <Banner tone="warn">{t("缓存已满，请先导出并删除失败片段或完成补传。")}</Banner>
            )}
            {recorder.failedClips.length > 0 && <details className="rounded-lg border border-amber-500/40 p-3 text-sm">
              <summary className="cursor-pointer">{t("上传失败，已保留 {0} 段原件", recorder.failedClips.length)}</summary>
              <p>{t("本机缓存自录音起保留 24 小时，请及时导出。")}</p>
              {recorder.failedClips.map(clip => <div key={clip.id} className="space-y-2 border-t py-2">
                <p>{new Date(clip.at).toLocaleString()} · {clip.seconds.toFixed(1)}s · HTTP {clip.failure}</p>
                <div className="flex flex-wrap gap-2">
                  <Button size="sm" onClick={() => void recorder.manageClip(clip.id, "download")}>{t("导出 WAV")}</Button>
                  <Button size="sm" disabled={pending >= 60} onClick={() => void recorder.manageClip(clip.id, "retry")}>{t("重试")}</Button>
                  <Button size="sm" variant="danger-ghost" onClick={() => {
                    if (window.confirm(t("永久删除这段未上传的录音？"))) void recorder.manageClip(clip.id, "delete");
                  }}>{t("删除")}</Button>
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

        <div className="sticky bottom-0 z-[var(--lk-z-sticky)] space-y-3 bg-[var(--bg-canvas)]/95 pt-2 pb-4 backdrop-blur-sm">
          {!running ? (
            <Button
              variant="primary"
              size="lg"
              disabled={!isSecure || connecting || pending + recorder.failedClips.length >= 60}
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
                disabled={paused && (Boolean(remoteError) || pending + recorder.failedClips.length >= 60)}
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
            <Button className="w-full" disabled={!isSecure || uploading} onClick={() => begin(false)}>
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
    <I18nProvider>
      <RecordScreen />
    </I18nProvider>
  );
}

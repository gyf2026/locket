import { useCallback, useEffect, useRef, useState } from "react";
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
  Radio,
  Square,
  Sun,
} from "lucide-react";
import { Badge, type BadgeTone } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { I18nProvider, useI18n } from "../i18n";
import { fmtDurationClock } from "../lib/format";
import { useTheme } from "../lib/theme";

const RECORD_TOKEN_KEY = "locket-record-token";

interface RecorderStatus {
  text: string;
  tone: BadgeTone;
}

function recordingSocketUrl(): string {
  const scheme = window.location.protocol === "https:" ? "wss" : "ws";
  return `${scheme}://${window.location.host}/ws/audio`;
}

class RecorderConnectionError extends Error {
  constructor(readonly code: number, message: string) {
    super(message);
  }
}

function RecordScreen() {
  const { t, lang, toggleLang } = useI18n();
  const { themePreference, cycleTheme } = useTheme();

  const [token, setToken] = useState<string>(() => {
    try {
      return sessionStorage.getItem(RECORD_TOKEN_KEY) || "";
    } catch {
      return "";
    }
  });
  const [showToken, setShowToken] = useState(false);
  const [deviceName, setDeviceName] = useState("");
  const [running, setRunning] = useState(false);
  const [paused, setPaused] = useState(false);
  const [serverPaused, setServerPaused] = useState(false);
  const [connecting, setConnecting] = useState(false);
  const [level, setLevel] = useState(0);
  const [lostSeconds, setLostSeconds] = useState(0);
  const [elapsedSec, setElapsedSec] = useState(0);
  const [wakeLockActive, setWakeLockActive] = useState(false);
  const [status, setStatus] = useState<RecorderStatus>(() => ({
    text: "未开始",
    tone: "neutral",
  }));
  const [infoText, setInfoText] = useState<string>("");
  const [infoArgs, setInfoArgs] = useState<Array<string | number>>([]);
  const [customInfo, setCustomInfo] = useState<string | null>(null);

  const isSecure =
    typeof window !== "undefined" &&
    Boolean(window.isSecureContext && navigator.mediaDevices && window.AudioWorkletNode);

  const wsRef = useRef<WebSocket | null>(null);
  const ctxRef = useRef<AudioContext | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const nodeRef = useRef<AudioWorkletNode | null>(null);
  const wakeLockRef = useRef<WakeLockSentinel | null>(null);
  const reconnectTimerRef = useRef<number | null>(null);
  const retryRef = useRef(0);
  const runningRef = useRef(false);
  const pausedRef = useRef(false);
  const serverPausedRef = useRef(false);
  const activeNameRef = useRef("");
  const lostBytesRef = useRef(0);
  const connectionAttemptRef = useRef(0);

  useEffect(() => {
    document.title = t("Locket 手机录音");
  }, [t]);

  // Extract #token=...&name=... once and clean URL bar
  useEffect(() => {
    const hash = window.location.hash.slice(1);
    if (hash) {
      const fromLink = new URLSearchParams(hash);
      const linkToken = fromLink.get("token");
      const linkName = fromLink.get("name");
      if (linkToken) {
        try {
          sessionStorage.setItem(RECORD_TOKEN_KEY, linkToken);
        } catch {
          // Ignore storage errors
        }
        setToken(linkToken);
        if (linkName) setDeviceName(linkName);
        window.history.replaceState(null, "", window.location.pathname);
        setInfoText("已从链接读取令牌,点「开始录音」即可。");
        setInfoArgs([]);
        setCustomInfo(null);
      }
    }
    if (!isSecure && window.location.protocol === "http:") {
      setInfoText(
        "你现在打开的是 http:// 地址。请在电脑管理后台「网络接入」页点「添加手机」,扫描二维码打开 https:// 链接。",
      );
      setInfoArgs([]);
      setCustomInfo(null);
    }
  }, [isSecure]);

  // Timer tick while actively recording (paused when paused or stopped)
  useEffect(() => {
    if (!running || paused) return;
    const id = window.setInterval(() => {
      if (wsRef.current?.readyState === WebSocket.OPEN) setElapsedSec((prev) => prev + 1);
    }, 1000);
    return () => window.clearInterval(id);
  }, [running, paused]);

  const releaseWakeLock = useCallback(async () => {
    const sentinel = wakeLockRef.current;
    wakeLockRef.current = null;
    setWakeLockActive(false);
    if (sentinel) {
      await sentinel.release().catch(() => {});
    }
  }, []);

  const acquireWakeLock = useCallback(async () => {
    if (!("wakeLock" in navigator) || !navigator.wakeLock) return;
    if (wakeLockRef.current && !wakeLockRef.current.released) {
      setWakeLockActive(true);
      return;
    }
    try {
      const sentinel = await navigator.wakeLock.request("screen");
      if (!runningRef.current || pausedRef.current) {
        await sentinel.release().catch(() => {});
        return;
      }
      wakeLockRef.current = sentinel;
      setWakeLockActive(true);
      sentinel.addEventListener("release", () => {
        if (wakeLockRef.current === sentinel) {
          wakeLockRef.current = null;
          setWakeLockActive(false);
        }
      });
    } catch {
      setWakeLockActive(false);
    }
  }, []);

  useEffect(() => {
    const onVisibilityChange = () => {
      if (
        document.visibilityState === "visible" &&
        runningRef.current &&
        !pausedRef.current
      ) {
        void acquireWakeLock();
      }
    };
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => document.removeEventListener("visibilitychange", onVisibilityChange);
  }, [acquireWakeLock]);

  const closeMic = useCallback(() => {
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((track) => track.stop());
      streamRef.current = null;
    }
    if (nodeRef.current) {
      nodeRef.current.disconnect();
      nodeRef.current = null;
    }
    if (ctxRef.current) {
      ctxRef.current.close().catch(() => {});
      ctxRef.current = null;
    }
    setLevel(0);
  }, []);

  // Cleanup on unmount
  useEffect(() => {
    return () => {
      runningRef.current = false;
      connectionAttemptRef.current += 1;
      if (reconnectTimerRef.current !== null) {
        window.clearTimeout(reconnectTimerRef.current);
      }
      closeMic();
      if (wsRef.current) {
        wsRef.current.close(1000);
        wsRef.current = null;
      }
      void releaseWakeLock();
    };
  }, [closeMic, releaseWakeLock]);

  const handleServerPause = useCallback(
    (on: boolean) => {
      serverPausedRef.current = on;
      setServerPaused(on);
      if (!runningRef.current) return;
      if (on) {
        pausedRef.current = true;
        setPaused(true);
        closeMic();
        void releaseWakeLock();
        setStatus({ text: "电脑上已暂停这个输入源", tone: "warn" });
        setInfoText("电脑上暂停了这个输入源,手机麦克风已关闭。在电脑上恢复后,点「继续」。");
        setInfoArgs([]);
        setCustomInfo(null);
      } else {
        setStatus({ text: "电脑已恢复,点「继续」开始录音", tone: "warn" });
        setInfoText("电脑上已恢复这个输入源。点「继续」重新开始录音。");
        setInfoArgs([]);
        setCustomInfo(null);
      }
    },
    [closeMic, releaseWakeLock],
  );

  // Must create AudioContext & call getUserMedia synchronously before first await for iOS Safari
  const openMic = useCallback(async () => {
    if (!ctxRef.current || ctxRef.current.state === "closed") {
      ctxRef.current = new AudioContext();
    }
    const ctx = ctxRef.current;
    ctx.resume().catch(() => {});
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    });
    if (ctxRef.current !== ctx) {
      stream.getTracks().forEach((track) => track.stop());
      throw new DOMException("Recording stopped", "AbortError");
    }
    streamRef.current = stream;
    await ctx.audioWorklet.addModule("/web/pcm-worklet.js");
    if (ctxRef.current !== ctx) throw new DOMException("Recording stopped", "AbortError");
    const src = ctx.createMediaStreamSource(stream);
    const node = new AudioWorkletNode(ctx, "pcm-downsampler");
    node.port.onmessage = (e: MessageEvent<{ pcm: ArrayBuffer; peak: number }>) => {
      setLevel(e.data.peak);
      const ws = wsRef.current;
      if (pausedRef.current || !runningRef.current) return;
      if (ws?.readyState === WebSocket.OPEN && ws.bufferedAmount < 320_000) {
        ws.send(e.data.pcm);
      } else {
        lostBytesRef.current += e.data.pcm.byteLength;
        setLostSeconds(Math.ceil(lostBytesRef.current / 32_000));
      }
    };
    src.connect(node);
    nodeRef.current = node;
  }, []);

  const connectionError = useCallback((code: number) => {
    const reasons: Record<number, string> = {
      4401: t("令牌无效或已吊销。请在电脑上重新「添加手机」并扫码。"),
      4403: t("令牌没有录音上传权限"),
      4404: t("电脑上关闭了流式接入"),
    };
    return new RecorderConnectionError(code, reasons[code] || t("连接失败({0})", code));
  }, [t]);

  const connectSocket = useCallback((
    authToken: string,
    onDisconnect: (ws: WebSocket, code: number) => void,
  ): Promise<{ ws: WebSocket; source: string; paused: boolean }> => {
    return new Promise((resolve, reject) => {
      const ws = new WebSocket(recordingSocketUrl());
      let ready = false;
      const timeout = window.setTimeout(() => {
        ws.close();
        reject(connectionError(1006));
      }, 8000);
      ws.onopen = () => ws.send(JSON.stringify({ type: "hello", token: authToken }));
      ws.onmessage = (e) => {
        if (typeof e.data !== "string") return;
        try {
          const msg = JSON.parse(e.data);
          if (msg.type === "ready" && !ready) {
            ready = true;
            window.clearTimeout(timeout);
            resolve({ ws, source: String(msg.source || ""), paused: msg.paused === true });
          } else if (msg.type === "pause" && wsRef.current === ws) {
            handleServerPause(Boolean(msg.on));
          }
        } catch {
          // Ignore unknown control messages.
        }
      };
      ws.onclose = (e) => {
        window.clearTimeout(timeout);
        if (ready) onDisconnect(ws, e.code);
        else reject(connectionError(e.code));
      };
    });
  }, [connectionError, handleServerPause]);

  const stopOnConnectionError = (error: RecorderConnectionError) => {
    runningRef.current = false;
    pausedRef.current = false;
    serverPausedRef.current = false;
    closeMic();
    void releaseWakeLock();
    setRunning(false);
    setPaused(false);
    setServerPaused(false);
    setStatus({ text: "连接中断", tone: "bad" });
    setCustomInfo(error.message);
  };

  const handleStart = async () => {
    const trimmedToken = token.trim();
    if (!trimmedToken) {
      setInfoText("请先填写令牌。");
      setInfoArgs([]);
      setCustomInfo(null);
      return;
    }

    const attempt = ++connectionAttemptRef.current;
    const isCurrent = () => attempt === connectionAttemptRef.current;
    const isPermanent = (code: number) => [4401, 4403, 4404].includes(code);
    const scheduleReconnect = (code: number) => {
      if (!isCurrent() || !runningRef.current) return;
      if (isPermanent(code)) {
        stopOnConnectionError(connectionError(code));
        return;
      }
      setStatus({ text: "连接断开,重连中…", tone: "warn" });
      const delay = Math.min(30_000, 1000 * 2 ** retryRef.current++);
      reconnectTimerRef.current = window.setTimeout(async () => {
        reconnectTimerRef.current = null;
        if (!isCurrent() || !runningRef.current) return;
        try {
          const { ws, source, paused } = await connectSocket(trimmedToken, onDisconnect);
          if (!isCurrent() || !runningRef.current) {
            ws.close(1000);
            return;
          }
          wsRef.current = ws;
          activeNameRef.current = source;
          setDeviceName(source);
          if (paused) handleServerPause(true);
          else if (serverPausedRef.current) handleServerPause(false);
          if (pausedRef.current) ws.send(JSON.stringify({ type: "mute", on: true }));
          retryRef.current = 0;
          setStatus(pausedRef.current
            ? { text: "已暂停", tone: "warn" }
            : { text: "● 正在录音", tone: "ok" });
        } catch (error) {
          scheduleReconnect(error instanceof RecorderConnectionError ? error.code : 1006);
        }
      }, delay);
    };
    const onDisconnect = (ws: WebSocket, code: number) => {
      if (wsRef.current !== ws) return;
      wsRef.current = null;
      scheduleReconnect(code);
    };
    try {
      sessionStorage.setItem(RECORD_TOKEN_KEY, trimmedToken);
    } catch {
      // Ignore storage errors
    }

    setConnecting(true);
    setStatus({ text: "连接中…", tone: "neutral" });
    setCustomInfo(null);

    let source: string;
    let startsPaused: boolean;
    try {
      // Must open mic first inside click handler before any non-mic await
      await openMic();
      const connected = await connectSocket(trimmedToken, onDisconnect);
      if (!isCurrent()) {
        connected.ws.close(1000);
        closeMic();
        return;
      }
      wsRef.current = connected.ws;
      source = connected.source;
      startsPaused = connected.paused;
      activeNameRef.current = source;
      setDeviceName(source);
    } catch (err) {
      if (!isCurrent()) return;
      closeMic();
      if (wsRef.current) {
        wsRef.current.close();
        wsRef.current = null;
      }
      setConnecting(false);
      setStatus({ text: "未开始", tone: "bad" });
      if (err instanceof Error && err.name === "NotAllowedError") {
        setInfoText("没有麦克风权限,请在浏览器设置里允许。");
        setInfoArgs([]);
        setCustomInfo(null);
      } else {
        setInfoText("");
        setCustomInfo(err instanceof Error ? err.message : String(err));
      }
      return;
    }

    runningRef.current = true;
    pausedRef.current = false;
    serverPausedRef.current = false;
    retryRef.current = 0;
    setConnecting(false);
    setRunning(true);
    setPaused(false);
    setServerPaused(false);
    setElapsedSec(0);
    lostBytesRef.current = 0;
    setLostSeconds(0);
    setStatus({ text: "● 正在录音", tone: "ok" });
    setInfoText("已连接,来源名称 {0}。");
    setInfoArgs([source]);
    setCustomInfo(null);
    if (startsPaused) handleServerPause(true);
    else void acquireWakeLock();

    window.setTimeout(() => {
      const ctx = ctxRef.current;
      if (ctx && ctx.state === "suspended") {
        setInfoText("浏览器暂停了录音,请点一下页面继续。");
        setInfoArgs([]);
        document.addEventListener(
          "click",
          () => {
            if (ctxRef.current) {
              ctxRef.current
                .resume()
                .then(() => {
                  setInfoText("已连接,来源名称 {0}。");
                  setInfoArgs([source]);
                })
                .catch(() => {});
            }
          },
          { once: true },
        );
      }
    }, 1500);
  };

  const handleTogglePause = async () => {
    if (serverPausedRef.current) {
      setInfoText("电脑上暂停了这个输入源,先在电脑上恢复。");
      setInfoArgs([]);
      setCustomInfo(null);
      return;
    }
    const nextPaused = !pausedRef.current;
    pausedRef.current = nextPaused;
    setPaused(nextPaused);

    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "mute", on: nextPaused }));
    }

    if (nextPaused) {
      closeMic();
      void releaseWakeLock();
      setStatus({ text: "已暂停", tone: "warn" });
    } else {
      try {
        await openMic();
        void acquireWakeLock();
        setStatus({ text: "● 正在录音", tone: "ok" });
        setInfoText("已连接,来源名称 {0}。");
        setInfoArgs([activeNameRef.current]);
        setCustomInfo(null);
      } catch (err) {
        setCustomInfo(err instanceof Error ? err.message : String(err));
      }
    }
  };

  const handleStop = () => {
    connectionAttemptRef.current += 1;
    runningRef.current = false;
    pausedRef.current = false;
    serverPausedRef.current = false;
    if (reconnectTimerRef.current !== null) {
      window.clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = null;
    }
    closeMic();
    void releaseWakeLock();
    if (wsRef.current) {
      wsRef.current.close(1000);
      wsRef.current = null;
    }
    setRunning(false);
    setPaused(false);
    setServerPaused(false);
    setConnecting(false);
    setStatus({ text: "已结束", tone: "neutral" });
    setInfoText("录音已结束,电脑会转写最后一段。");
    setInfoArgs([]);
    setCustomInfo(null);
  };

  const themeIcon =
    themePreference === "system" ? (
      <Monitor className="h-4 w-4" aria-hidden="true" />
    ) : themePreference === "light" ? (
      <Sun className="h-4 w-4" aria-hidden="true" />
    ) : (
      <Moon className="h-4 w-4" aria-hidden="true" />
    );

  const displayedInfo = customInfo ?? (infoText ? t(infoText, ...infoArgs) : "");

  return (
    <div data-mode="journal" className="lk-app flex min-h-screen flex-col">
      <header className="sticky top-0 z-20 border-b border-[var(--border-hairline)] bg-[var(--bg-elevated)]/95 px-4 py-3 backdrop-blur-sm">
        <div className="mx-auto flex max-w-md items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-[var(--accent)] text-[var(--accent-contrast)]">
              <Radio className="h-4 w-4" aria-hidden="true" />
            </span>
            <div>
              <div className="text-sm font-semibold leading-tight">Locket</div>
              <div className="text-[11px] text-[var(--text-muted)]">{t("手机录音")}</div>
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
        <div className="space-y-4">
          {!isSecure && (
            <Banner tone="warn">
              {t(
                "这个页面不是通过 HTTPS 打开的,手机浏览器不允许录音。请通过你自己的 HTTPS 隧道(如 Tailscale Funnel、Cloudflare Tunnel)访问 Locket。",
              )}
            </Banner>
          )}

          {serverPaused && running && (
            <Banner tone="warn">
              {t("电脑上暂停了这个输入源,手机麦克风已关闭。在电脑上恢复后,点「继续」。")}
            </Banner>
          )}

          <Card className="space-y-4">
            <div className="flex flex-col items-center justify-center rounded-xl bg-[var(--bg-secondary)]/65 py-6 text-center">
              <div className="text-xs font-medium text-[var(--text-muted)]">
                {t("录音时长")}
              </div>
              <div className="mt-1 font-mono text-4xl font-semibold tracking-wider tabular-nums">
                {fmtDurationClock(elapsedSec)}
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
              {running && !paused && (
                <div className="mt-2.5 inline-flex items-center gap-1.5 text-[11px] text-[var(--text-muted)]">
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
                  {t("令牌(需要 write 范围,在电脑的管理后台创建)")}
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
                  value={deviceName}
                  readOnly
                  placeholder={t("连接后显示设备名称")}
                  className="lk-input w-full"
                />
              </label>
            </div>

            {lostSeconds > 0 && (
              <Banner tone="warn">{t("约 {0} 秒音频未上传。", lostSeconds)}</Banner>
            )}
            {displayedInfo && (
              <p
                role="status"
                className="m-0 rounded-lg bg-[var(--bg-secondary)]/70 px-3 py-2 text-xs leading-relaxed text-[var(--text-primary)]"
              >
                {displayedInfo}
              </p>
            )}
          </Card>
        </div>

        <div className="sticky bottom-0 space-y-3 bg-[var(--bg-canvas)]/95 pt-2 pb-4 backdrop-blur-sm">
          {!running ? (
            <Button
              variant="primary"
              size="lg"
              disabled={!isSecure || connecting}
              onClick={handleStart}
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
                onClick={handleTogglePause}
                className="py-4 text-base font-semibold"
              >
                {paused ? (
                  <Play className="h-5 w-5" aria-hidden="true" />
                ) : (
                  <Pause className="h-5 w-5" aria-hidden="true" />
                )}
                <span>{paused ? t("继续") : t("暂停")}</span>
              </Button>
              <Button
                variant="danger"
                size="lg"
                onClick={handleStop}
                className="py-4 text-base font-semibold"
              >
                <Square className="h-4 w-4" aria-hidden="true" />
                <span>{t("结束")}</span>
              </Button>
            </div>
          )}

          <p className="m-0 text-center text-xs leading-relaxed text-[var(--text-muted)]">
            {t(
              "录音以 16kHz 单声道发送到你的电脑,在电脑上转写和整理。暂停时手机停止使用麦克风。令牌只保存在这个浏览器标签页里。",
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

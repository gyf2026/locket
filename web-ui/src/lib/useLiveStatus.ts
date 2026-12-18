import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { apiGet, authHeaders, notifyUnauthorized, tryClearStaleLoopbackToken } from "./api";
import type {
  AsrDownloadStatus,
  LiveEventsSnapshot,
  OrganizeStatus,
  SearchSettings,
  StatusResponse,
} from "./types";

export interface LiveStatusState {
  status: StatusResponse | null;
  organize: OrganizeStatus | null;
  asrDownloads: Record<string, AsrDownloadStatus>;
  searchSettings: SearchSettings | null;
  connected: boolean;
  error: string | null;
  lastUpdatedAt: number | null;
  refreshNow: () => Promise<void>;
}

const MIN_BACKOFF_MS = 2000;
const MAX_BACKOFF_MS = 30000;
const FALLBACK_POLL_MS = 5000;
const STREAM_IDLE_MS = 25000;

export function useLiveStatus(enabled = true, sessionRevision = 0): LiveStatusState {
  const [status, setStatus] = useState<StatusResponse | null>(null);
  const [organize, setOrganize] = useState<OrganizeStatus | null>(null);
  const [asrDownloads, setAsrDownloads] = useState<Record<string, AsrDownloadStatus>>({});
  const [searchSettings, setSearchSettings] = useState<SearchSettings | null>(null);
  const [connected, setConnected] = useState(false);
  const [pollError, setPollError] = useState<string | null>(null);
  const [streamError, setStreamError] = useState<string | null>(null);
  const [lastUpdatedAt, setLastUpdatedAt] = useState<number | null>(null);

  const retryRef = useRef(0);
  const mountedRef = useRef(true);
  const generationRef = useRef(0);

  const applySnapshot = useCallback((snap: LiveEventsSnapshot) => {
    if (!mountedRef.current) return;
    if (snap.status) {
      setStatus(snap.status);
      setLastUpdatedAt(Date.now());
    }
    if (snap.organize) setOrganize(snap.organize);
    if (snap.asr_downloads) setAsrDownloads(snap.asr_downloads);
    if (snap.search) setSearchSettings(snap.search);
    setStreamError(null);
    setPollError(null);
  }, []);

  const refreshNow = useCallback(async () => {
    const generation = generationRef.current;
    try {
      const [st, org, search] = await Promise.all([
        apiGet<StatusResponse>("/api/status"),
        apiGet<OrganizeStatus>("/api/admin/organize").catch(() => null),
        apiGet<SearchSettings>("/api/admin/search_settings").catch(() => null),
      ]);
      if (!mountedRef.current || generationRef.current !== generation) return;
      setStatus(st);
      setLastUpdatedAt(Date.now());
      if (org) setOrganize(org);
      if (search) setSearchSettings(search);
      setPollError(null);
      // 推送断了但轮询还能拿到状态,就不算「连接中断」:顶栏只在拿不到状态时才告警。
      setStreamError(null);
    } catch (err) {
      if (!mountedRef.current || generationRef.current !== generation) return;
      setPollError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    generationRef.current += 1;
    setStatus(null);
    setOrganize(null);
    setAsrDownloads({});
    setSearchSettings(null);
    setLastUpdatedAt(null);
    setConnected(false);
    setStreamError(null);
    setPollError(null);
    retryRef.current = 0;
    if (!enabled) return;

    let cancelled = false;
    let abortCtrl: AbortController | null = null;
    let reconnectTimer: number | null = null;
    let pollTimer: number | null = null;

    const clearTimers = () => {
      if (reconnectTimer !== null) {
        window.clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
      if (pollTimer !== null) {
        window.clearInterval(pollTimer);
        pollTimer = null;
      }
    };

    const startFallbackPoll = () => {
      if (pollTimer !== null || cancelled) return;
      void refreshNow();
      pollTimer = window.setInterval(() => {
        if (!cancelled) void refreshNow();
      }, FALLBACK_POLL_MS);
    };

    const stopFallbackPoll = () => {
      if (pollTimer !== null) {
        window.clearInterval(pollTimer);
        pollTimer = null;
      }
    };

    const connectSse = async (recoveredStaleToken = false) => {
      if (cancelled) return;
      const controller = new AbortController();
      abortCtrl = controller;
      let watchdog = window.setTimeout(() => controller.abort(), STREAM_IDLE_MS);
      try {
        const resp = await fetch("/api/admin/events", {
          method: "GET",
          headers: authHeaders({ Accept: "text/event-stream" }),
          credentials: "same-origin",
          signal: controller.signal,
        });

        if (cancelled) return;
        if (resp.status === 401) {
          if (!recoveredStaleToken && tryClearStaleLoopbackToken()) {
            await connectSse(true);
            return;
          }
          setConnected(false);
          notifyUnauthorized();
          return;
        }
        if (!resp.ok || !resp.body) {
          throw new Error(`SSE HTTP ${resp.status}`);
        }

        setConnected(true);
        stopFallbackPoll();
        retryRef.current = 0;

        const reader = resp.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        let eventDataLines: string[] = [];

        while (!cancelled) {
          const { value, done } = await reader.read();
          if (done || cancelled) break;
          window.clearTimeout(watchdog);
          watchdog = window.setTimeout(() => controller.abort(), STREAM_IDLE_MS);
          buffer += decoder.decode(value, { stream: true });

          let nlIdx = buffer.indexOf("\n");
          while (nlIdx !== -1) {
            const rawLine = buffer.slice(0, nlIdx);
            buffer = buffer.slice(nlIdx + 1);
            const line = rawLine.endsWith("\r") ? rawLine.slice(0, -1) : rawLine;

            if (line === "") {
              if (eventDataLines.length > 0) {
                const payload = eventDataLines.join("\n");
                eventDataLines = [];
                try {
                  const parsed = JSON.parse(payload) as LiveEventsSnapshot;
                  applySnapshot(parsed);
                } catch {
                  // Ignore malformed event payload
                }
              }
            } else if (line.startsWith(":")) {
              // Keepalive comment; connection is healthy
            } else if (line.startsWith("data:")) {
              eventDataLines.push(line.slice(5).trimStart());
            }

            nlIdx = buffer.indexOf("\n");
          }
        }
        if (!cancelled) {
          throw new Error("SSE stream ended");
        }
      } catch (err) {
        if (cancelled) return;
        setConnected(false);
        setStreamError(err instanceof Error ? err.message : String(err));
        startFallbackPoll();
        const delay = Math.min(MAX_BACKOFF_MS, MIN_BACKOFF_MS * 2 ** retryRef.current);
        retryRef.current += 1;
        reconnectTimer = window.setTimeout(() => {
          void connectSse();
        }, delay);
      } finally {
        window.clearTimeout(watchdog);
      }
    };

    void connectSse();

    return () => {
      cancelled = true;
      mountedRef.current = false;
      clearTimers();
      abortCtrl?.abort();
    };
  }, [enabled, sessionRevision, applySnapshot, refreshNow]);

  return useMemo(
    () => ({
      status,
      organize,
      asrDownloads,
      searchSettings,
      connected,
      error: pollError || streamError,
      lastUpdatedAt,
      refreshNow,
    }),
    [status, organize, asrDownloads, searchSettings, connected, pollError, streamError, lastUpdatedAt, refreshNow],
  );
}

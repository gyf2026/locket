import { acceptLanguage, detectLang } from "./lang";
import type { IngestResult } from "./types";

export const ADMIN_TOKEN_KEY = "locket-admin-token";

export class ApiError extends Error {
  status: number;
  body: Record<string, unknown>;
  // 服务端契约:稳定错误码、参数和是否值得重试(需求 28.1、28.2)。
  code: string;
  params: Record<string, unknown>;
  retry: boolean;

  constructor(status: number, body: Record<string, unknown> | null) {
    const msg =
      (body && typeof body.error === "string" && body.error) ||
      (body && typeof body.detail === "string" && body.detail) ||
      `HTTP ${status}`;
    super(msg);
    this.name = "ApiError";
    this.status = status;
    this.body = body ?? {};
    this.code = typeof this.body.code === "string" ? this.body.code : "";
    this.params =
      this.body.params && typeof this.body.params === "object"
        ? (this.body.params as Record<string, unknown>)
        : {};
    this.retry = typeof this.body.retry === "boolean" ? this.body.retry : status >= 500;
  }
}

export function isSessionRequired(err: unknown): boolean {
  return err instanceof ApiError && err.status === 401 && err.code === "session_required";
}

export function isTokenRequired(err: unknown): boolean {
  return err instanceof ApiError && err.status === 401 && err.code === "token_required";
}

export function isConsentRequired(err: unknown): boolean {
  return err instanceof ApiError && err.status === 400 && err.code === "consent_required";
}

export function isPermissionDenied(err: unknown): boolean {
  return err instanceof ApiError && err.status === 403;
}

export function isUpstreamFailure(err: unknown): boolean {
  return err instanceof ApiError && err.status === 502;
}

export function isVersionConflict(err: unknown): boolean {
  if (!(err instanceof ApiError)) return false;
  if (err.status === 409) return true;
  const msg = `${err.code} ${err.message}`;
  return /version|版本|变化|冲突|conflict|stale/i.test(msg);
}

/**
 * 请求代次守卫：切换筛选、客户端或服务商时中止前序请求，并丢弃过期响应。
 */
export function makeRequestGuard() {
  let gen = 0;
  let controller: AbortController | null = null;
  return {
    next(): { signal: AbortSignal; isCurrent: () => boolean } {
      gen += 1;
      const myGen = gen;
      controller?.abort();
      controller = new AbortController();
      return {
        signal: controller.signal,
        isCurrent: () => myGen === gen && !controller?.signal.aborted,
      };
    },
    abort() {
      gen += 1;
      controller?.abort();
      controller = null;
    },
  };
}

type UnauthorizedListener = () => void;
const unauthorizedListeners = new Set<UnauthorizedListener>();

export function onUnauthorized(listener: UnauthorizedListener): () => void {
  unauthorizedListeners.add(listener);
  return () => {
    unauthorizedListeners.delete(listener);
  };
}

export function notifyUnauthorized(): void {
  for (const fn of unauthorizedListeners) {
    fn();
  }
}

export function getAdminToken(): string {
  try {
    const sessionVal = sessionStorage.getItem(ADMIN_TOKEN_KEY);
    if (sessionVal) return sessionVal;
  } catch {
    // Ignore storage errors
  }
  try {
    return localStorage.getItem(ADMIN_TOKEN_KEY) || "";
  } catch {
    return "";
  }
}

export function setAdminToken(token: string, remember = false): void {
  const trimmed = token.trim();
  if (!trimmed) {
    clearAdminToken();
    return;
  }
  try {
    if (remember) {
      localStorage.setItem(ADMIN_TOKEN_KEY, trimmed);
      sessionStorage.removeItem(ADMIN_TOKEN_KEY);
    } else {
      sessionStorage.setItem(ADMIN_TOKEN_KEY, trimmed);
      localStorage.removeItem(ADMIN_TOKEN_KEY);
    }
  } catch {
    // Ignore storage errors
  }
}

export function clearAdminToken(): void {
  try {
    sessionStorage.removeItem(ADMIN_TOKEN_KEY);
  } catch {
    // Ignore storage errors
  }
  try {
    localStorage.removeItem(ADMIN_TOKEN_KEY);
  } catch {
    // Ignore storage errors
  }
}

export function bootstrapTokenFromHash(): boolean {
  if (typeof window === "undefined") return false;
  const rawHash = window.location.hash || "";
  const withoutHash = rawHash.startsWith("#") ? rawHash.slice(1) : rawHash;
  const qIndex = withoutHash.indexOf("?");
  if (qIndex < 0) return false;

  const path = withoutHash.slice(0, qIndex);
  const params = new URLSearchParams(withoutHash.slice(qIndex + 1));
  const token = params.get("token")?.trim();
  if (!token) return false;

  setAdminToken(token);
  params.delete("token");
  const qs = params.toString();
  const cleanedHash = `#${path}${qs ? `?${qs}` : ""}`;
  window.history.replaceState(null, "", cleanedHash);
  return true;
}

export function authHeaders(extra?: Record<string, string>): Record<string, string> {
  const headers: Record<string, string> = { "Accept-Language": acceptLanguage(detectLang()), ...(extra ?? {}) };
  const token = getAdminToken();
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  return headers;
}

const LOOPBACK_HOSTS = new Set(["localhost", "127.0.0.1", "[::1]", "::1"]);

export function isLoopbackOrigin(): boolean {
  if (typeof window === "undefined") return false;
  return LOOPBACK_HOSTS.has(window.location.hostname.toLowerCase());
}

export function tryClearStaleLoopbackToken(): boolean {
  if (!isLoopbackOrigin() || !getAdminToken()) return false;
  clearAdminToken();
  return true;
}

async function fetchWithLoopbackRecovery(
  input: string,
  buildInit: () => RequestInit,
  allowTokenRecovery = true,
): Promise<Response> {
  const resp = await fetch(input, buildInit());
  if (resp.status === 401 && allowTokenRecovery && tryClearStaleLoopbackToken()) {
    return fetch(input, buildInit());
  }
  return resp;
}

async function parseJsonSafe(resp: Response): Promise<Record<string, unknown> | null> {
  try {
    const data: unknown = await resp.json();
    if (data && typeof data === "object" && !Array.isArray(data)) {
      return data as Record<string, unknown>;
    }
    return null;
  } catch {
    return null;
  }
}

export async function apiGet<T>(path: string, signal?: AbortSignal): Promise<T> {
  const resp = await fetchWithLoopbackRecovery(path, () => ({
    method: "GET",
    signal,
    headers: authHeaders({ Accept: "application/json" }),
    credentials: "same-origin",
  }));
  const data = await parseJsonSafe(resp);
  if (resp.status === 401) {
    notifyUnauthorized();
    throw new ApiError(401, data);
  }
  if (!resp.ok) {
    throw new ApiError(resp.status, data);
  }
  return (data ?? {}) as T;
}

/**
 * 带 X-Locket-Admin 头的 GET(用于 WP6 小眼睛:GET /connections/{name}/token 要求该头)。
 * 与 apiGet 分开,避免给所有 GET 都加写请求头。
 */
export async function apiGetAdmin<T>(path: string, signal?: AbortSignal): Promise<T> {
  const resp = await fetchWithLoopbackRecovery(path, () => ({
    method: "GET",
    signal,
    headers: authHeaders({ Accept: "application/json", "X-Locket-Admin": "1" }),
    credentials: "same-origin",
  }));
  const data = await parseJsonSafe(resp);
  if (resp.status === 401) {
    notifyUnauthorized();
    throw new ApiError(401, data);
  }
  if (!resp.ok) {
    throw new ApiError(resp.status, data);
  }
  return (data ?? {}) as T;
}

/** 不在 401 时触发全局登录跳转的 GET(用于登录门自身的会话探测)。 */
export async function apiGetSilent<T>(path: string, signal?: AbortSignal): Promise<T> {
  const resp = await fetch(path, {
    method: "GET",
    signal,
    headers: authHeaders({ Accept: "application/json" }),
    credentials: "same-origin",
  });
  const data = await parseJsonSafe(resp);
  if (!resp.ok) throw new ApiError(resp.status, data);
  return (data ?? {}) as T;
}

export async function apiPost<T>(
  path: string,
  body: unknown = {},
  tokenOverride?: string,
  signal?: AbortSignal,
): Promise<T> {
  const payload = JSON.stringify(body);
  const resp = await fetchWithLoopbackRecovery(
    path,
    () => {
      const headers = authHeaders({
        Accept: "application/json",
        "Content-Type": "application/json",
        "X-Locket-Admin": "1",
      });
      if (tokenOverride) headers.Authorization = `Bearer ${tokenOverride}`;
      return {
        method: "POST",
        headers,
        body: payload,
        signal,
        credentials: "same-origin",
      };
    },
    !tokenOverride,
  );
  const data = await parseJsonSafe(resp);
  if (resp.status === 401) {
    if (!tokenOverride) notifyUnauthorized();
    throw new ApiError(401, data);
  }
  if (!resp.ok) {
    throw new ApiError(resp.status, data);
  }
  return (data ?? {}) as T;
}

export async function apiDelete<T>(
  path: string,
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  const payload = body === undefined ? undefined : JSON.stringify(body);
  const resp = await fetchWithLoopbackRecovery(path, () => {
    const headers = authHeaders({
      Accept: "application/json",
      "X-Locket-Admin": "1",
    });
    if (payload !== undefined) {
      headers["Content-Type"] = "application/json";
    }
    return {
      method: "DELETE",
      headers,
      body: payload,
      signal,
      credentials: "same-origin",
    };
  });
  const data = await parseJsonSafe(resp);
  if (resp.status === 401) {
    notifyUnauthorized();
    throw new ApiError(401, data);
  }
  if (!resp.ok) {
    throw new ApiError(resp.status, data);
  }
  return (data ?? {}) as T;
}

export async function apiBinary<T>(path: string, buffer: ArrayBuffer | Blob): Promise<T> {
  const resp = await fetchWithLoopbackRecovery(path, () => ({
    method: "POST",
    headers: authHeaders({
      Accept: "application/json",
      "Content-Type": "application/octet-stream",
      "X-Locket-Admin": "1",
    }),
    body: buffer,
    credentials: "same-origin",
  }));
  const data = await parseJsonSafe(resp);
  if (resp.status === 401) {
    notifyUnauthorized();
    throw new ApiError(401, data);
  }
  if (!resp.ok) {
    throw new ApiError(resp.status, data);
  }
  return (data ?? {}) as T;
}

async function fetchAudioBlobUrl(path: string, signal?: AbortSignal): Promise<string> {
  const resp = await fetchWithLoopbackRecovery(path, () => ({
    method: "GET",
    headers: authHeaders(),
    credentials: "same-origin",
    signal,
  }));
  if (resp.status === 401) {
    notifyUnauthorized();
    throw new ApiError(401, await parseJsonSafe(resp));
  }
  if (!resp.ok) {
    throw new ApiError(resp.status, await parseJsonSafe(resp));
  }
  const blob = await resp.blob();
  return URL.createObjectURL(blob);
}

export async function apiAudioBlobUrl(segmentId: string, signal?: AbortSignal): Promise<string> {
  return fetchAudioBlobUrl(`/api/admin/audio/${encodeURIComponent(segmentId)}`, signal);
}

export async function apiVoiceRecordingBlobUrl(audioId: number, signal?: AbortSignal): Promise<string> {
  return fetchAudioBlobUrl(`/api/admin/voice/recording/${encodeURIComponent(String(audioId))}`, signal);
}

export async function archiveRequest<T>(
  action: "export" | "import",
  params: Record<string, string>,
  file?: File | Blob,
): Promise<T> {
  const qs = new URLSearchParams(params).toString();
  const resp = await fetchWithLoopbackRecovery(`/api/admin/archive/${action}?${qs}`, () => {
    const headers = authHeaders({ "X-Locket-Admin": "1" });
    const init: RequestInit = {
      headers,
      credentials: "same-origin",
    };
    if (file) {
      headers["Content-Type"] = "application/octet-stream";
      init.method = "POST";
      init.body = file;
    } else {
      init.method = "GET";
    }
    return init;
  });
  if (resp.status === 401) {
    notifyUnauthorized();
    throw new ApiError(401, await parseJsonSafe(resp));
  }
  if (resp.ok && action === "export") {
    return (await resp.blob()) as unknown as T;
  }
  const data = await parseJsonSafe(resp);
  if (!resp.ok) {
    throw new ApiError(resp.status, data);
  }
  return (data ?? {}) as T;
}

export async function apiIngestFile(file: File): Promise<IngestResult> {
  const qs = new URLSearchParams({ filename: file.name }).toString();
  return apiBinary<IngestResult>(`/api/admin/ingest?${qs}`, file);
}

export async function apiDownloadBlob(path: string, signal?: AbortSignal): Promise<Blob> {
  const resp = await fetchWithLoopbackRecovery(path, () => ({
    method: "GET",
    signal,
    headers: authHeaders(),
    credentials: "same-origin",
  }));
  if (resp.status === 401) {
    notifyUnauthorized();
    throw new ApiError(401, await parseJsonSafe(resp));
  }
  if (!resp.ok) {
    throw new ApiError(resp.status, await parseJsonSafe(resp));
  }
  return resp.blob();
}

export async function apiPostStream<T = Record<string, unknown>>(
  path: string,
  body: unknown,
  onEvent: (event: T) => void,
  signal?: AbortSignal,
): Promise<void> {
  const payload = JSON.stringify(body);
  const resp = await fetchWithLoopbackRecovery(path, () => ({
    method: "POST",
    signal,
    headers: authHeaders({
      Accept: "text/event-stream",
      "Content-Type": "application/json",
      "X-Locket-Admin": "1",
    }),
    body: payload,
    credentials: "same-origin",
  }));
  if (resp.status === 401) {
    notifyUnauthorized();
    throw new ApiError(401, await parseJsonSafe(resp));
  }
  if (!resp.ok) {
    throw new ApiError(resp.status, await parseJsonSafe(resp));
  }
  const reader = resp.body?.getReader();
  if (!reader) return;
  const decoder = new TextDecoder("utf-8");
  let buffer = "";
  const emitFrames = (flush: boolean) => {
    let idx = buffer.indexOf("\n\n");
    while (idx !== -1) {
      const frame = buffer.slice(0, idx);
      buffer = buffer.slice(idx + 2);
      const dataLines: string[] = [];
      for (const line of frame.split("\n")) {
        if (!line.startsWith("data:")) continue;
        dataLines.push(line.slice(5).replace(/^ /, ""));
      }
      const raw = dataLines.join("\n").trim();
      if (raw) {
        try {
          onEvent(JSON.parse(raw) as T);
        } catch {
          // Ignore malformed SSE frame
        }
      }
      idx = buffer.indexOf("\n\n");
    }
    if (flush && buffer.trim()) {
      const dataLines: string[] = [];
      for (const line of buffer.split("\n")) {
        if (!line.startsWith("data:")) continue;
        dataLines.push(line.slice(5).replace(/^ /, ""));
      }
      buffer = "";
      const raw = dataLines.join("\n").trim();
      if (raw) {
        try {
          onEvent(JSON.parse(raw) as T);
        } catch {
          // Ignore malformed SSE frame
        }
      }
    }
  };
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) {
        buffer += decoder.decode().replace(/\r\n/g, "\n");
        emitFrames(true);
        break;
      }
      buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
      emitFrames(false);
    }
  } finally {
    await reader.cancel().catch(() => {});
  }
}

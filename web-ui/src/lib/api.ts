import type { IngestResult } from "./types";

export const ADMIN_TOKEN_KEY = "locket-admin-token";

export class ApiError extends Error {
  status: number;
  body: Record<string, unknown>;

  constructor(status: number, body: Record<string, unknown> | null) {
    const msg =
      (body && typeof body.error === "string" && body.error) ||
      (body && typeof body.detail === "string" && body.detail) ||
      `HTTP ${status}`;
    super(msg);
    this.name = "ApiError";
    this.status = status;
    this.body = body ?? {};
  }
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
    return sessionStorage.getItem(ADMIN_TOKEN_KEY) || "";
  } catch {
    return "";
  }
}

export function setAdminToken(token: string): void {
  try {
    const trimmed = token.trim();
    if (trimmed) {
      sessionStorage.setItem(ADMIN_TOKEN_KEY, trimmed);
    } else {
      sessionStorage.removeItem(ADMIN_TOKEN_KEY);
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
}

export function authHeaders(extra?: Record<string, string>): Record<string, string> {
  const headers: Record<string, string> = { ...(extra ?? {}) };
  const token = getAdminToken();
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  return headers;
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
  const resp = await fetch(path, {
    method: "GET",
    signal,
    headers: authHeaders({ Accept: "application/json" }),
    credentials: "same-origin",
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

export async function apiPost<T>(path: string, body: unknown = {}): Promise<T> {
  const resp = await fetch(path, {
    method: "POST",
    headers: authHeaders({
      Accept: "application/json",
      "Content-Type": "application/json",
      "X-Locket-Admin": "1",
    }),
    body: JSON.stringify(body),
    credentials: "same-origin",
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
  const resp = await fetch(path, {
    method: "POST",
    headers: authHeaders({
      Accept: "application/json",
      "Content-Type": "application/octet-stream",
      "X-Locket-Admin": "1",
    }),
    body: buffer,
    credentials: "same-origin",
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

export async function apiAudioBlobUrl(segmentId: string, signal?: AbortSignal): Promise<string> {
  const resp = await fetch(`/api/admin/audio/${encodeURIComponent(segmentId)}`, {
    method: "GET",
    headers: authHeaders(),
    credentials: "same-origin",
    signal,
  });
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

export async function archiveRequest<T>(
  action: "export" | "import",
  params: Record<string, string>,
  file?: File | Blob,
): Promise<T> {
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
  const qs = new URLSearchParams(params).toString();
  const resp = await fetch(`/api/admin/archive/${action}?${qs}`, init);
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

import { ERROR_CODES } from "../i18n/backend";
import { acceptLanguage, detectLang } from "../lib/lang";
import type { RecordingClip } from "./recordingQueue";

const RECORDINGS = "/api/recordings";

export class RecordingError extends Error {
  constructor(readonly code: string, readonly status = 0) {
    // 说明文字与桌面端、管理后台共用同一份错误码文案(需求 28.5)。
    super(ERROR_CODES[code]?.zh || ERROR_CODES.recording_unavailable.zh);
  }
}

async function request(path: string, token: string, signal: AbortSignal, clip?: RecordingClip) {
  const headers: Record<string, string> = {
    Authorization: `Bearer ${token}`,
    "Accept-Language": acceptLanguage(detectLang()),
  };
  if (clip) {
    headers["Content-Type"] = "application/octet-stream";
    headers["Recording-Id"] = clip.id;
    headers["Recorded-At-Ms"] = String(clip.at);
  }
  let response: Response;
  try {
    response = await fetch(path, {
      method: clip ? "POST" : "GET",
      body: clip?.pcm,
      headers,
      signal: AbortSignal.any([signal, AbortSignal.timeout(clip ? 30_000 : 5000)]),
      cache: "no-store",
      redirect: "error",
      credentials: "omit",
    });
  } catch {
    throw new RecordingError("recording_unavailable");
  }
  if (!response.ok) {
    const fallback: Record<number, string> = {
      400: "invalid_recording",
      401: "recording_unauthorized",
      403: "recording_forbidden",
      404: "unsupported",
      409: "recording_conflict",
      413: "recording_too_large",
      503: clip ? "recording_unavailable" : "recording_paused",
    };
    throw new RecordingError(response.headers.get("X-Locket-Error") || fallback[response.status]
      || "recording_unavailable", response.status);
  }
  return response;
}

export async function checkRecording(token: string, signal: AbortSignal, capturing = false): Promise<string> {
  const response = await request(`${RECORDINGS}/status?client=phone&capture=${capturing ? "on" : "off"}`, token, signal);
  const status = await response.json().catch(() => null);
  if (status?.ready !== true || typeof status.source_name !== "string") {
    throw new RecordingError("unsupported");
  }
  return status.source_name;
}

export async function uploadRecording(token: string, signal: AbortSignal, clip: RecordingClip): Promise<void> {
  const response = await request(`${RECORDINGS}?client=phone`, token, signal, clip);
  if (response.status !== 204) throw new RecordingError("recording_unavailable");
}

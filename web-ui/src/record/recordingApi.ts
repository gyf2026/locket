import type { RecordingClip } from "./recordingQueue";

const RECORDINGS = "/api/recordings";

const messages: Record<string, string> = {
  recording_unauthorized: "录音授权已失效，请重新配对。",
  recording_forbidden: "当前令牌没有录音权限，请重新配对。",
  recording_paused: "服务端已暂停接收，请在控制台恢复。",
  recording_disabled: "服务端已关闭录音接入，请在控制台开启。",
  recording_unavailable: "暂时无法连接录音服务，将自动重试。",
  invalid_recording: "录音片段格式或时间无效。",
  recording_too_large: "录音片段超过大小限制。",
  recording_conflict: "录音片段编号冲突。",
  unsupported: "当前服务版本不支持手机录音补传，请更新后端。",
};

export class RecordingError extends Error {
  constructor(readonly code: string, readonly status = 0) {
    super(messages[code] || messages.recording_unavailable);
  }
}

async function request(path: string, token: string, signal: AbortSignal, clip?: RecordingClip) {
  const headers: Record<string, string> = { Authorization: `Bearer ${token}` };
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

import { useEffect, useRef, useState } from "react";
import { checkRecording, RecordingError, uploadRecording } from "./recordingApi";
import { hex, openRecordingQueue, PCM_BYTES_PER_SECOND } from "./recordingQueue";

const CLIP_BYTES = 5 * PCM_BYTES_PER_SECOND;
const POLL_MS = 3000;

type Phase = "idle" | "starting" | "recording" | "paused";
type Queue = Awaited<ReturnType<typeof openRecordingQueue>>;

interface Session {
  token: string;
  abort: AbortController;
  queue?: Queue;
  context?: AudioContext;
  stream?: MediaStream;
  node?: AudioWorkletNode;
  wakeLock?: WakeLockSentinel;
  parts: ArrayBuffer[];
  bytes: number;
  at: number;
  totalBytes: number;
  writes: Promise<void>;
  phase: Phase;
  ready: boolean;
  blocked: boolean;
  checking: boolean;
  captureReported: boolean;
  uploading: boolean;
}

function isStorageError(error: unknown): boolean {
  return error instanceof DOMException && ["QuotaExceededError", "InvalidStateError", "UnknownError"].includes(error.name);
}

export function usePhoneRecorder() {
  const sessionRef = useRef<Session | null>(null);
  const levelRef = useRef(0);
  const lastSecondsRef = useRef(0);
  const [phase, setPhase] = useState<Phase>("idle");
  const [source, setSource] = useState("");
  const [seconds, setSeconds] = useState(0);
  const [lostSeconds, setLostSeconds] = useState(0);
  const [failedClips, setFailedClips] = useState<Awaited<ReturnType<Queue["failed"]>>>([]);
  const [pending, setPending] = useState(0);
  const [uploading, setUploading] = useState(false);
  const [remoteError, setRemoteError] = useState<RecordingError | null>(null);
  const [notice, setNotice] = useState("");
  const [wakeLockActive, setWakeLockActive] = useState(false);

  function current(session: Session) {
    return sessionRef.current === session;
  }

  function changePhase(session: Session, next: Phase) {
    session.phase = next;
    if (current(session)) setPhase(next);
  }

  function closeMic(session: Session) {
    session.node?.port.close();
    session.node?.disconnect();
    session.node = undefined;
    session.stream?.getTracks().forEach((track) => track.stop());
    session.stream = undefined;
    void session.context?.close().catch(() => {});
    session.context = undefined;
    void session.wakeLock?.release().catch(() => {});
    session.wakeLock = undefined;
    if (current(session)) {
      levelRef.current = 0;
      setWakeLockActive(false);
    }
  }

  async function wake(session: Session) {
    if (!navigator.wakeLock || session.wakeLock) return;
    try {
      const lock = await navigator.wakeLock.request("screen");
      if (!current(session) || session.phase !== "recording" || session.wakeLock) {
        await lock.release();
        return;
      }
      session.wakeLock = lock;
      setWakeLockActive(true);
      lock.addEventListener("release", () => {
        if (session.wakeLock !== lock) return;
        session.wakeLock = undefined;
        if (current(session)) setWakeLockActive(false);
      });
    } catch {
      // Wake lock is optional.
    }
  }

  function saveClip(session: Session) {
    if (!session.bytes || !session.queue) return;
    const pcm = new Uint8Array(session.bytes);
    let offset = 0;
    for (const part of session.parts) {
      pcm.set(new Uint8Array(part), offset);
      offset += part.byteLength;
    }
    const clip = { id: hex(crypto.getRandomValues(new Uint8Array(12))), at: session.at, pcm: pcm.buffer };
    const queue = session.queue;
    session.parts = [];
    session.bytes = 0;
    session.writes = session.writes.then(async () => {
      const added = await queue.add(clip);
      if (!current(session)) return;
      if (!added) {
        stopForStorage(session, "录音缓存已满，麦克风已关闭。补传完成后可继续录音。", pcm.byteLength);
        return;
      }
      const count = await queue.count();
      if (!current(session)) return;
      setPending(count);
      void drain(session);
    }).catch(() => stopForStorage(session, "无法保存本机录音，麦克风已关闭。", pcm.byteLength));
  }

  function stopMic(session: Session, next: Phase) {
    changePhase(session, next);
    closeMic(session);
    saveClip(session);
  }

  function stopForStorage(session: Session, message: string, missing: number) {
    if (!current(session)) return;
    setNotice(message);
    const lost = (missing + session.bytes) / PCM_BYTES_PER_SECOND;
    setLostSeconds((previous) => previous + lost);
    session.parts = [];
    session.bytes = 0;
    changePhase(session, "paused");
    closeMic(session);
  }

  async function openMic(session: Session) {
    const context = new AudioContext();
    session.context = context;
    void context.resume().catch(() => {});
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    if (!current(session) || session.context !== context) {
      stream.getTracks().forEach((track) => track.stop());
      throw new DOMException("Capture stopped", "AbortError");
    }
    session.stream = stream;
    await context.audioWorklet.addModule("/web/pcm-worklet.js");
    if (!current(session) || session.context !== context) throw new DOMException("Capture stopped", "AbortError");
    const node = new AudioWorkletNode(context, "pcm-downsampler", { numberOfOutputs: 0 });
    session.node = node;
    node.port.onmessage = (event: MessageEvent<{ pcm: ArrayBuffer; peak: number }>) => {
      if (!current(session) || session.phase !== "recording") return;
      const { pcm, peak } = event.data;
      if (!session.bytes) session.at = Date.now() - Math.round(pcm.byteLength * 1000 / PCM_BYTES_PER_SECOND);
      session.parts.push(pcm);
      session.bytes += pcm.byteLength;
      session.totalBytes += pcm.byteLength;
      levelRef.current = peak;
      const nextSeconds = Math.floor(session.totalBytes / PCM_BYTES_PER_SECOND);
      if (nextSeconds !== lastSecondsRef.current) {
        lastSecondsRef.current = nextSeconds;
        setSeconds(nextSeconds);
      }
      if (session.bytes >= CLIP_BYTES) saveClip(session);
    };
    context.createMediaStreamSource(stream).connect(node);
    stream.getAudioTracks()[0]?.addEventListener("ended", () => {
      if (!current(session) || session.stream !== stream) return;
      stopMic(session, "paused");
      setNotice("麦克风连接中断，请继续录音。");
    }, { once: true });
  }

  function disconnect(session: Session, error: RecordingError) {
    session.ready = false;
    if (!current(session)) return;
    setRemoteError(error);
    if ([401, 403].includes(error.status) || error.code === "unsupported") {
      session.blocked = true;
      stopMic(session, "idle");
    } else if (error.code === "recording_paused" || error.code === "recording_disabled") {
      if (session.context) stopMic(session, "paused");
    }
  }

  async function refreshClips(session: Session, queue: Queue) {
    const [count, failed] = await Promise.all([queue.count(), queue.failed()]);
    if (current(session)) {
      setPending(count);
      setFailedClips(failed);
    }
  }

  async function manageClip(id: string, action: "download" | "retry" | "delete") {
    const session = sessionRef.current;
    if (!session?.queue) return;
    try {
      if (action === "download") return await session.queue.download(id);
      if (action === "delete") await session.queue.remove(id, true);
      else await session.queue.move(id);
      await refreshClips(session, session.queue);
      if (action === "retry") void drain(session);
    } catch {
      if (current(session)) setNotice("无法读取本机录音缓存。");
    }
  }

  async function drain(session: Session) {
    const queue = session.queue;
    if (!queue || !session.ready || session.uploading || !current(session)) return;
    session.uploading = true;
    try {
      let clip = await queue.first();
      if (clip && current(session)) setUploading(true);
      while (clip && current(session) && session.ready) {
        try {
          await uploadRecording(session.token, session.abort.signal, clip);
        } catch (error) {
          if (!current(session)) break;
          if (!(error instanceof RecordingError) || ![400, 409, 413].includes(error.status)) {
            if (error instanceof RecordingError) disconnect(session, error);
            break;
          }
          await queue.move(clip.id, error.status);
          await refreshClips(session, queue);
          clip = await queue.first();
          continue;
        }
        await queue.remove(clip.id);
        if (current(session)) setPending(await queue.count());
        clip = await queue.first();
      }
    } catch {
      stopForStorage(session, "无法读取本机录音缓存，麦克风已关闭。", 0);
    } finally {
      session.uploading = false;
      if (current(session)) setUploading(false);
    }
  }

  async function poll(session: Session) {
    if (session.checking || session.blocked || !session.queue || !current(session)) return;
    session.checking = true;
    try {
      if (session.phase === "idle" && !session.captureReported && await session.queue.count() === 0) return;
      if (!current(session)) return;
      const capturing = session.phase === "recording";
      const name = await checkRecording(session.token, session.abort.signal, capturing);
      session.captureReported = capturing;
      if (!current(session)) return;
      session.ready = true;
      setRemoteError(null);
      setSource(name);
      void drain(session);
    } catch (error) {
      if (error instanceof RecordingError) disconnect(session, error);
      else stopForStorage(session, "无法读取本机录音缓存，麦克风已关闭。", 0);
    } finally {
      session.checking = false;
    }
  }

  function dispose() {
    const session = sessionRef.current;
    if (!session) return;
    sessionRef.current = null;
    levelRef.current = 0;
    lastSecondsRef.current = 0;
    session.abort.abort();
    closeMic(session);
    saveClip(session);
    void session.writes.finally(() => session.queue?.close());
  }

  async function begin(rawToken: string, capture: boolean) {
    const token = rawToken.trim();
    if (!token) {
      setNotice("请使用控制台生成的手机录音配对链接或填写令牌。");
      return;
    }
    dispose();
    const session: Session = {
      token, abort: new AbortController(), parts: [], bytes: 0, at: 0, totalBytes: 0, writes: Promise.resolve(),
      phase: "starting", ready: false, blocked: false, checking: true, captureReported: false, uploading: false,
    };
    sessionRef.current = session;
    changePhase(session, "starting");
    setNotice("");
    setRemoteError(null);
    setSource("");
    setPending(0);
    setFailedClips([]);
    setUploading(false);
    setWakeLockActive(false);
    if (capture) {
      lastSecondsRef.current = 0;
      setSeconds(0);
      setLostSeconds(0);
    }
    const mic = capture ? openMic(session).then(() => null, (error: unknown) => error) : Promise.resolve(null);
    try {
      const queue = await openRecordingQueue(token);
      if (!current(session)) {
        queue.close();
        return;
      }
      session.queue = queue;
      await refreshClips(session, queue);
      const name = await checkRecording(token, session.abort.signal);
      if (!current(session)) return;
      session.ready = true;
      setSource(name);
      void drain(session);
      const micError = await mic;
      if (!current(session)) return;
      if (session.phase !== "starting") return;
      if (micError) throw micError;
      changePhase(session, capture ? "recording" : "idle");
      if (capture) void wake(session);
    } catch (error) {
      if (!current(session)) return;
      if (error instanceof RecordingError) disconnect(session, error);
      if (session.phase === "starting") stopMic(session, "idle");
      if (!(error instanceof RecordingError)) {
        setNotice(error instanceof DOMException && error.name === "NotAllowedError"
          ? "没有麦克风权限,请在浏览器设置里允许。"
          : !session.queue || isStorageError(error) ? "无法打开本机录音缓存。" : "无法打开麦克风，请检查浏览器权限。");
      }
    } finally {
      session.checking = false;
    }
  }

  function pause() {
    const session = sessionRef.current;
    if (session?.phase === "recording") stopMic(session, "paused");
  }

  async function resume() {
    const session = sessionRef.current;
    if (session?.phase !== "paused" || !session.ready) return;
    changePhase(session, "starting");
    setNotice("");
    try {
      await openMic(session);
      if (!current(session) || !session.context) return;
      changePhase(session, "recording");
      void wake(session);
    } catch {
      if (!current(session)) return;
      stopMic(session, "paused");
      setNotice("无法打开麦克风，请检查浏览器权限。");
    }
  }

  function stop() {
    const session = sessionRef.current;
    if (!session) return;
    stopMic(session, "idle");
    void poll(session);
  }

  useEffect(() => {
    const refresh = () => {
      const session = sessionRef.current;
      if (!session || document.visibilityState === "hidden") return;
      void poll(session);
    };
    const timer = window.setInterval(refresh, POLL_MS);
    const onVisible = () => {
      const session = sessionRef.current;
      if (document.visibilityState !== "visible" || !session) return;
      refresh();
      if (session.phase === "recording") void wake(session);
    };
    window.addEventListener("online", refresh);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("online", refresh);
      document.removeEventListener("visibilitychange", onVisible);
      dispose();
    };
  }, []);

  return {
    phase, source, levelRef, seconds, lostSeconds, pending, uploading, remoteError, notice, wakeLockActive,
    begin, pause, resume, stop, failedClips, manageClip,
  };
}

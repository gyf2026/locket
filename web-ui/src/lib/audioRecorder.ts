export type PcmTickCallback = (elapsedSeconds: number, peak: number) => void;

export async function recordPcm(
  seconds: number,
  onTick?: PcmTickCallback,
  signal?: AbortSignal,
  unsupportedMessage = "Browser recording requires a secure context (http://localhost or HTTPS).",
): Promise<ArrayBuffer> {
  if (!window.isSecureContext || !navigator.mediaDevices || !window.AudioWorkletNode) {
    throw new Error(unsupportedMessage);
  }
  if (signal?.aborted) {
    throw new DOMException("Aborted", "AbortError");
  }

  const ctx = new AudioContext();
  ctx.resume().catch(() => {});
  let stream: MediaStream | undefined;
  const chunks: Int16Array[] = [];
  let finished = false;
  let resolveDone!: () => void;
  const done = new Promise<void>((resolve) => {
    resolveDone = resolve;
  });

  const finish = () => {
    if (finished) return;
    finished = true;
    resolveDone();
  };

  let timer: number | null = null;
  const onAbort = () => {
    stream?.getTracks().forEach((track) => track.stop());
    finish();
  };
  signal?.addEventListener("abort", onAbort, { once: true });

  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        echoCancellation: false,
        noiseSuppression: false,
        autoGainControl: true,
      },
    });
    if (signal?.aborted) throw new DOMException("Aborted", "AbortError");
    await ctx.audioWorklet.addModule("/web/pcm-worklet.js");
    if (signal?.aborted) throw new DOMException("Aborted", "AbortError");
    const node = new AudioWorkletNode(ctx, "pcm-downsampler");
    node.port.onmessage = (event: MessageEvent<{ pcm: ArrayBuffer; peak: number }>) => {
      chunks.push(new Int16Array(event.data.pcm));
      onTick?.(chunks.length / 10, event.data.peak);
    };
    ctx.createMediaStreamSource(stream).connect(node);
    timer = window.setTimeout(finish, seconds * 1000);
    await done;
  } finally {
    if (timer !== null) window.clearTimeout(timer);
    signal?.removeEventListener("abort", onAbort);
    stream?.getTracks().forEach((track) => track.stop());
    await ctx.close().catch(() => {});
  }

  const total = chunks.reduce((acc, c) => acc + c.length, 0);
  const pcm = new Int16Array(total);
  let offset = 0;
  for (const c of chunks) {
    pcm.set(c, offset);
    offset += c.length;
  }
  return pcm.buffer;
}

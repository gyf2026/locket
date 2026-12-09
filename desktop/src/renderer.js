"use strict";

const ui = Object.fromEntries([...document.querySelectorAll("[id]")].map(node => [node.id, node]));
const api = window.locket;
const labels = Array.from(document.querySelectorAll("[data-i18n]"), node => [node, node.textContent]);
const languageKey = "locket-recorder-language";
const preferredLanguage = localStorage.getItem(languageKey);
let language = ["zh", "en"].includes(preferredLanguage) ? preferredLanguage
  : navigator.language.toLowerCase().startsWith("zh") ? "zh" : "en";
const t = text => translateRecorder(text, language);
const pairPlaceholder = ui["pair-url"].placeholder;
const consoleTip = ui["console-tip"].textContent;
let errorMessage = "";
let tokenCopied = false;
let current;
let busy = false;
let reauthorizing = false;
let connecting = false;
let localInstallPrompt = null;
let localProtectedConsoleUrl = "";
let progressMessage = "";
let capture;
let packets = [];
let startedAt = 0;
let recordingId;
let pendingWrite = Promise.resolve();
let writeError;
let stopping;
let locallyPaused = false;
let starting;
let voicePanelOpen = false;
let voiceRecording = false;
let voiceBusy = false;
let voiceElapsedS = 0;
let voiceDoneResult = null;
let voiceSession = null;
let voiceSampleText = "";
let clientUpdateInfo = null;
let clientUpdateStatusText = "";
let clientUpdateBusy = false;
let clientUpdateFailed = false;
let clientUpdateScriptCopied = false;
let backendUpdateInfo = null;
let backendUpdateStatusText = "";
let backendUpdateBusy = false;
let backendPollTimer = null;
let backendRestartPreviousVersion = "";
let backendPollStartedAt = 0;
const BACKEND_POLL_TIMEOUT_MS = 180_000;
// 在线 30 秒一段、离线 60 秒一段:离线时没必要切那么碎,在线时让记忆延迟别超过半分钟。
const CLIP_PACKETS_ONLINE = 300;
const CLIP_PACKETS_OFFLINE = 600;
const CHECKPOINT_PACKETS = 20;
const OFFLINE_MINUTES_KEY = "locket-offline-minutes";
const OFFLINE_MINUTES_CHOICES = ["15", "60", "180"];
const VOICE_MAX_S = 25;
const clipNow = createClipClock(() => Date.now(), () => performance.now());
let offlineMinutes = OFFLINE_MINUTES_CHOICES.includes(localStorage.getItem(OFFLINE_MINUTES_KEY))
  ? localStorage.getItem(OFFLINE_MINUTES_KEY)
  : "60";

function queueFull() {
  const { pendingBytes = 0, maxBytes = 0 } = current?.upload || {};
  return Boolean(maxBytes) && pendingBytes >= maxBytes;
}

function viaLabel(config) {
  const via = config?.via || (config?.mode === "local" ? "local" : "remote");
  if (via === "local") return t("本机");
  if (via === "lan") return t("局域网");
  if (via === "tailscale") return "Tailscale";
  if (via === "public" || via === "custom") return t("公网");
  return t("远程服务");
}

function message(text) {
  errorMessage = text;
  ui.error.hidden = !text;
  ui.error.textContent = t(text);
}

function applyLanguage() {
  document.documentElement.lang = language === "zh" ? "zh-CN" : "en";
  document.title = t("Locket 录音客户端");
  ui.language.textContent = language === "zh" ? "English" : "中文";
  ui.language.title = t("切换语言");
  ui.language.lang = language === "zh" ? "en" : "zh-CN";
  for (const [node, label] of labels) node.textContent = t(label);
  ui["pair-url"].placeholder = t(pairPlaceholder);
  void api.setLanguage?.(language)?.catch?.(() => {});
  message(errorMessage);
  render();
}

function render(status = current) {
  current = status;
  const config = current?.config;
  const isVoiceActive = voiceRecording || voiceBusy;
  const showSetup = !config || reauthorizing;

  ui.reauth.hidden = !config;
  ui.reauth.disabled = busy || Boolean(capture) || isVoiceActive;
  ui["connected-panel"].hidden = showSetup;
  ui["setup-panel"].hidden = !showSetup;
  ui["cancel-reauth"].hidden = !config || !reauthorizing;
  ui["cancel-reauth"].disabled = busy;

  const isConnected = Boolean(current?.connected);
  const canOpenConsole = Boolean(config?.console && (isConnected || current?.paused));
  ui["status-pill"].textContent = t(connecting && !isConnected ? "正在连接…" : isConnected ? "已连接" : "未连接");
  ui["status-pill"].className = `status-pill ${isConnected ? "is-connected" : "is-disconnected"}`;
  ui["server-summary"].textContent = config ? `${viaLabel(config)} · ${config.server}` : "";
  const detail = !isConnected ? (current?.connectionDetail || "") : "";
  ui["connection-detail"].hidden = !detail;
  ui["connection-detail"].textContent = t(detail);

  const setupDisabled = busy || Boolean(capture) || isVoiceActive;
  ui["use-local"].disabled = setupDisabled;
  ui["open-local-console"].disabled = setupDisabled;
  ui["install-confirm-yes"].disabled = setupDisabled;
  ui["install-confirm-no"].disabled = setupDisabled;
  ui["pair-url"].disabled = ui["pair-submit"].disabled = setupDisabled;

  ui["install-confirm"].hidden = !localInstallPrompt;
  ui["install-target-dir"].hidden = !localInstallPrompt?.targetDir;
  ui["install-target-dir"].textContent = localInstallPrompt?.targetDir
    ? t(`安装目录：${localInstallPrompt.targetDir}`)
    : "";
  ui["local-protected-hint"].hidden = !localProtectedConsoleUrl;
  ui["local-protected-text"].textContent = localProtectedConsoleUrl
    ? t(`本机服务已开启令牌保护，请前往控制台（${localProtectedConsoleUrl}）生成一次性配对链接并粘贴到下方。`)
    : "";
  ui["local-progress"].hidden = !(showSetup && progressMessage);
  ui["local-progress"].textContent = progressMessage ? t(progressMessage) : "";

  ui.record.disabled = busy || (!capture && !isConnected) || isVoiceActive || (!capture && queueFull());
  ui.record.textContent = t(capture ? "暂停录音" : locallyPaused ? "继续录音" : "开始录音并上传");
  ui.record.setAttribute("aria-pressed", String(Boolean(capture)));
  ui["recording-status"].textContent = t(capture
    ? isConnected ? "正在录音" : "正在本机录音并缓存"
    : "麦克风已关闭");

  ui["voice-open"].disabled = !isConnected || busy || isVoiceActive;
  ui["voice-panel"].hidden = !voicePanelOpen;
  ui["voice-live-badge"].hidden = !voiceRecording;
  ui["voice-elapsed"].textContent = voiceBusy
    ? t("正在上传声纹录音…")
    : voiceRecording
      ? t(`已录制 ${voiceElapsedS} 秒`)
      : "";
  ui["voice-peak"].value = voiceSession ? voiceSession.peak : 0;
  ui["voice-sample-text"].textContent = voiceSampleText || t("正在获取朗读文本…");
  const sampleTranslation = voiceSampleText ? t(voiceSampleText) : "";
  ui["voice-sample-translation"].hidden = language !== "en" || !sampleTranslation || sampleTranslation === voiceSampleText;
  ui["voice-sample-translation"].textContent = sampleTranslation;
  ui["voice-start"].hidden = voiceRecording;
  ui["voice-start"].disabled = busy || voiceBusy || !isConnected || !voiceSampleText;
  ui["voice-stop"].hidden = !voiceRecording;
  ui["voice-stop"].disabled = voiceBusy;
  ui["voice-cancel"].hidden = !voiceRecording;
  ui["voice-cancel"].disabled = voiceBusy;
  ui["voice-close"].hidden = voiceRecording;
  ui["voice-close"].disabled = voiceBusy;
  ui["voice-done"].hidden = !voiceDoneResult;
  ui["voice-open-console"].hidden = !voiceDoneResult || !config?.console;
  ui["voice-open-console"].disabled = busy || !canOpenConsole || voiceBusy;

  ui.admin.disabled = busy || !canOpenConsole;
  ui["console-tip"].hidden = ui["copy-token"].hidden = !config?.needsConsoleToken;
  ui["console-tip"].textContent = t(tokenCopied ? "令牌已复制，请粘贴到网页控制台的登录框。" : consoleTip);
  const { pending, failed, uploading, error, pendingBytes = 0, maxBytes = 0 } = current?.upload || {};
  const percent = maxBytes ? Math.floor((pendingBytes / maxBytes) * 100) : 0;
  ui["open-failed-recordings"].hidden = !failed;
  ui.retry.disabled = busy || !isConnected || !pending || uploading || isVoiceActive;
  ui.queue.textContent = [pending ? `待上传 ${pending} 段` : "", failed ? `上传失败 ${failed} 段（原件已保留）` : "", uploading && pending ? "正在补传录音" : "",
    queueFull() ? "待上传录音已满，请恢复连接后再录音。" : percent >= 80 ? `离线缓存已用 ${percent}%` : "", error].filter(Boolean).map(t).join(" · ");
  ui["offline-minutes"].value = offlineMinutes;

  const appVer = current?.appVersion || "—";
  ui["client-version-label"].textContent = t(`客户端 v${appVer}`);
  ui["check-client-update"].disabled = busy || clientUpdateBusy || backendUpdateBusy;
  const showClientApply = Boolean(clientUpdateInfo?.available && clientUpdateInfo?.canAutoUpdate);
  const showClientManual = Boolean(clientUpdateInfo?.available && !clientUpdateInfo?.canAutoUpdate && clientUpdateInfo?.releaseUrl);
  ui["apply-client-update"].hidden = !showClientApply;
  ui["apply-client-update"].disabled = busy || clientUpdateBusy || backendUpdateBusy || Boolean(capture) || isVoiceActive;
  ui["apply-client-update"].textContent = clientUpdateInfo?.latestVersion
    ? t(`更新客户端到 v${clientUpdateInfo.latestVersion}`)
    : t("更新客户端");
  ui["open-client-release"].hidden = !showClientManual;
  ui["open-client-release"].disabled = busy || clientUpdateBusy;
  ui["client-update-status"].hidden = !clientUpdateStatusText;
  ui["client-update-status"].textContent = clientUpdateStatusText ? t(clientUpdateStatusText) : "";
  const updateScript = current?.clientUpdateScript;
  ui["client-update-fallback"].hidden = !clientUpdateFailed || !updateScript;
  if (updateScript) {
    ui["client-update-script-hint"].textContent = t(updateScript.url.endsWith(".ps1")
      ? "客户端更新失败。请在 PowerShell 运行官方更新脚本。"
      : "客户端更新失败。请在终端运行官方更新脚本。");
    ui["client-update-script-command"].textContent = updateScript.command;
    ui["copy-client-update-script"].textContent = t(clientUpdateScriptCopied ? "已复制更新命令" : "复制更新命令");
  }

  const canBackendRow = Boolean(config && canOpenConsole);
  ui["backend-update-row"].hidden = !canBackendRow;
  if (canBackendRow) {
    const scopeLabel = config.mode === "local" ? t("本机后端") : t("远程后端");
    const backendVer = backendUpdateInfo?.current_version ? ` v${backendUpdateInfo.current_version}` : "";
    ui["backend-version-label"].textContent = `${scopeLabel}${backendVer}`;
    const backendActive = Boolean(
      backendUpdateBusy
      || backendUpdateInfo?.apply?.state === "running"
      || backendUpdateInfo?.apply?.state === "restarting"
      || backendPollTimer,
    );
    ui["check-backend-update"].disabled = busy || clientUpdateBusy || backendActive;
    const showBackendApply = Boolean(backendUpdateInfo?.available && backendUpdateInfo?.can_auto_update && !backendActive);
    const showBackendRelease = Boolean(backendUpdateInfo?.available && !backendUpdateInfo?.can_auto_update && backendUpdateInfo?.release_url);
    ui["apply-backend-update"].hidden = !showBackendApply;
    ui["apply-backend-update"].disabled = busy || clientUpdateBusy || backendActive;
    ui["apply-backend-update"].textContent = backendUpdateInfo?.latest_version
      ? t(`一键更新后端到 v${backendUpdateInfo.latest_version}`)
      : t("一键更新后端");
    ui["open-backend-release"].hidden = !showBackendRelease;
    ui["open-backend-release"].disabled = busy;
    ui["backend-update-status"].hidden = !backendUpdateStatusText;
    ui["backend-update-status"].textContent = backendUpdateStatusText ? t(backendUpdateStatusText) : "";
  }
}

async function task(action) {
  if (busy) return;
  busy = true;
  message("");
  render();
  try {
    await action();
  } catch (error) {
    progressMessage = "";
    message(error.message.replace(/^Error invoking remote method '[^']+': Error: /, ""));
  } finally {
    busy = false;
    render();
  }
}

function submitClip(final = true) {
  if (!packets.length) return;
  const all = new Uint8Array(packets.reduce((size, data) => size + data.byteLength, 0));
  let offset = 0;
  for (const data of packets) {
    all.set(new Uint8Array(data), offset);
    offset += data.byteLength;
  }
  const at = startedAt;
  const id = recordingId ??= Array.from(crypto.getRandomValues(new Uint8Array(12)),
    byte => byte.toString(16).padStart(2, "0")).join("");
  if (final) {
    packets = [];
    recordingId = undefined;
    startedAt = 0;
  }
  pendingWrite = pendingWrite.then(() => api.enqueue(all.buffer, at, id, final)).catch(error => {
    writeError = error;
    message(error.message.replace(/^Error invoking remote method '[^']+': Error: /, ""));
    if (capture && !stopping) void stop().catch(() => {});
  });
}

function start() {
  if (starting) return starting;
  starting = startCapture().finally(() => { starting = undefined; });
  return starting;
}

async function startCapture() {
  if (stopping) await stopping;
  writeError = undefined;
  await api.setRecording(true);
  locallyPaused = false;
  let stream;
  let context;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1 }, video: false });
    context = new AudioContext({ sampleRate: 16000 });
    await context.audioWorklet.addModule("./pcm.js");
    const node = new AudioWorkletNode(context, "locket-pcm", {
      numberOfInputs: 1, numberOfOutputs: 1, channelCount: 1, channelCountMode: "explicit",
    });
    startedAt = Date.now();
    node.port.onmessage = ({ data }) => {
      if (!capture || !(data instanceof ArrayBuffer)) return;
      if (!packets.length) {
        // 缓存已满就不再开新片段:直接停录,这样不会有录完却写不进去的片段。
        if (queueFull()) { stopWhenBlocked(); return; }
        startedAt = clipNow();
      }
      packets.push(data);
      if (packets.length >= (current?.connected ? CLIP_PACKETS_ONLINE : CLIP_PACKETS_OFFLINE)) submitClip();
      else if (packets.length % CHECKPOINT_PACKETS === 0) submitClip(false);
    };
    const source = context.createMediaStreamSource(stream);
    const mutedOutput = context.createGain();
    mutedOutput.gain.value = 0;
    source.connect(node).connect(mutedOutput).connect(context.destination);
    await context.resume();
    capture = { stream, context, source, node };
    stream.getAudioTracks()[0]?.addEventListener("ended", () => { if (capture) void stop().catch(() => {}); }, { once: true });
  } catch (error) {
    try {
      stream?.getTracks().forEach(track => track.stop());
      await context?.close();
    } finally {
      await api.setRecording(false);
    }
    throw new Error(micErrorText(error));
  }
}

function stop() {
  if (stopping) return stopping;
  if (!capture) return Promise.resolve();
  const { stream, context, source, node } = capture;
  stopping = (async () => {
    try {
      // The worklet sends its partial packet before acknowledging this request.
      const workletFlushed = await new Promise(resolve => {
        const timeout = window.setTimeout(() => resolve(false), 500);
        const receive = ({ data }) => {
          if (data?.type !== "flushed") return;
          window.clearTimeout(timeout);
          resolve(true);
        };
        node.port.addEventListener("message", receive);
        node.port.postMessage("flush");
      });
      submitClip();
      await pendingWrite;
      if (writeError) throw writeError;
      if (!workletFlushed) throw new Error("等待麦克风尾段超时，已保存收到的录音。");
    } finally {
      capture = undefined;
      node.port.close();
      stream.getTracks().forEach(track => track.stop());
      source.disconnect();
      try {
        await context.close();
      } finally {
        await api.setRecording(false);
        render();
      }
    }
  })().finally(() => { stopping = undefined; });
  return stopping;
}

api.onFlush(async id => {
  try {
    if (starting) await starting;
    await stop();
    await api.flushResult(id, null);
  } catch (error) {
    await api.flushResult(id, error.message);
  }
});

async function connect() {
  connecting = true;
  render();
  try {
    render(await api.connect());
  } finally {
    connecting = false;
    render();
  }
}

function measureLevel(buffer) {
  const samples = new Int16Array(buffer);
  if (!samples.length) return 0;
  let sumSquares = 0;
  let maxAbs = 0;
  for (let i = 0; i < samples.length; i += 1) {
    const norm = samples[i] / 32768;
    const abs = norm < 0 ? -norm : norm;
    if (abs > maxAbs) maxAbs = abs;
    sumSquares += norm * norm;
  }
  const rms = Math.sqrt(sumSquares / samples.length);
  return Math.min(1, Math.max(maxAbs * 0.4, rms * 2.5));
}

async function teardownVoiceSession(session) {
  if (!session) return;
  clearInterval(session.timerId);
  session.node.port.onmessage = null;
  session.stream.getTracks().forEach(track => track.stop());
  session.source.disconnect();
  await session.context.close().catch(() => {});
}

async function stopAndUploadVoiceSample() {
  const session = voiceSession;
  if (!session || !voiceRecording || voiceBusy) return;
  voiceRecording = false;
  voiceBusy = true;
  voiceSession = null;
  render();
  try {
    await teardownVoiceSession(session);
    const totalBytes = session.chunks.reduce((sum, buf) => sum + buf.byteLength, 0);
    const combined = new Uint8Array(totalBytes);
    let offset = 0;
    for (const buf of session.chunks) {
      combined.set(new Uint8Array(buf), offset);
      offset += buf.byteLength;
    }
    const res = await api.uploadVoiceSample(combined.buffer);
    voiceDoneResult = res;
    if (res?.resume && !capture) {
      await start();
    }
  } catch (error) {
    const r = await api.setVoiceSampleActive(false).catch(() => null);
    message(error.message.replace(/^Error invoking remote method '[^']+': Error: /, ""));
    if (r?.resume && !capture) {
      await start().catch(() => {});
    }
  } finally {
    voiceBusy = false;
    render();
  }
}

async function cancelVoiceSample(errorMsg = "") {
  const session = voiceSession;
  if (voiceBusy) return;
  voiceRecording = false;
  voiceBusy = true;
  voiceSession = null;
  render();
  try {
    await teardownVoiceSession(session);
    const res = await api.setVoiceSampleActive(false);
    if (errorMsg) message(errorMsg);
    if (res?.resume && !capture) {
      await start();
    }
  } catch (error) {
    progressMessage = "";
    message(error.message.replace(/^Error invoking remote method '[^']+': Error: /, ""));
  } finally {
    voiceBusy = false;
    render();
  }
}

async function startVoiceSample() {
  if (voiceRecording || voiceBusy || busy || !current?.connected) return;
  voiceBusy = true;
  voiceDoneResult = null;
  voiceElapsedS = 0;
  message("");
  render();

  let stream;
  let context;
  try {
    await api.setVoiceSampleActive(true);
    if (capture) {
      await stop();
    }
    stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1 }, video: false });
    context = new AudioContext({ sampleRate: 16000 });
    await context.audioWorklet.addModule("./pcm.js");
    const node = new AudioWorkletNode(context, "locket-pcm", {
      numberOfInputs: 1, numberOfOutputs: 1, channelCount: 1, channelCountMode: "explicit",
    });
    const source = context.createMediaStreamSource(stream);
    const mutedOutput = context.createGain();
    mutedOutput.gain.value = 0;
    source.connect(node).connect(mutedOutput).connect(context.destination);
    await context.resume();

    const session = {
      startedAtMs: Date.now(),
      timerId: 0,
      chunks: [],
      stream,
      context,
      source,
      node,
      peak: 0,
    };
    node.port.onmessage = ({ data }) => {
      if (voiceSession !== session || !voiceRecording) return;
      session.chunks.push(data);
      session.peak = measureLevel(data);
      ui["voice-peak"].value = session.peak;
    };
    session.timerId = setInterval(() => {
      if (voiceSession !== session || !voiceRecording) return;
      const elapsed = Math.floor((Date.now() - session.startedAtMs) / 1000);
      if (elapsed !== voiceElapsedS) {
        voiceElapsedS = elapsed;
        ui["voice-elapsed"].textContent = t(`已录制 ${voiceElapsedS} 秒`);
      }
      if (Date.now() - session.startedAtMs >= VOICE_MAX_S * 1000) {
        void stopAndUploadVoiceSample();
      }
    }, 200);
    stream.getAudioTracks()[0]?.addEventListener("ended", () => {
      if (voiceSession === session && voiceRecording) {
        void cancelVoiceSample("麦克风连接中断");
      }
    }, { once: true });

    voiceSession = session;
    voiceRecording = true;
  } catch (error) {
    stream?.getTracks().forEach(track => track.stop());
    await context?.close().catch(() => {});
    const r = await api.setVoiceSampleActive(false).catch(() => null);
    message(micErrorText(error));
    if (r?.resume && !capture) {
      await start().catch(() => {});
    }
  } finally {
    voiceBusy = false;
    render();
  }
}

ui.language.onclick = () => {
  language = language === "zh" ? "en" : "zh";
  localStorage.setItem(languageKey, language);
  applyLanguage();
};
function stopBackendPolling() {
  if (backendPollTimer) {
    clearTimeout(backendPollTimer);
    backendPollTimer = null;
  }
  backendRestartPreviousVersion = "";
  backendPollStartedAt = 0;
}

function resetBackendUpdateState() {
  stopBackendPolling();
  backendUpdateInfo = null;
  backendUpdateStatusText = "";
  backendUpdateBusy = false;
}

function formatBackendStatus(info) {
  if (!info) return "";
  if (info.check_error) return info.check_error;
  const applyState = info.apply?.state;
  if (applyState === "running") {
    return info.apply?.message || "正在下载并更新后端…";
  }
  if (applyState === "restarting") {
    return "后端正在重启以应用新版本，请稍候…";
  }
  if (applyState === "error") {
    return info.apply?.message || "后端更新失败，已保留原版本。";
  }
  if (info.available && info.latest_version) {
    if (!info.can_auto_update) {
      return info.auto_update_reason || `发现新版本 v${info.latest_version}（当前部署不支持在线更新，请参考发布页升级）`;
    }
    return `发现后端新版本 v${info.latest_version}（当前 v${info.current_version}）`;
  }
  return `后端已是最新版本（v${info.current_version || "?"}）`;
}

function scheduleBackendPoll() {
  if (backendPollTimer) clearTimeout(backendPollTimer);
  if (Date.now() - backendPollStartedAt > BACKEND_POLL_TIMEOUT_MS) {
    stopBackendPolling();
    backendUpdateBusy = false;
    backendUpdateStatusText = "等待后端重启超时，请稍后重新检查后端版本。";
    render();
    return;
  }
  backendPollTimer = setTimeout(() => { void pollBackendUpdate(); }, 3000);
}

async function pollBackendUpdate() {
  try {
    const info = await api.pollBackendUpdate();
    backendUpdateInfo = info;
    const state = info?.apply?.state;
    if (state === "running" || state === "restarting") {
      backendUpdateStatusText = formatBackendStatus(info);
      render();
      scheduleBackendPoll();
      return;
    }
    if (state === "error") {
      stopBackendPolling();
      backendUpdateBusy = false;
      backendUpdateStatusText = formatBackendStatus(info);
      render();
      return;
    }
    if (
      backendRestartPreviousVersion
      && info.current_version
      && info.current_version !== backendRestartPreviousVersion
    ) {
      stopBackendPolling();
      backendUpdateBusy = false;
      backendUpdateStatusText = `后端已成功更新到 v${info.current_version}`;
      render();
      try { await connect(); } catch { /* health check will sync */ }
      return;
    }
    if (backendRestartPreviousVersion && state === "idle") {
      stopBackendPolling();
      backendUpdateBusy = false;
      backendUpdateStatusText = `后端已恢复运行（当前 v${info.current_version}），请检查更新结果。`;
      render();
      return;
    }
    stopBackendPolling();
    backendUpdateBusy = false;
    backendUpdateStatusText = formatBackendStatus(info);
    render();
  } catch {
    backendUpdateStatusText = "后端正在重启中，正在等待重新上线…";
    render();
    scheduleBackendPoll();
  }
}

ui.reauth.onclick = () => {
  if (busy || capture || voiceRecording || voiceBusy) return;
  resetBackendUpdateState();
  reauthorizing = true;
  localInstallPrompt = null;
  localProtectedConsoleUrl = "";
  progressMessage = "";
  message("");
  render();
  ui["use-local"].focus();
};
ui["cancel-reauth"].onclick = () => {
  if (busy) return;
  reauthorizing = false;
  localInstallPrompt = null;
  localProtectedConsoleUrl = "";
  progressMessage = "";
  message("");
  render();
};
ui["use-local"].onclick = () => task(async () => {
  localInstallPrompt = null;
  localProtectedConsoleUrl = "";
  progressMessage = "";
  const result = await api.checkLocal();
  if (result?.state === "not_installed") {
    localInstallPrompt = { targetDir: result.targetDir || "" };
    return;
  }
  if (result?.state === "protected") {
    localProtectedConsoleUrl = result.consoleUrl || "http://127.0.0.1:8765";
    ui["pair-url"].focus();
    return;
  }
  tokenCopied = false;
  reauthorizing = false;
  progressMessage = "";
  resetBackendUpdateState();
  if (result?.status) render(result.status);
});
ui["install-confirm-yes"].onclick = () => task(async () => {
  progressMessage = "";
  const result = await api.installLocal();
  localInstallPrompt = null;
  if (result?.state === "protected") {
    localProtectedConsoleUrl = result.consoleUrl || "http://127.0.0.1:8765";
    ui["pair-url"].focus();
    return;
  }
  tokenCopied = false;
  reauthorizing = false;
  progressMessage = "";
  resetBackendUpdateState();
  if (result?.status) render(result.status);
});
ui["install-confirm-no"].onclick = () => {
  if (busy) return;
  localInstallPrompt = null;
  progressMessage = "";
  render();
};
ui["pair-form"].onsubmit = event => {
  event.preventDefault();
  void task(async () => {
    const status = await api.pairWithUrl(ui["pair-url"].value);
    ui["pair-url"].value = "";
    localInstallPrompt = null;
    localProtectedConsoleUrl = "";
    progressMessage = "";
    tokenCopied = false;
    reauthorizing = false;
    resetBackendUpdateState();
    render(status);
    await connect();
  });
};
ui.record.onclick = () => task(async () => {
  if (!capture) return start();
  locallyPaused = true;
  await stop();
});
ui.retry.onclick = () => task(api.retry);
ui["open-failed-recordings"].onclick = () => task(api.openFailedRecordings);
ui["open-logs"].onclick = () => task(api.openLogs);
ui.admin.onclick = () => task(() => api.openConsole("/console/overview"));
ui["open-local-console"].onclick = () => task(api.openLocalConsole);
ui["copy-token"].onclick = () => task(async () => {
  await api.copyConsoleToken();
  tokenCopied = true;
});
ui.minimize.onclick = () => task(api.minimize);
async function loadVoiceSampleText() {
  try {
    const res = await api.voiceSampleText();
    voiceSampleText = res?.text || "";
  } catch (error) {
    message(error.message.replace(/^Error invoking remote method '[^']+': Error: /, ""));
  }
  render();
}

ui["voice-open"].onclick = () => {
  if (!current?.connected || busy || voiceBusy || voiceRecording) return;
  voicePanelOpen = true;
  voiceDoneResult = null;
  message("");
  render();
  void loadVoiceSampleText();
};
ui["voice-close"].onclick = () => {
  if (voiceRecording || voiceBusy) return;
  voicePanelOpen = false;
  voiceDoneResult = null;
  render();
};
ui["voice-start"].onclick = () => { void startVoiceSample(); };
ui["voice-stop"].onclick = () => { void stopAndUploadVoiceSample(); };
ui["voice-cancel"].onclick = () => { void cancelVoiceSample(); };
ui["voice-open-console"].onclick = () => task(() => api.openConsole("/console/models?tab=voice"));
ui["check-client-update"].onclick = () => {
  if (busy || clientUpdateBusy || backendUpdateBusy) return;
  clientUpdateBusy = true;
  clientUpdateFailed = false;
  clientUpdateScriptCopied = false;
  clientUpdateStatusText = "正在检查客户端更新…";
  message("");
  render();
  void api.checkClientUpdate().then(info => {
    clientUpdateInfo = info;
    if (!info.available) {
      clientUpdateStatusText = `客户端已是最新版本（v${info.currentVersion}）`;
    } else if (info.canAutoUpdate) {
      if (info.updateMode === "asar") {
        const kb = Math.max(1, Math.round((info.assetSize || 150 * 1024) / 1024));
        clientUpdateStatusText = `发现客户端新版本 v${info.latestVersion}（增量代码更新，仅约 ${kb} KB）`;
      } else if (info.kernelUpdateRequired) {
        clientUpdateStatusText = `发现客户端新版本 v${info.latestVersion}（包含内核更新，需下载完整包）`;
      } else {
        clientUpdateStatusText = `发现客户端新版本 v${info.latestVersion}（当前 v${info.currentVersion}）`;
      }
    } else {
      clientUpdateStatusText = info.reason || `发现新版本 v${info.latestVersion}，请前往 GitHub 下载更新。`;
    }
  }).catch(err => {
    clientUpdateFailed = true;
    clientUpdateStatusText = err.message.replace(/^Error invoking remote method '[^']+': Error: /, "");
  }).finally(() => {
    clientUpdateBusy = false;
    render();
  });
};
ui["apply-client-update"].onclick = () => {
  if (busy || clientUpdateBusy || backendUpdateBusy || capture || voiceRecording || voiceBusy) return;
  clientUpdateBusy = true;
  clientUpdateFailed = false;
  clientUpdateScriptCopied = false;
  clientUpdateStatusText = "正在下载并校验客户端更新包…";
  message("");
  render();
  void api.applyClientUpdate().then(res => {
    if (res?.upToDate) {
      clientUpdateInfo = { ...(clientUpdateInfo || {}), available: false };
      clientUpdateStatusText = `客户端已是最新版本（v${res.latestVersion}）`;
      clientUpdateBusy = false;
      render();
    } else if (res?.relaunching) {
      clientUpdateStatusText = "更新已就绪，客户端即将自动重启安装…";
    }
  }).catch(err => {
    clientUpdateFailed = true;
    clientUpdateStatusText = err.message.replace(/^Error invoking remote method '[^']+': Error: /, "");
    clientUpdateBusy = false;
    render();
  });
};
ui["copy-client-update-script"].onclick = () => {
  void api.clientUpdateScript("copy").then(() => {
    clientUpdateScriptCopied = true;
    render();
  }).catch(err => message(err.message));
};
ui["open-client-update-script"].onclick = () => {
  void api.clientUpdateScript("open").catch(err => message(err.message));
};
ui["open-client-release"].onclick = () => {
  if (clientUpdateInfo?.releaseUrl) void api.openReleaseUrl(clientUpdateInfo.releaseUrl);
};
ui["check-backend-update"].onclick = () => {
  if (busy || clientUpdateBusy || backendUpdateBusy) return;
  backendUpdateBusy = true;
  backendUpdateStatusText = "正在检查后端更新…";
  message("");
  render();
  void api.checkBackendUpdate(true).then(info => {
    backendUpdateInfo = info;
    backendUpdateStatusText = formatBackendStatus(info);
    if (info?.apply?.state === "running" || info?.apply?.state === "restarting") {
      backendRestartPreviousVersion = info.current_version || "";
      backendPollStartedAt = Date.now();
      scheduleBackendPoll();
      return;
    }
    backendUpdateBusy = false;
  }).catch(err => {
    backendUpdateStatusText = err.message.replace(/^Error invoking remote method '[^']+': Error: /, "");
    backendUpdateBusy = false;
  }).finally(() => {
    render();
  });
};
ui["apply-backend-update"].onclick = () => {
  if (busy || clientUpdateBusy || backendUpdateBusy || backendPollTimer) return;
  backendUpdateBusy = true;
  backendRestartPreviousVersion = backendUpdateInfo?.current_version || "";
  backendPollStartedAt = Date.now();
  backendUpdateStatusText = "正在触发后端更新…";
  message("");
  render();
  void api.applyBackendUpdate().then(res => {
    if (res?.status) {
      backendUpdateInfo = res.status;
      backendUpdateStatusText = formatBackendStatus(res.status);
    } else {
      backendUpdateStatusText = "后端正在重启中，正在等待重新上线…";
    }
    scheduleBackendPoll();
  }).catch(err => {
    backendUpdateBusy = false;
    stopBackendPolling();
    backendUpdateStatusText = err.message.replace(/^Error invoking remote method '[^']+': Error: /, "");
    render();
  });
};
ui["open-backend-release"].onclick = () => {
  if (backendUpdateInfo?.release_url) void api.openReleaseUrl(backendUpdateInfo.release_url);
};
api.onProgress(text => {
  progressMessage = text === "已连接" ? "" : (text || "");
  if (clientUpdateBusy && text) {
    clientUpdateStatusText = text;
  }
  if (current && text === "已连接" && !current.connected) {
    render({ ...current, connected: true, paused: false, connectionDetail: "" });
  } else {
    render();
  }
});
function stopWhenBlocked() {
  if (!capture && !starting) return;
  void Promise.resolve(starting).then(() => {
    locallyPaused = true;
    return stop();
  }).catch(error => message(error.message));
}

api.onStatus(next => {
  render(next);
  if (next.uploadBlocked) stopWhenBlocked();
});
ui["offline-minutes"].onchange = () => {
  offlineMinutes = OFFLINE_MINUTES_CHOICES.includes(ui["offline-minutes"].value) ? ui["offline-minutes"].value : "60";
  localStorage.setItem(OFFLINE_MINUTES_KEY, offlineMinutes);
  void api.setOfflineMinutes(Number(offlineMinutes)).then(value => {
    offlineMinutes = String(value);
    render();
  }).catch(() => {});
};
api.onQueue(upload => {
  if (current) render({ ...current, upload });
  if (["recording_unauthorized", "recording_forbidden", "recording_paused", "recording_disabled"].includes(upload.errorCode)) {
    stopWhenBlocked();
    return;
  }
  // 离线缓存已满:主动停止录音,正在录的那一段仍会写完。
  if (upload.maxBytes && upload.pendingBytes >= upload.maxBytes) stopWhenBlocked();
});
api.onToggleRecording?.(shouldRecord => {
  void task(() => shouldRecord ? start() : stop());
});
applyLanguage();
void task(async () => {
  const initialStatus = await api.status();
  clientUpdateFailed = initialStatus.clientUpdateInterrupted;
  render(initialStatus);
  await api.setOfflineMinutes(Number(offlineMinutes)).catch(() => {});
  if (current?.config) {
    try {
      await connect();
    } catch {
      render(await api.status());
    }
  }
});

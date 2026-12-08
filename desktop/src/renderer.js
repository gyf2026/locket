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
let capture;
let packets = [];
let startedAt = 0;
let pendingWrite = Promise.resolve();
const CLIP_PACKETS = 100;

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
  message(errorMessage);
  render();
}

function render(status = current) {
  current = status;
  const config = current?.config;
  const showSetup = !config || reauthorizing;
  ui.reauth.hidden = !config;
  ui.reauth.disabled = busy || Boolean(capture);
  ui["connected-panel"].hidden = showSetup;
  ui["setup-panel"].hidden = !showSetup;
  ui["cancel-reauth"].hidden = !config || !reauthorizing;
  ui["cancel-reauth"].disabled = busy;

  const isConnected = Boolean(current?.connected);
  ui["status-pill"].textContent = t(connecting && !isConnected ? "正在连接…" : isConnected ? "已连接" : "未连接");
  ui["status-pill"].className = `status-pill ${isConnected ? "is-connected" : "is-disconnected"}`;
  ui["server-summary"].textContent = config ? `${viaLabel(config)} · ${config.server}` : "";
  const detail = !isConnected ? (current?.connectionDetail || "") : "";
  ui["connection-detail"].hidden = !detail;
  ui["connection-detail"].textContent = t(detail);

  ui.import.disabled = ui["pair-url"].disabled = ui["pair-submit"].disabled = busy || Boolean(capture);
  ui.record.disabled = busy || !isConnected;
  ui.record.textContent = t(capture ? "停止录音" : "开始录音并上传");
  ui.record.setAttribute("aria-pressed", String(Boolean(capture)));
  ui["recording-status"].textContent = t(capture ? "正在录音。最小化后继续录音和上传。" : "录音已关闭。开始后可以最小化。");
  ui.admin.disabled = busy || !isConnected || !config?.console;
  ui["console-tip"].hidden = ui["copy-token"].hidden = !config?.needsConsoleToken;
  ui["console-tip"].textContent = t(tokenCopied ? "令牌已复制，请粘贴到网页控制台的登录框。" : consoleTip);
  const { pending, uploading, error } = current?.upload || {};
  ui.retry.disabled = busy || !isConnected || !pending || uploading;
  ui.queue.textContent = [pending ? `待上传 ${pending} 段` : "", uploading && pending ? "正在上传" : "", error].filter(Boolean).map(t).join(" · ");
}

async function task(action) {
  if (busy) return;
  busy = true;
  message("");
  render();
  try {
    await action();
  } catch (error) {
    message(error.message.replace(/^Error invoking remote method '[^']+': Error: /, ""));
  } finally {
    busy = false;
    render();
  }
}

function submitClip() {
  if (!packets.length) return;
  const all = new Uint8Array(packets.reduce((size, data) => size + data.byteLength, 0));
  let offset = 0;
  for (const data of packets) {
    all.set(new Uint8Array(data), offset);
    offset += data.byteLength;
  }
  const at = startedAt;
  startedAt += Math.round(all.byteLength / 32);
  packets = [];
  pendingWrite = pendingWrite.then(() => api.enqueue(all.buffer, at)).catch(error => {
    message(error.message.replace(/^Error invoking remote method '[^']+': Error: /, ""));
    if (capture) void stop();
  });
}

async function start() {
  await api.setRecording(true);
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
      if (!capture) return;
      packets.push(data);
      if (packets.length >= CLIP_PACKETS) submitClip();
    };
    const source = context.createMediaStreamSource(stream);
    const mutedOutput = context.createGain();
    mutedOutput.gain.value = 0;
    source.connect(node).connect(mutedOutput).connect(context.destination);
    await context.resume();
    capture = { stream, context, source, node };
    stream.getAudioTracks()[0]?.addEventListener("ended", () => { if (capture) void stop(); }, { once: true });
  } catch (error) {
    try {
      stream?.getTracks().forEach(track => track.stop());
      await context?.close();
    } finally {
      await api.setRecording(false);
    }
    throw new Error(`无法开始录音，请检查麦克风权限。${error.message ? " " + error.message : ""}`);
  }
}

async function stop() {
  if (!capture) return;
  const { stream, context, source, node } = capture;
  capture = undefined;
  try {
    node.port.onmessage = null;
    stream.getTracks().forEach(track => track.stop());
    source.disconnect();
    submitClip();
    await pendingWrite;
    await context.close();
  } finally {
    await api.setRecording(false);
    render();
  }
}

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

ui.language.onclick = () => {
  language = language === "zh" ? "en" : "zh";
  localStorage.setItem(languageKey, language);
  applyLanguage();
};
ui.reauth.onclick = () => {
  if (busy || capture) return;
  reauthorizing = true;
  message("");
  render();
  ui["pair-url"].focus();
};
ui["cancel-reauth"].onclick = () => {
  if (busy) return;
  reauthorizing = false;
  message("");
  render();
};
ui.import.onclick = () => task(async () => {
  const before = current?.config;
  const status = await api.importConfig(language);
  tokenCopied = false;
  if (status.config && status.config !== before) reauthorizing = false;
  render(status);
  if (!status.connected && status.config && (before !== status.config || !before)) await connect();
});
ui["pair-form"].onsubmit = event => {
  event.preventDefault();
  void task(async () => {
    const status = await api.pairWithUrl(ui["pair-url"].value);
    ui["pair-url"].value = "";
    tokenCopied = false;
    reauthorizing = false;
    render(status);
    await connect();
  });
};
ui.record.onclick = () => task(() => capture ? stop() : start());
ui.retry.onclick = () => task(api.retry);
ui.admin.onclick = () => task(api.openConsole);
ui["copy-token"].onclick = () => task(async () => {
  await api.copyConsoleToken();
  tokenCopied = true;
});
ui.minimize.onclick = () => task(api.minimize);
api.onProgress(text => {
  if (current && text === "已连接" && !current.connected) {
    render({ ...current, connected: true, connectionDetail: "" });
  }
});
api.onStatus(next => { render(next); });
api.onQueue(upload => { if (current) render({ ...current, upload }); });
applyLanguage();
void task(async () => {
  render(await api.status());
  if (current?.config) {
    try {
      await connect();
    } catch {
      render(await api.status());
    }
  }
});

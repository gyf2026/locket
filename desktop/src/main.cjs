"use strict";

const { app, BrowserWindow, clipboard, dialog, ipcMain, net, protocol, safeStorage, session, shell } = require("electron");
const fs = require("node:fs/promises");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { claimPairing, connectionStatus, consoleUrl, readConnection } = require("./connection.cjs");
const { ensureLocalBackend, probe } = require("./backend.cjs");
const { UploadQueue } = require("./queue.cjs");
const { translateRecorder } = require("./i18n.js");
const { LocalMicHandoff } = require("./local-mic.cjs");

const SCHEME = "locket-recorder";
const HOME = `${SCHEME}://app/index.html`;
const FILES = new Set(["/index.html", "/style.css", "/i18n.js", "/renderer.js", "/pcm.js"]);
protocol.registerSchemesAsPrivileged([{ scheme: SCHEME, privileges: {
  standard: true, secure: true, supportFetchAPI: true, corsEnabled: true,
} }]);

let window;
let config;
let queue;
let connection;
let recording = false;
let handoff;
let connected = false;
let connectionDetail = "";
let checkingHealth = false;
let quitting = false;
let upload = { pending: 0, uploading: false, error: "" };
let voiceSampleActive = false;
let resumeAfterVoiceSample = false;
const HEALTH_CHECK_MS = 10_000;
const storage = () => app.getPath("userData");
const configPath = () => path.join(storage(), "connection.bin");
const resources = () => app.isPackaged ? process.resourcesPath : path.resolve(__dirname, "../..");
const send = (url, options) => net.fetch(url, options);

function progress(message) {
  if (window && !window.isDestroyed()) window.webContents.send("recorder:progress", message);
}

function updateQueue(status) {
  upload = status;
  if (window && !window.isDestroyed()) window.webContents.send("recorder:queue", status);
}

function status() {
  return { config: connectionStatus(config), connected, connectionDetail, upload };
}

function emitStatus() {
  if (window && !window.isDestroyed()) window.webContents.send("recorder:status", status());
}

function detailForProbe(result) {
  const details = {
    ready: "",
    protected: "授权已失效，请点击右上角「重新授权」",
    paused: "后端已暂停录音接入，请在控制台恢复",
    unsupported: "后端版本不支持桌面录音，请先更新服务",
    offline: "无法连接后端，将自动重试",
  };
  return details[result] ?? "无法连接后端，将自动重试";
}

async function selectConfig(next) {
  if (recording || voiceSampleActive || connection) throw new Error("请先停止录音或等待连接完成。");
  if (!safeStorage.isEncryptionAvailable()) throw new Error("系统凭据加密不可用，无法保存配置。");
  const previous = queue;
  const replacement = new UploadQueue(path.join(storage(), "recordings"), next, send, updateQueue);
  await replacement.initialize();
  const target = configPath();
  const temp = target + ".tmp";
  await fs.writeFile(temp, safeStorage.encryptString(JSON.stringify(next)), { mode: 0o600 });
  await fs.rename(temp, target);
  previous?.deactivate();
  config = next;
  connected = false;
  connectionDetail = "";
  voiceSampleActive = false;
  resumeAfterVoiceSample = false;
  queue = replacement;
  emitStatus();
  return status();
}

async function loadSaved() {
  try {
    const encrypted = await fs.readFile(configPath());
    config = readConnection(JSON.parse(safeStorage.decryptString(encrypted)));
    queue = new UploadQueue(path.join(storage(), "recordings"), config, send, updateQueue);
    await queue.initialize();
  } catch (error) {
    config = undefined;
    queue = undefined;
    if (error.code !== "ENOENT") progress("无法读取已保存的连接，请重新导入配置。");
  }
}

async function connect() {
  if (!config) throw new Error("请先粘贴配对链接完成授权，或导入配置文件。");
  if (!connection) {
    const current = config;
    connection = (async () => {
      if (current.recording_token || current.mode !== "local") {
        const result = await probe(send, current.server, current.recording_token);
        if (result !== "ready") {
          connected = false;
          connectionDetail = detailForProbe(result);
          emitStatus();
          const messages = {
            protected: "上传令牌无效或已撤销，请点击右上角「重新授权」。",
            paused: "后端已暂停录音接入，请在控制台恢复。",
            unsupported: "后端版本不支持桌面录音，请先更新服务。",
            offline: "无法连接后端，请检查服务器地址和网络。",
          };
          throw new Error(messages[result]);
        }
      } else {
        await ensureLocalBackend(send, current.server, storage(), resources(), progress, current.recording_token);
      }
      connected = true;
      connectionDetail = "";
      emitStatus();
      progress("已连接");
      return status();
    })().finally(() => { connection = undefined; });
  }
  return connection;
}

async function checkHealth() {
  if (!config || connection || checkingHealth) return;
  checkingHealth = true;
  const target = config;
  try {
    const result = await probe(send, target.server, target.recording_token);
    if (target !== config) return;
    const nextConnected = result === "ready";
    const nextDetail = detailForProbe(result);
    if (nextConnected !== connected || nextDetail !== connectionDetail) {
      connected = nextConnected;
      connectionDetail = nextDetail;
      emitStatus();
      if (nextConnected && recording && queue) queue.start();
    }
  } finally {
    checkingHealth = false;
  }
}

function ownFrame(event) {
  return Boolean(window && !window.isDestroyed() && event.sender === window.webContents
    && event.senderFrame?.url === HOME && event.senderFrame.parent === null);
}

function handle(name, fn) {
  ipcMain.handle("recorder:" + name, (event, ...args) => {
    if (!ownFrame(event)) throw new Error("无效的客户端窗口。");
    return fn(...args);
  });
}

async function stopRecording() {
  recording = false;
  const previous = handoff;
  handoff = undefined;
  await previous?.stop();
}

function registerIpc() {
  handle("status", status);
  handle("use-local", async () => {
    await selectConfig(readConnection({
      format: 1, mode: "local", server: "http://127.0.0.1:8765", name: "recorder-local", console: true,
    }));
    return status();
  });
  handle("import", async language => {
    const pick = await dialog.showOpenDialog(window, {
      title: translateRecorder("导入 Locket 录音配置", language),
      filters: [{ name: translateRecorder("Locket 配置", language), extensions: ["json"] }],
      properties: ["openFile"],
    });
    if (pick.canceled) return status();
    const file = pick.filePaths[0];
    if ((await fs.stat(file)).size > 16_384) throw new Error("配置文件过大。");
    let raw;
    try {
      raw = JSON.parse(await fs.readFile(file, "utf8"));
    } catch {
      throw new Error("无法读取配置文件。");
    }
    return selectConfig(readConnection(raw));
  });
  handle("pair", async url => selectConfig(await claimPairing(send, url)));
  handle("connect", connect);
  handle("recording", async value => {
    if (value === true) {
      if (voiceSampleActive) throw new Error("正在录制声纹，请先完成或取消。");
      if (!connected || !queue) throw new Error("请先连接 Locket 服务。");
      if (recording) return;
      recording = true;
      handoff = LocalMicHandoff.forConnection(config, progress);
      try {
        await handoff?.start();
        if (recording) queue.start();
      } catch (error) {
        await stopRecording();
        throw error;
      }
    } else {
      await stopRecording();
    }
  });
  handle("enqueue", async (pcm, at) => {
    if ((!recording && !voiceSampleActive) || !queue) throw new Error("请先开始录音。");
    await queue.enqueue(pcm, at);
    void queue.pump();
  });
  handle("retry", async () => {
    if (!connected || !queue) throw new Error("请先连接 Locket 服务。");
    queue.start();
    await queue.pump();
  });
  handle("open-console", async (targetPath = "/console/overview") => {
    if (!(config?.console || config?.console_token)) throw new Error("此配置没有控制台权限。");
    if (!connected) throw new Error("请先连接 Locket 服务。");
    const safePath = typeof targetPath === "string" && targetPath.startsWith("/") ? targetPath : "/console/overview";
    await shell.openExternal(consoleUrl(config, safePath));
  });
  handle("copy-console-token", () => {
    if (!config?.console_token) throw new Error("此配置不包含控制台令牌。");
    clipboard.writeText(config.console_token);
  });
  handle("voice-sample-active", async active => {
    if (active === true) {
      if (!connected) throw new Error("请先连接 Locket 服务。");
      if (recording) {
        resumeAfterVoiceSample = true;
        await stopRecording();
      }
      voiceSampleActive = true;
      return { resume: false };
    }
    voiceSampleActive = false;
    const resume = resumeAfterVoiceSample;
    resumeAfterVoiceSample = false;
    return { resume };
  });
  handle("voice-sample-upload", async pcmArrayBuffer => {
    if (!config) throw new Error("请先连接 Locket 服务。");
    const headers = {
      "Content-Type": "application/octet-stream",
      ...(config.recording_token ? { Authorization: `Bearer ${config.recording_token}` } : {}),
    };
    try {
      const res = await send(`${config.server}/api/recordings/voice-sample`, {
        method: "POST",
        headers,
        body: Buffer.from(pcmArrayBuffer),
        redirect: "error",
        credentials: "omit",
        signal: AbortSignal.timeout(30_000),
      });
      let data = null;
      try {
        data = await res.json();
      } catch {
        data = null;
      }
      if (!res.ok) {
        throw new Error(data?.error || data?.detail || `声纹上传失败（HTTP ${res.status}）`);
      }
      const resume = resumeAfterVoiceSample;
      resumeAfterVoiceSample = false;
      return { ...(data || {}), resume };
    } finally {
      voiceSampleActive = false;
    }
  });
  handle("minimize", () => window.minimize());
}

async function initialize() {
  await fs.mkdir(storage(), { recursive: true, mode: 0o700 });
  protocol.handle(SCHEME, request => {
    const url = new URL(request.url);
    if (url.hostname !== "app" || !FILES.has(url.pathname) || url.search || url.hash) return new Response("", { status: 404 });
    return net.fetch(pathToFileURL(path.join(__dirname, url.pathname.slice(1))).href);
  });
  const localMedia = (contents, requestingUrl) => {
    if (!(recording || voiceSampleActive) || contents !== window?.webContents || !requestingUrl) return false;
    const url = new URL(requestingUrl);
    return url.protocol === SCHEME + ":" && url.host === "app";
  };
  session.defaultSession.setPermissionRequestHandler((contents, permission, respond, details) => {
    respond(permission === "media" && localMedia(contents, details.requestingUrl)
      && details.mediaTypes?.includes("audio") && !details.mediaTypes?.includes("video"));
  });
  session.defaultSession.setPermissionCheckHandler((contents, permission, origin, details) =>
    permission === "media" && localMedia(contents, details.requestingUrl || origin + "/index.html")
      && details.mediaType !== "video",
  );

  await loadSaved();
  registerIpc();
  window = new BrowserWindow({
    width: 580, height: 530, minWidth: 470, minHeight: 430,
    title: "Locket 录音客户端",
    webPreferences: {
      preload: path.join(__dirname, "preload.cjs"),
      sandbox: true, contextIsolation: true, nodeIntegration: false, backgroundThrottling: false,
    },
  });
  window.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  window.webContents.on("will-navigate", event => event.preventDefault());
  window.on("close", event => {
    if (recording && !quitting) {
      event.preventDefault();
      window.minimize();
    }
  });
  window.webContents.on("render-process-gone", () => {
    voiceSampleActive = false;
    resumeAfterVoiceSample = false;
    void stopRecording();
  });
  await window.loadURL(HOME);
  setInterval(() => { if (queue) void queue.pump(); }, 2_000).unref();
  setInterval(() => { void checkHealth(); }, HEALTH_CHECK_MS).unref();
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", () => { if (window && !window.isDestroyed()) { window.restore(); window.focus(); } });
  app.on("before-quit", () => { quitting = true; });
  app.on("will-quit", event => {
    if (!handoff) return;
    event.preventDefault();
    void stopRecording().finally(() => app.quit());
  });
  app.on("window-all-closed", () => app.quit());
  app.whenReady().then(initialize).catch(error => {
    dialog.showErrorBox("Locket", error.message);
    app.quit();
  });
}

"use strict";

const { app, BrowserWindow, clipboard, dialog, ipcMain, Menu, nativeImage, Notification, net, protocol, safeStorage, session, shell, Tray } = require("electron");
const fs = require("node:fs/promises");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { claimPairing, connectionStatus, consoleUrl, isLoopbackUrl, readConnection } = require("./connection.cjs");
const { ensureLocalBackend, findLocalBackend, installLatest, probe, startLocalBackend } = require("./backend.cjs");
const { legacyUpgrade, reinstall } = require("./reinstall.cjs");
const { pairManaged } = require("./managed-pairing.cjs");
const { UploadQueue } = require("./queue.cjs");
const { errorCode: recordingErrorCode, messages: recordingMessages } = require("./recording-errors.cjs");
const { acceptLanguage, translateRecorder } = require("./i18n.js");
const { LocalMicHandoff } = require("./local-mic.cjs");
const { fetchSampleText } = require("./voice-sample.cjs");
const {
  applyBackendUpdate,
  applyClientUpdate,
  backendAdminHeaders,
  canManageBackend,
  checkBackendUpdate,
  checkClientUpdate,
  clientUpdateScript,
  downloadRecorderAsset,
  isNewerVersion,
  isWindowsPortableInstall,
  pollBackendUpdateStatus,
} = require("./updater.cjs");
const { version: APP_VERSION } = require("../package.json");

const SCHEME = "locket-recorder";
const HOME = `${SCHEME}://app/index.html`;
const LOCAL_SERVER = "http://127.0.0.1:8765";
const FILES = new Set(["/index.html", "/locket.png", "/style.css", "/i18n.js", "/clip-time.js", "/renderer.js", "/pcm.js"]);
const windowsIcons = process.platform === "win32" ? require("./windows-icons.cjs") : null;
if (windowsIcons) app.setAppUserModelId(windowsIcons.appId);
const ICON = path.join(__dirname, "locket.png");
protocol.registerSchemesAsPrivileged([{ scheme: SCHEME, privileges: {
  standard: true, secure: true, supportFetchAPI: true, corsEnabled: true,
} }]);

let window;
const { RecorderHealth, labels } = require("./health.cjs");
const monitor = new RecorderHealth();
let notifyFailures = false;

function observeHealth() {
  const change = monitor.observe(lastProbe, upload);
  if (change === null) return;
  updateTrayMenu();
  if (change && notifyFailures && Notification.isSupported()) {
    try {
      new Notification({ title: "Locket", body: labels[change][trayLanguage === "en" ? 1 : 0] }).show();
    } catch { /* Tray remains available when system notifications are disabled. */ }
  }
}

let tray;
let trayLanguage = "zh";
let config;
let queue;
let connection;
let localSetupInFlight = false;
let recording = false;
let handoff;
let connected = false;
let lastProbe = "";
let connectionDetail = "";
let checkingHealth = false;
let quitting = false;
let quitInFlight = false;
let flushRequest;
let nextFlushId = 0;
let upload = { pending: 0, uploading: false, error: "" };
// 连不上后端时本机最多缓存多久的录音;满了就停止录音,已录的不会丢。
const OFFLINE_MINUTES_CHOICES = [15, 60, 180];
let offlineMinutes = 60;
const offlineBytes = () => offlineMinutes * 60 * 32_000;
let voiceSampleActive = false;
let resumeAfterVoiceSample = false;
let lastClientUpdate = null;
let clientUpdateInFlight = false;
let clientUpdateInterrupted = false;
const HEALTH_CHECK_MS = 3000;
const storage = () => app.getPath("userData");
const configPath = () => path.join(storage(), "connection.bin");
const pendingUpdatePath = () => path.join(storage(), "pending-client-update");
const resources = () => app.isPackaged ? process.resourcesPath : path.resolve(__dirname, "../..");
function withLanguage(options = {}) {
  // 告诉服务端当前界面语言:录音通道的说明文字按此返回中英文(需求 28.6)。
  const headers = new Headers(options.headers || {});
  if (!headers.has("Accept-Language")) headers.set("Accept-Language", acceptLanguage(trayLanguage));
  return { ...options, headers };
}

const send = (url, options) => (isLoopbackUrl(url)
  ? globalThis.fetch(url, withLanguage(options))
  : net.fetch(url, withLanguage(options)));

function progress(message) {
  if (window && !window.isDestroyed()) window.webContents.send("recorder:progress", message);
}

function clientUpdateProgress(message, savingRecording = false) {
  if (window && !window.isDestroyed()) {
    window.webContents.send("recorder:client-update-progress", { message, savingRecording });
  }
}

function updateQueue(status) {
  upload = status;
  observeHealth();
  if (window && !window.isDestroyed()) window.webContents.send("recorder:queue", status);
}

function status() {
  return {
    config: connectionStatus(config),
    localControls: isDefaultLocal(config),
    localBrowser: config?.mode === "local" && isDefaultLocal(config)
      && ["ready", "paused", "disabled", "storage", "protected"].includes(lastProbe),
    localRunning: ["ready", "paused", "disabled", "storage", "protected"].includes(lastProbe),
    connected,
    storageFull: lastProbe === "storage",
    paused: ["paused", "disabled", "storage"].includes(lastProbe),
    uploadBlocked: ["paused", "disabled", "protected"].includes(lastProbe),
    connectionDetail,
    upload,
    appVersion: APP_VERSION,
    isPackaged: app.isPackaged,
    clientUpdateScript: app.isPackaged ? clientUpdateScript() : null,
    clientUpdateInterrupted,
  };
}

function showRecorder() {
  if (!window || window.isDestroyed() || quitting) return;
  if (window.isMinimized()) window.restore();
  window.show();
  window.focus();
}

function closeRecorder(event) {
  if (quitting) return;
  if (["win32", "darwin"].includes(process.platform) && tray && !tray.isDestroyed()) {
    event.preventDefault();
    window.hide();
  } else if (recording || voiceSampleActive || clientUpdateInFlight || localSetupInFlight) {
    event.preventDefault();
    window.minimize();
  }
}

function updateTrayMenu() {
  if (!tray) return;
  try {
    const visible = Boolean(window && !window.isDestroyed() && window.isVisible() && !window.isMinimized());
    const canConsole = Boolean((config?.console || config?.console_token) && (connected || ["paused", "disabled", "storage"].includes(lastProbe)));
    const canRecord = Boolean((recording || (connected && !clientUpdateInFlight)) && !voiceSampleActive && queue);
    const menu = Menu.buildFromTemplate([
      ...(monitor.current ? [{ label: labels[monitor.current][trayLanguage === "en" ? 1 : 0], enabled: false }] : []),
      {
        label: trayLanguage === "en" ? "Notify on recorder failures this session" : "本次运行提醒录音和连接故障",
        type: "checkbox", checked: notifyFailures,
        click: item => { notifyFailures = item.checked; },
      },
      {
        label: translateRecorder(visible ? "隐藏窗口" : "显示窗口", trayLanguage),
        click: () => {
          if (!window || window.isDestroyed()) return;
          if (window.isVisible() && !window.isMinimized()) {
            window.hide();
          } else {
            if (window.isMinimized()) window.restore();
            window.show();
            window.focus();
          }
          updateTrayMenu();
        },
      },
      {
        label: translateRecorder(recording ? "停止录音" : "开始录音", trayLanguage),
        enabled: canRecord,
        click: () => {
          if (window && !window.isDestroyed()) {
            window.webContents.send("recorder:toggle-recording", !recording);
          }
        },
      },
      {
        label: translateRecorder("打开管理后台", trayLanguage),
        enabled: canConsole,
        click: () => {
          if (config && (config.console || config.console_token) && (connected || ["paused", "disabled", "storage"].includes(lastProbe))) {
            void shell.openExternal(consoleUrl(config, "/console/overview"));
          }
        },
      },
      { type: "separator" },
      {
        label: translateRecorder("退出", trayLanguage),
        click: () => app.quit(),
      },
    ]);
    tray.setContextMenu(menu);
    tray.setToolTip(translateRecorder("Locket 录音客户端", trayLanguage));
  } catch {
    // Ignore tray update errors on unsupported desktop environments.
  }
}

function createTray() {
  try {
    const icon = nativeImage.createFromPath(ICON).resize({ width: process.platform === "darwin" ? 18 : 24 });
    tray = new Tray(icon);
    tray.setToolTip(translateRecorder("Locket 录音客户端", trayLanguage));
    if (process.platform !== "darwin") {
      tray.on("click", () => {
        if (!window || window.isDestroyed()) return;
        if (window.isVisible() && !window.isMinimized()) {
          window.hide();
        } else {
          if (window.isMinimized()) window.restore();
          window.show();
          window.focus();
        }
        updateTrayMenu();
      });
    }
    updateTrayMenu();
  } catch {
    tray = undefined;
  }
}

function emitStatus() {
  if (window && !window.isDestroyed()) window.webContents.send("recorder:status", status());
  updateTrayMenu();
}

function detailForProbe(result) {
  const details = {
    ready: "",
    protected: recordingMessages.recording_unauthorized,
    paused: recordingMessages.recording_paused,
    storage: recordingMessages.recording_storage_full,
    disabled: recordingMessages.recording_disabled,
    unsupported: "后端版本不支持桌面录音，请先更新服务",
    offline: recordingMessages.recording_unavailable,
  };
  return details[result] ?? "无法连接后端，将自动重试";
}

async function applyConfig(next) {
  if (!(await safeStorage.isAsyncEncryptionAvailable())) throw new Error("系统凭据加密不可用，无法保存配置。");
  monitor.reset();
  const previous = queue;
  const replacement = new UploadQueue(path.join(storage(), "recordings"), next, send, updateQueue, { maxBytes: offlineBytes() });
  const target = configPath();
  const temp = target + ".tmp";
  await fs.writeFile(temp, await safeStorage.encryptStringAsync(JSON.stringify(next)), { mode: 0o600 });
  try {
    await previous?.deactivate();
    await replacement.initialize();
    await fs.rename(temp, target);
  } catch (error) {
    if (connected) previous?.start();
    await previous?.status();
    throw error;
  }
  config = next;
  connected = false;
  lastProbe = "";
  connectionDetail = "";
  voiceSampleActive = false;
  resumeAfterVoiceSample = false;
  queue = replacement;
  emitStatus();
  return status();
}

async function selectConfig(next) {
  if (recording || voiceSampleActive || connection || localSetupInFlight) {
    throw new Error("请先停止录音或等待连接完成。");
  }
  return applyConfig(next);
}

async function loadSaved() {
  try {
    const encrypted = await fs.readFile(configPath());
    const { result } = await safeStorage.decryptStringAsync(encrypted);
    const saved = JSON.parse(result);
    config = readConnection(saved);
    if (saved.managedLocal && config.mode === "local" && config.server === LOCAL_SERVER) config.managedLocal = true;
    queue = new UploadQueue(path.join(storage(), "recordings"), config, send, updateQueue, { maxBytes: offlineBytes() });
    await queue.initialize();
  } catch (error) {
    config = undefined;
    queue = undefined;
    if (error.code !== "ENOENT") progress("无法读取已保存的连接，请重新配置。");
  }
}

async function connect() {
  if (localSetupInFlight) throw new Error("正在退出或更新，请稍后再试。");
  if (!config) throw new Error("请先选择本机服务，或粘贴授权链接完成授权。");
  if (!connection) {
    const current = config;
    connection = (async () => {
      let result = await probe(send, current.server, current.recording_token);
      if (current.mode === "local" && result === "offline") {
        if (current.recording_token && current.server === LOCAL_SERVER) {
          result = await startLocalBackend(send, current.server, storage(), null, progress, current.recording_token);
        } else if (!current.recording_token) {
          result = await ensureLocalBackend(send, current.server, storage(), resources(), progress);
        }
      }
      if (result === "protected" && canAuthorizeLocal(current)) {
        result = await authorizeLocal() || result;
      }
      if (result !== "ready") {
        lastProbe = result;
        observeHealth();
        connected = false;
        connectionDetail = detailForProbe(result);
        emitStatus();
        const messages = {
          protected: current.recording_token ? recordingMessages.recording_unauthorized
            : "本机服务已开启令牌保护，请从控制台生成一次性授权链接并粘贴完成授权。",
          paused: recordingMessages.recording_paused,
          storage: recordingMessages.recording_storage_full,
          disabled: recordingMessages.recording_disabled,
          unsupported: "后端版本不支持桌面录音，请先更新服务。",
          offline: "无法连接后端，请检查服务器地址和网络。",
        };
        throw new Error(messages[result]);
      }
      lastProbe = "ready";
      connected = true;
      connectionDetail = "";
      queue?.start();
      emitStatus();
      progress("已连接");
      return status();
    })().finally(() => { connection = undefined; });
  }
  return connection;
}

function canAuthorizeLocal(target) {
  return target.mode === "local" && target.server === LOCAL_SERVER && target.console
    && !target.recording_token && !target.console_token && !recording && !voiceSampleActive;
}

let attemptedLocalAuth;
async function checkHealth() {
  if (!config || connection || localSetupInFlight || checkingHealth) return;
  checkingHealth = true;
  const target = config;
  try {
    let result = await probe(send, target.server, target.recording_token, recording);
    if (target !== config || localSetupInFlight || connection) return;
    if (result !== "protected") attemptedLocalAuth = undefined;
    if (result === "protected" && canAuthorizeLocal(target) && attemptedLocalAuth !== target) {
      attemptedLocalAuth = target;
      localSetupInFlight = true;
      try {
        result = await authorizeLocal().catch(() => null) || result;
      } finally {
        localSetupInFlight = false;
      }
    }
    const prevPaused = lastProbe === "paused";
    lastProbe = result;
    observeHealth();
    const nextConnected = result === "ready";
    const nextDetail = detailForProbe(result);
    if (nextConnected !== connected || nextDetail !== connectionDetail || prevPaused !== (result === "paused")) {
      connected = nextConnected;
      connectionDetail = nextDetail;
      emitStatus();
    }
    if (result === "storage" && queue) queue.active = false;
    if (nextConnected && queue && !queue.active) {
      queue.start();
      void queue.pump().catch(() => {});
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
  try {
    await previous?.stop();
  } finally {
    updateTrayMenu();
  }
}

async function flushRecording() {
  if (flushRequest) return flushRequest.promise;
  if (!recording) return;
  if (!window || window.isDestroyed() || window.webContents.isCrashed()) {
    throw new Error("无法保存录音尾段，请先恢复录音窗口。");
  }
  const id = ++nextFlushId;
  const { promise, resolve, reject } = Promise.withResolvers();
  const timeout = setTimeout(() => reject(new Error("等待录音写盘超时，请重试。")), 5000);
  const pending = promise.finally(() => {
    clearTimeout(timeout);
    flushRequest = undefined;
  });
  flushRequest = { id, promise: pending, resolve, reject };
  window.webContents.send("recorder:flush", id);
  return pending;
}

function createLocalConfig() {
  return readConnection({
    format: 1, mode: "local", server: LOCAL_SERVER, name: "recorder-local", console: true,
  });
}

async function authorizeLocal() {
  if (!(await safeStorage.isAsyncEncryptionAvailable())) return null;
  const next = await pairManaged(send, storage()).catch(() => null);
  if (!next) return null;
  const state = await probe(send, LOCAL_SERVER, next.recording_token);
  if (!["ready", "paused", "disabled", "storage"].includes(state)) return null;
  await applyConfig(next);
  return state;
}

async function finishLocalProbe(probeState) {
  if (probeState === "protected") {
    if (config?.server === LOCAL_SERVER && config.mode === "local" && config.recording_token) {
      probeState = await probe(send, LOCAL_SERVER, config.recording_token);
    } else {
      probeState = await authorizeLocal() || "protected";
    }
  } else if (["ready", "storage", "paused", "disabled"].includes(probeState)) {
    await applyConfig(createLocalConfig());
  }
  if (probeState === "ready") {
    lastProbe = "ready";
    connected = true;
    queue?.start();
    connectionDetail = "";
    emitStatus();
    progress("已连接");
    return { state: "ready", status: status() };
  }
  if (probeState === "protected") {
    return { state: "protected", consoleUrl: LOCAL_SERVER };
  }
  if (probeState === "storage" || probeState === "paused" || probeState === "disabled") {
    lastProbe = probeState;
    connected = false;
    connectionDetail = detailForProbe(probeState);
    emitStatus();
    return { state: "paused", status: status() };
  }
  throw new Error("此端口的服务不支持桌面录音，请先更新现有后端。");
}

function isDefaultLocal(target) {
  return [LOCAL_SERVER, "http://localhost:8765"].includes(target?.server);
}

async function controlLocal(action) {
  if (!isDefaultLocal(config) || !["start", "stop"].includes(action)) throw new Error("仅支持本地后端。");
  if (recording || voiceSampleActive || connection || localSetupInFlight || clientUpdateInFlight || quitting || quitInFlight) {
    throw new Error("请先停止录音或等待连接完成。");
  }
  localSetupInFlight = true;
  try {
    const { server, recording_token: token } = config;
    if (action === "start") {
      const state = await probe(send, server, token);
      if (state === "unsupported") throw new Error("此端口的服务不支持桌面录音，请先更新现有后端。");
      if (state === "offline") {
        await startLocalBackend(send, server, storage(), null, progress, token);
      }
    } else {
      const { response } = await dialog.showMessageBox(window, {
        type: "question", buttons: [translateRecorder("取消", trayLanguage), translateRecorder("关闭本地后端", trayLanguage)],
        cancelId: 0, defaultId: 0, message: translateRecorder("关闭后，本机服务及其他设备的连接将中断。", trayLanguage),
      });
      if (response !== 1) return status();
      const res = await send(server + "/api/admin/desktop/shutdown", {
        method: "POST", headers: backendAdminHeaders(config, true), body: "{}",
        redirect: "error", signal: AbortSignal.timeout(8000),
      });
      if (res.status === 404 || res.status === 405) throw new Error("请先将本地后端更新到 1.7.4 或更高版本。");
      if (!res.ok || !(await res.json()).stopping) throw new Error("无法关闭本地后端，请检查管理权限及更新状态。");
      await queue?.deactivate();
      await waitForLocalExit(server);
    }
  } finally {
    localSetupInFlight = false;
    await checkHealth();
  }
  return status();
}

async function waitForLocalExit(server) {
  for (let i = 0; i < 60; i++) {
    await new Promise(resolve => setTimeout(resolve, 500));
    try {
      await send(server + "/", { redirect: "manual", signal: AbortSignal.timeout(1000) });
    } catch (error) {
      if (error.cause?.code === "ECONNREFUSED") return;
    }
  }
  throw new Error("本地后端尚未确认退出，请稍后查看连接状态。");
}

function registerIpc() {
  handle("control-local", controlLocal);
  handle("status", status);
  handle("language", lang => {
    if (lang === "zh" || lang === "en") {
      trayLanguage = lang;
      updateTrayMenu();
    }
  });
  handle("check-local", async () => {
    if (recording || voiceSampleActive || connection || localSetupInFlight) {
      throw new Error("请先停止录音或等待连接完成。");
    }
    localSetupInFlight = true;
    try {
      const probed = await probe(send, LOCAL_SERVER);
      if (probed !== "offline") {
        return await finishLocalProbe(probed);
      }
      const found = await findLocalBackend(storage());
      if (!found) {
        return { state: "not_installed", targetDir: path.join(storage(), "backend") };
      }
      const started = await startLocalBackend(send, LOCAL_SERVER, storage(), found, progress);
      return await finishLocalProbe(started);
    } finally {
      localSetupInFlight = false;
    }
  });
  handle("install-local", async () => {
    if (recording || voiceSampleActive || connection || localSetupInFlight) {
      throw new Error("请先停止录音或等待连接完成。");
    }
    localSetupInFlight = true;
    try {
      const probed = await probe(send, LOCAL_SERVER);
      if (probed !== "offline") {
        return await finishLocalProbe(probed);
      }
      const destination = path.join(storage(), "backend");
      await installLatest(send, storage(), destination, resources(), progress);
      await fs.writeFile(path.join(destination, ".locket-recorder-ready"), "", { mode: 0o600 });
      const found = await findLocalBackend(storage());
      const started = await startLocalBackend(send, LOCAL_SERVER, storage(), found, progress);
      return await finishLocalProbe(started);
    } finally {
      localSetupInFlight = false;
    }
  });
  handle("pair", async url => selectConfig(await claimPairing(send, url)));
  handle("connect", connect);
  handle("flush-result", (id, error) => {
    if (flushRequest?.id !== id) return;
    if (error) flushRequest.reject(new Error(String(error)));
    else flushRequest.resolve();
  });
  handle("recording", async value => {
    if (value === true) {
      if (quitting || quitInFlight || clientUpdateInFlight || localSetupInFlight) throw new Error("正在退出或更新，请稍后再试。");
      if (voiceSampleActive) throw new Error("正在录制声纹，请先完成或取消。");
      if (!connected || !queue) throw new Error("请先连接 Locket 服务。");
      if (recording) return;
      recording = true;
      updateTrayMenu();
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
  handle("enqueue", async (pcm, at, id, final) => {
    if ((!recording && !voiceSampleActive) || !queue) throw new Error("请先开始录音。");
    await queue.enqueue(pcm, at, id, final);
    if (final !== false) void queue.pump().catch(() => {});
  });
  handle("set-offline-minutes", minutes => {
    offlineMinutes = OFFLINE_MINUTES_CHOICES.includes(minutes) ? minutes : 60;
    queue?.setMaxBytes(offlineBytes());
    return offlineMinutes;
  });
  handle("uninstall", async () => {
    if (process.platform !== "win32") return;
    const t = text => translateRecorder(text, trayLanguage);
    const portable = isWindowsPortableInstall(process.execPath);
    const { response } = await dialog.showMessageBox({
      type: "info", defaultId: 0, cancelId: 0,
      buttons: [t("取消"), t(portable ? "打开程序目录" : "打开已安装的应用")],
      message: t(portable ? "便携版请退出客户端后删除解压目录。请先确认录音已上传。"
        : "请先确认录音已上传并退出客户端，再在已安装的应用中卸载 Locket Recorder。本机后端单独卸载。"),
    });
    if (response !== 1) return;
    if (portable) shell.showItemInFolder(process.execPath);
    else await shell.openExternal("ms-settings:appsfeatures");
  });
  handle("open-logs", async () => {
    const error = await shell.openPath(storage());
    if (error) throw new Error("无法打开日志目录。");
  });
  handle("open-failed-recordings", async () => {
    if (!queue) return;
    const error = await shell.openPath(queue.failedDir);
    if (error) throw new Error("无法打开保存发送失败录音的目录。");
  });
  handle("retry", async () => {
    if (!connected || !queue) throw new Error("请先连接 Locket 服务。");
    queue.start();
    await queue.pump();
  });
  handle("open-console", async (targetPath = "/console/overview") => {
    if (config?.mode === "local" && isDefaultLocal(config)
        && (lastProbe === "protected" || (!config.console && !config.console_token))) {
      await shell.openExternal(`${LOCAL_SERVER}/#/console/overview`);
      return;
    }
    if (!(config?.console || config?.console_token)) throw new Error("此配置没有控制台权限。");
    if (!connected && !["paused", "disabled", "storage"].includes(lastProbe)) throw new Error("请先连接 Locket 服务。");
    const safePath = typeof targetPath === "string" && targetPath.startsWith("/") ? targetPath : "/console/overview";
    await shell.openExternal(consoleUrl(config, safePath));
  });
  handle("open-local-console", async () => {
    const platform = process.platform === "win32" ? "windows" : "macos";
    await shell.openExternal(`${LOCAL_SERVER}/#/console/devices?tab=desktop&platform=${platform}`);
  });
  handle("copy-console-token", () => {
    if (!config?.console_token) throw new Error("此配置不包含控制台令牌。");
    clipboard.writeText(config.console_token);
  });
  handle("check-client-update", async () => {
    const portable = process.platform === "win32" ? isWindowsPortableInstall(process.execPath) : false;
    const result = await checkClientUpdate(send, APP_VERSION, process.platform, process.arch, {
      portable,
      isPackaged: app.isPackaged,
      electronVersion: process.versions.electron,
      resourcesPath: process.resourcesPath,
    });
    lastClientUpdate = result;
    return result;
  });
  handle("client-update-script", async action => {
    const script = clientUpdateScript();
    if (!script) return;
    if (action === "copy") clipboard.writeText(script.command);
    if (action === "open") await shell.openExternal(script.url);
  });
  handle("apply-client-update", async () => {
    if (clientUpdateInFlight || voiceSampleActive || localSetupInFlight || quitting || quitInFlight) {
      throw new Error("当前正在执行其他任务，请稍后再试。");
    }
    clientUpdateInFlight = true;
    updateTrayMenu();
    try {
      const portable = process.platform === "win32" ? isWindowsPortableInstall(process.execPath) : false;
      const info = lastClientUpdate?.available
        ? lastClientUpdate
        : await checkClientUpdate(send, APP_VERSION, process.platform, process.arch, {
            portable,
            isPackaged: app.isPackaged,
            electronVersion: process.versions.electron,
            resourcesPath: process.resourcesPath,
          });
      if (!info.available) {
        return { relaunching: false, upToDate: true, latestVersion: info.latestVersion };
      }
      if (!info.canAutoUpdate) {
        throw new Error(info.reason || "当前系统暂不支持自动更新客户端，请前往 GitHub Releases 手动下载。");
      }
      const downloaded = await downloadRecorderAsset(send, info, undefined, clientUpdateProgress);
      try {
        if (recording || flushRequest) {
          clientUpdateProgress("正在保存录音尾段，保存后将安装更新…", true);
          await flushRecording();
        }
        await fs.writeFile(pendingUpdatePath(), info.latestVersion, { mode: 0o600 });
        await applyClientUpdate({
          ...downloaded,
          platform: process.platform,
          execPath: process.execPath,
          resourcesPath: process.resourcesPath,
          isPackaged: app.isPackaged,
          pid: process.pid,
          onProgress: clientUpdateProgress,
        });
      } catch (error) {
        await fs.rm(pendingUpdatePath(), { force: true }).catch(() => {});
        await fs.rm(downloaded.tempDir, { recursive: true, force: true }).catch(() => {});
        throw error;
      }
      quitting = true;
      setTimeout(() => app.quit(), 150);
      return { relaunching: true, targetVersion: info.latestVersion, updateMode: downloaded.updateMode };
    } finally {
      clientUpdateInFlight = false;
      updateTrayMenu();
    }
  });
  handle("check-backend-update", async (force = true) => {
    if (!config) throw new Error("请先连接 Locket 服务。");
    if (!canManageBackend(config)) throw new Error("此客户端没有后端管理权限，无法更新后端。");
    const info = await checkBackendUpdate(send, config, { force: Boolean(force) });
    return { ...info, reinstall: config.mode === "local" && legacyUpgrade(info) };
  });
  handle("apply-backend-update", async () => {
    if (!config) throw new Error("请先连接 Locket 服务。");
    if (!canManageBackend(config)) throw new Error("此客户端没有后端管理权限，无法更新后端。");
    if (config.mode === "local") {
      if (localSetupInFlight || recording || voiceSampleActive || connection || clientUpdateInFlight || quitting || quitInFlight) {
        throw new Error("请先停止录音或等待连接完成。");
      }
      localSetupInFlight = true;
      try {
        const info = await checkBackendUpdate(send, config, { force: false });
        if (legacyUpgrade(info)) {
          await queue?.status();
          if (upload.pending || upload.uploading) throw new Error("请等待录音全部上传后再重装。");
          const result = await reinstall({
            config, send, storage: storage(), resources: resources(), info, progress,
            confirm: async root => {
              const t = text => translateRecorder(text, trayLanguage);
              const choice = await dialog.showMessageBox(window, {
                type: "warning", title: "Locket", message: t("本次更新需要重新安装本机后端"),
                detail: "v" + info.current_version + " → v" + info.latest_version + "\n" + root + "\n\n" +
                  t("将永久删除此目录内的旧程序、配置、历史记忆、录音、模型和备份。外部目录和客户端录音缓存保留。请先备份需要的资料，安装后重新配置。"),
                buttons: [t("取消"), t("清除并重新安装")], defaultId: 0, cancelId: 0,
                checkboxLabel: t("我确认清除此目录内的全部数据，且无法撤销"), checkboxChecked: false,
              });
              return choice.response === 1 && choice.checkboxChecked;
            },
          });
          if (result.reinstalled) await finishLocalProbe(result.state);
          return result;
        }
        if (isNewerVersion("1.7.0", info.current_version)) throw new Error("安装或版本已变化，请重新检查后端更新。");
      } finally {
        localSetupInFlight = false;
      }
    }
    const result = await applyBackendUpdate(send, config);
    monitor.maintenanceUntil = Date.now() + 90000;
    return result;
  });
  handle("poll-backend-update", async () => {
    if (!config) throw new Error("请先连接 Locket 服务。");
    if (!canManageBackend(config)) throw new Error("此客户端没有后端管理权限，无法更新后端。");
    return pollBackendUpdateStatus(send, config);
  });
  handle("open-release-url", async targetUrl => {
    if (typeof targetUrl !== "string" || !targetUrl.startsWith("https://github.com/gyf2026/locket/releases")) {
      throw new Error("无效的发布页地址。");
    }
    await shell.openExternal(targetUrl);
  });
  handle("voice-sample-active", async active => {
    if (active === true) {
      if (quitting || quitInFlight || clientUpdateInFlight || localSetupInFlight) throw new Error("正在退出或更新，请稍后再试。");
      if (!connected) throw new Error("请先连接 Locket 服务。");
      voiceSampleActive = true;
      if (recording) {
        resumeAfterVoiceSample = true;
        await stopRecording();
      }
      updateTrayMenu();
      return { resume: false };
    }
    voiceSampleActive = false;
    const resume = resumeAfterVoiceSample;
    resumeAfterVoiceSample = false;
    updateTrayMenu();
    return { resume };
  });
  handle("voice-sample-text", async () => {
    if (!config) throw new Error("请先连接 Locket 服务。");
    return fetchSampleText(send, config.server, config.recording_token);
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
        throw new Error(recordingMessages[recordingErrorCode(res)] || data?.error || data?.detail || `声纹样本发送失败（HTTP ${res.status}）`);
      }
      const resume = resumeAfterVoiceSample;
      resumeAfterVoiceSample = false;
      return { ...(data || {}), resume };
    } finally {
      voiceSampleActive = false;
      updateTrayMenu();
    }
  });
  handle("minimize", () => window.minimize());
}

async function initialize() {
  await fs.mkdir(storage(), { recursive: true, mode: 0o700 });
  const pendingVersion = await fs.readFile(pendingUpdatePath(), "utf8").catch(() => "");
  clientUpdateInterrupted = isNewerVersion(pendingVersion, APP_VERSION);
  if (pendingVersion) await fs.rm(pendingUpdatePath(), { force: true }).catch(() => {});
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
  const taskbarIcon = windowsIcons && app.isPackaged
    ? await windowsIcons.prepareWindowsIcon({
      app, shell, execPath: process.execPath, installed: !isWindowsPortableInstall(process.execPath),
    }).catch(error => console.warn("Could not prepare Windows icon:", error.message))
    : null;
  window = new BrowserWindow({
    show: !taskbarIcon,
    width: 580, height: 560, minWidth: 470, minHeight: 430,
    title: "Locket 录音客户端", icon: taskbarIcon || ICON,
    webPreferences: {
      preload: path.join(__dirname, "preload.cjs"),
      sandbox: true, contextIsolation: true, nodeIntegration: false, backgroundThrottling: false,
    },
  });
  if (taskbarIcon) {
    try {
      windowsIcons.setTaskbarIcon(window, taskbarIcon, process.execPath);
    } catch (error) {
      console.warn("Could not update Windows taskbar icon:", error.message);
    }
  }
  window.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  window.webContents.on("will-navigate", event => event.preventDefault());
  window.on("close", closeRecorder);
  window.on("show", updateTrayMenu);
  window.on("hide", updateTrayMenu);
  window.on("minimize", updateTrayMenu);
  window.on("restore", updateTrayMenu);
  window.webContents.on("render-process-gone", () => {
    voiceSampleActive = false;
    resumeAfterVoiceSample = false;
    flushRequest?.reject(new Error("录音进程意外退出，最后一段可能未写盘。"));
    void stopRecording().then(async () => {
      try {
        await queue?.recoverPartial();
      } catch {
        progress("无法恢复上次录音尾段。");
      }
      if (window && !window.isDestroyed() && !quitting) {
        window.webContents.once("did-finish-load", () => progress("录音进程意外退出，最后一段可能未写盘。"));
        window.webContents.reload();
      }
    });
  });
  createTray();
  if (taskbarIcon) window.show();
  await window.loadURL(HOME);
  setInterval(() => { if (queue) void queue.pump().catch(() => {}); }, 2_000).unref();
  setInterval(() => { void checkHealth(); }, HEALTH_CHECK_MS).unref();
}

if (!app.requestSingleInstanceLock() || process.argv.includes("--quit-for-update")) {
  app.quit();
} else {
  app.on("activate", showRecorder);
  app.on("second-instance", (_event, argv) => {
    if (process.platform === "win32" && argv.includes("--quit-for-update")
        && argv[0]?.toLowerCase() === process.execPath.toLowerCase()) {
      app.quit();
      return;
    }
    showRecorder();
  });
  app.on("before-quit", event => {
    if (voiceSampleActive || localSetupInFlight || (clientUpdateInFlight && !quitting)) {
      event.preventDefault();
      window?.show();
      dialog.showErrorBox("Locket", translateRecorder(voiceSampleActive
        ? "正在录制声纹，请先完成或取消。" : "客户端正在更新，请等待更新完成。", trayLanguage));
      return;
    }
    if (!recording && !quitInFlight && !flushRequest) {
      quitting = true;
      return;
    }
    event.preventDefault();
    if (quitInFlight) return;
    quitInFlight = true;
    void flushRecording().then(() => {
      quitInFlight = false;
      quitting = true;
      app.quit();
    }).catch(error => {
      quitInFlight = false;
      dialog.showErrorBox("Locket", translateRecorder(error.message, trayLanguage));
    });
  });
  app.on("window-all-closed", () => app.quit());
  app.whenReady().then(initialize).catch(error => {
    dialog.showErrorBox("Locket", error.message);
    app.quit();
  });
}

"use strict";

const { contextBridge, ipcRenderer } = require("electron");
const call = channel => (...args) => ipcRenderer.invoke(`recorder:${channel}`, ...args);
const on = channel => listener => {
  ipcRenderer.on(`recorder:${channel}`, (_event, data) => listener(data));
};

contextBridge.exposeInMainWorld("locket", {
  status: call("status"),
  controlLocal: call("control-local"),
  localStatus: call("local-status"),
  checkLocal: call("check-local"),
  installLocal: call("install-local"),
  pairWithUrl: call("pair"),
  connect: call("connect"),
  setRecording: call("recording"),
  enqueue: call("enqueue"),
  setOfflineMinutes: call("set-offline-minutes"),
  retry: call("retry"),
  openFailedRecordings: call("open-failed-recordings"),
  windows: process.platform === "win32",
  uninstall: call("uninstall"),
  openLogs: call("open-logs"),
  openConsole: call("open-console"),
  openLocalConsole: call("open-local-console"),
  copyConsoleToken: call("copy-console-token"),
  checkClientUpdate: call("check-client-update"),
  applyClientUpdate: call("apply-client-update"),
  clientUpdateScript: call("client-update-script"),
  checkBackendUpdate: call("check-backend-update"),
  applyBackendUpdate: call("apply-backend-update"),
  pollBackendUpdate: call("poll-backend-update"),
  openReleaseUrl: call("open-release-url"),
  setLanguage: call("language"),
  minimize: call("minimize"),
  setVoiceSampleActive: call("voice-sample-active"),
  voiceSampleText: call("voice-sample-text"),
  uploadVoiceSample: call("voice-sample-upload"),
  onProgress: on("progress"),
  onClientUpdateProgress: on("client-update-progress"),
  onQueue: on("queue"),
  onFlush: on("flush"),
  flushResult: call("flush-result"),
  onStatus: on("status"),
  onToggleRecording: on("toggle-recording"),
});

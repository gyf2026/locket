"use strict";

const { contextBridge, ipcRenderer } = require("electron");
const call = channel => (...args) => ipcRenderer.invoke(`recorder:${channel}`, ...args);
const on = channel => listener => {
  ipcRenderer.on(`recorder:${channel}`, (_event, data) => listener(data));
};

contextBridge.exposeInMainWorld("locket", {
  status: call("status"),
  useLocal: call("use-local"),
  importConfig: call("import"),
  pairWithUrl: call("pair"),
  connect: call("connect"),
  setRecording: call("recording"),
  enqueue: call("enqueue"),
  retry: call("retry"),
  openConsole: call("open-console"),
  copyConsoleToken: call("copy-console-token"),
  minimize: call("minimize"),
  setVoiceSampleActive: call("voice-sample-active"),
  uploadVoiceSample: call("voice-sample-upload"),
  onProgress: on("progress"),
  onQueue: on("queue"),
  onStatus: on("status"),
});

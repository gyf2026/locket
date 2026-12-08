"use strict";

const { isIP } = require("node:net");

const LOOPBACK = new Set(["localhost", "127.0.0.1", "[::1]"]);
const TOKEN = /^lk_[A-Za-z0-9_-]{43}$/;

function privateLan(host) {
  if (host.endsWith(".local")) return true;
  if (isIP(host) !== 4) return false;
  const [first, second] = host.split(".").map(Number);
  return first === 10 || (first === 172 && second >= 16 && second <= 31)
    || (first === 192 && second === 168) || (first === 169 && second === 254);
}

function readConnection(raw) {
  if (raw?.format !== 1 || !["local", "remote"].includes(raw.mode)) {
    throw new Error("无法识别配置文件，请在 Locket 控制台重新下载。");
  }
  let url;
  try {
    url = new URL(raw.server);
  } catch {
    throw new Error("配置文件中的服务器地址无效。");
  }
  const loopback = LOOPBACK.has(url.hostname);
  if (
    !["http:", "https:"].includes(url.protocol) || url.username || url.password
    || url.pathname !== "/" || url.search || url.hash
    || (url.protocol === "http:" && !loopback && !privateLan(url.hostname))
  ) {
    throw new Error("请输入本机、局域网或公网 HTTPS 服务的源地址。");
  }
  const name = typeof raw.name === "string" && /^[A-Za-z0-9_.-]{1,40}$/.test(raw.name) ? raw.name : "recorder";
  if (raw.mode === "local") {
    if (!loopback || raw.recording_token || raw.console_token) {
      throw new Error("本机模式仅接受回环地址，并且无需令牌。");
    }
    return { format: 1, mode: "local", name, server: url.origin, console: raw.console !== false };
  }
  if (typeof raw.recording_token !== "string" || !TOKEN.test(raw.recording_token)) {
    throw new Error("连接另一台设备需要录音上传令牌。");
  }
  if (raw.console_token !== undefined && (typeof raw.console_token !== "string" || !TOKEN.test(raw.console_token))) {
    throw new Error("控制台令牌无效。");
  }
  return {
    format: 1, mode: "remote", name, server: url.origin,
    recording_token: raw.recording_token, console_token: raw.console_token,
  };
}

function connectionStatus(config) {
  return config && {
    mode: config.mode, server: config.server, name: config.name,
    console: Boolean(config.console || config.console_token),
    needsConsoleToken: Boolean(config.console_token),
  };
}

module.exports = { readConnection, connectionStatus };

"use strict";

const { isIP } = require("node:net");
const { errorCode, messages } = require("./recording-errors.cjs");

const LOOPBACK = new Set(["localhost", "127.0.0.1", "::1", "[::1]"]);
const TOKEN = /^lk_[A-Za-z0-9_-]{43}$/;
const VIA_MODES = new Set(["local", "lan", "tailscale", "public", "custom"]);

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
  if (raw.via !== undefined && (typeof raw.via !== "string" || !VIA_MODES.has(raw.via))) {
    throw new Error("无法识别配置文件，请在 Locket 控制台重新下载。");
  }
  if (raw.recording_token !== undefined && (typeof raw.recording_token !== "string" || !TOKEN.test(raw.recording_token))) {
    throw new Error("连接另一台设备需要录音授权令牌。");
  }
  if (raw.console_token !== undefined && (typeof raw.console_token !== "string" || !TOKEN.test(raw.console_token))) {
    throw new Error("控制台令牌无效。");
  }
  if (raw.mode === "local") {
    if (!loopback) {
      throw new Error("本机模式仅接受回环地址。");
    }
    const config = {
      format: 1,
      mode: "local",
      via: raw.via || "local",
      name,
      server: url.origin,
      console: Boolean(raw.console ?? true),
    };
    if (raw.recording_token) config.recording_token = raw.recording_token;
    if (raw.console_token) config.console_token = raw.console_token;
    return config;
  }
  if (!raw.recording_token) {
    throw new Error("连接另一台设备需要录音授权令牌。");
  }
  const inferredVia = loopback ? "local" : privateLan(url.hostname) ? "lan" : "public";
  return {
    format: 1,
    mode: "remote",
    via: raw.via || inferredVia,
    name,
    server: url.origin,
    console: Boolean(raw.console || raw.console_token),
    recording_token: raw.recording_token,
    console_token: raw.console_token,
  };
}

function connectionStatus(config) {
  return config && {
    mode: config.mode,
    via: config.via || (config.mode === "local" ? "local" : "remote"),
    server: config.server,
    name: config.name,
    console: Boolean(config.console || config.console_token),
    needsConsoleToken: Boolean(config.console_token),
    paired: Boolean(config.recording_token),
  };
}

function readPairingUrl(rawInput) {
  const text = typeof rawInput === "string" ? rawInput.trim() : "";
  let url;
  try {
    url = new URL(text);
  } catch {
    throw new Error("请输入控制台生成的一次性配对链接。");
  }
  const loopback = LOOPBACK.has(url.hostname);
  if (
    !["http:", "https:"].includes(url.protocol) || url.username || url.password
    || url.search || url.hash
    || (url.protocol === "http:" && !loopback && !privateLan(url.hostname))
    || !/^\/api\/recordings\/pair\/[A-Za-z0-9_-]{20,80}$/.test(url.pathname)
  ) {
    throw new Error("配对链接格式无效，请粘贴控制台完整的一次性配对链接。");
  }
  return { url: url.origin + url.pathname, server: url.origin };
}

async function claimPairing(send, rawInput) {
  const { url, server } = readPairingUrl(rawInput);
  let res;
  try {
    res = await send(url, {
      method: "POST",
      headers: { "X-Locket-Recorder": "1", Accept: "application/json" },
      redirect: "error",
      credentials: "omit",
      signal: AbortSignal.timeout(15_000),
    });
  } catch {
    throw new Error("暂时无法连接录音服务，请检查网络后重试配对。");
  }
  if (!res.ok) {
    const code = errorCode(res);
    if (code && messages[code]) throw new Error(messages[code]);
    if ([404, 410].includes(res.status)) throw new Error(messages.pairing_expired);
    if (res.status === 409) throw new Error(messages.pairing_conflict);
    throw new Error(`配对失败（HTTP ${res.status}），请检查后端版本或重新生成链接。`);
  }
  let raw;
  try {
    raw = await res.json();
  } catch {
    throw new Error("服务端返回的配对配置无效，请重试。");
  }
  const config = readConnection(raw);
  if (config.server !== server) {
    throw new Error("配对响应中的服务地址与链接不一致。");
  }
  return config;
}

function consoleUrl(config, targetPath = "/console/overview") {
  const normalized = targetPath.startsWith("/") ? targetPath : `/${targetPath}`;
  const base = `${config.server}/#${normalized}`;
  if (!config.console_token) return base;
  const sep = normalized.includes("?") ? "&" : "?";
  return `${base}${sep}token=${encodeURIComponent(config.console_token)}`;
}

function isLoopbackUrl(rawUrl) {
  if (typeof rawUrl !== "string") return false;
  try {
    const parsed = new URL(rawUrl);
    return ["http:", "https:"].includes(parsed.protocol) && LOOPBACK.has(parsed.hostname.toLowerCase());
  } catch {
    return false;
  }
}

module.exports = { readConnection, connectionStatus, readPairingUrl, claimPairing, consoleUrl, isLoopbackUrl };

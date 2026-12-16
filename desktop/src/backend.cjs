"use strict";

const { createHash } = require("node:crypto");
const { spawn } = require("node:child_process");
const { constants } = require("node:fs");
const fs = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const { errorCode, messages } = require("./recording-errors.cjs");

const REPO = "gyf2026/locket";
const STARTUP_TIMEOUT_MS = 120_000;
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

function resolveMirrorPrefix(mirrorEnv = process.env.LOCKET_MIRROR) {
  const raw = typeof mirrorEnv === "string" ? mirrorEnv.trim().replace(/\/+$/, "") : "";
  if (!raw || ["none", "off", "false", "0"].includes(raw.toLowerCase())) return "";
  try {
    const parsed = new URL(raw);
    if (parsed.protocol === "https:" && !parsed.username && !parsed.password && !parsed.search && !parsed.hash) {
      return raw;
    }
  } catch {
    // Invalid prefixes cannot be used as download sources.
  }
  return "";
}

async function fetchWithMirrorFallback(send, url, timeoutMs, mirrorPrefix) {
  let directError;
  try {
    const direct = await send(url, { signal: AbortSignal.timeout(timeoutMs) });
    if (direct?.ok || !mirrorPrefix) return direct;
  } catch (error) {
    if (!mirrorPrefix) throw error;
    directError = error;
  }
  try {
    return await send(`${mirrorPrefix}/${url}`, { signal: AbortSignal.timeout(timeoutMs) });
  } catch (mirrorError) {
    throw directError || mirrorError;
  }
}

function selectRelease(release, platform) {
  if (release.draft || release.prerelease || !/^v\d+\.\d+\.\d+$/.test(release.tag_name)) {
    throw new Error("GitHub 上没有可用的 Locket 正式版。");
  }
  const [major, minor, patch] = release.tag_name.slice(1).split(".").map(Number);
  if (major < 1 || (major === 1 && minor === 0 && patch < 2)) {
    throw new Error("GitHub 最新正式版还不支持桌面录音，请升级到 v1.0.2 或更新版本。");
  }
  const suffix = platform === "win32" ? "zip" : "tar.gz";
  const archive = `locket-${release.tag_name}.${suffix}`;
  const asset = name => {
    const asset = release.assets?.find(item => item.name === name);
    const expected = `https://github.com/${REPO}/releases/download/${release.tag_name}/${name}`;
    if (asset?.browser_download_url !== expected) throw new Error(`正式版缺少附件 ${name}。`);
    return expected;
  };
  return { archive, downloadUrl: asset(archive), checksumsUrl: asset("SHA256SUMS.txt") };
}

function verifyArchive(name, bytes, sums) {
  const expected = sums.split(/\r?\n/).map(line => line.match(/^([a-f0-9]{64}) [ *](.+)$/))
    .find(line => line?.[2] === name)?.[1];
  if (!expected || createHash("sha256").update(bytes).digest("hex") !== expected) {
    throw new Error("后端发布包的 SHA-256 校验失败。");
  }
}

async function probe(send, server, token, capturing) {
  const headers = token ? { Authorization: `Bearer ${token}` } : {};
  try {
    const capture = typeof capturing === "boolean" ? `?capture=${capturing ? "on" : "off"}` : "";
    const reply = await send(server + "/api/recordings/status" + capture, {
      headers, redirect: "error", credentials: "omit", signal: AbortSignal.timeout(3_000),
    });
    if (reply.ok && (await reply.json()).ready === true) return "ready";
    if (reply.status === 507 && errorCode(reply) === "recording_storage_full") return "storage";
    if ([401, 403].includes(reply.status)) return "protected";
    if (reply.status === 503) {
      const code = errorCode(reply);
      if (code === "recording_disabled") return "disabled";
      return code === "recording_unavailable" ? "offline" : "paused";
    }
    return reply.status >= 500 ? "offline" : "unsupported";
  } catch (error) {
    // 刚启动的后端可能还没响应:超时按没连上处理,继续等,别误判成版本不支持而杀掉它。
    if (error && error.name === "TimeoutError") return "offline";
    // Distinguish an unavailable port from an older or non-Locket service when possible.
    try {
      await send(server + "/", { redirect: "manual", signal: AbortSignal.timeout(2_000) });
      return "unsupported";
    } catch {
      return "offline";
    }
  }
}

function localEnvironment(extra = {}) {
  const environment = Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.toUpperCase().startsWith("LOCKET_")));
  if (process.platform === "darwin") {
    environment.PATH = ["/opt/homebrew/bin", "/usr/local/bin", environment.PATH].filter(Boolean).join(":");
  }
  return { ...environment, ...extra };
}

async function runInstaller(command, args, environment, logFile) {
  const output = await fs.open(logFile, "a", 0o600);
  try {
    await new Promise((resolve, reject) => {
      const process = spawn(command, args, {
        env: environment, windowsHide: true, stdio: ["ignore", output.fd, output.fd],
      });
      process.once("error", reject);
      process.once("exit", code => code === 0 ? resolve() : reject(new Error(`安装后端失败（退出码 ${code}），请查看 ${logFile}`)));
    });
  } finally {
    await output.close();
  }
}

async function venvPythonPath(serverDir, platform, canAccess) {
  if (platform === "win32") {
    const hidden = path.join(serverDir, ".venv", "Scripts", "pythonw.exe");
    if (await canAccess(hidden, constants.F_OK)) return hidden;
  }
  return path.join(serverDir, ...(
    platform === "win32" ? [".venv", "Scripts", "python.exe"] : [".venv", "bin", "python"]
  ));
}

async function findLocalBackend(storage, options = {}) {
  const platform = options.platform || process.platform;
  const home = options.home ?? os.homedir();
  const pathEnv = options.pathEnv ?? process.env.PATH ?? "";
  const access = options.access || fs.access;
  const canAccess = (target, mode = constants.F_OK) => access(target, mode).then(() => true, () => false);

  if (storage) {
    const managedRoot = path.join(storage, "backend");
    const managedServer = path.join(managedRoot, "server");
    const managedPython = await venvPythonPath(managedServer, platform, canAccess);
    if (
      await canAccess(path.join(managedRoot, ".locket-recorder-ready"), constants.R_OK)
      && await canAccess(managedPython, constants.F_OK)
    ) {
      return {
        kind: "managed",
        destination: managedRoot,
        cwd: managedServer,
        command: managedPython,
        args: ["-u", "-m", "locket_server", "serve", "--no-browser"],
      };
    }
  }

  if (home) {
    const homeRoot = path.join(home, "Locket");
    const homeServer = path.join(homeRoot, "server");
    const homePython = await venvPythonPath(homeServer, platform, canAccess);
    if (
      await canAccess(homePython, constants.F_OK)
      && await canAccess(path.join(homeServer, "pyproject.toml"), constants.F_OK)
    ) {
      return {
        kind: "user-home",
        destination: homeRoot,
        cwd: homeServer,
        command: homePython,
        args: ["-u", "-m", "locket_server", "serve", "--no-browser"],
      };
    }
  }

  const sep = options.pathDelimiter || (platform === "win32" ? ";" : ":");
  const extraDirs = [
    ...(home ? [path.join(home, ".local", "bin")] : []),
    ...(platform === "darwin" ? ["/opt/homebrew/bin", "/usr/local/bin"] : []),
  ];
  const explicitPathDirs = Array.isArray(options.pathDirs)
    ? options.pathDirs
    : pathEnv.split(sep).filter(Boolean);
  const searchDirs = [...new Set([
    ...explicitPathDirs,
    ...extraDirs,
  ])];
  const names = platform === "win32" ? ["locket.exe", "locket.cmd", "locket.bat"] : ["locket"];
  const mode = platform === "win32" ? constants.F_OK : constants.X_OK;
  for (const dir of searchDirs) {
    for (const name of names) {
      const candidate = path.join(dir, name);
      if (await canAccess(candidate, mode)) {
        return {
          kind: "path",
          cwd: storage || home || process.cwd(),
          command: candidate,
          args: ["serve", "--no-browser"],
        };
      }
    }
  }
  return null;
}

async function downloadReleaseArchive(send, platform, onProgress, mirrorEnv) {
  onProgress?.("正在获取 GitHub 最新正式版…");
  const mirrorPrefix = resolveMirrorPrefix(mirrorEnv);
  const request = (url, timeoutMs) => fetchWithMirrorFallback(send, url, timeoutMs, mirrorPrefix);
  const response = await send(`https://api.github.com/repos/${REPO}/releases/latest`, {
    signal: AbortSignal.timeout(20_000),
  });
  if (!response?.ok) throw new Error("无法读取 GitHub 正式版，请检查网络连接。");
  const { archive, downloadUrl, checksumsUrl } = selectRelease(await response.json(), platform);
  const checksums = await send(checksumsUrl, { signal: AbortSignal.timeout(20_000) }).catch(() => null);
  if (!checksums?.ok) throw new Error("无法从 GitHub 获取校验文件，请检查网络或手动下载安装。");
  const payload = await request(downloadUrl, 120_000);
  if (!payload?.ok) throw new Error("无法下载后端发布包。");
  const bytes = Buffer.from(await payload.arrayBuffer());
  verifyArchive(archive, bytes, await checksums.text());
  return { archive, bytes };
}

async function installLatest(send, storage, destination, resources, onProgress, options = {}) {
  const platform = options.platform || process.platform;
  const { archive, bytes } = options.verifiedArchive || await downloadReleaseArchive(send, platform, onProgress, options.mirror);
  const temp = await fs.mkdtemp(path.join(os.tmpdir(), "locket-recorder-"));
  try {
    const file = path.join(temp, archive);
    await fs.writeFile(file, bytes, { mode: 0o600 });
    onProgress?.("正在安装 Python 和后端依赖，首次安装可能需要几分钟…");
    const windows = platform === "win32";
    const script = path.join(resources, windows ? "install.ps1" : "install.sh");
    const env = localEnvironment({
      LOCKET_HOME: destination, LOCKET_ARCHIVE: file, LOCKET_DEFAULTS: "1", LOCKET_NO_START: "1",
    });
    await runInstaller(
      windows ? "powershell.exe" : "/bin/sh",
      windows ? ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script] : [script],
      env,
      path.join(storage, "backend-install.log"),
    );
  } finally {
    await fs.rm(temp, { recursive: true, force: true });
  }
}

async function startLocalBackend(send, server, storage, backend, onProgress, token) {
  const target = backend || await findLocalBackend(storage);
  if (!target) throw new Error("未找到本机 Locket 后端。");
  onProgress?.("正在启动本机 Locket 后端…");
  await fs.mkdir(storage, { recursive: true, mode: 0o700 });
  const output = await fs.open(path.join(storage, "backend.log"), "a", 0o600);
  let failure = "";
  const isWinCmd = process.platform === "win32" && /\.(cmd|bat)$/i.test(target.command);
  const spawnCmd = isWinCmd ? (process.env.ComSpec || "cmd.exe") : target.command;
  const spawnArgs = isWinCmd ? ["/d", "/c", target.command, ...target.args] : target.args;
  try {
    const child = spawn(spawnCmd, spawnArgs, {
      // Use pythonw for Windows venvs and keep the server outside the recorder's process job.
      cwd: target.cwd, env: localEnvironment(), detached: true, windowsHide: true,
      stdio: ["ignore", output.fd, output.fd],
    });
    child.once("error", error => { failure = error.code || error.name; });
    child.once("exit", (code, signal) => { failure = signal || String(code); });
    child.unref();
    const deadline = Date.now() + STARTUP_TIMEOUT_MS;
    while (!failure && Date.now() < deadline) {
      const result = await probe(send, server, token);
      if (result === "ready" || result === "protected" || result === "paused" || result === "disabled" || result === "storage") return result;
      if (result === "unsupported") {
        child.kill();
        throw new Error("此端口的服务不支持桌面录音，请先更新现有后端。");
      }
      await sleep(1_000);
    }
    if (!failure) {
      // The managed child never opened its port. Stop only the instance launched by this attempt.
      child.kill();
    }
  } finally {
    await output.close();
  }
  const detail = failure ? "（" + failure + "）" : "";
  throw new Error(`本机后端尚未就绪${detail}，请查看 ${path.join(storage, "backend.log")}。`);
}

async function ensureLocalBackend(send, server, storage, resources, onProgress, token) {
  const status = await probe(send, server, token);
  if (status === "ready") return;
  if (status === "protected") {
    throw new Error(token ? "录音授权已失效，请点击右上角「重新授权」。" : "本机服务已开启令牌保护，请从控制台生成一次性配对链接并粘贴完成授权。");
  }
  if (status === "storage") throw new Error(messages.recording_storage_full);
  if (status === "paused" || status === "disabled") throw new Error(messages[status === "paused" ? "recording_paused" : "recording_disabled"]);
  if (status === "unsupported") throw new Error("此端口的服务不支持桌面录音，请先更新现有后端。");
  if (server !== "http://127.0.0.1:8765") throw new Error("此地址未运行后端，请确认已有服务的端口。");

  let backend = await findLocalBackend(storage);
  if (!backend) {
    const destination = path.join(storage, "backend");
    await installLatest(send, storage, destination, resources, onProgress);
    await fs.writeFile(path.join(destination, ".locket-recorder-ready"), "", { mode: 0o600 });
    backend = await findLocalBackend(storage);
  }
  const started = await startLocalBackend(send, server, storage, backend, onProgress, token);
  if (started === "protected") {
    throw new Error(token ? "录音授权已失效，请点击右上角「重新授权」。" : "本机服务已开启令牌保护，请从控制台生成一次性配对链接并粘贴完成授权。");
  }
  if (started === "storage") throw new Error(messages.recording_storage_full);
  if (started === "paused" || started === "disabled") {
    throw new Error(messages[started === "paused" ? "recording_paused" : "recording_disabled"]);
  }
}

module.exports = {
  REPO,
  downloadReleaseArchive,
  ensureLocalBackend,
  fetchWithMirrorFallback,
  findLocalBackend,
  installLatest,
  localEnvironment,
  probe,
  resolveMirrorPrefix,
  selectRelease,
  startLocalBackend,
  verifyArchive,
};

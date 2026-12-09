"use strict";

const { execFile, spawn } = require("node:child_process");
const { constants, existsSync } = require("node:fs");
const fs = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const { promisify } = require("node:util");
const {
  REPO,
  fetchWithMirrorFallback,
  resolveMirrorPrefix,
  verifyArchive,
} = require("./backend.cjs");

const execFileAsync = promisify(execFile);
const SEMVER_RE = /^[vV]?(\d+)\.(\d+)\.(\d+)$/;

function parseSemver(raw) {
  const m = SEMVER_RE.exec(typeof raw === "string" ? raw.trim() : "");
  if (!m) return null;
  return [Number(m[1]), Number(m[2]), Number(m[3])];
}

function isNewerVersion(candidate, current) {
  const cand = parseSemver(candidate);
  const curr = parseSemver(current);
  if (!cand || !curr) return false;
  for (let i = 0; i < 3; i += 1) {
    if (cand[i] !== curr[i]) return cand[i] > curr[i];
  }
  return false;
}

function isWindowsPortableInstall(execPath, exists = existsSync) {
  if (!execPath) return true;
  const dir = path.dirname(execPath);
  return !exists(path.join(dir, "unins000.exe"));
}

function resolveMacAppBundle(execPath) {
  if (!execPath) return null;
  const normalized = path.posix.resolve(String(execPath).replace(/\\/g, "/"));
  const parts = normalized.split("/");
  for (let i = parts.length - 1; i >= 0; i -= 1) {
    if (parts[i].endsWith(".app")) {
      return parts.slice(0, i + 1).join("/") || "/";
    }
  }
  return null;
}

function expectedAssetCandidates(platform, arch, portable = false) {
  if (platform === "darwin") {
    if (arch === "arm64") return ["recorder-locket-macos-arm64.zip"];
    if (arch === "x64") return ["recorder-locket-macos-x64.zip"];
    return [];
  }
  if (platform === "win32") {
    if (arch !== "x64") return [];
    return portable
      ? ["recorder-locket-windows-x64.zip"]
      : ["recorder-locket-windows-x64-setup.exe", "recorder-locket-windows-x64.zip"];
  }
  if (platform === "linux") {
    if (arch === "arm64" || arch === "x64") {
      return [`recorder-locket-linux-${arch}.tar.gz`];
    }
    return [];
  }
  return [];
}

function selectRecorderRelease(release, platform, arch, { portable = false } = {}) {
  if (!release || release.draft || release.prerelease || !parseSemver(release.tag_name)) {
    throw new Error("GitHub 上没有可用的 Locket 正式版。");
  }
  const tag = String(release.tag_name).trim();
  const releaseUrl = `https://github.com/${REPO}/releases/tag/${tag}`;
  const assets = Array.isArray(release.assets) ? release.assets : [];
  const findStrict = name => {
    const found = assets.find(item => item?.name === name);
    const expected = `https://github.com/${REPO}/releases/download/${tag}/${name}`;
    return found?.browser_download_url === expected ? expected : null;
  };

  const candidates = expectedAssetCandidates(platform, arch, portable);
  let assetName = null;
  let downloadUrl = null;
  for (const name of candidates) {
    const url = findStrict(name);
    if (url) {
      assetName = name;
      downloadUrl = url;
      break;
    }
  }
  const checksumsUrl = findStrict("SHA256SUMS.txt");
  if (!assetName || !downloadUrl || !checksumsUrl) {
    return {
      tag,
      version: tag.replace(/^[vV]/, ""),
      releaseUrl,
      assetName,
      downloadUrl,
      checksumsUrl,
      canAutoUpdate: false,
      reason: "当前系统暂未提供自动更新包，请前往 GitHub Releases 手动下载。",
    };
  }
  return {
    tag,
    version: tag.replace(/^[vV]/, ""),
    releaseUrl,
    assetName,
    downloadUrl,
    checksumsUrl,
    canAutoUpdate: true,
    reason: "",
  };
}

async function checkClientUpdate(send, currentVersion, platform, arch, options = {}) {
  const { portable = false, isPackaged = true, mirrorEnv } = options;
  const mirrorPrefix = resolveMirrorPrefix(mirrorEnv);
  const response = await fetchWithMirrorFallback(
    send,
    `https://api.github.com/repos/${REPO}/releases/latest`,
    15_000,
    mirrorPrefix,
  );
  if (!response?.ok) {
    throw new Error("无法检查客户端更新，请检查网络连接。");
  }
  const release = await response.json();
  const info = selectRecorderRelease(release, platform, arch, { portable });
  const available = isNewerVersion(info.version, currentVersion);
  let canAutoUpdate = available && info.canAutoUpdate;
  let reason = info.reason;
  if (available && !isPackaged) {
    canAutoUpdate = false;
    reason = "当前为源码开发模式，请通过 git pull 更新或下载正式安装包。";
  }
  return {
    currentVersion,
    latestVersion: info.version,
    tag: info.tag,
    available,
    canAutoUpdate,
    reason,
    releaseUrl: info.releaseUrl,
    assetName: info.assetName,
    downloadUrl: info.downloadUrl,
    checksumsUrl: info.checksumsUrl,
  };
}

async function downloadRecorderAsset(send, info, mirrorEnv, onProgress) {
  if (!info?.downloadUrl || !info?.checksumsUrl || !info?.assetName) {
    throw new Error(info?.reason || "当前发行版缺少可用的客户端更新包。");
  }
  onProgress?.("正在下载客户端更新包…");
  const mirrorPrefix = resolveMirrorPrefix(mirrorEnv);
  const [payload, checksums] = await Promise.all([
    fetchWithMirrorFallback(send, info.downloadUrl, 120_000, mirrorPrefix),
    fetchWithMirrorFallback(send, info.checksumsUrl, 20_000, mirrorPrefix),
  ]);
  if (!payload?.ok || !checksums?.ok) {
    throw new Error("无法下载客户端更新包或校验文件。");
  }
  const bytes = Buffer.from(await payload.arrayBuffer());
  verifyArchive(info.assetName, bytes, await checksums.text());

  const tempDir = await fs.mkdtemp(path.join(os.tmpdir(), "locket-client-update-"));
  const assetPath = path.join(tempDir, info.assetName);
  await fs.writeFile(assetPath, bytes, { mode: 0o600 });
  return { tempDir, assetPath, assetName: info.assetName };
}

function psSingleQuote(value) {
  return `'${String(value).replace(/'/g, "''")}'`;
}

function spawnDetached(command, args) {
  const child = spawn(command, args, {
    detached: true,
    windowsHide: true,
    stdio: "ignore",
  });
  child.unref();
}

async function applyClientUpdate({
  tempDir,
  assetPath,
  assetName,
  platform = process.platform,
  execPath = process.execPath,
  isPackaged = true,
  pid = process.pid,
  onProgress,
}) {
  if (!isPackaged) {
    await fs.rm(tempDir, { recursive: true, force: true }).catch(() => {});
    throw new Error("当前为源码开发模式，无法自动替换客户端程序。");
  }
  onProgress?.("正在准备安装客户端更新…");

  if (platform === "darwin") {
    const targetApp = resolveMacAppBundle(execPath);
    if (!targetApp) {
      throw new Error("无法定位 Locket Recorder.app 安装目录，请前往 GitHub Releases 手动更新。");
    }
    const appDir = path.dirname(targetApp);
    await fs.access(appDir, constants.W_OK).catch(() => {
      throw new Error(`没有写入 ${appDir} 的权限，请手动下载更新或将应用移至可写目录。`);
    });
    const extractDir = path.join(tempDir, "extract");
    await fs.mkdir(extractDir, { recursive: true });
    await execFileAsync("ditto", ["-x", "-k", assetPath, extractDir]);
    const extractedApp = path.join(extractDir, "Locket Recorder.app");
    if (!existsSync(extractedApp)) {
      throw new Error("更新包中未找到 Locket Recorder.app。");
    }
    await execFileAsync("xattr", ["-dr", "com.apple.quarantine", extractedApp]).catch(() => {});
    const scriptPath = path.join(tempDir, "apply-update.sh");
    const appName = path.basename(targetApp);
    const script = [
      "#!/bin/sh",
      "set -eu",
      `PID=${Number(pid)}`,
      "i=0",
      'while kill -0 "$PID" 2>/dev/null && [ "$i" -lt 60 ]; do sleep 0.5; i=$((i+1)); done',
      `TARGET=${JSON.stringify(targetApp)}`,
      `NEW_APP=${JSON.stringify(extractedApp)}`,
      `OLD_APP=${JSON.stringify(path.join(appDir, `.${appName}.old-${pid}`))}`,
      `STAGE_APP=${JSON.stringify(path.join(appDir, `.${appName}.new-${pid}`))}`,
      'rm -rf "$STAGE_APP" "$OLD_APP"',
      'ditto "$NEW_APP" "$STAGE_APP"',
      'if [ -e "$TARGET" ]; then mv "$TARGET" "$OLD_APP"; fi',
      'if mv "$STAGE_APP" "$TARGET"; then rm -rf "$OLD_APP"; else [ -e "$OLD_APP" ] && mv "$OLD_APP" "$TARGET" || true; rm -rf "$STAGE_APP"; exit 1; fi',
      'xattr -dr com.apple.quarantine "$TARGET" 2>/dev/null || true',
      `rm -rf ${JSON.stringify(tempDir)}`,
      'open -a "$TARGET" >/dev/null 2>&1 || open "$TARGET" >/dev/null 2>&1 || true',
      "",
    ].join("\n");
    await fs.writeFile(scriptPath, script, { mode: 0o700 });
    spawnDetached("/bin/sh", [scriptPath]);
    return { relaunching: true };
  }

  if (platform === "win32") {
    const appDir = path.dirname(execPath);
    const exeName = path.basename(execPath);
    const scriptPath = path.join(tempDir, "apply-update.ps1");
    if (assetName.endsWith("-setup.exe")) {
      const installedExe = path.join(appDir, exeName);
      const ps = [
        "$ErrorActionPreference = 'Stop'",
        `$targetPid = ${Number(pid)}`,
        "for ($i = 0; $i -lt 60; $i++) { if (-not (Get-Process -Id $targetPid -ErrorAction SilentlyContinue)) { break }; Start-Sleep -Milliseconds 500 }",
        `$proc = Start-Process -FilePath ${psSingleQuote(assetPath)} -ArgumentList '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP-' -Wait -PassThru`,
        "if ($proc.ExitCode -ne 0) { exit $proc.ExitCode }",
        `if (Test-Path -LiteralPath ${psSingleQuote(installedExe)}) { Start-Process -FilePath ${psSingleQuote(installedExe)} | Out-Null }`,
        `Remove-Item -LiteralPath ${psSingleQuote(tempDir)} -Recurse -Force -ErrorAction SilentlyContinue`,
        "",
      ].join("\r\n");
      await fs.writeFile(scriptPath, ps, "utf8");
      spawnDetached("powershell.exe", ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", scriptPath]);
      return { relaunching: true };
    }

    const extractDir = path.join(tempDir, "extract");
    await fs.mkdir(extractDir, { recursive: true });
    await execFileAsync("powershell.exe", [
      "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
      `Expand-Archive -LiteralPath ${psSingleQuote(assetPath)} -DestinationPath ${psSingleQuote(extractDir)} -Force`,
    ]);
    let sourceDir = extractDir;
    if (!existsSync(path.join(sourceDir, exeName))) {
      const nested = path.join(extractDir, "Locket Recorder");
      if (existsSync(path.join(nested, exeName))) sourceDir = nested;
    }
    if (!existsSync(path.join(sourceDir, exeName))) {
      throw new Error("便携版更新包中未找到 Locket Recorder.exe。");
    }
    const backupDir = path.join(tempDir, "backup");
    const ps = [
      "$ErrorActionPreference = 'Stop'",
      `$targetPid = ${Number(pid)}`,
      "for ($i = 0; $i -lt 60; $i++) { if (-not (Get-Process -Id $targetPid -ErrorAction SilentlyContinue)) { break }; Start-Sleep -Milliseconds 500 }",
      `$appDir = ${psSingleQuote(appDir)}`,
      `$sourceDir = ${psSingleQuote(sourceDir)}`,
      `$backupDir = ${psSingleQuote(backupDir)}`,
      "New-Item -ItemType Directory -Path $backupDir -Force | Out-Null",
      "try {",
      "  Get-ChildItem -LiteralPath $appDir -Force | Where-Object { $_.Name -ne 'resources' } | ForEach-Object { Move-Item -LiteralPath $_.FullName -Destination (Join-Path $backupDir $_.Name) -Force }",
      "  if (Test-Path -LiteralPath (Join-Path $appDir 'resources')) { Move-Item -LiteralPath (Join-Path $appDir 'resources') -Destination (Join-Path $backupDir 'resources') -Force }",
      "  Copy-Item -Path (Join-Path $sourceDir '*') -Destination $appDir -Recurse -Force",
      "} catch {",
      "  Get-ChildItem -LiteralPath $backupDir -Force | ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $appDir -Recurse -Force }",
      "  throw",
      "}",
      `Start-Process -FilePath ${psSingleQuote(path.join(appDir, exeName))} | Out-Null`,
      `Remove-Item -LiteralPath ${psSingleQuote(tempDir)} -Recurse -Force -ErrorAction SilentlyContinue`,
      "",
    ].join("\r\n");
    await fs.writeFile(scriptPath, ps, "utf8");
    spawnDetached("powershell.exe", ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", scriptPath]);
    return { relaunching: true };
  }

  if (platform === "linux") {
    const appDir = path.dirname(execPath);
    const exeName = path.basename(execPath);
    await fs.access(appDir, constants.W_OK).catch(() => {
      throw new Error(`没有写入 ${appDir} 的权限，请手动下载更新。`);
    });
    const extractDir = path.join(tempDir, "extract");
    await fs.mkdir(extractDir, { recursive: true });
    await execFileAsync("tar", ["-xzf", assetPath, "-C", extractDir]);
    const entries = await fs.readdir(extractDir);
    let sourceDir = extractDir;
    if (!existsSync(path.join(sourceDir, exeName)) && entries.length === 1) {
      const candidate = path.join(extractDir, entries[0]);
      if (existsSync(path.join(candidate, exeName))) sourceDir = candidate;
    }
    if (!existsSync(path.join(sourceDir, exeName))) {
      throw new Error("Linux 更新包中未找到可执行程序。");
    }
    const parentDir = path.dirname(appDir);
    const dirName = path.basename(appDir);
    const scriptPath = path.join(tempDir, "apply-update.sh");
    const script = [
      "#!/bin/sh",
      "set -eu",
      `PID=${Number(pid)}`,
      "i=0",
      'while kill -0 "$PID" 2>/dev/null && [ "$i" -lt 60 ]; do sleep 0.5; i=$((i+1)); done',
      `TARGET=${JSON.stringify(appDir)}`,
      `NEW_DIR=${JSON.stringify(sourceDir)}`,
      `OLD_DIR=${JSON.stringify(path.join(parentDir, `.${dirName}.old-${pid}`))}`,
      `STAGE_DIR=${JSON.stringify(path.join(parentDir, `.${dirName}.new-${pid}`))}`,
      'rm -rf "$STAGE_DIR" "$OLD_DIR"',
      'cp -a "$NEW_DIR" "$STAGE_DIR"',
      'if [ -e "$TARGET" ]; then mv "$TARGET" "$OLD_DIR"; fi',
      'if mv "$STAGE_DIR" "$TARGET"; then rm -rf "$OLD_DIR"; else [ -e "$OLD_DIR" ] && mv "$OLD_DIR" "$TARGET" || true; rm -rf "$STAGE_DIR"; exit 1; fi',
      `rm -rf ${JSON.stringify(tempDir)}`,
      `${JSON.stringify(path.join(appDir, exeName))} >/dev/null 2>&1 &`,
      "",
    ].join("\n");
    await fs.writeFile(scriptPath, script, { mode: 0o700 });
    spawnDetached("/bin/sh", [scriptPath]);
    return { relaunching: true };
  }

  throw new Error("当前平台暂不支持自动更新客户端，请前往 GitHub Releases 手动下载。");
}

// ---- 后端版本检查与远程/本机触发更新 ----

function canManageBackend(config) {
  return Boolean(config && (config.console || config.console_token));
}

function backendAdminHeaders(config, write = false) {
  const headers = { Accept: "application/json" };
  if (config?.console_token) {
    headers.Authorization = `Bearer ${config.console_token}`;
  }
  if (write) {
    headers["X-Locket-Admin"] = "1";
    headers["Content-Type"] = "application/json";
  }
  return headers;
}

async function readBackendError(res, fallback) {
  if (res.status === 401 || res.status === 403) {
    return "此客户端没有后端管理权限，无法更新后端。";
  }
  try {
    const body = await res.json();
    if (body?.error) return String(body.error);
    if (body?.detail) return String(body.detail);
  } catch {
    // ignore parse failure
  }
  return `${fallback}（HTTP ${res.status}）`;
}

function normalizeBackendUpdate(data) {
  return {
    current_version: data?.current_version || "",
    latest_version: data?.latest_version || null,
    available: Boolean(data?.available),
    can_auto_update: Boolean(data?.can_auto_update),
    auto_update_reason: data?.auto_update_reason || null,
    in_container: Boolean(data?.in_container),
    release_url: data?.release_url || null,
    check_error: data?.check_error || null,
    apply: data?.apply || { state: "idle", message: "", downloaded_bytes: 0, total_bytes: 0 },
  };
}

async function checkBackendUpdate(send, config, { force = true } = {}) {
  if (!canManageBackend(config)) {
    throw new Error("此客户端没有后端管理权限，无法更新后端。");
  }
  const url = `${config.server}${force ? "/api/admin/update/check" : "/api/admin/update"}`;
  const res = await send(url, {
    method: force ? "POST" : "GET",
    headers: backendAdminHeaders(config, force),
    ...(force ? { body: "{}" } : {}),
    redirect: "error",
    credentials: "omit",
    signal: AbortSignal.timeout(25_000),
  });
  if (!res.ok) {
    throw new Error(await readBackendError(res, "检查后端更新失败"));
  }
  return normalizeBackendUpdate(await res.json());
}

async function applyBackendUpdate(send, config) {
  if (!canManageBackend(config)) {
    throw new Error("此客户端没有后端管理权限，无法更新后端。");
  }
  try {
    const res = await send(`${config.server}/api/admin/update/apply`, {
      method: "POST",
      headers: backendAdminHeaders(config, true),
      body: "{}",
      redirect: "error",
      credentials: "omit",
      signal: AbortSignal.timeout(25_000),
    });
    if (!res.ok) {
      throw new Error(await readBackendError(res, "启动后端更新失败"));
    }
    return { restarting: false, status: normalizeBackendUpdate(await res.json()) };
  } catch (err) {
    if (err instanceof TypeError || err?.name === "AbortError") {
      return { restarting: true, status: null };
    }
    throw err;
  }
}

async function pollBackendUpdateStatus(send, config) {
  if (!canManageBackend(config)) {
    throw new Error("此客户端没有后端管理权限，无法更新后端。");
  }
  const res = await send(`${config.server}/api/admin/update`, {
    method: "GET",
    headers: backendAdminHeaders(config, false),
    redirect: "error",
    credentials: "omit",
    signal: AbortSignal.timeout(5_000),
  });
  if (!res.ok) {
    throw new Error(await readBackendError(res, "查询后端更新进度失败"));
  }
  return normalizeBackendUpdate(await res.json());
}

module.exports = {
  applyBackendUpdate,
  applyClientUpdate,
  backendAdminHeaders,
  canManageBackend,
  checkBackendUpdate,
  checkClientUpdate,
  downloadRecorderAsset,
  isNewerVersion,
  isWindowsPortableInstall,
  parseSemver,
  pollBackendUpdateStatus,
  resolveMacAppBundle,
  selectRecorderRelease,
};

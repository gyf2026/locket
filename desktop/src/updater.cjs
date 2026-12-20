"use strict";

const { execFile, spawn } = require("node:child_process");
const { constants, existsSync } = require("node:fs");
const fs = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const { promisify } = require("node:util");
const {
  REPO,
  recorderRelease,
  resolveMirrorPrefix,
  verifyArchive,
} = require("./backend.cjs");

const execFileAsync = promisify(execFile);
const existsOnDisk = process.versions.electron ? require("original-fs").existsSync : existsSync;
const SEMVER_RE = /^[vV]?(\d+)\.(\d+)\.(\d+)$/;
const ASAR_ASSET_NAME = "recorder-locket-app.asar";
const MANIFEST_ASSET_NAME = "recorder-locket-manifest.json";
const DEFAULT_CHUNK_BYTES = 2 * 1024 * 1024;
const DEFAULT_RANGE_CONCURRENCY = 6;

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

function clientUpdateScript(platform = process.platform) {
  const base = `https://raw.githubusercontent.com/${REPO}/main/install-recorder`;
  if (platform === "darwin") {
    return { url: base + ".sh", command: `curl -fsSL ${base}.sh | LOCKET_FULL_INSTALL=1 sh` };
  }
  if (platform === "win32") {
    return { url: base + ".ps1", command: `$env:LOCKET_FULL_INSTALL = '1'; irm ${base}.ps1 | iex` };
  }
  return null;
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
  const findStrictAsset = name => {
    const found = assets.find(item => item?.name === name);
    const expected = `https://github.com/${REPO}/releases/download/${tag}/${name}`;
    if (found?.browser_download_url !== expected) return null;
    return {
      url: expected,
      size: Number.isFinite(Number(found?.size)) ? Number(found.size) : 0,
    };
  };

  const candidates = expectedAssetCandidates(platform, arch, portable);
  let assetName = null;
  let downloadUrl = null;
  let assetSize = 0;
  for (const name of candidates) {
    const found = findStrictAsset(name);
    if (found) {
      assetName = name;
      downloadUrl = found.url;
      assetSize = found.size;
      break;
    }
  }
  const checksumsUrl = findStrictAsset("SHA256SUMS.txt")?.url || null;
  const asarAsset = findStrictAsset(ASAR_ASSET_NAME);
  const manifestUrl = findStrictAsset(MANIFEST_ASSET_NAME)?.url || null;
  if (!assetName || !downloadUrl || !checksumsUrl) {
    return {
      tag,
      version: tag.replace(/^[vV]/, ""),
      releaseUrl,
      assetName,
      downloadUrl,
      assetSize,
      checksumsUrl,
      asarAssetName: asarAsset ? ASAR_ASSET_NAME : null,
      asarDownloadUrl: asarAsset?.url || null,
      asarSize: asarAsset?.size || 0,
      manifestUrl,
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
    assetSize,
    checksumsUrl,
    asarAssetName: asarAsset ? ASAR_ASSET_NAME : null,
    asarDownloadUrl: asarAsset?.url || null,
    asarSize: asarAsset?.size || 0,
    manifestUrl,
    canAutoUpdate: true,
    reason: "",
  };
}

async function checkClientUpdate(send, currentVersion, platform, arch, options = {}) {
  const {
    portable = false,
    isPackaged = true,
    electronVersion = process.versions.electron,
    resourcesPath = process.resourcesPath,
    exists = existsSync,
  } = options;
  const release = await recorderRelease(send, tag => isNewerVersion(tag, currentVersion));
  const info = selectRecorderRelease(release, platform, arch, { portable });
  const available = isNewerVersion(info.version, currentVersion);
  let canAutoUpdate = available && info.canAutoUpdate;
  let reason = available ? info.reason : "";
  if (available && !isPackaged) {
    canAutoUpdate = false;
    reason = "当前为源码开发模式，请通过 git pull 更新或下载正式安装包。";
  }

  let updateMode = "full";
  let kernelUpdateRequired = false;
  let assetName = info.assetName;
  let downloadUrl = info.downloadUrl;
  let assetSize = info.assetSize || 0;
  let targetElectronVersion = "";

  const currentElectron = typeof electronVersion === "string" ? electronVersion.trim() : "";
  const hasAsarFile = Boolean(resourcesPath && exists(path.join(resourcesPath, "app.asar")));
  if (
    canAutoUpdate
    && hasAsarFile
    && currentElectron
  ) {
    if (!info.asarDownloadUrl || !info.manifestUrl) throw new Error("无法验证增量更新清单，请重试。");
    const manifest = await send(info.manifestUrl, { signal: AbortSignal.timeout(15_000) })
      .then(res => res?.ok ? res.json() : null).catch(() => null);
    const runtimeVersion = [2, 3].includes(manifest?.format) ? manifest.runtimeVersion : manifest?.electronVersion;
    const manifestElectron = typeof runtimeVersion === "string" ? runtimeVersion.trim() : "";
    if (manifest?.version !== info.version || ![2, 3].includes(manifest?.format)
        || manifest.asarAsset !== ASAR_ASSET_NAME || manifest.asarSha256 !== release.hashes.get(ASAR_ASSET_NAME)
        || (!manifestElectron && !manifest?.fullUpdateRequired)) {
      throw new Error("无法验证增量更新清单，请重试。");
    }
    const needsShell = manifest.format === 3 && !exists(path.join(resourcesPath, "locket-shell-v3.txt"));
    if (!needsShell && !manifest.fullUpdateRequired) {
      targetElectronVersion = manifestElectron;
      if (manifestElectron === currentElectron) {
        updateMode = "asar";
        assetName = info.asarAssetName;
        downloadUrl = info.asarDownloadUrl;
        assetSize = Number(info.asarSize || manifest.asarSize || 0);
      } else {
        kernelUpdateRequired = true;
      }
    }
  }

  return {
    currentVersion,
    latestVersion: info.version,
    tag: info.tag,
    available,
    canAutoUpdate,
    reason,
    releaseUrl: info.releaseUrl,
    updateMode,
    kernelUpdateRequired,
    currentElectronVersion: currentElectron,
    electronVersion: targetElectronVersion,
    assetName,
    downloadUrl,
    assetSize,
    expectedHash: release.hashes?.get(assetName),
    fullAssetName: info.assetName,
    fullDownloadUrl: info.downloadUrl,
    checksumsUrl: info.checksumsUrl,
  };
}

function formatDownloadProgress(done, total, startedAtMs) {
  if (!total || total <= 0) {
    const doneKb = Math.max(1, Math.round(done / 1024));
    return `正在下载客户端更新包… ${doneKb} KB`;
  }
  const pct = Math.min(100, Math.round((done * 100) / total));
  const sizeText = total >= 1024 * 1024
    ? `${(done / 1048576).toFixed(1)} / ${(total / 1048576).toFixed(1)} MB`
    : `${Math.round(done / 1024)} / ${Math.max(1, Math.round(total / 1024))} KB`;
  const elapsedS = Math.max(0.2, (Date.now() - startedAtMs) / 1000);
  const kbps = Math.round(done / 1024 / elapsedS);
  const speedText = kbps >= 1024 ? `${(kbps / 1024).toFixed(1)} MB/s` : `${kbps} KB/s`;
  return `正在下载客户端更新包… ${sizeText} (${pct}% · ${speedText})`;
}

async function readSingleResponseBytes(response, totalHint, startedAtMs, reportProgress) {
  const headerTotal = Number(response?.headers?.get?.("content-length") || 0);
  const total = headerTotal > 0 ? headerTotal : (Number(totalHint) || 0);
  if (typeof response?.body?.getReader === "function") {
    const reader = response.body.getReader();
    const parts = [];
    let done = 0;
    while (true) {
      const { done: finished, value } = await reader.read();
      if (finished) break;
      const chunk = Buffer.from(value);
      parts.push(chunk);
      done += chunk.length;
      reportProgress(done, total, startedAtMs, false);
    }
    reportProgress(done, total || done, startedAtMs, true);
    return Buffer.concat(parts, done);
  }
  const bytes = Buffer.from(await response.arrayBuffer());
  reportProgress(bytes.length, total || bytes.length, startedAtMs, true);
  return bytes;
}

async function downloadCandidateBytes(send, candidateUrl, options) {
  const { concurrency, chunkBytes, timeoutMs, expectedTotal, reportProgress } = options;
  const startedAtMs = Date.now();
  let total = Number(expectedTotal) || 0;
  let acceptRanges = "";
  let targetUrl = candidateUrl;

  try {
    const headRes = await send(candidateUrl, {
      method: "HEAD",
      redirect: "follow",
      signal: AbortSignal.timeout(10_000),
    });
    if (headRes?.ok) {
      acceptRanges = String(headRes.headers?.get?.("accept-ranges") || "");
      const headLen = Number(headRes.headers?.get?.("content-length") || 0);
      if (Number.isFinite(headLen) && headLen > 0) total = headLen;
      if (typeof headRes.url === "string" && headRes.url) targetUrl = headRes.url;
    }
  } catch {
    // HEAD may be unsupported or blocked; continue to GET fallback below.
  }

  if (acceptRanges.toLowerCase().includes("bytes") && Number.isFinite(total) && total > chunkBytes) {
    const slices = [];
    for (let start = 0; start < total; start += chunkBytes) {
      const end = Math.min(total - 1, start + chunkBytes - 1);
      slices.push({ index: slices.length, start, end });
    }
    const buffers = new Array(slices.length);
    let nextSlice = 0;
    let downloaded = 0;
    let fallbackBytes = null;

    const worker = async () => {
      while (!fallbackBytes) {
        const slice = slices[nextSlice++];
        if (!slice) break;
        const expectedLen = slice.end - slice.start + 1;
        let lastErr = null;
        for (let attempt = 0; attempt < 3; attempt += 1) {
          const sliceUrl = attempt === 0 ? targetUrl : candidateUrl;
          try {
            const res = await send(sliceUrl, {
              method: "GET",
              headers: { Range: `bytes=${slice.start}-${slice.end}` },
              redirect: "follow",
              signal: AbortSignal.timeout(45_000),
            });
            if (res?.status === 200) {
              const full = Buffer.from(await res.arrayBuffer());
              if (full.length === total) {
                fallbackBytes = full;
                reportProgress(total, total, startedAtMs, true);
                return;
              }
              throw new Error(`Unexpected full response length (${full.length}/${total})`);
            }
            if (res?.status !== 206 && !res?.ok) {
              throw new Error(`HTTP ${res?.status || "error"}`);
            }
            const chunk = Buffer.from(await res.arrayBuffer());
            if (chunk.length !== expectedLen) {
              throw new Error(`Incomplete range chunk (${chunk.length}/${expectedLen})`);
            }
            buffers[slice.index] = chunk;
            downloaded += chunk.length;
            reportProgress(Math.min(downloaded, total), total, startedAtMs, false);
            lastErr = null;
            break;
          } catch (err) {
            lastErr = err;
          }
        }
        if (lastErr) throw lastErr;
      }
    };

    await Promise.all(
      Array.from({ length: Math.min(concurrency, slices.length) }, () => worker()),
    );
    if (fallbackBytes) return fallbackBytes;
    reportProgress(total, total, startedAtMs, true);
    return Buffer.concat(buffers, total);
  }

  const res = await send(candidateUrl, { signal: AbortSignal.timeout(timeoutMs) });
  if (!res?.ok) {
    throw new Error(`HTTP ${res?.status || "error"}`);
  }
  return readSingleResponseBytes(res, total, startedAtMs, reportProgress);
}

async function downloadBytesWithRanges(send, url, options = {}) {
  const {
    mirrorPrefix = "",
    concurrency = DEFAULT_RANGE_CONCURRENCY,
    chunkBytes = DEFAULT_CHUNK_BYTES,
    timeoutMs = 120_000,
    expectedTotal = 0,
    onProgress,
  } = options;

  let lastProgressAt = 0;
  const reportProgress = (done, total, startedAtMs, force) => {
    if (!onProgress) return;
    const now = Date.now();
    if (!force && now - lastProgressAt < 200) return;
    lastProgressAt = now;
    onProgress(formatDownloadProgress(done, total, startedAtMs));
  };

  const candidates = mirrorPrefix ? [url, `${mirrorPrefix}/${url}`] : [url];
  let lastError = null;
  for (const candidate of candidates) {
    try {
      return await downloadCandidateBytes(send, candidate, {
        concurrency: Math.max(1, concurrency),
        chunkBytes: Math.max(1024, chunkBytes),
        timeoutMs,
        expectedTotal,
        reportProgress,
      });
    } catch (err) {
      lastError = err;
    }
  }
  throw lastError || new Error("无法下载客户端更新包。");
}

async function downloadRecorderAsset(send, info, mirrorEnv, onProgress) {
  if (!info?.downloadUrl || !info?.checksumsUrl || !info?.assetName) {
    throw new Error(info?.reason || "当前发行版缺少可用的客户端更新包。");
  }
  onProgress?.(info.updateMode === "asar" ? "正在下载增量更新代码包…" : "正在下载客户端更新包…");
  const mirrorPrefix = resolveMirrorPrefix(mirrorEnv);
  const checksums = await send(info.checksumsUrl, { signal: AbortSignal.timeout(20_000) }).catch(() => null);
  if (!checksums?.ok) {
    throw new Error("无法从 GitHub 获取校验文件，请检查网络或手动下载安装。");
  }
  const bytes = await downloadBytesWithRanges(send, info.downloadUrl, {
    mirrorPrefix,
    expectedTotal: info.assetSize || 0,
    onProgress,
  });
  verifyArchive(info.assetName, bytes, await checksums.text(), info.expectedHash);

  const tempDir = await fs.mkdtemp(path.join(os.tmpdir(), "locket-client-update-"));
  // Electron's fs interprets .asar paths as archives, even when writing a new download.
  // The detached installer gives the verified file its final app.asar name.
  const stagedName = info.updateMode === "asar" ? `${info.assetName}.download` : info.assetName;
  const assetPath = path.join(tempDir, stagedName);
  try {
    await fs.writeFile(assetPath, bytes, { mode: 0o600 });
  } catch (error) {
    await fs.rm(tempDir, { recursive: true, force: true }).catch(() => {});
    throw error;
  }
  return {
    tempDir,
    assetPath,
    assetName: info.assetName,
    updateMode: info.updateMode || "full",
  };
}

function psSingleQuote(value) {
  return `'${String(value).replace(/'/g, "''")}'`;
}

function writePowerShellScript(scriptPath, script, execPath) {
  // Windows PowerShell 5.1 uses the system code page for UTF-8 files without a BOM.
  const restartAfterError = `trap { $_ | Out-File -LiteralPath ($PSCommandPath + '.log') -Encoding utf8 -ErrorAction SilentlyContinue; Start-Process -FilePath ${psSingleQuote(execPath)} -ErrorAction SilentlyContinue; exit 1 }`;
  const ready = "[IO.File]::WriteAllText(($PSCommandPath + '.ready'), '1')";
  return fs.writeFile(scriptPath, "\uFEFF" + restartAfterError + "\r\n" + ready + "\r\n" + script, "utf8");
}

async function spawnDetached(command, args) {
  // Windows PowerShell 5 can exit successfully without executing -File when
  // detached directly. A non-detached child dies with Electron's process job.
  // Keep the command fixed and pass the path as a quoted environment variable.
  const windows = command === "powershell.exe";
  const system = windows && path.join(process.env.SystemRoot, "System32");
  const child = spawn(windows ? path.join(system, "cmd.exe") : command, windows ? [
    "/d", "/v:off", "/s", "/c",
    '""%SystemRoot%\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "%LOCKET_UPDATE_SCRIPT%""',
  ] : args, {
    detached: true,
    windowsHide: true,
    stdio: "ignore",
    ...(windows && {
      cwd: system, windowsVerbatimArguments: true,
      env: { ...process.env, LOCKET_UPDATE_SCRIPT: args.at(-1) },
    }),
  });
  await new Promise((resolve, reject) => {
    child.once("error", reject);
    child.once("spawn", resolve);
  });
  child.unref();
  if (!windows) return;
  // A process can start yet fail to load the script. Keep the recorder open until PowerShell acknowledges it.
  for (let i = 0; i < 150; i++) {
    if (child.exitCode !== null || child.signalCode !== null) break;
    if (existsSync(args.at(-1) + ".ready")) return;
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  child.kill();
  throw new Error("无法启动更新脚本，请重试。");
}

async function applyAsarUpdate({
  tempDir,
  assetPath,
  platform = process.platform,
  execPath = process.execPath,
  resourcesPath = process.resourcesPath,
  pid = process.pid,
  launchHelper = spawnDetached,
}) {
  const targetAsar = resourcesPath ? path.join(resourcesPath, "app.asar") : "";
  if (!resourcesPath || !existsOnDisk(targetAsar)) {
    throw new Error("未找到现有 app.asar，请下载完整安装包更新。");
  }
  await fs.access(resourcesPath, constants.W_OK).catch(() => {
    throw new Error(`没有写入 ${resourcesPath} 的权限，请手动下载更新或将应用移至可写目录。`);
  });

  if (platform === "darwin") {
    const targetApp = resolveMacAppBundle(execPath);
    if (!targetApp) {
      throw new Error("无法定位 Locket Recorder.app 安装目录，请前往 GitHub Releases 手动更新。");
    }
    const stageAsar = path.join(resourcesPath, `.app.asar.new-${pid}`);
    const oldAsar = path.join(resourcesPath, `.app.asar.old-${pid}`);
    const scriptPath = path.join(tempDir, "apply-asar-update.sh");
    const script = [
      "#!/bin/sh",
      "set -eu",
      `PID=${Number(pid)}`,
      "i=0",
      'while kill -0 "$PID" 2>/dev/null && [ "$i" -lt 60 ]; do sleep 0.5; i=$((i+1)); done',
      'NEW_ASAR=$1',
      'STAGE_ASAR=$2',
      'TARGET_ASAR=$3',
      'OLD_ASAR=$4',
      'TARGET_APP=$5',
      'TEMP_DIR=$6',
      'trap \'if [ "$?" -ne 0 ] && [ -d "$TARGET_APP" ]; then open "$TARGET_APP" >/dev/null 2>&1 || true; fi\' EXIT',
      'rm -f "$STAGE_ASAR" "$OLD_ASAR"',
      'cp "$NEW_ASAR" "$STAGE_ASAR"',
      'chmod 644 "$STAGE_ASAR" 2>/dev/null || true',
      'if [ -e "$TARGET_ASAR" ]; then mv "$TARGET_ASAR" "$OLD_ASAR"; fi',
      'if mv "$STAGE_ASAR" "$TARGET_ASAR"; then rm -f "$OLD_ASAR"; else [ -e "$OLD_ASAR" ] && mv "$OLD_ASAR" "$TARGET_ASAR" || true; rm -f "$STAGE_ASAR"; exit 1; fi',
      'codesign --force --sign - --deep "$TARGET_APP" 2>/dev/null || true',
      'xattr -dr com.apple.quarantine "$TARGET_APP" 2>/dev/null || true',
      'rm -rf "$TEMP_DIR"',
      'open -a "$TARGET_APP" >/dev/null 2>&1 || open "$TARGET_APP" >/dev/null 2>&1 || true',
      "",
    ].join("\n");
    await fs.writeFile(scriptPath, script, { mode: 0o700 });
    await launchHelper("/bin/sh", [scriptPath, assetPath, stageAsar, targetAsar, oldAsar, targetApp, tempDir]);
    return { relaunching: true, updateMode: "asar" };
  }

  if (platform === "win32") {
    const stageAsar = path.join(resourcesPath, `.app.asar.new-${pid}`);
    const oldAsar = path.join(resourcesPath, `.app.asar.old-${pid}`);
    const scriptPath = path.join(tempDir, "apply-asar-update.ps1");
    const ps = [
      "$ErrorActionPreference = 'Stop'",
      `$targetPid = ${Number(pid)}`,
      "for ($i = 0; $i -lt 60; $i++) { if (-not (Get-Process -Id $targetPid -ErrorAction SilentlyContinue)) { break }; Start-Sleep -Milliseconds 500 }",
      `$newAsar = ${psSingleQuote(assetPath)}`,
      `$stageAsar = ${psSingleQuote(stageAsar)}`,
      `$targetAsar = ${psSingleQuote(targetAsar)}`,
      `$oldAsar = ${psSingleQuote(oldAsar)}`,
      "Remove-Item -LiteralPath $stageAsar -Force -ErrorAction SilentlyContinue",
      "Remove-Item -LiteralPath $oldAsar -Force -ErrorAction SilentlyContinue",
      "Copy-Item -LiteralPath $newAsar -Destination $stageAsar -Force",
      // Antivirus or a renderer may briefly hold the archive after the main process exits.
      "for ($i = 0; ; $i++) {",
      "  try { [IO.File]::Replace($stageAsar, $targetAsar, $oldAsar); break }",
      "  catch {",
      "    if (-not [IO.File]::Exists($targetAsar) -and [IO.File]::Exists($oldAsar)) { [IO.File]::Move($oldAsar, $targetAsar) }",
      "    if ($i -ge 39 -or -not [IO.File]::Exists($stageAsar)) { Remove-Item -LiteralPath $stageAsar -Force -ErrorAction SilentlyContinue; throw }",
      "    Start-Sleep -Milliseconds 250",
      "  }",
      "}",
      "Remove-Item -LiteralPath $oldAsar -Force -ErrorAction SilentlyContinue",
      `Start-Process -FilePath ${psSingleQuote(execPath)} | Out-Null`,
      `Remove-Item -LiteralPath ${psSingleQuote(tempDir)} -Recurse -Force -ErrorAction SilentlyContinue`,
      "",
    ].join("\r\n");
    await writePowerShellScript(scriptPath, ps, execPath);
    await launchHelper("powershell.exe", ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", scriptPath]);
    return { relaunching: true, updateMode: "asar" };
  }

  if (platform === "linux") {
    const stageAsar = path.join(resourcesPath, `.app.asar.new-${pid}`);
    const oldAsar = path.join(resourcesPath, `.app.asar.old-${pid}`);
    const scriptPath = path.join(tempDir, "apply-asar-update.sh");
    const script = [
      "#!/bin/sh",
      "set -eu",
      `PID=${Number(pid)}`,
      "i=0",
      'while kill -0 "$PID" 2>/dev/null && [ "$i" -lt 60 ]; do sleep 0.5; i=$((i+1)); done',
      'NEW_ASAR=$1',
      'STAGE_ASAR=$2',
      'TARGET_ASAR=$3',
      'OLD_ASAR=$4',
      'TEMP_DIR=$5',
      'EXEC_PATH=$6',
      'rm -f "$STAGE_ASAR" "$OLD_ASAR"',
      'cp "$NEW_ASAR" "$STAGE_ASAR"',
      'chmod 644 "$STAGE_ASAR" 2>/dev/null || true',
      'if [ -e "$TARGET_ASAR" ]; then mv "$TARGET_ASAR" "$OLD_ASAR"; fi',
      'if mv "$STAGE_ASAR" "$TARGET_ASAR"; then rm -f "$OLD_ASAR"; else [ -e "$OLD_ASAR" ] && mv "$OLD_ASAR" "$TARGET_ASAR" || true; rm -f "$STAGE_ASAR"; exit 1; fi',
      'rm -rf "$TEMP_DIR"',
      '"$EXEC_PATH" >/dev/null 2>&1 &',
      "",
    ].join("\n");
    await fs.writeFile(scriptPath, script, { mode: 0o700 });
    await spawnDetached("/bin/sh", [scriptPath, assetPath, stageAsar, targetAsar, oldAsar, tempDir, execPath]);
    return { relaunching: true, updateMode: "asar" };
  }

  throw new Error("当前平台暂不支持自动更新客户端，请前往 GitHub Releases 手动下载。");
}

async function applyClientUpdate({
  tempDir,
  assetPath,
  assetName,
  updateMode = "full",
  platform = process.platform,
  execPath = process.execPath,
  resourcesPath = process.resourcesPath,
  isPackaged = true,
  pid = process.pid,
  onProgress,
  launchHelper,
}) {
  if (!isPackaged) {
    await fs.rm(tempDir, { recursive: true, force: true }).catch(() => {});
    throw new Error("当前为源码开发模式，无法自动替换客户端程序。");
  }
  onProgress?.("正在准备安装客户端更新…");

  if (updateMode === "asar") {
    return applyAsarUpdate({ tempDir, assetPath, platform, execPath, resourcesPath, pid, launchHelper });
  }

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
    const oldApp = path.join(appDir, `.${appName}.old-${pid}`);
    const stageApp = path.join(appDir, `.${appName}.new-${pid}`);
    const script = [
      "#!/bin/sh",
      "set -eu",
      `PID=${Number(pid)}`,
      "i=0",
      'while kill -0 "$PID" 2>/dev/null && [ "$i" -lt 60 ]; do sleep 0.5; i=$((i+1)); done',
      'TARGET=$1',
      'NEW_APP=$2',
      'OLD_APP=$3',
      'STAGE_APP=$4',
      'TEMP_DIR=$5',
      'trap \'if [ "$?" -ne 0 ] && [ -d "$TARGET" ]; then open "$TARGET" >/dev/null 2>&1 || true; fi\' EXIT',
      'rm -rf "$STAGE_APP" "$OLD_APP"',
      'ditto "$NEW_APP" "$STAGE_APP"',
      'if [ -e "$TARGET" ]; then mv "$TARGET" "$OLD_APP"; fi',
      'if mv "$STAGE_APP" "$TARGET"; then rm -rf "$OLD_APP"; else [ -e "$OLD_APP" ] && mv "$OLD_APP" "$TARGET" || true; rm -rf "$STAGE_APP"; exit 1; fi',
      'xattr -dr com.apple.quarantine "$TARGET" 2>/dev/null || true',
      'rm -rf "$TEMP_DIR"',
      'open -a "$TARGET" >/dev/null 2>&1 || open "$TARGET" >/dev/null 2>&1 || true',
      "",
    ].join("\n");
    await fs.writeFile(scriptPath, script, { mode: 0o700 });
    await spawnDetached("/bin/sh", [scriptPath, targetApp, extractedApp, oldApp, stageApp, tempDir]);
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
        `$proc = Start-Process -FilePath ${psSingleQuote(assetPath)} -ArgumentList '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP- /MERGETASKS=desktopicon' -Wait -PassThru`,
        'if ($proc.ExitCode -ne 0) { throw "Installer exited with code $($proc.ExitCode)" }',
        `if (Test-Path -LiteralPath ${psSingleQuote(installedExe)}) { Start-Process -FilePath ${psSingleQuote(installedExe)} | Out-Null }`,
        `Remove-Item -LiteralPath ${psSingleQuote(tempDir)} -Recurse -Force -ErrorAction SilentlyContinue`,
        "",
      ].join("\r\n");
      await writePowerShellScript(scriptPath, ps, installedExe);
      await spawnDetached("powershell.exe", ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", scriptPath]);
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
      "  Get-ChildItem -LiteralPath $sourceDir -Force | ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $appDir -Recurse -Force }",
      "} catch {",
      "  Get-ChildItem -LiteralPath $backupDir -Force | ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $appDir -Recurse -Force }",
      "  throw",
      "}",
      `Start-Process -FilePath ${psSingleQuote(path.join(appDir, exeName))} | Out-Null`,
      `Remove-Item -LiteralPath ${psSingleQuote(tempDir)} -Recurse -Force -ErrorAction SilentlyContinue`,
      "",
    ].join("\r\n");
    await writePowerShellScript(scriptPath, ps, execPath);
    await spawnDetached("powershell.exe", ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", scriptPath]);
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
    const oldDir = path.join(parentDir, `.${dirName}.old-${pid}`);
    const stageDir = path.join(parentDir, `.${dirName}.new-${pid}`);
    const targetExe = path.join(appDir, exeName);
    const script = [
      "#!/bin/sh",
      "set -eu",
      `PID=${Number(pid)}`,
      "i=0",
      'while kill -0 "$PID" 2>/dev/null && [ "$i" -lt 60 ]; do sleep 0.5; i=$((i+1)); done',
      'TARGET=$1',
      'NEW_DIR=$2',
      'OLD_DIR=$3',
      'STAGE_DIR=$4',
      'TEMP_DIR=$5',
      'TARGET_EXE=$6',
      'rm -rf "$STAGE_DIR" "$OLD_DIR"',
      'cp -a "$NEW_DIR" "$STAGE_DIR"',
      'if [ -e "$TARGET" ]; then mv "$TARGET" "$OLD_DIR"; fi',
      'if mv "$STAGE_DIR" "$TARGET"; then rm -rf "$OLD_DIR"; else [ -e "$OLD_DIR" ] && mv "$OLD_DIR" "$TARGET" || true; rm -rf "$STAGE_DIR"; exit 1; fi',
      'rm -rf "$TEMP_DIR"',
      '"$TARGET_EXE" >/dev/null 2>&1 &',
      "",
    ].join("\n");
    await fs.writeFile(scriptPath, script, { mode: 0o700 });
    await spawnDetached("/bin/sh", [scriptPath, appDir, sourceDir, oldDir, stageDir, tempDir, targetExe]);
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
    operation: data?.operation || null,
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
  }).catch(error => {
    if (error?.name === "TimeoutError") {
      throw new Error("检查后端更新超时。请确认运行后端的电脑能访问 GitHub，再试一次。");
    }
    throw error;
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
  clientUpdateScript,
  downloadBytesWithRanges,
  downloadRecorderAsset,
  formatDownloadProgress,
  isNewerVersion,
  isWindowsPortableInstall,
  parseSemver,
  pollBackendUpdateStatus,
  resolveMacAppBundle,
  selectRecorderRelease,
};

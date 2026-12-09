"use strict";

const assert = require("node:assert/strict");
const { createHash } = require("node:crypto");
const { readFileSync } = require("node:fs");
const { mkdtemp, mkdir, rm, writeFile } = require("node:fs/promises");
const { tmpdir } = require("node:os");
const { join } = require("node:path");
const { test } = require("node:test");

const { readConnection } = require("../src/connection.cjs");
const {
  applyBackendUpdate,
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
} = require("../src/updater.cjs");

function makeRelease(tag, assetNames) {
  return {
    tag_name: tag,
    draft: false,
    prerelease: false,
    assets: assetNames.map(name => ({
      name,
      browser_download_url: `https://github.com/gyf2026/locket/releases/download/${tag}/${name}`,
    })),
  };
}

test("parseSemver and isNewerVersion compare release tags accurately", () => {
  assert.deepEqual(parseSemver("v1.0.19"), [1, 0, 19]);
  assert.deepEqual(parseSemver("1.2.3"), [1, 2, 3]);
  assert.equal(parseSemver("v1.0.19-beta.1"), null);
  assert.equal(isNewerVersion("v1.0.20", "1.0.19"), true);
  assert.equal(isNewerVersion("1.0.19", "1.0.19"), false);
  assert.equal(isNewerVersion("1.0.18", "1.0.19"), false);
});

test("selectRecorderRelease picks platform/arch/portable assets strictly", () => {
  const release = makeRelease("v1.0.20", [
    "recorder-locket-macos-arm64.zip",
    "recorder-locket-macos-x64.zip",
    "recorder-locket-windows-x64-setup.exe",
    "recorder-locket-windows-x64.zip",
    "SHA256SUMS.txt",
  ]);

  assert.equal(selectRecorderRelease(release, "darwin", "arm64").assetName, "recorder-locket-macos-arm64.zip");
  assert.equal(selectRecorderRelease(release, "darwin", "x64").assetName, "recorder-locket-macos-x64.zip");
  assert.equal(
    selectRecorderRelease(release, "win32", "x64", { portable: false }).assetName,
    "recorder-locket-windows-x64-setup.exe",
  );
  assert.equal(
    selectRecorderRelease(release, "win32", "x64", { portable: true }).assetName,
    "recorder-locket-windows-x64.zip",
  );

  const linuxFallback = selectRecorderRelease(release, "linux", "x64");
  assert.equal(linuxFallback.canAutoUpdate, false);
  assert.equal(linuxFallback.releaseUrl, "https://github.com/gyf2026/locket/releases/tag/v1.0.20");

  const untrusted = makeRelease("v1.0.20", ["recorder-locket-macos-arm64.zip", "SHA256SUMS.txt"]);
  untrusted.assets[0].browser_download_url = "https://evil.example/evil.zip";
  assert.equal(selectRecorderRelease(untrusted, "darwin", "arm64").canAutoUpdate, false);
});

test("resolveMacAppBundle and isWindowsPortableInstall detect install layout", async t => {
  assert.equal(
    resolveMacAppBundle("/Applications/Locket Recorder.app/Contents/MacOS/Locket Recorder"),
    "/Applications/Locket Recorder.app",
  );
  assert.equal(resolveMacAppBundle("/usr/local/bin/electron"), null);

  const dir = await mkdtemp(join(tmpdir(), "locket-win-layout-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const exe = join(dir, "Locket Recorder.exe");
  await writeFile(exe, "");
  assert.equal(isWindowsPortableInstall(exe), true);
  await writeFile(join(dir, "unins000.exe"), "");
  assert.equal(isWindowsPortableInstall(exe), false);
});

test("checkClientUpdate and downloadRecorderAsset verify SHA-256 and support mirror fallback", async t => {
  const assetName = "recorder-locket-macos-arm64.zip";
  const payloadBytes = Buffer.from("signed-zip-bytes");
  const digest = createHash("sha256").update(payloadBytes).digest("hex");
  const sumsText = `${digest}  ${assetName}\n`;
  const release = makeRelease("v1.0.20", [assetName, "SHA256SUMS.txt"]);

  const seenUrls = [];
  const mockSend = async url => {
    seenUrls.push(url);
    if (url.startsWith("https://api.github.com/")) throw new Error("network timeout");
    if (url.includes("/api.github.com/")) return { ok: true, json: async () => release };
    if (url.endsWith("/SHA256SUMS.txt")) return { ok: true, text: async () => sumsText };
    if (url.endsWith(`/${assetName}`)) return { ok: true, arrayBuffer: async () => payloadBytes };
    return { ok: false, status: 404 };
  };

  const devCheck = await checkClientUpdate(mockSend, "1.0.19", "darwin", "arm64", {
    isPackaged: false,
    mirrorEnv: "https://mirror.example",
  });
  assert.equal(devCheck.available, true);
  assert.equal(devCheck.canAutoUpdate, false);
  assert.match(devCheck.reason, /源码开发模式/);
  assert.ok(seenUrls.some(u => u.startsWith("https://mirror.example/https://api.github.com/")));

  const prodCheck = await checkClientUpdate(mockSend, "1.0.19", "darwin", "arm64", {
    isPackaged: true,
    mirrorEnv: "none",
  }).catch(() => null);
  assert.equal(prodCheck, null);

  const packagedCheck = await checkClientUpdate(mockSend, "1.0.19", "darwin", "arm64", {
    isPackaged: true,
    mirrorEnv: "https://mirror.example",
  });
  assert.equal(packagedCheck.canAutoUpdate, true);

  const downloaded = await downloadRecorderAsset(mockSend, packagedCheck, "https://mirror.example");
  t.after(() => rm(downloaded.tempDir, { recursive: true, force: true }));
  assert.equal(downloaded.assetName, assetName);
  assert.deepEqual(readFileSync(downloaded.assetPath), payloadBytes);

  const badCheck = { ...packagedCheck, checksumsUrl: packagedCheck.checksumsUrl };
  await assert.rejects(
    () => downloadRecorderAsset(async url => {
      if (url.endsWith("SHA256SUMS.txt")) return { ok: true, text: async () => `${"0".repeat(64)}  ${assetName}\n` };
      return { ok: true, arrayBuffer: async () => payloadBytes };
    }, badCheck, "none"),
    /SHA-256/,
  );
});

test("backend update supports local loopback and remote console_token, rejects missing permission", async () => {
  const localCfg = readConnection({ format: 1, mode: "local", server: "http://127.0.0.1:8765", name: "local", console: true });
  const remoteWithConsole = readConnection({
    format: 1,
    mode: "remote",
    server: "https://locket.example",
    name: "remote-admin",
    recording_token: "lk_" + "A".repeat(43),
    console_token: "lk_" + "B".repeat(43),
  });
  const remoteNoConsole = readConnection({
    format: 1,
    mode: "remote",
    server: "https://locket.example",
    name: "remote-rec",
    recording_token: "lk_" + "A".repeat(43),
  });

  assert.equal(canManageBackend(localCfg), true);
  assert.equal(canManageBackend(remoteWithConsole), true);
  assert.equal(canManageBackend(remoteNoConsole), false);
  assert.equal(backendAdminHeaders(remoteWithConsole, true).Authorization, `Bearer ${remoteWithConsole.console_token}`);
  assert.equal(backendAdminHeaders(localCfg, true)["X-Locket-Admin"], "1");

  await assert.rejects(() => checkBackendUpdate(async () => ({}), remoteNoConsole), /没有后端管理权限/);

  const calls = [];
  const checkRes = await checkBackendUpdate(async (url, opts) => {
    calls.push({ url, method: opts.method, headers: opts.headers });
    return {
      ok: true,
      status: 200,
      json: async () => ({
        current_version: "1.0.18",
        latest_version: "1.0.19",
        available: true,
        can_auto_update: true,
        release_url: "https://github.com/gyf2026/locket/releases/tag/v1.0.19",
        apply: { state: "idle", message: "", downloaded_bytes: 0, total_bytes: 0 },
      }),
    };
  }, remoteWithConsole, { force: true });
  assert.equal(checkRes.available, true);
  assert.equal(checkRes.latest_version, "1.0.19");
  assert.equal(calls[0].url, "https://locket.example/api/admin/update/check");
  assert.equal(calls[0].method, "POST");
  assert.equal(calls[0].headers["X-Locket-Admin"], "1");
  assert.equal(calls[0].headers.Authorization, `Bearer ${remoteWithConsole.console_token}`);

  await assert.rejects(
    () => checkBackendUpdate(async () => ({ ok: false, status: 403 }), remoteWithConsole),
    /没有后端管理权限/,
  );

  const disconnectApply = await applyBackendUpdate(async () => {
    throw new TypeError("fetch failed");
  }, remoteWithConsole);
  assert.equal(disconnectApply.restarting, true);

  const pollRes = await pollBackendUpdateStatus(async url => {
    assert.equal(url, "https://locket.example/api/admin/update");
    return {
      ok: true,
      status: 200,
      json: async () => ({
        current_version: "1.0.19",
        latest_version: "1.0.19",
        available: false,
        can_auto_update: true,
        apply: { state: "idle", message: "更新完成", downloaded_bytes: 0, total_bytes: 0 },
      }),
    };
  }, remoteWithConsole);
  assert.equal(pollRes.current_version, "1.0.19");
});

test("desktop main and health check keep zero background update probes", () => {
  const mainSrc = readFileSync(join(__dirname, "../src/main.cjs"), "utf8");
  const checkHealthBody = mainSrc.slice(mainSrc.indexOf("async function checkHealth()"), mainSrc.indexOf("function ownFrame("));
  assert.equal(checkHealthBody.includes("update"), false);
  const initBody = mainSrc.slice(mainSrc.indexOf("async function initialize()"));
  assert.equal(initBody.includes("checkClientUpdate"), false);
  assert.equal(initBody.includes("checkBackendUpdate"), false);
});

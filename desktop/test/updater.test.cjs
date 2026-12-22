"use strict";

const assert = require("node:assert/strict");
const { createHash } = require("node:crypto");
const { existsSync, readFileSync } = require("node:fs");
const { mkdtemp, mkdir, rm, writeFile } = require("node:fs/promises");
const { createRequire } = require("node:module");
const { tmpdir } = require("node:os");
const { extname, join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");

const { readConnection } = require("../src/connection.cjs");
const {
  applyBackendUpdate,
  applyClientUpdate,
  backendAdminHeaders,
  canManageBackend,
  checkBackendUpdate,
  checkClientUpdate,
  clientUpdateScript,
  downloadBytesWithRanges,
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
      browser_download_url: `https://github.com/gyf2026/locket-memory/releases/download/${tag}/${name}`,
    })),
  };
}

test("update failure offers the official full-install script for each desktop platform", () => {
  const mac = clientUpdateScript("darwin");
  assert.match(mac.url, /\/main\/install-recorder\.sh$/);
  assert.ok(mac.command.includes(mac.url));
  assert.match(mac.command, /LOCKET_FULL_INSTALL=1 sh$/);
  const windows = clientUpdateScript("win32");
  assert.match(windows.url, /\/main\/install-recorder\.ps1$/);
  assert.ok(windows.command.includes(windows.url));
  assert.match(windows.command, /^\$env:LOCKET_FULL_INSTALL = '1'; irm /);
  assert.equal(clientUpdateScript("linux"), null);
});

test("a remote backend update check explains a timeout without exposing the IPC error", async () => {
  await assert.rejects(
    () => checkBackendUpdate(async () => {
      throw new DOMException("The operation timed out", "TimeoutError");
    }, { server: "https://example.invalid", console_token: "fixture" }),
    /检查后端更新超时/,
  );
});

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
  assert.equal(linuxFallback.releaseUrl, "https://github.com/gyf2026/locket-memory/releases/tag/v1.0.20");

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


  const seenUrls = [];
  const mockSend = async url => {
    seenUrls.push(url);
    if (url.endsWith("/recorder-locket-manifest.json")) return { ok: true, json: async () => ({format: 3, version: "1.0.20"}) };
    if (url.startsWith("https://github.com/") && url.endsWith("/SHA256SUMS.txt")) {
      return { ok: true, text: async () => sumsText };
    }
    if (url.startsWith("https://mirror.example/") && url.endsWith(`/${assetName}`)) {
      return { ok: true, arrayBuffer: async () => payloadBytes };
    }
    return { ok: false, status: 404 };
  };

  const devCheck = await checkClientUpdate(mockSend, "1.0.19", "darwin", "arm64", {
    isPackaged: false,
    mirrorEnv: "https://mirror.example",
  });
  assert.equal(devCheck.available, true);
  assert.equal(devCheck.canAutoUpdate, false);
  assert.match(devCheck.reason, /源码开发模式/);
  assert.ok(seenUrls.every(url => !url.startsWith("https://mirror.example/")));

  const packagedCheck = await checkClientUpdate(mockSend, "1.0.19", "darwin", "arm64", {
    isPackaged: true,
    mirrorEnv: "https://mirror.example",
  });
  assert.equal(packagedCheck.canAutoUpdate, true);

  const downloaded = await downloadRecorderAsset(mockSend, packagedCheck, "https://mirror.example");
  t.after(() => rm(downloaded.tempDir, { recursive: true, force: true }));
  assert.equal(downloaded.assetName, assetName);
  assert.deepEqual(readFileSync(downloaded.assetPath), payloadBytes);

  assert.ok(seenUrls.some(url => url.startsWith("https://mirror.example/") && url.endsWith(assetName)));
  const onlyDirect = [];
  await assert.rejects(() => downloadRecorderAsset(async url => {
    onlyDirect.push(url);
    return { ok: false, status: 503 };
  }, packagedCheck, "https://mirror.example"), /GitHub/);
  assert.deepEqual(onlyDirect, [packagedCheck.checksumsUrl]);

  const badCheck = packagedCheck;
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
        release_url: "https://github.com/gyf2026/locket-memory/releases/tag/v1.0.19",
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
        operation: { operation_id: "job", state: "verified" },
        current_version: "1.0.19",
        latest_version: "1.0.19",
        available: false,
        can_auto_update: true,
        apply: { state: "idle", message: "更新完成", downloaded_bytes: 0, total_bytes: 0 },
      }),
    };
  }, remoteWithConsole);
  assert.equal(pollRes.current_version, "1.0.19");
  assert.equal(pollRes.operation.operation_id, "job");
});

test("desktop main and health check keep zero background update probes", () => {
  const mainSrc = readFileSync(join(__dirname, "../src/main.cjs"), "utf8");
  const checkHealthBody = mainSrc.slice(mainSrc.indexOf("async function checkHealth()"), mainSrc.indexOf("function ownFrame("));
  assert.equal(checkHealthBody.includes("update"), false);
  const initBody = mainSrc.slice(mainSrc.indexOf("async function initialize()"));
  assert.equal(initBody.includes("checkClientUpdate"), false);
  assert.equal(initBody.includes("checkBackendUpdate"), false);
});

test("checkClientUpdate chooses incremental asar update when electronVersion matches and falls back on mismatch", async t => {
  const resDir = await mkdtemp(join(tmpdir(), "locket-asar-check-"));
  t.after(() => rm(resDir, { recursive: true, force: true }));
  await writeFile(join(resDir, "app.asar"), "old-asar");

  const asarName = "recorder-locket-app.asar";
  const manifestName = "recorder-locket-manifest.json";
  const release = makeRelease("v1.0.21", [
    "recorder-locket-macos-arm64.zip",
    "recorder-locket-windows-x64-setup.exe",
    asarName,
    manifestName,
    "SHA256SUMS.txt",
  ]);
  const asarBytes = Buffer.from("incremental-asar-payload");
  const digest = createHash("sha256").update(asarBytes).digest("hex");
  const sumsText = release.assets.filter(a => a.name !== "SHA256SUMS.txt").map(a => `${digest}  ${a.name}`).join("\n");
  const manifest = {
    format: 2,
    version: "1.0.21",
    runtimeVersion: "45.6.1",
    asarAsset: asarName,
    asarSha256: digest,
    asarSize: asarBytes.length,
  };

  const mockSend = async url => {
    if (url.includes("/latest/download/")) return { ok: true, json: async () => ({ ...manifest, version: "1.0.21" }) };
    if (url.endsWith(`/${manifestName}`)) return { ok: true, json: async () => manifest };
    if (url.endsWith("/SHA256SUMS.txt")) return { ok: true, text: async () => sumsText };
    if (url.endsWith(`/${asarName}`)) return { ok: true, arrayBuffer: async () => asarBytes };
    return { ok: false, status: 404 };
  };

  const asarCheck = await checkClientUpdate(mockSend, "1.0.20", "darwin", "arm64", {
    isPackaged: true,
    electronVersion: "45.6.1",
    resourcesPath: resDir,
    mirrorEnv: "none",
  });
  assert.equal(asarCheck.available, true);
  assert.equal(asarCheck.canAutoUpdate, true);
  assert.equal(asarCheck.updateMode, "asar");
  assert.equal(asarCheck.kernelUpdateRequired, false);
  assert.equal(asarCheck.assetName, asarName);

  manifest.format = 3;
  const shellCheck = () => checkClientUpdate(mockSend, "1.0.20", "win32", "x64", {
    electronVersion: "45.6.1", resourcesPath: resDir,
  });
  assert.equal((await shellCheck()).updateMode, "full");
  await writeFile(join(resDir, "locket-shell-v3.txt"), "3");
  assert.equal((await shellCheck()).updateMode, "asar");
  manifest.version = "1.0.19";
  await assert.rejects(shellCheck(), /增量更新清单/);
  manifest.version = "1.0.21";
  delete manifest.runtimeVersion;
  manifest.fullUpdateRequired = true;
  for (const [os, arch] of [["darwin","arm64"], ["win32","x64"]]) {
    const full = await checkClientUpdate(mockSend, "1.0.20", os, arch, {
      electronVersion: "45.6.1", resourcesPath: resDir,
    });
    assert.equal(full.updateMode, "full");
    assert.match(full.assetName, /\.(exe|zip)$/);
  }
  manifest.runtimeVersion = "45.6.1";
  delete manifest.fullUpdateRequired;
  const downloaded = await downloadRecorderAsset(mockSend, asarCheck, "none");
  t.after(() => rm(downloaded.tempDir, { recursive: true, force: true }));
  assert.equal(downloaded.updateMode, "asar");
  assert.equal(downloaded.assetName, asarName);
  assert.notEqual(extname(downloaded.assetPath), ".asar", "Electron must write the download as an ordinary file");
  assert.deepEqual(readFileSync(downloaded.assetPath), asarBytes);

  const windowsCheck = await checkClientUpdate(mockSend, "1.0.20", "win32", "x64", {
    electronVersion: "45.6.1",
    resourcesPath: resDir,
  });
  assert.equal(windowsCheck.updateMode, "asar");
  assert.equal(windowsCheck.fullAssetName, "recorder-locket-windows-x64-setup.exe");

  const kernelUpgrade = await checkClientUpdate(mockSend, "1.0.20", "darwin", "arm64", {
    isPackaged: true,
    electronVersion: "44.0.0",
    resourcesPath: resDir,
    mirrorEnv: "none",
  });
  assert.equal(kernelUpgrade.updateMode, "full");
  assert.equal(kernelUpgrade.kernelUpdateRequired, true);
  assert.equal(kernelUpgrade.assetName, "recorder-locket-macos-arm64.zip");
});

test("downloadBytesWithRanges reassembles parallel byte-range chunks and falls back cleanly", async () => {
  const fullPayload = Buffer.from("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789abcdefghijklmnopqrstuvwxyz");
  const rangeRequests = [];
  const progressEvents = [];

  const mockRangeSend = async (url, opts = {}) => {
    if (opts.method === "HEAD") {
      return {
        ok: true,
        status: 200,
        url: "https://cdn.example/payload.bin",
        headers: new Headers({
          "accept-ranges": "bytes",
          "content-length": String(fullPayload.length),
        }),
      };
    }
    const rangeHeader = opts.headers?.Range || opts.headers?.range || "";
    rangeRequests.push({ url, rangeHeader });
    if (!rangeHeader) {
      return { ok: true, status: 200, arrayBuffer: async () => fullPayload };
    }
    const match = /^bytes=(\d+)-(\d+)$/.exec(rangeHeader);
    const start = Number(match[1]);
    const end = Number(match[2]);
    return {
      ok: true,
      status: 206,
      arrayBuffer: async () => fullPayload.subarray(start, end + 1),
    };
  };

  const reassembled = await downloadBytesWithRanges(mockRangeSend, "https://github.com/test/file.bin", {
    concurrency: 3,
    chunkBytes: 1024,
    onProgress: text => progressEvents.push(text),
  });
  assert.deepEqual(reassembled, fullPayload);
  assert.equal(rangeRequests.length, 1);
  assert.equal(rangeRequests[0].rangeHeader, "");

  const bigPayload = Buffer.alloc(4096, 0x41).map((_, idx) => (idx * 17) & 0xff);
  rangeRequests.length = 0;
  progressEvents.length = 0;
  const mockBigSend = async (url, opts = {}) => {
    if (opts.method === "HEAD") {
      return {
        ok: true,
        status: 200,
        url: "https://cdn.example/big.bin",
        headers: new Headers({
          "accept-ranges": "bytes",
          "content-length": String(bigPayload.length),
        }),
      };
    }
    if (opts.method === "GET" && (opts.headers?.Range || opts.headers?.range)) {
      const m = /^bytes=(\d+)-(\d+)$/.exec(opts.headers.Range || opts.headers.range);
      const start = Number(m[1]);
      const end = Number(m[2]);
      rangeRequests.push([start, end]);
      return {
        ok: true,
        status: 206,
        arrayBuffer: async () => bigPayload.subarray(start, end + 1),
      };
    }
    return { ok: true, status: 200, arrayBuffer: async () => bigPayload };
  };

  const bigResult = await downloadBytesWithRanges(mockBigSend, "https://github.com/test/big.bin", {
    concurrency: 3,
    chunkBytes: 1024,
    onProgress: text => progressEvents.push(text),
  });
  assert.equal(rangeRequests.length, 4);
  assert.deepEqual(bigResult, bigPayload);
  assert.ok(progressEvents.some(msg => msg.includes("100%")));
});

test("applyClientUpdate asar mode validates target app.asar presence", async t => {
  const dir = await mkdtemp(join(tmpdir(), "locket-asar-apply-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const assetPath = join(dir, "new.asar");
  await writeFile(assetPath, "data");
  await assert.rejects(
    () => applyClientUpdate({
      tempDir: dir,
      assetPath,
      assetName: "recorder-locket-app.asar",
      updateMode: "asar",
      platform: "darwin",
      execPath: "/Applications/Locket Recorder.app/Contents/MacOS/Locket Recorder",
      resourcesPath: join(dir, "missing-res"),
      isPackaged: true,
      pid: 99999,
    }),
    /未找到现有 app\.asar/,
  );
});

for (const [platform, failure] of [["darwin", null], ["win32", null], ["darwin", "download"], ["win32", "flush"]]) {
  test(`${platform} update while recording ${failure ? `handles ${failure} failure` : "downloads before flushing and installing"}`, async t => {
    const root = await mkdtemp(join(tmpdir(), "locket-update-recording-"));
    t.after(() => rm(root, { recursive: true, force: true }));
    const staged = join(root, "download");
    await mkdir(staged);
    const mainPath = join(__dirname, "../src/main.cjs");
    const loadMainDependency = createRequire(mainPath);
    const handlers = new Map();
    const requests = [];
    const downloaded = Promise.withResolvers();
    const flushRequested = Promise.withResolvers();
    const webContents = {
      isCrashed: () => false,
      send(channel, id) {
        if (channel === "recorder:flush") {
          requests.push("flush");
          flushRequested.resolve(id);
        }
      },
    };
    const electron = {
      app: { setAppUserModelId: id => assert.equal(id, "com.locket.recorder"), getPath: () => root, isPackaged: true, requestSingleInstanceLock: () => false, quit() {} },
      ipcMain: { handle: (name, handler) => handlers.set(name, handler) },
      protocol: { registerSchemesAsPrivileged() {} },
    };
    runInNewContext(`${readFileSync(mainPath, "utf8")}\nwindow = recorderWindow; recording = true; registerIpc();`, {
      __dirname: join(__dirname, "../src"),
      process: { platform, arch: process.arch, versions: process.versions, execPath: process.execPath, pid: process.pid },
      Promise, setTimeout, clearTimeout,
      recorderWindow: { webContents, isDestroyed: () => false },
      require(name) {
        if (name === "electron") return electron;
        if (name !== "./updater.cjs") return loadMainDependency(name);
        return {
          checkClientUpdate: async () => ({ available: true, canAutoUpdate: true, latestVersion: "9.9.9" }),
          isWindowsPortableInstall: () => false,
          async downloadRecorderAsset() {
            requests.push("download");
            if (failure === "download") throw new Error("download failed");
            return downloaded.promise;
          },
          async applyClientUpdate() { requests.push("install"); },
        };
      },
    });
    const invoke = (name, ...args) => handlers.get(`recorder:${name}`)(
      { sender: webContents, senderFrame: { url: "locket-recorder://app/index.html", parent: null } }, ...args,
    );
    const updating = invoke("apply-client-update");
    if (failure === "download") {
      await assert.rejects(updating, /download failed/);
      assert.deepEqual(requests, ["download"]);
      return;
    }
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(requests, ["download"]);
    const marker = join(root, "pending-client-update");
    downloaded.resolve({ tempDir: staged });
    const id = await flushRequested.promise;
    assert.deepEqual(requests, ["download", "flush"]);
    if (failure === "flush") {
      invoke("flush-result", id, "could not write recording");
      await assert.rejects(updating, /could not write recording/);
      assert.deepEqual(requests, ["download", "flush"]);
      assert.equal(existsSync(marker), false);
      assert.equal(existsSync(staged), false);
    } else {
      await invoke("recording", false);
      invoke("flush-result", id, null);
      assert.equal((await updating).relaunching, true);
      assert.deepEqual(requests, ["download", "flush", "install"]);
      assert.equal(readFileSync(marker, "utf8"), "9.9.9");
    }
  });
}

test("GitHub quota fallback pins both desktop platforms to the official release and keeps incremental updates", async () => {
  const base = "https://github.com/gyf2026/locket-memory/releases";
  const files = ["recorder-locket-macos-arm64.zip", "recorder-locket-windows-x64-setup.exe",
    "recorder-locket-app.asar", "recorder-locket-manifest.json", "locket-v1.7.12.zip"];
  const sums = files.map(name => "c".repeat(64) + "  " + name).join("\n");
  for (const platform of ["darwin", "win32"]) {
    const send = async (url, opts) => {
      if (url.includes("/latest/download/")) return { status: platform === "darwin" ? 403 : 429 };
      if (url === base + "/latest" && opts.method === "HEAD") return { ok: true, url: base + "/tag/v1.7.12" };
      if (url === base + "/download/v1.7.12/SHA256SUMS.txt") return { ok: true, text: async () => sums };
      if (url === base + "/download/v1.7.12/recorder-locket-manifest.json") {
        return { ok: true, json: async () => ({ version: "1.7.12", format: 3, runtimeVersion: "45.6.1", asarSize: 123, asarAsset: files[2], asarSha256: "c".repeat(64) }) };
      }
      throw new Error(url);
    };
    const info = await checkClientUpdate(send, "1.7.8", platform, platform === "darwin" ? "arm64" : "x64",
      { electronVersion: "45.6.1", resourcesPath: "/test", exists: () => true });
    assert.equal(info.canAutoUpdate, true);
    assert.equal(info.updateMode, "asar");
    assert.equal(info.downloadUrl, base + "/download/v1.7.12/recorder-locket-app.asar");
    assert.equal(info.checksumsUrl, base + "/download/v1.7.12/SHA256SUMS.txt");
  }
});

test("quota fallback rejects other repositories, prereleases and malformed checksums", async () => {
  for (const target of ["other/repo/releases/tag/v1.7.12", "gyf2026/locket-memory/releases/tag/v1.7.12-beta",
    "gyf2026/locket-memory/releases/tag/v1.7.12"]) {
    const send = async url => {
      if (url.includes("/latest/download/")) return { status: 403 };
      if (url.endsWith("/latest")) return { ok: true, url: "https://github.com/" + target };
      return { ok: true, text: async () => "invalid checksum" };
    };
    await assert.rejects(checkClientUpdate(send, "1.7.8", "win32", "x64"), /GitHub 上没有/);
  }
});

test("an up-to-date recorder needs only the public Latest manifest", async () => {
  const calls = [];
  const info = await checkClientUpdate(async url => {
    calls.push(url);
    return { ok: true, json: async () => ({ format: 3, version: "1.7.12" }) };
  }, "1.7.12", "darwin", "arm64");
  assert.equal(info.available, false);
  assert.deepEqual(calls, ["https://github.com/gyf2026/locket-memory/releases/latest/download/recorder-locket-manifest.json"]);
});

test("backend update button recovers after restart timeout, error, and reconnect", async () => {
  const vm = require("node:vm");
  const rendererSrc = readFileSync(join(__dirname, "../src/renderer.js"), "utf8");
  const html = readFileSync(join(__dirname, "../src/index.html"), "utf8");
  const ids = [...new Set([...html.matchAll(/id="([^"]+)"/g)].map(m => m[1]))];

  function makeEl(id) {
    return {
      id,
      hidden: false,
      disabled: false,
      textContent: "",
      value: "",
      className: "",
      dataset: {},
      style: {},
      setAttribute() {},
      getAttribute() { return null; },
      addEventListener() {},
      removeEventListener() {},
      querySelector() { return null; },
      querySelectorAll() { return []; },
      focus() {},
    };
  }

  const elements = new Map(ids.map(id => [id, makeEl(id)]));
  let statusHandler = null;
  let pollCalls = 0;
  let pollImpl = async () => ({
    current_version: "1.7.65",
    latest_version: "1.7.65",
    available: false,
    can_auto_update: true,
    apply: { state: "idle" },
    operation: { operation_id: "op1", state: "verified" },
  });
  let checkImpl = async () => { throw new Error("timeout"); };

  const connectedStatus = {
    appVersion: "1.7.64",
    connected: true,
    paused: false,
    config: { mode: "remote", server: "https://example.ts.net:10000", console: true },
    upload: { pending: 0, failed: 0, uploading: false, pendingBytes: 0, maxBytes: 1000 },
  };
  const disconnectedStatus = { ...connectedStatus, connected: false };

  const apiMock = {
    status: async () => disconnectedStatus,
    localStatus: async () => ({ state: "absent" }),
    setOfflineMinutes: async v => v,
    setLanguage: async () => {},
    connect: async () => disconnectedStatus,
    pollBackendUpdate: async () => {
      pollCalls += 1;
      return pollImpl();
    },
    checkBackendUpdate: async () => checkImpl(),
    applyBackendUpdate: async () => ({}),
    onProgress() {},
    onClientUpdateProgress() {},
    onFlush() {},
    onStatus(fn) { statusHandler = fn; },
    onQueue() {},
    onToggleRecording() {},
  };

  const ctx = vm.createContext({
    console,
    setTimeout: () => 1,
    clearTimeout() {},
    setInterval: () => 1,
    clearInterval() {},
    Date: { now: () => 1_000_000 },
    performance: { now: () => 0 },
    createClipClock: () => () => 0,
    Math,
    Promise,
    Error,
    Number,
    String,
    Boolean,
    Array,
    Object,
    JSON,
    URL,
    localStorage: { getItem: () => null, setItem() {} },
    navigator: { language: "zh-CN" },
    document: {
      hidden: false,
      documentElement: { lang: "zh-CN" },
      title: "",
      getElementById: id => elements.get(id) || null,
      querySelectorAll: sel => (sel === "[id]" ? [...elements.values()] : []),
      addEventListener() {},
    },
    window: {
      locket: apiMock,
      addEventListener() {},
      requestAnimationFrame: cb => cb(),
    },
    translateRecorder: text => text,
  });

  vm.runInContext(rendererSrc, ctx);
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));

  // Simulate stale "restarting" state left after a poll timeout.
  statusHandler(disconnectedStatus);
  vm.runInContext(`
    backendUpdateInfo = { current_version: "1.7.64", available: true, can_auto_update: true, apply: { state: "restarting" } };
    backendPollStartedAt = 0;
    scheduleBackendPoll();
  `, ctx);
  assert.equal(elements.get("backend-update-status").textContent, "等待后端重启超时，请稍后重新检查后端版本。");

  // Reconnect triggers one-shot non-forcing pollBackendUpdate and unlocks the button cleanly.
  statusHandler(connectedStatus);
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  assert.equal(pollCalls, 1);
  assert.equal(elements.get("check-backend-update").disabled, false);
  assert.equal(elements.get("backend-update-status").textContent, "后端已是最新版本（v1.7.65）");

  // Even if checkBackendUpdate fails while apply.state is stale "restarting", button stays enabled.
  vm.runInContext(`backendUpdateInfo = { current_version: "1.7.64", available: true, can_auto_update: true, apply: { state: "restarting" } };`, ctx);
  checkImpl = async () => { throw new Error("network failed"); };
  elements.get("check-backend-update").onclick();
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  assert.equal(elements.get("check-backend-update").disabled, false);
  assert.equal(elements.get("backend-update-status").textContent, "network failed");
});

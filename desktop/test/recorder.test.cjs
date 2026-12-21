"use strict";

const assert = require("node:assert/strict");
const { createHash } = require("node:crypto");
const { chmod, mkdir, mkdtemp, readFile, readdir, rm, writeFile } = require("node:fs/promises");
const { tmpdir } = require("node:os");
const { join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");
const { LocalMicHandoff } = require("../src/local-mic.cjs");
const { downloadReleaseArchive, findLocalBackend, inspectLocalBackend, probe, resolveMirrorPrefix, selectRelease, verifyArchive } = require("../src/backend.cjs");
const { claimPairing, connectionStatus, consoleUrl, isLoopbackUrl, readConnection, readPairingUrl } = require("../src/connection.cjs");
const { UploadQueue } = require("../src/queue.cjs");
const { FALLBACK_TEXT, fetchSampleText } = require("../src/voice-sample.cjs");

const local = { format: 1, mode: "local", server: "http://127.0.0.1:8765", name: "local" };
const localPaired = {
  format: 1, mode: "local", via: "local", server: "http://127.0.0.1:8765", name: "windows-pc",
  recording_token: "lk_" + "F".repeat(43), console: true,
};
const remote = { format: 1, mode: "remote", server: "https://locket.example", recording_token: "lk_" + "A".repeat(43) };

test("local supports both legacy tokenless and unified paired configs; remote remains separate", () => {
  assert.equal(readConnection(local).recording_token, undefined);
  assert.equal(connectionStatus(readConnection(local)).via, "local");
  assert.equal(connectionStatus(readConnection(local)).paired, false);

  const parsedLocalPaired = readConnection(localPaired);
  assert.equal(parsedLocalPaired.mode, "local");
  assert.equal(parsedLocalPaired.via, "local");
  assert.equal(parsedLocalPaired.recording_token, localPaired.recording_token);
  assert.equal(connectionStatus(parsedLocalPaired).paired, true);
  assert.equal(connectionStatus(parsedLocalPaired).console, true);
  assert.ok(LocalMicHandoff.forConnection(parsedLocalPaired, () => {}) !== null);

  assert.equal(connectionStatus(readConnection(remote)).console, false);
  assert.equal(connectionStatus(readConnection({ ...remote, console_token: "lk_" + "B".repeat(43) })).console, true);
  assert.throws(() => readConnection({ ...local, server: "https://locket.example" }));
  assert.throws(() => readConnection({ ...local, recording_token: "invalid" }));
  assert.throws(() => readConnection({ ...remote, recording_token: undefined }));
  assert.throws(() => readConnection({ ...remote, server: "http://locket.example" }));
  assert.throws(() => readConnection({ ...remote, server: "https://user@locket.example" }));
});

test("one-time pairing links validate origin and claim remote credentials", async () => {
  const secret = "AbCdEfGhIjKlMnOpQrStUvWx";
  const pairingUrl = `https://locket.example:8443/api/recordings/pair/${secret}`;
  assert.deepEqual(readPairingUrl(`  ${pairingUrl}  `), {
    url: pairingUrl,
    server: "https://locket.example:8443",
  });
  assert.throws(() => readPairingUrl(`http://locket.example/api/recordings/pair/${secret}`));
  assert.throws(() => readPairingUrl("https://locket.example/api/recordings/pair/short"));
  assert.throws(() => readPairingUrl(`${pairingUrl}?token=1`));

  const claimed = await claimPairing(async (url, options) => {
    assert.equal(url, pairingUrl);
    assert.equal(options.method, "POST");
    assert.equal(options.redirect, "error");
    assert.equal(options.headers["X-Locket-Recorder"], "1");
    return {
      ok: true,
      status: 200,
      json: async () => ({
        format: 1,
        mode: "remote",
        name: "windows-work",
        server: "https://locket.example:8443",
        recording_token: "lk_" + "C".repeat(43),
        console_token: "lk_" + "D".repeat(43),
      }),
    };
  }, pairingUrl);
  assert.equal(claimed.mode, "remote");
  assert.equal(claimed.name, "windows-work");
  assert.equal(connectionStatus(claimed).needsConsoleToken, true);

  await assert.rejects(
    () => claimPairing(async () => ({ ok: false, status: 404 }), pairingUrl),
    /已过期或已被使用/,
  );
  await assert.rejects(
    () => claimPairing(async () => ({
      ok: true,
      status: 200,
      json: async () => ({
        format: 1,
        mode: "remote",
        name: "evil",
        server: "https://other.example",
        recording_token: "lk_" + "E".repeat(43),
      }),
    }), pairingUrl),
    /不一致/,
  );

  const localPairUrl = `http://127.0.0.1:8765/api/recordings/pair/${secret}`;
  const localClaimed = await claimPairing(async () => ({
    ok: true,
    status: 200,
    json: async () => ({
      format: 1,
      mode: "local",
      via: "local",
      name: "windows-local",
      server: "http://127.0.0.1:8765",
      recording_token: "lk_" + "G".repeat(43),
      console: true,
    }),
  }), localPairUrl);
  assert.equal(localClaimed.mode, "local");
  assert.equal(localClaimed.via, "local");
  assert.equal(localClaimed.recording_token, "lk_" + "G".repeat(43));
  assert.equal(connectionStatus(localClaimed).paired, true);
});

test("backend bootstrap selects and verifies the platform's official release archive", () => {
  const tag = "v1.0.2";
  const release = { tag_name: tag, assets: ["locket-v1.0.2.zip", "locket-v1.0.2.tar.gz", "SHA256SUMS.txt"]
    .map(name => ({ name, browser_download_url: `https://github.com/gyf2026/locket-memory/releases/download/${tag}/${name}` })) };
  assert.equal(selectRelease(release, "darwin").archive, "locket-v1.0.2.tar.gz");
  const { archive } = selectRelease(release, "win32");
  assert.equal(archive, "locket-v1.0.2.zip");
  const bytes = Buffer.from("test archive");
  const sums = createHash("sha256").update(bytes).digest("hex") + "  " + archive;
  assert.doesNotThrow(() => verifyArchive(archive, bytes, sums));
  assert.throws(() => verifyArchive(archive, Buffer.from("wrong"), sums), /SHA-256/);
  assert.throws(() => selectRelease({ ...release, prerelease: true }, "darwin"));
  assert.throws(() => selectRelease({ ...release, tag_name: "v1.0.1" }, "darwin"), /桌面录音/);
});

test("recordings wait for consent and retry with the original id and recording time", async t => {
  const temp = await mkdtemp(join(tmpdir(), "locket-recorder-test-"));
  t.after(() => rm(temp, { recursive: true, force: true }));
  const requests = [];
  const queue = new UploadQueue(temp, readConnection(remote), async (url, options) => {
    requests.push({ url, ...options });
    return { status: requests.length === 1 ? 503 : 204 };
  }, () => {});
  await queue.initialize();
  const at = Date.now();
  await queue.enqueue(new ArrayBuffer(3200), at);
  await queue.pump();
  assert.equal(requests.length, 0);
  queue.start();
  await queue.pump();
  assert.equal((await queue.files()).length, 1);
  queue.start();
  await queue.pump();
  assert.equal((await queue.files()).length, 0);
  // 重试沿用原来的片段编号和录制时间;只有"设备当前时间"是每次上传现取的。
  const stable = headers => ({ ...headers, "Device-Now-Ms": "" });
  assert.deepEqual(stable(requests[0].headers), stable(requests[1].headers));
  assert.equal(requests[1].headers["Recorded-At-Ms"], String(at));
  assert.equal(requests[1].headers.Authorization, "Bearer " + remote.recording_token);
  assert.equal(requests[1].redirect, "error");
});

test("a paused server keeps the queue and a renewed connection uploads it", async t => {
  const root = await mkdtemp(join(tmpdir(), "locket-paused-recordings-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  let uploads = 0;
  let snapshot;
  const queue = new UploadQueue(root, remote, async () => {
    uploads += 1;
    return uploads === 1 ? { status: 503, headers: new Headers({ "X-Locket-Error": "recording_paused" }) }
      : { status: 204 };
  }, value => { snapshot = value; });
  await queue.initialize();
  await queue.enqueue(new ArrayBuffer(3200), Date.now());
  queue.start();
  await queue.pump();
  assert.equal(snapshot.errorCode, "recording_paused");
  assert.equal(snapshot.pending, 1);
  await queue.pump();
  assert.equal(uploads, 1);
  queue.start();
  await queue.pump();
  assert.equal(snapshot.pending, 0);
  assert.equal(snapshot.errorCode, "");
});

test("queue retains rejected recordings and uploads the next clip", async t => {
  const root = await mkdtemp(join(tmpdir(), "locket-failed-recordings-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  let requests = 0;
  const queue = new UploadQueue(root, remote, async () => ({ status: ++requests === 1 ? 400 : 204 }), () => {});
  await queue.initialize();
  const at = Date.now();
  await queue.enqueue(new ArrayBuffer(3200), at);
  await queue.enqueue(new ArrayBuffer(3200), at + 100);
  queue.start();
  await queue.pump();
  assert.equal(requests, 2);
  assert.deepEqual(await queue.files(), []);
  assert.equal((await readdir(queue.failedDir)).length, 1);
});

test("a checkpoint recovers after restart and stays with its paired device", async t => {
  const root = await mkdtemp(join(tmpdir(), "locket-recording-checkpoint-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const paired = { ...remote, name: "desk" };
  const original = new UploadQueue(root, paired, async () => assert.fail("not started"), () => {});
  await original.initialize();
  const at = Date.now();
  const id = "a".repeat(24);
  await original.enqueue(new ArrayBuffer(3200), at, id, false);
  await original.enqueue(new ArrayBuffer(6400), at, id, false);
  assert.deepEqual(await original.files(), []);

  const other = new UploadQueue(root, { ...paired, name: "laptop" }, async () => assert.fail("empty"), () => {});
  await other.initialize();
  assert.deepEqual(await other.files(), []);

  const renewed = { ...paired, recording_token: "lk_" + "B".repeat(43) };
  const uploads = [];
  const recovered = new UploadQueue(root, renewed, async (_, request) => {
    uploads.push(request);
    return { status: 204 };
  }, () => {});
  await recovered.initialize();
  await recovered.recoverPartial();
  recovered.start();
  await recovered.pump();
  assert.equal(uploads.length, 1);
  assert.equal(uploads[0].headers["Recording-Id"], id);
  assert.equal(uploads[0].headers.Authorization, "Bearer " + renewed.recording_token);
  assert.equal(uploads[0].body.byteLength, 6400);
});

test("existing token-partitioned recordings migrate with the original upload ID", async t => {
  const root = await mkdtemp(join(tmpdir(), "locket-legacy-recordings-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const legacyHash = createHash("sha256").update(remote.server).update("\n").update(remote.recording_token).digest("hex");
  const legacy = join(root, legacyHash);
  await mkdir(legacy);
  const at = Date.now();
  const id = "b".repeat(24);
  const file = `${at}-${id}.pcm`;
  await writeFile(join(legacy, file), Buffer.alloc(3200));
  const queue = new UploadQueue(root, { ...remote, name: "desk" }, async () => assert.fail("not started"), () => {});
  await queue.initialize();
  await queue.initialize();
  assert.deepEqual(await readdir(legacy), []);
  assert.deepEqual(await queue.files(), [file]);
  assert.equal((await readFile(join(queue.dir, file))).length, 3200);
});

test("the audio worklet sends partial PCM before acknowledging a flush", async () => {
  const code = await readFile(join(__dirname, "../src/pcm.js"), "utf8");
  let Processor;
  const sent = [];
  runInNewContext(code, {
    AudioWorkletProcessor: class {
      constructor() { this.port = { postMessage: data => sent.push(data) }; }
    },
    registerProcessor: (_, impl) => { Processor = impl; },
  });
  const recorder = new Processor();
  recorder.process([[new Float32Array(128)]]);
  recorder.port.onmessage({ data: "flush" });
  assert.equal(sent[0].byteLength, 256);
  assert.equal(sent[1].type, "flushed");
  recorder.process([[new Float32Array(1600)]]);
  assert.equal(sent.length, 2);
});

test("probe reports backend readiness and status codes cleanly", async () => {
  assert.equal(
    await probe(async (url, options) => {
      assert.equal(url, "https://locket.example/api/recordings/status");
      assert.equal(options.headers.Authorization, "Bearer " + remote.recording_token);
      return { ok: true, status: 200, json: async () => ({ ready: true }) };
    }, remote.server, remote.recording_token),
    "ready",
  );
  assert.equal(await probe(async () => ({ ok: false, status: 401 }), remote.server), "protected");
  assert.equal(await probe(async () => ({ ok: false, status: 503 }), remote.server), "paused");
  assert.equal(await probe(async () => ({ ok: false, status: 404 }), remote.server), "unsupported");
  assert.equal(await probe(async () => { throw new Error("ECONNREFUSED"); }, remote.server), "offline");

  // 根路径能响应才说明端口上有服务;响应慢不等于版本不支持
  const servesRoot = async url => {
    if (url.endsWith("/")) return { ok: true, status: 200 };
    throw new TypeError("fetch failed");
  };
  assert.equal(await probe(servesRoot, remote.server), "unsupported");
  const slow = async url => {
    if (url.endsWith("/")) return { ok: true, status: 200 };
    throw Object.assign(new Error("The operation was aborted due to timeout"), { name: "TimeoutError" });
  };
  assert.equal(await probe(slow, remote.server), "offline");
});

test("the voiceprint passage comes from the server, with a fallback for older backends", async () => {
  const serverText = "服务端维护的朗读文本";
  const requests = [];
  const send = async (url, options) => {
    requests.push({ url, ...options });
    return { ok: true, status: 200, json: async () => ({ sample_text: serverText }) };
  };
  assert.deepEqual(await fetchSampleText(send, remote.server, remote.recording_token), { text: serverText, fromServer: true });
  assert.equal(requests[0].url, "https://locket.example/api/recordings/voice-sample");
  assert.equal(requests[0].headers.Authorization, "Bearer " + remote.recording_token);

  const missing = await fetchSampleText(async () => ({ ok: false, status: 404 }), remote.server);
  assert.deepEqual(missing, { text: FALLBACK_TEXT, fromServer: false });
  const offline = await fetchSampleText(async () => { throw new Error("ECONNREFUSED"); }, remote.server);
  assert.deepEqual(offline, { text: FALLBACK_TEXT, fromServer: false });
});

test("consoleUrl embeds console_token in the hash and joins existing query params cleanly", () => {
  assert.equal(consoleUrl(readConnection(local)), "http://127.0.0.1:8765/#/console/overview");
  assert.equal(consoleUrl(readConnection(local), "/console/models?tab=voice"), "http://127.0.0.1:8765/#/console/models?tab=voice");
  const withToken = readConnection({ ...remote, console_token: "lk_" + "B".repeat(43) });
  const encoded = encodeURIComponent(withToken.console_token);
  assert.equal(
    consoleUrl(withToken),
    `https://locket.example/#/console/overview?token=${encoded}`,
  );
  assert.equal(
    consoleUrl(withToken, "/console/models?tab=voice"),
    `https://locket.example/#/console/models?tab=voice&token=${encoded}`,
  );
});

test("dual-mode connectionStatus defaults local mode console to true and preserves remote rules", () => {
  const localDefault = readConnection({ format: 1, mode: "local", server: "http://127.0.0.1:8765" });
  assert.equal(localDefault.console, true);
  assert.deepEqual(connectionStatus(localDefault), {
    mode: "local",
    via: "local",
    server: "http://127.0.0.1:8765",
    name: "recorder",
    console: true,
    needsConsoleToken: false,
    paired: false,
  });

  const localTokenWithoutConsoleField = readConnection({
    format: 1,
    mode: "local",
    server: "http://127.0.0.1:8765",
    recording_token: "lk_" + "H".repeat(43),
  });
  assert.equal(connectionStatus(localTokenWithoutConsoleField).console, true);
  assert.equal(connectionStatus(localTokenWithoutConsoleField).paired, true);

  const remoteStatus = connectionStatus(readConnection(remote));
  assert.equal(remoteStatus.mode, "remote");
  assert.equal(remoteStatus.via, "public");
  assert.equal(remoteStatus.console, false);
  assert.equal(remoteStatus.paired, true);
});

test("findLocalBackend detects managed, user-home, and PATH backends without downloading", async t => {
  const root = await mkdtemp(join(tmpdir(), "locket-find-backend-"));
  t.after(() => rm(root, { recursive: true, force: true }));

  const emptyStorage = join(root, "empty-storage");
  const emptyHome = join(root, "empty-home");
  assert.equal(await findLocalBackend(emptyStorage, { home: emptyHome, pathEnv: "", platform: "linux" }), null);

  const managedStorage = join(root, "managed-storage");
  const managedPython = join(managedStorage, "backend", "server", ".venv", "bin", "python");
  await mkdir(join(managedStorage, "backend", "server", ".venv", "bin"), { recursive: true });
  await writeFile(join(managedStorage, "backend", ".locket-recorder-ready"), "");
  await writeFile(managedPython, "");
  const foundManaged = await findLocalBackend(managedStorage, { home: emptyHome, pathEnv: "", platform: "linux" });
  assert.equal(foundManaged.kind, "managed");
  assert.equal(foundManaged.command, managedPython);

  const homeWithInstall = join(root, "user-home");
  const homePython = join(homeWithInstall, "Locket", "server", ".venv", "Scripts", "python.exe");
  await mkdir(join(homeWithInstall, "Locket", "server", ".venv", "Scripts"), { recursive: true });
  await writeFile(join(homeWithInstall, "Locket", "server", "pyproject.toml"), "[project]\nname='locket-server'\n");
  await writeFile(homePython, "");
  const foundHome = await findLocalBackend(emptyStorage, { home: homeWithInstall, pathEnv: "", platform: "win32" });
  assert.equal(foundHome.kind, "user-home");
  assert.equal(foundHome.command, homePython);
  const pythonw = homePython.replace(/python\.exe$/, "pythonw.exe");
  await writeFile(pythonw, "");
  const hidden = await findLocalBackend(emptyStorage, { home: homeWithInstall, pathEnv: "", platform: "win32" });
  assert.equal(hidden.command, pythonw);

  const binDir = join(root, "bin");
  await mkdir(binDir, { recursive: true });
  const hostLocketBin = join(binDir, process.platform === "win32" ? "locket.cmd" : "locket");
  await writeFile(hostLocketBin, process.platform === "win32" ? "@echo off\r\n" : "#!/bin/sh\n");
  if (process.platform !== "win32") await chmod(hostLocketBin, 0o755);
  const foundPath = await findLocalBackend(emptyStorage, {
    home: emptyHome, pathEnv: binDir, platform: process.platform,
  });
  assert.equal(foundPath.kind, "path");
  assert.equal(foundPath.command, hostLocketBin);

  const linuxLocketBin = join(binDir, "locket");
  await writeFile(linuxLocketBin, "#!/bin/sh\n");
  if (process.platform !== "win32") await chmod(linuxLocketBin, 0o755);
  const foundCross = await findLocalBackend(emptyStorage, {
    home: emptyHome, pathDirs: [binDir], platform: "linux",
  });
  assert.equal(foundCross.kind, "path");
  assert.equal(foundCross.command, linuxLocketBin);
});

test("local discovery distinguishes refusal, installation, running and occupied ports without starting anything", async () => {
  const options = { home: "", pathEnv: "", platform: "win32", access: async () => { throw new Error("absent"); } };
  const offline = async url => {
    assert.equal(url, local.server + "/");
    throw new Error("offline", { cause: { code: "ECONNREFUSED" } });
  };
  assert.deepEqual(await inspectLocalBackend(offline, "storage", options),
    { state: "not_installed", targetDir: join("storage", "backend") });
  assert.deepEqual(await inspectLocalBackend(offline, "storage", { ...options, access: async () => {} }),
    { state: "stopped" });
  const running = async () => ({ ok: true, text: async () => "<title>Locket</title>" });
  assert.deepEqual(await inspectLocalBackend(running, "storage", options), { state: "running" });
  const unrelated = async () => ({ ok: true, text: async () => "<title>Other</title>" });
  assert.equal((await inspectLocalBackend(unrelated, "storage", options)).state, "unavailable");
  for (const send of [async () => ({ status: 401 }), async () => ({ status: 404 }), async () => ({ status: 500 }), async () => { throw new Error("timeout"); }]) {
    assert.deepEqual(await inspectLocalBackend(send, "storage", options), { state: "unavailable" });
  }
});

test("install-time mirror fallback applies only during downloadReleaseArchive and enforces SHA-256", async () => {
  assert.equal(resolveMirrorPrefix(""), "");
  assert.equal(resolveMirrorPrefix("http://mirror.example"), "");
  assert.equal(resolveMirrorPrefix("https://mirror.example/"), "https://mirror.example");
  assert.equal(resolveMirrorPrefix("none"), "");

  const tag = "v1.0.18";
  const archive = `locket-${tag}.tar.gz`;
  const bytes = Buffer.from("official-release-archive");
  const sums = createHash("sha256").update(bytes).digest("hex") + "  " + archive + "\n";
  const releaseJson = {
    tag_name: tag,
    assets: [archive, "SHA256SUMS.txt"].map(name => ({
      name,
      browser_download_url: `https://github.com/gyf2026/locket-memory/releases/download/${tag}/${name}`,
    })),
  };

  const older = JSON.parse(JSON.stringify(releaseJson).replaceAll(tag, "v1.0.9"));
  const calls = [];
  const downloaded = await downloadReleaseArchive(async url => {
    calls.push(url);
    if (url === "https://api.github.com/repos/gyf2026/locket-memory/releases?per_page=10") {
      return { ok: true, status: 200, json: async () => [older, releaseJson] };
    }
    if (url === `https://github.com/gyf2026/locket-memory/releases/download/${tag}/SHA256SUMS.txt`) {
      return { ok: true, status: 200, text: async () => sums };
    }
    if (url === `https://custom-mirror.example/https://github.com/gyf2026/locket-memory/releases/download/${tag}/${archive}`) {
      return { ok: true, status: 200, arrayBuffer: async () => bytes };
    }
    return { ok: false, status: 404 };
  }, "linux", () => {}, "https://custom-mirror.example");

  assert.equal(downloaded.archive, archive);
  assert.deepEqual(downloaded.bytes, bytes);
  assert.ok(calls.some(u => u === "https://api.github.com/repos/gyf2026/locket-memory/releases?per_page=10"));
  assert.equal(calls.filter(u => u.startsWith("https://custom-mirror.example/")).length, 1);

  await assert.rejects(
    () => downloadReleaseArchive(async url => {
      if (url.endsWith("/releases?per_page=10")) return { ok: true, status: 200, json: async () => [older, releaseJson] };
      if (url.endsWith(`/${archive}`)) return { ok: true, status: 200, arrayBuffer: async () => Buffer.from("tampered") };
      if (url.endsWith("/SHA256SUMS.txt")) return { ok: true, status: 200, text: async () => sums };
      return { ok: false, status: 404 };
    }, "linux", () => {}, "none"),
    /SHA-256/,
  );

  // probe never touches any mirror prefix
  const probeUrls = [];
  assert.equal(await probe(async url => {
    probeUrls.push(url);
    throw new Error("ECONNREFUSED");
  }, "http://127.0.0.1:8765"), "offline");
  assert.ok(probeUrls.every(u => u.startsWith("http://127.0.0.1:8765/")));
});

test("desktop client removes JSON config import and exposes dual-mode + install-prompt + tray contracts", async () => {
  const srcDir = join(__dirname, "../src");
  const [preload, main, html, renderer] = await Promise.all([
    readFile(join(srcDir, "preload.cjs"), "utf8"),
    readFile(join(srcDir, "main.cjs"), "utf8"),
    readFile(join(srcDir, "index.html"), "utf8"),
    readFile(join(srcDir, "renderer.js"), "utf8"),
  ]);

  assert.ok(!preload.includes("importConfig"));
  assert.ok(!preload.includes('call("import")'));
  assert.ok(preload.includes('checkLocal: call("check-local")'));
  assert.ok(preload.includes('installLocal: call("install-local")'));
  assert.ok(preload.includes('openLocalConsole: call("open-local-console")'));
  assert.ok(preload.includes('voiceSampleText: call("voice-sample-text")'));

  assert.ok(!main.includes('handle("import"'));
  assert.ok(main.includes('handle("check-local"'));
  assert.ok(main.includes('handle("install-local"'));
  assert.ok(main.includes('handle("open-local-console"'));
  assert.ok(main.includes("isLoopbackUrl(url)"));
  assert.ok(main.includes("globalThis.fetch(url, withLanguage(options))"));
  assert.ok(main.includes("net.fetch(url, withLanguage(options))"));
  assert.ok(main.includes("new Tray("));
  assert.ok(main.includes("nativeImage.createFromPath(ICON)"));
  const logo = await readFile(join(srcDir, "locket.png"));
  assert.deepEqual(logo, await readFile(join(srcDir, "../../web-ui/public/locket-squirrel.png")));
  assert.ok((await readFile(join(srcDir, "../icons/locket.ico"))).includes(logo));
  assert.equal((await readFile(join(srcDir, "../icons/locket.icns"))).subarray(0, 4).toString(), "icns");
  assert.equal((await readFile(join(srcDir, "../icons/locket.ico"))).readUInt16LE(2), 1);
  assert.ok(main.includes("lastProbe"));
  assert.ok(main.includes('handle("voice-sample-text"'));
  assert.ok(main.includes('headers.set("Accept-Language", acceptLanguage(trayLanguage))'));

  // The passage is no longer hardcoded in the page; it is fetched when the panel opens.
  assert.ok(!html.includes("清晨的风吹过街角"));
  assert.ok(html.includes('id="voice-sample-text"'));
  assert.ok(html.includes('id="voice-sample-translation"'));
  assert.ok(renderer.includes("api.voiceSampleText()"));
  assert.ok(!renderer.includes("清晨的风吹过街角"));

  assert.ok(!html.includes('id="import"'));
  assert.ok(html.includes('id="use-local"'));
  assert.ok(html.includes('id="open-local-console"'));
  assert.ok(html.includes('id="install-confirm"'));
  assert.ok(html.includes('id="install-confirm-yes"'));
  assert.ok(html.includes('id="install-confirm-no"'));
  assert.ok(html.includes('id="pair-url"'));
  assert.ok(html.includes('id="pair-submit"'));

  assert.ok(!renderer.includes("importConfig"));
  assert.ok(renderer.includes("api.checkLocal()"));
  assert.ok(renderer.includes("api.installLocal(link)"));
  assert.ok(renderer.includes("api.openLocalConsole"));
  assert.ok(renderer.includes('result?.state === "not_installed"'));
  assert.ok(renderer.includes('result?.state === "protected"'));

  assert.equal(isLoopbackUrl("http://127.0.0.1:8765/api/recordings/status"), true);
  assert.equal(isLoopbackUrl("http://localhost:8765/api/admin/tokens"), true);
  assert.equal(isLoopbackUrl("http://[::1]:8765/"), true);
  assert.equal(isLoopbackUrl("http://192.168.1.10:8765/"), false);
  assert.equal(isLoopbackUrl("https://locket.example/"), false);
  assert.equal(isLoopbackUrl("not-a-url"), false);
});

test("clip timestamps follow the monotonic clock and re-anchor after a clock change or sleep", () => {
  const { createClipClock } = require("../src/clip-time.js");
  let wall = 1_800_000_000_000;
  let mono = 5_000;
  const clock = createClipClock(() => wall, () => mono);
  const first = clock();
  assert.equal(first, wall);
  wall += 30_000;
  mono += 30_000;
  assert.equal(clock(), first + 30_000);

  // 系统时钟被往回拨 1 小时(或休眠唤醒后重新对齐):以当前墙上时间为准,不再沿用旧偏移。
  wall -= 3_600_000;
  assert.equal(clock(), wall);

  // 小幅校时(不到 2 秒)不重新对齐,片段时间继续单调前进。
  wall += 500;
  const before = clock();
  mono += 1_000;
  assert.equal(clock(), before + 1_000);
});

test("the offline cache is capped by time and reports how full it is", async t => {
  const root = await mkdtemp(join(tmpdir(), "locket-offline-cap-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const clip = 60 * 32_000;
  let snapshot;
  const queue = new UploadQueue(root, readConnection(remote), async () => assert.fail("not started"),
    value => { snapshot = value; }, { maxBytes: 3 * clip });
  await queue.initialize();
  const at = Date.now() - 600_000;
  await queue.enqueue(new ArrayBuffer(clip), at, "a".repeat(24));
  await queue.enqueue(new ArrayBuffer(clip), at + 60_000, "b".repeat(24));
  await queue.status();
  assert.equal(snapshot.pending, 2);
  assert.equal(snapshot.pendingBytes, 2 * clip);
  assert.equal(snapshot.maxBytes, 3 * clip);

  // 缓存写满后,正在录的那一段仍能落盘;再往后才拒绝新片段。
  await queue.enqueue(new ArrayBuffer(clip), at + 120_000, "c".repeat(24));
  await queue.enqueue(new ArrayBuffer(clip), at + 180_000, "d".repeat(24));
  await assert.rejects(() => queue.enqueue(new ArrayBuffer(clip), at + 240_000, "e".repeat(24)), /已满/);
  assert.equal((await queue.files()).length, 4);

  // 正在录的那一段的中间存档仍可覆盖写入,不占新空间。
  await queue.enqueue(new ArrayBuffer(clip / 2), at + 180_000, "d".repeat(24), false);
  assert.equal((await queue.files()).length, 4);

  // 上限可以随时调整,调大后继续录。
  queue.setMaxBytes(10 * clip);
  await queue.enqueue(new ArrayBuffer(clip), at + 240_000, "e".repeat(24));
  await queue.status();
  assert.equal((await queue.files()).length, 5);
  assert.equal(snapshot.pendingBytes, 5 * clip + clip / 2); // 含那段尚未收尾的中间存档
  assert.equal(snapshot.maxBytes, 10 * clip);
});

test("a sixty-second clip is accepted and uploads with the device time", async t => {
  const root = await mkdtemp(join(tmpdir(), "locket-long-clip-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const requests = [];
  const queue = new UploadQueue(root, readConnection(remote), async (url, options) => {
    requests.push({ url, ...options });
    return { status: 204 };
  }, () => {});
  await queue.initialize();
  const at = Date.now() - 61_000;
  await queue.enqueue(new ArrayBuffer(60 * 32_000), at);
  queue.start();
  await queue.pump();
  assert.equal(requests.length, 1);
  assert.equal(requests[0].body.byteLength, 60 * 32_000);
  assert.equal(requests[0].headers["Recorded-At-Ms"], String(at));
  assert.ok(Math.abs(Number(requests[0].headers["Device-Now-Ms"]) - Date.now()) < 5_000);
  await assert.rejects(() => queue.enqueue(new ArrayBuffer(60 * 32_000 + 2), Date.now()), /无效/);
});

test("the recorder splits clips by connection, caps the offline cache and uses the clip clock", async () => {
  const srcDir = join(__dirname, "../src");
  const [preload, main, html, renderer, queueSource] = await Promise.all([
    readFile(join(srcDir, "preload.cjs"), "utf8"),
    readFile(join(srcDir, "main.cjs"), "utf8"),
    readFile(join(srcDir, "index.html"), "utf8"),
    readFile(join(srcDir, "renderer.js"), "utf8"),
    readFile(join(srcDir, "queue.cjs"), "utf8"),
  ]);

  assert.ok(renderer.includes("CLIP_PACKETS_ONLINE"));
  assert.ok(renderer.includes("CLIP_PACKETS_OFFLINE"));
  assert.ok(renderer.includes("createClipClock"));
  assert.ok(renderer.includes("api.setOfflineMinutes"));
  assert.ok(html.includes('id="offline-minutes"'));
  assert.ok(html.includes('src="./clip-time.js"'));
  assert.ok(preload.includes('setOfflineMinutes: call("set-offline-minutes")'));
  assert.ok(main.includes('handle("set-offline-minutes"'));
  assert.ok(queueSource.includes("Device-Now-Ms"));
  assert.ok(queueSource.includes("setMaxBytes"));
});

test("disk full is distinct from offline and pending clips drain with original IDs after recovery", async t => {
  const root = await mkdtemp(join(tmpdir(), "locket-storage-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const full = { status: 507, headers: new Headers({ "X-Locket-Error": "recording_storage_full" }) };
  assert.equal(await probe(async () => full, remote.server), "storage");
  let snapshot;
  const ids = [];
  const queue = new UploadQueue(root, remote, async (_, options) => {
    ids.push(options.headers["Recording-Id"]);
    if (ids.length === 1) return full;
    if (ids.length === 2) return { status: 503, headers: new Headers({ "X-Locket-Error": "recording_unavailable" }) };
    return { status: 204 };
  }, value => { snapshot = value; });
  await queue.initialize();
  const at = Date.now() - 60000;
  await queue.enqueue(new ArrayBuffer(960000), at, "a".repeat(24));
  await queue.enqueue(new ArrayBuffer(960000), at + 30000, "b".repeat(24));
  queue.start();
  await queue.pump();
  assert.equal(snapshot.pending, 2);
  assert.equal(snapshot.failed, 0);
  assert.equal(snapshot.errorCode, "recording_storage_full");
  assert.match(snapshot.error, /磁盘空间不足/);
  await queue.pump();
  assert.equal(ids.length, 1);
  queue.start();
  await queue.pump();
  assert.equal(snapshot.errorCode, "recording_save_failed");
  assert.equal(snapshot.pending, 2);
  queue.start();
  await queue.pump();
  assert.deepEqual(ids, ["a", "a", "a", "b"].map(c => c.repeat(24)));
  assert.equal(snapshot.pending, 0);
  assert.equal(snapshot.error, "");
});

test("desktop launches leave host and microphone settings to the backend", () => {
  const { localEnvironment } = require("../src/backend.cjs");
  const env = localEnvironment({ LOCKET_NO_START: "1" });
  assert.equal(env.LOCKET_SERVER_HOST, undefined);
  assert.equal(env.LOCKET_SOURCES_MIC_ENABLED, undefined);
  assert.equal(env.LOCKET_NO_START, "1");
});

test("Windows taskbar and shortcuts share the recorder identity", async () => {
  const main = await readFile(join(__dirname, "../src/main.cjs"), "utf8");
  const installer = await readFile(join(__dirname, "../windows-installer.iss"), "utf8");
  const { appId, setTaskbarIcon } = require("../src/windows-icons.cjs");
  assert.equal(appId, "com.locket.recorder");
  assert.ok(main.includes("app.setAppUserModelId(windowsIcons.appId)"));
  const calls = [];
  const icon = "C:\\Test Folder\\locket-taskbar-v2.ico";
  setTaskbarIcon({
    setAppDetails: details => calls.push([details.appId, details.appIconPath]),
    setIcon: value => calls.push(value),
  }, icon, "C:\\Test Folder\\Locket Recorder.exe");
  assert.deepEqual(calls, [[appId, icon], icon]);
  assert.equal(installer.match(/AppUserModelID: "com\.locket\.recorder"/g)?.length, 2);
  assert.ok(main.includes('shell.openExternal("ms-settings:appsfeatures")'));
});

for (const platform of ["darwin", "win32"]) {
  test(platform + " close hides idle and recording windows, reopen restores, explicit quit closes", async () => {
    const source = await readFile(join(__dirname, "../src/main.cjs"), "utf8");
    const calls = [];
    const context = {
      process: { platform }, tray: { isDestroyed: () => false },
      window: {
        isDestroyed: () => false, isMinimized: () => false,
        hide: () => calls.push("hide"), show: () => calls.push("show"), focus: () => calls.push("focus"),
      },
      event: { preventDefault: () => calls.push("prevent") },
      quitting: false, recording: false,
    };
    runInNewContext(source.slice(source.indexOf("function showRecorder()"), source.indexOf("function updateTrayMenu()"))
      + "closeRecorder(event); showRecorder(); recording = true; closeRecorder(event); quitting = true; closeRecorder(event);", context);
    assert.deepEqual(calls, ["prevent", "hide", "show", "focus", "prevent", "hide"]);
  });
}

test("local controls preserve pairing, confirm shutdown and isolate remote and recording sessions", async () => {
  const source = await readFile(join(__dirname, "../src/main.cjs"), "utf8");
  const calls = [];
  const context = {
    LOCAL_SERVER: "http://127.0.0.1:8765", config: { server: "https://example.org" },
    recording: false, voiceSampleActive: false, connection: null, localSetupInFlight: false,
    clientUpdateInFlight: false, quitting: false, quitInFlight: false, window: {}, trayLanguage: "zh",
    translateRecorder: text => text, storage: () => ".", progress() {}, status() {},
    dialog: { showMessageBox: async () => ({ response: 0 }) },
    inspectLocalBackend: async () => ({ state: calls.length ? "running" : "stopped" }), checkHealth: async () => {},
    startLocalBackend: async (...args) => calls.push(args.at(-1)),
    backendAdminHeaders: require("../src/updater.cjs").backendAdminHeaders,
    queue: { deactivate: async () => calls.push("deactivated") }, AbortSignal,
    waitForLocalExit: async () => calls.push("wait"),
    send: async (url, options) => {
      assert.equal(url, "http://127.0.0.1:8765/api/admin/desktop/shutdown");
      assert.equal(options.headers.Authorization, "Bearer console");
      assert.equal(options.redirect, "error");
      calls.push("shutdown");
      return { ok: true, json: async () => ({ stopping: true }) };
    },
  };
  runInNewContext(source.slice(source.indexOf("function isDefaultLocal"), source.indexOf("async function waitForLocalExit")), context);
  await assert.rejects(context.controlLocal("invalid"), /本地/);
  context.config = { server: context.LOCAL_SERVER, recording_token: "paired", console_token: "console" };
  await context.controlLocal("start");
  await context.controlLocal("stop");
  assert.deepEqual(calls, ["paired"]);
  context.dialog.showMessageBox = async () => ({ response: 1 });
  context.recording = true;
  await assert.rejects(context.controlLocal("stop"), /录音/);
  context.recording = false;
  await context.controlLocal("stop");
  assert.deepEqual(calls, ["paired", "shutdown", "deactivated", "wait"]);
  assert.equal(context.localSetupInFlight, false);
  context.config = { server: "https://example.org", console_token: "remote", recording_token: "remote" };
  context.send = async (url, options) => {
    assert.equal(url, context.LOCAL_SERVER + "/api/admin/desktop/shutdown");
    assert.equal(options.headers.Authorization, undefined);
    return { ok: true, json: async () => ({ stopping: true }) };
  };
  calls.length = 0;
  await context.controlLocal("start");
  await context.controlLocal("stop");
  assert.deepEqual(calls, [undefined, "wait"]);
});

test("local setup rechecks installation before download and preserves the remote connection", async () => {
  const source = await readFile(join(__dirname, "../src/main.cjs"), "utf8");
  const calls = [];
  let installed = false;
  const context = {
    LOCAL_SERVER: local.server, recording: false, voiceSampleActive: false, connection: null,
    localSetupInFlight: false, clientUpdateInFlight: false, quitting: false, quitInFlight: false,
    path: require("node:path"), storage: () => "storage", resources: () => "resources",
    status: () => ({ connected: true }), progress() {}, send() {},
    inspectLocalBackend: async () => ({ state: installed ? "stopped" : "not_installed" }),
    findLocalBackend: async () => installed ? { kind: "user-home" } : null,
    installLatest: async () => { calls.push("install"); installed = true; },
    fs: { writeFile: async () => calls.push("mark") },
    startLocalBackend: async () => { calls.push("start"); return "ready"; },
    finishLocalProbe: async () => { calls.push("link"); return { state: "ready" }; },
  };
  runInNewContext(source.slice(source.indexOf("async function setupLocal"), source.indexOf("function registerIpc")), context);
  assert.equal((await context.setupLocal(false)).state, "not_installed");
  assert.deepEqual(calls, []);
  installed = true;
  await context.setupLocal(true, false);
  assert.deepEqual(calls, ["start"]);
  installed = false;
  await context.setupLocal(true);
  assert.deepEqual(calls, ["start", "install", "mark", "start", "link"]);
  assert.equal(context.localSetupInFlight, false);
});

test("saved credentials use Electron async storage and read the decrypted result", async () => {
  const source = await readFile(join(__dirname, "../src/main.cjs"), "utf8");
  assert.doesNotMatch(source, /safeStorage\.(?:encryptString|decryptString|isEncryptionAvailable)\(/);
  const context = {
    config: null, queue: null, configPath: () => "connection.bin", send() {}, updateQueue() {},
    path: require("node:path"), storage: () => ".", offlineBytes: () => 0,
    fs: { readFile: async () => Buffer.from("saved") },
    safeStorage: { decryptStringAsync: async bytes => ({ result: JSON.stringify({ token: bytes.toString() }) }) },
    readConnection: value => value, UploadQueue: class { async initialize() {} },
    progress: assert.fail,
  };
  runInNewContext(source.slice(source.indexOf("async function loadSaved"), source.indexOf("async function connect()")), context);
  await context.loadSaved();
  assert.equal(context.config.token, "saved");
});

test("managed local authorization verifies the listener, keeps the offline queue and separates credentials", async () => {
  const { pairManaged } = require("../src/managed-pairing.cjs");
  const server = "http://127.0.0.1:8765";
  const base = { format: 1, mode: "local", server };
  const token = "lk_" + "a".repeat(43);
  const consoleToken = "lk_" + "b".repeat(43);
  const steps = [];
  const options = {
    directory: async () => ({ command: "pythonw.exe", cwd: "/managed/server" }),
    verify: async () => steps.push("verified"),
    run: async (command, args, opts) => {
      assert.equal(command, "python.exe");
      assert.equal(opts.cwd, "/managed/server");
      steps.push("issued");
      return { stdout: "x".repeat(32) };
    },
  };
  const next = await pairManaged(async (url, opts) => {
    assert.equal(url, server + "/api/recordings/pair/" + "x".repeat(32));
    assert.equal(opts.redirect, "error");
    steps.push("claimed");
    return { ok: true, json: async () => ({ ...base, recording_token: token, console_token: consoleToken }) };
  }, "storage", options);
  assert.deepEqual(steps, ["verified", "issued", "claimed"]);
  assert.equal(new UploadQueue("queue", next).dir, new UploadQueue("queue", base).dir);
  assert.equal(consoleUrl(next), server + "/#/console/overview?token=" + consoleToken);
  assert.ok(!JSON.stringify(connectionStatus(next)).includes("lk_"));
  await assert.rejects(pairManaged(assert.fail, "storage", {
    ...options, verify: async () => { throw Error("listener mismatch"); },
  }), /listener mismatch/);
  assert.equal(steps.length, 3);
});

test("backend-only index bypasses quota and stays usable during API backoff", async () => {
  const bytes = Buffer.from("verified backend");
  const hash = require("node:crypto").createHash("sha256").update(bytes).digest("hex");
  let online = false;
  let apiCalls = 0;
  const send = async url => {
    if (url === "https://raw.githubusercontent.com/gyf2026/locket-memory/updates/backend.json") {
      return { ok: online, json: async () => ({ format: 1, component: "backend", version: "1.7.13" }) };
    }
    if (url.startsWith("https://api.github.com/")) {
      apiCalls++;
      return { status: 429, headers: new Headers({ "Retry-After": "60" }) };
    }
    assert.ok(url.startsWith("https://github.com/gyf2026/locket-memory/releases/download/v1.7.13/"));
    if (url.endsWith("/SHA256SUMS.txt")) return { ok: true, text: async () => hash + "  locket-v1.7.13.zip" };
    return { ok: true, arrayBuffer: async () => bytes };
  };
  for (let i = 0; i < 2; i++) await assert.rejects(downloadReleaseArchive(send, "win32"), /限流/);
  online = true;
  assert.equal((await downloadReleaseArchive(send, "win32")).archive, "locket-v1.7.13.zip");
  assert.equal(apiCalls, 1);
});

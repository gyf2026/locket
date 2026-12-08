"use strict";

const assert = require("node:assert/strict");
const { createHash } = require("node:crypto");
const { mkdtemp, rm } = require("node:fs/promises");
const { tmpdir } = require("node:os");
const { join } = require("node:path");
const { test } = require("node:test");
const { LocalMicHandoff } = require("../src/local-mic.cjs");
const { probe, selectRelease, verifyArchive } = require("../src/backend.cjs");
const { claimPairing, connectionStatus, consoleUrl, readConnection, readPairingUrl } = require("../src/connection.cjs");
const { UploadQueue } = require("../src/queue.cjs");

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
    .map(name => ({ name, browser_download_url: `https://github.com/gyf2026/locket/releases/download/${tag}/${name}` })) };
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
  assert.deepEqual(requests[0].headers, requests[1].headers);
  assert.equal(requests[1].headers["Recorded-At-Ms"], String(at));
  assert.equal(requests[1].headers.Authorization, "Bearer " + remote.recording_token);
  assert.equal(requests[1].redirect, "error");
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

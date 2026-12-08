"use strict";

const assert = require("node:assert/strict");
const { createHash } = require("node:crypto");
const { mkdtemp, rm } = require("node:fs/promises");
const { tmpdir } = require("node:os");
const { join } = require("node:path");
const { test } = require("node:test");
const { selectRelease, verifyArchive } = require("../src/backend.cjs");
const { claimPairing, connectionStatus, readConnection, readPairingUrl } = require("../src/connection.cjs");
const { UploadQueue } = require("../src/queue.cjs");

const local = { format: 1, mode: "local", server: "http://127.0.0.1:8765", name: "local" };
const remote = { format: 1, mode: "remote", server: "https://locket.example", recording_token: "lk_" + "A".repeat(43) };

test("only direct loopback is tokenless; remote permissions remain separate", () => {
  assert.equal(readConnection(local).recording_token, undefined);
  assert.equal(connectionStatus(readConnection(remote)).console, false);
  assert.equal(connectionStatus(readConnection({ ...remote, console_token: "lk_" + "B".repeat(43) })).console, true);
  assert.throws(() => readConnection({ ...local, server: "https://locket.example" }));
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

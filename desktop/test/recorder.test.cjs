"use strict";

const assert = require("node:assert/strict");
const { createHash } = require("node:crypto");
const { mkdtemp, rm } = require("node:fs/promises");
const { tmpdir } = require("node:os");
const { join } = require("node:path");
const { test } = require("node:test");
const { selectRelease, verifyArchive } = require("../src/backend.cjs");
const { connectionStatus, readConnection } = require("../src/connection.cjs");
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

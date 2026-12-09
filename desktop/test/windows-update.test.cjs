"use strict";

const assert = require("node:assert/strict");
const { execFile } = require("node:child_process");
const { createHash } = require("node:crypto");
const { existsSync } = require("node:fs");
const { mkdir, mkdtemp } = require("node:fs/promises");
const { tmpdir } = require("node:os");
const { extname, join } = require("node:path");
const { test } = require("node:test");
const { promisify } = require("node:util");
const { downloadRecorderAsset, applyClientUpdate } = require("../src/updater.cjs");

test("Windows packaged Electron stages and applies an ASAR in a Unicode path", {
  skip: process.platform !== "win32" || !process.versions.electron,
}, async t => {
  const { readFile, rm, writeFile } = require("original-fs").promises;
  const root = await mkdtemp(join(tmpdir(), "Locket 更新 '测试'-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const resourcesPath = join(root, "resources");
  await mkdir(resourcesPath);
  const installed = join(resourcesPath, "app.asar");
  const installedBundle = join(process.resourcesPath, "app.asar");
  const bytes = await readFile(existsSync(installedBundle) ? installedBundle : join(process.resourcesPath, "default_app.asar"));
  // Keep a readable ASAR header while making the installed bytes distinct.
  await writeFile(installed, Buffer.concat([bytes, Buffer.from([0])]));

  const name = "recorder-locket-app.asar";
  const downloadUrl = "https://example.invalid/" + name;
  const checksumsUrl = "https://example.invalid/SHA256SUMS.txt";
  const hash = createHash("sha256").update(bytes).digest("hex");
  const send = async url => url === checksumsUrl
    ? { ok: true, text: async () => `${hash}  ${name}\n` }
    : { ok: true, arrayBuffer: async () => bytes };
  const downloaded = await downloadRecorderAsset(send, {
    assetName: name, updateMode: "asar", checksumsUrl, downloadUrl,
  }, "none");
  t.after(() => rm(downloaded.tempDir, { recursive: true, force: true }));
  assert.equal(extname(downloaded.assetPath), ".download");

  const result = await applyClientUpdate({
    ...downloaded, resourcesPath, pid: 2147483647,
    execPath: join(process.env.SystemRoot, "System32", "where.exe"),
    launchHelper: (command, args) => promisify(execFile)(command, args, { timeout: 40_000 }),
  });
  assert.equal(result.relaunching, true);
  assert.equal(existsSync(downloaded.tempDir), false, "PowerShell should finish the update and clean up");
  assert.deepEqual(await readFile(installed), bytes);
});

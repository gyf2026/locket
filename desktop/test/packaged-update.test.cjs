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

test("Packaged Electron stages and applies an ASAR in a Unicode path", {
  skip: !["darwin", "win32"].includes(process.platform) || !process.versions.electron,
}, async t => {
  const { readFile, rm, writeFile } = require("original-fs").promises;
  const root = await mkdtemp(join(tmpdir(), "Locket 更新 '$test'-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const onMac = process.platform === "darwin";
  const contents = join(root, "Locket Test.app", "Contents");
  const resourcesPath = onMac ? join(contents, "Resources") : join(root, "resources");
  const execPath = onMac ? join(contents, "MacOS", "Locket Test") : join(process.env.SystemRoot, "System32", "where.exe");
  await mkdir(resourcesPath, { recursive: true });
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

  const options = { ...downloaded, resourcesPath, execPath };
  if (onMac) {
    const result = await applyClientUpdate({
      ...options, pid: 2147483647,
      launchHelper: (command, args) => promisify(execFile)(command, args, { timeout: 40_000 }),
    });
    assert.equal(result.relaunching, true);
  } else {
    // The process that spawns the helper must actually exit. A fake PID
    // misses Windows terminating child processes with the recorder's job.
    const run = `
      const opts = JSON.parse(process.argv[1]);
      require(process.argv[2]).applyClientUpdate(opts).then(result => {
        const ready = require("node:path").join(opts.tempDir, "apply-asar-update.ps1.ready");
        if (!result.relaunching || !require("node:fs").existsSync(ready)) process.exit(1);
        process.exit(0);
      }).catch(error => { console.error(error); process.exit(1); });
    `;
    await promisify(execFile)(process.execPath, ["-e", run, JSON.stringify(options), require.resolve("../src/updater.cjs")], {
      windowsHide: true, timeout: 30_000, env: { ...process.env, ELECTRON_RUN_AS_NODE: "1" },
    });
    for (let i = 0; i < 200 && existsSync(downloaded.tempDir); i++) {
      await new Promise(resolve => setTimeout(resolve, 100));
    }
  }
  assert.equal(existsSync(downloaded.tempDir), false, "The update helper should finish and clean up");
  assert.deepEqual(await readFile(installed), bytes);
});

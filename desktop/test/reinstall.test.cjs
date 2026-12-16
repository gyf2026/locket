"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const { tmpdir } = require("node:os");
const { join } = require("node:path");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { verifyManagedListener, legacyUpgrade, managedDirectory, replaceManaged, runningServer, stopManaged, reinstall } = require("../src/reinstall.cjs");

const config = { mode: "local", server: "http://127.0.0.1:8765", console: true };
const info = { current_version: "1.6.4", latest_version: "1.7.1", available: true, can_auto_update: true };
const win = process.platform === "win32";
const desktop = win || process.platform === "darwin";

async function fixture(t) {
  const storage = await fs.mkdtemp(join(tmpdir(), "locket test-"));
  t.after(() => fs.rm(storage, { recursive: true, force: true }));
  const root = join(storage, "backend");
  const install = async dest => {
    const bin = join(dest, "server/.venv", win ? "Scripts" : "bin");
    await fs.mkdir(bin, { recursive: true });
    await fs.writeFile(join(bin, win ? "python.exe" : "python"), "");
    await fs.mkdir(join(dest, "server/data"));
    await fs.writeFile(join(dest, ".locket-install"), "");
  };
  await install(root);
  await fs.writeFile(join(root, ".locket-recorder-ready"), "");
  await fs.writeFile(join(root, "server/data/old"), "old");
  const previous = await managedDirectory(storage);
  const status = { serve: { running: true, pid: 98765, version: info.current_version }, storage: { data_dir: join(root,"server/data") } };
  const send = async url => {
    assert.equal(url, config.server + "/api/status");
    return { ok: true, json: async () => status };
  };
  return { storage, root, install, previous, status, send };
}

test("only a transition from legacy to 1.7+ requires reinstallation", async () => {
  assert.ok(legacyUpgrade(info));
  for (const patch of [{ available: false }, { current_version: "1.7.0" }, { latest_version: "1.6.9" }, { current_version: "" }]) {
    assert.equal(legacyUpgrade({ ...info, ...patch }), false);
  }
  await assert.rejects(reinstall({ config: { ...config, mode: "remote" }, info }), /本机后端/);
});

test("reject missing markers, mismatched data and redirected directories", async t => {
  const { storage, root, previous, send, status } = await fixture(t);
  status.storage.data_dir = storage;
  await assert.rejects(runningServer(send, config, previous, info.current_version), /本机后端/);
  await fs.unlink(join(root, ".locket-install"));
  await assert.rejects(managedDirectory(storage));
  await fs.writeFile(join(root, ".locket-install"), "");
  await fs.rename(root, join(storage, "other"));
  await fs.symlink(join(storage, "other"), root, win ? "junction" : "dir");
  await assert.rejects(managedDirectory(storage));
});

test("cancelling the native confirmation never downloads or stops the server", { skip: !desktop }, async t => {
  const { storage, root, send } = await fixture(t);
  const result = await reinstall({ storage, config, info, send, confirm: async folder => {
    assert.equal(folder, root);
    return false;
  } });
  assert.ok(result.cancelled);
  assert.equal(await fs.readFile(join(root, "server/data/old"), "utf8"), "old");
});

test("failed install restores the original tree, failed startup retains it", async t => {
  const { storage, previous, root, install } = await fixture(t);
  await assert.rejects(replaceManaged(storage, previous, async dest => {
    await install(dest);
    throw new Error("sync");
  }), /sync/);
  assert.equal(await fs.readFile(join(root, "server/data/old"), "utf8"), "old");
  await assert.rejects(replaceManaged(storage, previous, install, async () => { throw new Error("startup"); }), /startup/);
  const saved = (await fs.readdir(storage)).filter(n => n.startsWith("backend-upgrade-"));
  assert.ok((await Promise.all(saved.map(n => fs.readFile(join(storage,n,"previous/server/data/old"), "utf8").catch(() => "")))).includes("old"));
});

test("verified reinstall removes only managed data, leaving linked originals and queued clips", async t => {
  const { storage, root, previous, install } = await fixture(t);
  await fs.mkdir(join(storage, "recordings"));
  const clip = join(storage, "recordings", "clip");
  await fs.writeFile(clip, "keep");
  await fs.symlink(join(storage, "recordings"), join(root, "link"), win ? "junction" : "dir");
  const result = await replaceManaged(storage, previous, install, async next => {
    assert.equal(next.destination, root);
    return "ready";
  });
  assert.equal(result, "ready");
  assert.deepEqual((await fs.readdir(storage)).sort(), ["backend","recordings"]);
  assert.equal(await fs.readFile(clip,"utf8"), "keep");
  await assert.rejects(fs.stat(join(root, "server/data/old")), { code: "ENOENT" });
});

test("stop only the verified local listener, using an isolated test process", { skip: !desktop, timeout: 60000 }, async t => {
  const { previous } = await fixture(t);
  const child = spawn(process.execPath, ["-e", "const s=require('net').createServer();s.listen(0,'127.0.0.1',()=>console.log(s.address().port))",
    "--", "-m", "locket_server", "serve", "--no-browser"], { cwd: previous.cwd });
  t.after(() => { if (child.exitCode === null && !child.signalCode) child.kill(); });
  const [buf] = await once(child.stdout, "data");
  const port = Number(buf.toString().trim());
  assert.ok(port > 0);
  await verifyManagedListener({ ...previous, command: process.execPath }, port);
  assert.equal(child.exitCode, null);
  await assert.rejects(stopManaged({ ...previous, cwd: tmpdir() }, child.pid, port));
  assert.equal(child.exitCode, null);
  await stopManaged({ ...previous, command: process.execPath }, child.pid, port);
});

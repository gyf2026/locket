"use strict";

const fs = require("node:fs/promises");
const path = require("node:path");
const { promisify } = require("node:util");
const exec = promisify(require("node:child_process").execFile);
const { setTimeout: sleep } = require("node:timers/promises");
const { findLocalBackend, downloadReleaseArchive, installLatest, startLocalBackend } = require("./backend.cjs");
const { backendAdminHeaders, checkBackendUpdate, isNewerVersion } = require("./updater.cjs");

const LOCAL = "http://127.0.0.1:8765";
const notManaged = "无法确认这是客户端管理的本机后端。请使用发布页的安装说明。";
const changed = "安装或版本已变化，请重新检查后端更新。";

function legacyUpgrade(info) {
  return /^1\.\d+\.\d+$/.test(info.current_version) && isNewerVersion("1.7.0", info.current_version)
    && info.available && /^1\.\d+\.\d+$/.test(info.latest_version) && !isNewerVersion("1.7.0", info.latest_version);
}

async function managedDirectory(storage) {
  const backend = await findLocalBackend(storage, { home: "", pathEnv: "" });
  if (backend?.kind !== "managed") throw new Error(notManaged);
  const root = backend.destination;
  const canonical = path.join(await fs.realpath(storage), "backend");
  for (const rel of ["", "server", "server/data", "server/.venv", ".locket-install", ".locket-recorder-ready"]) {
    const item = path.join(root, rel);
    const stat = await fs.lstat(item);
    if (stat.isSymbolicLink() || (rel.startsWith(".") ? !stat.isFile() : !stat.isDirectory())
        || await fs.realpath(item) !== path.join(canonical, rel)) throw new Error(notManaged);
  }
  const stat = await fs.stat(root, { bigint: true });
  return { ...backend, id: String(stat.dev) + ":" + stat.ino };
}

async function runningServer(send, config, backend, version) {
  const res = await send(LOCAL + "/api/status", {
    headers: backendAdminHeaders(config), redirect: "error", signal: AbortSignal.timeout(8000),
  });
  if (!res.ok) throw new Error(notManaged);
  const { serve, storage } = await res.json();
  if (!serve?.running || !Number.isSafeInteger(serve.pid) || serve.pid <= 1 || serve.version !== version
      || storage?.in_container || !storage?.data_dir || !path.isAbsolute(storage.data_dir)
      || await fs.realpath(storage.data_dir) !== await fs.realpath(path.join(backend.cwd, "data"))) {
    throw new Error(notManaged);
  }
  return serve.pid;
}

// Never stop a process based on a PID reported over HTTP alone.
async function checkListener(backend, port, stopPid = null) {
  const stop = stopPid !== null;
  let pid = stopPid;
  const opts = { windowsHide: true, timeout: 20000 };
  if (process.platform === "win32") {
    const script = `
      $ErrorActionPreference = 'Stop'
      $id = [int]$env:LOCKET_STOP_PID
      if (!$id) {
        $owners = @(Get-NetTCPConnection -State Listen -LocalPort ([int]$env:LOCKET_STOP_PORT) |
          Where-Object { $_.LocalAddress -in @('127.0.0.1','0.0.0.0','::') } |
          Select-Object -ExpandProperty OwningProcess -Unique)
        if ($owners.Count -ne 1) { throw 'No unique Locket listener' }
        $id = $owners[0]
      }
      $proc = Get-Process -Id $id
      $listener = Get-NetTCPConnection -State Listen -LocalPort ([int]$env:LOCKET_STOP_PORT) -OwningProcess $id
      $child = Get-CimInstance Win32_Process -Filter "ProcessId = $id"
      $parent = Get-CimInstance Win32_Process -Filter "ProcessId = $($child.ParentProcessId)"
      # Older recorder versions used python.exe from the same managed environment.
      $allowed = @($env:LOCKET_STOP_EXE)
      if ((Split-Path $env:LOCKET_STOP_EXE -Leaf) -eq 'pythonw.exe') {
        $allowed += Join-Path (Split-Path $env:LOCKET_STOP_EXE) 'python.exe'
      }
      if (!$listener -or $child.CommandLine -notlike '*-m locket_server serve --no-browser*' -or
          ($child.ExecutablePath -notin $allowed -and $parent.ExecutablePath -notin $allowed)) {
        throw 'Unexpected Locket server process'
      }
      ${stop ? `$proc.Kill()
      if (!$proc.WaitForExit(10000)) { throw 'Server did not stop' }` : ""}
    `;
    await exec("powershell.exe", ["-NoProfile", "-NonInteractive", "-Command", script], {
      ...opts, env: { ...process.env, LOCKET_STOP_PID: String(pid ?? 0), LOCKET_STOP_PORT: String(port), LOCKET_STOP_EXE: backend.command },
    });
  } else if (process.platform === "darwin") {
    if (!stop) {
      const { stdout } = await exec("/usr/sbin/lsof", ["-nP", "-iTCP:" + port, "-sTCP:LISTEN", "-t"], opts);
      const owners = [...new Set(stdout.trim().split("\n"))];
      if (owners.length !== 1 || !/^[1-9]\d+$/.test(owners[0])) throw new Error(notManaged);
      pid = Number(owners[0]);
    }
    const inspect = async args => (await exec("/usr/sbin/lsof", ["-nP", "-a", "-p", String(pid), ...args], opts)).stdout;
    const cwd = await inspect(["-d", "cwd", "-Fn"]);
    const listener = await inspect(["-iTCP:" + port, "-sTCP:LISTEN", "-Fp"]);
    const cmd = await exec("/bin/ps", ["-ww", "-p", String(pid), "-o", "command="], opts);
    if (!cwd.split("\n").includes("n" + await fs.realpath(backend.cwd)) || !listener.includes("p" + pid)
        || !cmd.stdout.includes("-m locket_server serve --no-browser")) throw new Error(notManaged);
    if (stop) process.kill(pid, "SIGTERM");
  } else throw new Error(notManaged);
}

async function verifyManagedListener(backend, port = 8765) {
  await checkListener(backend, port);
}

async function stopManaged(backend, pid, port = 8765) {
  if (!Number.isSafeInteger(pid) || pid <= 1) throw new Error(notManaged);
  await checkListener(backend, port, pid);
  for (let i = 0; i < 150; i++) {
    try { process.kill(pid, 0); } catch (e) { if (e.code === "ESRCH") return; throw e; }
    await sleep(200);
  }
  throw new Error("旧服务未退出，已停止重装。");
}

// Keep the old tree intact until the new process and its data directory are verified.
async function replaceManaged(storage, previous, install, start) {
  const root = previous.destination;
  const stage = await fs.mkdtemp(path.join(storage, "backend-upgrade-"));
  const old = path.join(stage, "previous");
  await fs.rename(root, old);
  try {
    await install(root);
    await fs.writeFile(path.join(root, ".locket-recorder-ready"), "", { flag: "wx", mode: 0o600 });
  } catch (error) {
    await fs.rename(root, path.join(stage, "incomplete")).catch(e => { if (e.code !== "ENOENT") throw e; });
    await fs.rename(old, root);
    throw error;
  }
  try {
    const next = await findLocalBackend(storage);
    if (next?.kind !== "managed" || next.destination !== root) throw new Error(notManaged);
    const state = await start(next);
    await fs.rm(old, { recursive: true, maxRetries: 4, retryDelay: 500 });
    await fs.rmdir(stage);
    return state;
  } catch (error) {
    throw new Error("新版启动或旧目录清理未完成，请检查日志目录。" + " " + stage + " — " + error.message);
  }
}

async function reinstall({ send, config, storage, resources, info, confirm, progress }) {
  if (config.mode !== "local" || config.server !== LOCAL || !config.console || !legacyUpgrade(info)
      || !info.can_auto_update || info.in_container || !["win32", "darwin"].includes(process.platform)) {
    throw new Error(notManaged);
  }
  const previous = await managedDirectory(storage);
  const pid = await runningServer(send, config, previous, info.current_version);
  if (!await confirm(previous.destination)) return { cancelled: true };
  const verifiedArchive = await downloadReleaseArchive(send, process.platform, progress);
  const ext = process.platform === "win32" ? "zip" : "tar.gz";
  if (verifiedArchive.archive !== `locket-v${info.latest_version}.${ext}`) throw new Error(changed);
  const latest = await checkBackendUpdate(send, config, { force: false });
  if (latest.current_version !== info.current_version || ["running", "restarting"].includes(latest.apply.state)
      || (await managedDirectory(storage)).id !== previous.id
      || await runningServer(send, config, previous, info.current_version) !== pid) throw new Error(changed);
  progress("正在停止旧服务并重新安装…");
  await stopManaged(previous, pid);
  if ((await managedDirectory(storage)).id !== previous.id) throw new Error(changed);
  const state = await replaceManaged(storage, previous,
    root => installLatest(send, storage, root, resources, progress, { verifiedArchive }),
    async next => {
      const result = await startLocalBackend(send, LOCAL, storage, next, progress);
      await runningServer(send, {}, next, info.latest_version);
      return result;
    });
  return { reinstalled: true, state };
}

module.exports = { verifyManagedListener, legacyUpgrade, managedDirectory, replaceManaged, runningServer, stopManaged, reinstall };

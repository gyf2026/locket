"use strict";

const { promisify } = require("node:util");
const exec = promisify(require("node:child_process").execFile);
const { managedDirectory, verifyManagedListener } = require("./reinstall.cjs");
const { localEnvironment } = require("./backend.cjs");
const { claimPairing } = require("./connection.cjs");

const LOCAL = "http://127.0.0.1:8765";

// Run with the managed installation's own interpreter and DB permissions.
// Only a short-lived single-use secret crosses the pipe. Never log stdout.
const issue = `
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "src"))
from locket_server.config import load_config
from locket_server.store import Store
cfg = load_config()
if (not cfg.require_access_token or cfg.server.port != 8765
        or cfg.db_path.resolve().parent != Path("data").resolve() or not cfg.db_path.is_file()):
    sys.exit(1)
store = Store(cfg.db_path, cfg.audio_dir)
try:
    print(store.create_desktop_pairing_link(platform=sys.argv[1], name="local",
        base="http://127.0.0.1:8765", via="local", console=not cfg.password_hash,
        created_by="locket-cli", ttl_minutes=1))
finally:
    store.close()
`;

async function pairManaged(send, storage, { directory = managedDirectory, verify = verifyManagedListener, run = exec } = {}) {
  const backend = await directory(storage);
  await verify(backend);
  const python = backend.command.replace(/pythonw\.exe$/i, "python.exe");
  const platform = process.platform === "win32" ? "windows" : "macos";
  const { stdout } = await run(python, ["-I", "-c", issue, platform], {
    cwd: backend.cwd, env: localEnvironment(), timeout: 15000, windowsHide: true,
  });
  const secret = stdout.trim();
  if (!/^[A-Za-z0-9_-]{32}$/.test(secret)) return null;
  const next = await claimPairing(send, LOCAL + "/api/recordings/pair/" + secret);
  if (next.mode !== "local" || next.via !== "local" || !next.recording_token) return null;
  // With a console password, the browser must still complete its own login.
  return { ...next, managedLocal: true };
}

module.exports = { pairManaged };

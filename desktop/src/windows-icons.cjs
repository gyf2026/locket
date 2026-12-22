"use strict";

const fs = require("node:fs/promises");
const path = require("node:path");

const appId = "com.locket.recorder";
const name = "Locket Desktop";

async function updateShortcuts(app, shell, execPath, icon) {
  const marker = icon + ".desktop.links";
  if (await fs.readFile(marker, "utf8").catch(() => "") === execPath) return;
  const previous = path.join(app.getPath("userData"), "locket-squirrel-v1.ico.links");
  const migrated = await fs.readFile(icon + ".links", "utf8").catch(() => "") === execPath || await fs.readFile(previous, "utf8").catch(() => "") === execPath;
  const folders = [app.getPath("desktop"), path.join(app.getPath("appData"), "Microsoft", "Windows", "Start Menu", "Programs")];
  for (const folder of folders) {
    const link = path.join(folder, name + ".lnk");
    const oldLink = path.join(folder, "Locket Recorder.lnk");
    if (migrated && !await fs.lstat(link).catch(() => null) && await fs.lstat(oldLink).catch(() => null)
        && shell.readShortcutLink(oldLink).target.toLowerCase() === execPath.toLowerCase()) {
      await fs.rename(oldLink, link);
    }
    const exists = await fs.lstat(link).then(() => true, error => {
      if (error.code === "ENOENT") return false;
      throw error;
    });
    // Do not recreate shortcuts removed by the user after the previous migration.
    if (!exists && migrated) continue;
    if (exists && shell.readShortcutLink(link).target.toLowerCase() !== execPath.toLowerCase()) continue;
    const ok = shell.writeShortcutLink(link, exists ? "update" : "create", {
      target: execPath, cwd: path.dirname(execPath), appUserModelId: appId, icon, iconIndex: 0,
    });
    if (!ok) throw new Error("Could not write recorder shortcut");
  }
  await fs.writeFile(marker, execPath);
}

async function prepareWindowsIcon({ app, shell, execPath, installed }) {
  // Explorer needs an external resource. Use a fresh path for older cached taskbar icons.
  const icon = path.join(app.getPath("userData"), "locket-taskbar-v2.ico");
  const bytes = await fs.readFile(path.join(__dirname, "locket.ico"));
  if (!(await fs.readFile(icon).catch(() => null))?.equals(bytes)) {
    await fs.writeFile(icon, bytes);
  }
  if (installed) {
    await updateShortcuts(app, shell, execPath, icon)
      .catch(error => console.warn("Could not update Windows shortcuts:", error.message));
  }
  return icon;
}

function setTaskbarIcon(window, icon, execPath) {
  window.setAppDetails({
    appId, appIconPath: icon, appIconIndex: 0,
    relaunchCommand: '"' + execPath + '"', relaunchDisplayName: name,
  });
  // Set both native icon handles before Explorer sees the first visible window.
  window.setIcon(icon);
}

module.exports = { appId, prepareWindowsIcon, setTaskbarIcon };

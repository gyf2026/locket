"use strict";

const fs = require("node:fs/promises");
const path = require("node:path");

const appId = "com.locket.recorder";
const name = "Locket Recorder";

async function configureWindowsIcons({ app, shell, window, execPath, installed }) {
  // Explorer cannot read icons inside app.asar. A new path also avoids the cached EXE icon.
  const icon = path.join(app.getPath("userData"), "locket-squirrel-v1.ico");
  const bytes = await fs.readFile(path.join(__dirname, "locket.ico"));
  if (!(await fs.readFile(icon).catch(() => null))?.equals(bytes)) {
    await fs.writeFile(icon, bytes);
  }
  window.setAppDetails({
    appId, appIconPath: icon, appIconIndex: 0,
    relaunchCommand: '"' + execPath + '"', relaunchDisplayName: name,
  });
  if (!installed) return;

  const marker = icon + ".links";
  if (await fs.readFile(marker, "utf8").catch(() => "") === execPath) return;
  const folders = [app.getPath("desktop"), path.join(app.getPath("appData"), "Microsoft", "Windows", "Start Menu", "Programs")];
  for (const folder of folders) {
    const link = path.join(folder, name + ".lnk");
    const exists = await fs.lstat(link).then(() => true, error => {
      if (error.code === "ENOENT") return false;
      throw error;
    });
    if (exists && shell.readShortcutLink(link).target.toLowerCase() !== execPath.toLowerCase()) continue;
    const ok = shell.writeShortcutLink(link, exists ? "update" : "create", {
      target: execPath, cwd: path.dirname(execPath), appUserModelId: appId, icon, iconIndex: 0,
    });
    if (!ok) throw new Error("Could not write recorder shortcut");
  }
  // Respect shortcuts removed by the user after migration.
  await fs.writeFile(marker, execPath);
}

module.exports = { configureWindowsIcons };

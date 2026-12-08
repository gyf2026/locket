import { execFileSync } from "node:child_process";
import { cp, mkdir, mkdtemp, readFile, rename, rm } from "node:fs/promises";
import path from "node:path";
import { tmpdir } from "node:os";
import { fileURLToPath } from "node:url";
import { packager } from "@electron/packager";

const directory = path.dirname(fileURLToPath(import.meta.url));
const root = path.dirname(directory);
const [platform = process.platform, arch = process.arch] = process.argv.slice(2);
if (!["darwin", "win32"].includes(platform) || !["arm64", "x64"].includes(arch)) {
  throw new Error("Usage: npm run package -- darwin|win32 arm64|x64");
}
const pkg = JSON.parse(await readFile(path.join(directory, "package.json"), "utf8"));
const staging = await mkdtemp(path.join(tmpdir(), "locket-recorder-build-"));
const out = path.join(directory, "dist");
const baseName = `recorder-locket-${platform === "darwin" ? "macos" : "windows"}-${arch}.zip`;
const archive = path.join(out, baseName);
const pendingArchive = path.join(out, `.${process.pid}-${baseName}`);

try {
  const src = path.join(staging, "app");
  await mkdir(src);
  await mkdir(out, { recursive: true });
  await cp(path.join(directory, "src"), path.join(src, "src"), { recursive: true });
  await cp(path.join(directory, "package.json"), path.join(src, "package.json"));
  const [result] = await packager({
    dir: src, platform, arch, out: path.join(staging, "packed"),
    name: "Locket Recorder", executableName: "Locket Recorder",
    appBundleId: "com.locket.recorder", appVersion: pkg.version,
    electronVersion: pkg.devDependencies.electron, asar: true,
    extraResource: ["LICENSE", "NOTICE", platform === "darwin" ? "install.sh" : "install.ps1"]
      .map(file => path.join(root, file)),
    usageDescription: { Microphone: "Locket records only while you have explicitly enabled recording." },
  });
  if (platform === "darwin") {
    const app = path.join(result, "Locket Recorder.app");
    execFileSync("codesign", ["--force", "--sign", "-", "--deep", app], { stdio: "inherit" });
    execFileSync("ditto", ["-c", "-k", "--norsrc", "--keepParent", app, pendingArchive], { stdio: "inherit" });
  } else {
    const python = process.platform === "win32" ? "python" : "python3";
    execFileSync(python, [path.join(directory, "package-windows.py"), result, pendingArchive], { stdio: "inherit" });
    if (process.platform === "win32" && arch === "x64") {
      const compiler = process.env.ISCC_PATH || path.join(process.env["ProgramFiles(x86)"], "Inno Setup 6", "ISCC.exe");
      execFileSync(compiler, ["/Qp", `/O${staging}`, `/DAppVersion=${pkg.version}`, `/DAppSource=${result}`,
        path.join(directory, "windows-installer.iss")], { stdio: "inherit" });
      const installerName = "recorder-locket-windows-x64-setup.exe";
      await rename(path.join(staging, installerName), path.join(out, installerName));
      console.log(path.join(out, installerName));
    }
  }
  await rename(pendingArchive, archive);
  console.log(archive);
} finally {
  await rm(pendingArchive, { force: true });
  await rm(staging, { recursive: true, force: true });
}

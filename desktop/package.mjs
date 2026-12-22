import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { cp, mkdir, mkdtemp, readFile, rename, rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { tmpdir } from "node:os";
import { fileURLToPath } from "node:url";
import { packager } from "@electron/packager";

const directory = path.dirname(fileURLToPath(import.meta.url));
const root = path.dirname(directory);
const [platform = process.platform, arch = process.arch] = process.argv.slice(2);
if (!["darwin", "win32", "linux"].includes(platform) || !["arm64", "x64"].includes(arch)) {
  throw new Error("Usage: npm run package -- darwin|win32|linux arm64|x64");
}
const pkg = JSON.parse(await readFile(path.join(directory, "package.json"), "utf8"));
const staging = await mkdtemp(path.join(tmpdir(), "locket-recorder-build-"));
const out = path.join(directory, "dist");
const platformLabel = platform === "darwin" ? "macos" : platform === "win32" ? "windows" : "linux";
const ext = platform === "linux" ? "tar.gz" : "zip";
const baseName = `recorder-locket-${platformLabel}-${arch}.${ext}`;
const archive = path.join(out, baseName);
const pendingArchive = path.join(out, `.${process.pid}-${baseName}`);
const installerBase = "recorder-locket-windows-x64-setup";
const pendingInstallerBase = `.${process.pid}-${installerBase}`;
const pendingInstaller = path.join(out, `${pendingInstallerBase}.exe`);
const asarName = "recorder-locket-app.asar";
const asarOut = path.join(out, asarName);
const pendingAsar = path.join(out, `.${process.pid}-${asarName}`);
const manifestName = "recorder-locket-manifest.json";
const manifestOut = path.join(out, manifestName);
const pendingManifest = path.join(out, `.${process.pid}-${manifestName}`);

try {
  const src = path.join(staging, "app");
  await mkdir(src);
  await mkdir(out, { recursive: true });
  await cp(path.join(directory, "src"), path.join(src, "src"), { recursive: true });
  await cp(path.join(directory, "package.json"), path.join(src, "package.json"));
  // The shared incremental asset is built on macOS, including Windows shell resources.
  await cp(path.join(directory, "icons", "locket.ico"), path.join(src, "src", "locket.ico"));
  const electronVersionFile = path.join(staging, "electron-version.txt");
  const electronVersion = String(pkg.devDependencies.electron).trim();
  const shellRevision = path.join(staging, "locket-shell-v3.txt");
  await writeFile(shellRevision, "3");
  await writeFile(electronVersionFile, `${electronVersion}\n`, "utf8");
  const [result] = await packager({
    dir: src, platform, arch, out: path.join(staging, "packed"),
    name: "Locket Recorder", executableName: platform === "linux" ? "locket-recorder" : "Locket Recorder",
    appBundleId: "com.locket.recorder", appVersion: pkg.version,
    electronVersion, asar: true,
    icon: path.join(directory, "icons", "locket"),
    extraResource: [
      ...["LICENSE", "NOTICE", platform === "win32" ? "install.ps1" : "install.sh"].map(file => path.join(root, file)),
      electronVersionFile,
      shellRevision,
    ],
    usageDescription: { Microphone: "Locket records only while you have explicitly enabled recording." },
  });
  const packedAsar = platform === "darwin"
    ? path.join(result, "Locket Recorder.app", "Contents", "Resources", "app.asar")
    : path.join(result, "resources", "app.asar");
  const asarBytes = await readFile(packedAsar);
  const asarSha256 = createHash("sha256").update(asarBytes).digest("hex");
  await writeFile(pendingAsar, asarBytes);
  await writeFile(
    pendingManifest,
    JSON.stringify({
      format: 3,
      version: pkg.version,
      // Older clients fall back to the full package when no matching runtime is advertised.
      // Windows shortcuts and the bundled backend installer require a full update.
      runtimeVersion: electronVersion,
      asarAsset: asarName,
      asarSha256,
      asarSize: asarBytes.length,
    }, null, 2) + "\n",
    "utf8",
  );
  await rename(pendingAsar, asarOut);
  await rename(pendingManifest, manifestOut);
  if (platform === "darwin") {
    const app = path.join(result, "Locket Recorder.app");
    execFileSync("plutil", ["-replace", "CFBundleDisplayName", "-string", "Locket Desktop", path.join(app, "Contents/Info.plist")]);
    execFileSync("codesign", ["--force", "--sign", "-", "--deep", app], { stdio: "inherit" });
    execFileSync("ditto", ["-c", "-k", "--norsrc", "--keepParent", app, pendingArchive], { stdio: "inherit" });
  } else if (platform === "win32") {
    const python = process.platform === "win32" ? "python" : "python3";
    execFileSync(python, [path.join(directory, "package-windows.py"), result, pendingArchive], { stdio: "inherit" });
    if (process.platform === "win32" && arch === "x64") {
      const compiler = process.env.ISCC_PATH || path.join(process.env["ProgramFiles(x86)"], "Inno Setup 6", "ISCC.exe");
      // Inno Setup 6.7.1 ships without Simplified Chinese. Use its upstream translation.
      const translation = await fetch("https://raw.githubusercontent.com/jrsoftware/issrc/is-6_7_1/Files/Languages/Unofficial/ChineseSimplified.isl",
        { signal: AbortSignal.timeout(30_000) });
      if (!translation.ok) throw new Error(`Could not download the Inno Setup translation (${translation.status})`);
      const messages = Buffer.from(await translation.arrayBuffer());
      if (createHash("sha256").update(messages).digest("hex") !== "7d544b9bb1d142cfa11f2e5d3cc8abe2e55f8e066c5124e3772675aa236e1278") {
        throw new Error("Inno Setup translation checksum did not match");
      }
      const chinese = path.join(staging, "ChineseSimplified.isl");
      await writeFile(chinese, messages);
      execFileSync(compiler, ["/Qp", `/O${out}`, `/F${pendingInstallerBase}`, `/DAppVersion=${pkg.version}`, `/DAppSource=${result}`,
        `/DChineseMessages=${chinese}`, path.join(directory, "windows-installer.iss")], { stdio: "inherit" });
      const installer = path.join(out, `${installerBase}.exe`);
      await rename(pendingInstaller, installer);
      console.log(installer);
    }
  } else {
    execFileSync("tar", ["-czf", pendingArchive, "-C", path.dirname(result), path.basename(result)], { stdio: "inherit" });
  }
  await rename(pendingArchive, archive);
  console.log(archive);
} finally {
  await rm(pendingArchive, { force: true });
  await rm(pendingInstaller, { force: true });
  await rm(pendingAsar, { force: true });
  await rm(pendingManifest, { force: true });
  await rm(staging, { recursive: true, force: true });
}

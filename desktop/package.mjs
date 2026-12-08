import { execFileSync } from "node:child_process";
import { cp, mkdir, mkdtemp, readFile, rm } from "node:fs/promises";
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
  await rm(archive, { force: true });
  if (platform === "darwin" && process.platform === "darwin") {
    const app = path.join(result, "Locket Recorder.app");
    execFileSync("codesign", ["--force", "--sign", "-", "--deep", app], { stdio: "inherit" });
    execFileSync("ditto", ["-c", "-k", "--keepParent", app, archive], { stdio: "inherit" });
  } else if (process.platform === "win32") {
    execFileSync("tar.exe", ["-a", "-c", "-f", archive, "-C", result, "."], { stdio: "inherit" });
  } else {
    execFileSync("zip", ["-qry", archive, "."], { cwd: result, stdio: "inherit" });
  }
  console.log(archive);
} finally {
  await rm(staging, { recursive: true, force: true });
}

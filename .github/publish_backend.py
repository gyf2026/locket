"""Verify public release metadata, then fast-forward the standalone updates branch."""
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path


def run(*args, data=None):
    return subprocess.check_output(args, text=True, input=data).strip()


def version(value):
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value):
        raise ValueError(value)
    return tuple(map(int, value.split(".")))


def verify(tag, combined):
    version(tag.removeprefix("v"))
    release = json.loads(run("gh", "release", "view", tag, "--json",
                             "tagName,isDraft,isPrerelease,assets,publishedAt,body"))
    if release["tagName"] != tag or release["isDraft"] or release["isPrerelease"] or not tag.startswith("v"):
        raise ValueError("Expected a stable published tag")
    assets = {a["name"]: a["digest"] for a in release["assets"] if a["size"] > 0}
    manifest = f"locket-{tag}-manifest.json"
    required = {manifest, f"locket-{tag}.zip", f"locket-{tag}.tar.gz"}
    recorder = "recorder-locket-manifest.json"
    if combined:
        required.update("recorder-locket-" + suffix for suffix in (
            "macos-arm64.zip", "macos-x64.zip", "windows-x64.zip", "windows-x64-setup.exe",
            "app.asar", "manifest.json"))
    with tempfile.TemporaryDirectory() as directory:
        run("gh", "release", "download", tag, "-D", directory, "-p", "SHA256SUMS.txt", "-p", "*-manifest.json")

        def read(name):
            content = (Path(directory) / name).read_bytes()
            if assets[name] != "sha256:" + hashlib.sha256(content).hexdigest():
                raise ValueError(name)
            return content

        sums = {}
        for line in read("SHA256SUMS.txt").decode().splitlines():
            digest, name = line.split()
            if name in sums or assets[name] != "sha256:" + digest:
                raise ValueError(name)
            sums[name] = digest
        if not required <= sums.keys():
            raise ValueError(required - sums.keys())
        backend = json.loads(read(manifest))
        if backend["version"] != tag[1:] or not backend["files"]:
            raise ValueError(manifest)
        if combined:
            client = json.loads(read(recorder))
            if client["version"] != tag[1:] or client["asarSha256"] != sums["recorder-locket-app.asar"]:
                raise ValueError(recorder)
    return dict(format=1, component="backend", version=tag[1:],
                published_at=release["publishedAt"], body=(release["body"] or "")[:4000])


def publish(record):
    ref = "refs/heads/updates"
    blob = run("git", "hash-object", "-w", "--stdin", data=json.dumps(record, ensure_ascii=False) + "\n")
    tree = run("git", "mktree", data=f"100644 blob {blob}\tbackend.json\n")
    for _ in range(3):
        parent = []
        if run("git", "ls-remote", "origin", ref):
            run("git", "fetch", "origin", ref)
            head = run("git", "rev-parse", "FETCH_HEAD")
            old = json.loads(run("git", "show", head + ":backend.json"))
            if version(old["version"]) >= version(record["version"]):
                print("Already current or newer:", old["version"])
                return
            parent = ["-p", head]
        commit = run("git", "-c", "user.name=github-actions[bot]", "-c",
                     "user.email=41898282+github-actions[bot]@users.noreply.github.com",
                     "commit-tree", tree, *parent, "-m", "Backend v" + record["version"])
        if subprocess.run(["git", "push", "origin", commit + ":" + ref]).returncode == 0:
            return
    raise RuntimeError("Release published but backend pointer push failed")


if __name__ == "__main__":
    publish(verify(sys.argv[1], sys.argv[2] == "false"))

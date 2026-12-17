"""Exercise the actual Actions shell steps on local commits without publishing."""
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Scope jobs use Bash on Ubuntu")
WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


def git(root, *args):
    return subprocess.check_output(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
         "-c", "commit.gpgSign=false", "-c", "tag.gpgSign=false", *args], cwd=root, text=True,
    ).strip()


def commit(root, *paths):
    for path in paths:
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("changed", encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-qm", "test")


def step(root, workflow, job, step_id, **env):
    jobs = yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))["jobs"]
    script = next(s["run"] for s in jobs[job]["steps"] if s.get("id") == step_id)
    output = root.parent / "outputs"
    output.write_text("")
    subprocess.run(["bash", "-eo", "pipefail", "-c", script], check=True, cwd=root,
                   env={**os.environ, **env, "GITHUB_OUTPUT": str(output), "RUNNER_TEMP": str(root.parent)})
    return dict(line.split("=", 1) for line in output.read_text().splitlines())


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    (root / "desktop").mkdir()
    (root / "desktop/package.json").write_text('{"version":"1.0.0"}')
    commit(root, "desktop/src/main.cjs")
    git(root, "tag", "v1.0.0")
    return root


@pytest.mark.parametrize("paths,expected", [
    (["server/src/locket_server/store.py", "web-ui/src/page.tsx"], {"backend", "full", "web"}),
    (["server/uv.lock"], {"backend", "full", "web"}),
    (["web-ui/src/page.tsx"], {"web"}),
    (["desktop/src/other.cjs"], {"desktop"}),
    (["desktop/test/check.cjs", "server/src/locket_server/store.py"], {"desktop", "backend", "full", "web"}),
    (["web-ui/public/locket-squirrel.png"], {"desktop", "web"}),
    (["install.ps1"], {"desktop", "backend"}),
    (["docs/guide.md"], set()),
])
def test_push_scope(repo, paths, expected):
    commit(repo, *paths)
    flags = step(repo, "test.yml", "changes", "scope", BASE="v1.0.0")
    assert {key for key, value in flags.items() if value == "true"} == expected


def test_unavailable_base_runs_everything(repo):
    for base in ("", "0" * 40):
        flags = step(repo, "test.yml", "changes", "scope", BASE=base)
        assert all(flags[k] == "true" for k in ("backend", "full", "web", "desktop"))


def test_release_uses_tagged_tree_and_honors_backend_override(repo):
    commit(repo, "server/app.py")
    git(repo, "tag", "v1.0.1")
    commit(repo, "desktop/src/changed.cjs")
    git(repo, "tag", "v1.0.2")
    git(repo, "tag", "-a", "v1.0.3", "-m", "Release-Target: backend")

    def mode(tag):
        return step(repo, "release.yml", "release-mode", "mode", RELEASE_TAG=tag)["backend_only"]

    assert mode("v1.0.0") == "false"
    assert mode("v1.0.1") == "true"
    with pytest.raises(subprocess.CalledProcessError):
        mode("v1.0.2")
    assert mode("v1.0.3") == "true"

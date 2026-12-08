#!/usr/bin/env python3
"""Read-only daily local activity collector for Locket scheduled digest catch-up.

Scans workspace roots for git repositories (commit titles, timestamps, current branch,
and credential-stripped remote URLs) without reading source code, diffs, or secret files.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse


def strip_remote_credentials(raw: str) -> str:
    """Remove username/token/password from HTTP(S) git remote URLs."""
    url = (raw or "").strip()
    if not url:
        return ""
    if "://" in url:
        parsed = urlparse(url)
        host = parsed.hostname or ""
        if parsed.port:
            host = f"{host}:{parsed.port}"
        return urlunparse((parsed.scheme, host, parsed.path, "", "", ""))
    return url


def _run_git(repo_dir: Path, args: list[str]) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_dir), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def discover_git_repos(roots: list[Path], max_depth: int = 3) -> list[Path]:
    """Find git repositories under the given root directories up to max_depth."""
    seen: set[Path] = set()
    found: list[Path] = []

    def _walk(cur: Path, depth: int) -> None:
        if not cur.is_dir():
            return
        try:
            resolved = cur.resolve()
        except OSError:
            return
        if resolved in seen:
            return
        if (resolved / ".git").exists():
            seen.add(resolved)
            found.append(resolved)
            return
        if depth >= max_depth:
            return
        try:
            children = sorted(resolved.iterdir())
        except OSError:
            return
        for child in children:
            if child.name.startswith(".") or child.name in {"node_modules", ".venv", "__pycache__", "target", "dist"}:
                continue
            if child.is_dir():
                _walk(child, depth + 1)

    for root in roots:
        _walk(root, 0)
    return found


def collect_repo_activity(repo_dir: Path, since_iso: str) -> dict[str, Any] | None:
    """Collect commit titles/timestamps and stripped remote metadata for one repo."""
    raw_log = _run_git(
        repo_dir,
        ["log", "--no-patch", f"--since={since_iso}", "--format=%aI%x1f%s", "-n", "30"],
    )
    if raw_log is None:
        return None
    commits: list[dict[str, str]] = []
    for line in raw_log.splitlines():
        if "\x1f" not in line:
            continue
        at, subject = line.split("\x1f", 1)
        clean_subject = subject.strip()
        if clean_subject:
            commits.append({"occurred_at": at.strip(), "title": clean_subject[:200]})
    if not commits:
        return None
    branch = _run_git(repo_dir, ["rev-parse", "--abbrev-ref", "HEAD"]) or ""
    remote_raw = _run_git(repo_dir, ["remote", "get-url", "origin"]) or ""
    return {
        "project": repo_dir.name,
        "path": str(repo_dir),
        "repo": strip_remote_credentials(remote_raw),
        "branch": branch,
        "commit_count": len(commits),
        "commits": commits,
        "latest_occurred_at": commits[0]["occurred_at"],
    }


def collect_activity(roots: list[Path], since_iso: str, max_depth: int = 3) -> dict[str, Any]:
    """Scan all roots and return structured read-only activity summary JSON."""
    repos = discover_git_repos(roots, max_depth=max_depth)
    projects: list[dict[str, Any]] = []
    for repo in repos:
        item = collect_repo_activity(repo, since_iso)
        if item is not None:
            projects.append(item)
    projects.sort(key=lambda x: x["latest_occurred_at"], reverse=True)
    return {
        "since": since_iso,
        "scanned_repos": len(repos),
        "active_projects": projects,
    }


def main(argv: list[str] | None = None) -> int:
    default_since = (datetime.now(timezone.utc) - timedelta(hours=24)).astimezone().isoformat(timespec="seconds")
    parser = argparse.ArgumentParser(description="Read-only git activity collector for Locket digest sync")
    parser.add_argument("--roots", nargs="+", default=["."], help="Workspace directories to scan")
    parser.add_argument("--since", default=default_since, help="ISO 8601 cutoff timestamp (default: 24h ago)")
    parser.add_argument("--max-depth", type=int, default=3, help="Directory traversal depth (default: 3)")
    args = parser.parse_args(argv)
    roots = [Path(p).expanduser() for p in args.roots]
    result = collect_activity(roots, args.since, max_depth=max(0, args.max_depth))
    json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

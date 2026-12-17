"""Repair private staging ACLs left by older elevated Windows updaters."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path


def candidates(root: Path):
    root = root.resolve()
    if not (root / ".locket-install").is_file() or (root / ".git").exists():
        return
    seen = set()
    for manifest in sorted((root / ".locket-rollback").glob("*/manifest.json"), reverse=True)[:2]:
        if manifest.resolve() != manifest:
            continue
        for entry in json.loads(manifest.read_text(encoding="utf-8"))["files"]:
            rel = entry["path"]
            if not (rel.startswith(("server/src/locket_server/", "skills/"))
                    or rel in ("server/pyproject.toml", "server/uv.lock", "server/locket.example.toml")):
                continue
            if "\\" in rel or ":" in rel or ".." in rel.split("/") or rel in seen:
                continue
            seen.add(rel)
            path = root / rel
            if not path.is_file() or path.resolve() != path or path.stat().st_nlink != 1:
                continue
            if hashlib.sha256(path.read_bytes()).hexdigest() == entry.get("installed_sha256"):
                yield str(path)


# Match the three explicit full-control entries from Python's private temp
# directory. Never reset custom ACLs or grant rights to additional accounts.
_REPAIR = r"""
$ErrorActionPreference = 'Stop'
$user = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
foreach ($path in (ConvertFrom-Json ([Console]::ReadLine()))) {
    $acl = Get-Acl -LiteralPath $path
    if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne 'S-1-5-32-544') { continue }
    $rules = $acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])
    if ($rules.Count -ne 3) { continue }
    $ids = foreach ($r in $rules) {
        if (!$r.IsInherited -and $r.AccessControlType -eq 'Allow' -and $r.FileSystemRights -eq 'FullControl') {
            $r.IdentityReference.Value
        }
    }
    if (($ids | Sort-Object) -join ',' -ne 'S-1-3-4,S-1-5-18,S-1-5-32-544') { continue }
    $parent = Get-Acl -LiteralPath ([IO.Path]::GetDirectoryName($path))
    $inherited = $parent.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])
    if (!($inherited | Where-Object { $_.IdentityReference.Value -eq $user -and
        $_.AccessControlType -eq 'Allow' -and ($_.InheritanceFlags -band 1) })) { continue }
    & "$env:SystemRoot\System32\icacls.exe" $path /inheritance:e | Out-Null
    if ($LASTEXITCODE) { throw 'Could not restore file inheritance' }
}
"""


def repair(root: Path):
    import ctypes

    if not ctypes.windll.shell32.IsUserAnAdmin():
        return
    paths = list(candidates(root))
    if paths:
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command", _REPAIR],
                       input=json.dumps(paths).encode("ascii") + b"\n", check=True, timeout=30,
                       creationflags=subprocess.CREATE_NO_WINDOW)


if __name__ == "__main__":
    repair(Path(sys.argv[1]))

# Locket Recorder installer for Windows. Run again to upgrade; saved connection and queued audio are kept.
#
#   powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/gyf2026/locket/main/install-recorder.ps1 | iex"
#
# Environment variables:
#   LOCKET_MIRROR    optional GitHub download mirror prefix (e.g. https://gh-proxy.com)
#   LOCKET_VERSION   release tag to install (default latest)
#   LOCKET_NO_START  set to 1 to skip launching Locket Recorder at the end
#
# This file is ASCII only so that it works both through "irm | iex" and when saved and run directly.

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$Repo = "gyf2026/locket"
$DefaultMirror = "https://ghfast.top"
$Asset = "recorder-locket-windows-x64-setup.exe"
$BaseUrl = if ($env:LOCKET_VERSION) {
    "https://github.com/$Repo/releases/download/$($env:LOCKET_VERSION)"
} else {
    "https://github.com/$Repo/releases/latest/download"
}

$Mirror = if ($env:LOCKET_MIRROR) { $env:LOCKET_MIRROR.Trim().TrimEnd("/") } else { "" }
$DisableFallback = $Mirror -match "^(none|off|false|0)$"

$TempDir = Join-Path ([System.IO.Path]::GetTempPath()) ("locket-recorder-" + [System.Guid]::NewGuid().ToString("N"))
New-Item -Path $TempDir -ItemType Directory -Force | Out-Null

try {
    $SetupPath = Join-Path $TempDir $Asset
    $SumsPath = Join-Path $TempDir "SHA256SUMS.txt"

    Write-Host "Downloading $Asset and SHA256SUMS.txt..."
    if ($Mirror -and -not $DisableFallback) {
        try {
            Invoke-WebRequest -UseBasicParsing -Uri "$Mirror/$BaseUrl/$Asset" -OutFile $SetupPath
            Invoke-WebRequest -UseBasicParsing -Uri "$Mirror/$BaseUrl/SHA256SUMS.txt" -OutFile $SumsPath
        } catch {
            Write-Host "Mirror download failed, trying GitHub directly..."
            Invoke-WebRequest -UseBasicParsing -Uri "$BaseUrl/$Asset" -OutFile $SetupPath
            Invoke-WebRequest -UseBasicParsing -Uri "$BaseUrl/SHA256SUMS.txt" -OutFile $SumsPath
        }
    } elseif ($DisableFallback) {
        Invoke-WebRequest -UseBasicParsing -Uri "$BaseUrl/$Asset" -OutFile $SetupPath
        Invoke-WebRequest -UseBasicParsing -Uri "$BaseUrl/SHA256SUMS.txt" -OutFile $SumsPath
    } else {
        try {
            Invoke-WebRequest -UseBasicParsing -Uri "$BaseUrl/$Asset" -TimeoutSec 20 -OutFile $SetupPath
            Invoke-WebRequest -UseBasicParsing -Uri "$BaseUrl/SHA256SUMS.txt" -TimeoutSec 20 -OutFile $SumsPath
        } catch {
            Write-Host "Direct GitHub download failed, trying mirror..."
            Invoke-WebRequest -UseBasicParsing -Uri "$DefaultMirror/$BaseUrl/$Asset" -OutFile $SetupPath
            Invoke-WebRequest -UseBasicParsing -Uri "$DefaultMirror/$BaseUrl/SHA256SUMS.txt" -OutFile $SumsPath
        }
    }

    $Expected = $null
    foreach ($line in Get-Content -LiteralPath $SumsPath) {
        $parts = $line.Trim() -split "\s+"
        if ($parts.Count -ge 2) {
            $name = $parts[-1].TrimStart("*")
            if ($name -eq $Asset -or [System.IO.Path]::GetFileName($name) -eq $Asset) {
                $Expected = $parts[0].Trim().ToLowerInvariant()
                break
            }
        }
    }
    if (-not $Expected) {
        throw "Could not find $Asset in SHA256SUMS.txt."
    }

    $Actual = (Get-FileHash -LiteralPath $SetupPath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($Actual -ne $Expected) {
        throw "SHA-256 verification failed for $Asset."
    }

    Unblock-File -LiteralPath $SetupPath -ErrorAction SilentlyContinue

    Write-Host "Installing Locket Recorder..."
    $Proc = Start-Process -FilePath $SetupPath -ArgumentList "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP-" -Wait -PassThru
    if ($Proc.ExitCode -ne 0) {
        throw "Installer exited with code $($Proc.ExitCode)."
    }

    $Binary = Join-Path $env:LOCALAPPDATA "Programs\Locket Recorder\Locket Recorder.exe"
    Write-Host "Locket Recorder is installed (Desktop & Start menu shortcuts created)."

    if ($env:LOCKET_NO_START -ne "1" -and (Test-Path -LiteralPath $Binary -PathType Leaf)) {
        Start-Process -FilePath $Binary | Out-Null
    }
} finally {
    Remove-Item -LiteralPath $TempDir -Recurse -Force -ErrorAction SilentlyContinue
}

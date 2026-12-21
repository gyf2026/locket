# Locket installer for Windows. Run again to upgrade; data, config and keys are kept.
#
#   powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/gyf2026/locket-memory/main/install.ps1 | iex"
#
# Environment variables:
#   LOCKET_HOME      install folder (default %USERPROFILE%\Locket)
#   LOCKET_FRESH     set to 1 to archive a previous install and start with new data
#   LOCKET_REF       branch or tag to install (default main)
#   LOCKET_MIRROR    optional GitHub download mirror prefix (e.g. https://ghfast.top)
#   LOCKET_ARCHIVE   use this local .zip instead of downloading (for testing)
#   LOCKET_NO_START  set to 1 to skip starting Locket at the end
#
# This file is ASCII only so that it works both through "irm | iex" and when saved and run directly.

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"  # Invoke-WebRequest is much faster without the progress bar

$Repo = "gyf2026/locket-memory"
$DefaultMirror = "https://ghfast.top"
$Ref = if ($env:LOCKET_REF) { $env:LOCKET_REF } else { "main" }
$Target = if ($env:LOCKET_HOME) { $env:LOCKET_HOME } else { Join-Path $HOME "Locket" }
$Mark = ".locket-install"
$Port = if ($env:LOCKET_SERVER_PORT) { [int]$env:LOCKET_SERVER_PORT } else { 8765 }
$Keep = @("data", "locket.toml", ".env", ".venv")

function Fail($message) {
    # throw instead of exit: with "irm | iex" in the user's own window, exit would close that window
    throw "Error: $message"
}

function Invoke-Checked {
    param([string]$File, [string[]]$Arguments)
    & $File @Arguments
    if ($LASTEXITCODE -ne 0) { Fail "$File $($Arguments -join ' ') failed (exit code $LASTEXITCODE)" }
}

function Wait-LocketPort([int]$Port) {
    # A client-launched server is not tracked by the Windows scheduled task.
    # Match the service's IPv4 loopback bind check without starting a listener.
    $endpoint = [Net.IPEndPoint]::new([Net.IPAddress]::Loopback, $Port)
    for ($i = 0; $i -le 20; $i++) {
        $socket = [Net.Sockets.Socket]::new([Net.Sockets.AddressFamily]::InterNetwork, [Net.Sockets.SocketType]::Stream, [Net.Sockets.ProtocolType]::Tcp)
        try {
            $socket.Bind($endpoint)
            return
        } catch [Net.Sockets.SocketException] {
            if ($_.Exception.SocketErrorCode -ne "AddressAlreadyInUse") { throw }
        } finally { $socket.Dispose() }
        if ($i -lt 20) { Start-Sleep -Milliseconds 250 }
    }
    $owner = ""
    if (Get-Command Get-NetTCPConnection -ErrorAction SilentlyContinue) {
        $ids = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue |
            Select-Object -ExpandProperty OwningProcess -Unique
        if ($ids) { $owner = " (PID $($ids -join ', '))" }
    }
    Fail "Port $Port is still in use$owner. Check the listener before retrying. Stop a foreground Locket with Ctrl+C in its own terminal. For a recorder-managed backend, use the recorder's backend update. No installation files were replaced."
}

# ---- Check the install folder ----

if (Test-Path $Target -PathType Leaf) { Fail "$Target exists and is not a folder" }
if ((Test-Path $Target) -and (Get-ChildItem $Target -Force | Select-Object -First 1) -and -not (Test-Path (Join-Path $Target $Mark))) {
    if (Test-Path (Join-Path $Target ".git")) { Fail "$Target is a git clone; upgrade it with git pull" }
    Fail "$Target is not empty and was not created by this installer. Choose another folder with LOCKET_HOME."
}

# ---- uv ----

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    $localBin = Join-Path $HOME ".local\bin"
    if (-not (Test-Path (Join-Path $localBin "uv.exe"))) {
        Write-Host "Installing uv (it manages Python and the dependencies)..."
        powershell -ExecutionPolicy ByPass -NoProfile -c "irm https://astral.sh/uv/install.ps1 | iex"
    }
    $env:Path = "$localBin;$env:Path"
}
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) { Fail "uv was not installed, see the output above" }

# ---- Stop the background service during an upgrade ----

$server = Join-Path $Target "server"
$venvPython = Join-Path $server ".venv\Scripts\python.exe"
$wasRunning = $false
$fresh = $env:LOCKET_FRESH -eq "1"
if ($fresh) {
    Write-Host "Reconfiguration required. The previous installation will be kept separately. Close foreground servers and stdio clients first."
    if ($env:LOCKET_CONFIG -or $env:LOCKET_DATA_DIR -or $env:LOCKET_ENV_FILE -or $env:UV_PROJECT_ENVIRONMENT) {
        Fail "Unset custom configuration, data and virtual environment paths first"
    }
    if ((Test-Path $Target) -and (((Get-Item -LiteralPath $Target).Attributes -band [IO.FileAttributes]::ReparsePoint) -or (Test-Path (Join-Path $Target ".git")))) {
        Fail "Use a regular installer-managed directory"
    }
}

# ---- Download and unpack ----

$tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("locket-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $tmp | Out-Null
try {
    $zip = Join-Path $tmp "locket.zip"
    if ($env:LOCKET_ARCHIVE) {
        Copy-Item $env:LOCKET_ARCHIVE $zip
    } else {
        Write-Host "Downloading Locket ($Ref)..."
        $archiveUrl = "https://github.com/$Repo/archive/$Ref.zip"
        $mirrorRaw = if ($env:LOCKET_MIRROR) { $env:LOCKET_MIRROR.Trim().TrimEnd("/") } else { "" }
        $disableFallback = $mirrorRaw -match "^(none|off|false|0)$"
        if ($mirrorRaw -and -not $disableFallback) {
            if ($mirrorRaw -notmatch "^https://") { Fail "LOCKET_MIRROR must start with https://" }
            try {
                Invoke-WebRequest -UseBasicParsing "$mirrorRaw/$archiveUrl" -OutFile $zip
            } catch {
                Write-Host "Mirror download failed, trying GitHub directly..."
                Invoke-WebRequest -UseBasicParsing $archiveUrl -OutFile $zip
            }
        } elseif ($disableFallback) {
            Invoke-WebRequest -UseBasicParsing $archiveUrl -OutFile $zip
        } else {
            try {
                Invoke-WebRequest -UseBasicParsing $archiveUrl -TimeoutSec 20 -OutFile $zip
            } catch {
                Write-Host "Direct GitHub download failed, trying mirror..."
                Invoke-WebRequest -UseBasicParsing "$DefaultMirror/$archiveUrl" -OutFile $zip
            }
        }
    }
    # Windows PowerShell 5.1 may load a framework without the overwrite overload.
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::ExtractToDirectory($zip, (Join-Path $tmp "src"))
    $src = Get-ChildItem (Join-Path $tmp "src") -Directory | Select-Object -First 1
    if (-not $src -or -not (Test-Path (Join-Path $src.FullName "server\pyproject.toml"))) { Fail "the archive does not contain Locket" }

    if (Test-Path $venvPython) {
        Push-Location $server
        try {
            $status = (Invoke-Checked $venvPython @("-m", "locket_server", "service", "status") | Out-String) | ConvertFrom-Json
            if (-not $fresh -and $env:LOCKET_NO_START -ne "1") {
                $Port = [int](Invoke-Checked $venvPython @("-c", "from locket_server.config import load_config; print(load_config().server.port)"))
            }
            $wasRunning = $status.running
            if ($wasRunning) {
                Invoke-Checked $venvPython @("-m", "locket_server", "service", "stop")
                $status = (Invoke-Checked $venvPython @("-m", "locket_server", "service", "status") | Out-String) | ConvertFrom-Json
                if ($status.running -ne $false) { Fail "Previous service still running" }
            }
            if ($env:LOCKET_NO_START -ne "1") { Wait-LocketPort $Port }
            if ($fresh -and $status.installed) {
                Invoke-Checked $venvPython @("-m", "locket_server", "service", "uninstall")
                $after = (Invoke-Checked $venvPython @("-m", "locket_server", "service", "status") | Out-String) | ConvertFrom-Json
                if ($after.installed -ne $false) { Fail "Stop the previous service first" }
            }
        } finally { Pop-Location }
    } elseif ($env:LOCKET_NO_START -ne "1") {
        Wait-LocketPort $Port
    }
    if ($fresh -and (Test-Path -LiteralPath (Join-Path $Target $Mark) -PathType Leaf)) {
        $previous = (Get-Item -LiteralPath $Target).FullName + ".previous." + [guid]::NewGuid()
        [IO.Directory]::Move((Get-Item -LiteralPath $Target).FullName, $previous)
        Write-Host "Previous installation saved in $previous"
    }

    # ---- Replace the code; keep data, config, keys and the virtual environment ----

    New-Item -ItemType Directory -Force -Path $Target | Out-Null
    if ($fresh) {
        if (Get-ChildItem -LiteralPath $Target -Force | Select-Object -First 1) { Fail "Fresh install requires an empty directory" }
    } else {
        Get-ChildItem $Target -Force | Where-Object { $_.Name -notin @("server", $Mark) } | Remove-Item -Recurse -Force
        if (Test-Path $server) {
            Get-ChildItem $server -Force | Where-Object { $_.Name -notin $Keep } | Remove-Item -Recurse -Force
        }
    }
    foreach ($item in Get-ChildItem $src.FullName -Force) {
        if ($item.Name -eq "server") {
            # Copy the contents: copying a folder onto an existing folder of the same name would nest it
            New-Item -ItemType Directory -Force -Path $server | Out-Null
            Get-ChildItem $item.FullName -Force | Copy-Item -Destination $server -Recurse -Force
        } else {
            Copy-Item $item.FullName -Destination $Target -Recurse -Force
        }
    }
    New-Item -ItemType File -Force -Path (Join-Path $Target $Mark) | Out-Null
} finally {
    Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
}

# ---- Dependencies ----

Set-Location $server
Write-Host "Installing dependencies (a few minutes the first time)..."
Invoke-Checked "uv" @("sync", "--locked", "--no-dev", "--inexact")
if (-not $env:LOCKET_CONFIG -and -not $env:LOCKET_DATA_DIR -and -not (Test-Path "locket.toml") -and -not (Test-Path "data/locket.toml")) {
    # Explicit empty selection avoids legacy automatic scene detection.
    Invoke-Checked ".venv\Scripts\locket.exe" @("features", "--scenes") | Out-Null
}
if (Test-Path -LiteralPath "src\locket_server\windows_install.py") {
    Invoke-Checked $venvPython @("-m", "locket_server.windows_install")
}
if (Test-Path -LiteralPath "src\locket_server\desktop_launch.py") {
    try {
        Invoke-Checked $venvPython @("-m", "locket_server.desktop_launch", "--install")
        $desktopPath = [Environment]::GetFolderPath("DesktopDirectory")
        $link = Join-Path $desktopPath "Locket.lnk"
        $launcher = Join-Path $server ".venv\Scripts\pythonw.exe"
        $shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($link)
        if (!(Test-Path -LiteralPath $link) -or ($shortcut.TargetPath -eq $launcher -and $shortcut.Arguments -eq "-m locket_server.desktop_launch")) {
            $shortcut.TargetPath = $launcher
            $shortcut.Arguments = "-m locket_server.desktop_launch"
            $shortcut.WorkingDirectory = $server
            $shortcut.Description = "Locket"
            $shortcut.IconLocation = (Join-Path $server ".venv\locket.ico") + ",0"
            $shortcut.Save()
        }
    } catch { Write-Warning "Could not create Locket desktop shortcut: $_" }
}
Write-Host "Choose features, models and login startup in the web console."
Write-Host "Locket is installed in $Target"

# ---- Global CLI shim (%USERPROFILE%\.local\bin\locket.cmd) ----

$shimDir = Join-Path $HOME ".local\bin"
New-Item -ItemType Directory -Force -Path $shimDir | Out-Null
$shimPath = Join-Path $shimDir "locket.cmd"
$shimServer = $server -replace "%", "%%"
$shimContent = "@echo off`r`nchcp 65001 >nul`r`npushd `"$shimServer`"`r`nif exist `"$shimServer\.venv\Scripts\locket.exe`" (`r`n  `"$shimServer\.venv\Scripts\locket.exe`" %*`r`n) else (`r`n  uv run --no-sync locket %*`r`n)`r`nset `"EXITCODE=%ERRORLEVEL%`"`r`npopd`r`nexit /b %EXITCODE%`r`n"
[System.IO.File]::WriteAllText($shimPath, $shimContent, (New-Object System.Text.UTF8Encoding($false)))
if ($env:LOCKET_NO_START -ne "1" -and ($env:Path -split ";" -notcontains $shimDir)) {
    Write-Host "Note: add $shimDir to your PATH to run locket from anywhere."
}

# ---- Start ----

function Open-Console {
    Start-Sleep -Seconds 3
    Start-Process "http://localhost:$Port/"
    Write-Host "Admin console: http://localhost:$Port/"
}

if ($env:LOCKET_NO_START -eq "1") {
    # nothing else to do
} elseif ($wasRunning) {
    if ($fresh) { Invoke-Checked "uv" @("run", "--no-sync", "locket", "service", "install") }
    Invoke-Checked "uv" @("run", "--no-sync", "locket", "service", "start")
    Open-Console
} else {
    Write-Host "Starting Locket in the background..."
    Invoke-Checked $venvPython @("-c", "from locket_server.desktop_launch import launch; launch()")
    Write-Host "Locket is running in the background. You may close this terminal."
}

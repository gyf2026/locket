# Locket Recorder installer for Windows. Run again to upgrade; saved connection and queued audio are kept.
#
#   powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/gyf2026/locket-memory/main/install-recorder.ps1 | iex"
#
# Environment variables:
#   LOCKET_MIRROR    optional GitHub download mirror prefix (e.g. https://gh-proxy.org)
#   LOCKET_VERSION   release tag to install (default latest)
#   LOCKET_NO_START  set to 1 to skip launching Locket Recorder at the end
#   LOCKET_FULL_INSTALL  set to 1 to skip the incremental update and run the full installer
#
# This file is ASCII only so that it works both through "irm | iex" and when saved and run directly.

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$Repo = "gyf2026/locket-memory"
$Asset = "recorder-locket-windows-x64-setup.exe"
$AsarAsset = "recorder-locket-app.asar"
$ManifestAsset = "recorder-locket-manifest.json"

$BaseUrl = if ($env:LOCKET_VERSION) {
    "https://github.com/$Repo/releases/download/$($env:LOCKET_VERSION)"
} else {
    "https://github.com/$Repo/releases/latest/download"
}

$Mirror = if ($env:LOCKET_MIRROR) { $env:LOCKET_MIRROR.Trim().TrimEnd("/") } else { "" }
if ($Mirror -match "^(none|off|false|0)$") { $Mirror = "" }
if ($Mirror -and $Mirror -notmatch "^https://[^/]+") { throw "The download mirror must use HTTPS." }

function Invoke-FastDownload {
    param(
        [string]$Url,
        [string]$DestPath,
        [bool]$ShowProgress = $true,
        [int]$TimeoutSec = 30
    )

    try {
        Add-Type -AssemblyName System.Net.Http -ErrorAction SilentlyContinue
        $handler = New-Object System.Net.Http.HttpClientHandler
        $handler.AllowAutoRedirect = $true
        $client = New-Object System.Net.Http.HttpClient($handler)
        $client.Timeout = [TimeSpan]::FromSeconds(120)
        $client.DefaultRequestHeaders.UserAgent.ParseAdd("locket-recorder-installer/1.0")
        try {
            $headReq = New-Object System.Net.Http.HttpRequestMessage([System.Net.Http.HttpMethod]::Head, $Url)
            $ctsHead = New-Object System.Threading.CancellationTokenSource([TimeSpan]::FromSeconds($TimeoutSec))
            $headResp = $client.SendAsync($headReq, [System.Net.Http.HttpCompletionOption]::ResponseHeadersRead, $ctsHead.Token).GetAwaiter().GetResult()
            $total = 0L
            $acceptRanges = $false
            $targetUrl = $Url
            if ($headResp.IsSuccessStatusCode) {
                if ($headResp.Content.Headers.ContentLength) {
                    $total = [int64]$headResp.Content.Headers.ContentLength
                }
                if ($headResp.Headers.AcceptRanges -and ($headResp.Headers.AcceptRanges -contains "bytes")) {
                    $acceptRanges = $true
                }
                if ($headResp.RequestMessage -and $headResp.RequestMessage.RequestUri) {
                    $targetUrl = $headResp.RequestMessage.RequestUri.AbsoluteUri
                }
            }
            $headResp.Dispose()

            $chunkSize = 2MB
            $workers = 6
            if ($acceptRanges -and $total -gt $chunkSize) {
                $fs = [System.IO.File]::Open($DestPath, [System.IO.FileMode]::Create, [System.IO.FileAccess]::Write, [System.IO.FileShare]::Write)
                try {
                    $fs.SetLength($total)
                } finally {
                    $fs.Dispose()
                }

                $slices = New-Object System.Collections.Generic.List[object]
                for ($pos = 0L; $pos -lt $total; $pos += $chunkSize) {
                    $end = [Math]::Min($total - 1L, $pos + $chunkSize - 1L)
                    $slices.Add(@{ Start = $pos; End = $end })
                }

                $idx = 0
                $doneBytes = 0L
                $started = [DateTime]::UtcNow
                $active = New-Object System.Collections.Generic.List[object]

                while ($idx -lt $slices.Count -or $active.Count -gt 0) {
                    while ($active.Count -lt $workers -and $idx -lt $slices.Count) {
                        $sl = $slices[$idx]
                        $idx++
                        $req = New-Object System.Net.Http.HttpRequestMessage([System.Net.Http.HttpMethod]::Get, $targetUrl)
                        $req.Headers.Range = New-Object System.Net.Http.Headers.RangeHeaderValue([int64]$sl.Start, [int64]$sl.End)
                        $sendTask = $client.SendAsync($req, [System.Net.Http.HttpCompletionOption]::ResponseContentRead)
                        $active.Add(@{ Slice = $sl; Req = $req; Task = $sendTask; Attempt = 0 })
                    }

                    Start-Sleep -Milliseconds 50
                    for ($j = $active.Count - 1; $j -ge 0; $j--) {
                        $item = $active[$j]
                        if (-not $item.Task.IsCompleted) { continue }
                        $active.RemoveAt($j)
                        try {
                            if ($item.Task.IsFaulted) { throw $item.Task.Exception }
                            $resp = $item.Task.Result
                            if (-not ($resp.StatusCode -eq [System.Net.HttpStatusCode]::PartialContent -or $resp.IsSuccessStatusCode)) {
                                throw "HTTP $([int]$resp.StatusCode)"
                            }
                            $bytes = $resp.Content.ReadAsByteArrayAsync().GetAwaiter().GetResult()
                            $resp.Dispose()
                            $item.Req.Dispose()
                            $expectedLen = [int]($item.Slice.End - $item.Slice.Start + 1)
                            if ($bytes.Length -ne $expectedLen) {
                                throw "Incomplete range chunk ($($bytes.Length)/$expectedLen)"
                            }
                            $wfs = [System.IO.File]::Open($DestPath, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Write, [System.IO.FileShare]::ReadWrite)
                            try {
                                $wfs.Position = [int64]$item.Slice.Start
                                $wfs.Write($bytes, 0, $bytes.Length)
                            } finally {
                                $wfs.Dispose()
                            }
                            $doneBytes += $bytes.Length
                            if ($ShowProgress) {
                                $elapsed = [Math]::Max(0.2, ([DateTime]::UtcNow - $started).TotalSeconds)
                                $kbps = $doneBytes / 1024.0 / $elapsed
                                $speedStr = if ($kbps -ge 1024) { "{0:N1} MB/s" -f ($kbps / 1024.0) } else { "{0:N0} KB/s" -f $kbps }
                                $pct = [Math]::Min(100, [int]($doneBytes * 100 / $total))
                                Write-Host ("`r  [{0,3}%] {1:N1}/{2:N1} MB ({3})   " -f $pct, ($doneBytes / 1MB), ($total / 1MB), $speedStr) -NoNewline
                            }
                        } catch {
                            $item.Req.Dispose()
                            if ($item.Attempt -ge 2) { throw }
                            $retryReq = New-Object System.Net.Http.HttpRequestMessage([System.Net.Http.HttpMethod]::Get, $Url)
                            $retryReq.Headers.Range = New-Object System.Net.Http.Headers.RangeHeaderValue([int64]$item.Slice.Start, [int64]$item.Slice.End)
                            $retryTask = $client.SendAsync($retryReq, [System.Net.Http.HttpCompletionOption]::ResponseContentRead)
                            $active.Add(@{ Slice = $item.Slice; Req = $retryReq; Task = $retryTask; Attempt = ($item.Attempt + 1) })
                        }
                    }
                }
                if ($ShowProgress) { Write-Host "" }
                return
            }
        } finally {
            $client.Dispose()
            $handler.Dispose()
        }
    } catch {
        # Fallback to Invoke-WebRequest below.
    }

    if ($ShowProgress) {
        $prevProg = $ProgressPreference
        $ProgressPreference = "Continue"
        try {
            Invoke-WebRequest -UseBasicParsing -Uri $Url -TimeoutSec 120 -OutFile $DestPath
        } finally {
            $ProgressPreference = $prevProg
        }
    } else {
        Invoke-WebRequest -UseBasicParsing -Uri $Url -TimeoutSec $TimeoutSec -OutFile $DestPath
    }
}

function Invoke-AssetDownload {
    param(
        [string]$FileName,
        [string]$DestPath,
        [bool]$ShowProgress = $true,
        [switch]$Direct
    )
    $urls = @("$BaseUrl/$FileName")
    if ($Mirror -and -not $Direct) { $urls += "$Mirror/$BaseUrl/$FileName" }
    $lastErr = $null
    foreach ($u in $urls) {
        try {
            Invoke-FastDownload -Url $u -DestPath $DestPath -ShowProgress $ShowProgress
            return
        } catch {
            $lastErr = $_
            Remove-Item -LiteralPath $DestPath -Force -ErrorAction SilentlyContinue
        }
    }
    throw $lastErr
}

function Get-ExpectedSha256 {
    param([string]$SumsPath, [string]$TargetName)
    foreach ($line in Get-Content -LiteralPath $SumsPath) {
        $parts = $line.Trim() -split "\s+"
        if ($parts.Count -ge 2) {
            $name = $parts[-1].TrimStart("*")
            if ($name -eq $TargetName -or [System.IO.Path]::GetFileName($name) -eq $TargetName) {
                return $parts[0].Trim().ToLowerInvariant()
            }
        }
    }
    return $null
}

function Close-InstalledRecorder {
    param([string]$Binary)
    $running = Get-Process -Name "Locket Recorder" -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -eq $Binary }
    if (-not $running) { return }

    Write-Host "Waiting for Locket Recorder to exit..."
    if (Test-Path -LiteralPath (Join-Path (Split-Path $Binary) "resources\locket-shell-v3.txt")) {
        Start-Process -FilePath $Binary -ArgumentList "--quit-for-update" | Out-Null
    } else {
        foreach ($process in $running) {
            if (-not $process.HasExited -and $process.MainWindowHandle -ne [IntPtr]::Zero) {
                [void]$process.CloseMainWindow()
            }
        }
    }
    for ($i = 0; $i -lt 20; $i++) {
        if (-not (Get-Process -Name "Locket Recorder" -ErrorAction SilentlyContinue |
            Where-Object { $_.Path -eq $Binary })) { return }
        Start-Sleep -Milliseconds 500
    }
    throw [System.OperationCanceledException]::new("Locket Recorder is still running. Stop recording, wait for uploads, quit from the system tray and retry.")
}

$TempDir = Join-Path ([System.IO.Path]::GetTempPath()) ("locket-recorder-" + [System.Guid]::NewGuid().ToString("N"))
New-Item -Path $TempDir -ItemType Directory -Force | Out-Null

try {
    $SumsPath = Join-Path $TempDir "SHA256SUMS.txt"
    $ManifestPath = Join-Path $TempDir $ManifestAsset
    $InstalledDir = Join-Path $env:LOCALAPPDATA "Programs\Locket Recorder"
    # Inno Setup remembers the previous installation directory.
    $UninstallKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\LocketRecorder_is1"
    $PreviousDir = Get-ItemPropertyValue -LiteralPath $UninstallKey -Name InstallLocation -ErrorAction SilentlyContinue
    if ($PreviousDir -and (Test-Path -LiteralPath (Join-Path $PreviousDir "Locket Recorder.exe") -PathType Leaf)) {
        $InstalledDir = $PreviousDir
    }
    $Binary = Join-Path $InstalledDir "Locket Recorder.exe"
    $InstalledAsar = Join-Path $InstalledDir "resources\app.asar"
    $InstalledElectronFile = Join-Path $InstalledDir "resources\electron-version.txt"

    # Incremental app.asar update path when existing Electron runtime matches
    if ($env:LOCKET_FULL_INSTALL -ne "1" -and (Test-Path -LiteralPath $Binary -PathType Leaf) -and (Test-Path -LiteralPath $InstalledAsar -PathType Leaf) -and (Test-Path -LiteralPath $InstalledElectronFile -PathType Leaf)) {
        $LocalElectron = (Get-Content -LiteralPath $InstalledElectronFile -Raw).Trim()
        if ($LocalElectron) {
            Write-Host "Existing installation found; checking incremental update..."
            try {
                Invoke-AssetDownload -FileName $ManifestAsset -DestPath $ManifestPath -ShowProgress $false -Direct
                Invoke-AssetDownload -FileName "SHA256SUMS.txt" -DestPath $SumsPath -ShowProgress $false -Direct
                $Manifest = Get-Content -LiteralPath $ManifestPath -Raw | ConvertFrom-Json
                $RemoteElectron = if ($Manifest.format -eq 2 -or ($Manifest.format -eq 3 -and (Test-Path -LiteralPath (Join-Path $InstalledDir "resources\locket-shell-v3.txt")))) { $Manifest.runtimeVersion } else { $Manifest.electronVersion }
                if (-not $Manifest.fullUpdateRequired -and $RemoteElectron -and ($RemoteElectron.Trim() -eq $LocalElectron)) {
                    Write-Host "Runtime matches ($LocalElectron); downloading incremental code update..."
                    $AsarTmp = Join-Path $TempDir $AsarAsset
                    Invoke-AssetDownload -FileName $AsarAsset -DestPath $AsarTmp -ShowProgress $true
                    $ExpectedAsar = Get-ExpectedSha256 -SumsPath $SumsPath -TargetName $AsarAsset
                    if (-not $ExpectedAsar) { throw "Could not find $AsarAsset in SHA256SUMS.txt." }
                    $ActualAsar = (Get-FileHash -LiteralPath $AsarTmp -Algorithm SHA256).Hash.ToLowerInvariant()
                    if ($ActualAsar -ne $ExpectedAsar) { throw "SHA-256 verification failed for $AsarAsset." }
                    if ($Manifest.asarSha256 -and ($Manifest.asarSha256.Trim().ToLowerInvariant() -ne $ActualAsar)) {
                        throw "Manifest checksum mismatch for $AsarAsset."
                    }

                    Close-InstalledRecorder -Binary $Binary

                    $StageAsar = Join-Path $InstalledDir "resources\.app.asar.new"
                    $OldAsar = Join-Path $InstalledDir "resources\.app.asar.old"
                    Remove-Item -LiteralPath $StageAsar -Force -ErrorAction SilentlyContinue
                    Remove-Item -LiteralPath $OldAsar -Force -ErrorAction SilentlyContinue
                    Copy-Item -LiteralPath $AsarTmp -Destination $StageAsar -Force
                    try {
                        Move-Item -LiteralPath $InstalledAsar -Destination $OldAsar -Force
                        Move-Item -LiteralPath $StageAsar -Destination $InstalledAsar -Force
                        Remove-Item -LiteralPath $OldAsar -Force -ErrorAction SilentlyContinue
                    } catch {
                        if ((Test-Path -LiteralPath $OldAsar -PathType Leaf) -and -not (Test-Path -LiteralPath $InstalledAsar -PathType Leaf)) {
                            Move-Item -LiteralPath $OldAsar -Destination $InstalledAsar -Force -ErrorAction SilentlyContinue
                        }
                        Remove-Item -LiteralPath $StageAsar -Force -ErrorAction SilentlyContinue
                        throw
                    }
                    Write-Host "Incremental update complete (saved connection and audio queue kept)."
                    if ($env:LOCKET_NO_START -ne "1") {
                        Start-Process -FilePath $Binary | Out-Null
                    }
                    return
                }
            } catch [System.OperationCanceledException] {
                throw
            } catch {
                Write-Host "Falling back to full installer: $($_.Exception.Message)"
            }
        }
    }

    $SetupPath = Join-Path $TempDir $Asset
    Write-Host "Downloading $Asset (multi-connection) and SHA256SUMS.txt..."
    Invoke-AssetDownload -FileName "SHA256SUMS.txt" -DestPath $SumsPath -ShowProgress $false -Direct
    Invoke-AssetDownload -FileName $Asset -DestPath $SetupPath -ShowProgress $true

    $Expected = Get-ExpectedSha256 -SumsPath $SumsPath -TargetName $Asset
    if (-not $Expected) {
        throw "Could not find $Asset in SHA256SUMS.txt."
    }

    $Actual = (Get-FileHash -LiteralPath $SetupPath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($Actual -ne $Expected) {
        throw "SHA-256 verification failed for $Asset."
    }

    Unblock-File -LiteralPath $SetupPath -ErrorAction SilentlyContinue

    Close-InstalledRecorder -Binary $Binary
    Write-Host "Installing Locket Recorder..."
    $LogPath = "$TempDir.log"
    $SetupArgs = "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP- /MERGETASKS=desktopicon /LOG=`"$LogPath`""
    $Proc = Start-Process -FilePath $SetupPath -ArgumentList $SetupArgs -Wait -PassThru
    if ($Proc.ExitCode -ne 0) {
        $Hint = if ($Proc.ExitCode -eq 5) { " Quit Locket Recorder from the system tray and retry." } else { "" }
        throw "Installer exited with code $($Proc.ExitCode).$Hint Setup log: $LogPath"
    }
    Remove-Item -LiteralPath $LogPath -Force -ErrorAction SilentlyContinue

    Write-Host "Locket Recorder is installed (Desktop & Start menu shortcuts created)."

    if ($env:LOCKET_NO_START -ne "1" -and (Test-Path -LiteralPath $Binary -PathType Leaf)) {
        Start-Process -FilePath $Binary | Out-Null
    }
} finally {
    Remove-Item -LiteralPath $TempDir -Recurse -Force -ErrorAction SilentlyContinue
}

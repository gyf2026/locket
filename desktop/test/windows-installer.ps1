$ErrorActionPreference = 'Stop'

$installer = Join-Path $PSScriptRoot '..\dist\recorder-locket-windows-x64-setup.exe'
$destination = Join-Path $env:RUNNER_TEMP 'Locket Recorder Installer Test'
$binary = Join-Path $destination 'Locket Recorder.exe'
$uninstaller = Join-Path $destination 'unins000.exe'
$uninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\LocketRecorder_is1'
$desktopLink = Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) 'Locket Recorder.lnk'
$startLink = Join-Path ([Environment]::GetFolderPath('Programs')) 'Locket Recorder.lnk'

$setupArgs = "/LANG=chinese /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP- /DIR=`"$destination`""
$setup = Start-Process -FilePath $installer -ArgumentList $setupArgs -Wait -PassThru
if ($setup.ExitCode -ne 0) { throw "Installation failed with exit code $($setup.ExitCode)" }
foreach ($file in @($binary, $uninstaller, (Join-Path $destination 'resources\app.asar'))) {
    if (!(Test-Path -LiteralPath $file -PathType Leaf)) { throw "Missing installed file: $file" }
}
if (!(Test-Path -LiteralPath $uninstallKey)) { throw 'Missing uninstall registry entry' }
$entry = Get-ItemProperty -LiteralPath $uninstallKey
if ($entry.DisplayName -ne 'Locket Recorder' -or $entry.UninstallString -notlike "*$uninstaller*") {
    throw "Unexpected uninstall registration: $($entry.DisplayName) / $($entry.UninstallString)"
}
Write-Output 'Installed application and registered the uninstaller.'
$shell = New-Object -ComObject WScript.Shell
foreach ($link in @($desktopLink, $startLink)) {
    if (!(Test-Path -LiteralPath $link -PathType Leaf)) { throw "Missing shortcut: $link" }
    $folder = (New-Object -ComObject Shell.Application).Namespace((Split-Path $link))
    $shortcut = $folder.ParseName((Split-Path $link -Leaf))
    if ($shortcut.ExtendedProperty('System.AppUserModel.ID') -ne 'com.locket.recorder') {
        throw "Incorrect taskbar identity: $link"
    }
    if ($shell.CreateShortcut($link).TargetPath -ne $binary) { throw "Incorrect shortcut target: $link" }
}
Write-Output 'Verified desktop and Start menu shortcuts.'

$env:ELECTRON_RUN_AS_NODE = '1'
try {
    $updateProbe = Start-Process -FilePath $binary -ArgumentList ('"' + (Join-Path $PSScriptRoot 'packaged-update.test.cjs') + '"') -NoNewWindow -Wait -PassThru
    if ($updateProbe.ExitCode -ne 0) { throw "Packaged Electron update test exited with $($updateProbe.ExitCode)" }
} finally {
    Remove-Item Env:ELECTRON_RUN_AS_NODE
}

$data = Join-Path $env:APPDATA 'locket-recorder'
New-Item -Path $data -ItemType Directory -Force | Out-Null
$marker = Join-Path $data 'installer-test-keep.txt'
Set-Content -LiteralPath $marker -Value 'Keep this application data across installs.'

# IntPtr.Zero is truthy in PowerShell. Compare handles explicitly and allow for asynchronous WM_CLOSE.
function Wait-RecorderWindow([System.Diagnostics.Process]$App, [bool]$Visible) {
    $until = (Get-Date).AddSeconds(30)
    do {
        Start-Sleep -Milliseconds 200
        $App.Refresh()
        if ($App.HasExited) { throw "Recorder exited unexpectedly: $($App.ExitCode)" }
        if (($App.MainWindowHandle -ne [IntPtr]::Zero) -eq $Visible) { return }
    } while ((Get-Date) -lt $until)
    throw "Recorder window visibility did not become $Visible (handle $($App.MainWindowHandle))"
}

# Read the actual window's large icon. Checking the .lnk alone misses a stale taskbar icon.
Add-Type -AssemblyName System.Drawing
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class LocketWindowIcons {
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    public static extern IntPtr SendMessage(IntPtr window, int message, IntPtr key, IntPtr data);
    [DllImport("user32.dll")]
    public static extern int GetSystemMetrics(int index);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    public static extern IntPtr LoadImage(IntPtr module, string file, int type, int width, int height, int flags);
    [DllImport("user32.dll")]
    public static extern bool DestroyIcon(IntPtr icon);
}
'@
function Assert-RecorderTaskbarIcon([System.Diagnostics.Process]$App) {
    $App.Refresh()
    $handle = [LocketWindowIcons]::SendMessage($App.MainWindowHandle, 0x007F, [IntPtr]1, [IntPtr]::Zero)
    if ($handle -eq [IntPtr]::Zero) { throw 'Missing WM_GETICON ICON_BIG' }
    $size = [LocketWindowIcons]::GetSystemMetrics(11)
    $file = (Resolve-Path (Join-Path $PSScriptRoot '..\icons\locket.ico')).Path
    $reference = [LocketWindowIcons]::LoadImage([IntPtr]::Zero, $file, 1, $size, $size, 0x10)
    if ($reference -eq [IntPtr]::Zero) { throw 'Failed to load reference squirrel icon' }
    $actual = [Drawing.Icon]::FromHandle($handle).ToBitmap()
    $expected = [Drawing.Icon]::FromHandle($reference).ToBitmap()
    try {
        if ($actual.Width -ne $size -or $actual.Height -ne $size) { throw "Unexpected taskbar icon size: $($actual.Size)" }
        for ($x = 0; $x -lt $size; $x++) {
            for ($y = 0; $y -lt $size; $y++) {
                if ($actual.GetPixel($x, $y).ToArgb() -ne $expected.GetPixel($x, $y).ToArgb()) {
                    throw "Unexpected taskbar icon pixel at $x,$y"
                }
            }
        }
    } finally {
        $expected.Dispose()
        $actual.Dispose()
        [void][LocketWindowIcons]::DestroyIcon($reference)
    }
}

# Simulate an existing installation missing the desktop shortcut before an ASAR update.
Remove-Item -LiteralPath $desktopLink
$app = Start-Process -FilePath $binary -PassThru
try {
    Wait-RecorderWindow $app $true
    Assert-RecorderTaskbarIcon $app
    for ($i = 0; $i -lt 50 -and !(Test-Path -LiteralPath $desktopLink); $i++) { Start-Sleep -Milliseconds 100 }
    foreach ($link in @($desktopLink, $startLink)) {
        $shortcut = $shell.CreateShortcut($link)
        $icon = ($shortcut.IconLocation -replace ',\s*0$', '').Trim('"')
        if ($shortcut.TargetPath -ne $binary -or !(Test-Path -LiteralPath $icon -PathType Leaf) -or
            (Get-FileHash -LiteralPath $icon).Hash -ne (Get-FileHash (Join-Path $PSScriptRoot '..\icons\locket.ico')).Hash) {
            throw "Recorder did not restore its squirrel icon: $link"
        }
    }
    if (!$app.CloseMainWindow()) { throw 'Could not send WM_CLOSE to the recorder window' }
    Wait-RecorderWindow $app $false
    Start-Process -FilePath $binary | Out-Null
    Wait-RecorderWindow $app $true
    Assert-RecorderTaskbarIcon $app
    Write-Output 'Verified tray close and second launch restored the same recorder process.'

    # Exercise the terminal update with the packaged installer and no network.
    & {
        function Copy-RecorderAsset {
            param($FileName, $DestPath, $ShowProgress, [switch]$Direct)
            if ($FileName -eq 'SHA256SUMS.txt') {
                Set-Content -LiteralPath $DestPath -Encoding ascii -Value "$((Get-FileHash $installer).Hash)  $([IO.Path]::GetFileName($installer))"
            } else {
                Copy-Item -LiteralPath $installer -Destination $DestPath
            }
        }
        Set-Alias -Scope Local -Name Invoke-AssetDownload -Value Copy-RecorderAsset
        $env:LOCKET_FULL_INSTALL = '1'
        $env:LOCKET_NO_START = '1'
        & (Join-Path $PSScriptRoot '..\..\install-recorder.ps1')
    }
    if (!$app.HasExited -or !(Test-Path -LiteralPath $binary) -or !(Test-Path -LiteralPath $marker)) {
        throw 'Terminal update did not close the running recorder and preserve its installation and data'
    }
} finally {
    if (!$app.HasExited) {
        [void]$app.CloseMainWindow()
        if (!$app.WaitForExit(5000)) { Stop-Process -Id $app.Id -Force }
    }
}

$uninstall = Start-Process -FilePath $uninstaller -ArgumentList '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART' -Wait -PassThru
if ($uninstall.ExitCode -ne 0) { throw "Uninstall failed with exit code $($uninstall.ExitCode)" }
foreach ($item in @($binary, $desktopLink, $startLink, $uninstallKey)) {
    if (Test-Path -LiteralPath $item) { throw "Uninstall left behind: $item" }
}
if (!(Test-Path -LiteralPath $marker -PathType Leaf)) { throw 'Uninstall removed user data' }
Write-Output 'Uninstall removed the application and shortcuts and kept user data.'

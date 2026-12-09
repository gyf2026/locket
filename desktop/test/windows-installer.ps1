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

$app = Start-Process -FilePath $binary -PassThru
try {
    $until = (Get-Date).AddSeconds(30)
    do {
        Start-Sleep -Milliseconds 200
        $app.Refresh()
    } while (!$app.HasExited -and !$app.MainWindowHandle -and (Get-Date) -lt $until)
    if ($app.HasExited -or !$app.MainWindowHandle) { throw 'Installed recorder did not open a window' }
} finally {
    if (!$app.HasExited) {
        [void]$app.CloseMainWindow()
        if (!$app.WaitForExit(5000)) { Stop-Process -Id $app.Id -Force }
    }
}

$data = Join-Path $env:APPDATA 'locket-recorder'
New-Item -Path $data -ItemType Directory -Force | Out-Null
$marker = Join-Path $data 'installer-test-keep.txt'
Set-Content -LiteralPath $marker -Value 'Keep this application data across installs.'
$uninstall = Start-Process -FilePath $uninstaller -ArgumentList '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART' -Wait -PassThru
if ($uninstall.ExitCode -ne 0) { throw "Uninstall failed with exit code $($uninstall.ExitCode)" }
foreach ($item in @($binary, $desktopLink, $startLink, $uninstallKey)) {
    if (Test-Path -LiteralPath $item) { throw "Uninstall left behind: $item" }
}
if (!(Test-Path -LiteralPath $marker -PathType Leaf)) { throw 'Uninstall removed user data' }
Write-Output 'Uninstall removed the application and shortcuts and kept user data.'

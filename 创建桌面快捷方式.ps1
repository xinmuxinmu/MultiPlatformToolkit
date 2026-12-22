$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$desktop = [Environment]::GetFolderPath('Desktop')
$shortcutPath = Join-Path $desktop 'MultiPlatformToolkit.lnk'
$exePath = Join-Path $desktop 'MultiPlatformToolkit.exe'
if (-not (Test-Path -LiteralPath $exePath -PathType Leaf)) {
    $buildScriptName = ([char]0x521b) + ([char]0x5efa) + ([char]0x5e94) + ([char]0x7528) + 'EXE.ps1'
    & (Join-Path $root $buildScriptName)
}
if (-not (Test-Path -LiteralPath $exePath -PathType Leaf)) {
    throw "Launcher not found: $exePath"
}

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $exePath
$shortcut.WorkingDirectory = $root
$shortcut.Description = 'Launch MultiPlatformToolkit'
$iconPath = Join-Path $root 'src\launcher\assets\toolkit.ico'
if (Test-Path -LiteralPath $iconPath -PathType Leaf) {
    $shortcut.IconLocation = $iconPath + ',0'
}
$shortcut.WindowStyle = 1
$shortcut.Save()
Write-Output "Shortcut created: $shortcutPath"

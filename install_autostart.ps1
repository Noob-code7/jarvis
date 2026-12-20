<#
.SYNOPSIS
    Install (or remove) Jarvis and Jarvis Control in the Windows Startup folder.

.DESCRIPTION
    Creates two shortcuts in your Startup folder, both run with this folder as
    the working directory:

      Jarvis.lnk          ".venv\Scripts\pythonw.exe -m jarvis"
                          the assistant server (always listening; F9 mutes/unmutes)
      Jarvis Control.lnk  ".venv\Scripts\pythonw.exe -m jarvis.ctl"
                          the small panel with Start / Stop / Mute buttons

    Jarvis Control stays running even when the Jarvis server is stopped, so its
    "Start Jarvis" button always works.

.PARAMETER Remove
    Delete the Startup shortcuts (and desktop copies, if one was made).

.PARAMETER Desktop
    Also create "Jarvis.lnk" and "Jarvis Control.lnk" on your Desktop.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\install_autostart.ps1
    powershell -ExecutionPolicy Bypass -File .\install_autostart.ps1 -Desktop
    powershell -ExecutionPolicy Bypass -File .\install_autostart.ps1 -Remove
#>
[CmdletBinding()]
param(
    [switch]$Remove,
    [switch]$Desktop
)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
if (-not $Root) { $Root = Split-Path -Parent $MyInvocation.MyCommand.Path }
$PythonW = Join-Path $Root ".venv\Scripts\pythonw.exe"
$StartupDir = [Environment]::GetFolderPath("Startup")
$DesktopDir = [Environment]::GetFolderPath("Desktop")
$StartupJarvis = Join-Path $StartupDir "Jarvis.lnk"
$StartupControl = Join-Path $StartupDir "Jarvis Control.lnk"
$DesktopJarvis = Join-Path $DesktopDir "Jarvis.lnk"
$DesktopControl = Join-Path $DesktopDir "Jarvis Control.lnk"

function New-Shortcut([string]$Path, [string]$Arguments, [string]$Description, [int]$WindowStyle) {
    $shell = New-Object -ComObject WScript.Shell
    $sc = $shell.CreateShortcut($Path)
    $sc.TargetPath = $PythonW
    $sc.Arguments = $Arguments
    $sc.WorkingDirectory = $Root
    $sc.WindowStyle = $WindowStyle
    $sc.Description = $Description
    $sc.Save()
}

function New-JarvisShortcut([string]$Path) {
    New-Shortcut $Path "-m jarvis" "Jarvis - local voice assistant (always listening; F9 mutes/unmutes)" 7
}

function New-ControlShortcut([string]$Path) {
    New-Shortcut $Path "-m jarvis.ctl" "Jarvis Control - start/stop the Jarvis server, mute/unmute (F9)" 1
}

if ($Remove) {
    foreach ($path in @($StartupJarvis, $StartupControl, $DesktopJarvis, $DesktopControl)) {
        if (Test-Path -LiteralPath $path) {
            Remove-Item -LiteralPath $path -Force
            Write-Host "Removed $path"
        }
    }
    Write-Host "Jarvis will no longer start automatically."
    return
}

if (-not (Test-Path -LiteralPath $PythonW)) {
    throw "Cannot find $PythonW. Run this script from the Jarvis project folder (C:\Users\HP\jarvis)."
}
if (-not (Test-Path -LiteralPath (Join-Path $Root "jarvis\main.py"))) {
    throw "$Root does not look like the Jarvis folder. Run this script from the Jarvis project folder."
}

if (-not (Test-Path -LiteralPath $StartupDir)) { New-Item -ItemType Directory -Force -Path $StartupDir | Out-Null }
New-JarvisShortcut $StartupJarvis
Write-Host "Installed autostart shortcut: $StartupJarvis"
Write-Host "  -> `"$PythonW`" -m jarvis   (working dir: $Root)"
New-ControlShortcut $StartupControl
Write-Host "Installed autostart shortcut: $StartupControl"
Write-Host "  -> `"$PythonW`" -m jarvis.ctl   (working dir: $Root)"

if ($Desktop) {
    New-JarvisShortcut $DesktopJarvis
    New-ControlShortcut $DesktopControl
    Write-Host "Created desktop shortcuts: $DesktopJarvis, $DesktopControl"
}

Write-Host ""
Write-Host "Done. Jarvis and Jarvis Control will start automatically the next time you sign in."
Write-Host "Start Jarvis right now:          powershell -ExecutionPolicy Bypass -File .\jarvis.ps1 start"
Write-Host "Start Jarvis Control right now:  Start-Process `"$PythonW`" -ArgumentList '-m','jarvis.ctl' -WorkingDirectory '$Root'"
Write-Host "Remove autostart later:          powershell -ExecutionPolicy Bypass -File .\install_autostart.ps1 -Remove"

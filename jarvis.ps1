<#
.SYNOPSIS
    Start, stop, restart or inspect the local Jarvis voice assistant.

.DESCRIPTION
    Jarvis runs as a hidden background process (pythonw.exe -m jarvis) from
    this folder, with a tray icon. It is its own single-instance guard, so
    starting it twice is harmless.

.PARAMETER Action
    start    Launch Jarvis hidden and wait until it reports READY
             (first cold start can take 50-90 s while the speech model warms up).
    stop     Stop Jarvis (and its Voicebox speech backend).
    restart  stop, then start.
    status   Show whether Jarvis is running, backend health and the recent log.
    logs     Open the logs folder in Explorer.   (default: status)

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\jarvis.ps1 start
    powershell -ExecutionPolicy Bypass -File .\jarvis.ps1 status
    powershell -ExecutionPolicy Bypass -File .\jarvis.ps1 stop
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateSet("start", "stop", "restart", "status", "logs", "admin")]
    [string]$Action = "status"
)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
if (-not $Root) { $Root = Split-Path -Parent $MyInvocation.MyCommand.Path }
$PythonW = Join-Path $Root ".venv\Scripts\pythonw.exe"
$LogDir = Join-Path $Root "data\logs"
$LogFile = Join-Path $LogDir "jarvis.log"
$PidFile = Join-Path $Root "data\jarvis.pid"

function Get-JarvisProcesses {
    @(Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine -match '-m\s+jarvis(\s|$|")' })
}

function Get-Voicebox {
    @(Get-Process -Name "voicebox-server-cuda" -ErrorAction SilentlyContinue)
}

function Read-NewLog([string]$Path, [ref]$Offset) {
    if (-not (Test-Path -LiteralPath $Path)) { return "" }
    try {
        $fs = [System.IO.File]::Open($Path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
        try {
            if ($fs.Length -lt $Offset.Value) { $Offset.Value = [int64]0 }   # log was rotated
            [void]$fs.Seek($Offset.Value, [System.IO.SeekOrigin]::Begin)
            $sr = New-Object System.IO.StreamReader($fs, [System.Text.Encoding]::UTF8)
            $text = $sr.ReadToEnd()
            $Offset.Value = [int64]$fs.Position
            return $text
        } finally { $fs.Dispose() }
    } catch { return "" }
}

function Show-RecentLog([int]$Lines = 10) {
    if (-not (Test-Path -LiteralPath $LogFile)) { Write-Host "  (no log yet at $LogFile)"; return }
    Get-Content -LiteralPath $LogFile -Encoding UTF8 -Tail ($Lines + 40) -ErrorAction SilentlyContinue |
        Where-Object { $_ -notmatch '^\d\d:\d\d:\d\d dbg: ' } |
        Select-Object -Last $Lines |
        ForEach-Object { Write-Host "  $_" }
}

function Stop-Jarvis {
    $procs = Get-JarvisProcesses
    $vb = Get-Voicebox
    if ($procs.Count -eq 0 -and $vb.Count -eq 0) {
        Write-Host "Jarvis is not running."
        Remove-Item -LiteralPath $PidFile -ErrorAction SilentlyContinue
        return
    }
    foreach ($p in $procs) {
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    }
    if ($procs.Count -gt 0) {
        Write-Host "Stopped Jarvis (pid $(($procs | ForEach-Object { $_.ProcessId }) -join ', '))."
    }
    Start-Sleep -Milliseconds 400
    foreach ($v in (Get-Voicebox)) {
        Stop-Process -Id $v.Id -Force -ErrorAction SilentlyContinue
    }
    if ($vb.Count -gt 0) { Write-Host "Stopped Voicebox backend (pid $(($vb | ForEach-Object { $_.Id }) -join ', '))." }
    Remove-Item -LiteralPath $PidFile -ErrorAction SilentlyContinue
}

function Start-Jarvis {
    $running = Get-JarvisProcesses
    if ($running.Count -gt 0) {
        Write-Host "Jarvis is already running (pid $(($running | ForEach-Object { $_.ProcessId }) -join ', '))."
        return
    }
    if (-not (Test-Path -LiteralPath $PythonW)) {
        throw "Cannot find $PythonW. Run this script from the Jarvis project folder (C:\Users\HP\jarvis)."
    }
    if (-not (Test-Path -LiteralPath $LogDir)) { New-Item -ItemType Directory -Force -Path $LogDir | Out-Null }

    $offset = [int64]0
    if (Test-Path -LiteralPath $LogFile) { $offset = (Get-Item -LiteralPath $LogFile).Length }

    Start-Process -FilePath $PythonW -ArgumentList "-m", "jarvis" -WorkingDirectory $Root -WindowStyle Hidden
    Write-Host "Starting Jarvis (takes ~15-90 seconds: microphone, STT, speech backend and its one-time voice warm-up)..."

    $deadline = (Get-Date).AddSeconds(200)
    $buf = ""
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 800
        $new = Read-NewLog -Path $LogFile -Offset ([ref]$offset)
        if ($new) { $buf += $new }
        if ($buf -match 'READY - ') {
            Write-Host "Jarvis is ready. Just speak - no wake word needed. F9 = mute/unmute, or use the Jarvis Control window."
            return
        }
        if ($buf -match 'Jarvis is already running') {
            Write-Host "Jarvis is already running."
            return
        }
        if ($buf -match 'FATAL|Jarvis stopped') {
            break
        }
    }
    Write-Host "Jarvis did not report READY. Recent log:"
    Show-RecentLog -Lines 12
}

function Show-Status {
    $port = 17494
    $st = $null
    $running = Get-JarvisProcesses
    if ($running.Count -gt 0) {
        Write-Host "Jarvis:    RUNNING (pid $(($running | ForEach-Object { $_.ProcessId }) -join ', '))"
        try { $st = Invoke-RestMethod -Uri "http://127.0.0.1:$port/status" -TimeoutSec 2 } catch { $st = $null }
        if ($st) {
            $mute = if ($st.muted) { "MUTED (press F9 to unmute)" } else { "listening (F9 to mute)" }
            Write-Host "Control:   $mute | voice=$($st.voice)/$($st.engine)"
        } else {
            Write-Host "Control:   control API not reachable yet (http://127.0.0.1:$port)"
        }
    } else {
        Write-Host "Jarvis:    not running (use the Jarvis Control window or '.\jarvis.ps1 start')"
    }

    $vb = Get-Voicebox
    if ($vb.Count -gt 0) {
        $mb = [int](($vb | Measure-Object -Property WorkingSet64 -Sum).Sum / 1MB)
        Write-Host "Voicebox:  pid $(($vb | ForEach-Object { $_.Id }) -join ', ') ($mb MB working set)"
    } else {
        Write-Host "Voicebox:  not running"
    }

    $ollama = @(Get-Process -Name "ollama" -ErrorAction SilentlyContinue)
    if ($ollama.Count -gt 0) { Write-Host "Ollama:    running ($($ollama.Count) process)" } else { Write-Host "Ollama:    not running (Jarvis starts 'ollama serve' if needed)" }

    try {
        $h = Invoke-RestMethod -Uri "http://127.0.0.1:17493/health" -TimeoutSec 2
        Write-Host "TTS health: $($h.status) gpu=$($h.gpu_type) model_loaded=$($h.model_loaded)"
    } catch {
        Write-Host "TTS health: unreachable (http://127.0.0.1:17493)"
    }
    Write-Host ""
    Write-Host "Recent log ($LogFile):"
    Show-RecentLog -Lines 8
}

switch ($Action) {
    "start"   { Start-Jarvis }
    "stop"    { Stop-Jarvis }
    "restart" { Stop-Jarvis; Start-Sleep -Milliseconds 800; Start-Jarvis }
    "status"  { Show-Status }
    "logs"    { if (Test-Path -LiteralPath $LogDir) { Start-Process -FilePath "explorer.exe" -ArgumentList "`"$LogDir`"" } else { Write-Host "No logs folder yet: $LogDir" } }
    "admin"   { Start-Process "http://127.0.0.1:17494/admin" }
}

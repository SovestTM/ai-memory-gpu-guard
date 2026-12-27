[CmdletBinding()]
param(
    [string]$TaskName = 'GpuGuard-Arbiter',
    [string]$RuntimeDir = (Join-Path $env:LOCALAPPDATA 'GpuGuard'),
    [int]$Port = 49317,
    [int]$PollIntervalMs = 2000,
    [string]$PythonPath = '',
    [string]$UiTaskName = 'GpuGuard-UI',
    [switch]$NoUi,
    [switch]$NoStart
)

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$daemon = Join-Path $root 'daemon\gpu_guard_daemon.py'
if (-not (Test-Path -LiteralPath $daemon -PathType Leaf)) { throw "Missing daemon: $daemon" }
if (-not (Test-Path -LiteralPath (Join-Path $root 'monitor.ps1') -PathType Leaf)) { throw 'Missing monitor.ps1' }
if (-not (Test-Path -LiteralPath (Join-Path $root 'daemon\jan_tray_quit.ps1') -PathType Leaf)) { throw 'Missing daemon\jan_tray_quit.ps1' }
$ui = Join-Path $root 'ui\gpu_guard_ui.py'
if (-not $NoUi -and -not (Test-Path -LiteralPath $ui -PathType Leaf)) { throw "Missing desktop UI: $ui" }

if (-not $PythonPath) {
    $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if ($cmd) { $PythonPath = $cmd.Source }
    if (-not $PythonPath) {
        foreach ($candidate in @(
            (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\pythonw.exe'),
            (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python311\pythonw.exe'),
            (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python310\pythonw.exe')
        )) { if (Test-Path -LiteralPath $candidate) { $PythonPath = $candidate; break } }
    }
}
if (-not $PythonPath -or -not (Test-Path -LiteralPath $PythonPath -PathType Leaf)) {
    throw 'pythonw.exe not found. Install Python 3.10+ or pass -PythonPath.'
}
$probe = Join-Path (Split-Path -Parent $PythonPath) 'python.exe'
if (-not (Test-Path -LiteralPath $probe -PathType Leaf)) { $probe = $PythonPath }
$versionText = [string](& $probe --version 2>&1)
if ($versionText -notmatch 'Python (\d+)\.(\d+)' -or [int]$Matches[1] -lt 3 -or ([int]$Matches[1] -eq 3 -and [int]$Matches[2] -lt 10)) {
    throw "AI-Memory GPU Guard needs Python 3.10 or newer (found: $versionText)."
}

New-Item -ItemType Directory -Force -Path $RuntimeDir | Out-Null
$arguments = '-X utf8 "{0}" --runtime-dir "{1}" --port {2} --poll-interval-ms {3}' -f $daemon, $RuntimeDir, $Port, $PollIntervalMs
$action = New-ScheduledTaskAction -Execute $PythonPath -Argument $arguments -WorkingDirectory (Split-Path $daemon)
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$description = 'AI-Memory GPU Guard: autonomous VRAM arbiter.'
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal `
    -Settings $settings -Description $description -Force | Out-Null
Write-Output "Installed scheduled task: $TaskName"
if (-not $NoUi) {
    $uiArguments = '-X utf8 "{0}" --runtime-dir "{1}" --minimized' -f $ui, $RuntimeDir
    $uiAction = New-ScheduledTaskAction -Execute $PythonPath -Argument $uiArguments -WorkingDirectory (Split-Path $ui)
    Register-ScheduledTask -TaskName $UiTaskName -Action $uiAction -Trigger $trigger -Principal $principal `
        -Settings $settings -Description 'AI-Memory GPU Guard: desktop dashboard and tray indicator.' -Force | Out-Null
    Write-Output "Installed desktop tray task: $UiTaskName"
} else {
    Write-Output 'Desktop tray task skipped (-NoUi).'
}
Write-Output "Runtime directory: $RuntimeDir"
Write-Output "Control endpoint: http://127.0.0.1:$Port (token stays in the runtime directory)"

if (-not $NoStart) {
    Start-ScheduledTask -TaskName $TaskName
    $healthy = $false
    for ($i = 0; $i -lt 40; $i++) {
        Start-Sleep -Milliseconds 300
        try {
            $health = Invoke-RestMethod -DisableKeepAlive -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 1
            if ($health.ok) { $healthy = $true; break }
        } catch { }
    }
    if (-not $healthy) { throw "Task installed, but arbiter did not answer on port $Port. Check $TaskName in Task Scheduler and $RuntimeDir\gpu-guard.log" }
    Write-Output "Arbiter is running (PID $($health.pid), version $($health.version))."
    if (-not $NoUi) {
        Start-ScheduledTask -TaskName $UiTaskName
        Write-Output "Desktop tray started: $UiTaskName."
    }
}

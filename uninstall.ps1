[CmdletBinding()]
param(
    [string]$TaskName = 'GpuGuard-Arbiter',
    [string]$UiTaskName = 'GpuGuard-UI',
    [string]$RuntimeDir = (Join-Path $env:LOCALAPPDATA 'GpuGuard')
)

$ErrorActionPreference = 'Stop'
$uiTask = Get-ScheduledTask -TaskName $UiTaskName -ErrorAction SilentlyContinue
if ($null -ne $uiTask) {
    Stop-ScheduledTask -TaskName $UiTaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $UiTaskName -Confirm:$false
    Write-Output "Removed desktop tray task: $UiTaskName"
}
$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($null -ne $task) {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
}
$endpoint = Join-Path $RuntimeDir 'endpoint.json'
if (Test-Path -LiteralPath $endpoint) {
    try {
        $info = Get-Content -Raw -LiteralPath $endpoint | ConvertFrom-Json
        $process = Get-CimInstance Win32_Process -Filter "ProcessId=$([int]$info.pid)" -ErrorAction SilentlyContinue
        if ($process -and $process.Name -match '^pythonw?\.exe$' -and $process.CommandLine -match 'gpu_guard_daemon\.py') {
            Stop-Process -Id ([int]$info.pid) -Force -ErrorAction SilentlyContinue
            Write-Output "Stopped arbiter PID $($info.pid)."
        }
    } catch { Write-Warning "Could not stop arbiter from endpoint.json: $($_.Exception.Message)" }
}
if ($null -ne $task) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Output "Removed scheduled task: $TaskName"
}
Write-Output "Logs/status left untouched in: $RuntimeDir"

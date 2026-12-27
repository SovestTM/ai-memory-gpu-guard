param(
    [string]$RuntimeDir = '',
    [int]$UiPid = 0
)

$ErrorActionPreference = 'Continue'
$log = if ($RuntimeDir) { Join-Path $RuntimeDir 'update-restart.log' } else { Join-Path $env:TEMP 'gpu_guard_update_restart.log' }

function Write-Log([string]$message) {
    try {
        Add-Content -LiteralPath $log -Value ((Get-Date -Format 'o') + ' ' + $message) -Encoding UTF8
    } catch {}
}

Start-Sleep -Seconds 2
try {
    $allTasks = @(Get-ScheduledTask | Where-Object {
        @($_.Actions | Where-Object { $_.Arguments -match 'gpu_guard_(ui|daemon)\.py' }).Count -gt 0
    })
    $daemonTasks = @($allTasks | Where-Object {
        @($_.Actions | Where-Object { $_.Arguments -match 'gpu_guard_daemon\.py' }).Count -gt 0
    })
    $uiTasks = @($allTasks | Where-Object {
        @($_.Actions | Where-Object { $_.Arguments -match 'gpu_guard_ui\.py' }).Count -gt 0
    })

    Write-Log "restart requested by ui_pid=$UiPid; daemon_tasks=$($daemonTasks.Count); ui_tasks=$($uiTasks.Count)"

    foreach ($task in $uiTasks) {
        Stop-ScheduledTask -TaskName $task.TaskName -ErrorAction SilentlyContinue
    }
    foreach ($task in $daemonTasks) {
        Stop-ScheduledTask -TaskName $task.TaskName -ErrorAction SilentlyContinue
    }

    $processes = @(Get-CimInstance Win32_Process | Where-Object {
        $_.Name -match '^pythonw?\.exe$' -and $_.CommandLine -match 'gpu_guard_(ui|daemon)\.py'
    })
    foreach ($process in $processes) {
        Stop-Process -Id $process.ProcessId -Force -ErrorAction SilentlyContinue
    }
    Start-Sleep -Milliseconds 900

    foreach ($task in $daemonTasks) {
        Start-ScheduledTask -TaskName $task.TaskName
        Write-Log "started daemon task $($task.TaskName)"
    }
    Start-Sleep -Seconds 2

    foreach ($task in $uiTasks) {
        Start-ScheduledTask -TaskName $task.TaskName
        Write-Log "started UI task $($task.TaskName)"
    }
    Start-Sleep -Seconds 2

    if ($uiTasks.Count -gt 0) {
        $actions = @($uiTasks[0].Actions)
        if ($actions.Count -gt 0) {
            $action = $actions[0]
            $wakeArgs = [regex]::Replace([string]$action.Arguments, '(?i)\s+--minimized\b', '')
            $start = @{ FilePath = [string]$action.Execute; ArgumentList = $wakeArgs; WindowStyle = 'Hidden' }
            if ($action.WorkingDirectory) {
                $start.WorkingDirectory = [string]$action.WorkingDirectory
            }
            Start-Process @start
            Write-Log 'woke UI window'
        }
    }
    Write-Log 'restart complete'
} catch {
    Write-Log ("restart failed: " + $_.Exception.Message)
}

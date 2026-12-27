param([int]$IntervalMs = 2000, [int]$ParentPid = 0)

$ErrorActionPreference = 'Stop'
$utf8 = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = $utf8
$interval = [Math]::Max(500, $IntervalMs)

function Test-ParentAlive {
  if ($ParentPid -le 0) { return $true }
  try {
    $null = [System.Diagnostics.Process]::GetProcessById($ParentPid)
    return $true
  } catch {
    return $false
  }
}

while ($true) {
  # Never outlive an arbiter which was force-restarted: orphaned monitor
  # processes would keep polling WMI forever.
  if (-not (Test-ParentAlive)) { break }
  $timestamp = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
  try {
    $processes = @{}
    foreach ($process in Get-CimInstance Win32_Process -ErrorAction Stop) {
      $processes[[int]$process.ProcessId] = $process
    }

    $metrics = @(Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUProcessMemory -ErrorAction Stop)
    $rows = New-Object System.Collections.ArrayList
    foreach ($metric in $metrics) {
      $dedicated = [int64]$metric.DedicatedUsage
      if ($dedicated -le 0) { continue }
      if ($metric.Name -notmatch '^pid_(\d+)_') { continue }
      $consumedBy = [int]$Matches[1]
      if ($consumedBy -le 0 -or $consumedBy -eq $PID) { continue }
      $process = $processes[$consumedBy]
      $name = ''
      $parentPid = 0
      $executablePath = ''
      $commandLine = ''
      if ($null -ne $process) {
        $name = [string]$process.Name
        $parentPid = [int]$process.ParentProcessId
        $executablePath = [string]$process.ExecutablePath
        $commandLine = [string]$process.CommandLine
        if ($commandLine.Length -gt 4096) { $commandLine = $commandLine.Substring(0, 4096) }
      }
      [void]$rows.Add([pscustomobject]@{
        pid = $consumedBy
        parentPid = $parentPid
        name = $name
        path = $executablePath
        commandLine = $commandLine
        dedicatedBytes = $dedicated
      })
    }

    $adapters = @(Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUAdapterMemory -ErrorAction SilentlyContinue)
    $maxDedicated = [int64]0
    foreach ($adapter in $adapters) {
      $value = [int64]$adapter.DedicatedUsage
      if ($value -gt $maxDedicated) { $maxDedicated = $value }
    }

    $payload = @{
      ok = $true
      timestamp = $timestamp
      dedicatedBytes = $maxDedicated
      processes = @($rows.ToArray())
    }
  } catch {
    $payload = @{
      ok = $false
      timestamp = $timestamp
      error = [string]$_.Exception.Message
      processes = @()
    }
  }

  [Console]::Out.WriteLine(($payload | ConvertTo-Json -Depth 4 -Compress))
  [Console]::Out.Flush()
  Start-Sleep -Milliseconds $interval
}

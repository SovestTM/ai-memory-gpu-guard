param(
    [Parameter(Mandatory = $true)][int]$JanPid,
    [int]$TimeoutMs = 7000
)

# Ask stock Jan Desktop to exit through its own tray menu item "Quit".
# This is the documented user path which drains/saves KV slots and releases
# every llama.cpp engine in-band.  Output is ASCII JSON for the Python daemon.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class GuardTrayNative {
    [StructLayout(LayoutKind.Sequential)] public struct POINT { public int X; public int Y; }
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left; public int Top; public int Right; public int Bottom; }
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")] public static extern bool GetCursorPos(out POINT p);
    [DllImport("user32.dll")] public static extern void mouse_event(uint flags, uint dx, uint dy, uint data, UIntPtr extra);
    [DllImport("user32.dll")] public static extern void keybd_event(byte vk, byte scan, uint flags, UIntPtr extra);
    public static void MoveTo(int x, int y) { SetCursorPos(x, y); }
    public static void RightClick(int x, int y) {
        SetCursorPos(x, y); System.Threading.Thread.Sleep(130);
        mouse_event(0x0008, 0, 0, 0, UIntPtr.Zero); System.Threading.Thread.Sleep(70);
        mouse_event(0x0010, 0, 0, 0, UIntPtr.Zero);
    }
    public static void LeftClick(int x, int y) {
        SetCursorPos(x, y); System.Threading.Thread.Sleep(130);
        mouse_event(0x0002, 0, 0, 0, UIntPtr.Zero); System.Threading.Thread.Sleep(70);
        mouse_event(0x0004, 0, 0, 0, UIntPtr.Zero);
    }
    public static void Escape() { keybd_event(0x1B, 0, 0, UIntPtr.Zero); keybd_event(0x1B, 0, 2, UIntPtr.Zero); }
}
'@

$AE = [Windows.Automation.AutomationElement]
$TS = [Windows.Automation.TreeScope]
$desktop = $AE::RootElement
$origin = New-Object GuardTrayNative+POINT
[void][GuardTrayNative]::GetCursorPos([ref]$origin)
$clicked = $false
$errorText = ''
$targetName = ''

function Get-VisibleOverflow {
    $wins = $desktop.FindAll($TS::Children, (New-Object Windows.Automation.PropertyCondition($AE::ClassNameProperty, 'TopLevelWindowForOverflowXamlIsland')))
    for ($i = 0; $i -lt $wins.Count; $i++) {
        $w = $wins.Item($i)
        try {
            $r = $w.Current.BoundingRectangle
            if (-not $w.Current.IsOffscreen -and $r.Width -gt 10 -and $r.Height -gt 10) { return $w }
        } catch { }
    }
    return $null
}

function Open-Overflow {
    $overflow = Get-VisibleOverflow
    if ($null -ne $overflow) { return $overflow }
    $tray = $desktop.FindFirst($TS::Children, (New-Object Windows.Automation.PropertyCondition($AE::ClassNameProperty, 'Shell_TrayWnd')))
    if ($null -eq $tray) { return $null }
    $all = $tray.FindAll($TS::Descendants, [Windows.Automation.Condition]::TrueCondition)
    for ($i = 0; $i -lt $all.Count; $i++) {
        $e = $all.Item($i)
        try {
            $c = $e.Current
            if ($c.AutomationId -eq 'SystemTrayIcon' -and $c.Name -match 'скрыт|hidden|ocult|masqu|ausblend|versteck|隐藏') {
                $e.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
                Start-Sleep -Milliseconds 850
                return Get-VisibleOverflow
            }
        } catch { }
    }
    return $null
}

function Find-JanMenu {
    $wins = $desktop.FindAll($TS::Children, (New-Object Windows.Automation.PropertyCondition($AE::ClassNameProperty, '#32768')))
    for ($i = 0; $i -lt $wins.Count; $i++) {
        $w = $wins.Item($i)
        try {
            $c = $w.Current
            $r = $c.BoundingRectangle
            if ($c.ProcessId -eq $JanPid -and $r.Width -gt 40 -and $r.Height -gt 20) { return $w }
        } catch { }
    }
    return $null
}

try {
    $overflow = Open-Overflow
    if ($null -eq $overflow) { throw 'tray overflow is not available' }
    $buttons = $overflow.FindAll($TS::Descendants, (New-Object Windows.Automation.PropertyCondition($AE::ControlTypeProperty, [Windows.Automation.ControlType]::Button)))
    # Jan 0.8.8 has an empty accessible name for its tray icon.  Try unnamed
    # icons first, then named ones, always confirming menu ownership by PID.
    $items = @()
    for ($i = 0; $i -lt $buttons.Count; $i++) {
        $b = $buttons.Item($i)
        try {
            if ($b.Current.AutomationId -eq 'NotifyItemIcon') { $items += $b }
        } catch { }
    }
    $ordered = @($items | Where-Object { $_.Current.Name -eq '' }) + @($items | Where-Object { $_.Current.Name -ne '' })
    foreach ($b in $ordered) {
        if ($b.Current.ClassName -ne 'SystemTray.NormalButton') { continue }
        $overflow = Open-Overflow
        if ($null -eq $overflow) { break }
        # Refresh the element after a flyout reopen; cached rectangles go stale.
        $currentButtons = $overflow.FindAll($TS::Descendants, (New-Object Windows.Automation.PropertyCondition($AE::ControlTypeProperty, [Windows.Automation.ControlType]::Button)))
        $fresh = @()
        for ($j = 0; $j -lt $currentButtons.Count; $j++) {
            $candidate = $currentButtons.Item($j)
            try {
                if ($candidate.Current.AutomationId -eq 'NotifyItemIcon' -and $candidate.Current.Name -eq $b.Current.Name) { $fresh += $candidate }
            } catch { }
        }
        foreach ($candidate in $fresh) {
            try {
                $rect = $candidate.Current.BoundingRectangle
                if ($rect.Width -lt 5 -or $rect.Height -lt 5) { continue }
                $x = [int]($rect.X + $rect.Width / 2)
                $y = [int]($rect.Y + $rect.Height / 2)
                [GuardTrayNative]::RightClick($x, $y)
                $menu = $null
                $until = (Get-Date).AddMilliseconds([Math]::Min(1000, $TimeoutMs))
                while ((Get-Date) -lt $until) {
                    Start-Sleep -Milliseconds 90
                    $menu = Find-JanMenu
                    if ($null -ne $menu) { break }
                }
                if ($null -ne $menu) {
                    $mr = $menu.Current.BoundingRectangle
                    # Last menu row is Quit (the first is Open Jan, separated by a rule).
                    $qx = [int]($mr.X + $mr.Width / 2)
                    $qy = [int]($mr.Y + $mr.Height - 14)
                    [GuardTrayNative]::LeftClick($qx, $qy)
                    $clicked = $true
                    $targetName = [string]$candidate.Current.Name
                    break
                }
                [GuardTrayNative]::Escape()
                Start-Sleep -Milliseconds 250
            } catch { }
        }
        if ($clicked) { break }
    }
    if (-not $clicked) { $errorText = 'Jan tray Quit menu was not found' }
} catch {
    $errorText = [string]$_.Exception.Message
} finally {
    try { [void][GuardTrayNative]::SetCursorPos($origin.X, $origin.Y) } catch { }
}

$result = @{ ok = $clicked; clicked = $clicked; error = $errorText; icon = $targetName; pid = $JanPid }
[Console]::Out.WriteLine(($result | ConvertTo-Json -Compress))
if ($clicked) { exit 0 } else { exit 1 }

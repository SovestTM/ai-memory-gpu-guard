param([string]$Version = '')

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
if (-not $Version) {
    $match = Select-String -Path (Join-Path $root 'ui\gpu_guard_ui.py') -Pattern '^APP_VERSION\s*=\s*"([^"]+)"' -Encoding utf8 | Select-Object -First 1
    if (-not $match) { throw 'APP_VERSION not found in ui/gpu_guard_ui.py' }
    $Version = $match.Matches[0].Groups[1].Value
}
$source = Join-Path $PSScriptRoot 'GPUGuardSetup.cs'
$text = [IO.File]::ReadAllText($source)
if ($text -notmatch ('SetupVersion\s*=\s*"' + [regex]::Escape($Version) + '"')) {
    throw "GPUGuardSetup.cs SetupVersion does not match APP_VERSION $Version"
}
$csc = @(
    'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe',
    'C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe'
) | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $csc) { throw 'csc.exe (.NET Framework 4.x) not found' }
$dist = Join-Path $root 'dist'
New-Item -ItemType Directory -Force -Path $dist | Out-Null
$icon = Join-Path $root 'ui\assets\app.ico'
$manifest = Join-Path $PSScriptRoot 'app.manifest'
$out = Join-Path $dist ("GPUGuard-Setup-{0}.exe" -f $Version)
$args = @(
    '/nologo',
    '/target:winexe',
    '/optimize+',
    '/platform:anycpu',
    ('/win32icon:' + $icon),
    ('/win32manifest:' + $manifest),
    ('/out:' + $out),
    '/r:System.dll',
    '/r:System.Core.dll',
    '/r:System.Drawing.dll',
    '/r:System.Windows.Forms.dll',
    $source
)
& $csc @args
if ($LASTEXITCODE -ne 0) { throw "Compilation failed: exit code $LASTEXITCODE" }
$hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $out).Hash.ToLowerInvariant()
Write-Output "Built: $out"
Write-Output "SHA256: $hash"
Write-Output "Bytes: $((Get-Item -LiteralPath $out).Length)"

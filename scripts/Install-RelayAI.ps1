[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$CodexExe,
    [Parameter(Mandatory)][string]$AntigravityExe,
    [Parameter(Mandatory)][string]$PythonExe,
    [string]$GitExe,
    [switch]$AddUserPath,
    [switch]$InstallAgyAgents,
    [switch]$MigrateLegacy,
    [switch]$RegisterJetBrainsAcp
)

$ErrorActionPreference = 'Stop'
$repoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$installRoot = [IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'RelayAIStudio'))

function Get-Executable([string]$Path) {
    if (-not [IO.Path]::IsPathRooted($Path)) { throw 'Use absolute executable paths.' }
    $item = Get-Item -LiteralPath $Path
    if ($item.PSIsContainer -or $item.Extension -ine '.exe') { throw 'Expected a native executable.' }
    return $item.FullName
}

$CodexExe = Get-Executable $CodexExe
$AntigravityExe = Get-Executable $AntigravityExe
$PythonExe = Get-Executable $PythonExe
if (-not $GitExe) {
    $gitCommand = Get-Command git.exe -CommandType Application -ErrorAction SilentlyContinue
    if ($gitCommand) { $GitExe = $gitCommand.Source }
}
if ($GitExe) { $GitExe = Get-Executable $GitExe }

& $PythonExe -I -c "import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)"
if ($LASTEXITCODE) { throw 'Python 3.11 or later is required.' }

$bin = Join-Path $installRoot 'bin'
$runtime = Join-Path $installRoot 'runtime'
$srcDest = Join-Path $installRoot 'src\relay_ai_studio'
$uiDest = Join-Path $installRoot 'studio_ui'
$null = New-Item -ItemType Directory -Path $bin, $runtime, $srcDest, $uiDest -Force

Copy-Item -Path (Join-Path $repoRoot 'src\relay_ai_studio\*') -Destination $srcDest -Recurse -Force
Copy-Item -Path (Join-Path $repoRoot 'src\relay_ai_studio\studio_ui\*') -Destination $uiDest -Recurse -Force
Copy-Item -Path (Join-Path $repoRoot 'config\agents\*') -Destination $installRoot -Force

$utf8 = New-Object Text.UTF8Encoding($false)
[IO.File]::WriteAllText((Join-Path $installRoot 'python-path.txt'), $PythonExe, $utf8)

if ($MigrateLegacy) {
    $env:PYTHONPATH = Join-Path $installRoot 'src'
    & $PythonExe -B -c "from relay_ai_studio.migration import migrate_legacy_data; import json; print(json.dumps(migrate_legacy_data()))"
}

$configFile = Join-Path $installRoot 'config.json'
if (-not (Test-Path -LiteralPath $configFile)) {
    $config = [ordered]@{
        paths = @{ codex = $CodexExe; agy = $AntigravityExe }
        git_path = $GitExe
        max_invocations = 6
        timeout_seconds = 240
        quota_cache_seconds = 300
        weekly_reserve_percent = 15
        routing = @{}
        manual_quotas = @{}
    }
    [IO.File]::WriteAllText($configFile, ($config | ConvertTo-Json -Depth 12) + "`n", $utf8)
}

$launcherSource = Join-Path $PSScriptRoot 'launcher\RelayLauncher.cs'
$relayExe = Join-Path $bin 'relay-ai.exe'
$legacyAliasExe = Join-Path $bin 'ai-work.exe'
$pending = Join-Path $bin ('relay-ai-' + [Guid]::NewGuid().ToString('N') + '.exe')
try {
    Add-Type -OutputAssembly $pending -OutputType ConsoleApplication -Path $launcherSource
    if (Test-Path -LiteralPath $relayExe) {
        [IO.File]::Replace($pending, $relayExe, (Join-Path $runtime 'launcher-previous.exe'))
    } else {
        [IO.File]::Move($pending, $relayExe)
    }
    Copy-Item -LiteralPath $relayExe -Destination $legacyAliasExe -Force
} finally {
    if (Test-Path -LiteralPath $pending) { Remove-Item -LiteralPath $pending }
}

if ($InstallAgyAgents) {
    $agentsDir = Join-Path $HOME '.gemini\config\agents'
    $null = New-Item -ItemType Directory -Path $agentsDir -Force
    foreach ($name in @('relay-observer.md', 'relay-editor.md')) {
        Copy-Item -LiteralPath (Join-Path $installRoot $name) -Destination (Join-Path $agentsDir $name) -Force
    }
}

if ($RegisterJetBrainsAcp) {
    $env:PYTHONPATH = Join-Path $installRoot 'src'
    & $PythonExe -B -c "from pathlib import Path; from relay_ai_studio.migration import migrate_jetbrains_acp_config; print(migrate_jetbrains_acp_config(Path.home() / '.jetbrains' / 'acp.json', r'$relayExe'))"
}

if ($AddUserPath) {
    $before = [Environment]::GetEnvironmentVariable('Path', 'User')
    $parts = @($before -split ';' | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
    $exists = @($parts | Where-Object {
        [Environment]::ExpandEnvironmentVariables($_.Trim().Trim('"')).TrimEnd('\') -ieq $bin
    }).Count -gt 0
    if (-not $exists) {
        $backup = Join-Path $runtime 'user-path-before.txt'
        if (-not (Test-Path -LiteralPath $backup)) {
            [IO.File]::WriteAllText($backup, [string]$before, $utf8)
        }
        $legacyBin = [IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'RzaAI\bin'))
        $reordered = New-Object System.Collections.Generic.List[string]
        $inserted = $false
        foreach ($entry in $parts) {
            $expanded = [Environment]::ExpandEnvironmentVariables($entry.Trim().Trim('"')).TrimEnd('\')
            if (-not $inserted -and $expanded -ieq $legacyBin) {
                $reordered.Add($bin)
                $inserted = $true
            }
            $reordered.Add($entry)
        }
        if (-not $inserted) { $reordered.Add($bin) }
        $after = ($reordered -join ';')
        [Environment]::SetEnvironmentVariable('Path', $after, 'User')
        [IO.File]::WriteAllText((Join-Path $runtime 'user-path-added'), $bin, $utf8)
    }
}

Write-Output "Installed Relay AI Studio at $installRoot (CLI: relay-ai, alias: ai-work)"

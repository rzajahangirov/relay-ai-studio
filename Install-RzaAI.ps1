[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$CodexExe,
    [Parameter(Mandatory)][string]$AntigravityExe,
    [Parameter(Mandatory)][string]$PythonExe,
    [string]$GitExe,
    [switch]$AddUserPath,
    [switch]$InstallAgyAgents
)

$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath($PSScriptRoot)
$expected = [IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'RzaAI'))
if ($root -ine $expected) { throw "Run this installer from $expected." }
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
foreach ($exe in @($CodexExe, $AntigravityExe)) {
    $null = & $exe --version
    if ($LASTEXITCODE) { throw 'Provider version check failed.' }
}

$bin = Join-Path $root 'bin'
$null = New-Item -ItemType Directory -Path $bin -Force
$runtime = Join-Path $root 'runtime'
$null = New-Item -ItemType Directory -Path $runtime -Force
$utf8 = New-Object Text.UTF8Encoding($false)
$configFile = Join-Path $root 'config.json'
if (Test-Path -LiteralPath $configFile) {
    $config = Get-Content -Raw -LiteralPath $configFile | ConvertFrom-Json
    if ($config.paths.codex -ine $CodexExe -or $config.paths.agy -ine $AntigravityExe -or
        $config.git_path -ine $GitExe -or -not $config.PSObject.Properties['git_path']) {
        $backup = Join-Path $runtime ('config-' + [Guid]::NewGuid().ToString('N') + '.json')
        Copy-Item -LiteralPath $configFile -Destination $backup
        $config.paths.codex = $CodexExe
        $config.paths.agy = $AntigravityExe
        $config | Add-Member -NotePropertyName git_path -NotePropertyValue $GitExe -Force
        [IO.File]::WriteAllText($configFile, ($config | ConvertTo-Json -Depth 12), $utf8)
    }
} else {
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
    [IO.File]::WriteAllText($configFile, ($config | ConvertTo-Json -Depth 12), $utf8)
}
[IO.File]::WriteAllText((Join-Path $root 'python-path.txt'), $PythonExe, $utf8)

$launcher = Join-Path $bin 'ai-work.exe'
$launcherSource = Join-Path $root 'Launcher.cs'
$launcherHash = (Get-FileHash -LiteralPath $launcherSource).Hash
$launcherStamp = Join-Path $runtime 'launcher-source.sha256'
$installedHash = if (Test-Path -LiteralPath $launcherStamp) {
    [IO.File]::ReadAllText($launcherStamp).Trim()
} else { '' }
if (-not (Test-Path -LiteralPath $launcher) -or $installedHash -ne $launcherHash) {
    $pending = Join-Path $bin ('ai-work-' + [Guid]::NewGuid().ToString('N') + '.exe')
    try {
        Add-Type -OutputAssembly $pending -OutputType ConsoleApplication -Path $launcherSource
        if (Test-Path -LiteralPath $launcher) {
            [IO.File]::Replace($pending, $launcher, (Join-Path $runtime 'launcher-previous.exe'))
        } else {
            [IO.File]::Move($pending, $launcher)
        }
        [IO.File]::WriteAllText($launcherStamp, $launcherHash, $utf8)
    } finally {
        if (Test-Path -LiteralPath $pending) { Remove-Item -LiteralPath $pending }
    }
}

if ($InstallAgyAgents) {
    $agents = Join-Path $HOME '.gemini\config\agents'
    $names = @('rzaai-observer.md', 'rzaai-editor.md')
    foreach ($name in $names) {
        $destination = Join-Path $agents $name
        if ((Test-Path -LiteralPath $destination) -and
            (Get-FileHash -LiteralPath $destination).Hash -ne (Get-FileHash -LiteralPath (Join-Path $root $name)).Hash) {
            throw "Agent name conflict at $destination. Existing file was preserved."
        }
    }
    $null = New-Item -ItemType Directory -Path $agents -Force
    foreach ($name in $names) {
        $destination = Join-Path $agents $name
        if (-not (Test-Path -LiteralPath $destination)) {
            Copy-Item -LiteralPath (Join-Path $root $name) -Destination $destination
        }
    }
}

if ($AddUserPath) {
    $before = [Environment]::GetEnvironmentVariable('Path', 'User')
    $exists = @($before -split ';' | Where-Object {
        [Environment]::ExpandEnvironmentVariables($_.Trim().Trim('"')).TrimEnd('\') -ieq $bin
    }).Count -gt 0
    if (-not $exists) {
        $backup = Join-Path $runtime 'user-path-before.txt'
        if (-not (Test-Path -LiteralPath $backup)) {
            [IO.File]::WriteAllText($backup, [string]$before, $utf8)
        }
        $after = if ([string]::IsNullOrEmpty($before)) { $bin } else { $before.TrimEnd(';') + ';' + $bin }
        [Environment]::SetEnvironmentVariable('Path', $after, 'User')
        [IO.File]::WriteAllText((Join-Path $runtime 'user-path-added'), $bin, $utf8)
    }
    if (($env:Path -split ';') -inotcontains $bin) { $env:Path += ';' + $bin }
}
Write-Output "Installed Rza AI Orchestrator at $root"

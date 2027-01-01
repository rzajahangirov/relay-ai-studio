[CmdletBinding(SupportsShouldProcess)]
param()

$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'RelayAIStudio'))
if (-not (Test-Path -LiteralPath $root)) {
    Write-Output "Relay AI Studio is not installed at $root."
    return
}
$bin = Join-Path $root 'bin'
$runtime = Join-Path $root 'runtime'
$projects = Join-Path $runtime 'projects'
if (Test-Path -LiteralPath $projects) {
    foreach ($project in Get-ChildItem -LiteralPath $projects -Directory) {
        $lock = Join-Path $project.FullName 'task.lock'
        if (Test-Path -LiteralPath $lock) {
            try {
                $stream = [IO.File]::Open($lock, 'Open', 'ReadWrite', 'None')
                $stream.Dispose()
            } catch { throw 'Stop active Relay AI Studio tasks before uninstalling.' }
        }
    }
}
$marker = Join-Path $runtime 'user-path-added'
if ((Test-Path -LiteralPath $marker) -and $PSCmdlet.ShouldProcess('User PATH', 'Remove RelayAIStudio launcher directory')) {
    $current = [Environment]::GetEnvironmentVariable('Path', 'User')
    $parts = $current -split ';' | Where-Object { $_.Trim().TrimEnd('\') -ine $bin }
    [Environment]::SetEnvironmentVariable('Path', ($parts -join ';'), 'User')
    Remove-Item -LiteralPath $marker
}
foreach ($name in @('relay-observer.md', 'relay-editor.md')) {
    $deployed = Join-Path $HOME ('.gemini\config\agents\' + $name)
    if ((Test-Path -LiteralPath $deployed) -and $PSCmdlet.ShouldProcess($deployed, 'Remove Relay agent definition')) {
        Remove-Item -LiteralPath $deployed
    }
}
foreach ($exeName in @('relay-ai.exe', 'ai-work.exe')) {
    $launcher = Join-Path $bin $exeName
    if ((Test-Path -LiteralPath $launcher) -and $PSCmdlet.ShouldProcess($launcher, 'Remove launcher')) {
        Remove-Item -LiteralPath $launcher
    }
}
$acpJson = Join-Path $HOME '.jetbrains\acp.json'
if ((Test-Path -LiteralPath $acpJson) -and $PSCmdlet.ShouldProcess($acpJson, 'Remove Relay AI Studio entry from JetBrains acp.json')) {
    try {
        $acpData = Get-Content -Raw -LiteralPath $acpJson | ConvertFrom-Json
        if ($acpData.agent_servers -and $acpData.agent_servers.PSObject.Properties['Relay AI Studio']) {
            $acpData.agent_servers.PSObject.Properties.Remove('Relay AI Studio')
            $utf8 = New-Object Text.UTF8Encoding($false)
            [IO.File]::WriteAllText($acpJson, ($acpData | ConvertTo-Json -Depth 10) + "`n", $utf8)
        }
    } catch {}
}
if (-not $WhatIfPreference) {
    Write-Output "Relay AI Studio launchers uninstalled. User sessions, memory, config, and checkpoints are preserved at $root."
}

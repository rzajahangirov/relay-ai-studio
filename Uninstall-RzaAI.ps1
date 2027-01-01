[CmdletBinding(SupportsShouldProcess)]
param()

$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath($PSScriptRoot)
$expected = [IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'RzaAI'))
if ($root -ine $expected) { throw "Run from $expected." }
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
            } catch { throw 'Stop active RzaAI tasks before uninstalling.' }
        }
    }
}
$marker = Join-Path $runtime 'user-path-added'
if ((Test-Path -LiteralPath $marker) -and $PSCmdlet.ShouldProcess('User PATH', 'Remove RzaAI launcher directory')) {
    $current = [Environment]::GetEnvironmentVariable('Path', 'User')
    $parts = $current -split ';' | Where-Object { $_.Trim().TrimEnd('\') -ine $bin }
    [Environment]::SetEnvironmentVariable('Path', ($parts -join ';'), 'User')
    $env:Path = (($env:Path -split ';') | Where-Object { $_.Trim().TrimEnd('\') -ine $bin }) -join ';'
    Remove-Item -LiteralPath $marker
}
foreach ($name in @('rzaai-observer.md','rzaai-editor.md')) {
    $ours = Join-Path $root $name
    $deployed = Join-Path $HOME ('.gemini\config\agents\' + $name)
    if ((Test-Path -LiteralPath $deployed) -and (Test-Path -LiteralPath $ours) -and
        (Get-FileHash -LiteralPath $ours).Hash -eq (Get-FileHash -LiteralPath $deployed).Hash -and
        $PSCmdlet.ShouldProcess($deployed, 'Remove RzaAI agent definition')) {
        Remove-Item -LiteralPath $deployed
    }
}
$launcher = Join-Path $bin 'ai-work.exe'
if ((Test-Path -LiteralPath $launcher) -and $PSCmdlet.ShouldProcess($launcher, 'Remove launcher')) {
    Remove-Item -LiteralPath $launcher
}
$ijPlugin = Join-Path $env:APPDATA 'JetBrains\IntelliJIdea2025.3\plugins\rza-ai-studio'
if ((Test-Path -LiteralPath $ijPlugin) -and $PSCmdlet.ShouldProcess($ijPlugin, 'Remove IntelliJ Rza AI Studio plugin')) {
    Remove-Item -LiteralPath $ijPlugin -Recurse -Force
}
$acpJson = Join-Path $HOME '.jetbrains\acp.json'
if ((Test-Path -LiteralPath $acpJson) -and $PSCmdlet.ShouldProcess($acpJson, 'Remove Rza AI Orchestrator entry from JetBrains acp.json')) {
    try {
        $acpData = Get-Content -Raw -LiteralPath $acpJson | ConvertFrom-Json
        if ($acpData.agent_servers -and $acpData.agent_servers.PSObject.Properties['Rza AI Orchestrator']) {
            $acpData.agent_servers.PSObject.Properties.Remove('Rza AI Orchestrator')
            $utf8 = New-Object Text.UTF8Encoding($false)
            [IO.File]::WriteAllText($acpJson, ($acpData | ConvertTo-Json -Depth 10) + "`n", $utf8)
        }
    } catch {}
}
$agyIdeCli = Join-Path $env:LOCALAPPDATA 'Programs\Antigravity IDE\bin\antigravity-ide.cmd'
if ((Test-Path -LiteralPath $agyIdeCli) -and $PSCmdlet.ShouldProcess('Antigravity IDE', 'Uninstall rza-ai.rza-ai-studio extension')) {
    try { & $agyIdeCli --uninstall-extension rza-ai.rza-ai-studio | Out-Null } catch {}
}
if (-not $WhatIfPreference) {
    Write-Output "Launcher and Studio IDE integrations uninstalled. Local files, sessions, and checkpoints are retained at $root."
}

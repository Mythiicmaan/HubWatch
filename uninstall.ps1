<#
.SYNOPSIS
    Removes the per-user HubWatch install. Use -WhatIf to preview, -KeepData to keep your data.

.DESCRIPTION
    In order:
      1. Stops HubWatch (hubwatch stop, then the scheduled task, then any leftover HubWatch
         python processes started from HubWatch's own venv).
      2. Unregisters the "HubWatch" Task Scheduler task.
      3. Removes the Startup-folder launcher (only exists if install fell back to it).
      4. Removes %LOCALAPPDATA%\HubWatch\bin from your user PATH.
      5. Removes any Windows Firewall rules named "HubWatch*". HubWatch never creates any; this is
         only a safety net. Removing rules needs admin, so if one exists it prints the command.
      6. Deletes %LOCALAPPDATA%\HubWatch\runtime and \bin, and, unless -KeepData, the whole
         %LOCALAPPDATA%\HubWatch folder (config.toml, apps.toml, logs).
      7. Prints the `tailscale serve ... off` command for you to run if you set up phone access.

    The shared keyring entry (service "homeapps-smtp") is never touched: other apps may use it.

.PARAMETER KeepData
    Keep config.toml, apps.toml and logs\ so a later install picks them up again.

.EXAMPLE
    .\uninstall.ps1 -WhatIf
    .\uninstall.ps1 -KeepData
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [switch]$KeepData
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is not set.' }
$TaskName        = 'HubWatch'
$DataRoot        = Join-Path $env:LOCALAPPDATA 'HubWatch'
$Runtime         = Join-Path $DataRoot 'runtime'
$Venv            = Join-Path $Runtime 'venv'
$BinDir          = Join-Path $DataRoot 'bin'
$BinDirRaw       = '%LOCALAPPDATA%\HubWatch\bin'
$VenvPython      = Join-Path $Venv 'Scripts\python.exe'
$ConfigFile      = Join-Path $DataRoot 'config.toml'
$StartupLauncher = Join-Path ([Environment]::GetFolderPath('Startup')) 'HubWatch.cmd'

function Write-Step([string]$Message) { Write-Host "==> $Message" -ForegroundColor Cyan }

# Read the status port before any files go away (for the tailscale hint at the end).
$statusPort = 8712
if (Test-Path -LiteralPath $ConfigFile) {
    $m = [regex]::Match((Get-Content -LiteralPath $ConfigFile -Raw), '(?ms)^\[status_page\][^\[]*?^\s*port\s*=\s*(\d+)')
    if ($m.Success) { $statusPort = [int]$m.Groups[1].Value }
}

# ---------------------------------------------------------------- 1-2. stop + unregister
Write-Step 'Stopping HubWatch'
if (Test-Path -LiteralPath $VenvPython) {
    if ($PSCmdlet.ShouldProcess('HubWatch service', 'Stop (hubwatch stop)')) {
        & $VenvPython -m hubwatch stop --timeout 20
    }
}
$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($task) {
    if ($PSCmdlet.ShouldProcess("Task Scheduler task '$TaskName'", 'Stop and unregister')) {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    }
}
$leftovers = @(Get-CimInstance Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($Venv, [StringComparison]::OrdinalIgnoreCase) })
foreach ($p in $leftovers) {
    if ($PSCmdlet.ShouldProcess("PID $($p.ProcessId)", 'Stop leftover HubWatch process')) {
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    }
}

# ---------------------------------------------------------------- 3. startup entry
if (Test-Path -LiteralPath $StartupLauncher) {
    if ($PSCmdlet.ShouldProcess($StartupLauncher, 'Remove Startup-folder launcher')) {
        Remove-Item -LiteralPath $StartupLauncher -Force
    }
}

# ---------------------------------------------------------------- 4. PATH shim
$key = Get-Item -LiteralPath 'HKCU:\Environment'
$rawPath = [string]$key.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
$entries = @($rawPath -split ';' | Where-Object { $_ })
$kept = @($entries | Where-Object {
    -not ($_ -ieq $BinDirRaw -or [Environment]::ExpandEnvironmentVariables($_).TrimEnd('\') -ieq $BinDir)
})
if ($kept.Count -ne $entries.Count) {
    if ($PSCmdlet.ShouldProcess('user PATH', "Remove $BinDirRaw")) {
        New-ItemProperty -LiteralPath 'HKCU:\Environment' -Name 'Path' -Value ($kept -join ';') -PropertyType ExpandString -Force | Out-Null
        [Environment]::SetEnvironmentVariable('HUBWATCH_PATH_REFRESH', '1', 'User')
        [Environment]::SetEnvironmentVariable('HUBWATCH_PATH_REFRESH', $null, 'User')
    }
}

# ---------------------------------------------------------------- 5. firewall rules (safety net)
$rules = @(Get-NetFirewallRule -DisplayName 'HubWatch*' -ErrorAction SilentlyContinue)
if ($rules.Count -gt 0) {
    if ($PSCmdlet.ShouldProcess('Windows Firewall', "Remove $($rules.Count) rule(s) named HubWatch*")) {
        try {
            $rules | Remove-NetFirewallRule -ErrorAction Stop
        } catch {
            Write-Warning 'Removing firewall rules needs admin. In an elevated PowerShell, run:'
            Write-Warning "    Get-NetFirewallRule -DisplayName 'HubWatch*' | Remove-NetFirewallRule"
        }
    }
}

# ---------------------------------------------------------------- 6. files
Write-Step 'Removing files'
foreach ($dir in @($Runtime, $BinDir)) {
    if (Test-Path -LiteralPath $dir) {
        if ($PSCmdlet.ShouldProcess($dir, 'Delete folder')) { Remove-Item -LiteralPath $dir -Recurse -Force }
    }
}
if ($KeepData) {
    Write-Host "  Kept your data in $DataRoot (config.toml, apps.toml, logs)."
} elseif (Test-Path -LiteralPath $DataRoot) {
    if ($PSCmdlet.ShouldProcess($DataRoot, 'Delete app data (config.toml, apps.toml, logs)')) {
        Remove-Item -LiteralPath $DataRoot -Recurse -Force
    }
}

# ---------------------------------------------------------------- 7. what only you can undo
Write-Host ''
Write-Step 'Done. Things this script does not touch:'
Write-Host '  * Phone access: if you exposed the status page with tailscale serve, turn it off yourself:'
Write-Host "        tailscale serve --https=$statusPort off"
Write-Host "    (repeat the same flags you used to turn it on; 'tailscale serve reset' clears ALL serve config)."
Write-Host "  * The keyring entry for service 'homeapps-smtp' is shared with other apps and was left in place."

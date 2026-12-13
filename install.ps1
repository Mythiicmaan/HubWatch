<#
.SYNOPSIS
    Per-user install of HubWatch. Never needs (and refuses) admin rights.

.DESCRIPTION
    What it does, in order:
      1. Checks that this is a normal (non-elevated) PowerShell and that `py -3.14` works.
      2. Stops a running HubWatch (if any) so files can be replaced.
      3. Creates a virtual environment in %LOCALAPPDATA%\HubWatch\runtime\venv and installs the
         pinned packages from requirements.txt (wheels only).
      4. Copies the hubwatch package to %LOCALAPPDATA%\HubWatch\runtime\app, so the repo can be
         moved or deleted afterwards.
      5. Writes the `hubwatch` command shim to %LOCALAPPDATA%\HubWatch\bin and adds that folder to
         your *user* PATH.
      6. Creates config.toml and apps.toml if they are missing (existing files are kept).
      7. Registers a per-user Task Scheduler task "HubWatch" that starts at YOUR logon (not at boot),
         with: do not start a new instance if one is running (IgnoreNew), restart on failure
         3 times at 1-minute intervals, no execution time limit, limited (non-admin) rights.
         If registration is refused, falls back to a launcher in your Startup folder.

    Use -WhatIf to see every change without making it.

.PARAMETER StartNow
    Also start HubWatch right away instead of waiting for the next logon.

.PARAMETER PythonVersion
    Version passed to the py launcher (default 3.14).

.EXAMPLE
    .\install.ps1 -WhatIf
    .\install.ps1 -StartNow
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [switch]$StartNow,
    [string]$PythonVersion = '3.14'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# ---------------------------------------------------------------- paths (all resolved at runtime)
if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is not set; cannot work out where to install.' }
$TaskName      = 'HubWatch'
$RepoRoot      = $PSScriptRoot
$DataRoot      = Join-Path $env:LOCALAPPDATA 'HubWatch'
$Runtime       = Join-Path $DataRoot 'runtime'
$Venv          = Join-Path $Runtime 'venv'
$AppDir        = Join-Path $Runtime 'app'
$BinDir        = Join-Path $DataRoot 'bin'
$BinDirRaw     = '%LOCALAPPDATA%\HubWatch\bin'   # stored unexpanded in PATH
$Shim          = Join-Path $BinDir 'hubwatch.cmd'
$VenvPython    = Join-Path $Venv 'Scripts\python.exe'
$VenvPythonW   = Join-Path $Venv 'Scripts\pythonw.exe'
$StartupLauncher = Join-Path ([Environment]::GetFolderPath('Startup')) 'HubWatch.cmd'
$Utf8NoBom     = New-Object System.Text.UTF8Encoding($false)

function Write-Step([string]$Message) { Write-Host "==> $Message" -ForegroundColor Cyan }

function Get-UserPathRaw {
    $key = Get-Item -LiteralPath 'HKCU:\Environment'
    return [string]$key.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
}

function Set-UserPathRaw([string]$Value) {
    New-ItemProperty -LiteralPath 'HKCU:\Environment' -Name 'Path' -Value $Value -PropertyType ExpandString -Force | Out-Null
    # Setting any user variable broadcasts WM_SETTINGCHANGE, so new terminals pick up PATH.
    [Environment]::SetEnvironmentVariable('HUBWATCH_PATH_REFRESH', '1', 'User')
    [Environment]::SetEnvironmentVariable('HUBWATCH_PATH_REFRESH', $null, 'User')
}

# ---------------------------------------------------------------- 1. preflight
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'This PowerShell is elevated. Run install.ps1 from a normal PowerShell window: HubWatch installs per-user and never needs admin.'
}
if (-not (Test-Path -LiteralPath (Join-Path $RepoRoot 'hubwatch\__init__.py'))) {
    throw 'Run install.ps1 from the HubWatch repo folder (the hubwatch\ package was not found next to it).'
}

Write-Step "Checking Python $PythonVersion via the py launcher"
if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
    throw 'The Python launcher "py" was not found. Install Python 3.14 (per-user) from python.org first.'
}
& py "-$PythonVersion" -c "import sys; print('Python', sys.version.split()[0])"
if ($LASTEXITCODE -ne 0) { throw "py -$PythonVersion failed. Is Python $PythonVersion installed?" }

# ---------------------------------------------------------------- 2. stop a running copy
if (Test-Path -LiteralPath $VenvPython) {
    if ($PSCmdlet.ShouldProcess('HubWatch service', 'Stop it (hubwatch stop) before updating files')) {
        & $VenvPython -m hubwatch stop --timeout 20
    }
}

# ---------------------------------------------------------------- 3. venv + pinned packages
if (-not (Test-Path -LiteralPath $VenvPython)) {
    if ($PSCmdlet.ShouldProcess($Venv, 'Create Python virtual environment')) {
        New-Item -ItemType Directory -Path $Runtime -Force | Out-Null
        & py "-$PythonVersion" -m venv $Venv
        if ($LASTEXITCODE -ne 0) { throw 'Creating the virtual environment failed.' }
    }
}
if ($PSCmdlet.ShouldProcess($Venv, 'Install pinned packages from requirements.txt (wheels only)')) {
    & $VenvPython -m pip install --disable-pip-version-check --require-virtualenv --only-binary ':all:' -r (Join-Path $RepoRoot 'requirements.txt')
    if ($LASTEXITCODE -ne 0) { throw 'pip install failed (see the output above).' }
}

# ---------------------------------------------------------------- 4. app code
if ($PSCmdlet.ShouldProcess($AppDir, 'Copy the hubwatch package')) {
    if (Test-Path -LiteralPath $AppDir) { Remove-Item -LiteralPath $AppDir -Recurse -Force }
    New-Item -ItemType Directory -Path $AppDir -Force | Out-Null
    Copy-Item -LiteralPath (Join-Path $RepoRoot 'hubwatch') -Destination $AppDir -Recurse -Force
    Get-ChildItem -LiteralPath (Join-Path $AppDir 'hubwatch') -Recurse -Directory -Filter '__pycache__' |
        Remove-Item -Recurse -Force
    $pth = Join-Path $Venv 'Lib\site-packages\hubwatch_app.pth'
    [IO.File]::WriteAllText($pth, $AppDir + "`r`n", $Utf8NoBom)
}

# ---------------------------------------------------------------- 5. `hubwatch` command on PATH
if ($PSCmdlet.ShouldProcess($Shim, 'Write the hubwatch command shim')) {
    New-Item -ItemType Directory -Path $BinDir -Force | Out-Null
    $shimText = "@echo off`r`n""%LOCALAPPDATA%\HubWatch\runtime\venv\Scripts\python.exe"" -m hubwatch %*`r`n"
    [IO.File]::WriteAllText($Shim, $shimText, [Text.Encoding]::ASCII)
}
$rawPath = Get-UserPathRaw
$entries = @($rawPath -split ';' | Where-Object { $_ })
$present = $entries | Where-Object {
    $_ -ieq $BinDirRaw -or [Environment]::ExpandEnvironmentVariables($_).TrimEnd('\') -ieq $BinDir
}
if (-not $present) {
    if ($PSCmdlet.ShouldProcess('user PATH', "Add $BinDirRaw")) {
        Set-UserPathRaw ((@($entries) + $BinDirRaw) -join ';')
    }
}

# ---------------------------------------------------------------- 6. config + registry
if ($PSCmdlet.ShouldProcess($DataRoot, 'Create config.toml and apps.toml if missing')) {
    & $VenvPython -m hubwatch init
    if ($LASTEXITCODE -ne 0) { throw 'hubwatch init failed.' }
}

# ---------------------------------------------------------------- 7. start at logon
$taskUser = "$env:USERDOMAIN\$env:USERNAME"
$action = New-ScheduledTaskAction -Execute $VenvPythonW -Argument '-m hubwatch serve --quiet' -WorkingDirectory $DataRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $taskUser
$taskPrincipal = New-ScheduledTaskPrincipal -UserId $taskUser -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet `
    -MultipleInstances IgnoreNew `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable

$mode = 'none'
if ($PSCmdlet.ShouldProcess("Task Scheduler task '$TaskName'", 'Register per-user logon task')) {
    try {
        Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $taskPrincipal `
            -Settings $settings -Description 'HubWatch port registry and health watchdog (per-user, starts at logon).' `
            -Force | Out-Null
        $mode = 'task'
        if (Test-Path -LiteralPath $StartupLauncher) { Remove-Item -LiteralPath $StartupLauncher -Force }
    } catch {
        Write-Warning "Could not register the logon task: $($_.Exception.Message)"
        Write-Warning 'Falling back to a Startup-folder launcher (starts at logon; no automatic restart on failure).'
        $launcher = "@echo off`r`nstart """" ""%LOCALAPPDATA%\HubWatch\runtime\venv\Scripts\pythonw.exe"" -m hubwatch serve --quiet`r`n"
        [IO.File]::WriteAllText($StartupLauncher, $launcher, [Text.Encoding]::ASCII)
        $mode = 'startup'
    }
}

if ($StartNow) {
    if ($PSCmdlet.ShouldProcess('HubWatch', 'Start now')) {
        if ($mode -eq 'task') {
            Start-ScheduledTask -TaskName $TaskName
        } else {
            Start-Process -FilePath $VenvPythonW -ArgumentList @('-m', 'hubwatch', 'serve', '--quiet') -WorkingDirectory $DataRoot
        }
    }
}

# ---------------------------------------------------------------- summary
Write-Host ''
Write-Step 'Done'
Write-Host "  Data and config : $DataRoot"
Write-Host "  Command         : hubwatch   (open a NEW terminal so PATH is refreshed)"
switch ($mode) {
    'task'    { Write-Host "  Auto-start      : Task Scheduler task '$TaskName' at your logon" }
    'startup' { Write-Host "  Auto-start      : Startup folder launcher ($StartupLauncher)" }
    default   { Write-Host '  Auto-start      : not changed (-WhatIf)' }
}
Write-Host '  Status page     : http://127.0.0.1:8712/  (or the port in config.toml)'
if (-not $StartNow -and $mode -eq 'task') {
    Write-Host "  Not started yet : it starts at your next logon, or now with: Start-ScheduledTask -TaskName $TaskName"
}
Write-Host ''
Write-Host 'Next: follow HUMAN-STEPS in README.md (email password, sample apps, your own apps, phone access).'

# OPTIONAL upgrade: give the collector's auto-start LOGGED-OFF survival. RUN ELEVATED.
#
# CONTEXT: as of 2026-07-06 the collector already auto-restarts via the
# non-elevated task "SPORT BET livecollect autostart" (Interactive logon: runs
# the collector directly, restart-on-failure, at-logon trigger). That covers
# crashes and reboots-with-login. The old spawn-based "SPORT BET livecollect
# watchdog" was verified broken (its S4U/session-0 spawn never survived) and has
# been DISABLED. See docs/status/live_hedge_handoff.md.
#
# The ONE thing the interactive task cannot do is run while NO user is logged on
# (pure headless / logged-off). This script upgrades the SAME autostart task to
# an S4U principal (which runs without a logged-on session) plus an at-startup
# trigger. S4U/session-0 may or may not sustain anaconda-python, so the script
# SELF-TESTS (confirms a fresh live_probe.sqlite3 row) and FALLS BACK to the
# working Interactive config if S4U cannot collect - so it can only improve or
# no-op, never break the existing auto-restart. Only run this if you need
# collection while logged off; otherwise the interactive task is enough.
#
# ISOLATION unchanged: the collector is read-only, writes only live_probe.sqlite3,
# and never touches the poller or odds.sqlite3.

$ErrorActionPreference = "Stop"
$repo   = "$env:USERPROFILE\Documents\SPORT BET"
$python = "$env:USERPROFILE\anaconda3\python.exe"
$task   = "SPORT BET livecollect autostart"
$db     = "$repo\live_probe.sqlite3"

function Assert-Elevated {
    $id = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
    if (-not $id.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw "This script must be run from an ELEVATED PowerShell (Run as administrator)."
    }
}

function Get-Collector { Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
    Where-Object { $_.CommandLine -match 'livecollect\.py' } }

function Stop-Collector {
    Get-Collector | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 2
}

function Latest-Row {
    # newest live_obs ts_utc, or empty string; read-only
    & $python -c "import sqlite3;print(sqlite3.connect(r'$db').execute('select max(ts_utc) from live_obs').fetchone()[0] or '')" 2>$null
}

function Register-Direct([string]$logonType) {
    $args = "livecollect.py collect --db `"$db`" --config `"$repo\livecollect_config.json`" --sports `"$repo\sports.json`""
    $action  = New-ScheduledTaskAction -Execute $python -Argument $args -WorkingDirectory $repo
    $principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType $logonType -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
        -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
    $t1 = New-ScheduledTaskTrigger -AtStartup
    $t2 = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
    Register-ScheduledTask -TaskName $task -Action $action -Principal $principal `
        -Settings $settings -Trigger @($t1, $t2) -Force | Out-Null
}

function Test-Collecting {
    # start the task, wait, return $true if a collector is running AND a fresh row landed
    $baseline = Latest-Row
    Start-ScheduledTask -TaskName $task
    for ($i = 0; $i -lt 8; $i++) {
        Start-Sleep -Seconds 6
        $up = [bool](Get-Collector)
        $fresh = (Latest-Row) -ne $baseline
        if ($up -and $fresh) { return $true }
    }
    return $false
}

Assert-Elevated
Write-Host "== before =="
Get-ScheduledTask -TaskName $task | ForEach-Object { "  task action: $($_.Actions.Execute) $($_.Actions.Arguments)" }
Write-Host "  collector running: $([bool](Get-Collector))"

Stop-Collector  # the task must own the sole instance

$ok = $false
foreach ($logon in @("S4U", "Interactive")) {
    Write-Host "== configuring task to run collector directly (logon=$logon) =="
    Register-Direct $logon
    if (Test-Collecting) { Write-Host "  VERIFIED collecting under $logon"; $ok = $true; break }
    Write-Host "  $logon did not produce a collecting process; trying next"
    Stop-Collector
}

if (-not $ok) {
    Write-Warning "Task-based auto-start could not be verified. Relaunching the collector directly so it is NOT left down."
    Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
        CommandLine = "`"$python`" `"$repo\livecollect.py`" collect --db `"$db`" --config `"$repo\livecollect_config.json`" --sports `"$repo\sports.json`""
    } | Out-Null
    Write-Warning "Collector relaunched manually, but auto-restart on reboot is still unresolved - report back."
}

Write-Host "== after =="
$ti = Get-ScheduledTaskInfo -TaskName $task
Get-ScheduledTask -TaskName $task | ForEach-Object {
    "  logon: $($_.Principal.LogonType)  action: $($_.Actions.Execute) $($_.Actions.Arguments)" }
Write-Host "  task State: $((Get-ScheduledTask -TaskName $task).State)  LastResult: $($ti.LastTaskResult)"
Write-Host "  collector running: $([bool](Get-Collector))"
Write-Host "  auto-start verified: $ok"

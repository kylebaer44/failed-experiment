# Set up reliable auto-start / auto-restart for the live collector.
# Runs WITHOUT elevation (registers a task in the current user's context).
#
# WHY: the old "SPORT BET livecollect watchdog" task SPAWNED livecollect.py via
# Start-Process; verified 2026-07-06 that under its S4U/session-0 context the
# spawned child never survived, so the collector was never actually restarted
# after a crash/reboot. This replaces that pattern.
#
# WHAT: registers task "SPORT BET livecollect autostart" that runs
# `livecollect.py collect` DIRECTLY as its action (Task Scheduler owns the
# process and restarts it on failure - no spawning), Interactive logon so it
# runs in the user's session (where anaconda-python works), with an at-logon
# trigger (survives reboot once you log in) and restart-on-failure (survives a
# crash). Disables the old broken watchdog so there is exactly one mechanism.
# Self-tests by confirming a fresh live_probe.sqlite3 row lands.
#
# Covers: crash + reboot-with-login. NOT covered: running while fully logged off
# - for that, additionally run tools/fix_livecollect_autostart.ps1 ELEVATED to
# upgrade this same task to an S4U principal.
#
# ISOLATION unchanged: collector is read-only, writes only live_probe.sqlite3.

$ErrorActionPreference = "Stop"
$repo   = "$env:USERPROFILE\Documents\SPORT BET"
$python = "$env:USERPROFILE\anaconda3\python.exe"
$db     = "$repo\live_probe.sqlite3"
$task   = "SPORT BET livecollect autostart"

function Get-Collector { Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
    Where-Object { $_.CommandLine -match 'livecollect\.py' } }
function Latest-Row { & $python -c "import sqlite3;print(sqlite3.connect(r'$db').execute('select max(ts_utc) from live_obs').fetchone()[0] or '')" 2>$null }

$arg = "livecollect.py collect --db `"$db`" --config `"$repo\livecollect_config.json`" --sports `"$repo\sports.json`""
$action    = New-ScheduledTaskAction -Execute $python -Argument $arg -WorkingDirectory $repo
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
$settings  = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
Register-ScheduledTask -TaskName $task -Action $action -Principal $principal -Settings $settings -Trigger $trigger -Force | Out-Null
Write-Host "registered '$task' (interactive, at-logon, restart-on-failure)"

# retire the old broken spawn-based watchdog so there is one mechanism
try { Disable-ScheduledTask -TaskName "SPORT BET livecollect watchdog" -ErrorAction Stop | Out-Null
      Write-Host "disabled old 'SPORT BET livecollect watchdog' (was broken)" }
catch { Write-Warning "could not disable old watchdog (needs elevation) - it is inert (its spawns die), safe to leave" }

$baseline = Latest-Row
Get-Collector | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }  # hand sole instance to the task
Start-Sleep -Seconds 2
Start-ScheduledTask -TaskName $task

$ok = $false
for ($i = 0; $i -lt 9; $i++) {
    Start-Sleep -Seconds 6
    if ((Get-Collector) -and ((Latest-Row) -ne $baseline)) { $ok = $true; break }
}
if (-not $ok) {
    Write-Warning "task did not sustain a collecting process; relaunching collector manually so it is not left down"
    Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = "`"$python`" `"$repo\livecollect.py`" collect --db `"$db`" --config `"$repo\livecollect_config.json`" --sports `"$repo\sports.json`"" } | Out-Null
}
$c = Get-Collector
Write-Host "== result =="
Write-Host "  auto-start verified: $ok"
Write-Host "  collector: $(if($c){"pid $($c.ProcessId)"}else{'DOWN'})"

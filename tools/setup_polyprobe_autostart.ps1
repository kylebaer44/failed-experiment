# Set up auto-start / auto-restart for the Polymarket tennis probe.
# Runs WITHOUT elevation (registers a task in the current user's context).
#
# Mirrors tools/setup_livecollect_autostart.ps1 (the pattern verified working
# 2026-07-06): Task Scheduler runs `polyprobe.py collect` DIRECTLY as its
# action, Interactive logon, at-logon trigger, restart-on-failure.
# -X utf8 forces UTF-8 mode (player names are unicode).
#
# Unlike the livecollect script this kills NOTHING: polyprobe has a
# single-instance lock, so if a manually-started instance is running, the
# task instance exits cleanly (code 0) and the manual one keeps collecting —
# the lock, not this script, decides who wins.
#
# ISOLATION: polyprobe is read-only against venues and live_probe.sqlite3;
# it writes ONLY poly_probe.sqlite3.

$ErrorActionPreference = "Stop"
$repo   = "$env:USERPROFILE\Documents\SPORT BET"
$python = "$env:USERPROFILE\anaconda3\python.exe"
$db     = "$repo\poly_probe.sqlite3"
$task   = "SPORT BET polyprobe autostart"

function Get-Probe { Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
    Where-Object { $_.CommandLine -match 'polyprobe\.py' } }
function Latest-Log { & $python -c "import sqlite3;print(sqlite3.connect(r'$db').execute('select max(ts) from probe_log').fetchone()[0] or '')" 2>$null }

$arg = "-X utf8 tools\polyprobe.py collect --db `"$db`" --live-db `"$repo\live_probe.sqlite3`""
$action    = New-ScheduledTaskAction -Execute $python -Argument $arg -WorkingDirectory $repo
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
$settings  = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
Register-ScheduledTask -TaskName $task -Action $action -Principal $principal -Settings $settings -Trigger $trigger -Force | Out-Null
Write-Host "registered '$task' (interactive, at-logon, restart-on-failure)"

$baseline = Latest-Log
Start-ScheduledTask -TaskName $task

$ok = $false
for ($i = 0; $i -lt 9; $i++) {
    Start-Sleep -Seconds 6
    if ((Get-Probe) -and ((Latest-Log) -ne $baseline)) { $ok = $true; break }
}
$p = Get-Probe
Write-Host "== result =="
Write-Host "  auto-start verified: $ok"
Write-Host "  probe: $(if($p){"pid $(($p | Select-Object -First 1).ProcessId)"}else{'DOWN'})"
if (-not $ok -and $p) {
    Write-Host "  note: a pre-existing (manual) polyprobe likely holds the lock;"
    Write-Host "  the task instance exited cleanly and will take over at next logon."
}

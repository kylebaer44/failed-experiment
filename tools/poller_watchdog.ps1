# Keeps the odds poller alive. Scheduled via Task Scheduler ("SPORT BET poller
# watchdog") on a 30-min time trigger with an S4U principal, so it runs whether
# or not the owner is logged on and survives reboot/logoff (trading_design.md
# section 10; hardened 2026-07-04 via tools/harden_poller_task.ps1).
#
#   1. If no python fetcher.py process is running, (re)start it.
#   2. Run the liveness check on EVERY pass (audit M8(a), 2026-07-07: it used
#      to run only when the poller was already present, so a crash-looping
#      poller was restarted forever and never liveness-checked). A stale-data
#      alarm right after a restart is a correct alarm, not noise. Liveness
#      output is appended to watchdog.log (audit M8(b): its diagnostics must
#      not be discarded — "no alert" has to be distinguishable from "alert
#      system broken").
$repo = "$env:USERPROFILE\Documents\SPORT BET"
$python = "$env:USERPROFILE\anaconda3\python.exe"
$running = Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
    Where-Object { $_.CommandLine -match 'fetcher\.py' }
if (-not $running) {
    Start-Process -WindowStyle Hidden -FilePath cmd `
        -ArgumentList '/c', "$python fetcher.py >> poller.log 2>&1" `
        -WorkingDirectory $repo
}
# Liveness runs unconditionally (see header note 2).
& $python "$repo\tools\liveness_check.py" >> "$repo\watchdog.log" 2>&1

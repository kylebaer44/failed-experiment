# Keeps the Phase-1 live in-play collector (livecollect.py) alive. Scheduled via
# Task Scheduler ("SPORT BET livecollect watchdog") on a time trigger, so it
# auto-starts after reboot and auto-restarts after a crash.
#
# ISOLATION: this collector is read-only and separate from the money pipeline.
# It writes only live_probe.sqlite3, never odds.sqlite3, and never touches the
# poller (fetcher.py) or its watchdog. This script only ever (re)starts
# livecollect.py; it must never signal the poller.
$repo = "$env:USERPROFILE\Documents\SPORT BET"
$python = "$env:USERPROFILE\anaconda3\python.exe"
$running = Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
    Where-Object { $_.CommandLine -match 'livecollect\.py' }
if (-not $running) {
    Start-Process -WindowStyle Hidden -FilePath cmd `
        -ArgumentList '/c', "$python livecollect.py collect >> livecollect.log 2>&1" `
        -WorkingDirectory $repo
}

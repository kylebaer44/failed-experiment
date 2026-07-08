# One-time ELEVATED fix (run as Administrator).
#
# Makes the "SPORT BET poller watchdog" scheduled task run whether the owner is
# logged on or not (LogonType S4U) and not stop when unplugged, so the poller
# survives sign-out and keeps Gate-1 shadow data flowing overnight. This closes
# the "runs only while logged on" gap that caused the 2026-07-04 outage.
#
# Sleep is already set to Never on this machine (Razer power plan), so no
# wake-timer change is needed. ODDS_API_KEY is a User env var, which an S4U task
# running as this user still sees, so fetching keeps working.
#
# Run from an Administrator PowerShell:
#   powershell -ExecutionPolicy Bypass -File "tools\harden_poller_task.ps1"

$name = "SPORT BET poller watchdog"
$result = Join-Path $env:TEMP "harden_poller_result.txt"

try {
    $t = Get-ScheduledTask -TaskName $name -ErrorAction Stop
    $t.Settings.DisallowStartIfOnBatteries = $false
    $t.Settings.StopIfGoingOnBatteries = $false
    $principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType S4U -RunLevel Limited
    Set-ScheduledTask -TaskName $name -Principal $principal -Settings $t.Settings -ErrorAction Stop | Out-Null

    $v = Get-ScheduledTask -TaskName $name
    $out = @(
        "STATUS: APPLIED",
        ("LogonType                  = {0}  (want S4U)"   -f $v.Principal.LogonType),
        ("DisallowStartIfOnBatteries = {0}  (want False)" -f $v.Settings.DisallowStartIfOnBatteries),
        ("StopIfGoingOnBatteries     = {0}  (want False)" -f $v.Settings.StopIfGoingOnBatteries)
    )
} catch {
    $out = @("STATUS: FAILED", $_.Exception.Message)
}

$out | Tee-Object -FilePath $result
Write-Host ""
Write-Host "(result written to $result)"

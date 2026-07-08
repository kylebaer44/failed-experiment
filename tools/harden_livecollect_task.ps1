# One-time fix (run elevated if a non-elevated apply is denied).
#
# Makes the "SPORT BET livecollect watchdog" scheduled task run whether the owner
# is logged on or not (LogonType S4U) and not stop when unplugged, so the Phase-1
# live in-play collector keeps gathering data across logoff/reboot. Without this
# the watchdog is Interactive-only and collection silently stops at sign-out,
# leaving gaps in the multi-day dataset the gate metrics need.
#
# Mirrors tools/harden_poller_task.ps1. The collector is read-only and isolated;
# this only changes how its watchdog is scheduled, nothing about the money
# pipeline.
#
# Run from an Administrator PowerShell if a normal run reports Access denied:
#   powershell -ExecutionPolicy Bypass -File "tools\harden_livecollect_task.ps1"

$name = "SPORT BET livecollect watchdog"
$result = Join-Path $env:TEMP "harden_livecollect_result.txt"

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

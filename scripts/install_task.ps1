<#
.SYNOPSIS
  Register the Windows Scheduled Task "semi-jobs daily update" for the current user.

.DESCRIPTION
  Runs scripts\daily_update.ps1 every day at 07:00 local time:
    - only while you are logged on (it uses your normal git credentials;
      no password is stored),
    - StartWhenAvailable: a run missed while the laptop was off or asleep
      starts as soon as possible after it wakes / you log on,
    - only with a network connection, also on battery,
    - stopped after 1 hour; a second copy never starts while one runs.
  Running this again replaces the task. No administrator rights needed.

    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_task.ps1
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_task.ps1 -At 06:30

  Remove it with scripts\uninstall_task.ps1. Windows PowerShell 5.1 compatible.
#>
[CmdletBinding()]
param(
    [string]$At = '07:00'
)

$ErrorActionPreference = 'Stop'

$TaskName = 'semi-jobs daily update'
$RepoRoot = Split-Path -Parent $PSScriptRoot
$Script   = Join-Path $PSScriptRoot 'daily_update.ps1'
if (-not (Test-Path -LiteralPath $Script)) { throw "Not found: $Script" }

$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name

$action = New-ScheduledTaskAction -Execute 'powershell.exe' `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$Script`"" `
    -WorkingDirectory $RepoRoot
$trigger = New-ScheduledTaskTrigger -Daily -At $At
# The cmdlet writes a fixed UTC offset (e.g. -05:00), which pins the task to
# that offset and moves it to 08:00 under daylight saving time. Plain local
# time keeps it at 07:00 all year.
$trigger.StartBoundary = (Get-Date $At).ToString('yyyy-MM-ddTHH:mm:ss')
$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -RunOnlyIfNetworkAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Hours 1) `
    -MultipleInstances IgnoreNew `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries
# Interactive = runs only while this user is logged on, with their token, so
# git can use the credential helper / keyring. Nothing is stored.
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings -Principal $principal -Force `
    -Description "semi-jobs: scrape job postings, commit site/data and state as 'data: YYYY-MM-DD', push to GitHub (which deploys the site). Log: $RepoRoot\logs\daily_update.log" |
    Out-Null

$task = Get-ScheduledTask -TaskName $TaskName
$info = Get-ScheduledTaskInfo -TaskName $TaskName
Write-Host "Registered '$TaskName' for $user"
Write-Host "  State:    $($task.State)"
Write-Host "  Next run: $($info.NextRunTime)"
Write-Host "  Runs:     powershell.exe $($task.Actions[0].Arguments)"
Write-Host "Run it now: Start-ScheduledTask -TaskName '$TaskName'"

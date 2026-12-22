<#
.SYNOPSIS
  Remove the Windows Scheduled Task "semi-jobs daily update".

.DESCRIPTION
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\uninstall_task.ps1
  The repo, its data and logs\daily_update.log are left alone.
  Windows PowerShell 5.1 compatible.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$TaskName = 'semi-jobs daily update'

if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Removed the scheduled task '$TaskName'."
} else {
    Write-Host "No scheduled task named '$TaskName'; nothing to do."
}

# Run this ONCE (right-click -> Run with PowerShell) to create a Windows scheduled task that builds the
# job report every 2 days at 09:00 and opens it. Remove later with:
#   Unregister-ScheduledTask -TaskName RemoteJobFinder -Confirm:$false
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = (Get-Command python -ErrorAction Stop).Source
$action = New-ScheduledTaskAction -Execute $py -Argument "`"$here\job_finder.py`" run --open" -WorkingDirectory $here
$trigger = New-ScheduledTaskTrigger -Daily -DaysInterval 2 -At 9:00AM
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName "RemoteJobFinder" -Action $action -Trigger $trigger -Settings $settings `
    -Description "Builds the remote job report (job_finder.py) every 2 days" -Force | Out-Null
Write-Host "Scheduled task 'RemoteJobFinder' created: every 2 days at 09:00 (runs when the PC is next on if it was off)."
Write-Host "Test it now with:  Start-ScheduledTask -TaskName RemoteJobFinder"

# Networked Node receipt: scheduled task.
# Checks every 10 minutes (and at start-up) for a newly SIGNED day and prints it once.
# Runs as SYSTEM so it works before anyone signs in and can ask the validator for each day.
#
# Run in an ADMIN PowerShell from this folder:
#   powershell -ExecutionPolicy Bypass -File .\install-task.ps1
# Remove it later with:
#   Unregister-ScheduledTask -TaskName "Validator Receipt" -Confirm:$false

$ErrorActionPreference = "Stop"
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = Join-Path $dir ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { throw "Run setup.ps1 first (.venv not found)." }

$action = New-ScheduledTaskAction -Execute $py -Argument "`"$dir\receipt.py`" --print" -WorkingDirectory $dir
$atStart = New-ScheduledTaskTrigger -AtStartup
$every10 = New-ScheduledTaskTrigger -Once -At (Get-Date).Date -RepetitionInterval (New-TimeSpan -Minutes 10)
$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
  -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

Register-ScheduledTask -TaskName "Validator Receipt" -Action $action `
  -Trigger @($atStart, $every10) -Principal $principal -Settings $settings -Force | Out-Null

Write-Host "Scheduled task 'Validator Receipt' installed. It checks every 10 minutes." -ForegroundColor Green
Write-Host "Log: $dir\output\receipt.log"

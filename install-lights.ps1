# 6529 Node Lights: run the light controller in the background, from startup.
# Do the --login step first. Then, in an ADMIN PowerShell in this folder:
#   powershell -ExecutionPolicy Bypass -File .\install-lights.ps1
# Restart it:  Stop-ScheduledTask -TaskName "6529 Node Lights"; Start-ScheduledTask -TaskName "6529 Node Lights"
# Remove it:   Unregister-ScheduledTask -TaskName "6529 Node Lights" -Confirm:$false

$ErrorActionPreference = "Stop"
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = Join-Path $dir ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { throw "Run setup.ps1 first (.venv not found)." }
if (-not (Test-Path (Join-Path $dir "secrets\tapo.bin"))) {
  throw "No Tapo account saved yet. Run first:  .venv\Scripts\python.exe lights.py --login"
}

$action = New-ScheduledTaskAction -Execute $py -Argument "`"$dir\lights.py`" --run" -WorkingDirectory $dir
$atStart = New-ScheduledTaskTrigger -AtStartup
$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
  -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
  -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

Register-ScheduledTask -TaskName "6529 Node Lights" -Action $action -Trigger $atStart `
  -Principal $principal -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName "6529 Node Lights"

Write-Host "6529 Node Lights running. Watch it with:  Get-Content output\lights.log -Tail 20 -Wait" -ForegroundColor Green

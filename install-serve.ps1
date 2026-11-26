# 6529 Receipts: run the node feed and live page in the background.
# Serves http://127.0.0.1:8529 (this computer only). Share it with Tailscale Funnel:
#   tailscale funnel --bg 8529
#
# Run in an ADMIN PowerShell from this folder:
#   powershell -ExecutionPolicy Bypass -File .\install-serve.ps1
# Remove it later with:
#   Unregister-ScheduledTask -TaskName "6529 Receipts Feed" -Confirm:$false

$ErrorActionPreference = "Stop"
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = Join-Path $dir ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { throw "Run setup.ps1 first (.venv not found)." }

$action = New-ScheduledTaskAction -Execute $py -Argument "`"$dir\feed.py`" --serve" -WorkingDirectory $dir
$atStart = New-ScheduledTaskTrigger -AtStartup
$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
  -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
  -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

Register-ScheduledTask -TaskName "6529 Receipts Feed" -Action $action -Trigger $atStart `
  -Principal $principal -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName "6529 Receipts Feed"

Write-Host "6529 Receipts feed running on http://127.0.0.1:8529 (this computer only)." -ForegroundColor Green
Write-Host "To share it with the world, run:  tailscale funnel --bg 8529"

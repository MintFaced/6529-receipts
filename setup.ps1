# 6529 Receipts: one-time setup.
# Run from this folder in PowerShell:
#   powershell -ExecutionPolicy Bypass -File .\setup.ps1

$ErrorActionPreference = "Stop"
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $dir

$py = Get-Command py -ErrorAction SilentlyContinue
if ($py) { & py -3 -m venv .venv } else { & python -m venv .venv }

$venv = Join-Path $dir ".venv\Scripts\python.exe"
& $venv -m pip install --upgrade pip
& $venv -m pip install -r requirements.txt

Write-Host ""
Write-Host "Asking the validator for the last 7 days..." -ForegroundColor Cyan
& $venv receipt.py --find

Write-Host ""
Write-Host "Rendering a preview of the latest signed day..." -ForegroundColor Cyan
& $venv receipt.py --preview

Write-Host ""
Write-Host "Done. Previews are in the output folder." -ForegroundColor Green

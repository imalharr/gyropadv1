$ErrorActionPreference = "Stop"

Set-Location -Path $PSScriptRoot

Write-Host "[1/4] Installing Python dependencies from requirements.txt..." -ForegroundColor Cyan
python -m pip install -r requirements.txt

Write-Host "[2/4] Ensuring default layouts.json and geometric wheel icon assets..." -ForegroundColor Cyan
python -c "import json; from pathlib import Path; from layouts import DEFAULT_LAYOUTS_DATA; from paths import ensure_icon_files; Path('layouts.json').write_text(json.dumps(DEFAULT_LAYOUTS_DATA, indent=2) + '\n', encoding='utf-8'); ensure_icon_files()"

Write-Host "[3/4] Stopping any running GyroWheel.exe before packaging..." -ForegroundColor Cyan
Stop-Process -Name "GyroWheel" -Force -ErrorAction SilentlyContinue

Write-Host "[4/4] Building single-file executable with PyInstaller..." -ForegroundColor Cyan
python -m PyInstaller --noconfirm --clean GyroWheel.spec

$exePath = Join-Path $PSScriptRoot "dist\GyroWheel.exe"
if (Test-Path $exePath) {
    Write-Host "`nBuild succeeded!" -ForegroundColor Green
    Write-Host "Output executable: $exePath" -ForegroundColor Yellow
} else {
    Write-Error "Build failed: $exePath was not created."
}

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $projectRoot

python -m pip install -r requirements.txt 'PyInstaller>=6.22.0'
if ($LASTEXITCODE -ne 0) {
    throw "Installing build dependencies failed (exit code $LASTEXITCODE)."
}

$running = Get-Process -Name AutoClean -ErrorAction SilentlyContinue
if ($running) {
    $running | Stop-Process -Force
    $running | Wait-Process -Timeout 10 -ErrorAction SilentlyContinue
}

python -m PyInstaller --noconfirm --clean --onefile --windowed --name AutoClean `
    --hidden-import pystray._win32 `
    --exclude-module numpy `
    --exclude-module psutil `
    --exclude-module gi `
    app.py
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed (exit code $LASTEXITCODE)."
}

Write-Host "Build complete: $projectRoot\dist\AutoClean.exe"

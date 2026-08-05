$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $projectRoot

$running = Get-Process -Name AutoClean -ErrorAction SilentlyContinue
if ($running) {
    $running | Stop-Process -Force
    $running | Wait-Process -Timeout 10 -ErrorAction SilentlyContinue
}

python -m pip install -r requirements.txt
python -m PyInstaller --noconfirm --clean --onefile --windowed --name AutoClean `
    --hidden-import pystray._win32 `
    --exclude-module numpy `
    --exclude-module psutil `
    --exclude-module gi `
    app.py

Write-Host "Build complete: $projectRoot\dist\AutoClean.exe"

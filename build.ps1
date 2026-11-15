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

$distTools = Join-Path $projectRoot 'dist\tools'
foreach ($name in @('RAMMap.exe', 'RAMMap64.exe', 'Eula.txt')) {
    $tool = Join-Path $projectRoot "tools\$name"
    if (Test-Path -LiteralPath $tool -PathType Leaf) {
        New-Item -ItemType Directory -Path $distTools -Force | Out-Null
        Copy-Item -LiteralPath $tool -Destination $distTools -Force
    }
}

Write-Host "Build complete: $projectRoot\dist\AutoClean.exe"

# Builds dist\AntigravityCADBridge.exe and publishes dist\Antigravity-CAD-Studio.html (+ Downloads copy).
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

New-Item -ItemType Directory -Path 'build', 'dist' -Force | Out-Null

# 1. Convert icon.png to build\icon.ico
.venv-core\Scripts\python.exe -c "from PIL import Image; img = Image.open('icon.png'); img.save('build/icon.ico', format='ICO', sizes=[(256,256),(128,128),(64,64),(32,32),(16,16)])"
if ($LASTEXITCODE) { throw 'icon.ico generation failed' }

# 2. Provision dedicated .venv-exe for PyInstaller without touching .venv-core or pyproject.toml
if (-not (Test-Path '.venv-exe\Scripts\python.exe')) {
    uv venv .venv-exe --python 3.12
    if ($LASTEXITCODE) { throw 'uv venv .venv-exe failed' }
}
uv pip install --python .venv-exe\Scripts\python.exe pywin32 pillow pyinstaller
if ($LASTEXITCODE) { throw 'uv pip install into .venv-exe failed' }

# 3. Compile standalone one-file Windows executable
.venv-exe\Scripts\pyinstaller.exe `
    --onefile `
    --console `
    --noconfirm `
    --clean `
    --name AntigravityCADBridge `
    --icon build\icon.ico `
    --add-data "ui\Antigravity-CAD-Studio.html;ui" `
    --collect-binaries pywin32 `
    --hidden-import win32com `
    --hidden-import win32com.client `
    --hidden-import pythoncom `
    --hidden-import pywintypes `
    --hidden-import win32timezone `
    --hidden-import PIL.Image `
    --hidden-import PIL.BmpImagePlugin `
    --hidden-import PIL.PngImagePlugin `
    bridge_entry.py
if ($LASTEXITCODE) { throw 'PyInstaller build failed' }

# 4. Publish standalone downloadable HTML to dist\ and Downloads\
Copy-Item 'ui\Antigravity-CAD-Studio.html' 'dist\Antigravity-CAD-Studio.html' -Force
$downloadsDir = Join-Path $env:USERPROFILE 'Downloads'
if (Test-Path $downloadsDir) {
    Copy-Item 'ui\Antigravity-CAD-Studio.html' (Join-Path $downloadsDir 'Antigravity-CAD-Studio.html') -Force
}

Write-Host ''
Get-Item 'dist\AntigravityCADBridge.exe', 'dist\Antigravity-CAD-Studio.html' | Select-Object Name, Length, LastWriteTime | Format-Table -AutoSize

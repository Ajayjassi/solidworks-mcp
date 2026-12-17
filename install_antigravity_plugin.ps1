# Installs the SOLIDWORKS plugin into the Antigravity desktop app.
# Copies antigravity-plugin\ + swmcp\ to %USERPROFILE%\.gemini\config\plugins\solidworks,
# creates a private Python runtime there, and writes mcp_config.json with absolute paths.
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$target = Join-Path $env:USERPROFILE '.gemini\config\plugins\solidworks'
$venvPy = Join-Path $target '.venv\Scripts\python.exe'

New-Item -ItemType Directory -Path $target -Force | Out-Null

# Plugin files (keep an existing .venv so updates are fast).
foreach ($item in 'plugin.json', 'README.md', 'rules', 'skills', 'server') {
    $dest = Join-Path $target $item
    if (Test-Path $dest) { Remove-Item $dest -Recurse -Force }
    Copy-Item (Join-Path 'antigravity-plugin' $item) $dest -Recurse
}

# Bundle the proven stdio MCP server package.
$pkg = Join-Path $target 'server\swmcp'
New-Item -ItemType Directory -Path $pkg -Force | Out-Null
foreach ($f in '__init__.py', 'server.py', 'session.py', 'swkit.py', 'api_docs.py') {
    Copy-Item (Join-Path 'swmcp' $f) $pkg
}

# Logo.
New-Item -ItemType Directory -Path (Join-Path $target 'assets') -Force | Out-Null
Copy-Item 'icon.png' (Join-Path $target 'assets\logo.png') -Force

# Private runtime.
if (-not (Test-Path $venvPy)) {
    uv venv (Join-Path $target '.venv') --python 3.12
    if ($LASTEXITCODE) { throw 'uv venv failed' }
}
uv pip install --python $venvPy 'mcp>=1.2.0,<2' pillow pywin32
if ($LASTEXITCODE) { throw 'uv pip install failed' }

# MCP server registration (absolute paths, so it does not depend on the app's working directory).
$config = [ordered]@{
    mcpServers = [ordered]@{
        solidworks = [ordered]@{
            command = $venvPy
            args    = @((Join-Path $target 'server\run_server.py'))
            env     = @{ PYTHONUTF8 = '1'; PYTHONDONTWRITEBYTECODE = '1' }
        }
    }
}
$json = $config | ConvertTo-Json -Depth 6
[System.IO.File]::WriteAllText((Join-Path $target 'mcp_config.json'), $json, (New-Object System.Text.UTF8Encoding $false))

Write-Host "Installed SOLIDWORKS plugin to $target"

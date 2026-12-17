# Builds dist\SolidWorks.mcpb, plus dist\unpacked (the same files, used by tests\live_test.py).
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
uv lock --quiet
if ($LASTEXITCODE) { throw 'uv lock failed' }
$stage = Join-Path $PSScriptRoot 'dist\unpacked'
if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
New-Item -ItemType Directory "$stage\swmcp" -Force | Out-Null
Copy-Item manifest.json, pyproject.toml, uv.lock, icon.png, README.md $stage
Copy-Item swmcp\*.py "$stage\swmcp"
npx -y "@anthropic-ai/mcpb" pack $stage dist\SolidWorks.mcpb
if ($LASTEXITCODE) { throw 'mcpb pack failed' }

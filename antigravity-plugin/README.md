# SOLIDWORKS for Antigravity

Control the SOLIDWORKS running on this PC directly from the Antigravity desktop app. The plugin starts a local
MCP server (stdio) that talks to `SLDWORKS.exe` over COM: no add-in, port, bridge `.exe` or browser.

## Install / update

From the repo root: `.\install_antigravity_plugin.ps1`

It copies this folder to `%USERPROFILE%\.gemini\config\plugins\solidworks`, bundles the `swmcp` server, and
creates a private Python runtime (`.venv`) with `mcp`, `pywin32` and `pillow`.

## Use

Ask in any Antigravity chat, for example:

- Make a flange: 120 mm OD, 50 mm bore, 6 bolt holes. Export a STEP file.
- Look at the part I have open and make it 20 mm longer.

Files go to `Documents\SolidWorks MCP` unless you name another folder.

## Safety

`execute_solidworks_code` runs agent-written Python on this PC with your permissions. It is not a sandbox.
Save your work first and review tool calls before approving them.

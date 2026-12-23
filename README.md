# solidworks-mcp

Model Context Protocol server and local HTTP bridge that let an LLM build and edit **parametric SolidWorks models** over COM. Type "make a 120 mm OD flange with 6 bolt holes" in Claude Desktop; the model plans, drives SolidWorks, looks at screenshots, fixes errors and saves the part.

- No add-in, port, pairing code or API key for the MCP path: the server attaches to `SLDWORKS.exe` by COM.
- Windows only, Python >= 3.10, SolidWorks 2026 (34.4.1) and 2027 SP0 (35.0.0) tested. SOLIDWORKS 2027's default part template is Z-up, so the live test checks bounding-box extents independent of axis order.
- Not affiliated with Dassault Systemes. SolidWorks is their trademark.

```
Claude Desktop --stdio/MCP--> uv run solidworks-mcp --COM (pywin32, one STA thread)--> SLDWORKS.exe
Browser UI / any HTTP client --127.0.0.1:18420--> swmcp.bridge --> CADHub --> SolidWorks / AutoCAD / Inventor / ...
```

## Components

| Path | What it is |
|---|---|
| `swmcp/server.py`, `__init__.py` | FastMCP stdio server (9 tools). fd 0/1 are isolated so user prints and child processes cannot corrupt the protocol. |
| `swmcp/session.py` | One dedicated COM thread. Calls queue with a wait-for-turn condition (45 s), time out cleanly, re-attach when the SolidWorks PID changes, and reset the Python scope then. Never kills `SLDWORKS.exe`. |
| `swmcp/swkit.py` | `cad.*` helpers the model calls: parts, global variables as equations, sketches, extrude/cut/revolve, fillet, materials, exact size via `GetExtremePoint`, view capture, save/export with overwrite guard. |
| `swmcp/api_docs.py` | `search_api_docs`: reads `sldworks.tlb` / `swconst.tlb` from the local install with `pythoncom.LoadTypeLib`, so no SolidWorks docs are shipped and it works with SolidWorks closed. |
| `swmcp/bridge.py`, `cad_adapters.py` | Standalone HTTP + HTTP-MCP bridge (stdlib only, no `mcp` import) with adapters for SolidWorks, AutoCAD, generic COM CAD (Inventor, Solid Edge, Rhino) and CLI CAD (FreeCAD, Blender, OpenSCAD). Includes a pure-Python CAD file inspector. |
| `ui/Antigravity-CAD-Studio.html` | Single-file browser UI for the bridge. |
| `antigravity-plugin/` | Packaging of the server as a plugin for the Antigravity IDE. |
| `examples/taj_mahal/` | A 1:200 Taj Mahal mausoleum built entirely through the toolkit (work in progress). |
| `manifest.json`, `build.ps1` | Claude Desktop extension manifest (`.mcpb`, server type `uv`) and packer. |

## MCP tools

| Tool | Behaviour |
|---|---|
| `get_status` | Running or not, version, open documents. Never launches SolidWorks. |
| `start_solidworks` | Launch via `explorer.exe` (so it is not a child of the server), wait until ready, or attach. |
| `get_document_summary` | Units, global variables, feature tree with errors, size and mass for a part. |
| `get_feature_detail` | One feature's dimensions, parents and children. |
| `execute_solidworks_code` | Python with `sw`, `doc`, `cad`, `math`. Scope persists across calls. Errors include `on line N`. Default timeout 225 s, max 900 s. |
| `set_variables` | Change global variables and rebuild; reports feature errors. Numbers keep the document unit. |
| `capture_views` | PNG images of up to 6 named views as MCP image content. |
| `save_or_export` | sldprt/sldasm/slddrw/step/stl/pdf into `Documents\SolidWorks MCP`; refuses to overwrite unless asked. |
| `search_api_docs` | SolidWorks API lookup, e.g. `IModelDoc2.Save3`. |

The server `instructions` teach the workflow: check status, state a plan, put key dimensions in named global variables, name every feature, build in small steps, capture and look, fix, then save.

## Install (Claude Desktop)

```powershell
git clone https://github.com/Ajayjassi/solidworks-mcp
cd solidworks-mcp
.\build.ps1          # uv lock, pack dist\SolidWorks.mcpb (needs uv and Node for npx)
```

Double-click `dist\SolidWorks.mcpb`, click **Install**, start a new chat. Or run it by hand:

```powershell
uv run solidworks-mcp      # stdio MCP server
```

## HTTP bridge

```powershell
python -m swmcp.bridge --port 18420     # or build_bridge.ps1 for a single .exe
```

Endpoints: `GET /api/health`, `GET /api/engines`, `POST /api/inspect-file`, `POST /mcp` (JSON-RPC tools: `list_cad_engines`, `get_cad_status`, `start_cad`, `execute_cad_code`, ...), per-engine routes under `/api/<engine>/...`.
**Read [SECURITY.md](SECURITY.md) before running it: the bridge currently allows any origin.**

## Tests

```powershell
python -m pip install -e . pytest
python -m pytest tests/test_server.py tests/test_bridge.py   # no SolidWorks needed
python tests/live_test.py dist\unpacked out                  # needs SolidWorks; builds a plate with 4 holes,
                                                             # resizes it, checks volume/size/mass, exports STEP
```

The offline tests run a real stdio MCP client against the server with noisy user code and child processes, a timeout followed by wait-for-turn, simultaneous calls, scope persistence and reset, and the instructions-vs-helpers contract.

## Design notes and lessons

- SolidWorks API uses metres and radians; `cad.*` takes mm and degrees.
- With pywin32 late binding, no-argument members auto-invoke: read `doc.GetTitle` without parentheses. `doc.Extension` is a property. Empty object arguments need `VARIANT(VT_DISPATCH, None)`.
- `GetPartBox` is approximate (10.13 for 10); `GetExtremePoint` with plain floats returns `(ok, x, y, z)` and is exact.
- Feature display dimensions include the absorbed sketch's dimensions.
- The Blender MCP extension is GPL-3.0; its design was followed but none of its code was used.

## Safety

Claude writes Python that runs on your PC with your permissions. It is not a sandbox. Save your work first and read the code before approving a tool call. The server never closes or saves your own documents unless a tool call asks it to.

## License

MIT, see [LICENSE](LICENSE).

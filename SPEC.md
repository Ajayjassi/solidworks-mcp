# SolidWorks MCP: spec

Goal: a Claude Desktop extension that works like the Blender one. Install one `.mcpb` file, then type a prompt
in Claude ("make a flange, 120 mm OD, 6 bolt holes") and Claude builds it in the running SolidWorks.
No pairing code, port, API key or SolidWorks add-in: the server attaches to SolidWorks over COM.

Claude Desktop --stdio/MCP--> `uv run solidworks-mcp` --COM--> SLDWORKS.exe

Do not copy code from the Blender extension (GPL-3.0). Its design may be followed.
Windows only, Python >=3.10, dependencies: `mcp>=1.2.0,<2`, `pywin32`, `pillow`.

## Files and owners

| File | Owner |
|---|---|
| `swmcp/server.py`, `swmcp/__init__.py` (`main()`), `swmcp/session.py`, `swmcp/swkit.py`, `tests/test_server.py`, `tests/live_test.py` | core |
| `swmcp/api_docs.py`, `swmcp/data/*`, `tests/test_api_docs.py`, `manifest.json`, `pyproject.toml`, `uv.lock`, `icon.png`, `build.ps1`, `README.md` | packaging |

Interface between them: `swmcp.api_docs.search(query: str, limit: int = 8) -> list[dict]`, each dict having
`name`, `interface`, `signature`, `parameters` (missing facts are empty strings or lists, never invented).

## Tools

| Tool | Behaviour |
|---|---|
| `get_status` | Running or not, version, open documents, active document. Never launches SolidWorks. |
| `start_solidworks` | Launch if not running, wait until ready. Attach if already running. |
| `get_document_summary` | Active doc: type, path, units, feature tree (name, type, suppressed, error), global variables, bounding box and mass if a part. |
| `get_feature_detail` | One feature by name: type, dimensions (full name, value in mm or deg), parents, children. |
| `execute_solidworks_code` | Run Python with `sw`, `cad` (swkit), `doc`, `math`. Scope persists between calls. Returns stdout, `result`, error with line number, and features added. |
| `set_variables` | Change global variables and rebuild; returns any feature errors. |
| `capture_views` | PNG images of named views, returned as MCP image content. |
| `save_or_export` | sldprt/sldasm/slddrw/step/stl/pdf. Never overwrites an existing file unless `overwrite=true`. |
| `search_api_docs` | SolidWorks API lookup through `api_docs.search`. |

## Rules

- stdout belongs to MCP. User code's prints are captured; nothing else may write to stdout.
- One dedicated STA thread owns every COM object. Calls are serialized. A timeout returns a clear error, and
  later calls report "still running" until SolidWorks returns. Never kill SLDWORKS.exe.
- Attach lazily on each call, so it makes no difference whether Claude or SolidWorks starts first. Reattach if
  SolidWorks was restarted (RPC errors), and reset the Python scope then.
- Importing the package and listing tools must work with SolidWorks closed.
- Several server processes may run at once (Claude Desktop starts more than one): no ports, no lock files.
- Never close or save the user's documents unless a tool call asks for it.
- Server `instructions` teach Claude the workflow: check status, state a short plan, put dimensions in global
  variables, name every feature, build in small steps, capture and look, fix, save. They also hold a compact
  `cad.*` reference that matches swkit exactly.

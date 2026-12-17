# Security

Both entry points run code on your PC with your permissions. Neither is a sandbox.

## MCP extension (`swmcp.server`, stdio)
Claude Desktop starts it as a child process; there is no network listener. Claude asks before each tool call:
read the code before approving.

## HTTP bridge (`swmcp.bridge`, `AntigravityCADBridge.exe`) - known limitation
The bridge listens on `127.0.0.1:18420` and exposes `execute_cad_code` (arbitrary Python in the CAD session).
It currently sends `Access-Control-Allow-Origin: *` and has no token, so **any web page open in your browser
could call it while the bridge runs**. Run it only while you use it, and do not browse untrusted sites meanwhile.
Planned fix: per-run bearer token, `Origin`/`Host` allow-list, and no wildcard CORS.

Report issues by opening a GitHub issue (no secrets in it).

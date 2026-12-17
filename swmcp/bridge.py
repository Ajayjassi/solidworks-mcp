"""Antigravity CAD Bridge: local HTTP + CORS + HTTP-MCP server for SOLIDWORKS & multi-CAD.

Designed to run either directly via Python or compiled into a standalone `.exe`
(AntigravityCADBridge.exe) alongside `ui/Antigravity-CAD-Studio.html`.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import socket
import sys
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .cad_adapters import CADError, CADHub, WORKDIR, inspect_cad_file

VERSION = "1.0.0"
DEFAULT_PORT = 18420
MAX_BODY_BYTES = 55 * 1024 * 1024  # allows 50 MB base64-decoded CAD upload

MCP_TOOLS = [
    {
        "name": "list_cad_engines",
        "description": "Detect installed and running CAD engines (SOLIDWORKS, AutoCAD, Inventor, Solid Edge, Rhino, FreeCAD, Blender, OpenSCAD).",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_cad_status",
        "description": "Check running status, version, and open documents for a specific CAD engine.",
        "inputSchema": {
            "type": "object",
            "properties": {"engine": {"type": "string", "default": "solidworks"}},
        },
    },
    {
        "name": "start_cad",
        "description": "Launch a CAD application and wait until COM automation is ready.",
        "inputSchema": {
            "type": "object",
            "properties": {"engine": {"type": "string", "default": "solidworks"}},
        },
    },
    {
        "name": "get_document_summary",
        "description": "Summarize the active CAD document (features, layers, variables, units, size, mass).",
        "inputSchema": {
            "type": "object",
            "properties": {"engine": {"type": "string", "default": "solidworks"}},
        },
    },
    {
        "name": "get_feature_detail",
        "description": "Inspect one feature by name (dimensions in mm/deg, parents, children).",
        "inputSchema": {
            "type": "object",
            "required": ["name"],
            "properties": {
                "engine": {"type": "string", "default": "solidworks"},
                "name": {"type": "string"},
            },
        },
    },
    {
        "name": "execute_cad_code",
        "description": "Execute Python COM script or CAD command sequence in the target CAD engine.",
        "inputSchema": {
            "type": "object",
            "required": ["code"],
            "properties": {
                "engine": {"type": "string", "default": "solidworks"},
                "code": {"type": "string"},
                "mode": {"type": "string", "enum": ["python", "command"], "default": "python"},
                "timeout": {"type": "integer", "default": 180},
            },
        },
    },
    {
        "name": "set_variables",
        "description": "Update global variables / parameters and rebuild the active model.",
        "inputSchema": {
            "type": "object",
            "required": ["values"],
            "properties": {
                "engine": {"type": "string", "default": "solidworks"},
                "values": {"type": "object"},
            },
        },
    },
    {
        "name": "capture_views",
        "description": "Capture PNG viewport renders of the active CAD document.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "engine": {"type": "string", "default": "solidworks"},
                "views": {"type": "array", "items": {"type": "string"}, "default": ["isometric"]},
            },
        },
    },
    {
        "name": "save_or_export",
        "description": "Save native CAD document or export STEP, STL, IGES, DXF, DWG, PDF.",
        "inputSchema": {
            "type": "object",
            "required": ["path"],
            "properties": {
                "engine": {"type": "string", "default": "solidworks"},
                "path": {"type": "string"},
                "overwrite": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "search_api_docs",
        "description": "Search SolidWorks API type library methods, parameters, and constants.",
        "inputSchema": {
            "type": "object",
            "required": ["query"],
            "properties": {
                "engine": {"type": "string", "default": "solidworks"},
                "query": {"type": "string"},
                "limit": {"type": "integer", "default": 12},
            },
        },
    },
]


def resolve_studio_html() -> str | None:
    """Locate Antigravity-CAD-Studio.html across frozen PyInstaller bundle, repo, and exe folder."""
    candidates: list[str] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(os.path.join(meipass, "ui", "Antigravity-CAD-Studio.html"))
        candidates.append(os.path.join(meipass, "Antigravity-CAD-Studio.html"))
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates.append(os.path.join(repo_root, "ui", "Antigravity-CAD-Studio.html"))
    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    candidates.append(os.path.join(exe_dir, "Antigravity-CAD-Studio.html"))
    candidates.append(os.path.join(exe_dir, "ui", "Antigravity-CAD-Studio.html"))
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def _dispatch_mcp_tool(hub: CADHub, name: str, args: dict[str, Any]) -> dict[str, Any]:
    engine = str(args.get("engine") or "solidworks")
    if name == "list_cad_engines":
        data: Any = hub.list_engines()
    elif name == "get_cad_status":
        data = hub.get(engine).detect()
    elif name == "start_cad":
        data = hub.get(engine).start()
    elif name == "get_document_summary":
        data = hub.get(engine).get_summary()
    elif name == "get_feature_detail":
        data = hub.get(engine).get_feature_detail(str(args["name"]))
    elif name == "execute_cad_code":
        data = hub.get(engine).execute_code(
            str(args["code"]),
            mode=str(args.get("mode") or "python"),
            timeout=int(args.get("timeout") or 180),
        )
    elif name == "set_variables":
        data = hub.get(engine).set_variables(dict(args["values"]))
    elif name == "capture_views":
        views = list(args.get("views") or ["isometric"])
        res = hub.get(engine).capture_views(views)
        content: list[dict[str, Any]] = []
        for item in res.get("images", []):
            content.append({"type": "text", "text": f"View: {item['view']}"})
            content.append({"type": "image", "data": item["data_b64"], "mimeType": item.get("mime", "image/png")})
        return {"content": content or [{"type": "text", "text": json.dumps(res)}]}
    elif name == "save_or_export":
        data = hub.get(engine).save_or_export(str(args["path"]), overwrite=bool(args.get("overwrite", False)))
    elif name == "search_api_docs":
        data = hub.get(engine).search_api_docs(str(args["query"]), limit=int(args.get("limit") or 12))
    else:
        raise CADError(f"Unknown MCP tool '{name}'.")
    return {"content": [{"type": "text", "text": json.dumps(data, default=str)}]}


class BridgeServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], hub: CADHub) -> None:
        self.hub = hub
        self.started_at = time.monotonic()
        super().__init__(server_address, BridgeHandler)


class BridgeHandler(BaseHTTPRequestHandler):
    server: BridgeServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_cors_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Bridge-Client")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Cache-Control", "no-store")

    def _send_json(self, status: int, payload: Any) -> None:
        raw = json.dumps(payload, default=str).encode("utf-8")
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _send_bytes(self, status: int, content_type: str, data: bytes, extra_headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0:
            return {}
        if length > MAX_BODY_BYTES:
            raise CADError(f"Request body exceeds limit ({MAX_BODY_BYTES // (1024 * 1024)} MB).")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise CADError(f"Invalid JSON payload: {exc}") from exc
        if not isinstance(data, dict):
            raise CADError("JSON body must be an object.")
        return data

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self._send_cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = urllib.parse.parse_qs(parsed.query)

        try:
            if path in ("/", "/index.html"):
                html_path = resolve_studio_html()
                if not html_path:
                    self._send_json(404, {"error": "Antigravity-CAD-Studio.html not found."})
                    return
                with open(html_path, "rb") as fh:
                    self._send_bytes(200, "text/html; charset=utf-8", fh.read())
                return

            if path == "/download":
                html_path = resolve_studio_html()
                if not html_path:
                    self._send_json(404, {"error": "Antigravity-CAD-Studio.html not found."})
                    return
                with open(html_path, "rb") as fh:
                    self._send_bytes(
                        200,
                        "text/html; charset=utf-8",
                        fh.read(),
                        {"Content-Disposition": 'attachment; filename="Antigravity-CAD-Studio.html"'},
                    )
                return

            if path == "/api/health":
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "service": "Antigravity CAD Bridge",
                        "version": VERSION,
                        "port": self.server.server_port,
                        "pid": os.getpid(),
                        "uptime_s": round(time.monotonic() - self.server.started_at, 2),
                        "workdir": WORKDIR,
                        "hostname": socket.gethostname(),
                    },
                )
                return

            if path == "/api/engines":
                self._send_json(200, {"engines": self.server.hub.list_engines()})
                return

            parts = [p for p in path.split("/") if p]
            if len(parts) == 4 and parts[0] == "api" and parts[1] == "engines":
                engine_id, action = parts[2], parts[3]
                adapter = self.server.hub.get(engine_id)
                if action == "status":
                    self._send_json(200, adapter.detect())
                    return
                if action == "summary":
                    self._send_json(200, adapter.get_summary())
                    return
                if action == "feature":
                    feat_name = (qs.get("name") or [""])[0]
                    if not feat_name:
                        raise CADError("Query parameter 'name' is required.")
                    self._send_json(200, adapter.get_feature_detail(feat_name))
                    return
                if action == "api-docs":
                    query = (qs.get("q") or [""])[0]
                    limit = int((qs.get("limit") or ["12"])[0])
                    hits = adapter.search_api_docs(query, limit) if query.strip() else []
                    self._send_json(200, {"query": query, "results": hits})
                    return

            self._send_json(404, {"error": f"Route not found: {path}"})
        except CADError as exc:
            self._send_json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:
            self._send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = urllib.parse.parse_qs(parsed.query)

        try:
            if path == "/api/shutdown":
                self._send_json(200, {"ok": True, "message": "Bridge shutting down."})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return

            body = self._read_json_body()

            if path == "/api/inspect-file":
                filename = str(body.get("filename") or "")
                data_b64 = str(body.get("data_b64") or "")
                if not filename or not data_b64:
                    raise CADError("Both 'filename' and 'data_b64' are required.")
                try:
                    raw = base64.b64decode(data_b64)
                except Exception as exc:
                    raise CADError(f"Invalid base64 file payload: {exc}") from exc
                if len(raw) > 50 * 1024 * 1024:
                    raise CADError("File exceeds 50 MB inspection limit.")
                self._send_json(200, {"ok": True, "inspection": inspect_cad_file(filename, raw)})
                return

            if path == "/mcp":
                req_id = body.get("id")
                method = body.get("method")
                params = body.get("params") or {}
                if method == "initialize":
                    self._send_json(
                        200,
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "result": {
                                "protocolVersion": "2024-11-05",
                                "capabilities": {"tools": {}},
                                "serverInfo": {"name": "Antigravity CAD Bridge", "version": VERSION},
                            },
                        },
                    )
                    return
                if method == "notifications/initialized":
                    self._send_json(200, {"jsonrpc": "2.0", "id": req_id, "result": {}})
                    return
                if method == "tools/list":
                    self._send_json(200, {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}})
                    return
                if method == "tools/call":
                    tool_name = str(params.get("name") or "")
                    tool_args = dict(params.get("arguments") or {})
                    try:
                        res = _dispatch_mcp_tool(self.server.hub, tool_name, tool_args)
                        self._send_json(200, {"jsonrpc": "2.0", "id": req_id, "result": res})
                    except CADError as exc:
                        self._send_json(
                            200,
                            {
                                "jsonrpc": "2.0",
                                "id": req_id,
                                "result": {"isError": True, "content": [{"type": "text", "text": str(exc)}]},
                            },
                        )
                    return
                self._send_json(
                    200,
                    {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}},
                )
                return

            parts = [p for p in path.split("/") if p]
            if len(parts) == 4 and parts[0] == "api" and parts[1] == "engines":
                engine_id, action = parts[2], parts[3]
                adapter = self.server.hub.get(engine_id)
                if action == "start":
                    self._send_json(200, adapter.start())
                    return
                if action == "variables":
                    values = body.get("values")
                    if not isinstance(values, dict) or not values:
                        raise CADError("'values' object is required.")
                    self._send_json(200, adapter.set_variables(values))
                    return
                if action == "execute":
                    code = body.get("code")
                    if not isinstance(code, str) or not code.strip():
                        raise CADError("'code' string is required.")
                    mode = str(body.get("mode") or "python")
                    timeout = int(body.get("timeout") or 180)
                    self._send_json(200, adapter.execute_code(code, mode=mode, timeout=timeout))
                    return
                if action == "capture":
                    views = body.get("views") or ["isometric"]
                    self._send_json(200, adapter.capture_views(list(views)))
                    return
                if action == "preview-stl":
                    stl_bytes = adapter.preview_stl()
                    if (qs.get("encoding") or [""])[0] == "base64":
                        self._send_json(
                            200,
                            {
                                "ok": True,
                                "bytes": len(stl_bytes),
                                "stl_b64": base64.b64encode(stl_bytes).decode("ascii"),
                            },
                        )
                    else:
                        self._send_bytes(200, "application/octet-stream", stl_bytes)
                    return
                if action == "open":
                    file_path = str(body.get("path") or "")
                    if not file_path:
                        raise CADError("'path' is required.")
                    self._send_json(200, adapter.open_file(file_path))
                    return
                if action == "save":
                    file_path = str(body.get("path") or "")
                    if not file_path:
                        raise CADError("'path' is required.")
                    self._send_json(200, adapter.save_or_export(file_path, overwrite=bool(body.get("overwrite", False))))
                    return

            self._send_json(404, {"error": f"Route not found: {path}"})
        except CADError as exc:
            self._send_json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:
            self._send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})


def create_bridge_server(port: int = DEFAULT_PORT, hub: CADHub | None = None, strict_port: bool = False) -> BridgeServer:
    """Bind BridgeServer on 127.0.0.1, falling back across nearby ports if default is busy."""
    hub = hub or CADHub()
    if strict_port or port == 0:
        return BridgeServer(("127.0.0.1", port), hub)
    for candidate in range(port, port + 20):
        try:
            return BridgeServer(("127.0.0.1", candidate), hub)
        except OSError:
            continue
    return BridgeServer(("127.0.0.1", 0), hub)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Antigravity CAD Bridge for SOLIDWORKS & multi-CAD.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"Port on 127.0.0.1 (default {DEFAULT_PORT})")
    parser.add_argument("--strict-port", action="store_true", help="Fail instead of falling back if port is busy")
    parser.add_argument("--no-browser", "--headless", action="store_true", dest="no_browser", help="Do not open browser")
    parser.add_argument("--check", action="store_true", help="Print detected CAD engines JSON and exit")
    args = parser.parse_args(argv)

    hub = CADHub()
    if args.check:
        print(json.dumps({"version": VERSION, "engines": hub.list_engines()}, indent=2))
        return 0

    server = create_bridge_server(port=args.port, hub=hub, strict_port=args.strict_port)
    url = f"http://127.0.0.1:{server.server_port}"

    engines = hub.list_engines()
    installed = [e["name"] + (" [LIVE]" if e["running"] and e["kind"] == "com" else "") for e in engines if e["installed"]]

    print("=" * 64)
    print(f"  ANTIGRAVITY CAD BRIDGE v{VERSION}")
    print("=" * 64)
    print(f"  Studio UI   : {url}")
    print(f"  Download    : {url}/download")
    print(f"  MCP Endpoint: {url}/mcp")
    print(f"  Detected CAD: {', '.join(installed) if installed else 'None installed (File & Parametric modes active)'}")
    print(f"  Workdir     : {WORKDIR}")
    print("  Press Ctrl+C to stop.")
    print("=" * 64)
    sys.stdout.flush()

    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever(poll_interval=0.4)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

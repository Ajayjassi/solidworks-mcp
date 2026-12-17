"""Tests for multi-CAD adapters, pure-Python CAD file inspection, and the HTTP/MCP bridge."""
import base64
import json
import os
import struct
import sys
import threading
import urllib.request
import winreg

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from swmcp import bridge, cad_adapters  # noqa: E402


def _make_cube_binary_stl(size: float = 10.0) -> bytes:
    """Create a valid 12-triangle watertight binary STL cube of side `size`."""
    s = size
    faces = [
        ((0, 0, 0), (s, s, 0), (s, 0, 0)), ((0, 0, 0), (0, s, 0), (s, s, 0)),
        ((0, 0, s), (s, 0, s), (s, s, s)), ((0, 0, s), (s, s, s), (0, s, s)),
        ((0, 0, 0), (s, 0, 0), (s, 0, s)), ((0, 0, 0), (s, 0, s), (0, 0, s)),
        ((0, s, 0), (s, s, s), (s, s, 0)), ((0, s, 0), (0, s, s), (s, s, s)),
        ((0, 0, 0), (0, 0, s), (0, s, s)), ((0, 0, 0), (0, s, s), (0, s, 0)),
        ((s, 0, 0), (s, s, 0), (s, s, s)), ((s, 0, 0), (s, s, s), (s, 0, s)),
    ]
    buf = bytearray(84 + len(faces) * 50)
    buf[:12] = b"CubeTestSTL "
    struct.pack_into("<I", buf, 80, len(faces))
    off = 84
    for a, b, c in faces:
        struct.pack_into("<12fH", buf, off, 0.0, 0.0, 0.0, *a, *b, *c, 0)
        off += 50
    return bytes(buf)


def test_resolve_com_exe_strips_flags_and_quotes(monkeypatch, tmp_path):
    fake_exe = tmp_path / "acad.exe"
    fake_exe.write_bytes(b"MZ")

    def fake_query(_root, subkey):
        if subkey.endswith(r"\CLSID"):
            return "{TEST-GUID}"
        if subkey.endswith(r"\LocalServer32"):
            return f'"{fake_exe}" /Automation'
        raise OSError("not found")

    monkeypatch.setattr(winreg, "QueryValue", fake_query)
    assert cad_adapters.resolve_com_exe("AutoCAD.Application") == str(fake_exe)

    def fake_query_unquoted(_root, subkey):
        if subkey.endswith(r"\CLSID"):
            return "{TEST-GUID}"
        return f"{fake_exe} /Automation"

    monkeypatch.setattr(winreg, "QueryValue", fake_query_unquoted)
    assert cad_adapters.resolve_com_exe("AutoCAD.Application") == str(fake_exe)


def test_inspect_cad_file_formats():
    # Binary STL (10mm cube -> 1000 mm3, 600 mm2)
    stl_bin = _make_cube_binary_stl(10.0)
    res_bin = cad_adapters.inspect_cad_file("cube.stl", stl_bin)
    assert res_bin["triangles"] == 12
    assert res_bin["bbox_mm"] == [10.0, 10.0, 10.0]
    assert res_bin["volume_mm3"] == pytest.approx(1000.0, rel=1e-3)
    assert res_bin["surface_area_mm2"] == pytest.approx(600.0, rel=1e-3)

    # ASCII STL
    ascii_stl = b"solid tri\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 10 0 0\nvertex 0 5 0\nendloop\nendfacet\nendsolid tri\n"
    res_ascii = cad_adapters.inspect_cad_file("tri.stl", ascii_stl)
    assert res_ascii["format"] == "ASCII STL"
    assert res_ascii["triangles"] == 1
    assert res_ascii["bbox_mm"] == [10.0, 5.0, 0.0]

    # OBJ
    obj = b"o Bracket\nv 0 0 0\nv 20 0 0\nv 20 10 5\nf 1 2 3\n"
    res_obj = cad_adapters.inspect_cad_file("part.obj", obj)
    assert res_obj["vertices"] == 3 and res_obj["faces"] == 1
    assert res_obj["groups"] == ["Bracket"]
    assert res_obj["bbox_mm"] == [20.0, 10.0, 5.0]

    # STEP
    step = b"ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('STEP AP214'),'2;1');\nFILE_NAME('flange.step','2026-01-01',(''),(''),'','','');\nFILE_SCHEMA(('AUTOMOTIVE_DESIGN'));\nENDSEC;\nDATA;\n#10=MANIFOLD_SOLID_BREP('Body',#11);\n#12=ADVANCED_FACE('',(),#13,.T.);\nENDSEC;\nEND-ISO-10303-21;"
    res_step = cad_adapters.inspect_cad_file("flange.step", step)
    assert res_step["schema"] == "AUTOMOTIVE_DESIGN"
    assert res_step["top_entities"]["MANIFOLD_SOLID_BREP"] == 1

    # DXF
    dxf = b"0\nSECTION\n2\nHEADER\n9\n$ACADVER\n1\nAC1032\n0\nENDSEC\n0\nSECTION\n2\nTABLES\n0\nTABLE\n2\nLAYER\n0\nLAYER\n2\nOUTLINE\n0\nENDTAB\n0\nENDSEC\n0\nSECTION\n2\nENTITIES\n0\nLINE\n8\nOUTLINE\n10\n0\n20\n0\n11\n50\n21\n0\n0\nCIRCLE\n8\nOUTLINE\n10\n25\n20\n25\n40\n5\n0\nENDSEC\n0\nEOF\n"
    res_dxf = cad_adapters.inspect_cad_file("plate.dxf", dxf)
    assert "AC1032" in res_dxf["format"]
    assert "OUTLINE" in res_dxf["layers"]
    assert res_dxf["entities_by_type"] == {"LINE": 1, "CIRCLE": 1}


def test_bridge_http_and_mcp_endpoints():
    srv = bridge.create_bridge_server(port=0, strict_port=True)
    th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{srv.server_port}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    try:
        # 1. GET /
        with opener.open(f"{base}/") as r:
            assert r.status == 200
            html = r.read().decode("utf-8")
            assert "Antigravity CAD Studio" in html

        # 2. GET /download
        with opener.open(f"{base}/download") as r:
            assert r.status == 200
            assert 'filename="Antigravity-CAD-Studio.html"' in r.headers.get("Content-Disposition", "")

        # 3. OPTIONS /api/health (CORS + Private Network Access)
        req = urllib.request.Request(f"{base}/api/health", method="OPTIONS")
        with opener.open(req) as r:
            assert r.status == 204
            assert r.headers.get("Access-Control-Allow-Origin") == "*"
            assert r.headers.get("Access-Control-Allow-Private-Network") == "true"

        # 4. GET /api/health & /api/engines
        with opener.open(f"{base}/api/health") as r:
            health = json.loads(r.read())
            assert health["ok"] is True and health["port"] == srv.server_port

        with opener.open(f"{base}/api/engines") as r:
            engines = json.loads(r.read())["engines"]
            ids = [e["id"] for e in engines]
            assert {"solidworks", "autocad", "inventor", "solidedge", "rhino", "freecad", "blender", "openscad"} <= set(ids)

        # 5. POST /api/inspect-file
        stl_b64 = base64.b64encode(_make_cube_binary_stl(5.0)).decode("ascii")
        inspect_req = urllib.request.Request(
            f"{base}/api/inspect-file",
            data=json.dumps({"filename": "c5.stl", "data_b64": stl_b64}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(inspect_req) as r:
            insp = json.loads(r.read())["inspection"]
            assert insp["triangles"] == 12 and insp["bbox_mm"] == [5.0, 5.0, 5.0]

        # 6. POST /mcp initialize, tools/list, tools/call
        def mcp_call(payload):
            r = urllib.request.Request(
                f"{base}/mcp",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with opener.open(r) as resp:
                return json.loads(resp.read())

        init_res = mcp_call({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        assert init_res["result"]["serverInfo"]["name"] == "Antigravity CAD Bridge"

        list_res = mcp_call({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tool_names = {t["name"] for t in list_res["result"]["tools"]}
        assert {"list_cad_engines", "get_cad_status", "execute_cad_code", "search_api_docs"} <= tool_names

        call_res = mcp_call({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "list_cad_engines", "arguments": {}},
        })
        listed = json.loads(call_res["result"]["content"][0]["text"])
        assert len(listed) == 8
    finally:
        srv.shutdown()
        srv.server_close()

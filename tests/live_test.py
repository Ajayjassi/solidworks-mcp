"""Live test through the real server and the real SolidWorks: python live_test.py <extension folder> <output folder>

Makes its own part, checks it against hand calculations, and closes only that part.
"""
import base64
import json
import math
import os
import sys
import time

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

EXT, OUT = (os.path.abspath(p) for p in sys.argv[1:3])
HOLES = 4 * math.pi * 4 ** 2 * 10

BUILD = """
cad.part()
cad.var("W", 100); cad.var("D", 60); cad.var("T", 10)
with cad.sketch("Top Plane", "Sk_Base") as s:
    s.rect(0, 0, 100, 60, var_w="W", var_h="D")
cad.extrude(10, "Base", var="T")
with cad.sketch("Top Plane", "Sk_Holes") as s:
    for x in (-40, 40):
        for y in (-20, 20):
            s.circle(x, y, 8)
cad.cut(0, "Holes", through_all=True)
cad.material("6061-T6 (SS)")
result = cad.mass()
"""


async def main():
    os.makedirs(OUT, exist_ok=True)
    part = os.path.join(OUT, f"LiveTest_{int(time.time())}.SLDPRT")
    params = StdioServerParameters(command="uv", args=["run", "--directory", EXT, "solidworks-mcp"])
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()

        async def call(tool, fail=False, **args):
            t = time.time()
            reply = await client.call_tool(tool, args)
            text = next((c.text for c in reply.content if c.type == "text"), "")
            print(f"{tool}: {time.time() - t:.1f} s {'ERROR' if reply.isError else ''} {text[:700]}", flush=True)
            assert reply.isError == fail, text
            return reply, text

        def near(value, expected):
            assert abs(value - expected) / expected < 0.001, (value, expected)

        await call("get_status")
        for _ in range(4):  # a slow PC needs more than one wait, as Claude would do
            if not (await client.call_tool("start_solidworks", {})).isError:
                break
        await call("start_solidworks")
        _, text = await call("execute_solidworks_code", code=BUILD)
        built = json.loads(text)
        assert built["ok"] and "Holes" in built["features_added"] and "feature_errors" not in built, built
        near(built["result"]["volume_mm3"], 60000 - HOLES)
        _, text = await call("set_variables", values={"W": 120})
        assert json.loads(text)["feature_errors"] == []
        _, text = await call("get_document_summary")
        summary = json.loads(text)
        # SOLIDWORKS 2027 defaults to a Z-up part template, which permutes the X/Y/Z extents
        # relative to the Y-up template used by older versions. Compare the sorted extents so
        # the same live test runs on both template orientations.
        assert sorted(summary["bbox_mm"]) == [10.0, 60.0, 120.0], summary["bbox_mm"]
        near(summary["volume_mm3"], 72000 - HOLES)
        near(summary["mass_kg"], (72000 - HOLES) * 2.7e-6)
        assert summary["variables"]["W"] == "120mm", summary["variables"]
        _, text = await call("get_feature_detail", name="Base")
        assert [d["value"] for d in json.loads(text)["dimensions"]] == [10.0, 120.0, 60.0]
        reply, _ = await call("capture_views", views=["isometric", "top"])
        pictures = [c for c in reply.content if c.type == "image"]
        assert len(pictures) == 2
        for i, c in enumerate(pictures):
            with open(os.path.join(OUT, f"view{i}.png"), "wb") as f:
                f.write(base64.b64decode(c.data))
        _, text = await call("execute_solidworks_code", code="x = 1\ncad.extrude(5, 'Bad', sketch='nope')")
        assert "on line 2" in text
        await call("save_or_export", path=part)
        await call("save_or_export", path=part, fail=True)
        await call("save_or_export", path=part.replace(".SLDPRT", ".step"))
        await call("execute_solidworks_code", code=f"sw.CloseDoc({os.path.basename(part)!r})")
        await call("get_status")
    print("LIVE TEST PASSED")


anyio.run(main)

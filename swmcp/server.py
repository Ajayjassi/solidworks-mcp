"""MCP tools that let Claude build and inspect models in the running SolidWorks."""
import functools
import io
import json
import os
import re
import time

import anyio
from mcp.server.fastmcp import FastMCP, Image
from mcp.types import ToolAnnotations

from . import api_docs
from .session import Session, SolidWorksError, launch, process_exists

MAX_TEXT = 20_000
WORKDIR = os.path.join(os.path.expanduser("~"), "Documents", "SolidWorks MCP")
DOC_TYPES = {1: "part", 2: "assembly", 3: "drawing"}
NATIVE = {1: ".sldprt", 2: ".sldasm", 3: ".slddrw"}
EXPORTS = {1: {".step", ".stp", ".stl", ".igs", ".x_t", ".pdf"}, 2: {".step", ".stp", ".stl", ".igs", ".x_t", ".pdf"},
           3: {".pdf", ".dxf", ".dwg"}}
LENGTH_UNITS = {0: "mm", 1: "cm", 2: "m", 3: "in", 4: "ft"}

INSTRUCTIONS = """These tools build and edit real, parametric models in SolidWorks running on the user's PC.

Workflow
1. get_status. If SolidWorks is not running, call start_solidworks.
2. Tell the user your plan in a few lines: features in order, with key dimensions. Choose sensible dimensions
   yourself when the request leaves them open, and say what you chose. Then build without waiting for a reply.
3. Start new work in a new part (cad.part()). Change the user's open document only when they ask for that.
4. Put key dimensions in global variables and name every sketch and feature.
5. Build in small steps with execute_solidworks_code, a few related features per call. On an error, fix that step
   only: earlier features still exist, so do not rebuild from the start.
6. capture_views, look at the images critically, and fix what is wrong before saying it is done.
7. get_document_summary to check feature errors, size and mass, then save_or_export. Tell the user the file path.
To resize an existing model, read get_document_summary, then use set_variables.

Python scope (persists between calls): sw = ISldWorks, doc = active document, cad = helpers below, math.
Assign JSON-friendly data to `result` to get it back. All cad.* numbers are millimetres (1 in = 25.4) and degrees.

cad.part(units="mm")                     new part; units="in" shows inches to the user
cad.var("W", 100)                        global variable in mm; text sets any unit or formula: cad.var("W", "2in"),
                                         cad.var("Inside", '"W" - 2 * "Wall"'). Define variables before using them.
cad.vars()                               all equations and their values
cad.plane("Top Plane", 40, "Plane_Lid")  offset plane; flip=True for the other side
with cad.sketch("Top Plane", "Sk_Base") as s:      closes itself at the end of the block
    s.rect(cx, cy, w, h, var_w="W", var_h="D")     centre and size; var_* add a dimension tied to that variable
    s.circle(cx, cy, diameter, var="Bore")
    s.polygon(cx, cy, sides, d_across_corners, angle_deg=0)
    s.line(x1, y1, x2, y2); s.polyline([(x, y), ...], closed=True); s.centerline(x1, y1, x2, y2)
    s.arc(cx, cy, x1, y1, x2, y2, ccw=True); s.spline([(x, y), ...])
cad.extrude(depth, "Base", var="T")      last sketch, or sketch="Sk_Base"; both=True mid-plane; reverse=True
cad.cut(depth, "Pocket")                 through_all=True, both=True, reverse=True, var=...
cad.revolve("Dome", angle_deg=360)       sketch needs one centerline and a closed profile on one side; cut=True removes
cad.fillet_feature_edges("Base", 2, "Round")       rounds all edges of that feature's faces
cad.material("6061-T6 (SS)")             name from the "SOLIDWORKS Materials" library
cad.features(); cad.mass()               feature list; volume in mm3 and bounding box
cad.assembly(); cad.add_component(path, x, y, z)   insert saved parts
cad.drawing(part_path, pdf_path=None)    3-view drawing of a saved part

Axes: +Y is up. Top Plane sketch (x, y) = model (X, -Z) and extrudes upward. Front Plane (x, y) = (X, Y), extrudes
toward +Z. Right Plane (x, y) = (-Z, Y). Extrudes and blind cuts follow the plane's normal. To cut into a top face,
sketch on a plane at that face and use reverse=True. If a cut fails because it removes nothing, flip reverse once.

For anything else (shell, sweep, loft, patterns, chamfer, mates, hole wizard) use the SolidWorks API through sw and
doc, and look up the exact signature with search_api_docs first. The raw API uses metres and radians. In pywin32,
read no-argument members without parentheses (doc.GetTitle, doc.FeatureManager), and pass
win32com.client.VARIANT(pythoncom.VT_DISPATCH, None) for an empty object argument.
Never close, overwrite or save the user's own documents unless they ask."""

mcp = FastMCP("SolidWorks", instructions=INSTRUCTIONS)
session = Session()
READ = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
CHANGE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
RISKY = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False)


def clip(text):
    text = str(text)
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + f"\n[cut: {len(text) - MAX_TEXT} more characters]"


async def on_sw(label, fn, timeout=120, wait=45):
    """Run fn on the COM thread without blocking the MCP event loop."""
    return await anyio.to_thread.run_sync(functools.partial(session.call, label, fn, timeout, wait))


def _call(*args):
    from .swkit import _call as call
    return call(*args)


def _wrap(items):
    import win32com.client as wc
    return [wc.Dispatch(i) if type(i).__name__ == "PyIDispatch" else i for i in items or ()]


def _error_of(feature):
    import pythoncom
    import win32com.client as wc
    warning = wc.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
    code = feature.GetErrorCode2(warning)
    return {"code": code, "warning_only": bool(warning.value)} if code else None


def walk(doc, limit=400):
    out, f = [], _call(doc, "FirstFeature")
    while f is not None and len(out) < limit:
        out.append(f)
        f = _call(f, "GetNextFeature")
    return out


def modelled(doc):
    """Features without the fixed folders every SolidWorks document has."""
    return [f for f in walk(doc) if not re.search("Folder|DetailCabinet|OriginProfile", _call(f, "GetTypeName2"))]


def feature_errors(doc):
    return [{"feature": _call(f, "Name"), **err} for f in walk(doc) if (err := _error_of(f))]


def variables(doc):
    """{name: (equation index, expression)} for global variables only, not dimension links."""
    eqm = _call(doc, "GetEquationMgr")
    out = {}
    for i in range((_call(eqm, "GetCount") or 0) if eqm is not None else 0):
        match = re.match(r'\s*"([^"@]+)"\s*=\s*(.+)', _call(eqm, "Equation", i), re.S)
        if match:
            out[match[1]] = (i, match[2].strip())
    return out


def describe(doc):
    kind = _call(doc, "GetType")
    return {"title": _call(doc, "GetTitle"), "type": DOC_TYPES.get(kind, str(kind)),
            "path": _call(doc, "GetPathName") or "(not saved)"}


@mcp.tool(annotations=READ)
async def get_status() -> dict:
    """Check whether SolidWorks is running, its version and the open documents. Never starts SolidWorks."""
    def work():
        try:
            sw, doc = session.attach()
        except SolidWorksError as e:
            return {"running": False, "message": str(e)}
        return {"running": True, "version": _call(sw, "RevisionNumber"), "active": describe(doc) if doc else None,
                "open_documents": [describe(d) for d in _wrap(_call(sw, "GetDocuments"))][:40]}
    return await on_sw("get_status", work, 30, 5)


@mcp.tool(annotations=CHANGE)
async def start_solidworks() -> dict:
    """Open SolidWorks if it is not running, and wait until it is ready (can take a minute or more)."""
    def ready():
        try:
            sw, _ = session.attach()
            return _call(sw, "RevisionNumber") if sw.StartupProcessCompleted else None
        except Exception:  # still loading: not registered yet, or rejecting calls
            return None
    version = await on_sw("start_solidworks", ready, 60)
    if not version and not await anyio.to_thread.run_sync(process_exists):
        launch()
    end = time.monotonic() + 170
    while not version and time.monotonic() < end:
        await anyio.sleep(3)
        version = await on_sw("start_solidworks", ready, 60)
    if not version:
        raise SolidWorksError("SolidWorks is still starting, or a window in it needs the user. Check get_status shortly.")
    return {"running": True, "version": version}


@mcp.tool(annotations=READ)
async def get_document_summary() -> str:
    """Summarize the active document: units, global variables, feature tree with errors, and size and mass for a part."""
    def work():
        _, doc = session.document()
        info = describe(doc)
        info["length_unit"] = LENGTH_UNITS.get(doc.GetUserPreferenceIntegerValue(254), "other")
        info["variables"] = {name: expr for name, (_, expr) in variables(doc).items()}
        info["features"] = [{"name": _call(f, "Name"), "type": _call(f, "GetTypeName2"),
                             **({"suppressed": True} if _call(f, "IsSuppressed") else {}),
                             **({"error": err} if (err := _error_of(f)) else {})} for f in modelled(doc)]
        if info["type"] == "part":
            info.update(session.cad.mass())
            mass = _call(doc.Extension, "CreateMassProperty")
            if mass is not None:
                info["mass_kg"] = round(mass.Mass, 5)
            info["material"] = (doc.MaterialIdName or "").split("|")[1:2] or "none"
        return clip(json.dumps(info, default=str))
    return await on_sw("get_document_summary", work)


@mcp.tool(annotations=READ)
async def get_feature_detail(name: str) -> dict:
    """Show one feature by name: its type, dimensions (mm or degrees), parents and children."""
    def work():
        _, doc = session.document()
        f = next((f for f in walk(doc, 5000) if _call(f, "Name") == name), None) or doc.FeatureByName(name)
        if f is None:
            raise SolidWorksError(f"No feature named '{name}'. See get_document_summary.")
        dims, dd = [], _call(f, "GetFirstDisplayDimension")
        while dd is not None and len(dims) < 200:
            d = _call(dd, "GetDimension2", 0)
            value, kind = d.SystemValue, _call(d, "GetType")  # swDimensionParamType: 0 length, 1 angle, 2 count
            value, unit = {0: (value * 1000, "mm"), 1: (value * 57.29577951308232, "deg")}.get(kind, (value, "count"))
            dims.append({"name": d.FullName, "value": round(value, 5), "unit": unit})
            dd = f.GetNextDisplayDimension(dd)
        return {"name": name, "type": _call(f, "GetTypeName2"), "dimensions": dims, "error": _error_of(f),
                "parents": [_call(p, "Name") for p in _wrap(_call(f, "GetParents"))],
                "children": [_call(c, "Name") for c in _wrap(_call(f, "GetChildren"))]}
    return await on_sw("get_feature_detail", work)


@mcp.tool(annotations=RISKY)
async def execute_solidworks_code(code: str, timeout_seconds: int = 225) -> str:
    """Run Python in the live SolidWorks session to build or change models, with sw, doc, cad and math available.

    This is real code running on the user's PC with their permissions, not a sandbox. Variables persist between
    calls. Assign JSON-friendly data to `result` to return it. On an error, features made before it remain.
    """
    def work():
        sw, doc = session.attach()
        before = {_call(f, "Name") for f in walk(doc)} if doc is not None else set()
        title = _call(doc, "GetTitle") if doc is not None else None
        try:
            open_before = {_call(d, "GetTitle") for d in _wrap(_call(sw, "GetDocuments"))}
        except Exception:
            open_before = set()
        stdout, result, error = session.execute(code)
        reply = {"ok": error is None}
        if error:
            reply["error"] = error
        if stdout:
            reply["stdout"] = stdout[:MAX_TEXT // 2]
        if result is not None:
            reply["result"] = result
        doc = sw.ActiveDoc
        if doc is not None:
            active = _call(doc, "GetTitle")
            reply["active_document"] = active
            if active == title:
                skip = before
                added = [n for f in modelled(doc) if (n := _call(f, "Name")) not in skip]
            elif active in open_before:
                added = []  # switched back to a document that was already open; its features are not new
            else:
                added = [n for f in modelled(doc) if (n := _call(f, "Name"))]
            reply["features_added"] = added[-40:]
            if errors := feature_errors(doc):
                reply["feature_errors"] = errors
        return clip(json.dumps(reply, default=repr))
    return await on_sw("execute_solidworks_code", work, max(5, min(timeout_seconds, 900)))


@mcp.tool(annotations=RISKY)
async def set_variables(values: dict[str, float | str]) -> dict:
    """Change existing global variables and rebuild the active document.

    A number keeps the variable's current unit. Text sets the unit or a formula, for example "2.5in" or '"W" / 2'.
    """
    def work():
        import pythoncom
        _, doc = session.document()
        known, new = variables(doc), {}
        for name, value in values.items():
            if name not in known:
                raise SolidWorksError(f"No variable '{name}'. Existing: {', '.join(known) or 'none'}")
            if not isinstance(value, str):
                literal = re.fullmatch(r"[-+]?[\d.]+(?:[eE][-+]?\d+)?\s*([a-zA-Z]*)", known[name][1])
                if not literal:
                    raise SolidWorksError(f"'{name}' is the formula {known[name][1]}; pass text to replace it.")
                value = f"{value:.10g}{literal[1]}"
            new[name] = value
        eqm = _call(doc, "GetEquationMgr")
        put = eqm._oleobj_.GetIDsOfNames("Equation")  # a parameterized property: late binding cannot assign it
        for name, value in new.items():
            eqm._oleobj_.Invoke(put, 0, pythoncom.DISPATCH_PROPERTYPUT, 0, known[name][0], f'"{name}" = {value}')
        rebuilt = doc.ForceRebuild3(False)
        return {"variables": {n: e for n, (_, e) in variables(doc).items()}, "rebuilt": bool(rebuilt),
                "feature_errors": feature_errors(doc)}
    return await on_sw("set_variables", work)


@mcp.tool(annotations=READ)
async def capture_views(views: list[str] = ["isometric"]) -> list:
    """Return pictures of the active document. Views: isometric, front, back, left, right, top, bottom, trimetric,
    dimetric, or current. Use this to check the model visually."""
    def work():
        from PIL import Image as Picture
        from .swkit import VIEWS
        _, doc = session.document()
        bad = [v for v in views if v not in VIEWS and v != "current"]
        if bad:
            raise SolidWorksError(f"Unknown view {bad}. Use: current, {', '.join(VIEWS)}")
        out = []
        for view in views[:6]:
            path = session.cad.capture([view], restore=False)[0]
            try:
                with Picture.open(path) as bmp:
                    png = io.BytesIO()
                    bmp.save(png, "PNG")
            finally:
                os.remove(path)
            out += [view, Image(data=png.getvalue(), format="png")]
        return out
    return await on_sw("capture_views", work)


@mcp.tool(annotations=RISKY)
async def save_or_export(path: str, overwrite: bool = False) -> dict:
    """Save the active document, or export it, by file extension.

    Parts and assemblies: .sldprt/.sldasm, .step, .stl, .igs, .x_t, .pdf. Drawings: .slddrw, .pdf, .dxf, .dwg.
    A plain file name goes to Documents\\SolidWorks MCP. An existing file is replaced only with overwrite=true.
    """
    def work():
        _, doc = session.document()
        kind, ext = _call(doc, "GetType"), os.path.splitext(path)[1].lower()
        allowed = {NATIVE[kind]} | EXPORTS[kind]
        if ext not in allowed:
            raise SolidWorksError(f"A {DOC_TYPES[kind]} can be saved as: {', '.join(sorted(allowed))}")
        try:
            saved = session.cad.save(os.path.join(WORKDIR, path), overwrite=overwrite)
        except FileExistsError as e:
            raise SolidWorksError(f"{e}. Choose another name, or ask the user before using overwrite=true.")
        return {"saved": saved, "bytes": os.path.getsize(saved)}
    return await on_sw("save_or_export", work)


@mcp.tool(annotations=READ)
async def search_api_docs(query: str, limit: int = 8) -> list[dict]:
    """Look up SolidWorks API methods, their parameters, and constants by name, for example "FeatureFillet3",
    "IModelDoc2.Save3" or "swEndCondBlind". Read from the installed SolidWorks version; works with it closed."""
    return await anyio.to_thread.run_sync(api_docs.search, query, max(1, min(limit, 40)))

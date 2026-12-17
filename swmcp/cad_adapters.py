"""Multi-CAD engine adapters, COM STA worker, and pure-Python CAD file inspector.

Important: This module deliberately avoids importing `mcp` so standalone
executables built with PyInstaller stay lean and free of MCP transport issues.
"""
from __future__ import annotations

import base64
import contextlib
import glob
import io
import math
import os
import queue
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import traceback
import uuid
import winreg
from collections import Counter
from typing import Any

from . import api_docs
from .session import Session, SolidWorksError
from .swkit import VIEWS, _call

WORKDIR = os.path.join(os.path.expanduser("~"), "Documents", "SolidWorks MCP")

SW_DOC_TYPES = {1: "part", 2: "assembly", 3: "drawing"}
SW_NATIVE = {1: ".sldprt", 2: ".sldasm", 3: ".slddrw"}
SW_EXPORTS = {
    1: {".step", ".stp", ".stl", ".igs", ".x_t", ".pdf"},
    2: {".step", ".stp", ".stl", ".igs", ".x_t", ".pdf"},
    3: {".pdf", ".dxf", ".dwg"},
}
SW_LENGTH_UNITS = {0: "mm", 1: "cm", 2: "m", 3: "in", 4: "ft"}

ACAD_INSUNITS = {
    0: "unitless",
    1: "in",
    2: "ft",
    3: "mi",
    4: "mm",
    5: "cm",
    6: "m",
    7: "km",
}


class CADError(Exception):
    """Actionable error surfaced cleanly over HTTP / MCP."""


def resolve_com_exe(progid: str) -> str | None:
    """Resolve LocalServer32 executable path for a COM ProgID, stripping flags like /Automation."""
    try:
        clsid = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, progid + r"\CLSID")
        raw = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, rf"CLSID\{clsid}\LocalServer32")
    except OSError:
        return None
    if not raw:
        return None
    text = raw.strip()
    if text.startswith('"'):
        end = text.find('"', 1)
        if end != -1:
            candidate = text[1:end]
            return candidate if os.path.exists(candidate) else None
    match = re.search(r"(.+?\.exe)(?:\s|$)", text, re.IGNORECASE)
    candidate = match.group(1).strip('"').strip() if match else text.strip('"').strip()
    return candidate if candidate and os.path.exists(candidate) else None


def process_running(image_name: str) -> bool:
    """Check whether a Windows process with `image_name` is running."""
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {image_name}", "/NH"],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ).stdout
        return image_name.lower() in out.lower()
    except Exception:
        return False


def launch_via_explorer(exe_path: str) -> None:
    """Launch an application detached via explorer.exe so it outlives this bridge."""
    if not exe_path or not os.path.exists(exe_path):
        raise CADError("Application executable was not found on this PC.")
    subprocess.Popen(
        ["explorer.exe", exe_path],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _wrap_com(items: Any) -> list[Any]:
    import win32com.client as wc

    return [wc.Dispatch(i) if type(i).__name__ == "PyIDispatch" else i for i in items or ()]


def _sw_error_of(feature: Any) -> dict[str, Any] | None:
    import pythoncom
    import win32com.client as wc

    warning = wc.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
    code = feature.GetErrorCode2(warning)
    return {"code": code, "warning_only": bool(warning.value)} if code else None


def _sw_walk(doc: Any, limit: int = 400) -> list[Any]:
    out, f = [], _call(doc, "FirstFeature")
    while f is not None and len(out) < limit:
        out.append(f)
        f = _call(f, "GetNextFeature")
    return out


def _sw_modelled(doc: Any) -> list[Any]:
    return [f for f in _sw_walk(doc) if not re.search("Folder|DetailCabinet|OriginProfile", _call(f, "GetTypeName2"))]


def _sw_feature_errors(doc: Any) -> list[dict[str, Any]]:
    return [{"feature": _call(f, "Name"), **err} for f in _sw_walk(doc) if (err := _sw_error_of(f))]


def _sw_variables(doc: Any) -> dict[str, tuple[int, str]]:
    eqm = _call(doc, "GetEquationMgr")
    out: dict[str, tuple[int, str]] = {}
    for i in range((_call(eqm, "GetCount") or 0) if eqm is not None else 0):
        match = re.match(r'\s*"([^"@]+)"\s*=\s*(.+)', _call(eqm, "Equation", i), re.S)
        if match:
            out[match[1]] = (i, match[2].strip())
    return out


def _sw_describe(doc: Any) -> dict[str, str]:
    kind = _call(doc, "GetType")
    return {
        "title": _call(doc, "GetTitle"),
        "type": SW_DOC_TYPES.get(kind, str(kind)),
        "path": _call(doc, "GetPathName") or "(not saved)",
    }


class STASession:
    """Dedicated single-threaded COM STA worker with busy/timeout protection."""

    def __init__(self, progid: str, scope_var: str = "app"):
        self.progid = progid
        self.scope_var = scope_var
        self.jobs: queue.Queue = queue.Queue()
        self.lock = threading.Condition()
        self.busy: tuple[str, float] | None = None
        self.scope: dict[str, Any] = {"math": math}
        self._last_app_id: int | None = None
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        import pythoncom

        pythoncom.CoInitialize()
        while True:
            fn, box, done = self.jobs.get()
            try:
                box["value"] = fn()
            except Exception as exc:
                box["error"] = exc
            with self.lock:
                self.busy = None
                self.lock.notify()
            done.set()

    def call(self, label: str, fn: Any, timeout: float = 120, wait: float = 30) -> Any:
        with self.lock:
            if not self.lock.wait_for(lambda: not self.busy, wait):
                name, since = self.busy  # type: ignore[misc]
                raise CADError(
                    f"CAD engine is still running '{name}' ({time.time() - since:.0f} s). "
                    "Close any open modal dialog in the CAD window and retry."
                )
            self.busy = (label, time.time())
        box: dict[str, Any] = {}
        done = threading.Event()
        self.jobs.put((fn, box, done))
        if not done.wait(timeout):
            raise CADError(
                f"'{label}' did not finish within {timeout:.0f} s and is still running in the CAD process."
            )
        if "error" in box:
            raise box["error"]
        return box["value"]

    def get_active(self) -> Any:
        import win32com.client as wc

        try:
            return wc.GetActiveObject(self.progid)
        except Exception:
            return None

    def execute_python(self, code: str, extra_scope: dict[str, Any]) -> tuple[str, Any, str | None]:
        self.scope.update(extra_scope)
        self.scope.setdefault("math", math)
        self.scope.pop("result", None)
        out = io.StringIO()
        error: str | None = None
        with contextlib.redirect_stdout(out):
            try:
                exec(compile(code, "<cell>", "exec"), self.scope)
            except SyntaxError as exc:
                error = f"SyntaxError on line {exc.lineno}: {exc.msg}"
            except BaseException as exc:
                lines = [f.lineno for f in traceback.extract_tb(exc.__traceback__) if f.filename == "<cell>"]
                error = f"{type(exc).__name__}{f' on line {lines[-1]}' if lines else ''}: {exc}"
        return out.getvalue(), self.scope.get("result"), error


class BaseCADAdapter:
    id: str = ""
    name: str = ""
    kind: str = "com"
    capabilities: list[str] = []

    def detect(self) -> dict[str, Any]:
        raise NotImplementedError

    def start(self) -> dict[str, Any]:
        raise CADError(f"Starting '{self.name}' is not supported.")

    def get_summary(self) -> dict[str, Any]:
        raise CADError(f"Document summary is not supported for '{self.name}'.")

    def get_feature_detail(self, name: str) -> dict[str, Any]:
        raise CADError(f"Feature inspection is not supported for '{self.name}'.")

    def set_variables(self, values: dict[str, float | str]) -> dict[str, Any]:
        raise CADError(f"Global variable updates are not supported for '{self.name}'.")

    def execute_code(self, code: str, mode: str = "python", timeout: int = 180) -> dict[str, Any]:
        raise CADError(f"Code execution is not supported for '{self.name}'.")

    def capture_views(self, views: list[str] | None = None) -> dict[str, Any]:
        raise CADError(f"Viewport capture is not supported for '{self.name}'.")

    def preview_stl(self) -> bytes:
        raise CADError(f"Live 3D STL preview is not supported for '{self.name}'.")

    def open_file(self, path: str) -> dict[str, Any]:
        raise CADError(f"Opening files is not supported for '{self.name}'.")

    def save_or_export(self, path: str, overwrite: bool = False) -> dict[str, Any]:
        raise CADError(f"Saving/exporting is not supported for '{self.name}'.")

    def search_api_docs(self, query: str, limit: int = 12) -> list[dict[str, Any]]:
        raise CADError(f"API doc search is not supported for '{self.name}'.")


class SolidWorksAdapter(BaseCADAdapter):
    id = "solidworks"
    name = "SOLIDWORKS"
    kind = "com"
    capabilities = [
        "status",
        "start",
        "summary",
        "feature_detail",
        "variables",
        "execute_python",
        "capture_views",
        "preview_stl",
        "open_file",
        "save_or_export",
        "api_docs",
    ]

    def __init__(self) -> None:
        self.session = Session()

    def detect(self) -> dict[str, Any]:
        exe = resolve_com_exe("SldWorks.Application")
        proc = process_running("SLDWORKS.exe")

        def probe() -> dict[str, Any]:
            try:
                sw, doc = self.session.attach()
            except SolidWorksError as exc:
                return {
                    "id": self.id,
                    "name": self.name,
                    "kind": self.kind,
                    "installed": bool(exe),
                    "exe_path": exe,
                    "process_running": proc,
                    "running": False,
                    "message": str(exc),
                    "active": None,
                    "open_documents": [],
                    "capabilities": self.capabilities,
                }
            return {
                "id": self.id,
                "name": self.name,
                "kind": self.kind,
                "installed": True,
                "exe_path": exe,
                "process_running": True,
                "running": True,
                "version": _call(sw, "RevisionNumber"),
                "active": _sw_describe(doc) if doc else None,
                "open_documents": [_sw_describe(d) for d in _wrap_com(_call(sw, "GetDocuments"))][:40],
                "capabilities": self.capabilities,
            }

        try:
            return self.session.call("detect", probe, timeout=20, wait=5)
        except SolidWorksError as exc:
            return {
                "id": self.id,
                "name": self.name,
                "kind": self.kind,
                "installed": bool(exe),
                "exe_path": exe,
                "process_running": proc,
                "running": False,
                "message": str(exc),
                "active": None,
                "open_documents": [],
                "capabilities": self.capabilities,
            }

    def start(self) -> dict[str, Any]:
        exe = resolve_com_exe("SldWorks.Application")
        if not exe:
            raise CADError("SOLIDWORKS is not installed on this PC.")

        def ready() -> str | None:
            try:
                sw, _ = self.session.attach()
                return _call(sw, "RevisionNumber") if sw.StartupProcessCompleted else None
            except Exception:
                return None

        version = self.session.call("start_solidworks", ready, timeout=45, wait=10)
        if not version and not process_running("SLDWORKS.exe"):
            launch_via_explorer(exe)
        deadline = time.monotonic() + 150
        while not version and time.monotonic() < deadline:
            time.sleep(3)
            version = self.session.call("start_solidworks", ready, timeout=45, wait=10)
        if not version:
            raise CADError("SOLIDWORKS is still starting, or a dialog in it needs attention.")
        return {"running": True, "version": version, "engine": self.id}

    def get_summary(self) -> dict[str, Any]:
        def work() -> dict[str, Any]:
            try:
                _, doc = self.session.document()
            except SolidWorksError as exc:
                raise CADError(str(exc)) from exc
            info: dict[str, Any] = _sw_describe(doc)
            info["engine"] = self.id
            info["length_unit"] = SW_LENGTH_UNITS.get(doc.GetUserPreferenceIntegerValue(254), "other")
            info["variables"] = {name: expr for name, (_, expr) in _sw_variables(doc).items()}
            info["features"] = [
                {
                    "name": _call(f, "Name"),
                    "type": _call(f, "GetTypeName2"),
                    **({"suppressed": True} if _call(f, "IsSuppressed") else {}),
                    **({"error": err} if (err := _sw_error_of(f)) else {}),
                }
                for f in _sw_modelled(doc)
            ]
            if info["type"] == "part":
                info.update(self.session.cad.mass())
                mass = _call(doc.Extension, "CreateMassProperty")
                if mass is not None:
                    info["mass_kg"] = round(mass.Mass, 5)
                mat = (doc.MaterialIdName or "").split("|")[1:2]
                info["material"] = mat[0] if mat else "none"
            return info

        try:
            return self.session.call("get_summary", work, timeout=90, wait=30)
        except SolidWorksError as exc:
            raise CADError(str(exc)) from exc

    def get_feature_detail(self, name: str) -> dict[str, Any]:
        def work() -> dict[str, Any]:
            try:
                _, doc = self.session.document()
            except SolidWorksError as exc:
                raise CADError(str(exc)) from exc
            f = next((item for item in _sw_walk(doc, 5000) if _call(item, "Name") == name), None) or doc.FeatureByName(name)
            if f is None:
                raise CADError(f"No feature named '{name}'.")
            dims, dd = [], _call(f, "GetFirstDisplayDimension")
            while dd is not None and len(dims) < 200:
                d = _call(dd, "GetDimension2", 0)
                value, kind = d.SystemValue, _call(d, "GetType")
                value, unit = {0: (value * 1000, "mm"), 1: (value * 57.29577951308232, "deg")}.get(kind, (value, "count"))
                dims.append({"name": d.FullName, "value": round(value, 5), "unit": unit})
                dd = f.GetNextDisplayDimension(dd)
            return {
                "name": name,
                "type": _call(f, "GetTypeName2"),
                "dimensions": dims,
                "error": _sw_error_of(f),
                "parents": [_call(p, "Name") for p in _wrap_com(_call(f, "GetParents"))],
                "children": [_call(c, "Name") for c in _wrap_com(_call(f, "GetChildren"))],
            }

        try:
            return self.session.call("get_feature_detail", work, timeout=60, wait=20)
        except SolidWorksError as exc:
            raise CADError(str(exc)) from exc

    def set_variables(self, values: dict[str, float | str]) -> dict[str, Any]:
        def work() -> dict[str, Any]:
            import pythoncom

            try:
                _, doc = self.session.document()
            except SolidWorksError as exc:
                raise CADError(str(exc)) from exc
            known = _sw_variables(doc)
            new: dict[str, str] = {}
            for name, value in values.items():
                if name not in known:
                    raise CADError(f"No variable '{name}'. Existing: {', '.join(known) or 'none'}")
                if not isinstance(value, str):
                    literal = re.fullmatch(r"[-+]?[\d.]+(?:[eE][-+]?\d+)?\s*([a-zA-Z]*)", known[name][1])
                    if not literal:
                        raise CADError(f"'{name}' is formula {known[name][1]}; pass text to replace it.")
                    value = f"{value:.10g}{literal[1]}"
                new[name] = value
            eqm = _call(doc, "GetEquationMgr")
            put = eqm._oleobj_.GetIDsOfNames("Equation")
            for name, value in new.items():
                eqm._oleobj_.Invoke(put, 0, pythoncom.DISPATCH_PROPERTYPUT, 0, known[name][0], f'"{name}" = {value}')
            rebuilt = doc.ForceRebuild3(False)
            return {
                "variables": {n: e for n, (_, e) in _sw_variables(doc).items()},
                "rebuilt": bool(rebuilt),
                "feature_errors": _sw_feature_errors(doc),
            }

        try:
            return self.session.call("set_variables", work, timeout=120, wait=30)
        except SolidWorksError as exc:
            raise CADError(str(exc)) from exc

    def execute_code(self, code: str, mode: str = "python", timeout: int = 180) -> dict[str, Any]:
        def work() -> dict[str, Any]:
            try:
                sw, doc = self.session.attach()
            except SolidWorksError as exc:
                raise CADError(str(exc)) from exc
            before = {_call(f, "Name") for f in _sw_walk(doc)} if doc is not None else set()
            title = _call(doc, "GetTitle") if doc is not None else None
            stdout, result, error = self.session.execute(code)
            reply: dict[str, Any] = {"ok": error is None, "engine": self.id}
            if error:
                reply["error"] = error
            if stdout:
                reply["stdout"] = stdout[:15_000]
            if result is not None:
                reply["result"] = result
            doc = sw.ActiveDoc
            if doc is not None:
                reply["active_document"] = _call(doc, "GetTitle")
                skip = before if reply["active_document"] == title else set()
                reply["features_added"] = [n for f in _sw_modelled(doc) if (n := _call(f, "Name")) not in skip][-40:]
                if errors := _sw_feature_errors(doc):
                    reply["feature_errors"] = errors
            return reply

        try:
            return self.session.call("execute_code", work, timeout=max(5, min(timeout, 600)), wait=30)
        except SolidWorksError as exc:
            raise CADError(str(exc)) from exc

    def capture_views(self, views: list[str] | None = None) -> dict[str, Any]:
        req_views = views or ["isometric"]

        def work() -> dict[str, Any]:
            from PIL import Image as Picture

            try:
                _, doc = self.session.document()
            except SolidWorksError as exc:
                raise CADError(str(exc)) from exc
            bad = [v for v in req_views if v not in VIEWS and v != "current"]
            if bad:
                raise CADError(f"Unknown view {bad}. Valid: current, {', '.join(VIEWS)}")
            images = []
            for view in req_views[:6]:
                path = self.session.cad.capture([view], restore=False)[0]
                try:
                    with Picture.open(path) as bmp:
                        buf = io.BytesIO()
                        bmp.save(buf, "PNG")
                        images.append({
                            "view": view,
                            "mime": "image/png",
                            "data_b64": base64.b64encode(buf.getvalue()).decode("ascii"),
                        })
                finally:
                    if os.path.exists(path):
                        os.remove(path)
            return {"engine": self.id, "title": _call(doc, "GetTitle"), "images": images}

        try:
            return self.session.call("capture_views", work, timeout=120, wait=30)
        except SolidWorksError as exc:
            raise CADError(str(exc)) from exc

    def preview_stl(self) -> bytes:
        def work() -> bytes:
            try:
                _, doc = self.session.document()
            except SolidWorksError as exc:
                raise CADError(str(exc)) from exc
            kind = _call(doc, "GetType")
            if kind not in (1, 2):
                raise CADError("Active document must be a Part or Assembly to preview 3D STL.")
            tmp_path = os.path.join(tempfile.gettempdir(), f"agy_sw_preview_{uuid.uuid4().hex}.stl")
            try:
                saved = self.session.cad.save(tmp_path, overwrite=True)
                with open(saved, "rb") as fh:
                    return fh.read()
            finally:
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass

        try:
            return self.session.call("preview_stl", work, timeout=120, wait=30)
        except SolidWorksError as exc:
            raise CADError(str(exc)) from exc

    def open_file(self, path: str) -> dict[str, Any]:
        full = os.path.abspath(path)
        if not os.path.exists(full):
            raise CADError(f"File not found: {full}")

        def work() -> dict[str, Any]:
            import pythoncom
            import win32com.client as wc

            try:
                sw, _ = self.session.attach()
            except SolidWorksError as exc:
                raise CADError(str(exc)) from exc
            ext = os.path.splitext(full)[1].lower()
            err = wc.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
            warn = wc.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
            if ext in (".sldprt", ".sldasm", ".slddrw"):
                doc_type = {".sldprt": 1, ".sldasm": 2, ".slddrw": 3}[ext]
                doc = sw.OpenDoc6(full, doc_type, 1, "", err, warn)
            else:
                imp = sw.GetImportFileData(full)
                doc = sw.LoadFile4(full, "", imp, err)
            if doc is None:
                raise CADError(f"SOLIDWORKS could not open {full} (error code {err.value}).")
            self.session.cad.doc = doc
            self.session.scope["doc"] = doc
            return {"opened": full, "document": _sw_describe(doc)}

        try:
            return self.session.call("open_file", work, timeout=120, wait=30)
        except SolidWorksError as exc:
            raise CADError(str(exc)) from exc

    def save_or_export(self, path: str, overwrite: bool = False) -> dict[str, Any]:
        def work() -> dict[str, Any]:
            try:
                _, doc = self.session.document()
            except SolidWorksError as exc:
                raise CADError(str(exc)) from exc
            kind = _call(doc, "GetType")
            ext = os.path.splitext(path)[1].lower()
            allowed = {SW_NATIVE[kind]} | SW_EXPORTS[kind]
            if ext not in allowed:
                raise CADError(f"A {SW_DOC_TYPES[kind]} can be saved as: {', '.join(sorted(allowed))}")
            target = path if os.path.isabs(path) else os.path.join(WORKDIR, path)
            try:
                saved = self.session.cad.save(target, overwrite=overwrite)
            except FileExistsError as exc:
                raise CADError(f"{exc}. Enable overwrite or choose another filename.") from exc
            return {"saved": saved, "bytes": os.path.getsize(saved)}

        try:
            return self.session.call("save_or_export", work, timeout=120, wait=30)
        except SolidWorksError as exc:
            raise CADError(str(exc)) from exc

    def search_api_docs(self, query: str, limit: int = 12) -> list[dict[str, Any]]:
        try:
            return api_docs.search(query, max(1, min(limit, 40)))
        except SolidWorksError as exc:
            raise CADError(str(exc)) from exc


class AutoCADAdapter(BaseCADAdapter):
    id = "autocad"
    name = "AutoCAD"
    kind = "com"
    capabilities = [
        "status",
        "start",
        "summary",
        "execute_python",
        "execute_command",
        "open_file",
        "save_or_export",
    ]

    def __init__(self) -> None:
        self.sta = STASession("AutoCAD.Application", "acad")

    def detect(self) -> dict[str, Any]:
        exe = resolve_com_exe("AutoCAD.Application")
        proc = process_running("acad.exe")

        def probe() -> dict[str, Any]:
            acad = self.sta.get_active()
            if acad is None:
                return {
                    "id": self.id,
                    "name": self.name,
                    "kind": self.kind,
                    "installed": bool(exe),
                    "exe_path": exe,
                    "process_running": proc,
                    "running": False,
                    "message": "AutoCAD is installed but not currently running." if exe else "AutoCAD is not installed.",
                    "active": None,
                    "open_documents": [],
                    "capabilities": self.capabilities,
                }
            docs = []
            try:
                for d in acad.Documents:
                    docs.append({"title": d.Name, "type": "dwg", "path": d.FullName or "(unsaved)"})
            except Exception:
                pass
            active = None
            try:
                if acad.Documents.Count > 0 and acad.ActiveDocument is not None:
                    d = acad.ActiveDocument
                    active = {"title": d.Name, "type": "dwg", "path": d.FullName or "(unsaved)"}
            except Exception:
                pass
            return {
                "id": self.id,
                "name": self.name,
                "kind": self.kind,
                "installed": True,
                "exe_path": exe,
                "process_running": True,
                "running": True,
                "version": str(getattr(acad, "Version", "")),
                "active": active,
                "open_documents": docs[:40],
                "capabilities": self.capabilities,
            }

        try:
            return self.sta.call("acad_detect", probe, timeout=15, wait=5)
        except CADError as exc:
            return {
                "id": self.id,
                "name": self.name,
                "kind": self.kind,
                "installed": bool(exe),
                "exe_path": exe,
                "process_running": proc,
                "running": False,
                "message": str(exc),
                "active": None,
                "open_documents": [],
                "capabilities": self.capabilities,
            }

    def start(self) -> dict[str, Any]:
        exe = resolve_com_exe("AutoCAD.Application")
        if not exe:
            raise CADError("AutoCAD is not installed on this PC.")

        def ready() -> str | None:
            acad = self.sta.get_active()
            if acad is None:
                return None
            try:
                return str(acad.Version)
            except Exception:
                return None

        ver = self.sta.call("acad_start", ready, timeout=20, wait=5)
        if not ver and not process_running("acad.exe"):
            launch_via_explorer(exe)
        deadline = time.monotonic() + 90
        while not ver and time.monotonic() < deadline:
            time.sleep(2.5)
            ver = self.sta.call("acad_start", ready, timeout=20, wait=5)
        if not ver:
            raise CADError("AutoCAD is still initializing or waiting on a startup prompt.")
        return {"running": True, "version": ver, "engine": self.id}

    def _require_doc(self) -> tuple[Any, Any]:
        acad = self.sta.get_active()
        if acad is None:
            raise CADError("AutoCAD is not running.")
        if acad.Documents.Count == 0 or acad.ActiveDocument is None:
            raise CADError("No drawing is open in AutoCAD.")
        return acad, acad.ActiveDocument

    def get_summary(self) -> dict[str, Any]:
        def work() -> dict[str, Any]:
            _, doc = self._require_doc()
            insunits = 0
            try:
                insunits = int(doc.GetVariable("INSUNITS"))
            except Exception:
                pass
            layers = []
            try:
                for lyr in doc.Layers:
                    layers.append({
                        "name": lyr.Name,
                        "color": lyr.Color,
                        "on": bool(lyr.LayerOn),
                        "frozen": bool(lyr.Freeze),
                        "locked": bool(lyr.Lock),
                    })
            except Exception:
                pass
            counts: Counter[str] = Counter()
            total_entities = 0
            try:
                ms = doc.ModelSpace
                total_entities = int(ms.Count)
                for i in range(min(total_entities, 5000)):
                    ent = ms.Item(i)
                    counts[str(ent.ObjectName)] += 1
            except Exception:
                pass
            ext = {}
            try:
                emin = list(doc.GetVariable("EXTMIN"))
                emax = list(doc.GetVariable("EXTMAX"))
                ext = {
                    "bbox_mm": [round(emax[i] - emin[i], 4) for i in range(3)],
                    "extmin": [round(v, 4) for v in emin],
                    "extmax": [round(v, 4) for v in emax],
                }
            except Exception:
                pass
            return {
                "engine": self.id,
                "title": doc.Name,
                "type": "drawing",
                "path": doc.FullName or "(unsaved)",
                "length_unit": ACAD_INSUNITS.get(insunits, str(insunits)),
                "layers": layers[:200],
                "entity_count": total_entities,
                "entities_by_type": dict(counts.most_common(30)),
                "features": [
                    {"name": f"{k} ({v})", "type": "AcadEntityGroup"} for k, v in counts.most_common(30)
                ],
                **ext,
            }

        return self.sta.call("acad_summary", work, timeout=60, wait=20)

    def execute_code(self, code: str, mode: str = "python", timeout: int = 120) -> dict[str, Any]:
        def work() -> dict[str, Any]:
            acad = self.sta.get_active()
            if acad is None:
                raise CADError("AutoCAD is not running.")
            doc = acad.ActiveDocument if acad.Documents.Count > 0 else acad.Documents.Add()
            if mode == "command" or code.lstrip().startswith("CMD:"):
                script = code.lstrip()[4:].lstrip() if code.lstrip().startswith("CMD:") else code
                if not script.endswith("\n"):
                    script += "\n"
                doc.SendCommand(script)
                return {
                    "ok": True,
                    "engine": self.id,
                    "mode": "command",
                    "active_document": doc.Name,
                    "stdout": f"Sent command batch ({len(script.splitlines())} lines) to {doc.Name}.",
                }
            stdout, result, error = self.sta.execute_python(
                code,
                {"acad": acad, "doc": doc, "ms": doc.ModelSpace},
            )
            reply: dict[str, Any] = {
                "ok": error is None,
                "engine": self.id,
                "mode": "python",
                "active_document": doc.Name,
            }
            if error:
                reply["error"] = error
            if stdout:
                reply["stdout"] = stdout[:15_000]
            if result is not None:
                reply["result"] = result
            return reply

        return self.sta.call("acad_execute", work, timeout=max(5, min(timeout, 600)), wait=20)

    def open_file(self, path: str) -> dict[str, Any]:
        full = os.path.abspath(path)
        if not os.path.exists(full):
            raise CADError(f"File not found: {full}")

        def work() -> dict[str, Any]:
            acad = self.sta.get_active()
            if acad is None:
                raise CADError("AutoCAD is not running.")
            doc = acad.Documents.Open(full)
            return {"opened": full, "document": {"title": doc.Name, "type": "dwg", "path": doc.FullName}}

        return self.sta.call("acad_open", work, timeout=60, wait=20)

    def save_or_export(self, path: str, overwrite: bool = False) -> dict[str, Any]:
        def work() -> dict[str, Any]:
            _, doc = self._require_doc()
            target = os.path.abspath(path if os.path.isabs(path) else os.path.join(WORKDIR, path))
            if os.path.exists(target) and not overwrite:
                raise CADError(f"File already exists: {target}. Enable overwrite or use a new name.")
            os.makedirs(os.path.dirname(target), exist_ok=True)
            ext = os.path.splitext(target)[1].lower()
            if ext == ".dwg":
                doc.SaveAs(target)
            elif ext in (".dxf", ".sat", ".stl"):
                if ext == ".dxf":
                    doc.SaveAs(target, 60)  # ac2018_dxf
                else:
                    doc.Export(os.path.splitext(target)[0], ext.lstrip("."), doc.SelectionSets.Add(f"S_{uuid.uuid4().hex[:6]}"))
            else:
                raise CADError("AutoCAD supports .dwg, .dxf, .sat, .stl")
            return {"saved": target, "bytes": os.path.getsize(target) if os.path.exists(target) else 0}

        return self.sta.call("acad_save", work, timeout=60, wait=20)


class GenericCOMCadAdapter(BaseCADAdapter):
    """COM automation adapter for Inventor, Solid Edge, and Rhino 3D."""

    def __init__(
        self,
        engine_id: str,
        name: str,
        progids: list[str],
        image_name: str,
        scope_var: str,
    ) -> None:
        self.id = engine_id
        self.name = name
        self.progids = progids
        self.image_name = image_name
        self.scope_var = scope_var
        self.sta = STASession(progids[0], scope_var)
        self.capabilities = ["status", "start", "summary", "execute_python", "open_file", "save_or_export"]
        if engine_id == "inventor":
            self.capabilities.append("variables")
        if engine_id == "rhino":
            self.capabilities.append("execute_command")

    def _exe(self) -> str | None:
        for pid in self.progids:
            found = resolve_com_exe(pid)
            if found:
                return found
        return None

    def _active_app(self) -> Any:
        import win32com.client as wc

        for pid in self.progids:
            try:
                return wc.GetActiveObject(pid)
            except Exception:
                continue
        return None

    def detect(self) -> dict[str, Any]:
        exe = self._exe()
        proc = process_running(self.image_name)

        def probe() -> dict[str, Any]:
            app = self._active_app()
            if app is None:
                return {
                    "id": self.id,
                    "name": self.name,
                    "kind": "com",
                    "installed": bool(exe),
                    "exe_path": exe,
                    "process_running": proc,
                    "running": False,
                    "message": f"{self.name} is not running." if exe else f"{self.name} is not installed.",
                    "active": None,
                    "open_documents": [],
                    "capabilities": self.capabilities,
                }
            active = None
            version = ""
            try:
                if self.id == "inventor":
                    version = str(app.SoftwareVersion.DisplayVersion)
                    d = app.ActiveDocument
                    if d is not None:
                        active = {"title": d.DisplayName, "type": "inventor", "path": d.FullFileName or "(unsaved)"}
                elif self.id == "solidedge":
                    version = str(app.Version)
                    d = app.ActiveDocument
                    if d is not None:
                        active = {"title": d.Name, "type": "solidedge", "path": d.FullName or "(unsaved)"}
                elif self.id == "rhino":
                    version = str(getattr(app, "Version", "Rhino"))
                    active = {"title": str(app.DocName() or "Rhino Model"), "type": "3dm", "path": str(app.DocPath() or "(unsaved)")}
            except Exception:
                pass
            return {
                "id": self.id,
                "name": self.name,
                "kind": "com",
                "installed": True,
                "exe_path": exe,
                "process_running": True,
                "running": True,
                "version": version,
                "active": active,
                "open_documents": [active] if active else [],
                "capabilities": self.capabilities,
            }

        try:
            return self.sta.call(f"{self.id}_detect", probe, timeout=15, wait=5)
        except CADError as exc:
            return {
                "id": self.id,
                "name": self.name,
                "kind": "com",
                "installed": bool(exe),
                "exe_path": exe,
                "process_running": proc,
                "running": False,
                "message": str(exc),
                "active": None,
                "open_documents": [],
                "capabilities": self.capabilities,
            }

    def start(self) -> dict[str, Any]:
        exe = self._exe()
        if not exe:
            raise CADError(f"{self.name} is not installed on this PC.")
        if not process_running(self.image_name):
            launch_via_explorer(exe)
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            info = self.detect()
            if info.get("running"):
                return {"running": True, "version": info.get("version", ""), "engine": self.id}
            time.sleep(2.5)
        raise CADError(f"{self.name} was launched and is still starting up.")

    def get_summary(self) -> dict[str, Any]:
        def work() -> dict[str, Any]:
            app = self._active_app()
            if app is None:
                raise CADError(f"{self.name} is not running.")
            if self.id == "inventor":
                doc = app.ActiveDocument
                if doc is None:
                    raise CADError("No active document in Autodesk Inventor.")
                params = {}
                try:
                    for p in doc.ComponentDefinition.Parameters:
                        params[str(p.Name)] = str(p.Expression)
                except Exception:
                    pass
                return {
                    "engine": self.id,
                    "title": doc.DisplayName,
                    "type": "inventor",
                    "path": doc.FullFileName or "(unsaved)",
                    "variables": params,
                    "features": [],
                }
            if self.id == "solidedge":
                doc = app.ActiveDocument
                if doc is None:
                    raise CADError("No active document in Solid Edge.")
                return {
                    "engine": self.id,
                    "title": doc.Name,
                    "type": "solidedge",
                    "path": doc.FullName or "(unsaved)",
                    "variables": {},
                    "features": [],
                }
            return {
                "engine": self.id,
                "title": str(app.DocName() or "Rhino"),
                "type": "3dm",
                "path": str(app.DocPath() or "(unsaved)"),
                "variables": {},
                "features": [],
            }

        return self.sta.call(f"{self.id}_summary", work, timeout=45, wait=15)

    def set_variables(self, values: dict[str, float | str]) -> dict[str, Any]:
        if self.id != "inventor":
            return super().set_variables(values)

        def work() -> dict[str, Any]:
            app = self._active_app()
            if app is None or app.ActiveDocument is None:
                raise CADError("No active document in Autodesk Inventor.")
            doc = app.ActiveDocument
            params = doc.ComponentDefinition.Parameters
            for k, v in values.items():
                p = params.Item(k)
                p.Expression = str(v) if isinstance(v, str) else f"{v} mm"
            doc.Update()
            return {"variables": {str(p.Name): str(p.Expression) for p in params}, "rebuilt": True}

        return self.sta.call("inv_vars", work, timeout=60, wait=15)

    def execute_code(self, code: str, mode: str = "python", timeout: int = 120) -> dict[str, Any]:
        def work() -> dict[str, Any]:
            app = self._active_app()
            if app is None:
                raise CADError(f"{self.name} is not running.")
            if self.id == "rhino" and mode == "command":
                ok = bool(app.RunScript(code, True))
                return {"ok": ok, "engine": self.id, "mode": "command", "stdout": f"RunScript -> {ok}"}
            doc = getattr(app, "ActiveDocument", None)
            stdout, result, error = self.sta.execute_python(code, {self.scope_var: app, "doc": doc})
            reply: dict[str, Any] = {"ok": error is None, "engine": self.id, "mode": "python"}
            if error:
                reply["error"] = error
            if stdout:
                reply["stdout"] = stdout[:15_000]
            if result is not None:
                reply["result"] = result
            return reply

        return self.sta.call(f"{self.id}_exec", work, timeout=max(5, min(timeout, 600)), wait=20)

    def open_file(self, path: str) -> dict[str, Any]:
        full = os.path.abspath(path)
        if not os.path.exists(full):
            raise CADError(f"File not found: {full}")

        def work() -> dict[str, Any]:
            app = self._active_app()
            if app is None:
                raise CADError(f"{self.name} is not running.")
            if self.id == "rhino":
                app.RunScript(f'_-Open "{full}"', True)
                return {"opened": full}
            app.Documents.Open(full)
            return {"opened": full}

        return self.sta.call(f"{self.id}_open", work, timeout=60, wait=15)

    def save_or_export(self, path: str, overwrite: bool = False) -> dict[str, Any]:
        def work() -> dict[str, Any]:
            app = self._active_app()
            if app is None:
                raise CADError(f"{self.name} is not running.")
            target = os.path.abspath(path if os.path.isabs(path) else os.path.join(WORKDIR, path))
            if os.path.exists(target) and not overwrite:
                raise CADError(f"File already exists: {target}.")
            os.makedirs(os.path.dirname(target), exist_ok=True)
            if self.id == "rhino":
                app.RunScript(f'_-Export "{target}" _Enter', True)
            else:
                doc = app.ActiveDocument
                if doc is None:
                    raise CADError(f"No active document in {self.name}.")
                doc.SaveAs(target, True)
            return {"saved": target, "bytes": os.path.getsize(target) if os.path.exists(target) else 0}

        return self.sta.call(f"{self.id}_save", work, timeout=60, wait=15)


class CLICadAdapter(BaseCADAdapter):
    """CLI / Headless adapter for FreeCAD, Blender, and OpenSCAD."""

    def __init__(self, engine_id: str, name: str, bin_names: list[str], search_globs: list[str]) -> None:
        self.id = engine_id
        self.name = name
        self.kind = "cli"
        self.bin_names = bin_names
        self.search_globs = search_globs
        self.capabilities = ["status", "execute_python"]
        if engine_id == "openscad":
            self.capabilities = ["status", "execute_command", "preview_stl"]

    def _find_exe(self) -> str | None:
        for b in self.bin_names:
            found = shutil.which(b)
            if found and os.path.exists(found):
                return found
        for pattern in self.search_globs:
            matches = sorted(glob.glob(pattern), reverse=True)
            for m in matches:
                if os.path.exists(m):
                    return m
        return None

    def detect(self) -> dict[str, Any]:
        exe = self._find_exe()
        return {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "installed": bool(exe),
            "exe_path": exe,
            "process_running": False,
            "running": bool(exe),
            "version": "CLI ready" if exe else "",
            "message": f"Ready via {os.path.basename(exe)}" if exe else f"{self.name} was not found on PATH or Program Files.",
            "active": None,
            "open_documents": [],
            "capabilities": self.capabilities,
        }

    def execute_code(self, code: str, mode: str = "python", timeout: int = 120) -> dict[str, Any]:
        exe = self._find_exe()
        if not exe:
            raise CADError(f"{self.name} is not installed on this PC.")
        tmp_dir = tempfile.mkdtemp(prefix=f"agy_{self.id}_")
        try:
            if self.id == "openscad":
                scad_file = os.path.join(tmp_dir, "model.scad")
                stl_file = os.path.join(tmp_dir, "model.stl")
                with open(scad_file, "w", encoding="utf-8") as fh:
                    fh.write(code)
                proc = subprocess.run(
                    [exe, "-o", stl_file, scad_file],
                    capture_output=True,
                    text=True,
                    timeout=max(5, min(timeout, 300)),
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                reply: dict[str, Any] = {
                    "ok": proc.returncode == 0,
                    "engine": self.id,
                    "stdout": (proc.stdout + "\n" + proc.stderr).strip(),
                }
                if os.path.exists(stl_file):
                    with open(stl_file, "rb") as fh:
                        reply["stl_b64"] = base64.b64encode(fh.read()).decode("ascii")
                return reply

            script_file = os.path.join(tmp_dir, "script.py")
            with open(script_file, "w", encoding="utf-8") as fh:
                fh.write(code)
            cmd = [exe, "--background", "--python", script_file] if self.id == "blender" else [exe, script_file]
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=max(5, min(timeout, 300)),
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            return {
                "ok": proc.returncode == 0,
                "engine": self.id,
                "stdout": (proc.stdout + "\n" + proc.stderr).strip()[:15_000],
                "error": None if proc.returncode == 0 else f"Process exited with code {proc.returncode}",
            }
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)


def _triangle_volume_and_area(
    ax: float, ay: float, az: float,
    bx: float, by: float, bz: float,
    cx: float, cy: float, cz: float,
) -> tuple[float, float]:
    # Signed tetrahedron volume * 6 = a . (b x c)
    ux, uy, uz = bx - ax, by - ay, bz - az
    vx, vy, vz = cx - ax, cy - ay, cz - az
    nx = uy * vz - uz * vy
    ny = uz * vx - ux * vz
    nz = ux * vy - uy * vx
    area = 0.5 * math.sqrt(nx * nx + ny * ny + nz * nz)
    vol6 = ax * (by * cz - bz * cy) + ay * (bz * cx - bx * cz) + az * (bx * cy - by * cx)
    return vol6 / 6.0, area


def inspect_cad_file(filename: str, data: bytes) -> dict[str, Any]:
    """Pure-Python universal CAD file inspector (STL, OBJ, PLY, STEP, DXF, IGES)."""
    ext = os.path.splitext(filename)[1].lower()
    size_bytes = len(data)
    base_info: dict[str, Any] = {"filename": filename, "extension": ext, "bytes": size_bytes}

    if ext == ".stl":
        is_binary = False
        if len(data) >= 84:
            tri_count = struct.unpack_from("<I", data, 80)[0]
            if 84 + tri_count * 50 == len(data):
                is_binary = True
        min_v = [math.inf, math.inf, math.inf]
        max_v = [-math.inf, -math.inf, -math.inf]
        vol = 0.0
        area = 0.0
        tris = 0
        if is_binary:
            tri_count = struct.unpack_from("<I", data, 80)[0]
            header = data[:80].decode("ascii", errors="ignore").strip("\x00 ").strip()
            offset = 84
            for _ in range(tri_count):
                vals = struct.unpack_from("<12fH", data, offset)
                offset += 50
                ax, ay, az, bx, by, bz, cx, cy, cz = vals[3:12]
                for x, y, z in ((ax, ay, az), (bx, by, bz), (cx, cy, cz)):
                    min_v[0] = min(min_v[0], x)
                    min_v[1] = min(min_v[1], y)
                    min_v[2] = min(min_v[2], z)
                    max_v[0] = max(max_v[0], x)
                    max_v[1] = max(max_v[1], y)
                    max_v[2] = max(max_v[2], z)
                dv, da = _triangle_volume_and_area(ax, ay, az, bx, by, bz, cx, cy, cz)
                vol += dv
                area += da
            tris = tri_count
            fmt = f"Binary STL ({header})" if header else "Binary STL"
        else:
            text = data.decode("utf-8", errors="ignore")
            verts = [
                tuple(map(float, m.groups()))
                for m in re.finditer(
                    r"vertex\s+([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s+([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s+([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)",
                    text,
                )
            ]
            for i in range(0, len(verts) - 2, 3):
                (ax, ay, az), (bx, by, bz), (cx, cy, cz) = verts[i], verts[i + 1], verts[i + 2]
                for x, y, z in ((ax, ay, az), (bx, by, bz), (cx, cy, cz)):
                    min_v[0] = min(min_v[0], x)
                    min_v[1] = min(min_v[1], y)
                    min_v[2] = min(min_v[2], z)
                    max_v[0] = max(max_v[0], x)
                    max_v[1] = max(max_v[1], y)
                    max_v[2] = max(max_v[2], z)
                dv, da = _triangle_volume_and_area(ax, ay, az, bx, by, bz, cx, cy, cz)
                vol += dv
                area += da
                tris += 1
            fmt = "ASCII STL"
        bbox = [round(max_v[i] - min_v[i], 4) for i in range(3)] if tris else [0.0, 0.0, 0.0]
        return {
            **base_info,
            "format": fmt,
            "triangles": tris,
            "bbox_mm": bbox,
            "volume_mm3": round(abs(vol), 3),
            "surface_area_mm2": round(area, 3),
        }

    if ext == ".obj":
        text = data.decode("utf-8", errors="ignore")
        verts = []
        faces = 0
        groups = []
        for line in text.splitlines():
            s = line.strip()
            if s.startswith("v "):
                parts = s.split()
                if len(parts) >= 4:
                    verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
            elif s.startswith("f "):
                faces += 1
            elif s.startswith(("o ", "g ")):
                groups.append(s[2:].strip())
        if verts:
            xs, ys, zs = zip(*verts)
            bbox = [round(max(xs) - min(xs), 4), round(max(ys) - min(ys), 4), round(max(zs) - min(zs), 4)]
        else:
            bbox = [0.0, 0.0, 0.0]
        return {
            **base_info,
            "format": "Wavefront OBJ",
            "vertices": len(verts),
            "faces": faces,
            "groups": groups[:30],
            "bbox_mm": bbox,
        }

    if ext == ".ply":
        head = data[:4096].decode("utf-8", errors="ignore")
        fmt_m = re.search(r"format\s+(\S+)", head)
        v_m = re.search(r"element\s+vertex\s+(\d+)", head)
        f_m = re.search(r"element\s+face\s+(\d+)", head)
        return {
            **base_info,
            "format": f"PLY ({fmt_m.group(1) if fmt_m else 'unknown'})",
            "vertices": int(v_m.group(1)) if v_m else 0,
            "faces": int(f_m.group(1)) if f_m else 0,
        }

    if ext in (".step", ".stp"):
        text = data.decode("utf-8", errors="ignore")
        schema_m = re.search(r"FILE_SCHEMA\s*\(\s*\(\s*'([^']+)'", text)
        name_m = re.search(r"FILE_NAME\s*\(\s*'([^']*)'\s*,\s*'([^']*)'", text)
        desc_m = re.search(r"FILE_DESCRIPTION\s*\(\s*\(([^)]*)\)", text)
        entities = Counter(re.findall(r"#\d+\s*=\s*([A-Z0-9_]+)\s*\(", text))
        return {
            **base_info,
            "format": "ISO-10303 STEP",
            "schema": schema_m.group(1) if schema_m else "unknown",
            "model_name": name_m.group(1) if name_m else "",
            "timestamp": name_m.group(2) if name_m else "",
            "description": desc_m.group(1).replace("'", "").strip() if desc_m else "",
            "total_entities": sum(entities.values()),
            "top_entities": dict(entities.most_common(15)),
        }

    if ext == ".dxf":
        lines = data.decode("utf-8", errors="ignore").splitlines()
        acad_ver = ""
        layers: list[str] = []
        entities: Counter[str] = Counter()
        in_entities = False
        in_layer_table = False
        i = 0
        while i + 1 < len(lines):
            code = lines[i].strip()
            val = lines[i + 1].strip()
            if code == "9" and val == "$ACADVER" and i + 3 < len(lines):
                acad_ver = lines[i + 3].strip()
            elif code == "2" and val == "LAYER":
                in_layer_table = True
            elif code == "0" and val == "ENDTAB":
                in_layer_table = False
            elif in_layer_table and code == "2" and val not in ("LAYER",):
                if val not in layers:
                    layers.append(val)
            elif code == "2" and val == "ENTITIES":
                in_entities = True
            elif code == "0" and val == "ENDSEC":
                in_entities = False
            elif in_entities and code == "0" and val != "SECTION":
                entities[val] += 1
            i += 2
        return {
            **base_info,
            "format": f"AutoCAD DXF ({acad_ver or 'ASCII'})",
            "layers": layers[:60],
            "total_entities": sum(entities.values()),
            "entities_by_type": dict(entities.most_common(20)),
        }

    if ext in (".igs", ".iges"):
        lines = data.decode("utf-8", errors="ignore").splitlines()
        start_lines = [ln[:72].strip() for ln in lines if len(ln) >= 73 and ln[72] == "S"]
        param_count = sum(1 for ln in lines if len(ln) >= 73 and ln[72] == "D") // 2
        return {
            **base_info,
            "format": "IGES",
            "directory_entities": param_count,
            "header_notes": " ".join(start_lines)[:300],
        }

    raise CADError(f"Unsupported CAD file extension '{ext}'. Supported: .stl, .obj, .ply, .step, .stp, .dxf, .igs, .iges")


class CADHub:
    """Registry of all supported CAD adapters."""

    def __init__(self) -> None:
        self.adapters: dict[str, BaseCADAdapter] = {
            "solidworks": SolidWorksAdapter(),
            "autocad": AutoCADAdapter(),
            "inventor": GenericCOMCadAdapter(
                "inventor", "Autodesk Inventor", ["Inventor.Application"], "Inventor.exe", "inv"
            ),
            "solidedge": GenericCOMCadAdapter(
                "solidedge", "Siemens Solid Edge", ["SolidEdge.Application"], "Edge.exe", "se"
            ),
            "rhino": GenericCOMCadAdapter(
                "rhino", "Rhino 3D", ["Rhino.Application", "Rhino.Interface"], "Rhino.exe", "rhino"
            ),
            "freecad": CLICadAdapter(
                "freecad",
                "FreeCAD",
                ["FreeCADCmd", "freecadcmd", "FreeCAD"],
                [
                    r"C:\Program Files\FreeCAD*\bin\FreeCADCmd.exe",
                    r"C:\Program Files\FreeCAD*\bin\freecadcmd.exe",
                ],
            ),
            "blender": CLICadAdapter(
                "blender",
                "Blender",
                ["blender"],
                [r"C:\Program Files\Blender Foundation\Blender*\blender.exe"],
            ),
            "openscad": CLICadAdapter(
                "openscad",
                "OpenSCAD",
                ["openscad"],
                [r"C:\Program Files\OpenSCAD*\openscad.exe"],
            ),
        }

    def list_engines(self) -> list[dict[str, Any]]:
        return [adapter.detect() for adapter in self.adapters.values()]

    def get(self, engine_id: str) -> BaseCADAdapter:
        adapter = self.adapters.get(engine_id.lower())
        if adapter is None:
            raise CADError(f"Unknown CAD engine '{engine_id}'. Available: {', '.join(self.adapters)}")
        return adapter

"""The connection to SolidWorks: one thread owns every COM object and runs jobs one at a time."""
import contextlib
import io
import math
import os
import queue
import subprocess
import threading
import time
import traceback
import winreg

PROGID = "SldWorks.Application"
NOT_RUNNING = ("SolidWorks is not running. Call start_solidworks, or ask the user to open it. "
               "If it is open, it may still be starting, or it was started as administrator.")


class SolidWorksError(Exception):
    """A problem the model or the user can act on; shown without a traceback."""


def exe_path():
    """SLDWORKS.exe as registered on this PC, or None."""
    try:
        clsid = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, PROGID + r"\CLSID")
        path = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, rf"CLSID\{clsid}\LocalServer32").strip('"')
    except OSError:
        return None
    return path if os.path.exists(path) else None


def process_exists():
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq SLDWORKS.exe", "/NH"], capture_output=True, text=True,
                         stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW).stdout
    return "SLDWORKS.exe" in out


def get_running():
    """The running SolidWorks, or None. Never launches it."""
    import win32com.client as wc
    try:
        return wc.GetActiveObject(PROGID)
    except Exception:
        return None


class Session:
    def __init__(self, connect=get_running):
        self.connect = connect
        self.jobs = queue.Queue()
        self.lock = threading.Condition()
        self.busy = None
        self.pid = None
        self.scope = {}
        self.cad = None
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        import pythoncom
        pythoncom.CoInitialize()
        while True:
            fn, box, done = self.jobs.get()
            try:
                box["value"] = fn()
            except Exception as e:
                box["error"] = e
            with self.lock:
                self.busy = None
                self.lock.notify()
            done.set()

    def call(self, label, fn, timeout=120, wait=45):
        """Run fn on the COM thread. Claude may send several calls at once: each waits up to `wait` s for its turn."""
        with self.lock:
            if not self.lock.wait_for(lambda: not self.busy, wait):
                name, since = self.busy
                raise SolidWorksError(f"SolidWorks is still running '{name}' ({time.time() - since:.0f} s). Wait and try "
                                      "again; if it does not finish, ask the user to close any dialog open in SolidWorks.")
            self.busy = (label, time.time())
        box, done = {}, threading.Event()
        self.jobs.put((fn, box, done))
        if not done.wait(timeout):
            raise SolidWorksError(f"'{label}' did not finish within {timeout:.0f} s and is still running in SolidWorks. "
                                  "A dialog may be open there. Do not repeat the call; check get_status first.")
        if "error" in box:
            raise box["error"]
        return box["value"]

    # Everything below runs on the COM thread, inside call().
    def attach(self):
        """Connect (again) to the running SolidWorks; returns (sw, active document or None)."""
        from .swkit import Kit, _call
        sw = self.connect()
        if sw is None:
            self.pid = None
            raise SolidWorksError(NOT_RUNNING)
        pid = _call(sw, "GetProcessID")
        if pid != self.pid:  # first use, or SolidWorks was restarted: old objects are dead
            self.pid, self.cad, self.scope = pid, Kit(sw), {"math": math}
        doc = sw.ActiveDoc
        self.cad.sw, self.cad.doc = sw, doc
        self.scope.update(sw=sw, cad=self.cad, doc=doc)
        return sw, doc

    def document(self):
        sw, doc = self.attach()
        if doc is None:
            raise SolidWorksError("No document is open in SolidWorks.")
        return sw, doc

    def execute(self, code):
        """Run a cell in the persistent scope; returns (stdout, result, error text or None)."""
        self.scope.pop("result", None)
        out, error = io.StringIO(), None
        with contextlib.redirect_stdout(out):
            try:
                exec(compile(code, "<cell>", "exec"), self.scope)
            except SyntaxError as e:
                error = f"SyntaxError on line {e.lineno}: {e.msg}"
            except BaseException as e:  # includes SystemExit: a cell must not stop the server
                lines = [f.lineno for f in traceback.extract_tb(e.__traceback__) if f.filename == "<cell>"]
                error = f"{type(e).__name__}{f' on line {lines[-1]}' if lines else ''}: {e}"
        return out.getvalue(), self.scope.get("result"), error


def launch():
    path = exe_path()
    if not path:
        raise SolidWorksError("SolidWorks is not installed on this PC.")
    # Started through Explorer so SolidWorks is not a child of this server and survives Claude closing.
    subprocess.Popen(["explorer.exe", path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

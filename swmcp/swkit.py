"""swkit: small SolidWorks modelling helpers the AI agent calls as `cad.*`.

All sizes are millimetres here; SolidWorks' API uses metres, so every helper converts.
Every feature gets the name the caller gives it, and depths/diameters can be tied to
global variables (Tools > Equations) so the model stays parametric.
"""
import math
import os
import tempfile
import uuid

import pythoncom
import win32com.client as wc

M = 0.001
NOTHING = wc.VARIANT(pythoncom.VT_DISPATCH, None)
VIEWS = {"isometric": 7, "front": 1, "back": 2, "left": 3, "right": 4, "top": 5, "bottom": 6, "trimetric": 8, "dimetric": 9}


def _call(obj, name, *args):
    """pywin32 late binding auto-invokes no-argument methods; handle both shapes."""
    if type(obj).__name__ == "PyIDispatch":
        obj = wc.Dispatch(obj)
    member = getattr(obj, name)
    if args:
        return member(*args)
    if callable(member) and not hasattr(member, "_oleobj_"):
        return member()
    return member


class Sketch:
    def __init__(self, kit, name):
        self.kit, self.name, self.sm = kit, name, kit.doc.SketchManager
        self._dims = []  # (entity, (x, y) mm, variable)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def _seg(self, seg, what):
        if seg is None:
            raise RuntimeError(f"SolidWorks refused to create {what} in {self.name}")
        return seg

    def line(self, x1, y1, x2, y2, construction=False):
        seg = self._seg(self.sm.CreateLine(x1 * M, y1 * M, 0, x2 * M, y2 * M, 0), "line")
        if construction:
            seg.ConstructionGeometry = True
        return seg

    def polyline(self, pts, closed=True):
        pts = list(pts) + ([pts[0]] if closed else [])
        return [self.line(*a, *b) for a, b in zip(pts, pts[1:])]

    def centerline(self, x1, y1, x2, y2):
        return self._seg(self.sm.CreateCenterLine(x1 * M, y1 * M, 0, x2 * M, y2 * M, 0), "centerline")

    def rect(self, cx, cy, w, h, var_w=None, var_h=None):
        segs = self._seg(self.sm.CreateCenterRectangle(cx * M, cy * M, 0, (cx + w / 2) * M, (cy + h / 2) * M, 0),
                         "rectangle")
        if var_w or var_h:
            lines = [wc.Dispatch(s) if type(s).__name__ == "PyIDispatch" else s for s in segs]
            horiz = [l for l in lines if abs(_call(l, "GetStartPoint2").Y - _call(l, "GetEndPoint2").Y) < 1e-9]
            vert = [l for l in lines if abs(_call(l, "GetStartPoint2").X - _call(l, "GetEndPoint2").X) < 1e-9]
            if var_w and horiz:
                self._dims.append((horiz[0], (cx, cy + h / 2 + 8), var_w))
            if var_h and vert:
                self._dims.append((vert[0], (cx + w / 2 + 8, cy), var_h))
        return segs

    def circle(self, cx, cy, d, var=None):
        seg = self._seg(self.sm.CreateCircleByRadius(cx * M, cy * M, 0, d / 2 * M), "circle")
        if var:
            self._dims.append((seg, (cx + d / 2 + 5, cy + d / 2 + 5), var))
        return seg

    def polygon(self, cx, cy, sides, d_across_corners, angle_deg=0.0):
        r = d_across_corners / 2
        a0 = math.radians(angle_deg)
        pts = [(cx + r * math.cos(a0 + 2 * math.pi * i / sides), cy + r * math.sin(a0 + 2 * math.pi * i / sides))
               for i in range(sides)]
        return self.polyline(pts)

    def arc(self, cx, cy, x1, y1, x2, y2, ccw=True):
        return self._seg(self.sm.CreateArc(cx * M, cy * M, 0, x1 * M, y1 * M, 0, x2 * M, y2 * M, 0, 1 if ccw else -1),
                         "arc")

    def spline(self, pts):
        flat = []
        for x, y in pts:
            flat += [x * M, y * M, 0.0]
        arr = wc.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, flat)
        return self._seg(self.sm.CreateSpline2(arr, False), "spline")

    def close(self):
        doc = self.kit.doc
        self.sm.AddToDB = False
        sw = self.kit.sw
        ask = sw.GetUserPreferenceToggle(10)  # swInputDimValOnCreate: the "Modify" box would block COM
        sw.SetUserPreferenceToggle(10, False)
        try:
            for ent, (x, y), var in self._dims:
                doc.ClearSelection2(True)
                ent.Select4(False, NOTHING)
                dd = doc.AddDimension2(x * M, y * M, 0)
                if dd is not None:
                    dim = _call(dd, "GetDimension2", 0)
                    self.kit._link(f"{_call(dim, 'Name')}@{self.name}", var)
        finally:
            sw.SetUserPreferenceToggle(10, ask)
        self.sm.InsertSketch(True)
        doc.ClearSelection2(True)
        self.kit.last_sketch = self.name


class Kit:
    def __init__(self, sw):
        self.sw = sw
        self.doc = None
        self.last_sketch = None
        self._n = 0

    # documents
    def part(self, units="mm"):
        """Start a new part from the default part template; units ("mm" or "in") is what the user sees."""
        self.doc = self.sw.NewDocument(self.sw.GetUserPreferenceStringValue(8), 0, 0, 0)
        if self.doc is None:
            raise RuntimeError("NewDocument failed: no default part template set in SolidWorks options")
        self.doc.SetUserPreferenceIntegerValue(254, {"mm": 0, "in": 3}[units])  # swUnitsLinear
        return self.doc

    def use_active(self):
        self.doc = self.sw.ActiveDoc
        if self.doc is None:
            raise RuntimeError("no document is open in SolidWorks")
        return self.doc

    def _need(self):
        if self.doc is None:
            self.use_active()
        return self.doc

    # parameters
    def var(self, name, value):
        """Create or update a global variable (Tools > Equations): a number is mm, text is used as written."""
        eqm = _call(self._need(), "GetEquationMgr")
        text = f'"{name}" = {value if isinstance(value, str) else f"{value}mm"}'
        for i in range(_call(eqm, "GetCount") or 0):
            if _call(eqm, "Equation", i).replace(" ", "").startswith(f'"{name}"='):
                # Equation(i) is a parameterized property; late binding can only set it via PROPERTYPUT
                eqm._oleobj_.Invoke(eqm._oleobj_.GetIDsOfNames("Equation"), 0, pythoncom.DISPATCH_PROPERTYPUT, 0, i, text)
                _call(self.doc, "EditRebuild3")
                return name
        if eqm.Add2(-1, text, True) < 0:
            raise ValueError(f"SolidWorks rejected the equation {text}")
        return name

    def _link(self, dim_full_name, var):
        if var:
            eqm = _call(self.doc, "GetEquationMgr")
            eqm.Add2(-1, f'"{dim_full_name}" = "{var}"', True)

    def vars(self):
        eqm = _call(self._need(), "GetEquationMgr")
        return {_call(eqm, "Equation", i): _call(eqm, "Value", i) for i in range(_call(eqm, "GetCount") or 0)}

    # reference geometry
    def plane(self, base, offset_mm, name, flip=False):
        """Offset reference plane from 'Front Plane', 'Top Plane', 'Right Plane' or another plane name."""
        doc = self._need()
        doc.ClearSelection2(True)
        if not doc.Extension.SelectByID2(base, "PLANE", 0, 0, 0, False, 0, NOTHING, 0):
            raise RuntimeError(f"plane not found: {base}")
        cons = 8 | (256 if flip else 0)  # distance (+ flip)
        feat = doc.FeatureManager.InsertRefPlane(cons, abs(offset_mm) * M, 0, 0, 0, 0)
        if feat is None:
            raise RuntimeError(f"could not create plane {name}")
        feat.Name = name
        doc.ClearSelection2(True)
        return name

    # sketches
    def sketch(self, plane, name=None):
        """Open a sketch on a plane (or planar face selected by name). Use as `with cad.sketch(...) as s:`."""
        doc = self._need()
        doc.ClearSelection2(True)
        if not doc.Extension.SelectByID2(plane, "PLANE", 0, 0, 0, False, 0, NOTHING, 0):
            raise RuntimeError(f"plane not found: {plane}")
        doc.SketchManager.InsertSketch(True)
        if doc.SketchManager.ActiveSketch is None:
            raise RuntimeError(f"could not start a sketch on {plane}")
        self._n += 1
        feat = doc.FeatureByPositionReverse(0)  # the sketch being edited is the newest feature
        if name:
            feat.Name = name
        doc.SketchManager.AddToDB = True
        return Sketch(self, _call(feat, "Name"))
    def _select_sketch(self, sketch):
        sketch = sketch or self.last_sketch
        self.doc.ClearSelection2(True)
        if not self.doc.Extension.SelectByID2(sketch, "SKETCH", 0, 0, 0, False, 0, NOTHING, 0):
            raise RuntimeError(f"sketch not found: {sketch}")
        return sketch

    def _finish(self, feat, name, what, dim_var=None):
        if feat is None:
            raise RuntimeError(f"{what} '{name}' failed (check the sketch is closed and does not self-intersect)")
        feat.Name = name
        if dim_var:
            self._link(f"D1@{name}", dim_var)
            _call(self.doc, "EditRebuild3")
        self.doc.ClearSelection2(True)
        return name

    # features
    def extrude(self, depth_mm, name, sketch=None, both=False, reverse=False, merge=True, var=None):
        """Boss-extrude the last (or given) sketch. both=True extrudes mid-plane."""
        self._select_sketch(sketch)
        end = 6 if both else 0  # swEndCondMidPlane / Blind
        feat = self.doc.FeatureManager.FeatureExtrusion3(
            True, False, reverse, end, 0, depth_mm * M, 0, False, False, False, False, 0, 0,
            False, False, False, False, merge, True, True, 0, 0, False)
        return self._finish(feat, name, "extrude", var)

    def cut(self, depth_mm, name, sketch=None, reverse=False, through_all=False, both=False, var=None):
        """Cut-extrude the last (or given) sketch along the sketch normal (like extrude).
        through_all cuts through everything in both directions; both=True cuts mid-plane."""
        self._select_sketch(sketch)
        # SolidWorks cuts opposite to the normal by default (verified), so Dir=True means "along the normal".
        single = not through_all
        end = 1 if through_all else (6 if both else 0)
        feat = self.doc.FeatureManager.FeatureCut4(
            single, False, (not reverse) and single and not both, end, 1 if through_all else 0,
            (depth_mm or 0.01) * M, (depth_mm or 0.01) * M, False, False, False, False, 0, 0,
            False, False, False, False, False, True, True, True, True, False, 0, 0, False, False)
        return self._finish(feat, name, "cut", None if through_all else var)

    def revolve(self, name, angle_deg=360.0, sketch=None, cut=False, merge=True):
        """Revolve the last (or given) sketch about its single centerline."""
        self._select_sketch(sketch)
        feat = self.doc.FeatureManager.FeatureRevolve2(
            True, True, False, cut, False, False, 0, 0, math.radians(angle_deg), 0,
            False, False, 0, 0, 0, 0, 0, merge, True, True)
        return self._finish(feat, name, "revolve")

    def fillet_feature_edges(self, feature, radius_mm, name):
        """Fillet every edge of one named feature's faces (handy for rounding a boss)."""
        doc = self._need()
        feat = doc.FeatureByName(feature)
        if feat is None:
            raise RuntimeError(f"feature not found: {feature}")
        doc.ClearSelection2(True)
        sel = _call(doc.SelectionManager, "CreateSelectData")
        sel.Mark = 1  # fillet edges must carry mark 1
        n = 0
        for face in _call(feat, "GetFaces") or ():
            for edge in _call(wc.Dispatch(face), "GetEdges") or ():
                n += bool(wc.Dispatch(edge).Select4(True, sel))
        if not n:
            raise RuntimeError(f"no edges selected on {feature}")
        # FeatureFillet3(Options, R1, R2, Rho, Ftyp, OverflowType, ConicRhoType, 7 optional arrays)
        f = doc.FeatureManager.FeatureFillet3(195, radius_mm * M, 0, 0, 0, 0, 0,
                                              None, None, None, None, None, None, None)
        return self._finish(f, name, "fillet")

    def material(self, name, database="SOLIDWORKS Materials"):
        doc = self._need()
        doc.SetMaterialPropertyName2("", database, name)
        if name.lower() not in (doc.MaterialIdName or "").lower():
            raise ValueError(f"material not found in {database}: {name}")
        _call(doc, "EditRebuild3")
        return name

    # inspection
    def features(self):
        """(name, type) for the top-level feature tree."""
        out, f = [], _call(self._need(), "FirstFeature")
        while f is not None and len(out) < 2000:
            out.append((_call(f, "Name"), _call(f, "GetTypeName2")))
            f = _call(f, "GetNextFeature")
        return out
    def mass(self):
        """Volume (mm^3) and bounding box size (mm) of the part."""
        doc = self._need()
        mp = _call(doc.Extension, "CreateMassProperty")
        return {"volume_mm3": round(_call(mp, "Volume") * 1e9, 1) if mp else None, "bbox_mm": self.size()}

    def size(self):
        """Exact X, Y, Z size in mm of the solid bodies (GetPartBox is only approximate)."""
        bodies = [wc.Dispatch(b) for b in self._need().GetBodies2(0, False) or ()]
        if not bodies:
            return None

        def extreme(body, axis, sign):
            # pywin32 returns (ok, x, y, z) for this call's three output arguments
            return body.GetExtremePoint(*[float(sign * (i == axis)) for i in range(3)], 0.0, 0.0, 0.0)[axis + 1]
        return [round((max(extreme(b, a, 1) for b in bodies) - min(extreme(b, a, -1) for b in bodies)) * 1000, 4)
                for a in range(3)]

    def view(self, which="isometric"):
        doc = self._need()
        doc.ShowNamedView2("", VIEWS[which])
        _call(doc, "ViewZoomtofit2")

    def save(self, path, overwrite=False):
        """Save (.SLDPRT/.SLDASM/.SLDDRW) or export by extension. Replaces a file only with overwrite=True."""
        doc = self._need()
        if os.path.exists(path) and not overwrite:
            raise FileExistsError(f"file already exists: {path}")
        doc.ClearSelection2(True)
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        err = wc.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
        warn = wc.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
        ok = doc.Extension.SaveAs(os.path.abspath(path), 0, 1, NOTHING, err, warn)
        if not ok:
            raise RuntimeError(f"save failed ({err.value}): {path}")
        return os.path.abspath(path)

    def assembly(self):
        """Start a new assembly from the default assembly template."""
        self.doc = self.sw.NewDocument(self.sw.GetUserPreferenceStringValue(9), 0, 0, 0)
        if self.doc is None:
            raise RuntimeError("NewDocument failed: no default assembly template set in SolidWorks options")
        return self.doc

    def add_component(self, path, x=0.0, y=0.0, z=0.0):
        """Insert a saved part/assembly into the working assembly at (x, y, z) mm."""
        if self.doc is None or _call(self.doc, "GetType") != 2:
            raise RuntimeError("call cad.assembly() first")
        path = os.path.abspath(path)
        err = wc.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
        warn = wc.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
        was_open = self.sw.GetOpenDocumentByName(path) is not None
        part = self.sw.OpenDoc6(path, 1 if path.lower().endswith(".sldprt") else 2, 1, "", err, warn)  # must be loaded
        self.sw.ActivateDoc3(_call(self.doc, "GetTitle"), False, 0, err)
        comp = self.doc.AddComponent5(path, 0, "", False, "", x * M, y * M, z * M)
        if part is not None and not was_open:
            self.sw.CloseDoc(_call(part, "GetTitle"))  # stays loaded as a reference of the assembly
        if comp is None:
            raise RuntimeError(f"could not insert {path}")
        return _call(comp, "Name2")

    def drawing(self, part_path, pdf_path=None):
        """Standard 3-view (third-angle) drawing of a saved part; optional PDF export. Returns the drawing doc."""
        part_path = os.path.abspath(part_path)
        drw = self.sw.NewDocument(self.sw.GetUserPreferenceStringValue(10), 12, 0.42, 0.297)  # A3 landscape
        if drw is None:
            raise RuntimeError("NewDocument failed: no default drawing template set in SolidWorks options")
        if not drw.Create3rdAngleViews2(part_path):
            raise RuntimeError(f"could not create views of {part_path}")
        try:
            drw.InsertModelAnnotations3(0, 32776, True, True, False, False)  # model dimensions, all views
        except Exception:
            pass
        _call(drw, "ViewZoomtofit2")
        if pdf_path:
            prev = self.doc
            self.doc = drw
            try:
                self.save(pdf_path)
            finally:
                self.doc = prev
        return drw

    def capture(self, views=("isometric",), size=(1000, 720), restore=True):
        """Render named views ("current" keeps the view as it is) to BMP files; returns their paths."""
        doc = self._need()
        out = []
        for v in views:
            if v != "current":
                self.view(v)
            path = os.path.join(tempfile.gettempdir(), f"swmcp_{uuid.uuid4().hex}.bmp")
            if not doc.SaveBMP(path, size[0], size[1]):
                raise RuntimeError("SolidWorks could not render the view (is its window minimized?)")
            out.append(path)
        if restore:
            self.view("isometric")
        return out

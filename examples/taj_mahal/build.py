"""Taj Mahal mausoleum at 1:200 in SolidWorks (1 real metre = 5 model mm).

    python build.py new            create and save the part, then run every stage
    python build.py arches dome    run (or rerun) single stages on the open part
    python build.py shot front     save a picture next to this file

Stages skip features that already exist, so a failed stage can simply be rerun.
Lengths below are real metres unless a name ends in _mm. Heights are above the plinth top.
"""
import math
import os
import sys
import time

import pythoncom
import win32com.client as wc

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.dirname(os.path.dirname(HERE))]
from swmcp.swkit import NOTHING, Kit, _call  # noqa: E402

PART = os.path.join(os.path.expanduser("~"), "Documents", "SolidWorks MCP", "Taj_Mahal_1-200.SLDPRT")
S = 5.0
PLINTH, PLINTH_H = 95.5, 6.0
TOMB, PROJ, CHAMFER = 57.0, 1.5, 10.0    # overall size includes the projecting pishtaqs
PARAPET, ROOF, PISHTAQ_H, PISHTAQ_W = 28.0, 27.0, 33.0, 20.0
FACE = TOMB / 2                          # pishtaq front plane
WALL = FACE - PROJ                       # main wall plane
EDGE = WALL - CHAMFER / math.sqrt(2)     # where the main wall meets the chamfer
DIAG = (WALL + EDGE) / math.sqrt(2)      # chamfer face distance from the centre
BAY = (PISHTAQ_W / 2 + EDGE) / 2         # centre of the flanking niches
FLOOR = 0.6
IWAN_W, IWAN_TOP, IWAN_D = 13.0, 22.8, 5.0
NICHE_W, NICHE_D = 6.2, 3.0
NICHES = ((FLOOR, 11.8, 13.2), (14.3, 25.0, 26.1))   # floor, arch top, panel top
DRUM_TOP, DOME_BASE, DOME_TOP, TIP = 34.0, 34.9, 58.2, 67.5
CHHATRI = 14.5                           # x and z of the roof kiosks

cad = Kit(wc.GetActiveObject("SldWorks.Application"))


def y_mm(h):
    """Model height in mm of a point h metres above the plinth top."""
    return (PLINTH_H + h) * S


# ---------- feature helpers (all skip what already exists) ----------
def exists(name):
    return cad.doc.FeatureByName(name) is not None


def plane(base, offset_mm, name):
    if not exists(name):
        cad.plane(base, offset_mm, name, flip=offset_mm < 0)
    return name


def level(h):
    return plane("Top Plane", y_mm(h), f"Level_{h:g}m")


def drawn(plane_name, name, draw):
    """Sketch `name` on a plane using draw(sketch); a leftover from a failed run is replaced."""
    sk = "Sk_" + name
    if exists(sk):
        cad.doc.ClearSelection2(True)
        cad.doc.Extension.SelectByID2(sk, "SKETCH", 0, 0, 0, False, 0, NOTHING, 0)
        cad.doc.Extension.DeleteSelection2(0)
    with cad.sketch(plane_name, sk) as s:
        draw(s)
    return sk


def boss(plane_name, name, height, draw, reverse=False, var=None):
    if not exists(name):
        cad.extrude(height * S, name, sketch=drawn(plane_name, name, draw), reverse=reverse, var=var)


def pocket(plane_name, name, depth, draw, reverse=True):
    if exists(name):
        return
    sk = drawn(plane_name, name, draw)
    try:
        cad.cut(depth * S, name, sketch=sk, reverse=reverse)
    except RuntimeError:
        cad.cut(depth * S, name, sketch=sk, reverse=not reverse)


def spin(name, draw):
    """Revolve about the vertical axis; draw works in the Front Plane."""
    if not exists(name):
        def with_axis(s):
            s.centerline(0, 0, 0, y_mm(TIP))
            draw(s)
        cad.revolve(name, sketch=drawn("Front Plane", name, with_axis))


# ---------- profiles ----------
def poly(s, pts):
    s.polyline([(x * S, y * S) for x, y in pts])


def arch(s, u, floor, top, w, base=PLINTH_H):
    """Four-centred Mughal arch: tight haunches running into shallow arcs that meet in a point."""
    r1, r2, t = 0.36 * w, 1.7 * w, math.radians(50)
    px, py = w / 2 - r1 + r1 * math.cos(t), r1 * math.sin(t)
    cx, cy = px - r2 * math.cos(t), py - r2 * math.sin(t)
    spring = top + base - (cy + math.sqrt(r2 * r2 - cx * cx))
    top, floor = top + base, floor + base
    pt = [c * S for c in (u, floor, spring)]
    u5, f5, s5 = pt
    half = w / 2 * S
    s.line(u5 - half, f5, u5 + half, f5)
    for k in (1, -1):
        s.line(u5 + k * half, f5, u5 + k * half, s5)
        hx, hy = u5 + k * px * S, s5 + py * S
        s.arc(u5 + k * (w / 2 - r1) * S, s5, u5 + k * half, s5, hx, hy, ccw=k > 0)
        s.arc(u5 + k * cx * S, s5 + cy * S, hx, hy, u5, top * S, ccw=k > 0)


def panel(s, u, bottom, top, w):
    s.rect(u * S, y_mm((bottom + top) / 2), w * S, (top - bottom) * S)


def octagon(off=0.0):
    a, b = WALL + off, EDGE + off * math.tan(math.pi / 8)
    return [(a, -b), (a, b), (b, a), (-b, a), (-a, b), (-a, -b), (-b, -a), (b, -a)]


def footprint(off):
    """Octagon plus the four pishtaq projections, offset outwards."""
    f, p, a, b = FACE + off, PISHTAQ_W / 2 + off, WALL + off, EDGE + off * math.tan(math.pi / 8)
    side = [(a, -b), (a, -p), (f, -p), (f, p), (a, p), (a, b)]
    return [turn(q, 90 * k) for k in range(4) for q in side]


def turn(p, deg):
    c, n = round(math.cos(math.radians(deg)), 12), round(math.sin(math.radians(deg)), 12)
    return p[0] * c - p[1] * n, p[0] * n + p[1] * c


def niches():
    """(plan angle, sideways offset, wall distance) of the 12 niche columns."""
    for k in range(4):
        yield 90 * k, BAY, WALL
        yield 90 * k, -BAY, WALL
        yield 90 * k + 45, 0.0, DIAG


def splay(u, wall, w, depth, flat):
    """Two triangles that turn a square recess into a semi-octagonal one (plan, outward = +x)."""
    back, run = wall - depth, (w - flat) / 2
    for k in (1, -1):
        yield [(back - 0.3, u + k * (flat / 2 - 0.3)), (back + run + 0.3, u + k * (w / 2 + 0.3)),
               (back - 0.3, u + k * (w / 2 + 0.3))]


def main_faces():
    for base, axis in (("Front Plane", "Z"), ("Right Plane", "X")):
        for sign in (1, -1):
            tag = axis + ("+" if sign > 0 else "-")
            yield tag.replace("+", "pos").replace("-", "neg"), base, sign


def face_plane(tag, base, sign, dist):
    return plane(base, sign * dist * S, f"Face_{tag}")


def diagonals():
    doc = cad.doc
    if not exists("Centre_Axis"):
        doc.ClearSelection2(True)
        for i, p in enumerate(("Front Plane", "Right Plane")):
            doc.Extension.SelectByID2(p, "PLANE", 0, 0, 0, bool(i), 0, NOTHING, 0)
        doc.InsertAxis2(True)
        doc.FeatureByPositionReverse(0).Name = "Centre_Axis"
    for name, flip in (("Diagonal_A", 0), ("Diagonal_B", 256)):
        if not exists(name):
            doc.ClearSelection2(True)
            doc.Extension.SelectByID2("Front Plane", "PLANE", 0, 0, 0, False, 0, NOTHING, 0)
            doc.Extension.SelectByID2("Centre_Axis", "AXIS", 0, 0, 0, True, 1, NOTHING, 0)
            f = doc.FeatureManager.InsertRefPlane(16 | flip, math.radians(45), 4, 0, 0, 0)
            if f is None:
                raise RuntimeError(f"could not create {name}")
            f.Name = name
        for sign in (1, -1):
            yield name[-1] + ("pos" if sign > 0 else "neg"), name, sign


# ---------- stages ----------
def plinth():
    for n, v in (("PlinthSide", PLINTH), ("PlinthHeight", PLINTH_H), ("TombWall", WALL * 2), ("ParapetHeight", PARAPET)):
        cad.var(n, v * S)
    c = PLINTH / 2 * S
    boss("Top Plane", "Plinth", PLINTH_H,
         lambda s: s.rect(0, 0, PLINTH * S, PLINTH * S, var_w="PlinthSide", var_h="PlinthSide"), var="PlinthHeight")
    boss("Top Plane", "Plinth_Minaret_Bases", PLINTH_H,
         lambda s: [s.polygon(i * c, j * c, 8, 9.6 * S, 22.5) for i in (1, -1) for j in (1, -1)])


def body():
    boss(level(0), "Tomb_Body", PARAPET,
         lambda s: s.rect(0, 0, WALL * 2 * S, WALL * 2 * S, var_w="TombWall", var_h="TombWall"), var="ParapetHeight")
    far = WALL + 2
    tri = [(far, EDGE - 2), (far, far), (EDGE - 2, far)]
    pocket(level(0), "Tomb_Corner_Chamfers", PARAPET + 1,
           lambda s: [poly(s, [turn(p, 90 * k) for p in tri]) for k in range(4)], reverse=False)
    boss(level(26.6), "Parapet_Cornice", 0.35, lambda s: poly(s, octagon(0.25)))
    pocket(level(PARAPET), "Roof_Terrace", PARAPET - ROOF, lambda s: poly(s, octagon(-0.9)))


def pishtaqs():
    d, w = 5.5, PISHTAQ_W
    slabs = [(FACE - d, -w / 2), (FACE, -w / 2), (FACE, w / 2), (FACE - d, w / 2)]
    boss(level(0), "Pishtaqs", PISHTAQ_H, lambda s: [poly(s, [turn(p, 90 * k) for p in slabs]) for k in range(4)])
    lip = [(FACE - d - .2, -w / 2 - .2), (FACE + .25, -w / 2 - .2), (FACE + .25, w / 2 + .2), (FACE - d - .2, w / 2 + .2)]
    boss(level(31.2), "Pishtaq_Cornices", 0.35, lambda s: [poly(s, [turn(p, 90 * k) for p in lip]) for k in range(4)])
    boss(level(0), "Tomb_Base_Moulding", FLOOR, lambda s: poly(s, footprint(0.4)))


def arches():
    both = (1, -1)
    for tag, base, sign in main_faces():
        pl, rev = face_plane(tag, base, sign, FACE), sign > 0

        def groove(s):
            panel(s, 0, FLOOR, 30.2, 18.4)
            panel(s, 0, FLOOR + .35, 29.85, 17.7)
        pocket(pl, f"Frame_Groove_{tag}", 0.25, groove, rev)
        pocket(pl, f"Iwan_Frame_{tag}", 0.4, lambda s: panel(s, 0, FLOOR, 25.6, 14.4), rev)
        pocket(pl, f"Niche_Panels_{tag}", PROJ + 0.3,
               lambda s: [panel(s, k * BAY, f, p, 7.5) for k in both for f, _, p in NICHES], rev)
        pocket(pl, f"Iwan_{tag}", IWAN_D, lambda s: arch(s, 0, FLOOR, IWAN_TOP, IWAN_W), rev)
        pocket(pl, f"Niches_{tag}", PROJ + NICHE_D,
               lambda s: [arch(s, k * BAY, f, t, NICHE_W) for k in both for f, t, _ in NICHES], rev)
    for tag, base, sign in diagonals():
        pl, rev = face_plane(tag, base, sign, DIAG), sign > 0
        pocket(pl, f"Corner_Panels_{tag}", 0.3, lambda s: [panel(s, 0, f, p, 7.5) for f, _, p in NICHES], rev)
        pocket(pl, f"Corner_Niches_{tag}", NICHE_D, lambda s: [arch(s, 0, f, t, NICHE_W) for f, t, _ in NICHES], rev)


def recesses():
    """Semi-octagonal iwan and niche backs, doors, windows and balcony rails."""
    def iwans(s):
        for k in range(4):
            for t in splay(0, FACE, IWAN_W, IWAN_D, 6.0):
                poly(s, [turn(p, 90 * k) for p in t])

    def backs(s):
        for deg, u, wall in niches():
            for t in splay(u, wall, NICHE_W, NICHE_D, 2.9):
                poly(s, [turn(p, deg) for p in t])

    def rails(s):
        for deg, u, wall in niches():
            h = NICHE_W / 2 + 0.2
            poly(s, [turn(p, deg) for p in ((wall - .8, u - h), (wall - .5, u - h), (wall - .5, u + h), (wall - .8, u + h))])
    boss(level(0), "Iwan_Splays", 25, iwans)
    boss(level(0), "Niche_Splays", 25.8, backs)
    boss(level(14.1), "Balcony_Rails", 1.3, rails)
    for tag, base, sign in main_faces():
        pl, rev = face_plane(tag, base, sign, FACE), sign > 0
        pocket(pl, f"Iwan_Door_Window_{tag}", IWAN_D + 1.2,
               lambda s: (arch(s, 0, FLOOR, 9.2, 4.4), arch(s, 0, 11, 18, 4.4)), rev)


def dome():
    def drum(s):
        r = [(0, ROOF - 1), (11.5, ROOF - 1), (11.5, ROOF + 1), (11, ROOF + 1.2), (11, 32.2), (11.25, 32.4), (11.25, 32.8),
             (11, 33), (11, DRUM_TOP), (11.75, DRUM_TOP + .25), (11.75, DRUM_TOP + .65), (11.3, DOME_BASE), (0, DOME_BASE)]
        s.polyline([(x * S, y_mm(h)) for x, h in r])

    def bulb(s):
        pts = [(11.3, 0), (12.3, 2.1), (12.85, 4.4), (13, 6.7), (12.7, 9.2), (11.7, 12), (10.1, 14.5), (7.8, 17),
               (5.3, 19.1), (2.9, 20.9), (1.0, 22.4)]
        pts = [(x * S, y_mm(DOME_BASE + h)) for x, h in pts]
        s.spline(pts)
        s.polyline([pts[-1], (0, pts[-1][1]), (0, pts[0][1]), pts[0]], closed=False)

    def lotus(s):
        b = DOME_BASE
        pts = [(6.1, b + 18.75), (5.0, b + 19.8), (3.3, b + 21.2), (1.9, b + 22.3), (1.2, DOME_TOP)]
        pts = [(x * S, y_mm(h)) for x, h in pts]
        s.spline(pts)
        s.polyline([pts[-1], (0, pts[-1][1]), (0, y_mm(b + 18.2)), (5.8 * S, y_mm(b + 18.2)), pts[0]], closed=False)
    spin("Drum", drum)
    spin("Onion_Dome", bulb)
    spin("Lotus_Cap", lotus)


def finial():
    def globes(s):
        b = DOME_TOP
        r = [(0, b - .5), (.9, b - .5), (.9, b), (.45, b + .3)]
        for centre, rad in ((1.35, .95), (3.0, .75), (4.35, .5)):
            r += [(rad * math.cos(a), b + centre + rad * math.sin(a)) for a in (math.radians(d) for d in range(-60, 61, 20))]
        r += [(.2, b + 5.0), (.2, b + 6.0), (.15, TIP - .9), (.32, TIP - .7), (0, TIP)]
        s.polyline([(x * S, y_mm(h)) for x, h in r])

    def crescent(s):
        # outer circle r=1.15, inner circle r=1.0 raised by 0.4; horns where they meet
        big, small, up, cy = 1.15, 1.0, 0.4, DOME_TOP + 7.0
        v = (big ** 2 - small ** 2 + up ** 2) / (2 * up)
        u = math.sqrt(big ** 2 - v ** 2)
        for r, c in ((big, cy), (small, cy + up)):
            s.arc(0, y_mm(c), -u * S, y_mm(cy + v), u * S, y_mm(cy + v), ccw=True)
    spin("Finial", globes)
    if not exists("Finial_Crescent"):
        cad.extrude(0.3 * S, "Finial_Crescent", sketch=drawn("Front Plane", "Finial_Crescent", crescent), both=True)


def arcade():
    """Shallow blind arcade round the plinth walls."""
    for tag, base, sign in main_faces():
        pl = plane(base, sign * PLINTH / 2 * S, f"Plinth_{tag}")
        pocket(pl, f"Plinth_Arcade_{tag}", 0.25,
               lambda s: [arch(s, 4.6 * i, 0.8, 5.0, 3.4, base=0) for i in range(-9, 10)], sign > 0)


def shafts():
    """Engaged corner shafts that carry the guldastas."""
    def at(x, y):
        return lambda s: [s.circle(*[c * S for c in turn((x, k * y), 90 * q)], 1.0 * S) for q in range(4) for k in (1, -1)]
    boss(level(0), "Pishtaq_Shafts", PISHTAQ_H + .3, at(FACE, PISHTAQ_W / 2))
    boss(level(0), "Corner_Shafts", PARAPET + .3, at(WALL, EDGE))


def finish():
    doc = cad.doc
    for name, kind in cad.features():
        if kind in ("RefPlane", "RefAxis"):
            doc.ClearSelection2(True)
            if doc.Extension.SelectByID2(name, "PLANE" if kind == "RefPlane" else "AXIS", 0, 0, 0, False, 0, NOTHING, 0):
                doc.BlankRefGeom()
    doc.ClearSelection2(True)
    doc.MaterialPropertyValues = wc.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8,
                                            [0.95, 0.92, 0.86, 0.45, 0.8, 0.15, 0.2, 0.0, 0.0])


def check():
    doc = cad.doc
    doc.ForceRebuild3(False)
    bad, f, n = [], _call(doc, "FirstFeature"), 0
    while f is not None:
        n += 1
        code = _call(f, "GetErrorCode")
        if code:
            bad.append((_call(f, "Name"), code))
        f = _call(f, "GetNextFeature")
    print("features", n, "errors", bad, "bodies", len(doc.GetBodies2(0, False) or ()), "size", cad.size())


def save():
    cad.save(PART, overwrite=True)  # our own part, created by `new`
    print("saved", PART)


def step():
    print("exported", cad.save(os.path.splitext(PART)[0] + ".step", overwrite=True))


STAGES = [plinth, body, pishtaqs, arches, recesses, dome, finial, shafts, arcade, finish, check, save]


def shot(view):
    from PIL import Image
    bmp = cad.capture([view], size=(1500, 1100), restore=False)[0]
    with Image.open(bmp) as im:
        im.convert("RGB").resize((900, 660), Image.LANCZOS).save(os.path.join(HERE, f"final_{view}.png"))
    os.remove(bmp)


def main(args):
    if args[0] == "new":
        if os.path.exists(PART):
            raise SystemExit(f"{PART} exists; change PART to a new name")
        cad.part()
        cad.save(PART)
        args = [f.__name__ for f in STAGES]
    cad.doc = cad.sw.GetOpenDocumentByName(PART)
    if cad.doc is None:
        raise SystemExit("the Taj Mahal part is not open")
    cad.sw.ActivateDoc3(_call(cad.doc, "GetTitle"), False, 0, wc.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0))
    if args[0] == "shot":
        for v in args[1:]:
            shot(v)
        return
    for name in args:
        t = time.time()
        globals()[name]()
        print(name, f"{time.time() - t:.0f}s", flush=True)


if __name__ == "__main__":
    main(sys.argv[1:] or ["check"])

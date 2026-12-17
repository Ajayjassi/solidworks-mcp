"""Repeated Taj Mahal elements (minaret, chhatri, guldasta) for a 1:200 SolidWorks part.

Model millimetres: 1 real metre = 5 mm. +Y is up. Each element is a few closed revolves
(on an offset Front Plane at the axis z) plus one column extrude; everything overlaps its
neighbour by OVERLAP mm so the bodies merge into one solid. `cad` is a swmcp.swkit.Kit.
"""
import math

S = 5.0          # model mm per real metre
OVERLAP = 0.3    # mm of overlap between stacked solids (must be >= 0.2)
MIN_SEG = 0.05   # mm, shortest allowed profile segment
COLUMNS = 8

_PLANES = {}     # (id(doc), base, offset) -> (doc, plane name)


def onion_profile(radius, height, neck_radius):
    """Mughal onion dome (x, y) points: neck_radius at y=0, widest at 30% of height, pointed tip at y=height."""
    tip = 0.04 * radius
    steps = 32
    pts = []
    for i in range(steps + 1):
        t = i / steps
        if t <= 0.3:
            r = neck_radius + (radius - neck_radius) * math.sin(math.pi / 2 * t / 0.3)
        else:
            u = (t - 0.3) / 0.7
            r = tip + (radius - tip) * math.cos(math.pi / 2 * u) ** 1.4
        pts.append((r, height * t))
    return pts


def _cap_profile(eave_r, eave_h, dome_r, dome_h, total_h):
    """Closed (r, y) profile of eave + onion dome + lotus cap + finial, axis edge implied, y=0 at eave underside."""
    neck = 0.75 * dome_r
    pts = [(0.0, 0.0), (0.9 * eave_r, 0.0), (eave_r, 0.3 * eave_h), (eave_r, 0.6 * eave_h),
           (1.25 * neck, eave_h)]
    pts += [(r, eave_h + y) for r, y in onion_profile(dome_r, dome_h, neck)]
    top_dome = eave_h + dome_h
    lotus_r, lotus_h, stem = 0.2 * dome_r, 0.25 * dome_r, 0.05 * dome_r
    pts += [(lotus_r, top_dome), (1.35 * lotus_r, top_dome + 0.4 * lotus_h), (lotus_r, top_dome + lotus_h),
            (stem, top_dome + lotus_h), (stem, total_h - stem), (0.0, total_h)]
    return pts


def _minaret_radius(y_m):
    return 2.825 - 0.825 * (y_m - 1.0) / (_FLOOR_M - 1.0)


_FLOOR_M = 32.65       # kiosk floor height (m), also where the shaft ends
_KIOSK_COL_M = 4.4     # kiosk column height (m)
_MINARET_M = 41.6


def _minaret_shaft_profile():
    """Base block, tapered shaft and three corbelled balconies with parapet lips, in mm."""
    m = [(0.0, 0.0), (2.9, 0.0), (2.9, 1.0), (_minaret_radius(1.0), 1.0)]
    for y_b, reach in ((11.5, 1.6), (22.5, 1.4), (32.5, 1.2)):
        outer = _minaret_radius(y_b) + reach
        m += [(_minaret_radius(y_b - 1.5), y_b - 1.5), (outer, y_b - 0.5), (outer, y_b + 0.9),
              (outer - 0.35, y_b + 0.9), (outer - 0.35, y_b + 0.15),
              (_minaret_radius(y_b + 0.15), y_b + 0.15)]
    m.append((0.0, _FLOOR_M))
    return [(r * S, y * S) for r, y in m]


def _minaret_cap_profile():
    cap_m = _MINARET_M - _FLOOR_M - _KIOSK_COL_M
    return _cap_profile(2.0 * S, 0.35 * S, 1.3 * S, 2.2 * S, cap_m * S + OVERLAP)


def _guldasta_profile(height_m):
    h = height_m * S
    f = [(0.0, 0.0), (0.08, 0.0), (0.08, 0.06), (0.05, 0.1), (0.05, 0.62), (0.075, 0.68), (0.085, 0.76),
         (0.06, 0.86), (0.015, 0.97), (0.0, 1.0)]
    return [(r * h, y * h) for r, y in f]


def _chhatri_dims(width_m, height_m):
    base_h, col_h = 0.08 * height_m, 0.4 * height_m
    return base_h, col_h, height_m - base_h - col_h


def _chhatri_base_profile(width_m, height_m):
    base_h = _chhatri_dims(width_m, height_m)[0]
    rb = width_m / 2
    m = [(0.0, 0.0), (rb, 0.0), (rb, 0.55 * base_h), (0.9 * rb, 0.55 * base_h), (0.9 * rb, base_h),
         (0.0, base_h)]
    return [(r * S, y * S) for r, y in m]


def _chhatri_cap_profile(width_m, height_m):
    cap_m = _chhatri_dims(width_m, height_m)[2]
    return _cap_profile(width_m / 2 * S, 0.035 * height_m * S, 0.3 * width_m * S, 0.34 * height_m * S,
                        cap_m * S + OVERLAP)


def _offset_plane(cad, base, offset):
    """Offset plane from a base plane, created once per (document, base, offset); zero offset is the base itself."""
    if abs(offset) < 1e-9:
        return base
    key = (id(cad.doc), base, round(offset, 4))
    hit = _PLANES.get(key)
    if hit and hit[0] is cad.doc:
        return hit[1]
    name = f"Orn_{base[0]}{'m' if offset < 0 else 'p'}{int(round(abs(offset) * 1000))}"
    cad.plane(base, abs(offset), name, flip=offset < 0)
    _PLANES[key] = (cad.doc, name)
    return name


def _revolve(cad, name, x, z, y0, profile):
    """Revolve a closed (r, y) profile (y0-relative, mm) about the vertical axis at (x, z)."""
    plane = _offset_plane(cad, "Front Plane", z)
    sketch = f"{name}_sk"
    with cad.sketch(plane, sketch) as s:
        top = profile[-1][1]
        s.centerline(x, y0, x, y0 + top)
        s.polyline([(x + r, y0 + y) for r, y in profile])
    return cad.revolve(name, sketch=sketch)


def _columns(cad, name, x, z, y_floor, ring_r_m, col_d_m, col_h_m):
    """One sketch of 8 circles on a Top Plane offset, one extrude; embeds OVERLAP in floor and eave."""
    plane = _offset_plane(cad, "Top Plane", y_floor - OVERLAP)
    sketch = f"{name}_sk"
    with cad.sketch(plane, sketch) as s:
        for i in range(COLUMNS):
            a = 2 * math.pi * (i + 0.5) / COLUMNS
            s.circle(x + ring_r_m * S * math.cos(a), -z + ring_r_m * S * math.sin(a), col_d_m * S)
    return cad.extrude(col_h_m * S + 2 * OVERLAP, name, sketch=sketch)


def minaret(cad, prefix, x, z, y0):
    """41.6 m minaret: one revolve for base, shaft and 3 balconies, then 8-column kiosk with dome and finial."""
    _revolve(cad, f"{prefix}_shaft", x, z, y0, _minaret_shaft_profile())
    y_floor = y0 + _FLOOR_M * S
    _columns(cad, f"{prefix}_cols", x, z, y_floor, 1.2, 0.3, _KIOSK_COL_M)
    _revolve(cad, f"{prefix}_cap", x, z, y_floor + _KIOSK_COL_M * S - OVERLAP, _minaret_cap_profile())


def chhatri(cad, prefix, x, z, y0, width_m=8.0, height_m=13.0):
    """Octagonal-style open kiosk: base, 8 columns, eave, onion dome, lotus cap and finial."""
    base_h, col_h, _ = _chhatri_dims(width_m, height_m)
    _revolve(cad, f"{prefix}_base", x, z, y0, _chhatri_base_profile(width_m, height_m))
    y_floor = y0 + base_h * S
    _columns(cad, f"{prefix}_cols", x, z, y_floor, 0.3 * width_m, 0.07 * width_m, col_h)
    _revolve(cad, f"{prefix}_cap", x, z, y_floor + col_h * S - OVERLAP,
             _chhatri_cap_profile(width_m, height_m))


def guldasta(cad, prefix, x, z, y0, height_m=5.0):
    """Slender corner pinnacle with a small bud on top, one revolve."""
    _revolve(cad, f"{prefix}_pin", x, z, y0, _guldasta_profile(height_m))


# ---------------------------------------------------------------- pure-Python checks

def _cross(o, a, b):
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _touch(p1, p2, p3, p4):
    d1, d2, d3, d4 = _cross(p3, p4, p1), _cross(p3, p4, p2), _cross(p1, p2, p3), _cross(p1, p2, p4)
    if ((d1 > 0) != (d2 > 0)) and d1 and d2 and ((d3 > 0) != (d4 > 0)) and d3 and d4:
        return True

    def on(p, q, r):
        return min(p[0], q[0]) <= r[0] <= max(p[0], q[0]) and min(p[1], q[1]) <= r[1] <= max(p[1], q[1])
    return ((d1 == 0 and on(p3, p4, p1)) or (d2 == 0 and on(p3, p4, p2))
            or (d3 == 0 and on(p1, p2, p3)) or (d4 == 0 and on(p1, p2, p4)))


def _check_profile(label, pts, height_mm):
    assert pts[0][0] == 0.0 and pts[-1][0] == 0.0, f"{label}: must start and end on the axis"
    assert all(r > 0 for r, _ in pts[1:-1]), f"{label}: interior points must be off the axis"
    assert abs(pts[-1][1] - height_mm) < 1e-6 and abs(max(y for _, y in pts) - height_mm) < 1e-6, \
        f"{label}: height {pts[-1][1]} != {height_mm}"
    n = len(pts)
    segs = [(pts[i], pts[(i + 1) % n]) for i in range(n)]
    for i, (a, b) in enumerate(segs):
        assert math.dist(a, b) >= MIN_SEG, f"{label}: segment {i} too short {math.dist(a, b):.4f}"
        for j in range(i + 1, n):
            if j == i + 1 or (i == 0 and j == n - 1):
                continue
            assert not _touch(a, b, *segs[j]), f"{label}: segments {i} and {j} intersect"
    area = sum(a[0] * b[1] - b[0] * a[1] for a, b in segs) / 2
    assert abs(area) > 1, f"{label}: degenerate area"


if __name__ == "__main__":
    dome = onion_profile(6.5, 11.0, 4.9)
    assert len(dome) >= 24 and dome[0] == (4.9, 0.0) and abs(dome[-1][1] - 11.0) < 1e-9 and dome[-1][0] < 0.5
    widest = max(range(len(dome)), key=lambda i: dome[i][0])
    assert abs(dome[widest][1] / 11.0 - 0.3) < 0.04, "widest point should be near 30% of height"

    minaret_cap = _minaret_cap_profile()
    cap_h = (_MINARET_M - _FLOOR_M - _KIOSK_COL_M) * S + OVERLAP
    _check_profile("minaret shaft", _minaret_shaft_profile(), _FLOOR_M * S)
    _check_profile("minaret cap", minaret_cap, cap_h)
    assert abs((_FLOOR_M + _KIOSK_COL_M) * S - OVERLAP + cap_h - _MINARET_M * S) < 1e-6
    assert abs(_minaret_shaft_profile()[1][0] * 2 / S - 5.8) < 0.3  # base block about 5.65 m
    _check_profile("chhatri base", _chhatri_base_profile(8.0, 13.0), 0.08 * 13 * S)
    _check_profile("chhatri cap", _chhatri_cap_profile(8.0, 13.0), _chhatri_dims(8.0, 13.0)[2] * S + OVERLAP)
    _check_profile("chhatri cap w=6 h=9", _chhatri_cap_profile(6.0, 9.0), _chhatri_dims(6.0, 9.0)[2] * S + OVERLAP)
    _check_profile("guldasta", _guldasta_profile(5.0), 5.0 * S)
    print("ornament profiles OK; minaret total height mm =", _MINARET_M * S)

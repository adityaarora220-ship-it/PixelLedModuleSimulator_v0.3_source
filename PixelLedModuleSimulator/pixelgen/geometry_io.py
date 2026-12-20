"""DXF -> shapely polygons (letters with holes), in millimetres.

Handles LINE / ARC / CIRCLE / ELLIPSE / SPLINE / LWPOLYLINE / POLYLINE / HATCH and
nested INSERT blocks.  Closed paths become rings; open paths are merged and closed
when their ends meet within `join_tol`.  Holes (counters of O, A, B, D, P, Q, R, 0,
6, 8, 9 ...) are found by nesting depth: ring inside 1 ring = hole, inside 2 = island...
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Tuple

import numpy as np
import ezdxf
from ezdxf import path as ezpath
from shapely import STRtree
from shapely.geometry import Polygon, LineString, MultiLineString
from shapely.ops import linemerge, unary_union

UNIT_MM = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "inch": 25.4}
# $INSUNITS code -> name
INSUNITS = {1: "inch", 2: "foot", 4: "mm", 5: "cm", 6: "m"}
UNIT_MM_EXTRA = {"foot": 304.8}

_PATH_TYPES = {"LINE", "ARC", "CIRCLE", "ELLIPSE", "SPLINE", "LWPOLYLINE", "POLYLINE"}


@dataclass
class ShapeSet:
    polys: List[Polygon]
    log: List[str] = field(default_factory=list)
    units: str = "mm"
    scale: float = 1.0

    @property
    def bounds(self):
        if not self.polys:
            return (0, 0, 1, 1)
        b = np.array([p.bounds for p in self.polys])
        return (b[:, 0].min(), b[:, 1].min(), b[:, 2].max(), b[:, 3].max())


# --------------------------------------------------------------------------- read
def _entity_paths(e, depth=0):
    t = e.dxftype()
    if t == "INSERT":
        if depth < 8:
            for ve in e.virtual_entities():
                yield from _entity_paths(ve, depth + 1)
    elif t == "HATCH":
        try:
            yield from ezpath.from_hatch(e)
        except Exception:
            return
    elif t in _PATH_TYPES:
        try:
            yield ezpath.make_path(e)
        except Exception:
            return


def _read_doc(path):
    try:
        return ezdxf.readfile(path)
    except Exception:
        from ezdxf import recover
        doc, _aud = recover.readfile(path)
        return doc


def load_shapes(path, units: str = "auto", flatten_tol: float = 0.05,
                join_tol: float = 0.2) -> ShapeSet:
    log: List[str] = []
    doc = _read_doc(path)

    # ---- units -------------------------------------------------------------
    if units == "auto":
        code = int(doc.header.get("$INSUNITS", 0) or 0)
        name = INSUNITS.get(code)
        if name is None:
            name = "mm"
            log.append("DXF has no unit information - assuming millimetres "
                       "(use 'Input units' if the size looks wrong).")
        else:
            log.append(f"Units from DXF header: {name}")
    else:
        name = units
    scale = UNIT_MM.get(name) or UNIT_MM_EXTRA.get(name) or 1.0

    # ---- collect paths -----------------------------------------------------
    msp = doc.modelspace()
    skipped_text = 0
    closed_rings: List[np.ndarray] = []
    open_lines: List[np.ndarray] = []
    tol = join_tol / scale
    for e in msp:
        t = e.dxftype()
        if t in ("TEXT", "MTEXT"):
            skipped_text += 1
            continue
        for pth in _entity_paths(e):
            for sub in pth.sub_paths():
                try:
                    pts = np.array([(v.x, v.y) for v in sub.flattening(flatten_tol / scale)], float)
                except Exception:
                    continue
                if len(pts) < 2:
                    continue
                pts = pts * scale
                if np.hypot(*(pts[0] - pts[-1])) <= join_tol and len(pts) >= 4:
                    closed_rings.append(pts)
                else:
                    open_lines.append(pts)

    if skipped_text:
        log.append(f"{skipped_text} text object(s) ignored - convert text to curves in CorelDRAW first.")

    # ---- join open paths ---------------------------------------------------
    if open_lines:
        open_lines = _snap_endpoints(open_lines, join_tol if join_tol > 0 else 1e-6)
        segs = [LineString(l) for l in open_lines if len(l) >= 2 and LineString(l).length > 0]
        merged = linemerge(unary_union(segs)) if segs else None
        parts = []
        if merged is not None and not merged.is_empty:
            parts = list(merged.geoms) if isinstance(merged, MultiLineString) else [merged]
        n_open = 0
        for ln in parts:
            c = np.array(ln.coords)
            if len(c) >= 3 and np.hypot(*(c[0] - c[-1])) <= 1e-6:
                closed_rings.append(c)
            else:
                n_open += 1
        if n_open:
            log.append(f"{n_open} open path(s) could not be closed and were ignored "
                       f"(raise 'Join gap tolerance' or close them in CorelDRAW).")

    polys = assemble_polygons(closed_rings, log)
    if not polys:
        log.append("No closed shapes found in the DXF.")
    polys.sort(key=lambda p: (p.centroid.x, p.centroid.y))
    ss = ShapeSet(polys, log, name, scale)
    if polys:
        b = ss.bounds
        log.append(f"{len(polys)} shape(s) loaded, overall size {b[2] - b[0]:.0f} x {b[3] - b[1]:.0f} mm.")
        if max(b[2] - b[0], b[3] - b[1]) > 30000:
            log.append("WARNING: drawing is larger than 30 m - check 'Input units'.")
    return ss


def _snap_endpoints(lines: List[np.ndarray], tol: float) -> List[np.ndarray]:
    """Cluster all path end points that lie within `tol` of each other and move them
    to the cluster centre, so touching/nearly-touching paths share exact end points."""
    n = len(lines)
    pts = np.array([l[0] for l in lines] + [l[-1] for l in lines], float)
    parent = list(range(2 * n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    cells: dict = {}
    for i, (x, y) in enumerate(pts):
        kx, ky = int(x // tol), int(y // tol)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for j in cells.get((kx + dx, ky + dy), ()):
                    if (pts[j, 0] - x) ** 2 + (pts[j, 1] - y) ** 2 <= tol * tol:
                        parent[find(i)] = find(j)
        cells.setdefault((kx, ky), []).append(i)

    groups: dict = {}
    for i in range(2 * n):
        groups.setdefault(find(i), []).append(i)
    centre = {}
    for root, members in groups.items():
        c = pts[members].mean(axis=0)
        for m in members:
            centre[m] = c
    out = []
    for k, l in enumerate(lines):
        l = l.copy()
        l[0] = centre[k]
        l[-1] = centre[n + k]
        out.append(l)
    return out


# --------------------------------------------------------------------------- build
def assemble_polygons(rings: List[np.ndarray], log=None) -> List[Polygon]:
    """Rings -> polygons with holes using nesting depth (even-odd)."""
    cand: List[Polygon] = []
    seen = set()
    for r in rings:
        try:
            p = Polygon(r)
        except Exception:
            continue
        if not p.is_valid:
            p = p.buffer(0)
        if p.is_empty or p.area < 1e-6:
            continue
        key = (round(p.area, 2), round(p.centroid.x, 1), round(p.centroid.y, 1))
        if key in seen:                       # duplicated (stacked) objects
            continue
        seen.add(key)
        for part in ([p] if isinstance(p, Polygon) else list(getattr(p, "geoms", []))):
            if isinstance(part, Polygon) and part.area > 1e-6:
                cand.append(Polygon(part.exterior))   # outer boundary only
    if not cand:
        return []

    n = len(cand)
    tree = STRtree(cand)
    containers: List[List[int]] = []
    for i, pg in enumerate(cand):
        # ring i is nested in ring j when polygon i lies completely inside polygon j
        # (a representative point is NOT safe here: the middle of an 'O' sits in its hole)
        idx = [int(j) for j in tree.query(pg, predicate="within") if int(j) != i]
        containers.append(idx)
    depth = [len(c) for c in containers]

    holes_of = {i: [] for i in range(n) if depth[i] % 2 == 0}
    for i in range(n):
        if depth[i] % 2 == 1:
            parents = [j for j in containers[i] if depth[j] == depth[i] - 1]
            if parents:
                parent = min(parents, key=lambda j: cand[j].area)
                holes_of[parent].append(i)

    out = []
    for i, hs in holes_of.items():
        poly = Polygon(cand[i].exterior.coords, [cand[h].exterior.coords for h in hs])
        if not poly.is_valid:
            poly = poly.buffer(0)
        out.append(poly)
    merged = unary_union(out)               # welds overlapping letters
    result = []
    stack = [merged]
    while stack:
        g = stack.pop()
        if g.is_empty:
            continue
        if isinstance(g, Polygon):
            result.append(g)
        elif hasattr(g, "geoms"):
            stack.extend(g.geoms)
    return result

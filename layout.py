"""Pixel placement engine (Workspace 1).

Zones
-----
OUTER  : one row of modules whose centres sit `wall_margin + module/2` inside the wall,
         evenly spaced along every boundary ring (outer boundary AND counters), with a
         module forced onto each sharp corner.
INNER  : hex / grid / concentric fill inside the region that starts one module + gap
         beyond the border row, so the two zones never touch.

Then too-close pixels are removed (border has priority), pixels are ordered into
wiring chains and split into ports.

Manual editing (Add / Move / Delete) is stored as a list of ManualOp and replayed on top of
the generated layout by apply_manual_ops(), so undo / redo / reset are just list operations.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import shapely
from shapely.geometry import Point, Polygon
from shapely.geometry.polygon import orient

from .params import Params

XY = Tuple[float, float]
QUAD = 16          # buffer round-join resolution
MAX_PIXELS = 150_000   # safety limit against wrong units / tiny pitch


# ----------------------------------------------------------------------------- types
from .routing import route_inner

@dataclass
class Pixel:
    x: float
    y: float
    zone: str            # "outer" | "inner"
    shape: int           # index of the letter / shape
    port: int = 0
    idx: int = 0         # 1-based position inside its port chain
    gidx: int = 0        # 1-based position in the whole export


@dataclass
class PortChain:
    port: int
    pixels: List[Pixel]
    label_xy: Optional[XY] = None

    @property
    def zones(self):
        return {p.zone for p in self.pixels}


@dataclass
class Unit:
    pts: List[XY]
    kind: str            # "row" | "ring"
    order: float


@dataclass
class Layout:
    chains: List[PortChain]
    log: List[str]
    stats: Dict
    shapes: List[Polygon]

    @property
    def pixels(self) -> List[Pixel]:
        return [px for c in self.chains for px in c.pixels]


# ----------------------------------------------------------------------------- helpers
def iter_polygons(g):
    if g is None or g.is_empty:
        return
    if isinstance(g, Polygon):
        yield g
    elif hasattr(g, "geoms"):
        for s in g.geoms:
            yield from iter_polygons(s)


def _center_point(poly: Polygon) -> XY:
    c = poly.centroid
    if poly.contains(c):
        return (c.x, c.y)
    r = poly.representative_point()
    return (r.x, r.y)


class PointIndex:
    """Spatial hash that rejects points closer than min_dist to an accepted one."""

    def __init__(self, min_dist: float):
        self.cell = max(min_dist, 1e-6)
        self.r2 = max(min_dist - 0.01, 0.0) ** 2
        self.cells: Dict[Tuple[int, int], List[XY]] = {}

    def try_add(self, x: float, y: float) -> bool:
        kx, ky = int(math.floor(x / self.cell)), int(math.floor(y / self.cell))
        for i in (kx - 1, kx, kx + 1):
            for j in (ky - 1, ky, ky + 1):
                for px, py in self.cells.get((i, j), ()):
                    if (px - x) ** 2 + (py - y) ** 2 < self.r2:
                        return False
        self.cells.setdefault((kx, ky), []).append((x, y))
        return True


# ----------------------------------------------------------------------------- ring sampling
def _dedupe(pts: np.ndarray, eps=1e-6) -> np.ndarray:
    if len(pts) < 2:
        return pts
    d = np.hypot(*np.diff(pts, axis=0).T)
    return pts[np.r_[True, d > eps]]


def _turning(pts: np.ndarray) -> np.ndarray:
    v1 = pts - np.roll(pts, 1, axis=0)
    v2 = np.roll(pts, -1, axis=0) - pts
    a1 = np.arctan2(v1[:, 1], v1[:, 0])
    a2 = np.arctan2(v2[:, 1], v2[:, 0])
    d = (a2 - a1 + np.pi) % (2 * np.pi) - np.pi
    return np.abs(np.degrees(d))


def _resample(seg: np.ndarray, pitch: float, min_pitch: float) -> List[XY]:
    """Evenly place points along an open polyline (first point included, last excluded).
    Spacing is as close to `pitch` as possible while every chord stays >= min_pitch."""
    d = np.hypot(*np.diff(seg, axis=0).T)
    cum = np.r_[0.0, np.cumsum(d)]
    L = float(cum[-1])
    if L < 1e-9:
        return [(float(seg[0, 0]), float(seg[0, 1]))]
    lo = max(1, int(L // pitch))
    hi = lo + 1
    n = lo if abs(L / lo - pitch) <= abs(L / hi - pitch) else hi
    while True:
        s = np.arange(n) * (L / n)
        xs = np.interp(s, cum, seg[:, 0])
        ys = np.interp(s, cum, seg[:, 1])
        if n == 1:
            break
        px = np.r_[xs, seg[-1, 0]]
        py = np.r_[ys, seg[-1, 1]]
        if np.hypot(np.diff(px), np.diff(py)).min() >= min_pitch - 0.01:
            break
        n -= 1
    return list(zip(xs.tolist(), ys.tolist()))


def sample_ring(coords: Sequence[XY], pitch: float, min_pitch: float,
                corner_angle: float = 0.0) -> List[XY]:
    """Pixels around a closed ring, in ring order.  With corner_angle > 0 a pixel is put
    on every vertex that turns by at least that angle and the stretches between corners
    are spaced evenly."""
    pts = np.asarray(coords, dtype=float)
    if len(pts) > 1 and np.allclose(pts[0], pts[-1]):
        pts = pts[:-1]
    pts = _dedupe(pts)
    n = len(pts)
    if n < 3:
        return [(float(pts[0, 0]), float(pts[0, 1]))] if n else []

    corners = np.where(_turning(pts) >= corner_angle)[0] if corner_angle > 0 else np.array([], int)
    if len(corners) == 0:
        start = int(np.lexsort((pts[:, 0], pts[:, 1]))[0])      # lowest, then left-most
        rolled = np.roll(pts, -start, axis=0)
        return _resample(np.vstack([rolled, rolled[:1]]), pitch, min_pitch)

    c0 = int(corners[0])
    rolled = np.roll(pts, -c0, axis=0)
    cidx = sorted(int((c - c0) % n) for c in corners)
    bounds = cidx + [n]
    out: List[XY] = []
    for a, b in zip(bounds[:-1], bounds[1:]):
        seg = rolled[a:b + 1] if b < n else np.vstack([rolled[a:], rolled[:1]])
        out.extend(_resample(seg, pitch, min_pitch))
    return out


# ----------------------------------------------------------------------------- zones
def _outer_ring_coords(poly: Polygon, c_o: float) -> List[List[XY]]:
    """Closed centre-line rings (outer boundary + counters) of the border row."""
    region = poly.buffer(-c_o, quad_segs=QUAD, join_style="round")
    rings: List[List[XY]] = []
    for part in iter_polygons(region):
        part = orient(part, 1.0)          # exterior CCW, holes CW -> consistent flow
        for ring in [part.exterior, *part.interiors]:
            rings.append(list(ring.coords))
    return rings


def outer_rings_for_shape(poly: Polygon, c_o: float, pitch: float, min_c2c: float,
                          corner_angle: float) -> List[List[XY]]:
    rings: List[List[XY]] = []
    for coords in _outer_ring_coords(poly, c_o):
        pts = sample_ring(coords, pitch, min_c2c, corner_angle)
        if pts:
            rings.append(pts)
    return rings


def lattice_units(region, pitch: float, pattern: str, angle_deg: float, anchor: XY) -> List[Unit]:
    if region.is_empty:
        return []
    minx, miny, maxx, maxy = region.bounds
    th = math.radians(angle_deg)
    c, s = math.cos(th), math.sin(th)
    ax, ay = anchor
    cx = np.array([minx, maxx, maxx, minx], float) - ax
    cy = np.array([miny, miny, maxy, maxy], float) - ay
    u = cx * c + cy * s
    v = -cx * s + cy * c
    hexp = pattern == "hex"
    dx = pitch
    dy = pitch * math.sqrt(3) / 2 if hexp else pitch
    i0, i1 = int(math.floor(u.min() / dx)) - 1, int(math.ceil(u.max() / dx)) + 1
    j0, j1 = int(math.floor(v.min() / dy)) - 1, int(math.ceil(v.max() / dy)) + 1
    jj, ii = np.meshgrid(np.arange(j0, j1 + 1), np.arange(i0, i1 + 1), indexing="ij")
    uu = ii * dx + ((jj % 2) * dx / 2 if hexp else 0.0)
    vv = jj * dy
    X = ax + uu * c - vv * s
    Y = ay + uu * s + vv * c
    inside = shapely.contains_xy(region, X.ravel(), Y.ravel()).reshape(X.shape)

    units: List[Unit] = []
    for r in range(inside.shape[0]):
        m = np.where(inside[r])[0]
        if len(m):
            units.append(Unit(list(zip(X[r][m].tolist(), Y[r][m].tolist())), "row", float(jj[r, 0])))

    # guarantee at least one pixel in every separate island of the fill region
    if units:
        selx = np.array([p[0] for u_ in units for p in u_.pts])
        sely = np.array([p[1] for u_ in units for p in u_.pts])
    else:
        selx = sely = np.array([])
    for part in iter_polygons(region):
        if len(selx) and shapely.contains_xy(part, selx, sely).any():
            continue
        cxp, cyp = _center_point(part)
        vrow = (-(cxp - ax) * s + (cyp - ay) * c) / dy
        units.append(Unit([(cxp, cyp)], "row", float(vrow)))
    return units


def ring_units(poly: Polygon, c_i: float, pitch: float, min_c2c: float,
               max_levels: int = 200) -> List[Unit]:
    units: List[Unit] = []
    for k in range(max_levels):
        region = poly.buffer(-(c_i + k * pitch), quad_segs=QUAD, join_style="round")
        if region.is_empty:
            break
        for part in iter_polygons(region):
            part = orient(part, 1.0)
            if part.exterior.length < pitch:
                units.append(Unit([_center_point(part)], "ring", float(k)))
                continue
            for ring in [part.exterior, *part.interiors]:
                pts = sample_ring(list(ring.coords), pitch, min_c2c, 0.0)
                if pts:
                    units.append(Unit(pts, "ring", float(k)))
    return units


# ----------------------------------------------------------------------------- ordering
def order_nearest(points: List[XY], cur: XY) -> List[XY]:
    if not points:
        return []
    pts = np.asarray(points, float)
    used = np.zeros(len(pts), bool)
    c = np.asarray(cur, float)
    out = []
    for _ in range(len(pts)):
        d = ((pts - c) ** 2).sum(1)
        d[used] = np.inf
        i = int(d.argmin())
        used[i] = True
        out.append(i)
        c = pts[i]
    return [(float(pts[i, 0]), float(pts[i, 1])) for i in out]


def chain_rings(rings: List[List[XY]], cur: XY) -> List[XY]:
    rings = [list(r) for r in rings if r]
    out: List[XY] = []
    while rings:
        best = None
        for ri, r in enumerate(rings):
            d = ((np.asarray(r, float) - np.asarray(cur, float)) ** 2).sum(1)
            k = int(d.argmin())
            if best is None or d[k] < best[0]:
                best = (d[k], ri, k)
        _, ri, k = best
        r = rings.pop(ri)
        r = r[k:] + r[:k]
        out.extend(r)
        cur = r[-1]
    return out


def order_inner(units: List[Unit], pattern: str, mode: str, cur: XY) -> List[XY]:
    units = [u for u in units if u.pts]
    if not units:
        return []
    if mode == "nearest":
        return order_nearest([p for u in units for p in u.pts], cur)
    if pattern == "rings":
        out: List[XY] = []
        for lvl in sorted({u.order for u in units}):
            ring_pts = [u.pts for u in units if u.order == lvl]
            seg = chain_rings(ring_pts, cur)
            out.extend(seg)
            if seg:
                cur = seg[-1]
        return out
    # serpentine over lattice rows
    rows = sorted(units, key=lambda u: u.order)
    cx, cy = cur
    cands = [
        (rows[0].pts[0], False, False), (rows[0].pts[-1], False, True),
        (rows[-1].pts[0], True, False), (rows[-1].pts[-1], True, True),
    ]
    _, reverse_rows, first_reversed = min(
        cands, key=lambda t: (t[0][0] - cx) ** 2 + (t[0][1] - cy) ** 2)
    if reverse_rows:
        rows = rows[::-1]
    out = []
    for i, u in enumerate(rows):
        pts = list(u.pts)
        if (i % 2 == 1) != first_reversed:
            pts.reverse()
        out.extend(pts)
    return out


# ----------------------------------------------------------------------------- pitch <-> count
def _solve_pitch(count_fn, target: int, pmin: float, guess: float) -> Tuple[float, int]:
    """Finds the pitch whose pixel count is closest to `target` (count falls as pitch grows)."""
    best: List = []

    def cnt(pitch: float) -> int:
        c = int(count_fn(pitch))
        key = (abs(c - target), pitch)
        if not best or key < best[0]:
            best[:] = [key, pitch, c]
        return c

    lo, hi = max(pmin, guess / 2.0), max(guess * 2.0, pmin * 1.01)
    c_lo = cnt(lo)
    tries = 0
    while c_lo < target and lo > pmin + 1e-9 and tries < 6:
        lo = max(pmin, lo / 2.0)
        c_lo = cnt(lo)
        tries += 1
    c_hi = cnt(hi)
    tries = 0
    while c_hi > target and tries < 8:
        hi *= 2.0
        c_hi = cnt(hi)
        tries += 1
    for _ in range(18):
        mid = (lo + hi) / 2.0
        c = cnt(mid)
        if c == target:
            break
        if c > target:
            lo = mid
        else:
            hi = mid
    return best[1], best[2]


# ----------------------------------------------------------------------------- stats / labels
def make_stats(chains: List["PortChain"], shapes: List[Polygon]) -> Dict:
    per_shape = [{"outer": 0, "inner": 0} for _ in shapes]
    n_out = n_in = 0
    for c in chains:
        for q in c.pixels:
            if 0 <= q.shape < len(per_shape):
                per_shape[q.shape][q.zone] += 1
            if q.zone == "outer":
                n_out += 1
            else:
                n_in += 1
    return {
        "outer": n_out, "inner": n_in, "total": n_out + n_in,
        "ports": [(c.port, len(c.pixels), sorted(c.zones)) for c in chains],
        "per_shape": per_shape,
    }


def finish_chains(chains: List["PortChain"], shapes: List[Polygon], p: Params) -> None:
    """Numbers every pixel (idx per port, gidx overall) and places the port labels."""
    cents = [_center_point(g) for g in shapes]
    dx, dy = p.outer_map_dx, p.outer_map_dy
    placed: List[XY] = []
    g_i = 0
    for ch in chains:
        if not ch.pixels:
            continue
        f = ch.pixels[0]
        phys = (f.x - dx, f.y - dy) if f.zone == "outer" else (f.x, f.y)   # un-shifted position
        cx, cy = cents[f.shape] if 0 <= f.shape < len(cents) else phys
        vx, vy = phys[0] - cx, phys[1] - cy
        n = math.hypot(vx, vy)
        vx, vy = (vx / n, vy / n) if n > 1e-9 else (-1.0, 0.0)
        lx, ly = f.x + vx * p.label_offset, f.y + vy * p.label_offset
        for _ in range(12):                  # keep port labels from sitting on top of each other
            if all(math.hypot(lx - ax, ly - ay) >= 3 * p.label_height for ax, ay in placed):
                break
            lx, ly = lx + vx * 2 * p.label_height, ly + vy * 2 * p.label_height
        placed.append((lx, ly))
        ch.label_xy = (lx, ly)
        for k, q in enumerate(ch.pixels, 1):
            g_i += 1
            q.port, q.idx, q.gidx = ch.port, k, g_i


# ----------------------------------------------------------------------------- module count control
GROW_MAX_CANDIDATES = 400_000


class PixelGrid:
    """Spatial hash over pixels for fast neighbour-distance queries (conflict indicators)."""

    def __init__(self, pixels, cell: float):
        self.cell = max(float(cell), 1e-6)
        self.cells: Dict[Tuple[int, int], List] = {}
        for q in pixels:
            self.cells.setdefault(self._key(q.x, q.y), []).append(q)

    def _key(self, x: float, y: float) -> Tuple[int, int]:
        return int(math.floor(x / self.cell)), int(math.floor(y / self.cell))

    def nearest_dist(self, x: float, y: float, exclude=None) -> float:
        kx, ky = self._key(x, y)
        best = float("inf")
        for i in (kx - 1, kx, kx + 1):
            for j in (ky - 1, ky, ky + 1):
                for q in self.cells.get((i, j), ()):
                    if q is exclude:
                        continue
                    d = math.hypot(q.x - x, q.y - y)
                    if d < best:
                        best = d
        return best


def find_conflicts(layout: "Layout", min_dist: float, overlap_dist: float) -> Tuple[set, set]:
    """ids of pixels that are closer than min_dist to a neighbour ("close") and of pixels whose
    circles overlap (closer than overlap_dist = module diameter).  Overlap is a subset of close."""
    pixels = layout.pixels
    grid = PixelGrid(pixels, min_dist)
    close, overlap = set(), set()
    for q in pixels:
        d = grid.nearest_dist(q.x, q.y, q)
        if d < min_dist - 0.01:
            close.add(id(q))
            if d < overlap_dist - 0.01:
                overlap.add(id(q))
    return close, overlap


def adjust_module_count(chains: List["PortChain"], shapes: List[Polygon], target: int, c_o: float,
                        c_i: float, min_c2c: float, anchor: XY, first_port: int, log: List[str]) -> Dict:
    """Forces the TOTAL number of modules to `target`.

    fewer : removes the lowest-priority modules - fill (inner) first, then border, always the ones
            at the END of the wiring order, so every chain stays contiguous.
    more  : adds modules at the positions with the largest clearance (farthest-point filling),
            first inside the fill region, then in the rest of the allowed region.  Spacing is never
            below `min_c2c`; when the letters are full the shortfall is reported, nothing crashes."""
    cur = sum(len(c.pixels) for c in chains)
    info = {"requested": int(target), "before": cur, "added": 0, "removed": 0, "capacity": None}
    if target < cur:
        order = sorted(((1 if q.zone == "inner" else 0, ci, pi)
                        for ci, c in enumerate(chains) for pi, q in enumerate(c.pixels)), reverse=True)
        doomed = {(ci, pi) for _z, ci, pi in order[:cur - target]}
        for ci, c in enumerate(chains):
            c.pixels = [q for pi, q in enumerate(c.pixels) if (ci, pi) not in doomed]
        chains[:] = [c for c in chains if c.pixels]
        info["removed"] = cur - target
        log.append(f"Module count {target}: removed the last {cur - target} module(s) "
                   f"(fill first, then border).")
        return info
    if target == cur:
        return info

    need = min(target - cur, MAX_PIXELS - cur)
    if need <= 0:
        info["capacity"] = cur
        return info
    # ---- candidate lattice (sorted by x) for the two phases -------------------------
    step = min_c2c / 3.0
    total_area = sum(g.area for g in shapes) or 1.0
    if total_area / (0.866 * step * step) > GROW_MAX_CANDIDATES:
        step = math.sqrt(total_area / (0.866 * GROW_MAX_CANDIDATES))
    phases: List[Dict] = []
    for want_inner in (True, False):
        xs, ys, ss = [], [], []
        for si, g in enumerate(shapes):
            reg_o = g.buffer(-c_o, quad_segs=QUAD, join_style="round")
            if reg_o.is_empty:
                continue
            reg_i = g.buffer(-c_i, quad_segs=QUAD, join_style="round")
            for u in lattice_units(reg_o, step, "hex", 0.0, anchor):
                for x, y in u.pts:
                    inside_fill = (not reg_i.is_empty) and bool(shapely.contains_xy(reg_i, x, y))
                    if inside_fill == want_inner:
                        xs.append(x)
                        ys.append(y)
                        ss.append(si)
        order = np.argsort(xs) if xs else np.array([], int)
        phases.append({"inner": want_inner, "x": np.asarray(xs, float)[order], "y": np.asarray(ys, float)[order],
                       "s": np.asarray(ss, int)[order], "mind": None})
    rmax = 4.0 * min_c2c
    for ph in phases:
        ph["mind"] = np.full(len(ph["x"]), rmax)

    def stamp(x: float, y: float) -> None:
        for ph in phases:
            if not len(ph["x"]):
                continue
            lo, hi = np.searchsorted(ph["x"], [x - rmax, x + rmax])
            if hi > lo:
                d = np.hypot(ph["x"][lo:hi] - x, ph["y"][lo:hi] - y)
                np.minimum(ph["mind"][lo:hi], d, out=ph["mind"][lo:hi])

    for c in chains:
        for q in c.pixels:
            stamp(q.x, q.y)
    added = 0
    for ph in phases:
        while need > 0 and len(ph["x"]):
            k = int(ph["mind"].argmax())
            if ph["mind"][k] < min_c2c - 0.01:
                break
            x, y, si = float(ph["x"][k]), float(ph["y"][k]), int(ph["s"][k])
            _insert_cheapest(chains, Pixel(x, y, "inner" if ph["inner"] else "outer", si), first_port)
            stamp(x, y)
            need -= 1
            added += 1
    info["added"] = added
    if added < target - cur:
        info["capacity"] = cur + added
        log.append(f"Module count {target}: only {cur + added} fit at the minimum spacing of {min_c2c:g} mm "
                   f"(capacity reached, {target - cur - added} not placed).")
    else:
        log.append(f"Module count {target}: added {added} module(s) where the most space was left.")
    return info


# ----------------------------------------------------------------------------- main
def _split(seq: list, max_n: int) -> List[list]:
    if max_n and max_n > 0 and len(seq) > max_n:
        return [seq[i:i + max_n] for i in range(0, len(seq), max_n)]
    return [seq] if seq else []


def generate(shapes: List[Polygon], p: Params) -> Layout:
    log: List[str] = []
    shapes = sorted(shapes, key=lambda g: (g.centroid.x, g.centroid.y))
    if not shapes:
        return Layout([], ["No shapes loaded."], {}, [])

    d = float(p.module_dia)
    min_c2c = d + max(0.0, p.min_gap)
    o_pitch, i_pitch = float(p.outer_pitch), float(p.inner_pitch)
    if o_pitch < min_c2c:
        log.append(f"Border pitch raised {o_pitch:g} -> {min_c2c:g} mm (module + min gap).")
        o_pitch = min_c2c
    if i_pitch < min_c2c:
        log.append(f"Fill pitch raised {i_pitch:g} -> {min_c2c:g} mm (module + min gap).")
        i_pitch = min_c2c
    lamp = p.lamp_dia if p.lamp_dia > 0 else d
    if lamp > min_c2c + 1e-6:
        log.append(f"Note: DXF circle dia {lamp:g} mm is larger than the minimum spacing "
                   f"{min_c2c:g} mm - circles overlap in the drawing (use LedEdit 'fully accurate' import).")

    c_o = p.wall_margin + d / 2
    c_i = c_o + min_c2c + max(0.0, p.zone_gap)

    est = sum(g.length for g in shapes) / o_pitch + sum(g.area for g in shapes) / (0.8 * i_pitch ** 2)
    if est > MAX_PIXELS:
        raise ValueError(f"About {est:,.0f} pixels would be generated (limit {MAX_PIXELS:,}). "
                         f"Check 'Input units' and the pitch values.")

    allb = np.array([s.bounds for s in shapes])
    anchor = (float(allb[:, 0].min()), float(allb[:, 1].min()))

    # ---- optional: solve the pitches from target counts ----------------------------
    if p.outer_enabled and p.outer_target > 0:
        coords_all = [c for g in shapes for c in _outer_ring_coords(g, c_o)]
        total_len = sum(float(np.hypot(*np.diff(np.asarray(c), axis=0).T).sum()) for c in coords_all)
        if total_len > 0:
            ca = p.corner_angle if p.outer_corners else 0.0
            for k in (1.0, 1.02, 1.05, 1.1):
                o_pitch, got = _solve_pitch(
                    lambda pt: sum(len(sample_ring(c, pt, min_c2c, ca)) for c in coords_all),
                    int(math.ceil(p.outer_target * k)), min_c2c, max(min_c2c, total_len / p.outer_target))
                if got >= p.outer_target:
                    break
            log.append(f"Border target {p.outer_target}: pitch set to {o_pitch:.2f} mm -> {got} pixels.")
            if got < p.outer_target * 0.98:
                log.append(f"  (cannot reach the target - modules would be closer than {min_c2c:g} mm)")
    if p.inner_enabled and p.inner_target > 0:
        regions = [g.buffer(-c_i, quad_segs=QUAD, join_style="round") for g in shapes]
        area = sum(r.area for r in regions)
        if area > 0:
            dens = 1.0 if p.inner_pattern != "hex" else 0.866

            def inner_count(pt: float) -> int:
                if p.inner_pattern == "rings":
                    return sum(len(u.pts) for g in shapes for u in ring_units(g, c_i, pt, min_c2c))
                return sum(len(u.pts) for r in regions
                           for u in lattice_units(r, pt, p.inner_pattern, p.inner_angle, anchor))

            for k in (1.0, 1.02, 1.05, 1.1):
                i_pitch, got = _solve_pitch(inner_count, int(math.ceil(p.inner_target * k)), min_c2c,
                                            max(min_c2c, math.sqrt(area / (dens * p.inner_target))))
                if got >= p.inner_target:
                    break
            log.append(f"Fill target {p.inner_target}: pitch set to {i_pitch:.2f} mm -> {got} pixels.")
            if got < p.inner_target * 0.98:
                log.append(f"  (cannot reach the target - modules would be closer than {min_c2c:g} mm)")
        else:
            log.append("Fill target ignored - the fill region is empty (strokes too narrow).")

    index = PointIndex(min_c2c)
    removed = {"outer": 0, "inner": 0}

    # ---- outer (priority) ----------------------------------------------------
    outer_rings: List[List[List[XY]]] = []
    for si, g in enumerate(shapes):
        kept_rings: List[List[XY]] = []
        if p.outer_enabled:
            raw = outer_rings_for_shape(g, c_o, o_pitch, min_c2c,
                                        p.corner_angle if p.outer_corners else 0.0)
            for ring in raw:
                kept = []
                for pt in ring:
                    if index.try_add(*pt):
                        kept.append(pt)
                    else:
                        removed["outer"] += 1
                if kept:
                    kept_rings.append(kept)
            if not kept_rings:
                log.append(f"Shape {si + 1}: no border pixels - strokes narrower than "
                           f"{2 * c_o:.0f} mm (2 x (wall margin + module/2)).")
        outer_rings.append(kept_rings)

    # ---- inner ---------------------------------------------------------------
    inner_units: List[List[Unit]] = []
    for si, g in enumerate(shapes):
        units: List[Unit] = []
        if p.inner_enabled:
            if p.inner_pattern == "rings":
                units = ring_units(g, c_i, i_pitch, min_c2c)
            else:
                region = g.buffer(-c_i, quad_segs=QUAD, join_style="round")
                units = lattice_units(region, i_pitch, p.inner_pattern, p.inner_angle, anchor)
            for u in units:
                kept = []
                for pt in u.pts:
                    if index.try_add(*pt):
                        kept.append(pt)
                    else:
                        removed["inner"] += 1
                u.pts = kept
            units = [u for u in units if u.pts]
            if not units:
                log.append(f"Shape {si + 1}: no fill pixels - strokes narrower than "
                           f"{2 * c_i:.0f} mm for the current margins/gaps.")
        inner_units.append(units)

    if removed["outer"] or removed["inner"]:
        log.append(f"Removed too-close pixels: border {removed['outer']}, fill {removed['inner']}.")

    # ---- order each zone, shape by shape ---------------------------------------
    cur_o = cur_i = (anchor[0], anchor[1])
    outer_pts: List[List[XY]] = []
    inner_pts: List[List[XY]] = []
    for si in range(len(shapes)):
        seq = chain_rings(outer_rings[si], cur_o)
        if seq:
            cur_o = seq[-1]
        outer_pts.append(seq)
    # single line (border then fill): the fill starts next to where the border ends
    if p.wiring == "linked" and p.linked_order == "outer_first" and p.chain_scope != "letter":
        cur_i = cur_o
    bridges = 0
    for si, g in enumerate(shapes):
        if p.inner_pattern == "rings":
            seq, n = route_inner(g, inner_units[si], outer_pts[si][-1] if p.wiring == "linked"
                                 and p.chain_scope == "letter" and outer_pts[si] else cur_i)
            bridges += n
        else:
            seq = order_inner(inner_units[si], p.inner_pattern, p.inner_order, cur_i)
        if seq:
            cur_i = seq[-1]
        inner_pts.append(seq)
    if bridges:
        log.append(f"Wiring: {bridges} fill jump(s) cross a hole or gap; check these bridges.")

    def px(zone, si, pts):
        return [Pixel(x, y, zone, si) for x, y in pts]

    # ---- chains (before port split) --------------------------------------------
    letter_scope = p.chain_scope == "letter"
    specs: List[List[Pixel]] = []          # in port-number order
    spec_zone: List[str] = []              # "outer" / "inner" / "linked"
    if p.wiring == "linked":
        first, second = ("outer", "inner") if p.linked_order == "outer_first" else ("inner", "outer")
        src = {"outer": outer_pts, "inner": inner_pts}
        if letter_scope:
            for si in range(len(shapes)):
                s = px(first, si, src[first][si]) + px(second, si, src[second][si])
                if s:
                    specs.append(s)
                    spec_zone.append("linked")
        else:
            s = [q for si in range(len(shapes)) for q in px(first, si, src[first][si])]
            s += [q for si in range(len(shapes)) for q in px(second, si, src[second][si])]
            if s:
                specs.append(s)
                spec_zone.append("linked")
    else:
        for zone, src in (("outer", outer_pts), ("inner", inner_pts)):
            if letter_scope:
                for si in range(len(shapes)):
                    s = px(zone, si, src[si])
                    if s:
                        specs.append(s)
                        spec_zone.append(zone)
            else:
                s = [q for si in range(len(shapes)) for q in px(zone, si, src[si])]
                if s:
                    specs.append(s)
                    spec_zone.append(zone)

    # ---- ports -----------------------------------------------------------------
    chains: List[PortChain] = []
    next_port = max(1, int(p.outer_first_port))
    inner_started = False
    for spec, zn in zip(specs, spec_zone):
        if zn == "inner" and not inner_started:
            inner_started = True
            if p.inner_first_port and p.inner_first_port > 0:
                next_port = int(p.inner_first_port)
        for part in _split(spec, int(p.max_per_port)):
            chains.append(PortChain(next_port, part))
            next_port += 1

    # ---- optional: force the total module count, optional: flip every chain -------------
    limit = int(p.max_per_port)
    wanted = 1 if p.wiring == "linked" else 2
    if limit and p.chain_scope != "letter" and len(chains) > wanted:
        log.append(f"WARNING: design needs {len(chains)} ports at {limit} pixels each, more than the "
                   f"{wanted}-port controller has. Raise the pitch or use more controllers.")
    count_info = {"requested": 0, "before": sum(len(c.pixels) for c in chains), "added": 0,
                  "removed": 0, "capacity": None}
    # exact per-section counts: drop any surplus, spread evenly along the wiring order
    for zone, want in (("outer", p.outer_target if p.outer_enabled else 0),
                       ("inner", p.inner_target if p.inner_enabled else 0)):
        pix = [q for c in chains for q in c.pixels if q.zone == zone]
        extra = len(pix) - int(want)
        if want > 0 and extra > 0:
            drop = {id(pix[int((n + 0.5) * len(pix) / extra)]) for n in range(extra)}
            for c in chains:
                c.pixels = [q for q in c.pixels if id(q) not in drop]
            chains[:] = [c for c in chains if c.pixels]
            count_info["before"] -= extra
    if p.module_count > 0:
        count_info = adjust_module_count(chains, shapes, int(p.module_count), c_o, c_i, min_c2c, anchor,
                                         max(1, int(p.outer_first_port)), log)
    count_info.update(o_pitch=o_pitch, i_pitch=i_pitch)
    if p.reverse_chains:
        for ch in chains:
            ch.pixels.reverse()
        log.append("All wiring chains reversed (signal direction flipped).")

    # ---- optional map offset for the border zone ------------------------------------
    if p.outer_map_dx or p.outer_map_dy:
        for ch in chains:
            for q in ch.pixels:
                if q.zone == "outer":
                    q.x += p.outer_map_dx
                    q.y += p.outer_map_dy
        log.append(f"Border zone shifted by ({p.outer_map_dx:g}, {p.outer_map_dy:g}) mm in the exported map.")

    finish_chains(chains, shapes, p)
    stats = make_stats(chains, shapes)
    stats.update({
        "removed": removed, "min_c2c": min_c2c, "c_outer": c_o, "c_inner": c_i,
        "outer_pitch": o_pitch, "inner_pitch": i_pitch,
        "manual": {"added": 0, "deleted": 0, "moved": 0, "skipped": 0},
        "count": count_info,
    })
    return Layout(chains, log, stats, shapes)


# ----------------------------------------------------------------------------- manual editing
@dataclass
class ManualOp:
    """One manual edit, expressed in the coordinates shown on screen.

    add   : new pixel at (x, y) in `zone`
    del   : delete the pixel nearest to (x, y)
    move  : move the pixel nearest to (x, y) to (x2, y2) (it keeps its place in the wiring order)
    rev   : reverse the wiring direction of the chain (port) that contains the pixel nearest to (x, y)
    """
    kind: str                 # "add" | "del" | "move" | "rev"
    x: float
    y: float
    zone: str = "outer"
    x2: float = 0.0
    y2: float = 0.0


def _shape_index(shapes: List[Polygon], x: float, y: float) -> int:
    if not shapes:
        return 0
    pt = Point(x, y)
    best, bd = 0, float("inf")
    for i, g in enumerate(shapes):
        if g.contains(pt):
            return i
        dist = g.distance(pt)
        if dist < bd:
            best, bd = i, dist
    return best


def nearest_pixel(layout: Layout, x: float, y: float, tol: float) -> Optional[Pixel]:
    """The pixel closest to (x, y) within tol (mm), or None."""
    pixels = layout.pixels
    if not pixels:
        return None
    arr = np.array([(q.x, q.y) for q in pixels])
    d = np.hypot(arr[:, 0] - x, arr[:, 1] - y)
    k = int(d.argmin())
    return pixels[k] if d[k] <= tol else None


def _insert_cheapest(chains: List[PortChain], q: Pixel, first_port: int) -> None:
    """Puts q into the chain/position of its zone where it adds the least wire."""
    best = None
    for ci, c in enumerate(chains):
        pts = c.pixels
        if not any(r.zone == q.zone for r in pts):
            continue
        n = len(pts)
        for i in range(n + 1):
            prev = pts[i - 1] if i > 0 else None
            nxt = pts[i] if i < n else None
            if not ((prev is not None and prev.zone == q.zone) or (nxt is not None and nxt.zone == q.zone)):
                continue
            if prev is not None and nxt is not None:
                cost = (math.hypot(prev.x - q.x, prev.y - q.y) + math.hypot(nxt.x - q.x, nxt.y - q.y)
                        - math.hypot(prev.x - nxt.x, prev.y - nxt.y))
            elif prev is not None:
                cost = math.hypot(prev.x - q.x, prev.y - q.y)
            else:
                cost = math.hypot(nxt.x - q.x, nxt.y - q.y)
            if best is None or cost < best[0]:
                best = (cost, ci, i)
    if best is None:                           # no chain for this zone yet -> start a new port
        port = max([c.port for c in chains], default=first_port - 1) + 1
        chains.append(PortChain(port, [q]))
    else:
        chains[best[1]].pixels.insert(best[2], q)


def apply_manual_ops(layout: Layout, ops: Sequence[ManualOp], p: Params) -> Layout:
    """Returns a NEW layout = generated layout + manual edits (the input is never modified)."""
    chains = [PortChain(c.port, [Pixel(q.x, q.y, q.zone, q.shape) for q in c.pixels])
              for c in layout.chains]
    shapes = layout.shapes
    log = list(layout.log)
    tol = max(1.0, p.module_dia * 0.5)
    counts = {"added": 0, "deleted": 0, "moved": 0, "skipped": 0}     # "flipped" appears only after a flip
    cache: Dict[int, np.ndarray] = {}

    def find(x, y):
        best = None
        for ci, c in enumerate(chains):
            if not c.pixels:
                continue
            arr = cache.get(ci)
            if arr is None or len(arr) != len(c.pixels):
                arr = cache[ci] = np.array([(q.x, q.y) for q in c.pixels])
            dd = np.hypot(arr[:, 0] - x, arr[:, 1] - y)
            k = int(dd.argmin())
            if dd[k] <= tol and (best is None or dd[k] < best[0]):
                best = (float(dd[k]), ci, k)
        return None if best is None else (best[1], best[2])

    def phys(zone, x, y):
        return (x - p.outer_map_dx, y - p.outer_map_dy) if zone == "outer" else (x, y)

    for op in ops:
        if op.kind == "add":
            sx, sy = phys(op.zone, op.x, op.y)
            _insert_cheapest(chains, Pixel(op.x, op.y, op.zone, _shape_index(shapes, sx, sy)),
                             max(1, int(p.outer_first_port)))
            cache.clear()
            counts["added"] += 1
            continue
        hit = find(op.x, op.y)
        if hit is None:
            counts["skipped"] += 1
            continue
        ci, k = hit
        if op.kind == "del":
            del chains[ci].pixels[k]
            if not chains[ci].pixels:
                chains.pop(ci)
            cache.clear()
            counts["deleted"] += 1
        elif op.kind == "move":
            q = chains[ci].pixels[k]
            q.x, q.y = op.x2, op.y2
            sx, sy = phys(q.zone, q.x, q.y)
            q.shape = _shape_index(shapes, sx, sy)
            cache.pop(ci, None)
            counts["moved"] += 1
        elif op.kind == "rev":
            chains[ci].pixels.reverse()
            cache.pop(ci, None)
            counts["flipped"] = counts.get("flipped", 0) + 1

    finish_chains(chains, shapes, p)
    stats = dict(layout.stats)
    stats.update(make_stats(chains, shapes))
    stats["manual"] = counts
    if counts["skipped"]:
        log.append(f"{counts['skipped']} manual edit(s) no longer match a pixel and were ignored.")
    return Layout(chains, log, stats, shapes)

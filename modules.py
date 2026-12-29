"""Workspace 2 engine: rectangular lens modules inside channel letters.

Each letter is shrunk by the wall margin, then packed with rows of modules:

* a row is a band of the module width; the band is intersected with the letter and every
  interval where the *whole* band is inside the letter can hold modules (centred, separated by
  `module_gap`); rows are `row_gap` apart,
* several row offsets are tried and the best one is kept,
* any angle: the letter is rotated by -angle, packed with horizontal rows and the result is
  rotated back (0 and 90 degrees use exact axis-aligned code paths),
* "auto" tries horizontal / vertical as first pass and fills what is left with the other one,
  "best" searches all angles of a step (e.g. 15 deg, or free) and fills the leftovers at +90 deg.

A module is a rectangle (w = length along the signal axis, h = width) with a free `angle`
(0-360, counter-clockwise), a `mirror` flag and optional per-lens offsets in its own frame.

Manual editing (Add / Move / Delete / Rotate / Flip / Mirror / lens pieces / wiring order) is a
list of ModuleOp replayed on top of the generated layout, see apply_module_ops.
"""
from __future__ import annotations

import math
from dataclasses import replace, dataclass, field
from typing import Dict, List, Optional, Sequence, Set, Tuple

import numpy as np
from shapely import STRtree
from shapely.affinity import affine_transform, rotate
from shapely.geometry import Point, Polygon, box
from shapely.ops import unary_union

from .layout import iter_polygons
from .params import ModuleParams

XY = Tuple[float, float]
N_OFFSETS = 3          # row offsets tried per pass
N_OFFSETS_SEARCH = 2   # ... while searching angles


# ----------------------------------------------------------------------------- types
@dataclass(eq=False)
class Module:
    cx: float
    cy: float
    w: float                          # length (signal axis, local x)
    h: float                          # width  (local y)
    angle: float = 0.0                # degrees CCW; "H" / "V" are accepted for 0 / 90
    shape: int = -1                   # letter index, -1 = outside every letter
    manual: bool = False
    flag: str = ""                    # "" | "outside" | "overlap"
    mirror: bool = False              # mirrored (flipped over) module
    lens_off: Dict[int, XY] = field(default_factory=dict)   # lens index -> offset in the module frame
    lens_flags: Set[int] = field(default_factory=set)
    seq: int = 0                      # position in its wiring chain (1-based, 0 = not wired)

    def __post_init__(self):
        if isinstance(self.angle, str):                       # backwards compatible "H" / "V"
            self.angle = 90.0 if self.angle.upper() == "V" else 0.0

    # ---- geometry ----
    @property
    def orient(self) -> str:
        a = self.angle % 180.0
        if min(a, 180.0 - a) < 0.01:
            return "H"
        return "V" if abs(a - 90.0) < 0.01 else "A"

    def to_world(self, lx: float, ly: float) -> XY:
        if self.mirror:
            ly = -ly
        r = math.radians(self.angle)
        c, s = math.cos(r), math.sin(r)
        return self.cx + lx * c - ly * s, self.cy + lx * s + ly * c

    def to_local(self, x: float, y: float) -> XY:
        r = math.radians(self.angle)
        c, s = math.cos(r), math.sin(r)
        dx, dy = x - self.cx, y - self.cy
        lx, ly = dx * c + dy * s, -dx * s + dy * c
        return lx, (-ly if self.mirror else ly)

    def corners(self) -> List[XY]:
        hw, hh = self.w / 2, self.h / 2
        return [self.to_world(-hw, -hh), self.to_world(hw, -hh), self.to_world(hw, hh), self.to_world(-hw, hh)]

    @property
    def rect(self) -> Polygon:
        return Polygon(self.corners())

    def contains(self, x: float, y: float) -> bool:
        lx, ly = self.to_local(x, y)
        return abs(lx) <= self.w / 2 and abs(ly) <= self.h / 2

    def bbox_size(self) -> XY:
        cs = self.corners()
        xs, ys = [c[0] for c in cs], [c[1] for c in cs]
        return max(xs) - min(xs), max(ys) - min(ys)

    def clone(self) -> "Module":
        return Module(self.cx, self.cy, self.w, self.h, self.angle, self.shape, self.manual, self.flag,
                      self.mirror, dict(self.lens_off))


@dataclass
class ModuleOp:
    """add      : new module at (x, y); orient "H" / "V" or "A" (= use `angle`), `mirror`
    del      : delete the module under (x, y)
    move     : module under (x, y) -> (x2, y2)
    rot      : +90 degrees          turn : + `angle` degrees        setangle : angle = `angle`
    flip     : +180 degrees (upside-down / reversed signal direction)
    mirror   : toggle mirrored
    lens     : lens `idx` of the module -> offset (x2, y2) in the module frame
    lensreset: all lenses (idx < 0) or lens `idx` back to the default position
    wire     : append the module to the manual wiring order of its letter
    wirerev  : reverse the wiring direction of the chain of the module's letter
    wireclear: forget every manual wiring edit (back to automatic wiring)"""
    kind: str
    x: float = 0.0
    y: float = 0.0
    orient: str = "H"
    x2: float = 0.0
    y2: float = 0.0
    angle: float = 0.0
    mirror: bool = False
    idx: int = -1


@dataclass
class WireChain:
    letter: int
    modules: List[Module]
    reversed: bool = False

    def length(self) -> float:
        return sum(math.hypot(a.cx - b.cx, a.cy - b.cy) for a, b in zip(self.modules, self.modules[1:]))


@dataclass
class ModuleLayout:
    modules: List[Module]
    shapes: List[Polygon]
    log: List[str]
    stats: Dict = field(default_factory=dict)
    chains: List[WireChain] = field(default_factory=list)


# ----------------------------------------------------------------------------- module geometry
def long_short(mp: ModuleParams) -> Tuple[float, float]:
    a, b = float(mp.mod_length), float(mp.mod_width)
    return (max(a, b), min(a, b))


def module_dims(mp: ModuleParams) -> Tuple[float, float]:
    """(length, width) of the module in its own frame."""
    return long_short(mp)


def footprint(mp: ModuleParams, orient: str) -> Tuple[float, float]:
    """Axis-aligned footprint of a module placed horizontally ("H") or vertically ("V")."""
    L, S = long_short(mp)
    return (L, S) if orient == "H" else (S, L)


def lens_layout(w: float, h: float, n: int) -> Tuple[List[XY], float]:
    """Default lens centres relative to the module centre (module frame) + lens diameter."""
    if n <= 0:
        return [], 0.0
    if n == 4 and abs(w - h) <= 0.25 * max(w, h):                 # square module -> 2 x 2
        dx, dy = w / 4, h / 4
        return [(-dx, -dy), (dx, -dy), (-dx, dy), (dx, dy)], 0.6 * min(w, h) / 2
    long_x = w >= h
    L = w if long_x else h
    S = h if long_x else w
    cell = L / n
    cs = [((-L / 2 + cell * (i + 0.5)), 0.0) for i in range(n)]
    if not long_x:
        cs = [(0.0, c[0]) for c in cs]
    return cs, min(0.62 * S, 0.7 * cell)


def lens_local(m: Module, n: int) -> Tuple[List[XY], float]:
    """Lens centres in the module frame INCLUDING manual offsets."""
    rel, dia = lens_layout(m.w, m.h, n)
    out = []
    for i, (dx, dy) in enumerate(rel):
        ox, oy = m.lens_off.get(i, (0.0, 0.0))
        out.append((dx + ox, dy + oy))
    return out, dia


def lens_centres(m: Module, n: int) -> Tuple[List[XY], float]:
    """World lens centres (rotation, mirror and manual piece offsets applied) + lens diameter."""
    loc, dia = lens_local(m, n)
    return [m.to_world(x, y) for x, y in loc], dia


def _lens_flags(m: Module, n: int) -> Set[int]:
    """Lenses that were dragged outside the module or onto another lens."""
    if not m.lens_off:
        return set()
    loc, dia = lens_local(m, n)
    flags: Set[int] = set()
    for i, (x, y) in enumerate(loc):
        if abs(x) > m.w / 2 + 1e-6 or abs(y) > m.h / 2 + 1e-6:
            flags.add(i)
        for j in range(i + 1, len(loc)):
            if math.hypot(x - loc[j][0], y - loc[j][1]) < dia * 0.9:
                flags.add(i)
                flags.add(j)
    return flags


# ----------------------------------------------------------------------------- packing
def _row_modules(region, minx: float, maxx: float, y0: float, w: float, h: float, gx: float) -> List[XY]:
    band = box(minx - 1.0, y0, maxx + 1.0, y0 + h)
    gaps = band.difference(region)
    ivs = sorted((g.bounds[0], g.bounds[2]) for g in iter_polygons(gaps) if g.area > 1e-3)
    free: List[Tuple[float, float]] = []
    cursor = minx - 1.0
    for a, b in ivs:
        if a > cursor:
            free.append((cursor, a))
        cursor = max(cursor, b)
    if cursor < maxx + 1.0:
        free.append((cursor, maxx + 1.0))
    out: List[XY] = []
    for a, b in free:
        length = b - a + 1e-6
        if length < w:
            continue
        n = int((length + gx) // (w + gx))
        total = n * w + (n - 1) * gx
        start = a + (length - total) / 2.0
        for i in range(n):
            out.append((start + w / 2 + i * (w + gx), y0 + h / 2))
    return out


def _pack_rows(region, w: float, h: float, gx: float, gy: float, n_off: int = N_OFFSETS) -> List[XY]:
    """Best packing of w x h rectangles in rows (long side along the row) inside `region`."""
    if region is None or region.is_empty:
        return []
    minx, miny, maxx, maxy = region.bounds
    pitch = h + gy
    best: List[XY] = []
    for k in range(n_off):
        y0 = miny + k * pitch / n_off
        out: List[XY] = []
        while y0 + h <= maxy + 1e-9:
            out.extend(_row_modules(region, minx, maxx, y0, w, h, gx))
            y0 += pitch
        if len(out) > len(best):
            best = out
    return best


_SWAP = [0, 1, 1, 0, 0, 0]


def _pack(region, orient: str, L: float, S: float, gx: float, gy: float) -> List[XY]:
    """Axis-aligned packing: "H" (rows along x) or "V" (rows along y)."""
    if orient == "H":
        return _pack_rows(region, L, S, gx, gy)
    swapped = affine_transform(region, _SWAP)                 # x <-> y
    return [(cy, cx) for cx, cy in _pack_rows(swapped, L, S, gx, gy)]


def _pack_at(region, angle: float, L: float, S: float, gx: float, gy: float,
             n_off: int = N_OFFSETS) -> List[XY]:
    """Packing with rows at any angle (degrees, CCW): rotate the letter by -angle, pack, rotate back."""
    if region is None or region.is_empty:
        return []
    a = angle % 180.0
    if min(a, 180.0 - a) < 1e-6:
        return _pack_rows(region, L, S, gx, gy, n_off)
    if abs(a - 90.0) < 1e-6:
        swapped = affine_transform(region, _SWAP)
        return [(cy, cx) for cx, cy in _pack_rows(swapped, L, S, gx, gy, n_off)]
    rot = rotate(region, -angle, origin=(0, 0))
    r = math.radians(angle)
    c, s = math.cos(r), math.sin(r)
    return [(x * c - y * s, x * s + y * c) for x, y in _pack_rows(rot, L, S, gx, gy, n_off)]


def _rect(cx: float, cy: float, orient, L: float, S: float) -> Polygon:
    """Module rectangle; `orient` is "H" / "V" or an angle in degrees."""
    angle = (90.0 if orient == "V" else 0.0) if isinstance(orient, str) else float(orient)
    return Module(cx, cy, L, S, angle).rect


def _two_pass(region, a1: float, L: float, S: float, gx: float, gy: float, n_off: int,
              second: bool) -> List[Tuple[float, float, float]]:
    p1 = _pack_at(region, a1, L, S, gx, gy, n_off)
    res = [(x, y, a1) for x, y in p1]
    if second:
        a2 = (a1 + 90.0) % 360.0
        pad = max(gx, gy)
        if p1:
            used = unary_union([_rect(x, y, a1, L, S).buffer(pad, join_style=2) for x, y in p1])
            leftover = region.difference(used)
        else:
            leftover = region
        res += [(x, y, a2) for x, y in _pack_at(leftover, a2, L, S, gx, gy, n_off)]
    return res


def _search_angles(step: float, span: float) -> List[float]:
    st = step if step > 0 else 15.0
    n = max(1, int(round(span / st)))
    return [i * span / n for i in range(n)]


def _best_angles(region, L: float, S: float, gx: float, gy: float, step: float, square: bool) -> List[float]:
    """Most promising angles (degrees) for `region`, best first (fast 2-offset search)."""
    span = 90.0 if square else 180.0
    scores = {}
    for a in _search_angles(step, span):
        scores[a] = len(_pack_at(region, a, L, S, gx, gy, N_OFFSETS_SEARCH))

    def pref(a):                                              # prefer axis-aligned on ties
        return (min(a % 90.0, 90.0 - a % 90.0), a)

    top = sorted(scores, key=lambda a: (-scores[a],) + pref(a))[:3]
    totals = {a: len(_two_pass(region, a, L, S, gx, gy, N_OFFSETS_SEARCH, not square)) for a in top}
    if step <= 0:                                             # free: refine +-7 degrees in 1 degree steps
        centre = sorted(totals, key=lambda a: (-totals[a],) + pref(a))[0]
        for d in range(-7, 8):
            a = (centre + d) % span
            if a not in totals:
                totals[a] = len(_two_pass(region, a, L, S, gx, gy, N_OFFSETS_SEARCH, not square))
    return sorted(totals, key=lambda a: (-totals[a],) + pref(a))[:3]


def _pack_tight(region, mp: ModuleParams) -> List[Tuple[float, float, float]]:
    """Fullest of the Auto / Best-angle layouts, then fill the gaps with modules tilted in 15 deg steps."""
    L, S = long_short(mp)
    gx, gy = mp.module_gap, mp.row_gap
    res = max((_pack_letter(region, replace(mp, orientation=m, angle_step=15.0)) for m in ("auto", "best")),
              key=len)
    pad, left, new = max(gx, gy), region, res
    for a in _search_angles(15.0, 90.0 if abs(L - S) < 1e-6 else 180.0):
        if new:
            left = left.difference(unary_union([_rect(x, y, t, L, S).buffer(pad, join_style=2)
                                                for x, y, t in new]))
        new = [(x, y, a) for x, y in _pack_at(left, a, L, S, gx, gy)]
        res = res + new
    return res


def _pack_letter(region, mp: ModuleParams) -> List[Tuple[float, float, float]]:
    """[(cx, cy, angle)] for one letter."""
    L, S = long_short(mp)
    gx, gy = mp.module_gap, mp.row_gap
    if region.is_empty:
        return []
    square = abs(L - S) < 1e-6
    mode = mp.orientation
    if mode == "tight":
        return _pack_tight(region, mp)
    if mode == "angle":
        return [(x, y, mp.angle % 360.0) for x, y in _pack_at(region, mp.angle, L, S, gx, gy)]
    if mode == "best":
        cands = _best_angles(region, L, S, gx, gy, mp.angle_step, square)
        for axis in (0.0, 90.0):                             # never worse than the axis-aligned layouts
            if axis not in cands and (not square or axis == 0.0):
                cands.append(axis)
        best_res: List[Tuple[float, float, float]] = []
        for a in cands:
            res = _two_pass(region, a, L, S, gx, gy, N_OFFSETS, not square)
            if len(res) > len(best_res):
                best_res = res
        return best_res
    if square or mode == "horizontal":
        return [(x, y, 0.0) for x, y in _pack(region, "H", L, S, gx, gy)]
    if mode == "vertical":
        return [(x, y, 90.0) for x, y in _pack(region, "V", L, S, gx, gy)]

    best: List[Tuple[float, float, float]] = []             # auto: horizontal / vertical, best first
    for first, second in ((0.0, 90.0), (90.0, 0.0)):
        p1 = _pack(region, "H" if first == 0.0 else "V", L, S, gx, gy)
        res = [(x, y, first) for x, y in p1]
        pad = max(gx, gy)
        if p1:
            used = unary_union([_rect(x, y, first, L, S).buffer(pad, join_style=2) for x, y in p1])
            leftover = region.difference(used)
        else:
            leftover = region
        res += [(x, y, second) for x, y in _pack(leftover, "H" if second == 0.0 else "V", L, S, gx, gy)]
        if len(res) > len(best):
            best = res
    return best


# ----------------------------------------------------------------------------- statistics
def _shape_for(shapes: List[Polygon], x: float, y: float) -> int:
    pt = Point(x, y)
    for i, g in enumerate(shapes):
        if g.contains(pt):
            return i
    return -1


def _finalise(modules: List[Module], shapes: List[Polygon], mp: ModuleParams) -> Dict:
    """Assigns letters, flags problems and builds the statistics."""
    for m in modules:
        m.shape = _shape_for(shapes, m.cx, m.cy)
        m.flag = ""
        if m.shape < 0 or not shapes[m.shape].buffer(0.01).contains(m.rect):
            m.flag = "outside"
        m.lens_flags = _lens_flags(m, mp.lenses)
    if modules:
        rects = [m.rect for m in modules]
        tree = STRtree(rects)
        for i, r in enumerate(rects):
            for j in tree.query(r, predicate="intersects"):
                j = int(j)
                if j != i and r.intersection(rects[j]).area > 1e-3:
                    modules[i].flag = modules[i].flag or "overlap"
                    break
    per = [{"modules": 0, "lenses": 0} for _ in shapes]
    unassigned = 0
    for m in modules:
        if m.shape >= 0:
            per[m.shape]["modules"] += 1
            per[m.shape]["lenses"] += mp.lenses
        else:
            unassigned += 1
    n_mod = len(modules)
    n_flag = sum(1 for m in modules if m.flag)
    return {
        "per_shape": per, "modules": n_mod, "lenses": n_mod * mp.lenses,
        "unassigned": unassigned, "flagged": n_flag,
        "lens_flagged": sum(len(m.lens_flags) for m in modules),
        "manual": {"added": 0, "deleted": 0, "moved": 0, "rotated": 0, "mirrored": 0,
                   "pieces": 0, "wired": 0, "skipped": 0},
        "wiring": {"chains": 0, "length_mm": 0.0},
    }


# ----------------------------------------------------------------------------- wiring
def _nn_order(mods: List[Module], start: XY) -> List[Module]:
    if not mods:
        return []
    pts = np.array([(m.cx, m.cy) for m in mods])
    used = np.zeros(len(mods), bool)
    cur = np.asarray(start, float)
    out = []
    for _ in range(len(mods)):
        d = ((pts - cur) ** 2).sum(1)
        d[used] = np.inf
        i = int(d.argmin())
        used[i] = True
        out.append(mods[i])
        cur = pts[i]
    return out


def _two_opt(order: List[Module], max_n: int = 120, sweeps: int = 12) -> List[Module]:
    """Shortens an open path by reversing segments (skipped for long chains)."""
    n = len(order)
    if n < 4 or n > max_n:
        return order
    pts = [(m.cx, m.cy) for m in order]
    idx = list(range(n))

    def d(a, b):
        return math.hypot(pts[a][0] - pts[b][0], pts[a][1] - pts[b][1])

    for _ in range(sweeps):
        improved = False
        for i in range(0, n - 1):
            for j in range(i + 1, n):
                before = (d(idx[i - 1], idx[i]) if i > 0 else 0.0) + (d(idx[j], idx[j + 1]) if j < n - 1 else 0.0)
                after = (d(idx[i - 1], idx[j]) if i > 0 else 0.0) + (d(idx[i], idx[j + 1]) if j < n - 1 else 0.0)
                if after < before - 1e-9:
                    idx[i:j + 1] = reversed(idx[i:j + 1])
                    improved = True
        if not improved:
            break
    return [order[k] for k in idx]


def _serpentine(mods: List[Module], start: XY) -> List[Module]:
    """Row by row, back and forth.  Modules are grouped by angle; each group is walked in its own
    row direction, groups are chained so that each starts near the end of the previous one."""
    groups: Dict[int, List[Module]] = {}
    for m in mods:
        groups.setdefault(int(round(m.angle % 180.0)) % 180, []).append(m)
    chain: List[Module] = []
    cur = start
    for key in sorted(groups, key=lambda k: (-len(groups[k]), k)):
        g = groups[key]
        th = math.radians(key)
        c, s = math.cos(th), math.sin(th)
        tol = 0.5 * min(m.h for m in g)
        pts = sorted(((m.cx * c + m.cy * s, -m.cx * s + m.cy * c, m) for m in g), key=lambda t: t[1])
        rows: List[List[Tuple[float, float, Module]]] = []
        for p in pts:
            if rows and p[1] - rows[-1][0][1] <= tol:
                rows[-1].append(p)
            else:
                rows.append([p])
        seq: List[Module] = []
        for ri, row in enumerate(rows):
            row.sort(key=lambda t: t[0], reverse=bool(ri % 2))
            seq.extend(t[2] for t in row)
        if seq and math.hypot(seq[-1].cx - cur[0], seq[-1].cy - cur[1]) < math.hypot(seq[0].cx - cur[0], seq[0].cy - cur[1]):
            seq.reverse()
        chain.extend(seq)
        if seq:
            cur = (seq[-1].cx, seq[-1].cy)
    return chain


def _order_letter(mods: List[Module], head: List[Module], mp: ModuleParams) -> List[Module]:
    head_set = set(map(id, head))
    rest = [m for m in mods if id(m) not in head_set]
    minx = min(m.cx for m in mods)
    miny = min(m.cy for m in mods)
    start = (head[-1].cx, head[-1].cy) if head else (minx, miny)
    if mp.wiring == "shortest":
        ordered = _two_opt(_nn_order(rest, start)) if rest else []
    else:
        ordered = _serpentine(rest, start)
    return list(head) + ordered


def build_wiring(modules: List[Module], shapes: List[Polygon], mp: ModuleParams,
                 head_seq: Sequence[Module] = (), rev_mods: Sequence[Module] = ()) -> List[WireChain]:
    """Daisy chains: automatic (serpentine / shortest) + manual start order + reversals."""
    for m in modules:
        m.seq = 0
    if mp.wiring == "none" or not modules:
        return []
    live = set(map(id, modules))
    by_letter: Dict[int, List[Module]] = {}
    for m in modules:
        by_letter.setdefault(m.shape, []).append(m)
    head_by: Dict[int, List[Module]] = {}
    seen: Set[int] = set()
    for m in head_seq:
        if id(m) in live and id(m) not in seen:
            seen.add(id(m))
            head_by.setdefault(m.shape, []).append(m)
    rev_letters: Set[int] = set()
    for m in rev_mods:
        if id(m) in live:
            rev_letters ^= {m.shape}
    chains: List[WireChain] = []
    for letter in sorted(by_letter):
        order = _order_letter(by_letter[letter], head_by.get(letter, []), mp)
        rev = (letter in rev_letters) != bool(mp.wire_reverse)
        if rev:
            order.reverse()
        chains.append(WireChain(letter, order, rev))
    if mp.wire_scope == "sign" and len(chains) > 1:
        chains = [WireChain(chains[0].letter, [m for c in chains for m in c.modules], chains[0].reversed)]
    for c in chains:
        for k, m in enumerate(c.modules, 1):
            m.seq = k
    return chains


def _wire_stats(layout_stats: Dict, chains: List[WireChain]) -> None:
    layout_stats["wiring"] = {"chains": len(chains), "length_mm": sum(c.length() for c in chains)}


# ----------------------------------------------------------------------------- main
def place_modules(shapes: List[Polygon], mp: ModuleParams) -> ModuleLayout:
    log: List[str] = []
    shapes = sorted(shapes, key=lambda g: (g.centroid.x, g.centroid.y))
    L, S = long_short(mp)
    modules: List[Module] = []
    for si, g in enumerate(shapes):
        region = g.buffer(-mp.wall_margin, quad_segs=8, join_style="round")
        found = _pack_letter(region, mp)
        for cx, cy, a in found:
            modules.append(Module(cx, cy, L, S, a % 360.0, si))
        if not found:
            log.append(f"Letter {si + 1}: no module fits (stroke narrower than "
                       f"{S + 2 * mp.wall_margin:.0f} mm incl. wall margins).")
    stats = _finalise(modules, shapes, mp)
    chains = build_wiring(modules, shapes, mp)
    _wire_stats(stats, chains)
    return ModuleLayout(modules, shapes, log, stats, chains)


# ----------------------------------------------------------------------------- manual editing
def module_at(layout: ModuleLayout, x: float, y: float) -> Optional[Module]:
    """Module whose rectangle contains (x, y); falls back to the nearest centre within half its size."""
    hit = None
    for m in layout.modules:                              # exact centre first (replayed edits)
        if abs(x - m.cx) < 1e-6 and abs(y - m.cy) < 1e-6:
            return m
    for m in reversed(layout.modules):
        if m.contains(x, y):
            return m
    best = float("inf")
    for m in layout.modules:
        d = math.hypot(x - m.cx, y - m.cy)
        if d < best and d <= max(m.w, m.h) / 2:
            hit, best = m, d
    return hit


def apply_module_ops(layout: ModuleLayout, ops: Sequence[ModuleOp], mp: ModuleParams) -> ModuleLayout:
    """Returns a NEW layout = generated layout + manual edits (the input is never modified)."""
    mods = [m.clone() for m in layout.modules]
    work = ModuleLayout(mods, layout.shapes, [], {})
    counts = {"added": 0, "deleted": 0, "moved": 0, "rotated": 0, "mirrored": 0,
              "pieces": 0, "wired": 0, "skipped": 0}
    head: List[Module] = []
    revs: List[Module] = []
    L, S = module_dims(mp)
    for op in ops:
        k = op.kind
        if k == "add":
            ang = op.angle if op.orient == "A" else (90.0 if op.orient == "V" else 0.0)
            mods.append(Module(op.x, op.y, L, S, ang % 360.0, -1, True, mirror=op.mirror))
            counts["added"] += 1
            continue
        if k == "wireclear":
            head.clear()
            revs.clear()
            counts["wired"] += 1
            continue
        m = module_at(work, op.x, op.y)
        if m is None:
            counts["skipped"] += 1
            continue
        if k == "del":
            mods.remove(m)
            head[:] = [h for h in head if h is not m]
            revs[:] = [r for r in revs if r is not m]
            counts["deleted"] += 1
        elif k == "move":
            m.cx, m.cy, m.manual = op.x2, op.y2, True
            counts["moved"] += 1
        elif k in ("rot", "turn", "setangle", "flip"):
            if k == "rot":
                m.angle = (m.angle + 90.0) % 360.0
            elif k == "turn":
                m.angle = (m.angle + op.angle) % 360.0
            elif k == "setangle":
                m.angle = op.angle % 360.0
            else:
                m.angle = (m.angle + 180.0) % 360.0
            m.manual = True
            counts["rotated"] += 1
        elif k == "mirror":
            m.mirror = not m.mirror
            m.manual = True
            counts["mirrored"] += 1
        elif k == "lens":
            m.lens_off[op.idx] = (op.x2, op.y2)
            m.manual = True
            counts["pieces"] += 1
        elif k == "lensreset":
            if op.idx < 0:
                m.lens_off.clear()
            else:
                m.lens_off.pop(op.idx, None)
            counts["pieces"] += 1
        elif k == "wire":
            if not any(h is m for h in head):
                head.append(m)
            counts["wired"] += 1
        elif k == "wirerev":
            revs.append(m)
            counts["wired"] += 1
    log = list(layout.log)
    stats = _finalise(mods, layout.shapes, mp)
    stats["manual"] = counts
    chains = build_wiring(mods, layout.shapes, mp, head, revs)
    _wire_stats(stats, chains)
    if counts["skipped"]:
        log.append(f"{counts['skipped']} manual edit(s) no longer match a module and were ignored.")
    return ModuleLayout(mods, layout.shapes, log, stats, chains)

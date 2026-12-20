"""Workspace 3 engine: nests letter outlines onto laser-cutting sheets.

Two modes (NestParams.nest_mode):

box      Letters are packed by bounding box with a MaxRects bin packer (several heuristics / sort
         orders are tried and the most compact result wins).  Optional 90 degree rotation.
contour  Tight nesting along the real outlines at several angles (angle step 90 / 45 / 30 / 15 /
         10 / 5 deg, or "free" = 15 deg search + 1 deg refinement).  Each letter is rasterised
         (outline buffered by half the letter gap), a FFT cross-correlation finds every collision-free
         position on the sheet for every angle, the lowest / left-most one wins, and an exact
         polygon-distance compaction pass then slides the letter down and left until it is exactly
         `letter_gap` from its neighbours.  Small letters can sit inside the counters of large ones.

In both modes every letter ends up at least `edge_margin` from the sheet edge and `letter_gap` from
its neighbours; letters that do not fit are moved to an additional sheet.  Each placement stores
its rigid transform (rotation about the origin by `angle`, then translation by `tx, ty`) so that
anything attached to a letter (modules, wiring) can be carried along: see transform_point().
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import shapely
from shapely import STRtree
from shapely.affinity import rotate, translate
from shapely.geometry import Polygon, box

from .params import NestParams

Rect = Tuple[float, float, float, float]


# ----------------------------------------------------------------------------- result types
@dataclass
class Placement:
    shape: int                   # letter index (0-based, same order as the other workspaces)
    poly: Polygon                # letter in sheet coordinates (origin = sheet corner)
    rotated: bool
    x: float                     # bounding-box origin on the sheet
    y: float
    w: float
    h: float
    angle: float = 0.0           # rotation about the origin (degrees, CCW) applied to the letter
    tx: float = 0.0              # translation applied after the rotation
    ty: float = 0.0


@dataclass
class Sheet:
    index: int
    width: float
    height: float
    placements: List[Placement] = field(default_factory=list)

    @property
    def letter_area(self) -> float:
        return sum(p.poly.area for p in self.placements)

    @property
    def utilisation(self) -> float:
        return self.letter_area / (self.width * self.height) if self.width * self.height else 0.0


@dataclass
class NestResult:
    sheets: List[Sheet]
    too_big: List[int]
    log: List[str]
    sheet_w: float
    sheet_h: float
    margin: float
    gap: float
    mode: str = "box"
    cell: float = 0.0            # contour mode: raster cell size (mm)


def transform_point(pl: Placement, x: float, y: float) -> Tuple[float, float]:
    """Letter coordinates -> sheet coordinates for a placement (rotation about the origin, then shift)."""
    r = math.radians(pl.angle)
    c, sn = math.cos(r), math.sin(r)
    return x * c - y * sn + pl.tx, x * sn + y * c + pl.ty


# ----------------------------------------------------------------------------- MaxRects packer
class _MaxRects:
    def __init__(self, w: float, h: float):
        self.free: List[Rect] = [(0.0, 0.0, w, h)]

    def find(self, w: float, h: float, allow_rot: bool, heur: str):
        best = None
        rots = (False, True) if allow_rot and abs(w - h) > 1e-9 else (False,)
        for fx, fy, fw, fh in self.free:
            for rot in rots:
                rw, rh = (h, w) if rot else (w, h)
                if rw <= fw + 1e-9 and rh <= fh + 1e-9:
                    if heur == "bssf":
                        score = (min(fw - rw, fh - rh), max(fw - rw, fh - rh))
                    elif heur == "baf":
                        score = (fw * fh - rw * rh, min(fw - rw, fh - rh))
                    else:                                   # bottom-left
                        score = (fy + rh, fx)
                    if best is None or score < best[0]:
                        best = (score, fx, fy, rw, rh, rot)
        return best

    def place(self, x: float, y: float, w: float, h: float) -> None:
        new: List[Rect] = []
        for fx, fy, fw, fh in self.free:
            if x >= fx + fw - 1e-9 or x + w <= fx + 1e-9 or y >= fy + fh - 1e-9 or y + h <= fy + 1e-9:
                new.append((fx, fy, fw, fh))
                continue
            if x > fx + 1e-9:
                new.append((fx, fy, x - fx, fh))
            if x + w < fx + fw - 1e-9:
                new.append((x + w, fy, fx + fw - (x + w), fh))
            if y > fy + 1e-9:
                new.append((fx, fy, fw, y - fy))
            if y + h < fy + fh - 1e-9:
                new.append((fx, y + h, fw, fy + fh - (y + h)))
        keep: List[Rect] = []
        for i, a in enumerate(new):
            contained = False
            for j, b in enumerate(new):
                if i != j and a[0] >= b[0] - 1e-9 and a[1] >= b[1] - 1e-9 \
                        and a[0] + a[2] <= b[0] + b[2] + 1e-9 and a[1] + a[3] <= b[1] + b[3] + 1e-9 \
                        and (a != b or i > j):
                    contained = True
                    break
            if not contained:
                keep.append(a)
        self.free = keep


def _bbox(poly: Polygon) -> Tuple[float, float, float, float]:
    return poly.bounds


def _pack_once(items: List[Tuple[int, float, float]], bin_w: float, bin_h: float,
               gap: float, allow_rot: bool, heur: str):
    """Packs (idx, w, h) boxes into as many bins as needed. Returns [[(idx, x, y, rotated), ...], ...]."""
    remaining = list(items)
    sheets: List[List[Tuple[int, float, float, bool]]] = []
    while remaining:
        mr = _MaxRects(bin_w, bin_h)
        placed: List[Tuple[int, float, float, bool]] = []
        rest = []
        for idx, w, h in remaining:
            hit = mr.find(w + gap, h + gap, allow_rot, heur)
            if hit is None:
                rest.append((idx, w, h))
                continue
            _s, fx, fy, rw, rh, rot = hit
            mr.place(fx, fy, rw, rh)
            placed.append((idx, fx, fy, rot))
        if not placed:                                   # nothing fits any more
            break
        sheets.append(placed)
        remaining = rest
    return sheets, remaining


def nest_letters(shapes: Sequence[Polygon], selected: Sequence[int], np_: NestParams) -> NestResult:
    if getattr(np_, "nest_mode", "box") == "contour":
        return _nest_contour(shapes, selected, np_)
    W, H = np_.sheet_mm()
    m, gap = max(0.0, np_.edge_margin), max(0.0, np_.letter_gap)
    log: List[str] = []
    if W <= 2 * m or H <= 2 * m:
        return NestResult([], list(selected), ["Sheet is smaller than twice the edge margin."], W, H, m, gap, "box")

    bin_w, bin_h = W - 2 * m + gap, H - 2 * m + gap
    items: List[Tuple[int, float, float]] = []
    too_big: List[int] = []
    for i in selected:
        if not (0 <= i < len(shapes)):
            continue
        x0, y0, x1, y1 = _bbox(shapes[i])
        w, h = x1 - x0, y1 - y0
        fits = (w + gap <= bin_w + 1e-9 and h + gap <= bin_h + 1e-9) or \
               (np_.allow_rotate and h + gap <= bin_w + 1e-9 and w + gap <= bin_h + 1e-9)
        if fits:
            items.append((i, w, h))
        else:
            too_big.append(i)
    if too_big:
        log.append("Too large for the sheet: " + ", ".join(f"letter {i + 1}" for i in too_big))

    best = None
    sorts = (lambda t: -(t[1] * t[2]), lambda t: -max(t[1], t[2]), lambda t: -t[2])
    for key in sorts:
        ordered = sorted(items, key=key)
        for heur in ("bssf", "baf", "bl"):
            sheets, rest = _pack_once(ordered, bin_w, bin_h, gap, np_.allow_rotate, heur)
            extent = 0.0
            for s in sheets:
                extent += max((y + (w if r else h)) for (idx, _x, y, r) in s
                              for (w, h) in [(_wh(shapes[idx]))]) if s else 0.0
            score = (len(rest), len(sheets), extent)
            if best is None or score < best[0]:
                best = (score, sheets, rest)

    sheets_out: List[Sheet] = []
    if best is not None:
        _score, sheets, rest = best
        too_big += [i for i, _w, _h in rest]
        for si, placed in enumerate(sheets):
            sh = Sheet(si, W, H)
            for idx, x, y, rot in placed:
                g = shapes[idx]
                if rot:
                    g = rotate(g, 90, origin=(0, 0))
                gx0, gy0, gx1, gy1 = g.bounds
                g = translate(g, m + x - gx0, m + y - gy0)
                sh.placements.append(Placement(idx, g, rot, m + x, m + y, gx1 - gx0, gy1 - gy0,
                                               90.0 if rot else 0.0, m + x - gx0, m + y - gy0))
            sheets_out.append(sh)
    return NestResult(sheets_out, too_big, log, W, H, m, gap, "box")


def _wh(poly: Polygon) -> Tuple[float, float]:
    x0, y0, x1, y1 = poly.bounds
    return (x1 - x0, y1 - y0)


# ============================================================================= contour (tight) nesting
def _fast_len(n: int) -> int:
    """Smallest 2/3/5-smooth number >= n (fast FFT size)."""
    while True:
        k = n
        for p in (2, 3, 5):
            while k % p == 0:
                k //= p
        if k == 1:
            return n
        n += 1


def contour_angles(step: float, allow_rotate: bool) -> List[float]:
    """Angles tried per letter. step 0 = free (coarse list here, refinement happens around the winner)."""
    if not allow_rotate:
        return [0.0]
    st = 15.0 if step <= 0 else float(step)
    n = max(1, int(round(360.0 / st)))
    return [i * 360.0 / n for i in range(n)]


@dataclass
class _Mask:
    angle: float
    poly: Polygon            # rotated letter, bounding box min at (0, 0)
    rx0: float               # bounding-box min of the rotated letter before normalising
    ry0: float
    w: float
    h: float
    grid: np.ndarray         # float mask, rows = y, cols = x
    area_cells: int


class _SheetRaster:
    def __init__(self, index: int, W: float, H: float, margin: float, gap: float, cell: float, padc: int):
        self.index, self.W, self.H, self.m, self.gap, self.cell, self.padc = index, W, H, margin, gap, cell, padc
        self.nx = int(math.ceil((W - 2 * margin) / cell))
        self.ny = int(math.ceil((H - 2 * margin) / cell))
        self.occ = np.zeros((self.ny + 2 * padc, self.nx + 2 * padc))
        self.placements: List[Placement] = []

    def used_rows(self) -> int:
        rows = np.flatnonzero(self.occ.any(axis=1))
        return int(rows[-1]) + 1 if len(rows) else 0

    def stamp(self, buffered: Polygon) -> None:
        """Marks every cell whose centre lies inside `buffered` (outline + half gap + half cell diagonal)."""
        x0, y0, x1, y1 = buffered.bounds
        i0 = int(math.floor((x0 - self.m) / self.cell)) - 1
        i1 = int(math.ceil((x1 - self.m) / self.cell)) + 1
        j0 = int(math.floor((y0 - self.m) / self.cell)) - 1
        j1 = int(math.ceil((y1 - self.m) / self.cell)) + 1
        i0, j0 = max(i0, -self.padc), max(j0, -self.padc)
        i1, j1 = min(i1, self.nx + self.padc), min(j1, self.ny + self.padc)
        if i1 <= i0 or j1 <= j0:
            return
        xs = self.m + (np.arange(i0, i1) + 0.5) * self.cell
        ys = self.m + (np.arange(j0, j1) + 0.5) * self.cell
        X, Y = np.meshgrid(xs, ys)
        inside = shapely.contains_xy(buffered, X.ravel(), Y.ravel()).reshape(X.shape)
        self.occ[j0 + self.padc:j1 + self.padc, i0 + self.padc:i1 + self.padc][inside] = 1.0


def _make_mask(poly: Polygon, angle: float, cell: float, pad: float) -> _Mask:
    g = rotate(poly, angle, origin=(0, 0)) if angle % 360.0 else poly
    x0, y0, x1, y1 = g.bounds
    g = translate(g, -x0, -y0)
    w, h = x1 - x0, y1 - y0
    buf = g.buffer(pad, quad_segs=6)
    mw, mh = int(math.ceil((w + 2 * pad) / cell)) + 1, int(math.ceil((h + 2 * pad) / cell)) + 1
    xs = -pad + (np.arange(mw) + 0.5) * cell
    ys = -pad + (np.arange(mh) + 0.5) * cell
    X, Y = np.meshgrid(xs, ys)
    grid = shapely.contains_xy(buf, X.ravel(), Y.ravel()).reshape(X.shape).astype(float)
    return _Mask(angle % 360.0, g, x0, y0, w, h, grid, int(grid.sum()))


def _compact(poly: Polygon, others: List[Polygon], bounds: Tuple[float, float, float, float],
             gap: float, cell: float) -> Tuple[Polygon, float, float]:
    """Slides `poly` down, then left, in shrinking steps while it stays `gap` away from `others`."""
    minx, miny, maxx, maxy = bounds
    tree = STRtree(others) if others else None

    def ok(p: Polygon) -> bool:
        b = p.bounds
        if b[0] < minx - 1e-9 or b[1] < miny - 1e-9 or b[2] > maxx + 1e-9 or b[3] > maxy + 1e-9:
            return False
        if tree is None:
            return True
        for j in tree.query(box(b[0] - gap, b[1] - gap, b[2] + gap, b[3] + gap)):
            if p.distance(others[int(j)]) < gap - 1e-6:
                return False
        return True

    tdx = tdy = 0.0
    step = cell
    while step >= 0.4:
        for _ in range(60):
            moved = False
            for dx, dy in ((0.0, -step), (-step, 0.0)):
                q = translate(poly, dx, dy)
                if ok(q):
                    poly, tdx, tdy, moved = q, tdx + dx, tdy + dy, True
            if not moved:
                break
        step /= 2.0
    return poly, tdx, tdy


def _nest_contour(shapes: Sequence[Polygon], selected: Sequence[int], np_: NestParams) -> NestResult:
    W, H = np_.sheet_mm()
    m, gap = max(0.0, np_.edge_margin), max(0.0, np_.letter_gap)
    log: List[str] = []
    if W <= 2 * m or H <= 2 * m:
        return NestResult([], list(selected), ["Sheet is smaller than twice the edge margin."], W, H, m, gap, "contour")
    uw, uh = W - 2 * m, H - 2 * m
    cell = min(25.0, max(2.0, gap * 0.75, math.sqrt(uw * uh / 100_000.0)))
    hd = 0.7072 * cell
    pad = gap / 2.0 + hd
    padc = int(math.ceil(pad / cell)) + 2
    free_mode = np_.angle_step <= 0 and np_.allow_rotate         # 1 degree refinement only when rotation is allowed
    coarse = contour_angles(np_.angle_step, np_.allow_rotate)

    parts = [i for i in selected if 0 <= i < len(shapes)]
    parts.sort(key=lambda i: -shapes[i].area)
    masks: Dict[Tuple[int, float], _Mask] = {}

    def get_mask(i: int, a: float) -> Optional[_Mask]:
        key = (i, round(a % 360.0, 4))
        if key not in masks:
            masks[key] = _make_mask(shapes[i], a, cell, pad)
        mk = masks[key]
        return mk if (mk.w <= uw + 1e-9 and mk.h <= uh + 1e-9) else None

    sheets: List[_SheetRaster] = []
    too_big: List[int] = []

    def search(sh: _SheetRaster, i: int, angles: Sequence[float], FA, S, R_c):
        """Best (score, mask, r, c) over `angles` on this sheet, or None."""
        best = None
        C = sh.occ.shape[1]
        for a in angles:
            mk = get_mask(i, a)
            if mk is None:
                continue
            a_h, a_w = mk.grid.shape
            if a_h > R_c or a_w > C:
                continue
            conf = np.fft.irfft2(FA * np.conj(np.fft.rfft2(mk.grid, S)), S)[:R_c - a_h + 1, :C - a_w + 1]
            free = conf < 0.5
            i_min = int(math.ceil(-pad / cell - 1e-9))
            i_max = int(math.floor((uw - pad - mk.w) / cell + 1e-9))
            j_min, j_max = i_min, int(math.floor((uh - pad - mk.h) / cell + 1e-9))
            r0, r1 = max(0, j_min + sh.padc), min(free.shape[0] - 1, j_max + sh.padc)
            c0, c1 = max(0, i_min + sh.padc), min(free.shape[1] - 1, i_max + sh.padc)
            if r1 < r0 or c1 < c0:
                continue
            sub = free[r0:r1 + 1, c0:c1 + 1]
            if not sub.any():
                continue
            rr, cc = np.nonzero(sub)
            k = int(np.lexsort((cc, rr))[0])                  # lowest row, then left-most column
            r, c = int(rr[k]) + r0, int(cc[k]) + c0
            top = m + (r - sh.padc) * cell + pad + mk.h
            score = (round(top / cell), (c - sh.padc) * cell, abs(((a + 180) % 360) - 180))
            if best is None or score < best[0]:
                best = (score, mk, r, c)
        return best

    def try_place(sh: _SheetRaster, i: int) -> bool:
        poly = shapes[i]
        free_cells = sh.occ.size - sh.occ.sum()
        probe = get_mask(i, 0.0) or next((get_mask(i, a) for a in coarse if get_mask(i, a)), None)
        if probe is None:
            return False
        if free_cells * cell * cell < poly.area:
            return False
        mh_max = max((get_mask(i, a).grid.shape[0] for a in coarse if get_mask(i, a)), default=0)
        R_c = min(sh.occ.shape[0], max(sh.used_rows(), 2 * sh.padc) + mh_max + 2)   # rows that can matter
        S = (_fast_len(R_c), _fast_len(sh.occ.shape[1]))
        FA = np.fft.rfft2(sh.occ[:R_c], S)
        best = search(sh, i, coarse, FA, S, R_c)
        if best is not None and free_mode:
            a0 = best[1].angle
            fine = [(a0 + d) % 360.0 for d in range(-7, 8) if d != 0]
            cand = search(sh, i, fine, FA, S, R_c)
            if cand is not None and cand[0] < best[0]:
                best = cand
        if best is None:
            return False
        _score, mk, r, c = best
        X = m + (c - sh.padc) * cell + pad
        Y = m + (r - sh.padc) * cell + pad
        placed = translate(mk.poly, X, Y)
        others = [p.poly for p in sh.placements]
        placed, ddx, ddy = _compact(placed, others, (m, m, W - m, H - m), gap, cell)
        x0, y0, x1, y1 = placed.bounds
        sh.stamp(placed.buffer(gap / 2.0 + hd, quad_segs=6))
        sh.placements.append(Placement(i, placed, mk.angle % 360.0 != 0.0, x0, y0, x1 - x0, y1 - y0,
                                       mk.angle, X - mk.rx0 + ddx, Y - mk.ry0 + ddy))
        return True

    for i in parts:
        done = False
        for sh in sheets:
            if try_place(sh, i):
                done = True
                break
        if not done:
            sh = _SheetRaster(len(sheets), W, H, m, gap, cell, padc)
            if try_place(sh, i):
                sheets.append(sh)
            else:
                too_big.append(i)
    if too_big:
        log.append("Too large for the sheet: " + ", ".join(f"letter {i + 1}" for i in sorted(too_big)))
    ang_txt = "free (15 deg + 1 deg refine)" if free_mode else f"{np_.angle_step:g} deg step"
    if np_.angle_step <= 0 and not np_.allow_rotate:
        ang_txt = "off"
    log.append(f"Contour nesting: {'rotation ' + ang_txt if np_.allow_rotate else 'no rotation'}, "
               f"raster cell {cell:.1f} mm, letters may sit inside counters.")
    out = []
    for sh in sheets:
        s_ = Sheet(sh.index, W, H, list(sh.placements))
        out.append(s_)
    return NestResult(out, sorted(too_big), log, W, H, m, gap, "contour", cell)

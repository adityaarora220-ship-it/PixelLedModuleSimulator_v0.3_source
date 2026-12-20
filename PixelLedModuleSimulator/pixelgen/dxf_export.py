"""DXF / CSV export for all three workspaces.

Workspace 1 - LedEdit-ready lamp diagram (export_all)
Workspace 2 - module layout: rotated rectangles + lens circles + optional wiring / direction layers
               (export_modules_dxf)
Workspace 3 - laser nesting: cut layers per sheet, optionally with the Workspace-2 modules and wiring
               carried along with every letter (export_nest_dxf)

Layers added for the wiring overlay (all optional, never written by the LedEdit export):
    MODULE_WIRING         polyline through the module centres of each daisy chain (signal flow)
    MODULE_WIRING_ARROWS  arrow head at the middle of every hop + a start circle on the first module
    MODULE_DIRECTION      arrow per module (signal direction) and a tick on the mirrored side

LedEdit-ready DXF (Workspace 1):

Per the LedEdit-K manual a "connected" lighting diagram is:
    * one CIRCLE per lamp (centre = lamp position),
    * single-line TEXT "P1", "P2" ... one per controller port,
    * a line from the text BASE POINT to the first lamp centre, then lamp -> lamp
      lines in wiring order.
Import it with LedEdit's "fully accurate" mode (line ends sit exactly on circle centres
and on the text insertion point).
"""
from __future__ import annotations

import csv
import math
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import ezdxf
from ezdxf import units as ezunits

from .layout import Layout, PortChain, iter_polygons
from .modules import Module, ModuleLayout, WireChain, lens_centres
from .nesting import NestResult, transform_point
from .params import ModuleParams, NestParams, Params

# layer name -> AutoCAD colour index
LAYERS = {
    "LED_OUTER": 1,      # red
    "LED_INNER": 5,      # blue
    "WIRE_OUTER": 2,     # yellow
    "WIRE_INNER": 3,     # green
    "WIRE_LINKED": 6,    # magenta (jump lines between zones)
    "PORT_LABELS": 7,
    "LETTER_OUTLINE": 8,
}


def _shift(layout: Layout, p: Params) -> Tuple[float, float]:
    if not p.move_to_origin:
        return (0.0, 0.0)
    xs, ys = [], []
    for c in layout.chains:
        for q in c.pixels:
            xs.append(q.x)
            ys.append(q.y)
        if c.label_xy:
            xs.append(c.label_xy[0])
            ys.append(c.label_xy[1])
    for g in layout.shapes:
        b = g.bounds
        xs += [b[0], b[2]]
        ys += [b[1], b[3]]
    return (min(xs), min(ys)) if xs else (0.0, 0.0)


def _write(path: Path, chains: List[PortChain], layout: Layout, p: Params,
           shift: Tuple[float, float]) -> None:
    doc = ezdxf.new(p.dxf_version)
    if p.dxf_version != "R12":
        doc.units = ezunits.MM
        doc.header["$MEASUREMENT"] = 1
    for name, aci in LAYERS.items():
        doc.layers.add(name, color=aci)
    msp = doc.modelspace()
    sx, sy = shift
    r = (p.lamp_dia if p.lamp_dia > 0 else p.module_dia) / 2.0

    def S(x, y):
        return (x - sx, y - sy)

    r12 = p.dxf_version == "R12"
    for ch in chains:
        pts = [S(q.x, q.y) for q in ch.pixels]
        for q, c in zip(ch.pixels, pts):
            msp.add_circle(c, r, dxfattribs={"layer": "LED_OUTER" if q.zone == "outer" else "LED_INNER"})

        if not p.wiring_lines:
            continue
        lab = S(*ch.label_xy)
        text = f"{p.port_prefix}{ch.port}"
        t = msp.add_text(text, height=p.label_height, dxfattribs={"layer": "PORT_LABELS"})
        t.set_placement(lab)                         # left/baseline -> insert point == base point

        def wlayer(q):
            return "WIRE_OUTER" if q.zone == "outer" else "WIRE_INNER"

        chain_pts = [lab] + pts
        if p.wire_entity == "polyline":
            lay = wlayer(ch.pixels[0])
            if r12:
                msp.add_polyline2d(chain_pts, dxfattribs={"layer": lay})
            else:
                msp.add_lwpolyline(chain_pts, dxfattribs={"layer": lay})
        else:
            msp.add_line(lab, pts[0], dxfattribs={"layer": wlayer(ch.pixels[0])})
            for a, b, qb, qa in zip(pts[:-1], pts[1:], ch.pixels[1:], ch.pixels[:-1]):
                lay = wlayer(qb) if qa.zone == qb.zone else "WIRE_LINKED"
                msp.add_line(a, b, dxfattribs={"layer": lay})

    if p.include_outline:
        for g in layout.shapes:
            for ring in [g.exterior, *g.interiors]:
                pl = [S(x, y) for x, y in ring.coords[:-1]]
                if r12:
                    msp.add_polyline2d(pl, close=True, dxfattribs={"layer": "LETTER_OUTLINE"})
                else:
                    msp.add_lwpolyline(pl, close=True, dxfattribs={"layer": "LETTER_OUTLINE"})
    doc.saveas(str(path))


def write_csv(path: Path, layout: Layout, shift) -> None:
    sx, sy = shift
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["global_index", "port", "index_in_port", "zone", "shape", "x_mm", "y_mm"])
        for c in layout.chains:
            for q in c.pixels:
                w.writerow([q.gidx, q.port, q.idx, q.zone, q.shape + 1,
                            f"{q.x - sx:.3f}", f"{q.y - sy:.3f}"])


def export_all(out_path, layout: Layout, p: Params) -> List[Path]:
    """Writes the requested DXF files next to out_path. Returns the files written."""
    out = Path(out_path)
    stem, folder = out.stem, out.parent
    shift = _shift(layout, p)
    written: List[Path] = []
    notes: List[str] = []

    if p.export_combined:
        f = folder / f"{stem}.dxf"
        _write(f, layout.chains, layout, p, shift)
        written.append(f)

    if p.export_zones:
        for zone, tag in (("outer", "OUTER"), ("inner", "INNER")):
            chains = [c for c in layout.chains if c.zones == {zone}]
            if chains:
                f = folder / f"{stem}_{tag}.dxf"
                _write(f, chains, layout, p, shift)
                written.append(f)
        if any(len(c.zones) > 1 for c in layout.chains):
            notes.append("Per-zone files skipped for linked chains (border and fill share a chain).")

    if p.export_ports:
        for c in layout.chains:
            f = folder / f"{stem}_{p.port_prefix}{c.port:02d}.dxf"
            _write(f, [c], layout, p, shift)
            written.append(f)

    if p.write_csv:
        f = folder / f"{stem}.csv"
        write_csv(f, layout, shift)
        written.append(f)

    layout.log.extend(notes)
    return written


# =============================================================================== shared helpers
def _ring(msp, pts, layer: str, r12: bool) -> None:
    """Closed polyline from a list of (x, y)."""
    if r12:
        msp.add_polyline2d(pts, close=True, dxfattribs={"layer": layer})
    else:
        msp.add_lwpolyline(pts, close=True, dxfattribs={"layer": layer})


def _new_doc(version: str, layers: Dict[str, int]):
    doc = ezdxf.new(version)
    if version != "R12":
        doc.units = ezunits.MM
        doc.header["$MEASUREMENT"] = 1
    for name, aci in layers.items():
        doc.layers.add(name, color=aci)
    return doc


# =============================================================================== Workspace 2
MODULE_LAYERS = {"MODULES": 4, "MODULES_FLAGGED": 1, "LENSES": 2, "LETTER_OUTLINE": 8}
MODULE_WIRING_LAYERS = {"MODULE_WIRING": 3, "MODULE_WIRING_ARROWS": 3, "MODULE_DIRECTION": 6}


def _line(msp, a, b, layer: str) -> None:
    msp.add_line(a, b, dxfattribs={"layer": layer})


def _arrow_head(msp, tip, direction, size: float, layer: str) -> None:
    """V-shaped arrow head with its tip at `tip`, pointing along `direction` (dx, dy)."""
    n = math.hypot(*direction) or 1.0
    ux, uy = direction[0] / n, direction[1] / n
    for sgn in (1, -1):
        ang = math.radians(150) * sgn
        c, sn = math.cos(ang), math.sin(ang)
        _line(msp, tip, (tip[0] + size * (ux * c - uy * sn), tip[1] + size * (ux * sn + uy * c)), layer)


def _module_direction(msp, m: Module, T) -> None:
    """Arrow along the signal direction (module +x) and a tick on the (mirrored) top side."""
    a = T(*m.to_world(-0.3 * m.w, 0.0))
    b = T(*m.to_world(0.3 * m.w, 0.0))
    _line(msp, a, b, "MODULE_DIRECTION")
    _arrow_head(msp, b, (b[0] - a[0], b[1] - a[1]), max(3.0, 0.12 * m.w), "MODULE_DIRECTION")
    _line(msp, T(*m.to_world(-0.3 * m.w, 0.5 * m.h)), T(*m.to_world(-0.3 * m.w, 0.2 * m.h)), "MODULE_DIRECTION")


def _wire_runs(chain: WireChain, letter: Optional[int]) -> List[List[Module]]:
    """Consecutive modules of the chain (restricted to one letter when `letter` is given)."""
    if letter is None:
        return [chain.modules]
    runs: List[List[Module]] = []
    cur: List[Module] = []
    for m in chain.modules:
        if m.shape == letter:
            cur.append(m)
        elif cur:
            runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)
    return runs


def _draw_modules(msp, modules: List[Module], chains: List[WireChain], mp: ModuleParams, T, r12: bool,
                  letter: Optional[int] = None, lenses: bool = True, wiring: bool = False,
                  direction: bool = False) -> None:
    """Draws modules (+ lenses, direction marks, wiring) through the coordinate map T(x, y).
    letter=None draws everything, letter=k only the modules / wiring of letter k."""
    for m in modules:
        if letter is not None and m.shape != letter:
            continue
        _ring(msp, [T(*c) for c in m.corners()], "MODULES_FLAGGED" if m.flag else "MODULES", r12)
        if lenses:
            centres, dia = lens_centres(m, mp.lenses)
            for cx, cy in centres:
                msp.add_circle(T(cx, cy), dia / 2, dxfattribs={"layer": "LENSES"})
        if direction:
            _module_direction(msp, m, T)
    if not wiring:
        return
    for ch in chains:
        for run in _wire_runs(ch, letter):
            pts = [T(m.cx, m.cy) for m in run]
            if len(pts) < 2:
                continue
            if r12:
                msp.add_polyline2d(pts, dxfattribs={"layer": "MODULE_WIRING"})
            else:
                msp.add_lwpolyline(pts, dxfattribs={"layer": "MODULE_WIRING"})
            msp.add_circle(pts[0], 3.0, dxfattribs={"layer": "MODULE_WIRING_ARROWS"})     # chain start
            for a, b in zip(pts[:-1], pts[1:]):
                seg = math.hypot(b[0] - a[0], b[1] - a[1])
                if seg < 1e-6:
                    continue
                mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
                _arrow_head(msp, mid, (b[0] - a[0], b[1] - a[1]), max(3.0, min(10.0, 0.25 * seg)),
                            "MODULE_WIRING_ARROWS")


def _module_layers(mp: ModuleParams, wiring: bool, direction: bool) -> Dict[str, int]:
    layers = dict(MODULE_LAYERS)
    if wiring:
        layers["MODULE_WIRING"] = MODULE_WIRING_LAYERS["MODULE_WIRING"]
        layers["MODULE_WIRING_ARROWS"] = MODULE_WIRING_LAYERS["MODULE_WIRING_ARROWS"]
    if direction:
        layers["MODULE_DIRECTION"] = MODULE_WIRING_LAYERS["MODULE_DIRECTION"]
    return layers


def export_modules_dxf(out_path, layout: ModuleLayout, mp: ModuleParams) -> List[Path]:
    """Module layout: one closed polyline per module (any angle) + lens circles, letter outline,
    optional wiring / direction layers and CSV counts."""
    out = Path(out_path)
    stem, folder = out.stem, out.parent
    r12 = mp.dxf_version == "R12"
    sx = sy = 0.0
    if mp.move_to_origin and layout.shapes:
        sx = min(g.bounds[0] for g in layout.shapes)
        sy = min(g.bounds[1] for g in layout.shapes)

    wiring = bool(getattr(mp, "export_wiring", False)) and bool(layout.chains)
    direction = bool(getattr(mp, "export_direction", False))
    doc = _new_doc(mp.dxf_version, _module_layers(mp, wiring, direction))
    msp = doc.modelspace()

    def T(x: float, y: float):
        return (x - sx, y - sy)

    _draw_modules(msp, layout.modules, layout.chains, mp, T, r12, None, mp.export_lenses, wiring, direction)
    if mp.export_outline:
        for g in layout.shapes:
            for ring in [g.exterior, *g.interiors]:
                _ring(msp, [T(x, y) for x, y in ring.coords[:-1]], "LETTER_OUTLINE", r12)
    dxf = folder / f"{stem}.dxf"
    doc.saveas(str(dxf))
    written = [dxf]

    if mp.export_csv:
        f = folder / f"{stem}_counts.csv"
        with open(f, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["letter", "modules", "lenses"])
            for i, row in enumerate(layout.stats.get("per_shape", []), 1):
                w.writerow([i, row["modules"], row["lenses"]])
            if layout.stats.get("unassigned"):
                w.writerow(["outside letters", layout.stats["unassigned"], layout.stats["unassigned"] * mp.lenses])
            w.writerow(["TOTAL", layout.stats.get("modules", 0), layout.stats.get("lenses", 0)])
        written.append(f)
        chain_of = {id(m): ci for ci, c in enumerate(layout.chains, 1) for m in c.modules}
        f = folder / f"{stem}_modules.csv"
        with open(f, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["id", "letter", "x_mm", "y_mm", "width_mm", "height_mm", "orientation", "lenses", "flag",
                        "angle_deg", "mirrored", "chain", "seq"])
            for k, m in enumerate(layout.modules, 1):
                bw, bh = m.bbox_size()
                w.writerow([k, m.shape + 1 if m.shape >= 0 else "", f"{m.cx - sx:.3f}", f"{m.cy - sy:.3f}",
                            f"{bw:.3f}", f"{bh:.3f}", m.orient, mp.lenses, m.flag,
                            f"{m.angle:.2f}", int(m.mirror), chain_of.get(id(m), ""), m.seq or ""])
        written.append(f)
    return written


# =============================================================================== Workspace 3
NEST_LAYERS = {"CUT_OUTER": 1, "CUT_INNER": 5, "SHEET": 8}


def export_nest_dxf(out_path, result: NestResult, np_: NestParams,
                    modules: Optional[ModuleLayout] = None,
                    mp: Optional[ModuleParams] = None) -> List[Path]:
    """One DXF per sheet; outer contours on CUT_OUTER, counters on CUT_INNER (cut inner first).

    With np_.carry_modules and a Workspace-2 layout (`modules` + its `mp`), the modules, lenses and
    wiring of every nested letter are written too - rotated and moved exactly like the letter."""
    out = Path(out_path)
    stem, folder = out.stem, out.parent
    r12 = np_.dxf_version == "R12"
    carry = bool(getattr(np_, "carry_modules", False)) and modules is not None and mp is not None
    wiring = carry and bool(getattr(mp, "export_wiring", False)) and bool(modules.chains)
    direction = carry and bool(getattr(mp, "export_direction", False))
    layers = dict(NEST_LAYERS)
    if carry:
        layers.update(_module_layers(mp, wiring, direction))
    written: List[Path] = []
    multi = len(result.sheets) > 1
    for sh in result.sheets:
        doc = _new_doc(np_.dxf_version, layers)
        msp = doc.modelspace()
        if np_.export_sheet:
            _ring(msp, [(0, 0), (sh.width, 0), (sh.width, sh.height), (0, sh.height)], "SHEET", r12)
            m = result.margin
            if m > 0:
                _ring(msp, [(m, m), (sh.width - m, m), (sh.width - m, sh.height - m), (m, sh.height - m)],
                      "SHEET", r12)
        for pl in sh.placements:
            for part in iter_polygons(pl.poly):
                _ring(msp, list(part.exterior.coords)[:-1], "CUT_OUTER", r12)
                for hole in part.interiors:
                    _ring(msp, list(hole.coords)[:-1], "CUT_INNER", r12)
            if carry:
                _draw_modules(msp, modules.modules, modules.chains, mp,
                              lambda x, y, _pl=pl: transform_point(_pl, x, y), r12, pl.shape,
                              mp.export_lenses, wiring, direction)
        f = folder / (f"{stem}_S{sh.index + 1}.dxf" if multi else f"{stem}.dxf")
        doc.saveas(str(f))
        written.append(f)
    return written

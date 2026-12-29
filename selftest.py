"""Quick self-test: python tests/selftest.py   (needs only the runtime requirements, no display)

Workspace 1  spacing, wall margin, chain numbering, DXF wire ends, target counts, manual
             Add / Move / Delete replay (the basis of Undo / Reset)
Workspace 2  module packing for every preset x orientation: inside the letters, no overlaps,
             exact module / lens counts, manual edits, DXF read-back
Workspace 3  nesting: inside the margins, no overlaps, gap respected, rotation, multi-sheet,
             DXF read-back
Upgrades     module count control, chain reversal / flip, conflicts, free-angle modules, mirror / flip,
             lens pieces, daisy-chain wiring + manual order, wiring / direction DXF layers,
             contour (multi-angle) nesting with carried modules
"""
import sys, tempfile, itertools
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np
import ezdxf
import shapely
from shapely.affinity import rotate, translate
from shapely.ops import unary_union

from pixelgen.geometry_io import load_shapes
from pixelgen.layout import ManualOp, apply_manual_ops, find_conflicts, generate
from pixelgen.dxf_export import export_all, export_modules_dxf, export_nest_dxf
from pixelgen.modules import Module, ModuleOp, apply_module_ops, lens_centres, place_modules
from pixelgen.nesting import nest_letters, transform_point
from pixelgen.params import MODULE_PRESETS, ModuleParams, NestParams, Params

ss = load_shapes(str(ROOT / "samples" / "sample_letters.dxf"))
wall = unary_union([g.boundary for g in ss.polys])


def check(p, label, export=False):
    lay = generate(ss.polys, p)
    xy = np.array([(q.x, q.y) for q in lay.pixels])
    assert len(xy), label
    d2 = ((xy[:, None, :] - xy[None, :, :]) ** 2).sum(-1)
    np.fill_diagonal(d2, np.inf)
    mind = float(np.sqrt(d2.min()))
    min_c2c = p.module_dia + p.min_gap
    assert mind >= min_c2c - 0.02, f"{label}: spacing {mind:.2f} < {min_c2c}"
    clear = min(wall.distance(shapely.Point(x, y)) for x, y in xy[::3]) - p.module_dia / 2
    assert clear >= p.wall_margin - 0.05, f"{label}: wall clearance {clear:.2f}"
    for c in lay.chains:
        assert [q.idx for q in c.pixels] == list(range(1, len(c.pixels) + 1)), label
    if export:
        with tempfile.TemporaryDirectory() as td:
            files = export_all(Path(td) / "t.dxf", lay, p)
            for f in files:
                if f.suffix != ".dxf":
                    continue
                msp = ezdxf.readfile(f).modelspace()
                nodes = {(round(e.dxf.center.x, 6), round(e.dxf.center.y, 6)) for e in msp if e.dxftype() == "CIRCLE"}
                nodes |= {(round(e.dxf.insert.x, 6), round(e.dxf.insert.y, 6)) for e in msp if e.dxftype() == "TEXT"}
                for e in msp:
                    if e.dxftype() == "LINE":
                        for pt in (e.dxf.start, e.dxf.end):
                            assert (round(pt.x, 6), round(pt.y, 6)) in nodes, f"{label}: loose wire end in {f.name}"
    print(f"ok  {label:34s} border={lay.stats['outer']:5d} fill={lay.stats['inner']:5d} ports={[c.port for c in lay.chains][:6]}")


for dia in (9, 10, 11, 12):
    check(Params(module_dia=dia, outer_pitch=dia + 8, inner_pitch=dia * 3.5), f"module {dia} mm", export=(dia == 12))
for pat, order in itertools.product(("hex", "grid", "rings"), ("rows", "nearest")):
    check(Params(inner_pattern=pat, inner_order=order, inner_pitch=30), f"fill {pat}/{order}")
check(Params(wiring="linked"), "linked chain", export=True)
check(Params(wiring="linked", chain_scope="letter"), "linked, chain per letter")
check(Params(chain_scope="letter", max_per_port=300), "per letter, max 300/port", export=True)
check(Params(outer_pitch=13, inner_pitch=13), "pitch == min spacing")
check(Params(dxf_version="R12", wire_entity="polyline"), "R12 + polyline", export=True)


# ============================================================================ Workspace 1 add-ons
print("-- Workspace 1: target counts, manual edits")
for pat in ("hex", "grid", "rings"):
    lay = generate(ss.polys, Params(outer_target=900, inner_target=500, inner_pattern=pat))
    assert abs(lay.stats["outer"] - 900) <= 2 and abs(lay.stats["inner"] - 500) <= 5, (pat, lay.stats["outer"], lay.stats["inner"])
    print(f"ok  target counts ({pat:5s})              border={lay.stats['outer']} fill={lay.stats['inner']}")
lay = generate(ss.polys, Params())
assert sum(r["outer"] + r["inner"] for r in lay.stats["per_shape"]) == lay.stats["total"]
p = Params()
base = generate(ss.polys, p)
q_del = base.pixels[10]
q_mov = [q for q in base.pixels if q.zone == "inner"][5]
ops = [ManualOp("del", q_del.x, q_del.y), ManualOp("move", q_mov.x, q_mov.y, x2=q_mov.x + 7, y2=q_mov.y + 3),
       ManualOp("add", 300, 220, "inner"), ManualOp("add", 15, 15, "outer")]
res = apply_manual_ops(base, ops, p)
assert res.stats["total"] == base.stats["total"] + 1 and res.stats["manual"] == {"added": 2, "deleted": 1, "moved": 1, "skipped": 0}
assert sum(r["outer"] + r["inner"] for r in res.stats["per_shape"]) == res.stats["total"]
assert generate(ss.polys, p).stats["total"] == base.stats["total"], "base layout must stay untouched"
for c in res.chains:
    assert [q.idx for q in c.pixels] == list(range(1, len(c.pixels) + 1))
assert [(q.x, q.y) for q in apply_manual_ops(base, [], p).pixels] == [(q.x, q.y) for q in base.pixels]
# undo == replaying a shorter op list
assert apply_manual_ops(base, ops[:2], p).stats["total"] == base.stats["total"] - 1
assert apply_manual_ops(base, [ManualOp("del", -9999, -9999)], p).stats["manual"]["skipped"] == 1
print("ok  manual add / move / delete / replay")

# ============================================================================ Workspace 2
print("-- Workspace 2: module placement")
for name, v in MODULE_PRESETS.items():
    if not v:
        continue
    for orient in ("auto", "horizontal", "vertical"):
        mp = ModuleParams(preset=name, mod_length=v[0], mod_width=v[1], lenses=v[2], orientation=orient)
        ml = place_modules(ss.polys, mp)
        st = ml.stats
        assert st["modules"] > 0 and st["flagged"] == 0 and st["unassigned"] == 0, (name, orient)
        assert st["lenses"] == st["modules"] * v[2] == sum(r["lenses"] for r in st["per_shape"]), (name, orient)
        assert sum(r["modules"] for r in st["per_shape"]) == st["modules"]
        for m in ml.modules:                      # fully inside its letter, wall margin respected
            region = ml.shapes[m.shape].buffer(-mp.wall_margin + 0.02)
            assert region.contains(m.rect), (name, orient, "outside")
        rects = [m.rect for m in ml.modules]
        for i in range(len(rects)):
            for j in range(i + 1, len(rects)):
                if rects[i].bounds[2] < rects[j].bounds[0] - 1e-9:
                    continue
                assert rects[i].intersection(rects[j]).area < 1e-3, (name, orient, "overlap")
        print(f"ok  {name:34s} {orient:10s} modules={st['modules']:5d} lenses={st['lenses']:5d}")
mp = ModuleParams()
mb = place_modules(ss.polys, mp)
m0 = mb.stats["modules"]
mm = mb.modules
mops = [ModuleOp("add", 150, 250, "H"), ModuleOp("rot", mm[3].cx, mm[3].cy),
        ModuleOp("move", mm[4].cx, mm[4].cy, x2=mm[4].cx + 3, y2=mm[4].cy), ModuleOp("del", mm[0].cx, mm[0].cy)]
mr = apply_module_ops(mb, mops, mp)
assert mr.stats["modules"] == m0 and mr.stats["manual"]["rotated"] == 1 and mr.stats["manual"]["moved"] == 1
assert mr.stats["flagged"] >= 1, "a module dropped into the counter must be flagged"
assert place_modules(ss.polys, mp).stats["modules"] == m0 and apply_module_ops(mb, [], mp).stats["modules"] == m0
assert apply_module_ops(mb, mops[:1], mp).stats["modules"] == m0 + 1
print("ok  module add / rotate / move / delete / replay")
with tempfile.TemporaryDirectory() as td:
    for ver in ("R2000", "R12"):
        mpx = ModuleParams(dxf_version=ver)
        mlx = place_modules(ss.polys, mpx)
        files = export_modules_dxf(Path(td) / f"m_{ver}.dxf", mlx, mpx)
        msp = ezdxf.readfile(files[0]).modelspace()
        layers = {}
        for e in msp:
            layers[e.dxf.layer] = layers.get(e.dxf.layer, 0) + 1
        assert layers["MODULES"] == mlx.stats["modules"] and layers["LENSES"] == mlx.stats["lenses"], ver
        assert (Path(td) / f"m_{ver}_counts.csv").read_text().strip().splitlines()[-1].startswith("TOTAL")
print("ok  module DXF + CSV export (R2000, R12)")

# ============================================================================ Workspace 3
print("-- Workspace 3: nesting")
allsel = list(range(len(ss.polys)))


def nest_check(np_, sel, label):
    r = nest_letters(ss.polys, sel, np_)
    placed = [pl for sh in r.sheets for pl in sh.placements]
    assert sorted(pl.shape for pl in placed) + sorted(r.too_big) == sorted(sel), label
    for sh in r.sheets:
        for pl in sh.placements:
            x0, y0, x1, y1 = pl.poly.bounds
            assert x0 >= r.margin - 1e-6 and y0 >= r.margin - 1e-6, label
            assert x1 <= r.sheet_w - r.margin + 1e-6 and y1 <= r.sheet_h - r.margin + 1e-6, label
            assert abs(pl.poly.area - ss.polys[pl.shape].area) < 1e-3 * ss.polys[pl.shape].area, label
            assert np_.allow_rotate or not pl.rotated, label
        for i, a in enumerate(sh.placements):
            for b in sh.placements[i + 1:]:
                assert a.poly.intersection(b.poly).area < 1e-6, (label, "overlap")
                ax0, ay0, ax1, ay1 = a.poly.bounds
                bx0, by0, bx1, by1 = b.poly.bounds
                assert max(bx0 - ax1, ax0 - bx1, by0 - ay1, ay0 - by1) >= np_.letter_gap - 1e-6, (label, "gap")
    print(f"ok  nesting {label:30s} sheets={len(r.sheets)} placed={len(placed)} too_big={len(r.too_big)}")
    return r


nest_check(NestParams(), allsel, "4x8 ft, rotation")
nest_check(NestParams(allow_rotate=False), allsel, "4x8 ft, no rotation")
nest_check(NestParams(sheet_preset="Custom", sheet_unit="in", sheet_w=24, sheet_h=36, letter_gap=12), allsel, "24x36 in")
r_multi = nest_check(NestParams(sheet_preset="Custom", sheet_unit="mm", sheet_w=1000, sheet_h=700), allsel, "1000x700 mm (multi)")
assert len(r_multi.sheets) > 1
r_big = nest_check(NestParams(sheet_preset="Custom", sheet_unit="mm", sheet_w=300, sheet_h=300), allsel, "300x300 mm (too big)")
assert len(r_big.too_big) == len(allsel)
nest_check(NestParams(), [], "empty selection")
nest_check(NestParams(), [0, 3, 7], "subset")
assert abs(NestParams(sheet_unit="ft", sheet_w=4, sheet_h=8).sheet_mm()[0] - 1219.2) < 1e-9
with tempfile.TemporaryDirectory() as td:
    for ver in ("R2000", "R12"):
        npx = NestParams(dxf_version=ver, sheet_preset="Custom", sheet_unit="mm", sheet_w=1500, sheet_h=1000)
        rx = nest_letters(ss.polys, allsel, npx)
        files = export_nest_dxf(Path(td) / f"n_{ver}.dxf", rx, npx)
        assert len(files) == len(rx.sheets)
        tot = {}
        for f in files:
            for e in ezdxf.readfile(f).modelspace():
                tot[e.dxf.layer] = tot.get(e.dxf.layer, 0) + 1
        holes = sum(len(pl.poly.interiors) for sh in rx.sheets for pl in sh.placements)
        assert tot["CUT_OUTER"] == len(allsel) and tot["CUT_INNER"] == holes, ver
print("ok  nested DXF export (R2000, R12)")
# ============================================================================ Upgrade 1: module count control
print("-- Workspace 1: module count control, chain flip, conflicts")
base_n = generate(ss.polys, Params()).stats["total"]
for want in (base_n - 300, base_n - 1, base_n + 1, base_n + 400):
    lay = generate(ss.polys, Params(module_count=want))
    assert lay.stats["total"] == want, (want, lay.stats["total"])
    xy = np.array([(q.x, q.y) for q in lay.pixels])
    d2 = ((xy[:, None, :] - xy[None, :, :]) ** 2).sum(-1)
    np.fill_diagonal(d2, np.inf)
    assert d2.min() ** 0.5 >= 13 - 0.02, ("spacing after count change", want)
    for c in lay.chains:
        assert [q.idx for q in c.pixels] == list(range(1, len(c.pixels) + 1))
    assert sum(r["outer"] + r["inner"] for r in lay.stats["per_shape"]) == want
trim = generate(ss.polys, Params(module_count=base_n - 250))
assert trim.stats["inner"] == generate(ss.polys, Params()).stats["inner"] - 250, "trimming removes fill first"
over = generate(ss.polys, Params(module_count=50000))
assert over.stats["count"]["capacity"] is not None and over.stats["total"] == over.stats["count"]["capacity"] < 50000
assert any("capacity" in l.lower() for l in over.log)
assert generate(ss.polys, Params(module_count=0)).stats["total"] == base_n
assert generate(ss.polys, Params(module_count=base_n + 30, wiring="linked", chain_scope="letter")).stats["total"] == base_n + 30
print(f"ok  module count: trim / grow / capacity ({over.stats['count']['capacity']} max) / spacing kept")
a = generate(ss.polys, Params())
b = generate(ss.polys, Params(reverse_chains=True))
assert [(q.x, q.y) for q in a.chains[0].pixels] == [(q.x, q.y) for q in reversed(b.chains[0].pixels)]
q = a.chains[1].pixels[10]
flipped = apply_manual_ops(a, [ManualOp("rev", q.x, q.y)], Params())
assert [(x.x, x.y) for x in flipped.chains[1].pixels] == [(x.x, x.y) for x in reversed(a.chains[1].pixels)]
assert flipped.stats["manual"]["flipped"] == 1 and flipped.stats["total"] == a.stats["total"]
assert not find_conflicts(a, 13, 12)[0]
q0, q1 = a.pixels[5], a.pixels[6]
moved = apply_manual_ops(a, [ManualOp("move", q0.x, q0.y, x2=q1.x + 3, y2=q1.y)], Params())
close, overlap = find_conflicts(moved, 13, 12)
assert len(close) >= 2 and len(overlap) >= 2
print("ok  reverse chains, flip-chain op, conflict detection")

# ============================================================================ Upgrade 3: free-angle modules + wiring
print("-- Workspace 2: free angles, mirror / flip, lens pieces, wiring")


def validate_modules(ml, mp, label):
    st = ml.stats
    assert st["flagged"] == 0 and st["unassigned"] == 0, (label, st["flagged"])
    assert st["lenses"] == st["modules"] * mp.lenses == sum(r["lenses"] for r in st["per_shape"]), label
    for m in ml.modules:
        assert ml.shapes[m.shape].buffer(-mp.wall_margin + 0.02).contains(m.rect), (label, "outside")
    rects = [m.rect for m in ml.modules]
    for i in range(len(rects)):
        for j in range(i + 1, len(rects)):
            if rects[i].bounds[2] < rects[j].bounds[0] - 1e-9 or rects[j].bounds[2] < rects[i].bounds[0] - 1e-9:
                continue
            assert rects[i].intersection(rects[j]).area < 1e-3, (label, "overlap")


auto_n = place_modules(ss.polys, ModuleParams()).stats["modules"]
for kw in ({"orientation": "angle", "angle": 30.0}, {"orientation": "angle", "angle": 137.0},
           {"orientation": "best", "angle_step": 45.0}, {"orientation": "best", "angle_step": 15.0}):
    for name, v in (("13x60", (60.0, 13.0, 3)), ("50x50", (50.0, 50.0, 4))):
        mpx = ModuleParams(mod_length=v[0], mod_width=v[1], lenses=v[2], **kw)
        mlx = place_modules(ss.polys, mpx)
        validate_modules(mlx, mpx, (kw, name))
        if kw["orientation"] == "angle":
            assert all(abs(m.angle - kw["angle"] % 360.0) < 1e-6 for m in mlx.modules)
        if kw["orientation"] == "best" and name == "13x60":
            assert mlx.stats["modules"] >= auto_n, ("best must never lose to auto", kw)
        print(f"ok  free-angle packing {name:6s} {str(kw):48s} modules={mlx.stats['modules']}")

mp = ModuleParams()
mb = place_modules(ss.polys, mp)
mm = mb.modules


def mop(*ops):
    return apply_module_ops(mb, list(ops), mp)


r = mop(ModuleOp("setangle", mm[5].cx, mm[5].cy, angle=37.0))
assert abs(r.modules[5].angle - 37.0) < 1e-9 and r.modules[5].orient == "A"
r = mop(ModuleOp("flip", mm[5].cx, mm[5].cy))
assert abs(r.modules[5].angle - ((mm[5].angle + 180) % 360)) < 1e-9
r = mop(ModuleOp("turn", mm[5].cx, mm[5].cy, angle=15.0), ModuleOp("turn", mm[5].cx, mm[5].cy, angle=15.0))
assert abs(r.modules[5].angle - ((mm[5].angle + 30) % 360)) < 1e-9
r = mop(ModuleOp("mirror", mm[5].cx, mm[5].cy))
assert r.modules[5].mirror and r.stats["manual"]["mirrored"] == 1
r = mop(ModuleOp("add", 150, 250, "A", angle=45.0, mirror=True))
assert r.modules[-1].angle == 45.0 and r.modules[-1].mirror
r = mop(ModuleOp("rot", mm[4].cx, mm[4].cy))
assert abs(r.modules[4].angle - ((mm[4].angle + 90) % 360)) < 1e-9
assert mop(ModuleOp("add", 10, 10, "V")).modules[-1].orient == "V"
# geometry of a rotated + mirrored module (frame round-trip, lens positions follow)
mod = Module(100, 100, 60, 13, 90.0)
c, d = lens_centres(mod, 3)
assert abs(c[0][0] - 100) < 1e-9 and abs(c[0][1] - 80) < 1e-9 and abs(c[2][1] - 120) < 1e-9
mod.lens_off[0] = (0, 3)
mod.mirror = True
lx, ly = mod.to_local(*lens_centres(mod, 3)[0][0])
assert abs(lx + 20) < 1e-9 and abs(ly - 3) < 1e-9
assert abs(Module(0, 0, 60, 13, 45.0).rect.area - 60 * 13) < 1e-6
# lens pieces
mod0 = mm[7]
r = mop(ModuleOp("lens", mod0.cx, mod0.cy, idx=1, x2=0.0, y2=2.0))
assert r.modules[7].lens_off == {1: (0.0, 2.0)} and not r.modules[7].lens_flags and r.stats["manual"]["pieces"] == 1
r = mop(ModuleOp("lens", mod0.cx, mod0.cy, idx=1, x2=-20.0, y2=0.0))
assert {0, 1} <= r.modules[7].lens_flags and r.stats["lens_flagged"] >= 2            # onto its neighbour
r = mop(ModuleOp("lens", mod0.cx, mod0.cy, idx=2, x2=40.0, y2=0.0))
assert 2 in r.modules[7].lens_flags                                                  # outside the module
r = mop(ModuleOp("lens", mod0.cx, mod0.cy, idx=2, x2=40.0, y2=0.0), ModuleOp("lensreset", mod0.cx, mod0.cy))
assert not r.modules[7].lens_off and r.stats["lens_flagged"] == 0
print("ok  module angle / flip / mirror / add-at-angle / lens piece ops")


def chains_ok(ml, label):
    seen = set()
    for ch in ml.chains:
        for k, m in enumerate(ch.modules, 1):
            assert m.seq == k and id(m) not in seen, label
            seen.add(id(m))
    assert len(seen) == len(ml.modules), (label, len(seen), len(ml.modules))


lens_ = {}
for wiring in ("serpentine", "shortest"):
    for scope in ("letter", "sign"):
        mlw = place_modules(ss.polys, ModuleParams(wiring=wiring, wire_scope=scope, orientation="best", angle_step=45.0))
        chains_ok(mlw, (wiring, scope))
        assert (mlw.stats["wiring"]["chains"] == 1) == (scope == "sign")
        lens_[(wiring, scope)] = mlw.stats["wiring"]["length_mm"]
assert lens_[("shortest", "letter")] <= lens_[("serpentine", "letter")], "shortest path must not be longer than serpentine"
assert place_modules(ss.polys, ModuleParams(wiring="none")).chains == []
w_a, w_b = place_modules(ss.polys, ModuleParams()), place_modules(ss.polys, ModuleParams(wire_reverse=True))
assert [(m.cx, m.cy) for m in w_a.chains[0].modules] == [(m.cx, m.cy) for m in reversed(w_b.chains[0].modules)]
c0 = mb.chains[0].modules
letter0 = mb.chains[0].letter
r = mop(ModuleOp("wire", c0[10].cx, c0[10].cy), ModuleOp("wire", c0[3].cx, c0[3].cy))
ch = [c for c in r.chains if c.letter == letter0][0]
assert (ch.modules[0].cx, ch.modules[0].cy) == (c0[10].cx, c0[10].cy) and (ch.modules[1].cx, ch.modules[1].cy) == (c0[3].cx, c0[3].cy)
chains_ok(r, "manual order")
r = mop(ModuleOp("wirerev", c0[0].cx, c0[0].cy))
ch = [c for c in r.chains if c.letter == letter0][0]
assert ch.reversed and [(m.cx, m.cy) for m in ch.modules] == [(m.cx, m.cy) for m in reversed(c0)]
r = mop(ModuleOp("wire", c0[10].cx, c0[10].cy), ModuleOp("wirerev", c0[0].cx, c0[0].cy), ModuleOp("wireclear"))
assert [(m.cx, m.cy) for m in r.chains[0].modules] == [(m.cx, m.cy) for m in c0]
chains_ok(mop(ModuleOp("wire", c0[10].cx, c0[10].cy), ModuleOp("del", c0[10].cx, c0[10].cy)), "wire+delete")
print(f"ok  daisy-chain wiring: serpentine {lens_[('serpentine', 'letter')] / 1000:.1f} m vs shortest {lens_[('shortest', 'letter')] / 1000:.1f} m, manual order / reverse / clear")

with tempfile.TemporaryDirectory() as td:
    for ver in ("R2000", "R12"):
        mpx = ModuleParams(dxf_version=ver, orientation="best", angle_step=30.0)
        mlx = apply_module_ops(place_modules(ss.polys, mpx), [], mpx)
        mlx = apply_module_ops(mlx, [ModuleOp("mirror", mlx.modules[2].cx, mlx.modules[2].cy)], mpx)
        files = export_modules_dxf(Path(td) / f"w_{ver}.dxf", mlx, mpx)
        cnt = {}
        for e in ezdxf.readfile(files[0]).modelspace():
            cnt[e.dxf.layer] = cnt.get(e.dxf.layer, 0) + 1
        n_chain = sum(1 for c in mlx.chains if len(c.modules) > 1)
        hops = sum(len(c.modules) - 1 for c in mlx.chains)
        assert cnt["MODULES"] == mlx.stats["modules"] and cnt["LENSES"] == mlx.stats["lenses"]
        assert cnt["MODULE_WIRING"] == n_chain and cnt["MODULE_WIRING_ARROWS"] == n_chain + 2 * hops
        assert cnt["MODULE_DIRECTION"] == 4 * mlx.stats["modules"]
        header = (Path(td) / f"w_{ver}_modules.csv").read_text().splitlines()[0]
        assert header.endswith("angle_deg,mirrored,chain,seq") and header.startswith("id,letter,x_mm,y_mm,width_mm")
    off = ModuleParams(export_wiring=False, export_direction=False)
    f = export_modules_dxf(Path(td) / "plain.dxf", place_modules(ss.polys, off), off)[0]
    assert not any(e.dxf.layer.startswith("MODULE_") for e in ezdxf.readfile(f).modelspace()), "layers must be optional"
    led = export_all(Path(td) / "led.dxf", generate(ss.polys, Params()), Params())[0]
    led_layers = {e.dxf.layer for e in ezdxf.readfile(led).modelspace()}
    assert led_layers <= {"LED_OUTER", "LED_INNER", "WIRE_OUTER", "WIRE_INNER", "WIRE_LINKED", "PORT_LABELS"}, led_layers
print("ok  module DXF: rotated outlines, MODULE_WIRING / _ARROWS / MODULE_DIRECTION layers, optional; LedEdit layers untouched")

# ============================================================================ Upgrade 4: contour nesting
print("-- Workspace 3: contour (multi-angle) nesting")
assert NestParams().nest_mode == "box", "default stays the fast box mode"


def contour_check(np_, label, sel=allsel):
    r = nest_letters(ss.polys, sel, np_)
    placed = [pl for sh in r.sheets for pl in sh.placements]
    assert sorted(pl.shape for pl in placed) + sorted(r.too_big) == sorted(sel), label
    for sh in r.sheets:
        for pl in sh.placements:
            x0, y0, x1, y1 = pl.poly.bounds
            assert x0 >= r.margin - 1e-6 and y0 >= r.margin - 1e-6, label
            assert x1 <= r.sheet_w - r.margin + 1e-6 and y1 <= r.sheet_h - r.margin + 1e-6, label
            g = rotate(ss.polys[pl.shape], pl.angle, origin=(0, 0)) if pl.angle else ss.polys[pl.shape]
            assert translate(g, pl.tx, pl.ty).symmetric_difference(pl.poly).area < 1e-3 * pl.poly.area, (label, "transform")
            tp = transform_point(pl, *ss.polys[pl.shape].representative_point().coords[0])
            assert pl.poly.buffer(0.01).contains(shapely.Point(tp)), (label, "transform_point")
            if np_.angle_step > 0:
                assert (pl.angle / np_.angle_step) % 1 < 1e-6 or not np_.allow_rotate, (label, "angle step", pl.angle)
        for i, a in enumerate(sh.placements):
            for b in sh.placements[i + 1:]:
                assert a.poly.intersection(b.poly).area < 1e-6, (label, "overlap")
                assert a.poly.distance(b.poly) >= np_.letter_gap - 1e-4, (label, "gap", a.poly.distance(b.poly))
    print(f"ok  contour {label:34s} sheets={len(r.sheets)} placed={len(placed)} angles={sorted({round(pl.angle) for pl in placed})[:6]}")
    return r


cbase = dict(sheet_preset="Custom", sheet_unit="mm", sheet_w=2200.0, sheet_h=1300.0, nest_mode="contour")
for step in (90.0, 45.0, 30.0, 15.0):
    contour_check(NestParams(angle_step=step, **cbase), f"step {step:g} deg")
r_free = contour_check(NestParams(angle_step=0.0, **cbase), "free angle")
r_norot = contour_check(NestParams(angle_step=0.0, allow_rotate=False, **cbase), "rotation off (free setting)")
assert all(pl.angle == 0 for sh in r_norot.sheets for pl in sh.placements)
contour_check(NestParams(angle_step=30.0, letter_gap=12.0, edge_margin=20.0, **cbase), "gap 12 / margin 20")
r_multi = contour_check(NestParams(angle_step=30.0, **{**cbase, "sheet_w": 1000.0, "sheet_h": 700.0}), "1000x700 multi-sheet")
assert len(r_multi.sheets) > 1
r_big = contour_check(NestParams(angle_step=30.0, **{**cbase, "sheet_w": 300.0, "sheet_h": 300.0}), "too big")
assert len(r_big.too_big) == len(allsel)
contour_check(NestParams(angle_step=30.0, **cbase), "subset", sel=[0, 3, 7])
contour_check(NestParams(angle_step=30.0, **cbase), "empty", sel=[])
box_len = nest_letters(ss.polys, allsel, NestParams(sheet_preset="Custom", sheet_unit="mm", sheet_w=1219.2, sheet_h=2438.4))
con_len = nest_letters(ss.polys, allsel, NestParams(angle_step=15.0, nest_mode="contour", sheet_preset="Custom",
                                                    sheet_unit="mm", sheet_w=1219.2, sheet_h=2438.4))
top = lambda r: max(pl.poly.bounds[3] for pl in r.sheets[0].placements)
assert len(con_len.sheets) == 1 and top(con_len) < top(box_len), "contour nesting must use less sheet length than box mode"
print(f"ok  contour uses {top(con_len):.0f} mm of sheet length vs {top(box_len):.0f} mm in box mode")

# modules carried onto the nested letters keep their position inside the letter
with tempfile.TemporaryDirectory() as td:
    npx = NestParams(angle_step=30.0, carry_modules=True, **cbase)
    mpx = ModuleParams()
    mlx = place_modules(ss.polys, mpx)
    rx = nest_letters(ss.polys, allsel, npx)
    f = export_nest_dxf(Path(td) / "c.dxf", rx, npx, mlx, mpx)[0]
    msp = ezdxf.readfile(f).modelspace()
    layers = {}
    for e in msp:
        layers[e.dxf.layer] = layers.get(e.dxf.layer, 0) + 1
    assert layers["MODULES"] == mlx.stats["modules"] and layers["CUT_OUTER"] == len(allsel) and "MODULE_WIRING" in layers
    letters = [shapely.Polygon(list(e.get_points("xy"))) for e in msp if e.dxf.layer == "CUT_OUTER"]
    holes = [shapely.Polygon(list(e.get_points("xy"))) for e in msp if e.dxf.layer == "CUT_INNER"]
    for e in msp:
        if e.dxf.layer == "MODULES":
            md = shapely.Polygon(list(e.get_points("xy")))
            assert any(L.buffer(0.05).contains(md) for L in letters), "carried module left its letter"
            assert not any(h.intersection(md).area > 1e-3 for h in holes), "carried module inside a counter"
    plain = export_nest_dxf(Path(td) / "p.dxf", rx, NestParams(angle_step=30.0, **cbase), mlx, mpx)[0]
    assert not any(e.dxf.layer.startswith(("MODULE", "LENSES")) for e in ezdxf.readfile(plain).modelspace())
print("ok  nested DXF carries modules + wiring with each letter (optional)")
print("ALL OK")

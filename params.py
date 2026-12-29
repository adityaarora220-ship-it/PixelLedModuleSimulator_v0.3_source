"""Parameter models + UI field specs.

One source of truth for the GUI (auto-built from the *FIELDS lists), the CLI
(--set key=value) and preset files (JSON).  All lengths are millimetres unless a
field says otherwise.

Three parameter sets, one per workspace:
    Params        Workspace 1  Pixel LED layout   (border + fill -> LedEdit DXF)
    ModuleParams  Workspace 2  Module placement   (rectangular lens modules)
    NestParams    Workspace 3  Laser sheet nesting
"""
from __future__ import annotations

import json
from dataclasses import dataclass, asdict, fields
from pathlib import Path
from typing import Dict, Optional, Tuple


# --------------------------------------------------------------------------- shared (de)serialisation
class _Serializable:
    """to_dict / from_dict / save / load for the flat parameter dataclasses."""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict):
        base = cls()
        for f in fields(cls):
            if f.name in d:
                default = getattr(base, f.name)
                v = d[f.name]
                try:
                    if isinstance(default, bool):
                        v = bool(v)
                    elif isinstance(default, int):
                        v = int(float(v))
                    elif isinstance(default, float):
                        v = float(v)
                    else:
                        v = str(v)
                except (TypeError, ValueError):
                    continue
                setattr(base, f.name, v)
        return base

    def save(self, path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path):
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        # accept both a flat preset and the combined settings file written by save_settings()
        if isinstance(data.get("layout"), dict) or isinstance(data.get("modules"), dict):
            section = {"Params": "layout", "ModuleParams": "modules", "NestParams": "nest"}[cls.__name__]
            data = data.get(section, {})
        return cls.from_dict(data)


# --------------------------------------------------------------------------- Workspace 1
@dataclass
class Params(_Serializable):
    # ---- Input ----------------------------------------------------------
    input_units: str = "auto"      # auto | mm | cm | inch | m
    flatten_tol: float = 0.05      # curve -> polyline tolerance (mm)
    join_tol: float = 0.2          # gap that is still closed when joining open paths (mm)

    # ---- Module ---------------------------------------------------------
    module_dia: float = 12.0       # pixel module / hole diameter
    wall_margin: float = 4.0       # clear distance wall -> module edge
    min_gap: float = 1.0           # minimum clear gap between any two modules
    module_count: int = 0          # >0: force the TOTAL number of modules (0 = auto-fill)

    # ---- Outer border ---------------------------------------------------
    outer_enabled: bool = True
    outer_pitch: float = 20.0      # target centre-to-centre along the border
    outer_target: int = 0          # >0: solve the pitch so the border has about this many pixels
    outer_corners: bool = True     # force a pixel on every sharp corner
    corner_angle: float = 40.0     # turning angle that counts as a "sharp corner"

    # ---- Inner fill -----------------------------------------------------
    inner_enabled: bool = True
    inner_pattern: str = "rings"   # hex | grid | rings
    inner_pitch: float = 40.0
    inner_target: int = 0          # >0: solve the pitch so the fill has about this many pixels
    inner_angle: float = 0.0       # lattice rotation (deg)
    zone_gap: float = 6.0          # clear gap border modules <-> fill modules
    inner_order: str = "rows"      # rows (serpentine) | nearest

    # ---- Wiring / ports -------------------------------------------------
    wiring: str = "separate"       # separate | linked
    linked_order: str = "outer_first"
    chain_scope: str = "sign"      # sign (all letters on one chain) | letter (chain per letter)
    max_per_port: int = 0          # 0 = unlimited
    outer_first_port: int = 1
    inner_first_port: int = 0      # 0 = continue after the border ports
    port_prefix: str = "P"
    outer_map_dx: float = 0.0      # shift BORDER zone in the exported map (optional trick)
    outer_map_dy: float = 0.0
    reverse_chains: bool = False   # flip the wiring direction of every port

    # ---- Export ---------------------------------------------------------
    dxf_version: str = "R2000"
    lamp_dia: float = 0.0          # circle diameter written to DXF (0 = module_dia)
    wiring_lines: bool = True      # draw port-label -> lamp -> lamp ... connection lines
    wire_entity: str = "line"      # line | polyline
    label_height: float = 15.0
    label_offset: float = 30.0
    export_combined: bool = True
    export_zones: bool = True
    export_ports: bool = False
    include_outline: bool = False
    move_to_origin: bool = True
    write_csv: bool = True


# angle step choices shared by the Module workspace (best-angle search) and the Nesting workspace
# value 0 = "free": coarse 15 degree search followed by a 1 degree refinement
ANGLE_STEP_CHOICES = ((90.0, "90\u00b0"), (45.0, "45\u00b0"), (30.0, "30\u00b0"), (15.0, "15\u00b0"),
                      (10.0, "10\u00b0"), (5.0, "5\u00b0"), (0.0, "Free (15\u00b0 + 1\u00b0 refine)"))
ROTATE_STEP_CHOICES = ((15.0, "15\u00b0"), (45.0, "45\u00b0"), (90.0, "90\u00b0"), (180.0, "180\u00b0 (flip)"))

# --------------------------------------------------------------------------- Workspace 2
# name -> (long side mm, short side mm, lenses)
MODULE_PRESETS: Dict[str, Optional[Tuple[float, float, int]]] = {
    "13x60 mm (3 Lenses)": (60.0, 13.0, 3),
    "50x50 mm (4 Lenses)": (50.0, 50.0, 4),
    "10x30 mm (3 Lenses Mini Module)": (30.0, 10.0, 3),
    "Custom": None,
}


@dataclass
class ModuleParams(_Serializable):
    preset: str = "13x60 mm (3 Lenses)"
    mod_length: float = 60.0       # long side
    mod_width: float = 13.0        # short side
    lenses: int = 3
    orientation: str = "auto"      # auto | horizontal | vertical | angle | best
    angle: float = 0.0             # free rotation (orientation = angle; also used by "Add")
    angle_step: float = 15.0       # orientation = best: angle step of the search (0 = free)
    rotate_step: float = 90.0      # degrees added per click in Rotate mode
    wall_margin: float = 15.0      # letter wall -> module edge
    module_gap: float = 5.0        # gap between modules along the module's long axis
    row_gap: float = 8.0           # gap between rows (across the long axis)
    wiring: str = "shortest"       # none | serpentine | shortest   (daisy chain between modules)
    wire_scope: str = "letter"     # letter (one chain per letter) | sign (one chain for everything)
    wire_reverse: bool = False     # flip the signal direction of every chain
    filled: bool = True            # filled vs outline / hollow display
    show_lenses: bool = True
    show_margin: bool = True       # dashed wall-margin line
    show_wiring: bool = True
    show_direction: bool = True    # arrow = signal direction, tick = mirrored side
    show_numbers: bool = False     # wiring sequence numbers
    export_lenses: bool = True
    export_outline: bool = True
    export_wiring: bool = True     # MODULE_WIRING / MODULE_WIRING_ARROWS layers
    export_direction: bool = True  # MODULE_DIRECTION layer
    export_csv: bool = True
    move_to_origin: bool = True
    dxf_version: str = "R2000"


# --------------------------------------------------------------------------- Workspace 3
UNIT_TO_MM = {"mm": 1.0, "in": 25.4, "ft": 304.8}

# name -> (unit, width, height)
SHEET_PRESETS: Dict[str, Optional[Tuple[str, float, float]]] = {
    "4 x 8 ft": ("ft", 4.0, 8.0),
    "4 x 4 ft": ("ft", 4.0, 4.0),
    "2 x 4 ft": ("ft", 2.0, 4.0),
    "24 x 48 in": ("in", 24.0, 48.0),
    "1220 x 2440 mm": ("mm", 1220.0, 2440.0),
    "600 x 400 mm": ("mm", 600.0, 400.0),
    "Custom": None,
}


@dataclass
class NestParams(_Serializable):
    sheet_preset: str = "4 x 8 ft"
    sheet_unit: str = "ft"         # mm | in | ft   (unit of sheet_w / sheet_h)
    sheet_w: float = 4.0
    sheet_h: float = 8.0
    edge_margin: float = 10.0      # mm
    letter_gap: float = 5.0        # mm
    allow_rotate: bool = True      # allow rotation (90 degrees in box mode, angle_step in contour mode)
    nest_mode: str = "box"         # box (bounding boxes, 0/90 deg) | contour (tight, multi-angle)
    angle_step: float = 15.0       # contour mode: 90 | 45 | 30 | 15 | 10 | 5 | 0 = free
    carry_modules: bool = False    # also draw / export the Workspace-2 modules + wiring on the sheets
    show_labels: bool = True
    export_sheet: bool = True      # sheet + margin rectangles on their own layer
    dxf_version: str = "R2000"

    def sheet_mm(self) -> Tuple[float, float]:
        f = UNIT_TO_MM.get(self.sheet_unit, 1.0)
        return self.sheet_w * f, self.sheet_h * f


# --------------------------------------------------------------------------- UI field spec
@dataclass
class Field:
    tab: str                       # tab name (Workspace 1) or section heading (Workspaces 2/3)
    name: str
    label: str
    kind: str                      # float | int | bool | choice
    tip: str = ""
    choices: Tuple = ()            # choice: ((value, label), ...) ; float: suggested values
    lo: Optional[float] = None
    hi: Optional[float] = None


FIELDS = [
    # ---------------- Module ----------------
    Field("Module", "module_dia", "Module diameter (mm)", "float",
          "Pixel module / hole diameter. 9-12 mm typical.", (9, 10, 11, 12), 3, 40),
    Field("Module", "wall_margin", "Wall margin (mm)", "float",
          "Clear distance from the letter wall to the EDGE of the border modules.", (), 0, 50),
    Field("Module", "min_gap", "Min gap between modules (mm)", "float",
          "Anything closer than module + this gap (centre to centre) is removed.", (), 0, 50),
    Field("Module", "module_count", "Total modules (0 = auto-fill)", "int",
          "Forces the total number of modules. Fewer: the last / lowest-priority ones (fill first) are "
          "removed. More: extra modules are added where space allows; if the letters are full the "
          "capacity is reported.", (), 0, 100000),
    Field("Module", "input_units", "Input units", "choice",
          "Units of the imported DXF. 'auto' reads $INSUNITS (falls back to mm).",
          (("auto", "Auto (from DXF)"), ("mm", "mm"), ("cm", "cm"), ("inch", "inch"), ("foot", "ft"), ("m", "m"))),
    Field("Module", "flatten_tol", "Curve tolerance (mm)", "float",
          "Max deviation when converting curves to line segments.", (), 0.005, 2),
    Field("Module", "join_tol", "Join gap tolerance (mm)", "float",
          "Open paths whose ends are closer than this are joined into closed shapes.", (), 0, 5),
    # ---------------- Border ----------------
    Field("Outer border", "outer_enabled", "Enable outer border", "bool"),
    Field("Outer border", "outer_pitch", "Border pitch (mm)", "float",
          "Target centre-to-centre spacing along the border.", (), 1, 500),
    Field("Outer border", "outer_target", "Border target count (0 = use pitch)", "int",
          "Solves the pitch automatically so the whole border has about this many pixels.", (), 0, 100000),
    Field("Outer border", "outer_corners", "Pixel on sharp corners", "bool",
          "Forces a module on every sharp corner so the outline looks closed."),
    Field("Outer border", "corner_angle", "Corner angle (deg)", "float",
          "Turning angle at a vertex above which it counts as a sharp corner.", (), 10, 120),
    # ---------------- Inner ----------------
    Field("Inner fill", "inner_enabled", "Enable inner fill", "bool"),
    Field("Inner fill", "inner_pattern", "Fill pattern", "choice",
          "Hex = staggered (most even), Grid = square, Rings = concentric offsets.",
          (("hex", "Hex (staggered)"), ("grid", "Grid (square)"), ("rings", "Contour offset (inward loops)"))),
    Field("Inner fill", "inner_pitch", "Fill pitch (mm)", "float",
          "Centre-to-centre spacing of the fill pixels.", (), 1, 500),
    Field("Inner fill", "inner_target", "Fill target count (0 = use pitch)", "int",
          "Solves the pitch automatically so the whole fill has about this many pixels.", (), 0, 100000),
    Field("Inner fill", "inner_angle", "Lattice angle (deg)", "angle",
          "Rotates the hex/grid lattice by any angle (0-360). Quick buttons: 0 / 15 / 45 / 90 / 180.", (), 0, 360),
    Field("Inner fill", "zone_gap", "Border <-> fill gap (mm)", "float",
          "Clear gap between border modules and fill modules.", (), 0, 200),
    Field("Inner fill", "inner_order", "Fill wiring order", "choice",
          "Serpentine rows or nearest-neighbour chain.",
          (("rows", "Auto (ring-by-ring / rows)"), ("nearest", "Nearest neighbour"))),
    # ---------------- Wiring ----------------
    Field("Wiring / ports", "wiring", "Border vs fill wiring", "choice",
          "Separate = own port(s) for border and fill. Linked = one continuous chain.",
          (("separate", "Separate ports"), ("linked", "Linked (one chain)"))),
    Field("Wiring / ports", "linked_order", "Linked order", "choice", "",
          (("outer_first", "Border then fill"), ("inner_first", "Fill then border"))),
    Field("Wiring / ports", "chain_scope", "Chain scope", "choice",
          "One chain across all letters, or one port (chain) per letter.",
          (("sign", "All letters on one chain"), ("letter", "One chain per letter"))),
    Field("Wiring / ports", "max_per_port", "Max pixels per port (0 = off)", "int",
          "Chains longer than this are split onto the next port.", (), 0, 100000),
    Field("Wiring / ports", "outer_first_port", "First border port #", "int", "", (), 1, 999),
    Field("Wiring / ports", "inner_first_port", "First fill port # (0 = auto)", "int",
          "0 = continue after the last border port.", (), 0, 999),
    Field("Wiring / ports", "port_prefix", "Port label prefix", "choice",
          "Text written to the DXF, e.g. P1. (If your LedEdit version rejects it try lowercase p.)",
          (("P", "P  ->  P1, P2 ..."), ("p", "p  ->  p1, p2 ..."))),
    Field("Wiring / ports", "reverse_chains", "Reverse wiring direction (all ports)", "bool",
          "Flips the signal direction of every port chain (first pixel becomes last)."),
    Field("Wiring / ports", "outer_map_dx", "Move border in map: dX (mm)", "float",
          "Optional: shifts the border zone away in the exported map so LedEdit split-screen "
          "areas can address it separately. 0 = leave on the letter.", (), -100000, 100000),
    Field("Wiring / ports", "outer_map_dy", "Move border in map: dY (mm)", "float", "", (), -100000, 100000),
    # ---------------- Export ----------------
    Field("Export", "dxf_version", "DXF version", "choice",
          "R2000 is the safest default; try R12 for very old software.",
          (("R12", "R12 (AC1009)"), ("R2000", "R2000 (AC1015)"), ("R2004", "R2004"), ("R2010", "R2010"))),
    Field("Export", "lamp_dia", "DXF circle dia (mm, 0 = module)", "float",
          "LedEdit-K manual: circles from CorelDRAW must be > 10 mm, from CAD > 1 mm.", (), 0, 100),
    Field("Export", "wiring_lines", "Draw wiring lines + port labels", "bool",
          "LedEdit-K imports chains drawn as label -> circle -> circle ..."),
    Field("Export", "wire_entity", "Wiring entity", "choice",
          "LINE per hop is safest; POLYLINE = one polyline per port.",
          (("line", "LINE segments"), ("polyline", "One POLYLINE per port"))),
    Field("Export", "label_height", "Port label height (mm)", "float", "", (), 1, 500),
    Field("Export", "label_offset", "Port label offset (mm)", "float",
          "Distance of the label text from the first lamp of a port.", (), 0, 2000),
    Field("Export", "export_combined", "File: combined (all ports)", "bool"),
    Field("Export", "export_zones", "File: one per zone (border / fill)", "bool",
          "Only for 'Separate' wiring."),
    Field("Export", "export_ports", "File: one per port", "bool"),
    Field("Export", "include_outline", "Include letter outline (may confuse import)", "bool",
          "Outline curves are lines too - LedEdit may treat them as connections."),
    Field("Export", "move_to_origin", "Move drawing to origin (0,0)", "bool"),
    Field("Export", "write_csv", "Also write CSV of pixel positions", "bool"),
]

_DXF_CHOICES = (("R12", "R12 (AC1009)"), ("R2000", "R2000 (AC1015)"), ("R2004", "R2004"), ("R2010", "R2010"))

MODULE_FIELDS = [
    Field("Module type", "preset", "Preset", "choice",
          "Pick a ready-made module or 'Custom' and type the size yourself.",
          tuple((k, k) for k in MODULE_PRESETS)),
    Field("Module type", "mod_length", "Module length (mm)", "float", "Long side of the module.", (), 1, 500),
    Field("Module type", "mod_width", "Module width (mm)", "float", "Short side of the module.", (), 1, 500),
    Field("Module type", "lenses", "Lenses per module", "int",
          "Used for the exact lens count (modules x lenses).", (), 1, 64),
    Field("Layout", "orientation", "Orientation", "choice",
          "Auto = best of horizontal / vertical per letter, the other fills what is left. "
          "Free angle = every row at the angle below. Best angle = searches all angles in the step.",
          (("auto", "Auto (0\u00b0 / 90\u00b0)"), ("horizontal", "Horizontal (0\u00b0)"),
           ("vertical", "Vertical (90\u00b0)"), ("angle", "Free angle (slider)"),
           ("best", "Best angle (search)"), ("tight", "Auto adjust (shift + tilt)"))),
    Field("Layout", "angle", "Free angle (deg)", "angle",
          "Row angle for 'Free angle' and for modules added by hand (0-360). Quick buttons: 0/15/45/90/180.",
          (), 0, 360),
    Field("Layout", "angle_step", "Best-angle step", "choice",
          "Angle step of the 'Best angle' search (also used by free-angle nesting).", ANGLE_STEP_CHOICES),
    Field("Layout", "rotate_step", "Rotate-mode click step", "choice",
          "Degrees added by one click in Rotate mode (180 = flip / upside-down).", ROTATE_STEP_CHOICES),
    Field("Layout", "wall_margin", "Wall margin (mm)", "float",
          "Clear distance from the letter wall to the module edge.", (), 0, 200),
    Field("Layout", "module_gap", "Module gap (mm)", "float",
          "Gap between neighbouring modules along the row.", (), 0, 200),
    Field("Layout", "row_gap", "Row gap (mm)", "float",
          "Gap between rows of modules.", (), 0, 200),
    Field("Wiring", "wiring", "Daisy-chain path", "choice",
          "Serpentine = row by row, back and forth. Shortest = nearest-neighbour + 2-opt (best for mixed angles).",
          (("none", "None"), ("serpentine", "Serpentine"), ("shortest", "Shortest path"))),
    Field("Wiring", "wire_scope", "Chain scope", "choice", "One chain per letter or one chain for the whole sign.",
          (("letter", "One chain per letter"), ("sign", "One chain for the sign"))),
    Field("Wiring", "wire_reverse", "Reverse all chains", "bool",
          "Flips the signal direction of every chain. Use Wire mode to re-order by hand."),
    Field("Display", "filled", "Filled modules (off = hollow outline)", "bool"),
    Field("Display", "show_lenses", "Show lenses", "bool"),
    Field("Display", "show_margin", "Show wall-margin line", "bool"),
    Field("Display", "show_wiring", "Show wiring overlay", "bool"),
    Field("Display", "show_direction", "Show direction arrow / mirror tick", "bool"),
    Field("Display", "show_numbers", "Show wiring sequence numbers", "bool"),
    Field("Export", "dxf_version", "DXF version", "choice", "", _DXF_CHOICES),
    Field("Export", "export_lenses", "Draw lens circles", "bool"),
    Field("Export", "export_outline", "Include letter outline", "bool"),
    Field("Export", "export_wiring", "Wiring layers (MODULE_WIRING)", "bool",
          "Adds MODULE_WIRING + MODULE_WIRING_ARROWS layers so the signal flow is visible in CAD."),
    Field("Export", "export_direction", "Direction layer (MODULE_DIRECTION)", "bool",
          "Adds an arrow per module (signal direction) and a tick on the mirrored side."),
    Field("Export", "export_csv", "Also write CSV (counts + positions)", "bool"),
    Field("Export", "move_to_origin", "Move drawing to origin (0,0)", "bool"),
]

NEST_FIELDS = [
    Field("Sheet", "sheet_preset", "Sheet preset", "choice", "",
          tuple((k, k) for k in SHEET_PRESETS)),
    Field("Sheet", "sheet_unit", "Sheet units", "choice", "Unit of the width / height below.",
          (("mm", "mm"), ("in", "inches"), ("ft", "ft"))),
    Field("Sheet", "sheet_w", "Sheet width", "float", "", (), 0.001, 1e6),
    Field("Sheet", "sheet_h", "Sheet height", "float", "", (), 0.001, 1e6),
    Field("Nesting", "edge_margin", "Edge margin (mm)", "float",
          "Keep-out band along every sheet edge.", (), 0, 1000),
    Field("Nesting", "letter_gap", "Letter gap (mm)", "float",
          "Minimum distance between letter bounding boxes.", (), 0, 1000),
    Field("Nesting", "nest_mode", "Nesting mode", "choice",
          "Box = fast bounding-box packing (0/90 deg). Contour = tight packing along the letter outlines "
          "at several angles (slower).",
          (("box", "Bounding box (fast, 0/90\u00b0)"), ("contour", "Contour (tight, multi-angle)"))),
    Field("Nesting", "allow_rotate", "Allow rotation", "bool"),
    Field("Nesting", "angle_step", "Angle step (contour mode)", "choice",
          "Rotation step tried for every letter in contour mode. 'Free' = 15 deg search + 1 deg refinement.",
          ANGLE_STEP_CHOICES),
    Field("Nesting", "carry_modules", "Carry Workspace-2 modules + wiring", "bool",
          "Draws the module layout and wiring of Workspace 2 on the nested letters and adds them to the DXF."),
    Field("Nesting", "show_labels", "Show letter numbers in preview", "bool"),
    Field("Export", "dxf_version", "DXF version", "choice", "", _DXF_CHOICES),
    Field("Export", "export_sheet", "Include sheet outline layer", "bool"),
]


# --------------------------------------------------------------------------- combined settings file
def save_settings(path, p: Params, m: ModuleParams, n: NestParams) -> None:
    data = {"layout": p.to_dict(), "modules": m.to_dict(), "nest": n.to_dict()}
    Path(path).write_text(json.dumps(data, indent=2), encoding="utf-8")


def load_settings(path) -> Tuple[Params, ModuleParams, NestParams]:
    """Reads a combined settings file; a flat Workspace-1 preset is accepted too."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if any(k in data for k in ("layout", "modules", "nest")):
        return (Params.from_dict(data.get("layout", {})),
                ModuleParams.from_dict(data.get("modules", {})),
                NestParams.from_dict(data.get("nest", {})))
    return Params.from_dict(data), ModuleParams(), NestParams()

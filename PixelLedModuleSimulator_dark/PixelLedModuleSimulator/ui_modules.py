"""Workspace 2 - Sign Module Placement & Count.

A dedicated "Module Size & Layout" column on the left, the letters + modules on the right,
exact module / lens counts per letter and in total at the bottom.

Modules can sit at ANY angle (free slider 0-360, quick 15/45/90/180 buttons, flip = 180 deg,
mirror), single lens pieces can be dragged inside a module, and the daisy-chain wiring between the
modules is drawn as an overlay (shortest / serpentine path, manual re-order in Wire mode, reverse).
"""
from __future__ import annotations

import math
import os
import traceback
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Dict, List, Optional, Tuple

from shapely import STRtree
from shapely.affinity import translate

from pixelgen.dxf_export import export_modules_dxf
from pixelgen.layout import iter_polygons
from pixelgen.modules import (Module, ModuleLayout, ModuleOp, apply_module_ops, footprint, lens_centres,
                              lens_layout, lens_local, long_short, module_at, module_dims, place_modules)
from ui_power import PowerBar
from pixelgen.params import MODULE_FIELDS, MODULE_PRESETS, ModuleParams
from ui_shared import (CANVAS_BG, LETTER_ID, SHAPE_EDGE, SHAPE_FILL, CanvasView, FieldPanel,
                       arrow_nudge, make_log, make_table)

DISPLAY_FIELDS = {"filled", "show_lenses", "show_margin", "show_wiring", "show_direction", "show_numbers"}
WIRING_FIELDS = {"wiring", "wire_scope", "wire_reverse"}
PARAM_ONLY_FIELDS = {"rotate_step"}
LIVE_FIELDS = {"export_lenses", "export_outline", "export_csv", "move_to_origin", "dxf_version",
               "export_wiring", "export_direction"}
MODES = (("pan", "Pan"), ("add", "Add"), ("move", "Move"), ("piece", "Piece"), ("delete", "Delete"),
         ("rotate", "Rotate"), ("wire", "Wire"))
CURSORS = {"pan": "fleur", "add": "crosshair", "move": "hand2", "piece": "dotbox", "delete": "X_cursor",
           "rotate": "exchange", "wire": "pencil"}
TAB_OF = {"Module type": "Module & Layout", "Layout": "Module & Layout",
          "Wiring": "Wiring & Display", "Display": "Wiring & Display", "Export": "Export"}

FILL_H, FILL_V, FILL_A = "#8fd0ff", "#ffc27f", "#b9e3a6"
EDGE_H, EDGE_V, EDGE_A = "#0b6fb3", "#c26a10", "#3a8a2a"
FLAG_EDGE, FLAG_FILL, MANUAL_EDGE = "#d00000", "#ffb3b3", "#6a1b9a"
LENS_FILL, LENS_BAD, SEL_COL = "#fff6a8", "#ff6b6b", "#00a0ff"
WIRE_COLS = ["#1b9e77", "#d95f02", "#7570b3", "#e7298a", "#66a61e", "#e6ab02", "#a6761d", "#666666"]


class ModuleWorkspace(ttk.Frame):
    title = "2. Module Placement & Count"

    def __init__(self, parent, host, params: ModuleParams):
        super().__init__(parent)
        self.host = host
        self.shapes = None
        self.load_log: List[str] = []
        self.base: Optional[ModuleLayout] = None
        self.layout: Optional[ModuleLayout] = None
        self.cur_params = params
        self.ops: List[ModuleOp] = []
        self.undo_stack: List[List[ModuleOp]] = []
        self.redo_stack: List[List[ModuleOp]] = []
        self._after = None
        self._drag: Optional[dict] = None
        self._pan = None
        self._items: Dict[int, list] = {}
        self._lens_items: Dict[Tuple[int, int], int] = {}
        self._hops: Dict[Tuple[int, int], Tuple[int, int]] = {}
        self._fit_needed = True
        self._syncing = False
        self._sel_busy = False
        self._margin_cache = None
        self.sel_xy: Optional[Tuple[float, float]] = None      # selected module centre
        self.sel_lens: Optional[int] = None                     # selected lens (piece) index
        self.panel = FieldPanel(MODULE_FIELDS, ModuleParams, self._on_field)
        self._build()
        self.panel.set(params)
        self._update_hint()

    # ------------------------------------------------------------------ UI construction
    def _build(self):
        top = ttk.Frame(self, padding=(6, 4))
        top.pack(side="top", fill="x")
        edit = ttk.Frame(self, padding=(6, 0, 6, 4))
        edit.pack(side="top", fill="x")
        # bottom area is packed BEFORE the body so a tall settings column can never squeeze it
        bottom = ttk.Frame(self, padding=(6, 2))
        bottom.pack(side="bottom", fill="x")
        self.stats_var = tk.StringVar(value="Open a DXF with closed letter outlines to start.")
        ttk.Label(bottom, textvariable=self.stats_var, font=("TkDefaultFont", 10, "bold")).pack(side="top", anchor="w")
        self.power_bar = PowerBar(bottom)
        self.power_bar.pack(side="top", fill="x")
        self.coord_var = tk.StringVar()
        ttk.Label(bottom, textvariable=self.coord_var, foreground="#666").pack(side="top", anchor="e")
        row_ = ttk.Frame(bottom)
        row_.pack(side="top", fill="x")
        lf, self.log = make_log(row_, height=6)
        lf.pack(side="left", fill="both", expand=True)
        # ---- selected module (bottom strip, always visible): angle slider, quick angles, flip / mirror, pieces, wiring ----
        sel = ttk.LabelFrame(row_, text="Selected module", padding=6)
        sel.pack(side="left", fill="y", padx=(8, 0))
        self.sel_info = tk.StringVar(value="Nothing selected - click a module in Move / Piece / Rotate mode.")
        ttk.Label(sel, textvariable=self.sel_info, wraplength=330, justify="left").pack(side="top", anchor="w")
        arow = ttk.Frame(sel)
        arow.pack(side="top", fill="x", pady=(4, 0))
        ttk.Label(arow, text="Angle").pack(side="left")
        self.sel_angle = tk.DoubleVar(value=0.0)
        self.sel_scale = ttk.Scale(arow, from_=0, to=360, variable=self.sel_angle, command=self._sel_angle_slider)
        self.sel_scale.pack(side="left", fill="x", expand=True, padx=6)
        self.sel_angle_txt = tk.StringVar(value="0\u00b0")
        ttk.Label(arow, textvariable=self.sel_angle_txt, width=6).pack(side="left")
        q1 = ttk.Frame(sel)
        q1.pack(side="top", fill="x", pady=(3, 0))
        for text, cmd in (("-15\u00b0", lambda: self._sel_turn(-15.0)), ("+15\u00b0", lambda: self._sel_turn(15.0)),
                          ("45\u00b0", lambda: self._sel_set(45.0)), ("90\u00b0", lambda: self._sel_set(90.0)),
                          ("Flip 180\u00b0", self._sel_flip), ("Mirror", self._sel_mirror)):
            ttk.Button(q1, text=text, width=8 if len(text) > 4 else 5, command=cmd).pack(side="left", padx=1)
        q2 = ttk.Frame(sel)
        q2.pack(side="top", fill="x", pady=(3, 0))
        for text, cmd in (("Reset pieces", self._sel_reset_pieces), ("Delete", self._sel_delete),
                          ("Reverse chain", self._sel_reverse), ("Auto-wire", self.auto_wire)):
            ttk.Button(q2, text=text, command=cmd).pack(side="left", padx=1)
        tf, self.table = make_table(row_, [("letter", "Letter", 100), ("modules", "Modules", 80),
                                           ("lenses", "Lenses", 80)], height=5)
        tf.pack(side="left", fill="y", padx=(8, 0))

        body = ttk.PanedWindow(self, orient="horizontal")
        body.pack(side="top", fill="both", expand=True)

        # ---- dedicated "Module Size & Layout" column ----
        left = ttk.LabelFrame(body, text="Module Size & Layout", padding=8, width=350)
        body.add(left, weight=0)
        nb = ttk.Notebook(left)
        nb.pack(side="top", fill="x")
        tabs: Dict[str, dict] = {}
        for f in MODULE_FIELDS:
            tab = TAB_OF[f.tab]
            if tab not in tabs:
                fr = ttk.Frame(nb, padding=8)
                fr.columnconfigure(1, weight=1)
                nb.add(fr, text=tab)
                tabs[tab] = {"frame": fr, "row": 0, "section": None}
            t = tabs[tab]
            if t["section"] != f.tab:
                t["section"] = f.tab
                ttk.Label(t["frame"], text=f.tab, font=("TkDefaultFont", 9, "bold"), foreground="#E2E8F0"
                          ).grid(row=t["row"], column=0, columnspan=2, sticky="w", pady=(8 if t["row"] else 0, 2))
                t["row"] += 1
            self.panel.add(t["frame"], t["row"], f)
            t["row"] += 1
        btns = ttk.Frame(left)
        btns.pack(side="top", fill="x", pady=(8, 2))
        ttk.Button(btns, text="Place modules", command=self.regenerate).pack(side="left")
        ttk.Button(btns, text="Reset manual", command=self.reset_manual).pack(side="left", padx=4)
        ttk.Button(btns, text="Auto-Arrange", command=self.auto_arrange).pack(side="left")

        self.hint_var = tk.StringVar()
        ttk.Label(left, textvariable=self.hint_var, wraplength=320, foreground="#444",
                  justify="left").pack(side="top", fill="x", pady=(6, 0))

        right = ttk.Frame(body)
        body.add(right, weight=1)
        self.canvas = tk.Canvas(right, bg=CANVAS_BG, highlightthickness=0, cursor=CURSORS["pan"])
        self.canvas.pack(side="top", fill="both", expand=True)
        self.view = CanvasView(self.canvas, self.redraw)
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._drag_move)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.canvas.bind("<ButtonPress-3>", self._right_click)
        self.canvas.bind("<Motion>", self._motion)
        self.canvas.bind("<Leave>", lambda e: self.canvas.delete("ghost"))
        self.canvas.bind("f", lambda e: self.fit_view(redraw=True))
        for key in ("Left", "Right", "Up", "Down"):
            for mod in ("", "Shift-", "Control-"):
                self.canvas.bind(f"<{mod}{key}>", self._key_nudge)
        self.canvas.bind("<Delete>", lambda e: self._sel_delete())
        self.canvas.bind("r", lambda e: self._sel_rotate_key())
        self.canvas.bind("m", lambda e: self._sel_mirror())

        # ---- toolbars (built last so the shared variables exist) ----
        ttk.Button(top, text="Open DXF...", command=self.host.open_file).pack(side="left")
        ttk.Button(top, text="Reload (F5)", command=self.host.reload).pack(side="left", padx=(4, 0))
        ttk.Button(top, text="Export Module DXF...", command=self.export).pack(side="left", padx=(12, 0))
        ttk.Checkbutton(top, text="Filled (off = hollow)", variable=self.panel.vars["filled"]
                        ).pack(side="left", padx=(16, 0))
        ttk.Checkbutton(top, text="Lenses", variable=self.panel.vars["show_lenses"]).pack(side="left", padx=4)
        ttk.Checkbutton(top, text="Wiring", variable=self.panel.vars["show_wiring"]).pack(side="left", padx=4)
        ttk.Checkbutton(top, text="Direction", variable=self.panel.vars["show_direction"]).pack(side="left", padx=4)
        ttk.Button(top, text="Fit (F)", command=lambda: self.fit_view(redraw=True)).pack(side="right")

        ttk.Label(edit, text="Manual edit:", font=("TkDefaultFont", 9, "bold")).pack(side="left")
        self.mode = tk.StringVar(value="pan")
        for val, text in MODES:
            ttk.Radiobutton(edit, text=text, value=val, variable=self.mode,
                            command=self._mode_changed).pack(side="left", padx=2)
        ttk.Button(edit, text="Undo (Ctrl+Z)", command=self.undo).pack(side="left", padx=(12, 2))
        ttk.Button(edit, text="Redo (Ctrl+Y)", command=self.redo).pack(side="left", padx=2)
        self.manual_var = tk.StringVar(value="Manual edits: none")
        ttk.Label(edit, textvariable=self.manual_var, foreground="#E2E8F0").pack(side="left", padx=10)
        ttk.Label(edit, text="Right-click = delete  |  arrows = nudge", foreground="#777").pack(side="right")

    # ------------------------------------------------------------------ params <-> widgets
    def set_params(self, p: ModuleParams):
        self.panel.set(p)
        self._update_hint()

    def collect_params(self) -> Optional[ModuleParams]:
        p = self.panel.collect()
        return p if p is not None and p.mod_length > 0 and p.mod_width > 0 and p.lenses > 0 else None

    def _update_hint(self):
        p = self.collect_params()
        if not p:
            return
        L, S = long_short(p)
        self.hint_var.set(f"Smallest stroke that takes a module: {S + 2 * p.wall_margin:g} mm "
                          f"(width {S:g} + 2 x wall margin). Red = outside a letter / overlapping.")

    def _on_field(self, name: str):
        if self._syncing:
            return
        if name == "preset":
            v = MODULE_PRESETS.get(self.panel.vars["preset"].get())
            if v:
                self._syncing = True
                try:
                    self.panel.set_value("mod_length", v[0])
                    self.panel.set_value("mod_width", v[1])
                    self.panel.set_value("lenses", v[2])
                finally:
                    self._syncing = False
        elif name in ("mod_length", "mod_width", "lenses"):
            self._sync_preset_name()
        self._update_hint()
        if name in DISPLAY_FIELDS or name in LIVE_FIELDS or name in PARAM_ONLY_FIELDS:
            p = self.collect_params()
            if p:
                self.cur_params = p
                if name in DISPLAY_FIELDS:
                    self.redraw()
            return
        if not self.shapes:
            return
        if name == "angle":                                  # only drives the packing in "Free angle" mode
            p = self.collect_params()
            if p and p.orientation != "angle":
                self.cur_params = p
                return
        if self._after:
            self.after_cancel(self._after)
        if name == "lenses" or name in WIRING_FIELDS:        # no re-packing needed: counts / wiring only
            self._after = self.after(200, self._counts_changed)
        else:
            self._after = self.after(300, self.regenerate)

    def _sync_preset_name(self):
        p = self.collect_params()
        if not p:
            return
        label = "Custom"
        for k, v in MODULE_PRESETS.items():
            if v and math.isclose(v[0], p.mod_length) and math.isclose(v[1], p.mod_width) and v[2] == p.lenses:
                label = k
                break
        self._syncing = True
        try:
            self.panel.set_value("preset", label)
        finally:
            self._syncing = False

    # ------------------------------------------------------------------ data flow
    def set_shapes(self, shapes, reset_edits: bool = True):
        self.shapes = shapes
        self.load_log = list(shapes.log) if shapes else []
        self._margin_cache = None
        if reset_edits:
            self.ops, self.undo_stack, self.redo_stack = [], [], []
            self.sel_xy = self.sel_lens = None
        self._fit_needed = True
        self.regenerate()
        if self.winfo_ismapped():
            self.fit_view(redraw=True)

    def regenerate(self):
        if self._after:
            self.after_cancel(self._after)
            self._after = None
        p = self.collect_params()
        if p is None or not self.shapes or not self.shapes.polys:
            return
        self.config(cursor="watch")
        self.update_idletasks()
        try:
            self.base = place_modules(self.shapes.polys, p)
        except Exception:
            self.base = self.layout = None
            self.config(cursor="")
            self.log(traceback.format_exc(), clear=True)
            self.redraw()
            return
        self.config(cursor="")
        self.cur_params = p
        self._margin_cache = None
        self._apply_and_show()

    def _counts_changed(self):
        self._after = None
        p = self.collect_params()
        if p and self.base is not None:
            self.cur_params = p
            self._apply_and_show()

    def _apply_and_show(self):
        if self.base is None:
            return
        self.layout = apply_module_ops(self.base, self.ops, self.cur_params)
        self.log("\n".join(self.load_log + self.layout.log), clear=True)
        self._update_stats()
        self._update_sel_panel()
        self.redraw()

    def _update_stats(self):
        lay, p = self.layout, self.cur_params
        st = lay.stats
        L, S = long_short(p)
        txt = (f"Modules {st['modules']}  |  Lenses {st['lenses']}  ({p.lenses} per module)  |  "
               f"Module {L:g} x {S:g} mm")
        w = st.get("wiring", {})
        if w.get("chains"):
            txt += f"  |  Wiring {w['chains']} chain(s), {w['length_mm'] / 1000:.1f} m"
        if st["flagged"]:
            txt += f"  |  {st['flagged']} module(s) flagged (red)"
        if st.get("lens_flagged"):
            txt += f"  |  {st['lens_flagged']} lens piece(s) flagged"
        self.stats_var.set(txt)
        self.power_bar.show(st["modules"])
        m = st.get("manual", {})
        parts = [f"{m.get(k, 0)} {label}" for k, label in
                 (("added", "added"), ("deleted", "deleted"), ("moved", "moved"), ("rotated", "rotated"),
                  ("mirrored", "mirrored"), ("pieces", "piece edits"), ("wired", "wire edits")) if m.get(k)]
        self.manual_var.set("Manual edits: " + (", ".join(parts) if parts else "none"))
        self.table.delete(*self.table.get_children())
        for i, row in enumerate(st["per_shape"], 1):
            self.table.insert("", "end", values=(f"Letter {i}", row["modules"], row["lenses"]))
        if st["unassigned"]:
            self.table.insert("", "end", values=("Outside letters", st["unassigned"], st["unassigned"] * p.lenses))
        self.table.insert("", "end", tags=("total",), values=("TOTAL", st["modules"], st["lenses"]))

    # ------------------------------------------------------------------ selection
    def selected_module(self) -> Optional[Module]:
        if self.sel_xy is None or not self.layout:
            return None
        for m in self.layout.modules:
            if abs(m.cx - self.sel_xy[0]) < 1e-6 and abs(m.cy - self.sel_xy[1]) < 1e-6:
                return m
        self.sel_xy = self.sel_lens = None
        return None

    def _select(self, m: Optional[Module], lens: Optional[int] = None):
        self.sel_xy = (m.cx, m.cy) if m is not None else None
        self.sel_lens = lens if m is not None else None
        self._update_sel_panel()
        self._draw_selection()

    def _update_sel_panel(self):
        m = self.selected_module()
        self._sel_busy = True
        try:
            if m is None:
                self.sel_info.set("Nothing selected - click a module in Move / Piece / Rotate mode.")
                self.sel_angle.set(0.0)
                self.sel_angle_txt.set("-")
                return
            txt = (f"Module in letter {m.shape + 1 if m.shape >= 0 else '-'}"
                   f"{'  #' + str(m.seq) + ' in chain' if m.seq else ''}\n"
                   f"centre ({m.cx:.1f}, {m.cy:.1f}) mm   angle {m.angle:.0f}\u00b0"
                   f"{'   MIRRORED' if m.mirror else ''}{'   [' + m.flag + ']' if m.flag else ''}")
            if self.sel_lens is not None:
                off = m.lens_off.get(self.sel_lens, (0.0, 0.0))
                txt += f"\nlens piece {self.sel_lens + 1}: offset ({off[0]:+.1f}, {off[1]:+.1f}) mm"
            self.sel_info.set(txt)
            self.sel_angle.set(m.angle)
            self.sel_angle_txt.set(f"{m.angle:.0f}\u00b0")
        finally:
            self._sel_busy = False

    # ---- selected-module buttons ----
    def _sel_angle_slider(self, v):
        if self._sel_busy:
            return
        m = self.selected_module()
        if m is None:
            return
        ang = float(round(float(v))) % 360.0
        self.sel_angle_txt.set(f"{ang:.0f}\u00b0")
        if abs(ang - m.angle) > 0.4:
            self.edit_set_angle(m, ang, coalesce=True)

    def _sel_turn(self, delta: float):
        m = self.selected_module()
        if m is not None:
            self.edit_turn(m, delta)

    def _sel_set(self, angle: float):
        m = self.selected_module()
        if m is not None:
            self.edit_set_angle(m, angle)

    def _sel_flip(self):
        m = self.selected_module()
        if m is not None:
            self.edit_flip(m)

    def _sel_mirror(self):
        m = self.selected_module()
        if m is not None:
            self.edit_mirror(m)

    def _sel_rotate_key(self):
        m = self.selected_module()
        if m is not None:
            self.edit_rotate(m)

    def _sel_reset_pieces(self):
        m = self.selected_module()
        if m is not None:
            self.edit_lens_reset(m)

    def _sel_delete(self):
        m = self.selected_module()
        if m is not None:
            self.edit_delete(m)
        return "break"

    def _sel_reverse(self):
        m = self.selected_module()
        if m is not None:
            self.edit_wire_rev(m)

    # ------------------------------------------------------------------ manual editing API
    def _commit(self, new_ops: List[ModuleOp], coalesce: bool = False):
        """coalesce=True replaces the last operation (slider / arrow keys) without a new undo step."""
        if self.base is None:
            return
        if not coalesce:
            self.undo_stack.append(list(self.ops))
        self.redo_stack.clear()
        self.ops = new_ops
        self._apply_and_show()

    def _default_add(self) -> Tuple[str, float]:
        p = self.cur_params
        if p.orientation == "vertical":
            return "V", 0.0
        if p.orientation == "angle":
            return "A", p.angle
        return "H", 0.0

    def edit_add(self, x: float, y: float, orient: Optional[str] = None, angle: Optional[float] = None):
        o, a = self._default_add()
        if orient is not None:
            o, a = orient, (angle if angle is not None else 0.0)
        elif angle is not None:
            a = angle
        self.sel_xy, self.sel_lens = (x, y), None
        self._commit(self.ops + [ModuleOp("add", x, y, o, angle=a)])

    def edit_delete(self, m: Module):
        if self.sel_xy and abs(self.sel_xy[0] - m.cx) < 1e-6 and abs(self.sel_xy[1] - m.cy) < 1e-6:
            self.sel_xy = self.sel_lens = None
        self._commit(self.ops + [ModuleOp("del", m.cx, m.cy)])

    def edit_move(self, m: Module, x2: float, y2: float):
        self.sel_xy = (x2, y2)
        self._commit(self.ops + [ModuleOp("move", m.cx, m.cy, x2=x2, y2=y2)])

    def edit_nudge(self, m: Module, dx: float, dy: float):
        """Fine move; consecutive nudges of the same module merge into one undo step."""
        x2, y2 = m.cx + dx, m.cy + dy
        last = self.ops[-1] if self.ops else None
        merge = (last is not None and last.kind == "move"
                 and abs(last.x2 - m.cx) < 1e-6 and abs(last.y2 - m.cy) < 1e-6)
        self.sel_xy = (x2, y2)
        if merge:
            self._commit(self.ops[:-1] + [ModuleOp("move", last.x, last.y, x2=x2, y2=y2)], coalesce=True)
        else:
            self._commit(self.ops + [ModuleOp("move", m.cx, m.cy, x2=x2, y2=y2)])

    def edit_rotate(self, m: Module):
        """One Rotate-mode click: + the 'Rotate-mode click step' (180 = flip)."""
        step = self.cur_params.rotate_step
        if abs(step - 180.0) < 1e-9:
            self.edit_flip(m)
        else:
            self.edit_turn(m, step)

    def edit_turn(self, m: Module, delta: float):
        self.sel_xy = (m.cx, m.cy)
        self._commit(self.ops + [ModuleOp("turn", m.cx, m.cy, angle=delta)])

    def edit_set_angle(self, m: Module, angle: float, coalesce: bool = False):
        last = self.ops[-1] if self.ops else None
        merge = (coalesce and last is not None and last.kind == "setangle"
                 and abs(last.x - m.cx) < 1e-6 and abs(last.y - m.cy) < 1e-6)
        op = ModuleOp("setangle", m.cx, m.cy, angle=angle)
        self.sel_xy = (m.cx, m.cy)
        self._commit(self.ops[:-1] + [op] if merge else self.ops + [op], coalesce=merge)

    def edit_flip(self, m: Module):
        self.sel_xy = (m.cx, m.cy)
        self._commit(self.ops + [ModuleOp("flip", m.cx, m.cy)])

    def edit_mirror(self, m: Module):
        self.sel_xy = (m.cx, m.cy)
        self._commit(self.ops + [ModuleOp("mirror", m.cx, m.cy)])

    def edit_lens(self, m: Module, idx: int, ox: float, oy: float):
        self.sel_xy, self.sel_lens = (m.cx, m.cy), idx
        self._commit(self.ops + [ModuleOp("lens", m.cx, m.cy, idx=idx, x2=ox, y2=oy)])

    def edit_lens_nudge(self, m: Module, idx: int, dx: float, dy: float):
        """World-axis nudge of one lens piece (converted into the module frame); merges while repeated."""
        r = math.radians(m.angle)
        c, s = math.cos(r), math.sin(r)
        lx, ly = dx * c + dy * s, -dx * s + dy * c
        if m.mirror:
            ly = -ly
        ox, oy = m.lens_off.get(idx, (0.0, 0.0))
        nx, ny = ox + lx, oy + ly
        last = self.ops[-1] if self.ops else None
        merge = (last is not None and last.kind == "lens" and last.idx == idx
                 and abs(last.x - m.cx) < 1e-6 and abs(last.y - m.cy) < 1e-6)
        op = ModuleOp("lens", m.cx, m.cy, idx=idx, x2=nx, y2=ny)
        self._commit(self.ops[:-1] + [op] if merge else self.ops + [op], coalesce=merge)

    def edit_lens_reset(self, m: Module, idx: int = -1):
        if m.lens_off:
            self._commit(self.ops + [ModuleOp("lensreset", m.cx, m.cy, idx=idx)])

    def edit_wire(self, m: Module):
        """Wire mode: the clicked modules become the START of the daisy chain of their letter, in click order."""
        self._select(m)
        self._commit(self.ops + [ModuleOp("wire", m.cx, m.cy)])

    def edit_wire_rev(self, m: Module):
        self._commit(self.ops + [ModuleOp("wirerev", m.cx, m.cy)])

    def auto_wire(self):
        """Forget every manual wiring edit (order + reversals): back to the automatic path."""
        if any(o.kind in ("wire", "wirerev") for o in self.ops):
            self._commit([o for o in self.ops if o.kind not in ("wire", "wirerev")])

    def auto_arrange(self):
        """Back to the fully automatic layout: every manual edit (modules, pieces, wiring) cleared, undoable."""
        if self.ops:
            self.undo_stack.append(list(self.ops))
            self.redo_stack.clear()
            self.ops = []
        self.sel_xy = self.sel_lens = None
        self.regenerate()

    def undo(self):
        if not self.undo_stack:
            return
        self.redo_stack.append(list(self.ops))
        self.ops = self.undo_stack.pop()
        self._apply_and_show()

    def redo(self):
        if not self.redo_stack:
            return
        self.undo_stack.append(list(self.ops))
        self.ops = self.redo_stack.pop()
        self._apply_and_show()

    def reset_manual(self):
        if self.ops:
            self._commit([])

    def hit_module(self, sx: float, sy: float) -> Optional[Module]:
        if not self.layout:
            return None
        return module_at(self.layout, *self.view.to_world(sx, sy))

    def hit_lens(self, sx: float, sy: float) -> Optional[Tuple[Module, int]]:
        if not self.layout:
            return None
        v, p = self.view, self.cur_params
        best, bd = None, float("inf")
        for m in self.layout.modules:
            reach = max(m.w, m.h) * v.k
            if abs(v.sx(m.cx) - sx) > reach or abs(v.sy(m.cy) - sy) > reach:
                continue
            centres, dia = lens_centres(m, p.lenses)
            r = max(dia / 2 * v.k, 6.0)
            for i, (x, y) in enumerate(centres):
                d2 = (v.sx(x) - sx) ** 2 + (v.sy(y) - sy) ** 2
                if d2 <= r * r and d2 < bd:
                    best, bd = (m, i), d2
        return best

    # ------------------------------------------------------------------ mouse + keys
    def _mode_changed(self):
        self.canvas.delete("ghost")
        self.canvas.config(cursor=CURSORS.get(self.mode.get(), "arrow"))

    def _press(self, e):
        self.canvas.focus_set()
        mode = self.mode.get()
        if mode == "pan":
            self._pan = (e.x, e.y)
            return
        if not self.layout:
            return
        wx, wy = self.view.to_world(e.x, e.y)
        if mode == "add":
            self.edit_add(wx, wy)
            return
        if mode == "piece":
            hit = self.hit_lens(e.x, e.y)
            if hit:
                m, idx = hit
                self._select(m, idx)
                self._drag = {"kind": "lens", "m": m, "idx": idx, "cur": (wx, wy)}
                self._drag_begin_lens(self._drag)
            else:
                self._select(self.hit_module(e.x, e.y))
            return
        m = self.hit_module(e.x, e.y)
        if m is None:
            if mode == "move":
                self._select(None)
            return
        if mode == "delete":
            self.edit_delete(m)
        elif mode == "rotate":
            self._select(m)
            self.edit_rotate(m)
        elif mode == "wire":
            self.edit_wire(m)
        elif mode == "move":
            self._select(m)
            self._drag = {"kind": "mod", "m": m, "x0": m.cx, "y0": m.cy, "last": (e.x, e.y),
                          "off": (wx - m.cx, wy - m.cy), "cur": (m.cx, m.cy)}
            self._drag_begin_mod(self._drag)

    # ---- drag: whole module ----
    def _drag_begin_mod(self, d: dict):
        """Pre-compute what the live preview needs: neighbour outlines, letter outlines, chain position."""
        m, lay = d["m"], self.layout
        others = [o.rect for o in lay.modules if o is not m]
        d["others"] = others
        d["tree"] = STRtree(others) if others else None
        d["letters"] = [g.buffer(0.01) for g in lay.shapes]
        d["rect"] = m.rect
        d["pos"] = None
        for ci, ch in enumerate(lay.chains):
            for k, mod in enumerate(ch.modules):
                if mod is m:
                    d["pos"] = (ci, k)

    def _drag_begin_lens(self, d: dict):
        m = d["m"]
        d["loc"] = lens_local(m, self.cur_params.lenses)

    def _drag_move(self, e):
        mode = self.mode.get()
        d = self._drag
        if mode == "pan" and self._pan:
            self.view.pan_by(e.x - self._pan[0], e.y - self._pan[1])
            self._pan = (e.x, e.y)
            return
        if d is None:
            return
        wx, wy = self.view.to_world(e.x, e.y)
        if d["kind"] == "mod":
            for it in self._items.get(id(d["m"]), ()):
                self.canvas.move(it, e.x - d["last"][0], e.y - d["last"][1])
            d["last"] = (e.x, e.y)
            d["cur"] = (wx - d["off"][0], wy - d["off"][1])
            self._drag_live_mod(d)
        else:
            d["cur"] = (wx, wy)
            self._drag_live_lens(d)

    def _drag_live_mod(self, d: dict):
        """Live: wires follow, selection outline follows, red when overlapping / outside a letter."""
        v, m = self.view, d["m"]
        cx, cy = d["cur"]
        moved = translate(d["rect"], cx - d["x0"], cy - d["y0"])
        bad = not any(g.contains(moved) for g in d["letters"])
        if not bad and d["tree"] is not None:
            for j in d["tree"].query(moved, predicate="intersects"):
                if moved.intersection(d["others"][int(j)]).area > 1e-3:
                    bad = True
                    break
        items = self._items.get(id(m), ())
        if items:
            self.canvas.itemconfig(items[0], outline=FLAG_EDGE if bad else self._edge_of(m), width=2 if bad else 1)
        if d["pos"] is not None:
            ci, k = d["pos"]
            mods = self.layout.chains[ci].modules
            if k > 0:
                self._set_hop(ci, k - 1, mods[k - 1].cx, mods[k - 1].cy, cx, cy)
            if k < len(mods) - 1:
                self._set_hop(ci, k, cx, cy, mods[k + 1].cx, mods[k + 1].cy)
        self._draw_selection_poly([(x + cx - m.cx, y + cy - m.cy) for x, y in m.corners()])

    def _drag_live_lens(self, d: dict):
        """Live: the lens follows the mouse, red when it leaves the module or hits another lens."""
        v, m, idx = self.view, d["m"], d["idx"]
        loc, dia = d["loc"]
        lx, ly = m.to_local(*d["cur"])
        cur = list(loc)
        cur[idx] = (lx, ly)
        bad = abs(lx) > m.w / 2 or abs(ly) > m.h / 2 or any(
            j != idx and math.hypot(lx - cur[j][0], ly - cur[j][1]) < dia * 0.9 for j in range(len(cur)))
        wx, wy = m.to_world(lx, ly)
        r = dia / 2 * v.k
        it = self._lens_items.get((id(m), idx))
        if it is not None:
            self.canvas.coords(it, v.sx(wx) - r, v.sy(wy) - r, v.sx(wx) + r, v.sy(wy) + r)
            self.canvas.itemconfig(it, fill=LENS_BAD if bad else LENS_FILL)
        self._draw_selection_lens(wx, wy, dia)

    def _release(self, _e):
        self._pan = None
        d, self._drag = self._drag, None
        if not d:
            return
        if d["kind"] == "mod":
            if math.hypot(d["cur"][0] - d["x0"], d["cur"][1] - d["y0"]) > 0.2:
                self.edit_move(d["m"], *d["cur"])
            else:
                self.redraw()
        else:
            m, idx = d["m"], d["idx"]
            lx, ly = m.to_local(*d["cur"])
            rel = lens_layout(m.w, m.h, self.cur_params.lenses)[0][idx]
            ox, oy = lx - rel[0], ly - rel[1]
            cur = m.lens_off.get(idx, (0.0, 0.0))
            if math.hypot(ox - cur[0], oy - cur[1]) > 0.05:
                self.edit_lens(m, idx, ox, oy)
            else:
                self.redraw()

    def _right_click(self, e):
        m = self.hit_module(e.x, e.y)
        if m is not None:
            self.edit_delete(m)

    def _key_nudge(self, e):
        m = self.selected_module()
        if m is None:
            return None
        if self.sel_lens is not None:
            d = arrow_nudge(e, 0.5)
            if d is not None:
                self.edit_lens_nudge(m, self.sel_lens, *d)
                return "break"
            return None
        d = arrow_nudge(e, 1.0)
        if d is None:
            return None
        self.edit_nudge(m, *d)
        return "break"

    def _motion(self, e):
        if not self.shapes:
            return
        x, y = self.view.to_world(e.x, e.y)
        self.coord_var.set(f"x {x:,.1f} mm   y {y:,.1f} mm")
        self.canvas.delete("ghost")
        if self.mode.get() == "add" and self.layout:                  # ghost of the module to be added
            o, a = self._default_add()
            L, S = module_dims(self.cur_params)
            ghost = Module(x, y, L, S, a if o == "A" else (90.0 if o == "V" else 0.0))
            self.canvas.create_polygon(self.view.flat(ghost.corners()), outline="#444", fill="", dash=(3, 2),
                                       tags="ghost")

    # ------------------------------------------------------------------ view
    def on_show(self):
        if self._fit_needed and self.shapes:
            self.fit_view(redraw=True)

    def fit_view(self, redraw: bool = False):
        if not self.shapes or not self.shapes.polys:
            return
        self.view.fit(self.shapes.bounds)
        self._fit_needed = False
        if redraw:
            self.redraw()

    def _margin_rings(self):
        p = self.cur_params
        key = (id(self.shapes), p.wall_margin)
        if self._margin_cache and self._margin_cache[0] == key:
            return self._margin_cache[1]
        rings = []
        for g in self.shapes.polys:
            for part in iter_polygons(g.buffer(-p.wall_margin, quad_segs=8, join_style="round")):
                rings.append(list(part.exterior.coords))
                rings.extend(list(h.coords) for h in part.interiors)
        self._margin_cache = (key, rings)
        return rings

    def _edge_of(self, m: Module) -> str:
        if m.manual:
            return MANUAL_EDGE
        return {"H": EDGE_H, "V": EDGE_V}.get(m.orient, EDGE_A)

    def _set_hop(self, ci: int, k: int, ax: float, ay: float, bx: float, by: float):
        ids = self._hops.get((ci, k))
        if not ids:
            return
        v = self.view
        sax, say, sbx, sby = v.sx(ax), v.sy(ay), v.sx(bx), v.sy(by)
        mx, my = (sax + sbx) / 2, (say + sby) / 2
        self.canvas.coords(ids[0], sax, say, mx, my)
        self.canvas.coords(ids[1], mx, my, sbx, sby)

    def _draw_selection_poly(self, pts):
        self.canvas.delete("sel")
        self.canvas.create_polygon(self.view.flat(pts), outline=SEL_COL, fill="", width=3, dash=(4, 2), tags="sel")

    def _draw_selection_lens(self, wx: float, wy: float, dia: float):
        v = self.view
        r = dia / 2 * v.k + 3
        self.canvas.delete("sel")
        self.canvas.create_oval(v.sx(wx) - r, v.sy(wy) - r, v.sx(wx) + r, v.sy(wy) + r,
                                outline=SEL_COL, width=2, tags="sel")

    def _draw_selection(self):
        m = self.selected_module()
        self.canvas.delete("sel")
        if m is None:
            return
        if self.sel_lens is not None:
            centres, dia = lens_centres(m, self.cur_params.lenses)
            if self.sel_lens < len(centres):
                self._draw_selection_lens(*centres[self.sel_lens], dia)
                return
        self._draw_selection_poly(m.corners())

    def redraw(self):
        c = self.canvas
        c.delete("all")
        self._items, self._lens_items, self._hops = {}, {}, {}
        if not self.shapes or not self.shapes.polys:
            return
        v = self.view
        lay = self.layout
        polys = lay.shapes if lay else self.shapes.polys
        for g in sorted(polys, key=lambda g: -g.area):
            c.create_polygon(v.flat(g.exterior.coords), fill=SHAPE_FILL, outline=SHAPE_EDGE, width=1)
            for h in g.interiors:
                c.create_polygon(v.flat(h.coords), fill=CANVAS_BG, outline=SHAPE_EDGE, width=1)
        for i, g in enumerate(polys, 1):
            cp = g.representative_point()
            c.create_text(v.sx(cp.x), v.sy(cp.y), text=f"L{i}", fill=LETTER_ID, font=("TkDefaultFont", 9))
        if not lay:
            return
        p = self.cur_params
        if p.show_margin and p.wall_margin > 0:
            for ring in self._margin_rings():
                c.create_line(*v.flat(ring), fill="#c08000", dash=(4, 3))
        k = v.k
        for m in lay.modules:
            base_fill = {"H": FILL_H, "V": FILL_V}.get(m.orient, FILL_A)
            if m.flag:
                edge, width, fill = FLAG_EDGE, 2, FLAG_FILL
            elif m.manual:
                edge, width, fill = MANUAL_EDGE, 2, base_fill
            else:
                edge, width, fill = self._edge_of(m), (1 if p.filled else 2), base_fill
            ids = [c.create_polygon(v.flat(m.corners()), outline=edge, width=width, fill=fill if p.filled else "")]
            if p.show_lenses:
                centres, dia = lens_centres(m, p.lenses)
                r = dia / 2 * k
                if r >= 0.8:
                    for i, (lx, ly) in enumerate(centres):
                        bad = i in m.lens_flags
                        oid = c.create_oval(v.sx(lx) - r, v.sy(ly) - r, v.sx(lx) + r, v.sy(ly) + r,
                                            fill=(LENS_BAD if bad else (LENS_FILL if p.filled else "")),
                                            outline=FLAG_EDGE if bad else "#555", width=1)
                        ids.append(oid)
                        self._lens_items[(id(m), i)] = oid
            if p.show_direction:
                a, b = m.to_world(-0.3 * m.w, 0.0), m.to_world(0.3 * m.w, 0.0)
                ids.append(c.create_line(v.sx(a[0]), v.sy(a[1]), v.sx(b[0]), v.sy(b[1]), fill="#444", width=1,
                                         arrow="last", arrowshape=(6, 7, 2)))
                t1, t2 = m.to_world(-0.3 * m.w, 0.5 * m.h), m.to_world(-0.3 * m.w, 0.2 * m.h)
                ids.append(c.create_line(v.sx(t1[0]), v.sy(t1[1]), v.sx(t2[0]), v.sy(t2[1]), fill="#E2E8F0", width=2))
            if p.show_numbers and m.seq:
                ids.append(c.create_text(v.sx(m.cx), v.sy(m.cy), text=str(m.seq), fill="#E2E8F0",
                                         font=("TkDefaultFont", max(7, int(min(m.h * k * 0.8, 12))), "bold")))
            self._items[id(m)] = ids
        if p.show_wiring:
            for ci, ch in enumerate(lay.chains):
                col = WIRE_COLS[ci % len(WIRE_COLS)]
                mods = ch.modules
                if mods:
                    r0 = max(3.0, 0.15 * mods[0].h * k)
                    c.create_oval(v.sx(mods[0].cx) - r0, v.sy(mods[0].cy) - r0, v.sx(mods[0].cx) + r0,
                                  v.sy(mods[0].cy) + r0, fill=col, outline="#000")
                for kk in range(len(mods) - 1):
                    a, b = mods[kk], mods[kk + 1]
                    sax, say, sbx, sby = v.sx(a.cx), v.sy(a.cy), v.sx(b.cx), v.sy(b.cy)
                    mx, my = (sax + sbx) / 2, (say + sby) / 2
                    i1 = c.create_line(sax, say, mx, my, fill=col, width=2, arrow="last", arrowshape=(9, 11, 3))
                    i2 = c.create_line(mx, my, sbx, sby, fill=col, width=2)
                    self._hops[(ci, kk)] = (i1, i2)
        self._draw_selection()

    # ------------------------------------------------------------------ export
    def export_to(self, out) -> List[Path]:
        return export_modules_dxf(out, self.layout, self.cur_params)

    def export(self):
        if not self.layout or not self.layout.modules:
            messagebox.showwarning(self.host.app_title, "No modules to export yet - open a DXF first.")
            return
        src = self.host.src_path
        stem = (Path(src).stem if src else "letters") + "_modules"
        out = filedialog.asksaveasfilename(
            title="Export module layout DXF", defaultextension=".dxf", initialfile=stem + ".dxf",
            initialdir=str(Path(src).parent) if src else None, filetypes=[("DXF drawing", "*.dxf")])
        if not out:
            return
        try:
            files = self.export_to(out)
        except Exception:
            self.log("EXPORT ERROR:\n" + traceback.format_exc())
            messagebox.showerror(self.host.app_title, "Export failed - see the log.")
            return
        self.log("Exported:\n  " + "\n  ".join(str(f) for f in files))
        self.host.remember_settings()
        if messagebox.askyesno(self.host.app_title,
                               f"{len(files)} file(s) written to\n{Path(out).parent}\n\nOpen the folder?"):
            try:
                os.startfile(str(Path(out).parent))          # Windows only
            except Exception:
                pass

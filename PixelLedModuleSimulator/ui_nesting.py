"""Workspace 3 - Laser Sheet Nesting.

Pick the letters to cut (Select All / Clear All), set the sheet in mm / inches / ft, edge margin,
letter gap and rotation; preview each sheet and export one DXF per sheet.

Two nesting modes: fast bounding-box packing (0 / 90 deg) and tight contour nesting at several angles
(angle step 90 / 45 / 30 / 15 / 10 / 5 deg or free).  The Workspace-2 modules and wiring can be carried
onto the nested letters (they rotate and move together with their letter).
"""
from __future__ import annotations

import math
import os
import time
import traceback
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import List, Optional

from pixelgen.dxf_export import export_nest_dxf
from pixelgen.nesting import NestResult, nest_letters, transform_point
from pixelgen.params import NEST_FIELDS, SHEET_PRESETS, UNIT_TO_MM, NestParams
from ui_shared import CanvasView, FieldPanel, make_log, make_table

PALETTE = ["#cfe3ff", "#ffd9b3", "#d4f0c4", "#f5cfe8", "#fff2a8", "#d9d2f5", "#c4eef0", "#f5d0c4"]
BOARD_BG, SHEET_BG, HOLE_BG = "#c9cfd9", "#ffffff", "#ffffff"
DISPLAY_FIELDS = {"show_labels", "carry_modules"}
LIVE_FIELDS = {"dxf_version", "export_sheet"}


class NestWorkspace(ttk.Frame):
    title = "3. Laser Sheet Nesting"

    def __init__(self, parent, host, params: NestParams):
        super().__init__(parent)
        self.host = host
        self.shapes = None
        self.load_log: List[str] = []
        self.result: Optional[NestResult] = None
        self.cur_params = params
        self.sheet_idx = 0
        self.sel_vars: List[tk.BooleanVar] = []
        self._after = None
        self._pan = None
        self._syncing = False
        self._bulk = False
        self._last_unit = params.sheet_unit
        self._fit_needed = True
        self.panel = FieldPanel(NEST_FIELDS, NestParams, self._on_field)
        self._build()
        self.panel.set(params)

    # ------------------------------------------------------------------ UI construction
    def _build(self):
        top = ttk.Frame(self, padding=(6, 4))
        top.pack(side="top", fill="x")
        ttk.Button(top, text="Open DXF...", command=self.host.open_file).pack(side="left")
        ttk.Button(top, text="Reload (F5)", command=self.host.reload).pack(side="left", padx=(4, 0))
        ttk.Button(top, text="Nest", command=self.nest).pack(side="left", padx=(12, 0))
        self.auto_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(top, text="Auto-nest", variable=self.auto_var).pack(side="left", padx=(8, 0))
        ttk.Button(top, text="Export Nested DXF...", command=self.export).pack(side="left", padx=(12, 0))
        ttk.Button(top, text="Fit (F)", command=lambda: self.fit_view(redraw=True)).pack(side="right")
        ttk.Button(top, text="Next >", command=lambda: self.step_sheet(1)).pack(side="right", padx=(0, 6))
        self.sheet_var = tk.StringVar(value="Sheet - / -")
        ttk.Label(top, textvariable=self.sheet_var, width=14, anchor="center").pack(side="right")
        ttk.Button(top, text="< Prev", command=lambda: self.step_sheet(-1)).pack(side="right")

        # bottom area is packed BEFORE the body so a tall settings column can never squeeze it
        bottom = ttk.Frame(self, padding=(6, 2))
        bottom.pack(side="bottom", fill="x")
        self.stats_var = tk.StringVar(value="Open a DXF, tick the letters to cut and press Nest.")
        ttk.Label(bottom, textvariable=self.stats_var, font=("TkDefaultFont", 10, "bold")).pack(side="top", anchor="w")
        self.coord_var = tk.StringVar()
        ttk.Label(bottom, textvariable=self.coord_var, foreground="#666").pack(side="top", anchor="e")
        row_ = ttk.Frame(bottom)
        row_.pack(side="top", fill="x")
        lf, self.log = make_log(row_, height=6)
        lf.pack(side="left", fill="both", expand=True)
        tf, self.table = make_table(row_, [("sheet", "Sheet", 70), ("letters", "Letters", 240),
                                           ("used", "Area used", 80)], height=6)
        tf.pack(side="left", fill="y", padx=(8, 0))

        body = ttk.PanedWindow(self, orient="horizontal")
        body.pack(side="top", fill="both", expand=True)
        left = ttk.Frame(body, width=340)
        body.add(left, weight=0)

        sheet = ttk.LabelFrame(left, text="Sheet & Nesting", padding=8)
        sheet.pack(side="top", fill="x")
        sheet.columnconfigure(1, weight=1)
        row, section = 0, None
        for f in NEST_FIELDS:
            if f.tab != section:
                section = f.tab
                ttk.Label(sheet, text=section, font=("TkDefaultFont", 9, "bold"),
                          foreground="#1f4e79").grid(row=row, column=0, columnspan=2, sticky="w", pady=(6, 2))
                row += 1
            self.panel.add(sheet, row, f)
            row += 1

        lets = ttk.LabelFrame(left, text="Letters to cut", padding=6)
        lets.pack(side="top", fill="both", expand=True, pady=(8, 0))
        bar = ttk.Frame(lets)
        bar.pack(side="top", fill="x")
        ttk.Button(bar, text="Select All", command=self.select_all).pack(side="left")
        ttk.Button(bar, text="Clear All", command=self.clear_all).pack(side="left", padx=6)
        self.count_var = tk.StringVar(value="0 selected")
        ttk.Label(bar, textvariable=self.count_var, foreground="#444").pack(side="right")
        holder = ttk.Frame(lets)
        holder.pack(side="top", fill="both", expand=True, pady=(6, 0))
        self.list_canvas = tk.Canvas(holder, highlightthickness=0, height=160)
        sb = ttk.Scrollbar(holder, command=self.list_canvas.yview)
        self.list_canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.list_canvas.pack(side="left", fill="both", expand=True)
        self.list_inner = ttk.Frame(self.list_canvas)
        self.list_canvas.create_window((0, 0), window=self.list_inner, anchor="nw")
        self.list_inner.bind("<Configure>", lambda e: self.list_canvas.configure(
            scrollregion=self.list_canvas.bbox("all")))
        self.list_canvas.bind("<MouseWheel>", self._list_wheel)

        right = ttk.Frame(body)
        body.add(right, weight=1)
        self.canvas = tk.Canvas(right, bg=BOARD_BG, highlightthickness=0, cursor="fleur")
        self.canvas.pack(side="top", fill="both", expand=True)
        self.view = CanvasView(self.canvas, self.redraw)
        self.canvas.bind("<ButtonPress-1>", lambda e: self._pan_begin(e))
        self.canvas.bind("<B1-Motion>", self._pan_drag)
        self.canvas.bind("<ButtonRelease-1>", lambda e: setattr(self, "_pan", None))
        self.canvas.bind("<Motion>", self._motion)
        self.canvas.bind("f", lambda e: self.fit_view(redraw=True))


    def _list_wheel(self, e):
        self.list_canvas.yview_scroll(int(-e.delta / 120), "units")

    # ------------------------------------------------------------------ params <-> widgets
    def set_params(self, p: NestParams):
        self.panel.set(p)
        self._last_unit = p.sheet_unit

    def collect_params(self) -> Optional[NestParams]:
        p = self.panel.collect()
        return p if p is not None and p.sheet_w > 0 and p.sheet_h > 0 else None

    def _on_field(self, name: str):
        if self._syncing:
            return
        if name == "sheet_preset":
            v = SHEET_PRESETS.get(self.panel.vars["sheet_preset"].get())
            if v:
                self._set_sheet(v[0], v[1], v[2])
        elif name == "sheet_unit":
            new = self.panel.get_value("sheet_unit")
            w, h = self.panel.get_value("sheet_w"), self.panel.get_value("sheet_h")
            if new and new != self._last_unit and w is not None and h is not None:
                f = UNIT_TO_MM[self._last_unit] / UNIT_TO_MM[new]      # keep the physical size
                self._set_sheet(new, round(w * f, 4), round(h * f, 4))
            elif new:
                self._last_unit = new
                self._sync_preset_name()
        elif name in ("sheet_w", "sheet_h"):
            self._sync_preset_name()
        if name in DISPLAY_FIELDS or name in LIVE_FIELDS:
            p = self.collect_params()
            if p:
                self.cur_params = p
                if name in DISPLAY_FIELDS:
                    self.redraw()
            return
        self._schedule_nest()

    def _set_sheet(self, unit: str, w: float, h: float):
        self._syncing = True
        try:
            self.panel.set_value("sheet_unit", unit)
            self.panel.set_value("sheet_w", float(w))
            self.panel.set_value("sheet_h", float(h))
            self._last_unit = unit
        finally:
            self._syncing = False
        self._sync_preset_name()

    def _sync_preset_name(self):
        p = self.panel.collect()
        if not p:
            return
        label = "Custom"
        for k, v in SHEET_PRESETS.items():
            if v and v[0] == p.sheet_unit and math.isclose(v[1], p.sheet_w, abs_tol=1e-6) \
                    and math.isclose(v[2], p.sheet_h, abs_tol=1e-6):
                label = k
                break
        self._syncing = True
        try:
            self.panel.set_value("sheet_preset", label)
        finally:
            self._syncing = False

    def _schedule_nest(self):
        if not self.shapes or not self.auto_var.get():
            return
        if self._after:
            self.after_cancel(self._after)
        self._after = self.after(250, self.nest)

    # ------------------------------------------------------------------ letters
    def set_shapes(self, shapes, reset_edits: bool = True):
        previous = [v.get() for v in self.sel_vars]
        self.shapes = shapes
        self.load_log = list(shapes.log) if shapes else []
        for w in self.list_inner.winfo_children():
            w.destroy()
        self.sel_vars = []
        polys = shapes.polys if shapes else []
        keep = previous if len(previous) == len(polys) else [True] * len(polys)
        for i, g in enumerate(polys):
            b = g.bounds
            var = tk.BooleanVar(value=keep[i])
            cb = ttk.Checkbutton(self.list_inner, variable=var,
                                 text=f"Letter {i + 1}   ({b[2] - b[0]:.0f} x {b[3] - b[1]:.0f} mm)")
            cb.pack(side="top", anchor="w")
            cb.bind("<MouseWheel>", self._list_wheel)
            var.trace_add("write", lambda *_a: self._selection_changed())
            self.sel_vars.append(var)
        self._update_count()
        self._fit_needed = True
        self.nest()

    def selected(self) -> List[int]:
        return [i for i, v in enumerate(self.sel_vars) if v.get()]

    def select_all(self):
        self._set_all(True)

    def clear_all(self):
        self._set_all(False)

    def _set_all(self, value: bool):
        self._bulk = True
        try:
            for v in self.sel_vars:
                v.set(value)
        finally:
            self._bulk = False
        self._update_count()
        self.nest()

    def _selection_changed(self):
        if self._bulk:
            return
        self._update_count()
        self._schedule_nest()

    def _update_count(self):
        self.count_var.set(f"{len(self.selected())} of {len(self.sel_vars)} selected")

    # ------------------------------------------------------------------ nesting
    def nest(self):
        if self._after:
            self.after_cancel(self._after)
            self._after = None
        p = self.collect_params()
        if p is None or not self.shapes:
            return
        self.cur_params = p
        self.config(cursor="watch")
        self.update_idletasks()
        t0 = time.time()
        try:
            self.result = nest_letters(self.shapes.polys, self.selected(), p)
        except Exception:
            self.result = None
            self.config(cursor="")
            self.log(traceback.format_exc(), clear=True)
            return
        self.config(cursor="")
        self.sheet_idx = 0
        self._update_stats()
        self.log(f"Nested in {time.time() - t0:.2f} s ({'contour' if p.nest_mode == 'contour' else 'bounding box'} mode).")
        self.fit_view(redraw=True)

    def _update_stats(self):
        r, p = self.result, self.cur_params
        sel = len(self.selected())
        placed = sum(len(s.placements) for s in r.sheets)
        unit = p.sheet_unit
        f = UNIT_TO_MM[unit]
        txt = (f"Sheet {r.sheet_w / f:g} x {r.sheet_h / f:g} {unit}  |  Sheets used {len(r.sheets)}  |  "
               f"Letters placed {placed} of {sel}")
        if r.too_big:
            txt += f"  |  {len(r.too_big)} too large"
        self.stats_var.set(txt)
        self.log("\n".join(self.load_log + r.log), clear=True)
        self.table.delete(*self.table.get_children())
        for s in r.sheets:
            names = ", ".join(str(pl.shape + 1) + (f"@{pl.angle:.0f}\u00b0" if pl.rotated else "") for pl in s.placements)
            self.table.insert("", "end", values=(f"Sheet {s.index + 1}", names, f"{s.utilisation * 100:.1f} %"))
        if r.sheets:
            self.table.insert("", "end", tags=("total",), values=("TOTAL", f"{placed} letters",
                              f"{sum(s.letter_area for s in r.sheets) / (len(r.sheets) * r.sheet_w * r.sheet_h) * 100:.1f} %"))
        if r.sheets:
            self.log("n@a\u00b0 = letter n rotated by a degrees (counter-clockwise).")

    def step_sheet(self, d: int):
        if not self.result or not self.result.sheets:
            return
        self.sheet_idx = (self.sheet_idx + d) % len(self.result.sheets)
        self.fit_view(redraw=True)

    # ------------------------------------------------------------------ view
    def on_show(self):
        if self._fit_needed:
            self.fit_view(redraw=True)
        else:
            self.redraw()                 # carried modules may have changed in Workspace 2

    def fit_view(self, redraw: bool = False):
        r = self.result
        if r is not None:
            self.view.fit((0, 0, r.sheet_w, r.sheet_h))
            self._fit_needed = False
        n = len(r.sheets) if r else 0
        self.sheet_var.set(f"Sheet {self.sheet_idx + 1} / {n}" if n else "Sheet - / -")
        if redraw:
            self.redraw()

    def _pan_begin(self, e):
        self.canvas.focus_set()
        self._pan = (e.x, e.y)

    def _pan_drag(self, e):
        if self._pan:
            self.view.pan_by(e.x - self._pan[0], e.y - self._pan[1])
            self._pan = (e.x, e.y)

    def _motion(self, e):
        if self.result:
            x, y = self.view.to_world(e.x, e.y)
            self.coord_var.set(f"x {x:,.1f} mm   y {y:,.1f} mm  (sheet origin = bottom-left)")

    def redraw(self):
        c = self.canvas
        c.delete("all")
        r = self.result
        if not r:
            return
        v = self.view
        W, H, m = r.sheet_w, r.sheet_h, r.margin
        c.create_rectangle(v.sx(0), v.sy(H), v.sx(W), v.sy(0), fill=SHEET_BG, outline="#222", width=2)
        if m > 0:
            c.create_rectangle(v.sx(m), v.sy(H - m), v.sx(W - m), v.sy(m), outline="#d06000", dash=(4, 3))
        if not r.sheets:
            c.create_text(v.sx(W / 2), v.sy(H / 2), text="No letters placed", fill="#888", font=("TkDefaultFont", 14))
            return
        sh = r.sheets[min(self.sheet_idx, len(r.sheets) - 1)]
        carry = self._carried()
        for pl in sh.placements:
            col = PALETTE[pl.shape % len(PALETTE)]
            g = pl.poly
            geoms = [g] if g.geom_type == "Polygon" else list(g.geoms)
            for part in geoms:
                c.create_polygon(v.flat(part.exterior.coords), fill=col, outline="#27364d", width=1)
                for h in part.interiors:
                    c.create_polygon(v.flat(h.coords), fill=HOLE_BG, outline="#27364d", width=1)
            if carry:
                self._draw_carried(pl, carry)
            if self.cur_params.show_labels:
                cp = g.representative_point()
                c.create_text(v.sx(cp.x), v.sy(cp.y),
                              text=f"L{pl.shape + 1}" + (f" @{pl.angle:.0f}\u00b0" if pl.rotated else ""),
                              fill="#27364d", font=("TkDefaultFont", 9, "bold"))

    # ------------------------------------------------------------------ Workspace-2 modules on the sheet
    def _carried(self):
        """(module layout, module params) of Workspace 2 when 'Carry modules' is on, else None."""
        if not self.cur_params.carry_modules:
            return None
        ws = getattr(self.host, "module_ws", None)
        if ws is None or ws.layout is None:
            return None
        return ws.layout, ws.cur_params

    def _draw_carried(self, pl, carry):
        """Modules + daisy-chain wiring of one letter, rotated / moved exactly like the letter."""
        ml, _mp = carry
        v, c = self.view, self.canvas
        for m in ml.modules:
            if m.shape == pl.shape:
                pts = [transform_point(pl, x, y) for x, y in m.corners()]
                c.create_polygon(v.flat(pts), fill="", outline="#0b6fb3", width=1)
        for ci, ch in enumerate(ml.chains):
            run: List = []
            runs = []
            for m in ch.modules:
                if m.shape == pl.shape:
                    run.append(m)
                elif run:
                    runs.append(run)
                    run = []
            if run:
                runs.append(run)
            for r_ in runs:
                if len(r_) > 1:
                    c.create_line(*v.flat([transform_point(pl, m.cx, m.cy) for m in r_]),
                                  fill="#1b9e77", width=1, arrow="last", arrowshape=(7, 8, 3))

    # ------------------------------------------------------------------ export
    def export_to(self, out) -> List[Path]:
        carry = self._carried()
        if carry:
            return export_nest_dxf(out, self.result, self.cur_params, carry[0], carry[1])
        return export_nest_dxf(out, self.result, self.cur_params)

    def export(self):
        if not self.result or not self.result.sheets:
            messagebox.showwarning(self.host.app_title, "Nothing nested yet - select letters and press Nest.")
            return
        src = self.host.src_path
        stem = (Path(src).stem if src else "letters") + "_nested"
        out = filedialog.asksaveasfilename(
            title="Export nested DXF (one file per sheet)", defaultextension=".dxf", initialfile=stem + ".dxf",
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

"""Main window: branded header + the three workspaces sharing one loaded DXF."""
from __future__ import annotations

import sys
import tempfile
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable, Optional, Tuple

from pixelgen import APP_AUTHOR, APP_NAME, APP_TITLE, __version__
from pixelgen.geometry_io import load_shapes
from pixelgen import dims
from ui_theme import apply_theme
from pixelgen.params import (MODULE_PRESETS, ModuleParams, NestParams, Params, load_settings,
                             save_settings)
from ui_layout import LayoutWorkspace
from ui_modules import ModuleWorkspace
from ui_nesting import NestWorkspace

LEDEDIT_HELP = """LedEdit import checklist (from the LedEdit-K manual)

1. In LedEdit click the DXF icon and pick the exported file.
2. Choose import mode "Fully accurate" - lines end exactly on circle
   centres and on the P# text base point.
3. After import LedEdit shows the number of lamps found.
   Compare it with the pixel count shown in Workspace 1.
4. Port text P1, P2 ... : on an 8-port controller P1-P8 are the
   ports of controller 1, P9 is port 1 of controller 2, and so on.
5. Circles drawn from CorelDRAW must be larger than 10 mm
   (CAD: larger than 1 mm).  For 9-10 mm modules set
   "DXF circle dia" on the Export tab to e.g. 10.5.
6. Keep 'Include letter outline' OFF unless you need it: outline
   curves are lines and may be mistaken for wiring.

Tip: border and fill on separate ports lets you run a steady/colour-
change outline and a video/animation fill at the same time.
Behaviour can differ between LedEdit versions - test one letter first.
"""

ABOUT = f"""{APP_TITLE}
Version {__version__}

Workspace 1 - Pixel LED Layout: border + fill pixels, ports, wiring,
   manual editing, LedEdit-ready DXF / CSV.
Workspace 2 - Module Placement & Count: lens modules inside letters,
   exact module / lens counts, DXF export.
Workspace 3 - Laser Sheet Nesting: letters onto sheets, DXF per sheet.

Built with Python, Tkinter, ezdxf, shapely and numpy.
(c) {APP_AUTHOR}
"""


UNIT_CHOICES = {"Auto": "auto", "mm": "mm", "inches": "inch", "ft": "foot", "cm": "cm", "m": "m"}


class MainWindow(tk.Tk):
    app_title = APP_TITLE

    def __init__(self, settings: Tuple[Params, ModuleParams, NestParams], path: Optional[str] = None,
                 on_save: Optional[Callable[[Tuple[Params, ModuleParams, NestParams]], None]] = None):
        super().__init__()
        apply_theme(self)
        self.on_save = on_save
        self.shapes = None
        self.src_path: Optional[str] = None
        self.smoke_code: Optional[int] = None
        self.title(APP_TITLE)
        self.geometry("1380x880")
        self.minsize(1050, 650)
        p, m, n = settings

        self._build_menu()
        head = ttk.Frame(self, padding=(10, 6))
        head.pack(side="top", fill="x")
        ttk.Label(head, text=APP_TITLE, font=("TkDefaultFont", 14, "bold"), foreground="#E2E8F0").pack(side="left")
        ttk.Label(head, text=f"v{__version__}   |   Pixel LED layout  -  Module placement & count  -  Laser nesting",
                  foreground="#667").pack(side="right")
        ttk.Separator(self, orient="horizontal").pack(side="top", fill="x")

        bar = ttk.Frame(self, padding=(10, 3))
        bar.pack(side="bottom", fill="x")
        ttk.Label(bar, text="DXF units").pack(side="left")
        self.unit_box = ttk.Combobox(bar, state="readonly", width=8, values=list(UNIT_CHOICES))
        self.unit_box.pack(side="left", padx=6)
        self.unit_box.bind("<<ComboboxSelected>>", lambda e: self.set_units())
        ttk.Button(bar, text="Letter sizes...", command=self.show_sizes).pack(side="right")
        self.size_label = ttk.Label(bar, text="No DXF loaded")
        self.size_label.pack(side="left", padx=8)
        self.warn_label = ttk.Label(bar, foreground="#E2E8F0")
        self.warn_label.pack(side="left")
        self.unit_box.set(next((k for k, v in UNIT_CHOICES.items() if v == p.input_units), p.input_units))

        self.nb = ttk.Notebook(self)
        self.nb.pack(side="top", fill="both", expand=True)
        self.layout_ws = LayoutWorkspace(self.nb, self, p)
        self.module_ws = ModuleWorkspace(self.nb, self, m)
        self.nest_ws = NestWorkspace(self.nb, self, n)
        self.workspaces = (self.layout_ws, self.module_ws, self.nest_ws)
        for ws in self.workspaces:
            self.nb.add(ws, text=f"  {ws.title}  ")
        self.nb.bind("<<NotebookTabChanged>>", lambda e: self.after_idle(self.current().on_show))

        self.bind("<F5>", lambda e: self.reload())
        self.bind("<Control-o>", lambda e: self.open_file())
        self.bind("<Control-e>", lambda e: self.current().export())
        for key in ("<Control-z>", "<Control-Z>"):
            self.bind(key, lambda e: self.undo())
        for key in ("<Control-y>", "<Control-Y>"):
            self.bind(key, lambda e: self.redo())
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        if path:
            self.after(150, lambda: self.open_file(path))

    # ------------------------------------------------------------------ menu
    def _build_menu(self):
        m = tk.Menu(self)
        fm = tk.Menu(m, tearoff=0)
        fm.add_command(label="Open DXF...   Ctrl+O", command=self.open_file)
        fm.add_command(label="Reload   F5", command=self.reload)
        fm.add_command(label="Export current workspace...   Ctrl+E", command=lambda: self.current().export())
        fm.add_separator()
        fm.add_command(label="Save settings...", command=self.save_settings_dialog)
        fm.add_command(label="Load settings...", command=self.load_settings_dialog)
        fm.add_separator()
        fm.add_command(label="Exit", command=self.on_close)
        m.add_cascade(label="File", menu=fm)
        em = tk.Menu(m, tearoff=0)
        em.add_command(label="Undo   Ctrl+Z", command=self.undo)
        em.add_command(label="Redo   Ctrl+Y", command=self.redo)
        m.add_cascade(label="Edit", menu=em)
        hm = tk.Menu(m, tearoff=0)
        hm.add_command(label="LedEdit import checklist", command=lambda: messagebox.showinfo(
            "LedEdit import checklist", LEDEDIT_HELP))
        hm.add_command(label=f"About {APP_NAME}", command=lambda: messagebox.showinfo(f"About {APP_NAME}", ABOUT))
        m.add_cascade(label="Help", menu=hm)
        self.config(menu=m)

    # ------------------------------------------------------------------ shared DXF
    def current(self):
        return self.nametowidget(self.nb.select())

    def open_file(self, path: Optional[str] = None):
        path = path or filedialog.askopenfilename(
            title="Open DXF", filetypes=[("DXF drawing", "*.dxf"), ("All files", "*.*")])
        if not path:
            return
        self.src_path = path
        self.reload(confirm=False)

    def _has_manual_edits(self) -> bool:
        return bool(self.layout_ws.ops or self.module_ws.ops)

    def reload(self, confirm: bool = True):
        if not self.src_path:
            return self.open_file()
        if confirm and self._has_manual_edits() and not messagebox.askyesno(
                APP_TITLE, "Reloading the DXF discards the manual edits in Workspaces 1 and 2.\n\nContinue?"):
            return
        p = self.layout_ws.collect_params() or Params()
        self.config(cursor="watch")
        self.update_idletasks()
        try:
            self.shapes = load_shapes(self.src_path, p.input_units, p.flatten_tol, p.join_tol)
        except Exception:
            self.config(cursor="")
            self.layout_ws.log("ERROR reading DXF:\n" + traceback.format_exc(), clear=True)
            return
        self.config(cursor="")
        if self.shapes.polys and dims.warning(self.shapes).endswith("30 m"):
            # generating a fill at this scale can freeze the app, so stop before the workspaces see it
            messagebox.showwarning(APP_TITLE, "This drawing is over 30 m in these units.\n"
                                   + dims.summary(self.shapes) + "\n\nPick another DXF unit in the status bar.")
            self.shapes = None
            for ws in self.workspaces:
                ws.set_shapes(None)
            self.update_sizes()
            return
        self.title(f"{APP_TITLE} - {Path(self.src_path).name}")
        for ws in self.workspaces:
            ws.set_shapes(self.shapes)
        self.current().on_show()
        self.update_sizes()

    def set_units(self):
        unit = UNIT_CHOICES[self.unit_box.get()]
        if self.src_path and self._has_manual_edits() and not messagebox.askyesno(
                APP_TITLE, "Changing units reloads the DXF and discards manual edits.\n\nContinue?"):
            return self.update_sizes()
        self.layout_ws.panel.set_value("input_units", unit)
        if self.src_path:
            self.reload(confirm=False)

    def update_sizes(self):
        unit = (self.layout_ws.collect_params() or self.layout_ws.cur_params).input_units
        self.unit_box.set(next((k for k, v in UNIT_CHOICES.items() if v == unit), unit))
        ok = bool(self.shapes and self.shapes.polys)
        self.size_label.config(text=dims.summary(self.shapes) if ok else "No closed shapes loaded")
        self.warn_label.config(text=dims.warning(self.shapes) if ok else "")

    def show_sizes(self):
        if not (self.shapes and self.shapes.polys):
            return messagebox.showinfo(APP_TITLE, "Open a DXF first.")
        win = tk.Toplevel(self)
        win.title("Letter sizes (left to right)")
        cols = ("#", "W mm", "H mm", "W in", "H in")
        tree = ttk.Treeview(win, columns=cols, show="headings", height=15)
        for c in cols:
            tree.heading(c, text=c)
            tree.column(c, width=80, anchor="e")
        for i, poly in enumerate(self.shapes.polys, 1):
            d = dims.size(poly.bounds)
            tree.insert("", "end", values=(i, f"{d['w_mm']:.0f}", f"{d['h_mm']:.0f}",
                                           f"{d['w_in']:.1f}", f"{d['h_in']:.1f}"))
        tree.pack(fill="both", expand=True)

    # ------------------------------------------------------------------ edit routing
    def undo(self):
        fn = getattr(self.current(), "undo", None)
        if fn:
            fn()

    def redo(self):
        fn = getattr(self.current(), "redo", None)
        if fn:
            fn()

    # ------------------------------------------------------------------ settings
    def current_settings(self) -> Tuple[Params, ModuleParams, NestParams]:
        return (self.layout_ws.collect_params() or self.layout_ws.cur_params,
                self.module_ws.collect_params() or self.module_ws.cur_params,
                self.nest_ws.collect_params() or self.nest_ws.cur_params)

    def remember_settings(self):
        if self.on_save:
            self.on_save(self.current_settings())

    def save_settings_dialog(self):
        f = filedialog.asksaveasfilename(defaultextension=".json", filetypes=[("Settings", "*.json")],
                                         initialfile="pixel_led_module_simulator_settings.json")
        if f:
            save_settings(f, *self.current_settings())

    def load_settings_dialog(self):
        f = filedialog.askopenfilename(filetypes=[("Settings", "*.json")])
        if not f:
            return
        p, m, n = load_settings(f)
        self.layout_ws.set_params(p)
        self.module_ws.set_params(m)
        self.nest_ws.set_params(n)
        for ws in self.workspaces:
            if ws.shapes:
                (ws.nest if ws is self.nest_ws else ws.regenerate)()

    def on_close(self):
        self.remember_settings()
        self.destroy()

    # ------------------------------------------------------------------ smoke test (build verification)
    def run_smoke(self, sample: str, outdir: Optional[str] = None) -> int:
        """Drives all three workspaces without dialogs; exit code 0 = everything worked."""
        out = Path(outdir or tempfile.mkdtemp(prefix="pixel_sim_smoke_"))
        out.mkdir(parents=True, exist_ok=True)
        report = out / "smoke_result.txt"
        try:
            self.src_path = sample
            self.reload(confirm=False)
            lw, mw, nw = self.layout_ws, self.module_ws, self.nest_ws

            class Key:                                               # minimal stand-in for a Tk key event
                def __init__(self, keysym, state=0):
                    self.keysym, self.state = keysym, state

            # ---- Workspace 1
            assert lw.layout and lw.layout.stats["total"] > 0, "W1: no layout"
            t0 = lw.layout.stats["total"]
            lw.edit_add(300, 200, "inner")
            assert lw.layout.stats["total"] == t0 + 1, "W1: add"
            q = lw.layout.pixels[5]
            lw.edit_move(q, q.x + 4, q.y + 2)
            lw.edit_delete(lw.layout.pixels[9])
            assert lw.layout.stats["total"] == t0, "W1: delete"
            for _ in range(3):
                lw.undo()
            assert lw.layout.stats["total"] == t0 and not lw.ops, "W1: undo"
            lw.redo()
            lw.reset_manual()
            assert not lw.ops, "W1: reset"
            lw.undo()
            assert len(lw.ops) == 1, "W1: undo reset"
            lw.reset_manual()
            lw.panel.set_value("outer_target", 700)
            lw.regenerate()
            assert abs(lw.layout.stats["outer"] - 700) <= 3, "W1: target count"
            lw.panel.set_value("outer_target", 0)
            lw.regenerate()

            # module count control: trim, grow, capacity flag, sync with the spin box, back to auto
            auto_total = lw.layout.stats["total"]
            for want in (auto_total - 40, auto_total + 60):
                lw.panel.set_value("module_count", want)
                lw.regenerate()
                assert lw.layout.stats["total"] == want, f"W1: module count {want}"
            lw.panel.set_value("module_count", 50000)
            lw.regenerate()
            assert lw.layout.stats["count"]["capacity"] is not None and lw.layout.stats["total"] < 50000, "W1: capacity"
            lw._count_auto()
            assert lw.layout.stats["total"] == auto_total, "W1: back to auto-fill"
            lw.count_var.set(str(auto_total - 7))
            lw._count_apply()
            assert lw.layout.stats["total"] == auto_total - 7 and lw.count_var.get() == str(auto_total - 7), "W1: count box"
            lw.edit_delete(lw.layout.pixels[1])                       # manual edit + control stay consistent
            lw.count_var.set(str(auto_total - 20))
            lw._count_apply()
            assert lw.layout.stats["total"] == auto_total - 20, "W1: count with manual edits"
            lw.auto_arrange()
            assert lw.layout.stats["total"] == auto_total and not lw.ops, "W1: auto-arrange"

            # selection, arrow-key nudge (merged into one undo step), flip chain, live conflicts
            q = lw.layout.pixels[30]
            lw.edit_move(q, q.x + 2, q.y)
            x_after_move = lw.selected_pixel().x
            for _ in range(3):
                lw._key_nudge(Key("Right"))
            lw._key_nudge(Key("Up", 0x0001))                         # Shift = 0.1 mm
            sel = lw.selected_pixel()
            assert abs(sel.x - (x_after_move + 3)) < 1e-6 and len(lw.ops) == 1, "W1: nudge"
            lw.undo()
            assert not lw.ops and lw.layout.stats["total"] == auto_total, "W1: nudge undo"
            lw.redo()
            lw.edit_move(lw.layout.pixels[40], lw.layout.pixels[41].x + 2, lw.layout.pixels[41].y)
            assert lw._conflicts[0], "W1: conflict indicator"
            lw.reset_manual()
            c0 = lw.layout.chains[0]
            first = (c0.pixels[0].x, c0.pixels[0].y)
            lw.edit_flip(c0.pixels[5])
            assert (lw.layout.chains[0].pixels[-1].x, lw.layout.chains[0].pixels[-1].y) == first, "W1: flip chain"
            lw.reset_manual()
            lw.export_to(out / "w1_ledit.dxf")

            # ---- Workspace 2
            for name, v in MODULE_PRESETS.items():
                if not v:
                    continue
                mw.panel.vars["preset"].set(name)
                mw.regenerate()
                st = mw.layout.stats
                assert st["modules"] > 0 and st["lenses"] == st["modules"] * v[2], f"W2: counts {name}"
            m0 = mw.layout.stats["modules"]
            mw.edit_add(150, 250, "H")
            assert mw.layout.stats["modules"] == m0 + 1, "W2: add"
            mw.edit_rotate(mw.layout.modules[3])
            mw.edit_move(mw.layout.modules[4], mw.layout.modules[4].cx + 3, mw.layout.modules[4].cy)
            mw.edit_delete(mw.layout.modules[0])
            assert mw.layout.stats["modules"] == m0, "W2: delete"
            for _ in range(4):
                mw.undo()
            assert mw.layout.stats["modules"] == m0 and not mw.ops, "W2: undo"
            mw.redo()
            mw.reset_manual()
            mw.panel.set_value("filled", False)

            # free angle, best angle, rotate / flip / mirror, lens pieces, nudge, wiring edits
            mw.panel.set_value("orientation", "angle")
            mw.panel.set_value("angle", 30.0)
            mw.regenerate()
            assert mw.layout.stats["modules"] > 0 and any(abs(m.angle - 30.0) < 1e-6 for m in mw.layout.modules), "W2: free angle"
            mw.panel.set_value("orientation", "best")
            mw.panel.set_value("angle_step", 45.0)
            mw.regenerate()
            assert mw.layout.stats["flagged"] == 0, "W2: best angle"
            mw.panel.set_value("orientation", "auto")
            mw.regenerate()
            mods = mw.layout.modules
            target = mods[6]
            mw.edit_set_angle(target, 37.0)
            assert abs(mw.selected_module().angle - 37.0) < 1e-6, "W2: set angle"
            mw.edit_turn(mw.selected_module(), 15.0)
            mw.edit_flip(mw.selected_module())
            mw.edit_mirror(mw.selected_module())
            sm = mw.selected_module()
            assert abs(sm.angle - ((37 + 15 + 180) % 360)) < 1e-6 and sm.mirror, "W2: turn / flip / mirror"
            mw.edit_lens(sm, 1, 0.0, 2.5)
            assert mw.selected_module().lens_off.get(1) == (0.0, 2.5) and not mw.selected_module().lens_flags, "W2: lens piece"
            mw.edit_lens_nudge(mw.selected_module(), 1, 1.0, 0.0)
            mw.edit_lens(mw.selected_module(), 1, -mw.selected_module().w / 3, 0.0)
            assert mw.layout.stats["lens_flagged"] >= 2, "W2: lens overlap flag"
            mw.edit_lens_reset(mw.selected_module())
            assert not mw.selected_module().lens_off and mw.layout.stats["lens_flagged"] == 0, "W2: lens reset"
            n_ops = len(mw.ops)
            mw._key_nudge(Key("Left"))
            mw._key_nudge(Key("Left"))
            assert len(mw.ops) == n_ops + 1, "W2: nudge merges into one step"
            chain0 = mw.layout.chains[0].modules
            mw.edit_wire(chain0[5])
            assert (mw.layout.chains[0].modules[0].cx, mw.layout.chains[0].modules[0].cy) == (chain0[5].cx, chain0[5].cy), "W2: wire order"
            mw.edit_wire_rev(mw.layout.chains[0].modules[0])
            mw.auto_wire()
            assert mw.layout.chains[0].modules[0].seq == 1
            mw.panel.set_value("wiring", "serpentine")
            mw._counts_changed()
            assert mw.layout.stats["wiring"]["chains"] > 0, "W2: serpentine wiring"
            mw.panel.set_value("wiring", "shortest")
            mw._counts_changed()
            mw.auto_arrange()
            assert not mw.ops, "W2: auto-arrange"
            mw.edit_add(150, 250, "A", angle=22.0)
            assert abs(mw.layout.modules[-1].angle - 22.0) < 1e-6, "W2: add at angle"
            mw.reset_manual()
            mw.export_to(out / "w2_modules.dxf")
            import ezdxf
            layers = {e.dxf.layer for e in ezdxf.readfile(out / "w2_modules.dxf").modelspace()}
            assert {"MODULES", "MODULE_WIRING", "MODULE_WIRING_ARROWS", "MODULE_DIRECTION"} <= layers, "W2: wiring layers"

            # ---- Workspace 3
            nw.nest()
            assert nw.result and nw.result.sheets, "W3: nest"
            n_all = len(nw.selected())
            nw.clear_all()
            assert not nw.selected(), "W3: clear all"
            nw.select_all()
            assert len(nw.selected()) == n_all, "W3: select all"
            nw.panel.set_value("sheet_unit", "mm")
            nw.nest()
            nw.export_to(out / "w3_nested.dxf")

            # contour (free-angle) nesting + modules carried along with the letters
            nw.panel.set_value("sheet_preset", "4 x 8 ft")
            nw.panel.set_value("nest_mode", "contour")
            nw.panel.set_value("angle_step", 30.0)
            nw.panel.set_value("carry_modules", True)
            nw.nest()
            assert nw.result.mode == "contour" and nw.result.sheets and not nw.result.too_big, "W3: contour nesting"
            assert nw._carried() is not None, "W3: carry modules"
            nw.redraw()
            nw.export_to(out / "w3_contour.dxf")
            layers = {e.dxf.layer for e in ezdxf.readfile(out / "w3_contour.dxf").modelspace()}
            assert {"CUT_OUTER", "MODULES", "MODULE_WIRING"} <= layers, "W3: carried layers"

            # ---- every tab renders
            for ws in self.workspaces:
                self.nb.select(ws)
                self.update()
                ws.on_show()
                ws.redraw()
                self.update()
            report.write_text("OK\n" + "\n".join(sorted(f.name for f in out.iterdir())), encoding="utf-8")
            return 0
        except Exception:
            report.write_text("FAILED\n" + traceback.format_exc(), encoding="utf-8")
            print(traceback.format_exc(), file=sys.stderr)
            return 1

"""Shared Tk helpers for the three workspaces (field builder incl. angle slider, canvas view,
arrow-key nudge helper, log + table widgets).

Only imports tkinter + the parameter spec; never imports app.py or the other ui_* modules,
so there are no circular imports.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from pixelgen.params import Field

# ----------------------------------------------------------------------------- colours
OUTER_FILL, OUTER_EDGE, OUTER_WIRE = "#ff9c9c", "#b30000", "#e0a000"
INNER_FILL, INNER_EDGE, INNER_WIRE = "#a8caff", "#0b3d91", "#2a9d3b"
SHAPE_FILL, SHAPE_EDGE, CANVAS_BG = "#eef1f5", "#7b8494", "#ffffff"
LETTER_ID = "#9aa3b2"


class Tip:
    """Tiny hover tooltip."""

    def __init__(self, widget, text: str):
        self.w, self.text, self.tw = widget, text, None
        widget.bind("<Enter>", self.show, add="+")
        widget.bind("<Leave>", self.hide, add="+")

    def show(self, _e=None):
        if self.tw or not self.text:
            return
        x, y = self.w.winfo_rootx() + 20, self.w.winfo_rooty() + self.w.winfo_height() + 4
        self.tw = tk.Toplevel(self.w)
        self.tw.wm_overrideredirect(True)
        self.tw.wm_geometry(f"+{x}+{y}")
        tk.Label(self.tw, text=self.text, justify="left", background="#ffffe0", relief="solid",
                 borderwidth=1, wraplength=320, padx=4, pady=2).pack()

    def hide(self, _e=None):
        if self.tw:
            self.tw.destroy()
            self.tw = None


class FieldPanel:
    """Builds labelled widgets from Field specs and converts them to / from a params dataclass."""

    def __init__(self, fields: Sequence[Field], cls, on_change: Optional[Callable[[str], None]] = None):
        self.fields = list(fields)
        self.cls = cls
        self.on_change = on_change
        self.vars: Dict[str, tk.Variable] = {}
        self.widgets: Dict[str, tk.Widget] = {}
        self._c2v: Dict[str, Dict[str, str]] = {}
        self._v2c: Dict[str, Dict[str, str]] = {}
        self.loading = False

    # ---- construction ----
    def _add_angle(self, parent, row: int, f: Field, var: tk.StringVar):
        """Spinbox + 0-360 slider + quick buttons (0 / 15 / 45 / 90 / 180) bound to one variable."""
        ttk.Label(parent, text=f.label).grid(row=row, column=0, sticky="nw", pady=2, padx=(0, 6))
        box = ttk.Frame(parent)
        box.grid(row=row, column=1, sticky="ew", pady=2)
        box.columnconfigure(1, weight=1)
        spin = ttk.Spinbox(box, textvariable=var, from_=0, to=360, increment=1, width=6)
        spin.grid(row=0, column=0, sticky="w")
        scale = ttk.Scale(box, from_=0, to=360, orient="horizontal")
        scale.grid(row=0, column=1, sticky="ew", padx=(6, 0))
        quick = ttk.Frame(box)
        quick.grid(row=1, column=0, columnspan=2, sticky="w", pady=(2, 0))
        for a in (0, 15, 45, 90, 180):
            ttk.Button(quick, text=f"{a}\u00b0", width=4, command=lambda a=a: var.set(str(a))).pack(side="left", padx=1)
        busy = {"v": False}

        def from_scale(v):
            if busy["v"]:
                return
            busy["v"] = True
            try:
                var.set(str(int(round(float(v))) % 361))
            finally:
                busy["v"] = False

        def from_var(*_):
            if busy["v"]:
                return
            try:
                val = float(var.get())
            except ValueError:
                return
            busy["v"] = True
            try:
                scale.set(min(max(val, 0.0), 360.0))
            finally:
                busy["v"] = False

        scale.configure(command=from_scale)
        var.trace_add("write", from_var)
        return spin

    def add(self, parent, row: int, f: Field):
        if f.kind == "angle":
            var = tk.StringVar()
            w = self._add_angle(parent, row, f, var)
            if f.tip:
                Tip(w, f.tip)
            self.vars[f.name] = var
            self.widgets[f.name] = w
            var.trace_add("write", lambda *_a, n=f.name: self._changed(n))
            return w
        if f.kind == "bool":
            var = tk.BooleanVar()
            w = ttk.Checkbutton(parent, text=f.label, variable=var)
            w.grid(row=row, column=0, columnspan=2, sticky="w", pady=2)
        else:
            var = tk.StringVar()
            ttk.Label(parent, text=f.label).grid(row=row, column=0, sticky="w", pady=2, padx=(0, 6))
            if f.kind == "choice":
                self._c2v[f.name] = {c[1]: c[0] for c in f.choices}
                self._v2c[f.name] = {c[0]: c[1] for c in f.choices}
                w = ttk.Combobox(parent, textvariable=var, values=[c[1] for c in f.choices],
                                 state="readonly", width=24)
            elif f.choices:                               # float with suggestions (e.g. module size)
                w = ttk.Combobox(parent, textvariable=var, values=[str(c) for c in f.choices], width=10)
            else:
                hi = f.hi if f.hi is not None else 1e6
                step = 0.01 if hi <= 2 else (0.5 if hi <= 60 else 1)
                if f.kind == "int":
                    step = 1
                w = ttk.Spinbox(parent, textvariable=var, from_=f.lo if f.lo is not None else -1e6,
                                to=hi, increment=step, width=10)
            w.grid(row=row, column=1, sticky="ew", pady=2)
        if f.tip:
            Tip(w, f.tip)
        self.vars[f.name] = var
        self.widgets[f.name] = w
        var.trace_add("write", lambda *_a, n=f.name: self._changed(n))
        return w

    def _changed(self, name: str):
        if not self.loading and self.on_change:
            self.on_change(name)

    # ---- values ----
    def set_value(self, name: str, value) -> None:
        f = next(x for x in self.fields if x.name == name)
        if f.kind == "bool":
            self.vars[name].set(bool(value))
        elif f.kind == "choice":
            lab = self._v2c[name].get(value)
            self.vars[name].set(lab if lab is not None else next(iter(self._v2c[name].values())))
        else:
            self.vars[name].set(f"{value:g}" if isinstance(value, float) else str(value))

    def get_value(self, name: str):
        """One field converted to its python value (choice -> value); None if the text is invalid."""
        f = next(x for x in self.fields if x.name == name)
        try:
            v = self.vars[name].get()
            if f.kind == "bool":
                return bool(v)
            if f.kind == "choice":
                return self._c2v[name].get(v)
            return int(float(v)) if f.kind == "int" else float(v)
        except (ValueError, tk.TclError):
            return None

    def set(self, obj) -> None:
        """Loads every widget from a params object without firing on_change."""
        self.loading = True
        try:
            for f in self.fields:
                self.set_value(f.name, getattr(obj, f.name))
        finally:
            self.loading = False

    def collect(self):
        """Params object from the widgets, or None while a field holds invalid text."""
        d = {}
        try:
            for f in self.fields:
                v = self.vars[f.name].get()
                if f.kind == "bool":
                    d[f.name] = bool(v)
                elif f.kind == "choice":
                    d[f.name] = self._c2v[f.name][v]
                elif f.kind == "int":
                    d[f.name] = int(float(v))
                else:
                    d[f.name] = float(v)
        except (ValueError, KeyError, tk.TclError):
            return None
        return self.cls.from_dict(d)


def arrow_nudge(event, base: float = 1.0):
    """(dx, dy) in world units for an arrow-key event, or None for other keys.
    Plain = base, Shift = base / 10 (fine), Control = base x 10 (coarse).  y is up (world)."""
    d = {"Left": (-1.0, 0.0), "Right": (1.0, 0.0), "Up": (0.0, 1.0), "Down": (0.0, -1.0)}.get(event.keysym)
    if d is None:
        return None
    step = base
    if event.state & 0x0001:          # Shift
        step = base / 10.0
    elif event.state & 0x0004:        # Control
        step = base * 10.0
    return d[0] * step, d[1] * step


class CanvasView:
    """World (mm, y up) <-> canvas pixel transform with wheel zoom and middle-button pan."""

    def __init__(self, canvas: tk.Canvas, redraw: Callable[[], None]):
        self.c = canvas
        self.redraw = redraw
        self.k, self.ox, self.oy = 1.0, 0.0, 0.0
        self._pan: Optional[Tuple[int, int]] = None
        canvas.bind("<MouseWheel>", lambda e: self.zoom_at(e.x, e.y, 1.2 ** (e.delta / 120.0)), add="+")
        canvas.bind("<Button-4>", lambda e: self.zoom_at(e.x, e.y, 1.2), add="+")
        canvas.bind("<Button-5>", lambda e: self.zoom_at(e.x, e.y, 1 / 1.2), add="+")
        canvas.bind("<ButtonPress-2>", self.pan_start, add="+")
        canvas.bind("<B2-Motion>", self.pan_move, add="+")

    def sx(self, x: float) -> float:
        return x * self.k + self.ox

    def sy(self, y: float) -> float:
        return self.oy - y * self.k

    def flat(self, coords: Iterable[Tuple[float, float]]) -> List[float]:
        out: List[float] = []
        for x, y in coords:
            out.append(x * self.k + self.ox)
            out.append(self.oy - y * self.k)
        return out

    def to_world(self, sx: float, sy: float) -> Tuple[float, float]:
        return (sx - self.ox) / self.k, -(sy - self.oy) / self.k

    def fit(self, bounds: Tuple[float, float, float, float], fill: float = 0.92) -> None:
        self.c.update_idletasks()
        W, H = max(self.c.winfo_width(), 50), max(self.c.winfo_height(), 50)
        x0, y0, x1, y1 = bounds
        bw, bh = max(x1 - x0, 1e-6), max(y1 - y0, 1e-6)
        self.k = fill * min(W / bw, H / bh)
        self.ox = W / 2 - (x0 + x1) / 2 * self.k
        self.oy = H / 2 + (y0 + y1) / 2 * self.k

    def zoom_at(self, sx: float, sy: float, f: float) -> None:
        wx, wy = self.to_world(sx, sy)
        self.k = min(max(self.k * f, 1e-4), 1e3)
        self.ox = sx - wx * self.k
        self.oy = sy + wy * self.k
        self.redraw()

    def pan_by(self, dx: float, dy: float) -> None:
        self.ox += dx
        self.oy += dy
        self.c.move("all", dx, dy)

    def pan_start(self, e) -> None:
        self._pan = (e.x, e.y)

    def pan_move(self, e) -> None:
        if self._pan:
            self.pan_by(e.x - self._pan[0], e.y - self._pan[1])
            self._pan = (e.x, e.y)


def make_log(parent, height: int = 6):
    """Read-only text box with scrollbar; returns (frame, append_function)."""
    fr = ttk.Frame(parent)
    box = tk.Text(fr, height=height, wrap="word", state="disabled", background="#fafafa")
    sb = ttk.Scrollbar(fr, command=box.yview)
    box.configure(yscrollcommand=sb.set)
    sb.pack(side="right", fill="y")
    box.pack(side="left", fill="both", expand=True)

    def append(msg: str, clear: bool = False) -> None:
        box.configure(state="normal")
        if clear:
            box.delete("1.0", "end")
        box.insert("end", msg + "\n")
        box.see("end")
        box.configure(state="disabled")

    return fr, append


def make_table(parent, columns: Sequence[Tuple[str, str, int]], height: int = 6):
    """Treeview with vertical scrollbar. columns = [(id, heading, width), ...]."""
    fr = ttk.Frame(parent)
    tv = ttk.Treeview(fr, columns=[c[0] for c in columns], show="headings", height=height)
    for cid, head, width in columns:
        tv.heading(cid, text=head)
        tv.column(cid, width=width, anchor="center", stretch=True)
    sb = ttk.Scrollbar(fr, command=tv.yview)
    tv.configure(yscrollcommand=sb.set)
    sb.pack(side="right", fill="y")
    tv.pack(side="left", fill="both", expand=True)
    tv.tag_configure("total", font=("TkDefaultFont", 9, "bold"), background="#e8eefc")
    return fr, tv

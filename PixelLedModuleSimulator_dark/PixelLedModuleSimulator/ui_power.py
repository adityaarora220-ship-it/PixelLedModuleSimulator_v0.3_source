"""Live power summary for Workspace 2."""
import math
import tkinter as tk
from tkinter import ttk

RATINGS = (60, 100, 150, 200, 350, 400)     # common PSU sizes in watts
HEADROOM = 0.20                             # PSU load stays at or below 80 %


def psu(modules, watt, volts):
    total = modules * watt
    need = total / (1 - HEADROOM)
    rating = next((r for r in RATINGS if r >= need - 1e-9), RATINGS[-1])
    count = math.ceil(need / rating - 1e-9) if total else 0
    return total, total / volts, need, rating, count


class PowerBar(ttk.Frame):
    def __init__(self, master):
        super().__init__(master)
        self.modules = 0
        self.watt, self.volts, self.out = tk.StringVar(value="1.5"), tk.StringVar(value="12"), tk.StringVar()
        ttk.Label(self, text="Module wattage (W)").pack(side="left")
        ttk.Entry(self, textvariable=self.watt, width=6).pack(side="left", padx=4)
        ttk.Label(self, text="DC volts").pack(side="left")
        ttk.Combobox(self, textvariable=self.volts, values=("12", "24", "5"), width=4).pack(side="left", padx=4)
        ttk.Label(self, textvariable=self.out).pack(side="left", padx=8)
        for var in (self.watt, self.volts):
            var.trace_add("write", lambda *_: self.show())
        self.show()

    def show(self, modules=None):
        if modules is not None:
            self.modules = modules
        try:
            watt, volts = float(self.watt.get()), float(self.volts.get())
            if not (0 < watt < 1000 and 0 < volts < 1000):
                raise ValueError
        except ValueError:
            return self.out.set("Enter a positive wattage and voltage")
        total, amps, need, rating, count = psu(self.modules, watt, volts)
        self.out.set(f"Total {total:.1f} W ({amps:.1f} A)  |  Need {need:.0f} W with 20% headroom  |  "
                     + (f"PSU: {count} x {volts:g} V {rating} W" if count else "PSU: none"))

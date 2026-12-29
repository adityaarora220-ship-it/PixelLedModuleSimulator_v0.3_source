"""Placement bar for Workspace 1. It only drives existing Params fields."""
import tkinter as tk
from tkinter import ttk


class PlacementBar(ttk.Frame):
    def __init__(self, master, ws):
        super().__init__(master, padding=(6, 2))
        self.ws = ws
        self.mode = tk.StringVar(value="separate")
        for c, (text, v) in enumerate((("Combined", "combined"), ("Outer & Inner", "separate"))):
            ttk.Radiobutton(self, text=text, value=v, variable=self.mode,
                            command=self._set_mode).grid(row=0, column=c, sticky="w", padx=4)
        self.cols = {}
        for c, z in enumerate(("outer", "inner")):
            box = ttk.LabelFrame(self, text=z.title(), padding=4)
            box.grid(row=1, column=c, sticky="nw", padx=4)
            how, num, gap = tk.StringVar(value="manual"), tk.StringVar(), tk.StringVar()
            ttk.Label(box, text="Number of modules").grid(row=0, column=0, sticky="w")
            n = ttk.Entry(box, textvariable=num, width=8)
            n.grid(row=0, column=1, padx=4)
            ttk.Label(box, text="Spacing (mm)").grid(row=1, column=0, sticky="w")
            g = ttk.Entry(box, textvariable=gap, width=8)
            g.grid(row=1, column=1, padx=4)
            for col, (text, v) in enumerate((("Auto", "auto"), ("Manual", "manual")), 2):
                ttk.Radiobutton(box, text=text, value=v, variable=how,
                                command=lambda z=z: self._toggle(z)).grid(row=1, column=col)
            for entry, kind in ((n, "target"), (g, "pitch")):
                for event in ("<Return>", "<FocusOut>"):
                    entry.bind(event, lambda _e, z=z, k=kind: self._commit(z, k))
            self.cols[z] = {"box": box, "how": how, "target": num, "pitch": gap, "gap_entry": g, "shown": {}}
        self.counts, self.info = {}, {}
        self.ports, self.hint = tk.StringVar(), tk.StringVar()
        row = ttk.Frame(self)
        row.grid(row=2, column=0, columnspan=2, sticky="w")
        for text, v in (("Single port (P1, max 1024)", "single"), ("Dual port (P1 border, P2 fill, max 512)", "dual")):
            ttk.Radiobutton(row, text=text, value=v, variable=self.ports,
                            command=self._set_ports).pack(side="left", padx=4)
        ttk.Label(row, textvariable=self.hint).pack(side="left", padx=8)

    def _push(self, new):
        """Write only real changes, so a refresh can never trigger another one."""
        p = self.ws.collect_params() or self.ws.cur_params
        changed = {k: v for k, v in new.items() if getattr(p, k) != v}
        if changed:
            for k, v in dict(changed, module_count=0).items():
                self.ws.panel.set_value(k, v)
            self.ws._on_change(next(iter(changed)))

    def _set_ports(self):
        single = self.ports.get() == "single"
        self._push({"wiring": "linked" if single else "separate", "linked_order": "outer_first",
                    "chain_scope": "sign", "max_per_port": 1024 if single else 512,
                    "outer_first_port": 1, "inner_first_port": 0})

    def _set_mode(self):
        self._push({"outer_enabled": self.mode.get() != "combined", "inner_enabled": True})

    def _commit(self, z, kind):
        col = self.cols[z]
        text = col[kind].get().strip()
        if text == col["shown"].get(kind):
            return                                   # user did not edit this box
        try:
            x = float(text)
        except ValueError:
            return
        if x <= 0:
            return
        col["shown"][kind] = text
        if kind == "target":
            self._push({z + "_target": max(1, int(x))})
        else:
            self._push({z + "_pitch": x, z + "_target": 0})

    def _toggle(self, z):
        """Auto holds the current count; Manual holds the current spacing."""
        if self.cols[z]["how"].get() == "auto":
            if self.counts.get(z):
                self._push({z + "_target": self.counts[z]})
        else:
            pitch = self.info.get(z[0] + "_pitch")
            self._push(dict({z + "_target": 0}, **({z + "_pitch": round(pitch, 1)} if pitch else {})))

    def show(self, p, total_by_zone, info):
        combined = not p.outer_enabled
        self.mode.set("combined" if combined else "separate")
        self.counts, self.info = total_by_zone, info
        for z, col in self.cols.items():
            if combined and z == "outer":
                col["box"].grid_remove()
                continue
            col["box"].grid()
            col["box"].config(text="Combined fill" if combined else z.title())
            target = getattr(p, z + "_target")
            col["how"].set("auto" if target else "manual")
            pitch = info.get(z[0] + "_pitch") or getattr(p, z + "_pitch")
            values = {"target": str(target or total_by_zone[z]),
                      "pitch": f"{pitch:.1f}" if target else f"{getattr(p, z + '_pitch'):g}"}
            if target and total_by_zone[z] != target:
                col["box"].config(text=f"{col['box'].cget('text')} (placed {total_by_zone[z]})")
            for k, v in values.items():
                col[k].set(v)
                col["shown"][k] = v
            col["gap_entry"].state(["readonly" if target else "!readonly"])

#!/usr/bin/env python3
"""Pixel LED Module Simulator by Aditya Arora.

GUI:        python app.py [file.dxf]
CLI:        python app.py file.dxf --out result.dxf [--preset my.json] [--set module_dia=10 --set inner_pitch=50]
Build test: python app.py --smoke-test [file.dxf] [--smoke-dir DIR]
            (opens the GUI, drives all three workspaces, writes smoke_result.txt, exits 0 on success)

Layout of the project (imports only ever point downwards, so there are no cycles):
    app.py                     entry point, settings file, CLI
      ui_main.py               main window (tabs, menu, shared DXF)
        ui_layout.py           Workspace 1  Pixel LED layout
        ui_modules.py          Workspace 2  Module placement & count
        ui_nesting.py          Workspace 3  Laser sheet nesting
          ui_shared.py         field builder, canvas view, tables
    pixelgen/                  engine (no Tk): params, geometry_io, layout, modules, nesting, dxf_export
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Optional, Tuple

from pixelgen import APP_TITLE
from pixelgen.dxf_export import export_all
from pixelgen.geometry_io import load_shapes
from pixelgen.layout import generate
from pixelgen.params import ModuleParams, NestParams, Params, load_settings, save_settings

SETTINGS_DIR = Path(os.environ.get("APPDATA") or Path.home()) / "PixelLedTool"
SETTINGS_FILE = SETTINGS_DIR / "settings.json"
Settings = Tuple[Params, ModuleParams, NestParams]


# --------------------------------------------------------------------------- settings
def default_settings() -> Settings:
    return Params(), ModuleParams(), NestParams()


def load_settings_safe(path) -> Settings:
    if path:
        try:
            return load_settings(path)           # combined file, or a flat Workspace-1 preset
        except Exception:
            pass
    return default_settings()


def load_last_settings() -> Settings:
    if SETTINGS_FILE.exists():
        return load_settings_safe(SETTINGS_FILE)
    return default_settings()


def save_last_settings(settings: Settings) -> None:
    try:
        SETTINGS_DIR.mkdir(parents=True, exist_ok=True)
        save_settings(SETTINGS_FILE, *settings)
    except Exception:
        pass


def load_last_params() -> Params:                # kept for backwards compatibility
    return load_last_settings()[0]


def save_last_params(p: Params) -> None:         # kept for backwards compatibility
    _p, m, n = load_last_settings()
    save_last_settings((p, m, n))


# --------------------------------------------------------------------------- GUI
def run_gui(settings: Settings, path: Optional[str], smoke: bool = False,
            smoke_dir: Optional[str] = None) -> int:
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    from ui_main import MainWindow               # imported late: Tk is not needed for the CLI

    win = MainWindow(settings, None if smoke else path, on_save=None if smoke else save_last_settings)
    if smoke:
        sample = path or str(Path(__file__).resolve().parent / "samples" / "sample_letters.dxf")

        def _run():
            win.smoke_code = win.run_smoke(sample, smoke_dir)
            win.destroy()
        win.after(300, _run)
    win.mainloop()
    return win.smoke_code if smoke and win.smoke_code is not None else (1 if smoke else 0)


# --------------------------------------------------------------------------- CLI
def run_cli(args, params: Params) -> int:
    ss = load_shapes(args.dxf, params.input_units, params.flatten_tol, params.join_tol)
    for line in ss.log:
        print(line)
    if not ss.polys:
        return 2
    lay = generate(ss.polys, params)
    for line in lay.log:
        print(line)
    files = export_all(args.out, lay, params)
    st = lay.stats
    print(f"Border {st['outer']} | Fill {st['inner']} | Total {st['total']} | ports {st['ports']}")
    for f in files:
        print("wrote", f)
    return 0


def main(argv=None) -> int:
    # windowed PyInstaller builds have no console streams
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")

    ap = argparse.ArgumentParser(description=APP_TITLE)
    ap.add_argument("dxf", nargs="?", help="DXF with closed letter outlines")
    ap.add_argument("--out", help="headless mode: base name of the LedEdit DXF to write (Workspace 1)")
    ap.add_argument("--preset", help="JSON preset / settings file to start from")
    ap.add_argument("--set", action="append", default=[], metavar="KEY=VALUE",
                    help="override a Workspace-1 parameter (repeatable), e.g. --set module_dia=10")
    ap.add_argument("--smoke-test", action="store_true", help="drive all workspaces once and exit (build check)")
    ap.add_argument("--smoke-dir", help="folder for the smoke-test output files")
    args = ap.parse_args(argv)

    if args.smoke_test:
        return run_gui(load_settings_safe(args.preset), args.dxf, smoke=True, smoke_dir=args.smoke_dir)

    if args.preset:
        settings = load_settings_safe(args.preset)
    elif args.out:
        settings = default_settings()            # headless runs are reproducible
    else:
        settings = load_last_settings()
    params = settings[0]
    if args.set:
        d = params.to_dict()
        for item in args.set:
            k, _, v = item.partition("=")
            if k not in d:
                ap.error(f"unknown parameter '{k}'")
            d[k] = (v if isinstance(d[k], str)
                    else (v.lower() in ("1", "true", "yes", "on") if isinstance(d[k], bool) else float(v)))
        params = Params.from_dict(d)
        settings = (params, settings[1], settings[2])

    if args.out:
        if not args.dxf:
            ap.error("--out needs an input DXF")
        return run_cli(args, params)
    return run_gui(settings, args.dxf)


if __name__ == "__main__":
    sys.exit(main())

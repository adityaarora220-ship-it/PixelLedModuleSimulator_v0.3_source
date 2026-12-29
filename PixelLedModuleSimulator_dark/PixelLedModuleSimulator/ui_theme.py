"""Dark CAD theme shared by all three workspaces."""
from tkinter import ttk

BG, PANEL, BORDER, TEXT, ACCENT = "#131720", "#1A1F2C", "#2A3142", "#E2E8F0", "#00E5FF"


def apply_theme(root):
    root.configure(bg=BG)
    for key, value in (("background", PANEL), ("foreground", TEXT), ("activeBackground", BORDER),
                       ("activeForeground", TEXT), ("selectBackground", "#155E75"),
                       ("selectForeground", TEXT), ("insertBackground", TEXT)):
        root.option_add("*" + key, value)
    root.option_add("*Canvas.highlightThickness", 0)
    s = ttk.Style(root)
    s.theme_use("clam")
    s.configure(".", background=PANEL, foreground=TEXT, fieldbackground=BG, bordercolor=BORDER,
                lightcolor=BORDER, darkcolor=BORDER, troughcolor=BG, arrowcolor=TEXT,
                insertcolor=TEXT, selectbackground="#155E75", selectforeground=TEXT)
    s.map(".", foreground=[("disabled", "#8290A8")])
    for name in ("TButton", "TCheckbutton", "TRadiobutton", "TCombobox", "TSpinbox", "TEntry"):
        s.map(name, background=[("active", BORDER)], fieldbackground=[("readonly", BG), ("!disabled", BG)],
              foreground=[("disabled", "#8290A8"), ("!disabled", TEXT)])
    s.configure("TButton", background=BORDER, padding=(8, 3))
    s.configure("TCheckbutton", indicatorbackground=BG, indicatorforeground=ACCENT)
    s.configure("TRadiobutton", indicatorbackground=BG, indicatorforeground=ACCENT)
    s.configure("TNotebook", background=BG)
    s.configure("TNotebook.Tab", background=BG, padding=(14, 6))
    s.map("TNotebook.Tab", background=[("selected", PANEL)], foreground=[("selected", ACCENT)])
    s.configure("Treeview", background=BG, fieldbackground=BG, foreground=TEXT)
    s.configure("Treeview.Heading", background=BORDER, foreground=TEXT)
    s.map("Treeview", background=[("selected", "#155E75")])
    root.option_add("*TCombobox*Listbox.background", BG)
    root.option_add("*TCombobox*Listbox.foreground", TEXT)

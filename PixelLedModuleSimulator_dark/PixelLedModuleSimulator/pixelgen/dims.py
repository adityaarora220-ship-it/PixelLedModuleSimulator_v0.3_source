"""Commercial size readout for a loaded ShapeSet (all geometry is already in mm)."""
IN = 25.4


def size(bounds):
    w, h = bounds[2] - bounds[0], bounds[3] - bounds[1]
    wi, hi = w / IN, h / IN
    return {"w_mm": w, "h_mm": h, "w_in": wi, "h_in": hi, "sq_in": wi * hi, "sq_ft": wi * hi / 144}


def summary(ss):
    d = size(ss.bounds)
    return (f"{d['w_mm']:.0f} x {d['h_mm']:.0f} mm  |  {d['w_in']:.1f}\" W x {d['h_in']:.1f}\" H  |  "
            f"{d['sq_in']:.0f} sq.in  |  {d['sq_ft']:.2f} sq.ft")


def warning(ss):
    """Text if the size is implausible for signage, else ''."""
    d = size(ss.bounds)
    big, small = max(d["w_mm"], d["h_mm"]), max(size(p.bounds)["h_mm"] for p in ss.polys)
    if big > 30000:
        return "Check units: drawing is over 30 m"
    if small < 25:
        return "Check units: tallest shape is under 25 mm"
    return ""

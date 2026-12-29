"""Hole-safe, ring-by-ring wiring order for contour-offset fill."""
import numpy as np
from shapely.geometry import LineString
from shapely.prepared import prep


def route_inner(shape, units, cur):
    """Route one letter's rings. Outer rings first; a ring is only entered by a wire that stays on material.
    Returns (points, bridges), where bridges counts unavoidable jumps over a hole or gap."""
    rings = [(u.order, list(u.pts)) for u in units if u.pts]
    solid = prep(shape.buffer(1.0))
    out, bridges = [], 0
    while rings:
        near = []                                   # (level, distance, ring, start index)
        for ri, (level, pts) in enumerate(rings):
            d = ((np.asarray(pts) - np.asarray(cur)) ** 2).sum(1)
            near.extend((level, d[k], ri, int(k)) for k in np.argsort(d)[:80])
        near.sort()
        pick = next((c for c in near
                     if not out or solid.covers(LineString([cur, rings[c[2]][1][c[3]]]))), None)
        if pick is None:
            pick, bridges = min(near, key=lambda c: c[1]), bridges + 1
        _lvl, _d, ri, k = pick
        pts = rings.pop(ri)[1]
        a, b = pts[k:] + pts[:k], pts[k::-1] + pts[:k:-1]        # both directions from the seam
        bad = lambda seq: sum(not solid.covers(LineString(s)) for s in zip(seq, seq[1:]))
        seq = min((a, b), key=bad)
        bridges += bad(seq)
        out.extend(seq)
        cur = out[-1]
    return out, bridges

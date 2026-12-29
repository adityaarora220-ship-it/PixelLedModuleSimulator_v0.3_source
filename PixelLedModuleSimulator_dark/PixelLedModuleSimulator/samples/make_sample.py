"""Creates samples/sample_letters.dxf (bold letters with counters) for testing."""
import sys
from pathlib import Path
import ezdxf
from ezdxf import units
from matplotlib.textpath import TextPath
from matplotlib.font_manager import FontProperties

text = sys.argv[1] if len(sys.argv) > 1 else "OPEN 8BDARQ69"
size = float(sys.argv[2]) if len(sys.argv) > 2 else 300.0     # mm
out = Path(__file__).with_name("sample_letters.dxf") if len(sys.argv) < 4 else Path(sys.argv[3])

tp = TextPath((0, 0), text, size=size, prop=FontProperties(family="DejaVu Sans", weight="bold"))
doc = ezdxf.new("R2000"); doc.units = units.MM
msp = doc.modelspace()
for poly in tp.to_polygons():
    pts = [tuple(p) for p in poly]
    if len(pts) > 2:
        msp.add_lwpolyline(pts[:-1] if pts[0] == pts[-1] else pts, close=True)
doc.saveas(out)
print("wrote", out, len(list(msp)), "closed polylines")

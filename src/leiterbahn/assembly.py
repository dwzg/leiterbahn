"""For whoever puts the parts on the board: parts list, placement file, and a drawing of each side.

The two tables have the columns JLCPCB reads. Places are in the coordinates of the Gerber files: millimetres, y up.
"""
import csv
import io
import re

from . import footprint as fp
from . import silk

SIDES = ("Top", "Bottom")


def machine(model):
    """The references of the parts a machine places: fitted, not by hand, and with the supplier's number."""
    return [ref for ref in _sorted(model.parts) if _wanted(model.parts[ref])
            and model.parts[ref].fields.get(model.assembly.number)]


def numberless(model):
    """The references of the parts a machine should place but that have no supplier's number, if any part has one."""
    return [ref for ref in _sorted(model.parts) if machine(model) and _wanted(model.parts[ref])
            and not model.parts[ref].fields.get(model.assembly.number)]


def _wanted(part):
    return part.fitted and not part.by_hand


def _sorted(refs):
    return sorted(refs, key=lambda r: [(int(x) if x.isdigit() else 0, x) for x in re.split(r"(\d+)", r)])


def _table(rows):
    out = io.StringIO()
    csv.writer(out, lineterminator="\n").writerows(rows)
    return out.getvalue()


def bom(model):
    """The parts list: one line for each supplier's number."""
    lines = {}
    for ref in machine(model):
        p = model.parts[ref]
        lines.setdefault((p.value, p.footprint.split(":")[-1], p.fields[model.assembly.number]), []).append(ref)
    return _table([("Comment", "Designator", "Footprint", "LCSC Part #"),
                   *((value, ",".join(refs), shape, number) for (value, shape, number), refs in lines.items())])


def placement(model, spots):
    """The placement file: where each part of the parts list goes and how it is turned."""
    rows = [("Designator", "Mid X", "Mid Y", "Layer", "Rotation")]
    for ref in machine(model):
        s, p = model.parts[ref].fixed or spots[ref], model.parts[ref]
        turn = round((s.turn + model.assembly.turns.get(p.footprint, 0.0)) % 360, 3)
        rows.append((ref, "%.4fmm" % s.at[0], "%.4fmm" % (0.0 - s.at[1]), SIDES[fp.SIDES.index(s.side)], "%g" % turn))
    return _table(rows)


def drawing(model, spots, layout, side, scale=12):
    """One side of the board as it is seen, as SVG: every part with its reference. Pin 1 is filled; parts that are not
    fitted are dashed."""
    n, last = fp.SIDES.index(side), len(layout.layers) - 1
    x0, y0, x1, y1 = layout.outline.bounds
    see = (lambda x: x0 + x1 - x) if n else (lambda x: x)

    def way(points, close=""):
        return "M" + "L".join("%.3f %.3f" % (see(x), y) for x, y in points) + close

    def shape(s):
        return "".join(way(ring.coords[:-1], "Z") for g in getattr(s, "geoms", [s]) if g.geom_type == "Polygon"
                       for ring in (g.exterior, *g.interiors))

    out = ['<path class="edge" d="%s"/>' % shape(layout.outline)]
    pads = {}
    for c in layout.copper:
        if c.kind == "pad" and c.layer == (0, last)[n]:
            pads.setdefault(c.part, []).append(c)
    for part in layout.parts:
        yard, mine = (part.front, part.back)[n], pads.get(part.ref, [])
        where = (model.parts[part.ref].fixed or spots[part.ref]).side
        if where != side or yard is None:
            continue
        fitted = model.parts[part.ref].fitted
        out.append('<path class="part%s" d="%s"/>' % ("" if fitted else " out", shape(yard)))
        out += ['<path class="pad%s" d="%s"/>' % (" one" if c.name == part.ref + ".1" else "", shape(c.shape))
                for c in mine]
        a, b, c, d = yard.bounds
        long = len(part.ref) * silk.STEP - 2
        turn = 90 if d - b > 1.3 * (c - a) else 0
        w, h = (d - b, c - a) if turn else (c - a, d - b)
        size = min(1.6, 0.8 * h, 0.86 * w * silk.HIGH / long)
        for line in silk.lines(part.ref, size, turn, mirror=n == 1):
            out.append('<path class="name" stroke-width="%.3f" d="%s"/>' % (
                size * 0.13, way([(x + (a + c) / 2, y + (b + d) / 2) for x, y in line])))
    m = 1.0
    return "\n".join([
        '<svg xmlns="http://www.w3.org/2000/svg" width="%g" height="%g" viewBox="%g %g %g %g">' % (
            (x1 - x0 + 2 * m) * scale, (y1 - y0 + 2 * m) * scale, x0 - m, y0 - m, x1 - x0 + 2 * m, y1 - y0 + 2 * m),
        "<title>%s, %s</title>" % (re.sub(r"[<>&]", "", model.name), side),
        "<style>path{fill:none;stroke-linecap:round;stroke-linejoin:round}.edge{fill:#fff;stroke:#000;stroke-width:.15}"
        ".part{stroke:#557;stroke-width:.06}.out{stroke-dasharray:.3 .3}.pad{fill:#dde;stroke:#99a;stroke-width:.03}"
        ".one{fill:#99b}.name{stroke:#000}</style>", *out, "</svg>"]) + "\n"

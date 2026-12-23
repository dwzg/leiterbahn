#!/usr/bin/env python3
"""Hold the fab files leiterbahn writes against those KiCad writes of the same board.

    python3 scripts/gerbers_against_kicad.py board.kicad_pcb folder-of-kicad's-files [out-folder]

KiCad's files, all layers in one folder:
    kicad-cli pcb export gerbers --no-protel-ext -o folder/ board.kicad_pcb
    kicad-cli pcb export drill --excellon-separate-th -o folder/ board.kicad_pcb

Both are read back with gerbonara (pip install gerbonara), a reader that belongs to neither.
A difference counts where it is more than 2 * TOL wide.
"""
import glob
import itertools
import math
import os
import sys
import tempfile
import warnings

import numpy as np
import shapely
from shapely import affinity
from shapely.geometry import LineString, Point, Polygon, box

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from leiterbahn import gerber  # noqa: E402
from leiterbahn.kicad.read import read  # noqa: E402

TOL = 0.004                      # mm


def area(path):
    """The dark area of a Gerber file."""
    from gerbonara import GerberFile
    from gerbonara import graphic_primitives as gp
    from gerbonara.utils import MM
    done = Polygon()

    def shape(p):
        if isinstance(p, gp.Circle):
            return Point(p.x, p.y).buffer(p.r, 24)
        if isinstance(p, gp.Line):
            a, b = (p.x1, p.y1), (p.x2, p.y2)
            return (LineString((a, b)) if a != b else Point(a)).buffer(p.width / 2, 24)
        if isinstance(p, gp.Arc):
            whole = gp.ArcPoly([(p.x1, p.y1), (p.x2, p.y2)], [(p.clockwise, (p.cx, p.cy)), None])
            points = whole.approximate_arcs(max_error=1e-3).outline
            if p.is_circle:
                r = math.dist((p.x1, p.y1), (p.cx, p.cy))
                return Point(p.cx, p.cy).buffer(r, 64).exterior.buffer(p.width / 2)
            return LineString([*points, (p.x2, p.y2)] if points[-1] != (p.x2, p.y2) else points).buffer(p.width / 2, 24)
        if isinstance(p, gp.Rectangle):              # (gerbonara 1.6.3 gives a turned one back unturned)
            flat = box(p.x - p.w / 2, p.y - p.h / 2, p.x + p.w / 2, p.y + p.h / 2)
            return affinity.rotate(flat, p.rotation, origin=(p.x, p.y), use_radians=True)
        points = p.to_arc_poly().approximate_arcs(max_error=1e-3).outline
        return Polygon(points).buffer(0) if len(points) > 2 else Polygon()

    prims = (q for o in GerberFile.open(path).objects for q in o.to_primitives(MM))
    for dark, group in itertools.groupby(prims, key=lambda q: q.polarity_dark):
        what = shapely.unary_union([shape(q) for q in group])
        done = done.union(what) if dark else done.difference(what)
    return done


def function(path):
    """What a Gerber file says it is, without the words that only one of the two writes."""
    with open(path) as f:
        said = next((line for line in f if ".FileFunction," in line), "").split("FileFunction,")[-1]
    said = said.strip().rstrip("%*")
    return ",".join(said.split(",")[:3 if said.startswith("Copper") else 2])


def holes(paths):
    """[(x, y, x2, y2, diameter, plated)] of the drill files."""
    from gerbonara import ExcellonFile
    from gerbonara.utils import MM
    out = []
    for path in paths:
        for o in ExcellonFile.open(path).objects:
            o = o.converted(MM)
            ends = [(o.x, o.y)] * 2 if hasattr(o, "x") else sorted([(o.x1, o.y1), (o.x2, o.y2)])
            d = o.tool.equivalent_width(MM)
            out.append((*(round(v, 3) for e in ends for v in e), round(d, 3), "-NPTH" not in path))
    return out


def unlike(a, b, drilled=Polygon()):  # noqa: B008
    """Area in one but not the other, slivers left out and what the drill takes away."""
    parts = []
    for one, other in ((a, b), (b, a)):                                       # (piece by piece: all at once is slow)
        one, other = shapely.get_parts(one), shapely.get_parts(other)
        meets = [[] for _ in one]
        for i, j in shapely.STRtree(other).query(one, predicate="intersects").T.tolist():
            meets[i].append(j)
        parts += [s.difference(shapely.unary_union(other[at])) for s, at in zip(one, meets, strict=True)]
    parts = shapely.get_parts(shapely.get_parts(parts))
    parts = parts[shapely.area(parts) > math.pi * TOL ** 2]                   # (no disc of radius TOL fits into less)
    thick = shapely.unary_union(shapely.buffer(parts, -TOL, 4)).buffer(TOL, 4)
    if not thick.is_empty and not drilled.is_empty:
        thick = thick.difference(drilled)
    return thick.buffer(-TOL, 4).buffer(TOL, 4)


def main(board, theirs, out=None):
    warnings.simplefilter("ignore")
    layout = read(board)
    keep = out or tempfile.mkdtemp()
    names = gerber.write(layout, keep)
    kicads = {function(p): p for p in glob.glob(os.path.join(glob.escape(theirs), "*.gbr"))}
    drilled = shapely.transform(shapely.unary_union([h.shape for h in layout.holes]), lambda c: c * [1, -1])
    bad = 0
    for name in names:
        if not name.endswith(".gbr"):
            continue
        what = name[len(layout.name) + 1:]
        a, b = area(os.path.join(keep, name)), area(kicads[function(os.path.join(keep, name))])
        if what.startswith("Edge"):                      # (drawn with pens of different width)
            pens = [2 * shapely.maximum_inscribed_circle(s).length for s in (a, b)]
            d = max(0.0, a.hausdorff_distance(b) - abs(pens[0] - pens[1]) / 2 * 2 ** 0.5)     # (corners reach farther)
            bad += d > 0.02
            print("%s %-14s lines at most %.3f mm apart" % (layout.name, what[:-4], d))
            continue
        d = unlike(a, b, drilled if what.endswith("_Cu.gbr") else Polygon())
        spots = sorted(getattr(d, "geoms", [d] if not d.is_empty else []), key=lambda s: -s.area)
        bad += len(spots)
        print("%s %-14s %10.3f mm2, KiCad %10.3f, %d differences" % (
            layout.name, what[:-4], a.area, b.area, len(spots)))
        for s in spots[:4]:
            print("    %.4f mm2 at (%.2f, %.2f), only %s" % (
                s.area, s.centroid.x, -s.centroid.y, "here" if a.contains(s.representative_point()) else "KiCad"))
    a = sorted(holes(glob.glob(os.path.join(glob.escape(keep), "*.drl"))))
    b = sorted(holes(glob.glob(os.path.join(glob.escape(theirs), "*.drl"))))

    def alone(some, others):
        tree = shapely.STRtree(shapely.points([q[:2] for q in others] or np.zeros((0, 2))))
        return [p for p in some if not any(
            p[5] == others[i][5] and all(abs(x - y) < 0.0021 for x, y in zip(p[:5], others[i][:5], strict=True))
            for i in tree.query(Point(p[:2]), predicate="dwithin", distance=0.01))]

    lone = alone(a, b), alone(b, a)
    bad += sum(map(len, lone))
    print("%s holes: %d, KiCad %d; only here %s; only KiCad %s" % (
        layout.name, len(a), len(b), lone[0][:4], lone[1][:4]))
    if layout.unread:
        print("%s not read: %s" % (layout.name, sorted({u[0] for u in layout.unread})))
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))

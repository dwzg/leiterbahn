"""Fab files from a board's geometry: Gerber X2 for copper, mask, paste, print and edge, Excellon for the holes.

Tracks and vias are written as strokes and dots of a round pen, everything else as the outline the
checker looked at.
There are no net names in the files.
"""
import math
import os

from shapely import unary_union

EDGE = 0.1              # mm: width of the line that draws the board's edge


def _polygons(shape):
    if shape is None or shape.is_empty:
        return []
    if shape.geom_type == "Polygon":
        return [shape]
    return [p for g in getattr(shape, "geoms", ()) for p in _polygons(g)]


def _at(p):
    """A point as Gerber writes it: millionths of a millimetre, y up."""
    return "X%dY%d" % (round(p[0] * 1e6), round(-p[1] * 1e6))


def _path(ring):
    points = [_at(p) for p in ring.coords]
    points = [p for i, p in enumerate(points) if i == 0 or p != points[i - 1]]
    return [points[0] + "D02*", *(p + "D01*" for p in points[1:])] if len(points) > 3 else []


def _region(ring):
    path = _path(ring)
    return ["G36*", *path, "G37*"] if path else []


def _file(function, body, polarity="Positive"):
    head = ["%TF.GenerationSoftware,leiterbahn*%", "%TF.SameCoordinates,Original*%",
            "%%TF.FileFunction,%s*%%" % function]
    if polarity:
        head.append("%%TF.FilePolarity,%s*%%" % polarity)
    return "\n".join([*head, "%FSLAX46Y46*%", "%MOMM*%", "%LPD*%", "G01*", *body, "M02*"]) + "\n"


def regions(shapes):
    """Gerber lines that fill the shapes. Those with openings go first, as what clears an opening
    clears everything drawn before it."""
    whole, plain = [], []
    for p in (q for s in shapes for q in _polygons(s)):
        (whole if p.interiors else plain).append(p)
    out = []
    for p in sorted(_polygons(unary_union(whole)), key=lambda p: -p.envelope.area):   # islands after what is round them
        out += _region(p.exterior)
        if p.interiors:
            out += ["%LPC*%", *(line for ring in p.interiors for line in _region(ring)), "%LPD*%"]
    for p in plain:
        out += _region(p.exterior)
    return out


def copper(pieces):
    """Gerber lines for the copper of one layer."""
    pens, strokes = {}, []
    for c in pieces:
        if c.path:
            strokes.append((pens.setdefault("%.6f" % c.width, 10 + len(pens)), c.path))
    out = ["%%ADD%dC,%s*%%" % (n, width) for width, n in pens.items()]
    out += regions(c.shape for c in pieces if not c.path)
    pen = None
    for n, path in sorted(strokes, key=lambda s: s[0]):
        if n != pen:
            out.append("D%d*" % n)
            pen = n
        points = [_at(p) for p in path]
        if len(set(points)) == 1:
            out.append(points[0] + "D03*")
        else:
            out += [points[0] + "D02*", *(p + "D01*" for p in points[1:])]
    return out


def _slot(shape):
    """The two ends of the drill's way through a slot."""
    ring = list(shape.minimum_rotated_rectangle.exterior.coords)
    (a, b, c, d), width = ring[:4], min(math.dist(ring[0], ring[1]), math.dist(ring[1], ring[2]))
    if math.dist(a, b) > math.dist(b, c):
        a, b, c, d = b, c, d, a                                     # a-b is now a short side
    p, q = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2), ((c[0] + d[0]) / 2, (c[1] + d[1]) / 2)
    k = width / 2 / math.dist(p, q)
    return [(s[0] + (t[0] - s[0]) * k, s[1] + (t[1] - s[1]) * k) for s, t in ((p, q), (q, p))]


def drills(holes, function):
    """An Excellon file for these holes."""
    tools = {}
    for h in holes:
        tools.setdefault(round(h.size, 4), []).append(h)
    head = ["M48", "; #@! TF.GenerationSoftware,leiterbahn", "; #@! TF.FileFunction," + function, "FMAT,2", "METRIC,TZ"]
    body = ["%", "G90", "G05"]
    for n, size in enumerate(sorted(tools), 1):
        head.append("T%dC%.4f" % (n, size))
        body.append("T%d" % n)
        for h in tools[size]:
            ends = _slot(h.shape) if h.slot else [h.shape.envelope.centroid.coords[0]]
            body.append("G85".join("X%.4fY%.4f" % (x, -y) for x, y in ends))
    return "\n".join([*head, *body, "M30"]) + "\n"


def files(layout):
    """The files as {name: text}. Raises ValueError for a board without a closed outline."""
    if layout.outline is None:
        raise ValueError("the board's outline is not closed")
    last, out = len(layout.layers) - 1, {}
    for n, layer in enumerate(layout.layers):
        side = "Top" if n == 0 else "Bot" if n == last else "Inr"
        out["%s-%s.gbr" % (layout.name, layer.replace(".", "_"))] = _file(
            "Copper,L%d,%s" % (n + 1, side), copper([c for c in layout.copper if c.layer == n]))
    for side, (s, word) in enumerate((("F", "Top"), ("B", "Bot"))):
        out["%s-%s_Mask.gbr" % (layout.name, s)] = _file("Soldermask," + word, regions(layout.mask[side]), "Negative")
        out["%s-%s_Paste.gbr" % (layout.name, s)] = _file("Paste," + word, regions(layout.paste[side]))
        if layout.silk and layout.silk[side]:
            out["%s-%s_Silkscreen.gbr" % (layout.name, s)] = _file("Legend," + word, regions(layout.silk[side]))
    edge = ["%%ADD10C,%.6f*%%" % EDGE, "D10*"]
    for p in _polygons(layout.outline):
        for ring in (p.exterior, *p.interiors):
            edge += _path(ring)
    out[layout.name + "-Edge_Cuts.gbr"] = _file("Profile,NP", edge, None)
    spans = {}
    for h in layout.holes:
        a, b = (min(h.layers), max(h.layers)) if h.layers else (0, last)
        spans.setdefault((h.plated, a, b), []).append(h)
    for (plated, a, b), holes in sorted(spans.items(), key=lambda s: (not s[0][0], s[0])):
        kind = "PTH" if a == 0 and b == last else "Blind" if a == 0 or b == last else "Buried"
        name = ("PTH" if plated else "NPTH") + ("" if kind == "PTH" else "-L%d-L%d" % (a + 1, b + 1))
        out["%s-%s.drl" % (layout.name, name)] = drills(holes, "%s,%d,%d,%s" % (
            "Plated" if plated else "NonPlated", a + 1, b + 1, kind if plated else "NPTH"))
    return {name: text.encode("ascii", "replace").decode() for name, text in out.items()}


def write(layout, folder):
    """Write the files into folder: {file name: what it is}."""
    made = files(layout)
    os.makedirs(folder, exist_ok=True)
    for name, text in made.items():
        with open(os.path.join(folder, name), "w", encoding="ascii", newline="\n") as f:
            f.write(text)
    return {name: name.rsplit("-", 1)[-1] for name in made}

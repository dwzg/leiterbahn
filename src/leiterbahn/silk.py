"""The legend: outlines and marks of the parts, their references, and the texts a design asks for.

Texts are drawn with a pen of one width, in letters made for this library. Nothing is printed on an opening of the
solder mask or beyond the board's edge: lines of footprints are cut there, texts are put where there is room. A text the
design asks for and that finds no place is a fault of the board; a reference that finds none is only noted, as the
assembly drawing has them all.
"""
import math

import shapely
from shapely import affinity
from shapely.geometry import LineString, MultiLineString

from . import footprint as fp
from .layout import stroke

# Letters as lines through points "xy" on a grid: x from 0 to 4, y from 0 (top of a capital) over 6 (the line it stands
# on) to 8.
_LETTERS = {
    "A": "06 20 46,14 34", "B": "00 06 36 45 44 33 42 41 30 00,03 33", "C": "41 30 10 01 05 16 36 45",
    "D": "00 06 26 44 42 20 00", "E": "40 00 06 46,03 33", "F": "40 00 06,03 33",
    "G": "41 30 10 01 05 16 36 45 43 23", "H": "00 06,40 46,03 43", "I": "10 30,20 26,16 36",
    "J": "20 40,30 35 26 16 05", "K": "00 06,40 03 46", "L": "00 06 46", "M": "06 00 23 40 46", "N": "06 00 46 40",
    "O": "10 01 05 16 36 45 41 30 10", "P": "06 00 30 41 42 33 03", "Q": "10 01 05 16 36 45 41 30 10,24 46",
    "R": "06 00 30 41 42 33 03,23 46", "S": "41 30 10 01 02 13 33 44 45 36 16 05", "T": "00 40,20 26",
    "U": "00 05 16 36 45 40", "V": "00 26 40", "W": "00 16 23 36 40", "X": "00 46,40 06", "Y": "00 23 40,23 26",
    "Z": "00 40 06 46",
    "a": "12 32 43 46,44 14 05 16 36 45", "b": "00 06,03 12 32 43 45 36 16 05", "c": "42 12 03 05 16 46",
    "d": "40 46,43 32 12 03 05 16 36 45", "e": "04 44 43 32 12 03 05 16 36", "f": "30 21 26,12 32",
    "g": "42 47 38 18,43 32 12 03 05 16 36 45", "h": "00 06,03 12 32 43 46", "i": "12 22 26,20 20,16 36",
    "j": "12 32 37 28 18,30 30", "k": "00 06,32 04 36", "l": "10 20 26,16 36", "m": "06 02,03 12 23 26,23 32 43 46",
    "n": "02 06,03 12 32 43 46", "o": "12 03 05 16 36 45 43 32 12", "p": "02 08,03 12 32 43 45 36 16 05",
    "q": "42 48,43 32 12 03 05 16 36 45", "r": "02 06,04 22 42", "s": "42 12 03 14 34 45 36 06", "t": "20 25 36,12 32",
    "u": "02 05 16 36 45,42 46", "v": "02 26 42", "w": "02 16 24 36 42", "x": "02 46,42 06", "y": "02 26,42 26 18",
    "z": "02 42 06 46",
    "0": "10 01 05 16 36 45 41 30 10,05 41", "1": "02 20 26,06 46", "2": "01 10 30 41 42 06 46",
    "3": "01 10 30 41 42 33 44 45 36 16 05,13 33", "4": "36 30 04 44", "5": "40 00 03 33 44 45 36 16 05",
    "6": "40 20 02 05 16 36 45 44 33 03", "7": "00 40 16", "8": "10 01 02 13 04 05 16 36 45 44 33 42 41 30 10,13 33",
    "9": "06 26 44 41 30 10 01 02 13 43",
    ".": "26 26", ",": "26 17", ":": "22 22,26 26", ";": "22 22,26 17", "!": "20 24,26 26",
    "?": "01 10 30 41 42 24,26 26", "-": "03 43", "+": "03 43,21 25", "*": "03 43,11 35,31 15", "/": "06 40",
    "\\": "00 46", "=": "02 42,04 44", "_": "06 46", "(": "30 12 14 36", ")": "10 32 34 16", "[": "30 10 16 36",
    "]": "10 30 36 16", "<": "40 03 46", ">": "00 43 06", "|": "20 26", "'": "20 21", '"': "10 11,30 31",
    "#": "11 15,31 35,02 42,04 44", "%": "06 40,00 00,46 46", "&": "46 01 10 21 04 05 16 26 44",
    "@": "34 14 13 33 35 45 41 30 10 01 05 16 36", "$": "41 01 03 43 45 05,20 26", "^": "02 20 42", "~": "03 12 34 43",
    "{": "30 21 22 13 24 25 36", "}": "10 21 22 33 24 25 16", "°": "10 01 12 21 10", "µ": "02 08,05 16 36 45,42 46",
    "Ω": "06 16 14 03 01 10 30 41 43 34 36 46", "±": "02 42,20 24,06 46", "Ø": "10 01 05 16 36 45 41 30 10,06 40",
}
HIGH = 6                # units of the grid that make a capital
STEP = 6                # units from one letter to the next
BETWEEN = 0.5           # mm between two texts, so that they do not read as one
INSET = 0.2             # mm that print keeps from the board's edge
LEAST = 0.3             # mm: shorter pieces of cut lines are left out


def unknown(text):
    """The characters of a text for which there are no letters."""
    return sorted({c for c in text if c not in _LETTERS and c != " "})


def lines(text, size, turn=0.0, align="center", mirror=False):
    """The lines of a text whose capitals are `size` mm high, about its middle (or its left or right end)."""
    if unknown(text):
        raise ValueError("no letters for %s" % " ".join(unknown(text)))
    k, out = size / HIGH, []
    wide = max(STEP * len(text) - (STEP - 4), 0) * k
    x0 = {"left": 0.0, "center": -wide / 2, "right": -wide}[align]
    for n, c in enumerate(text):
        for line in _LETTERS.get(c, "").split(",") if c != " " else ():
            out.append([(x0 + (STEP * n + int(p[0])) * k, (int(p[1]) - HIGH / 2) * k) for p in line.split()])
    shape = [[fp.turned((-x if mirror else x, y), turn) for x, y in line] for line in out]
    return shape


def ink(paths, width):
    """Lines as printed."""
    return shapely.union_all([stroke([tuple(p) for p in path], width) for path in paths])


class _Sheet:
    """One side of the board."""

    def __init__(self, layout, n, gap):
        last = len(layout.layers) - 1
        self.gap, self.out = gap, layout.outline.buffer(-INSET)
        bare = [s.buffer(gap) for s in layout.mask[n]] + [h.shape.buffer(gap) for h in layout.holes if h.kind != "via"]
        self.bare = shapely.union_all(bare)
        shapely.prepare(self.bare)
        self.vias = shapely.union_all([h.shape for h in layout.holes if h.kind == "via"])
        self.parts = {p.ref: s for p in layout.parts if (s := (p.front, p.back)[n]) is not None}
        for c in layout.copper:                                                      # a part without a courtyard
            if c.kind == "pad" and c.layer == (0, last)[n] and c.part not in self.parts:
                self.parts[c.part] = c.shape.buffer(gap)
        self.done, self.texts, self.grown = [], [], {}

    def wider(self, by):
        """The openings, grown by half a pen."""
        if by not in self.grown:
            self.grown[by] = self.bare.buffer(by)
            shapely.prepare(self.grown[by])
        return self.grown[by]

    def print(self, text):
        self.done.append(text.envelope)
        self.texts.append(text)

    def free(self, shape, own="", apart=BETWEEN):
        """May this be printed here, and seen when the parts are on the board?"""
        return self.out.covers(shape) and not self.bare.intersects(shape) and not any(
            shape.intersects(s) for ref, s in self.parts.items() if ref != own) and not any(
            shape.distance(s) < apart for s in self.done)

    def mistaken(self, shape, ref):
        """Is another part as near to this name of a part as the part itself?"""
        if not ref:
            return False
        off = shape.distance(self.parts[ref])
        return any(shape.distance(s) <= off for other, s in self.parts.items() if other != ref)

    def near(self, text, box, size, width, mirror, turns=(0, 90), far=1.5, own="", whose=""):
        """The text as near to a box as there is room, or None: beside it first, then farther along and away."""
        x0, y0, x1, y1 = box
        best = None
        for turn in turns:
            shape = ink(lines(text, size, turn, "center", mirror), width)
            a, b, c, d = shape.bounds
            w, h = (c - a) / 2, (d - b) / 2
            mx, my = (a + c) / 2, (b + d) / 2
            for off in (self.gap, 0.4, 0.7, 1.0, far):
                spots = []
                for t in range(-4, 5):
                    along_x = (x0 + x1) / 2 + t / 4 * ((x1 - x0) / 2 + w)
                    along_y = (y0 + y1) / 2 + t / 4 * ((y1 - y0) / 2 + h)
                    spots += [(along_x, y0 - off - h), (along_x, y1 + off + h), (x0 - off - w, along_y),
                              (x1 + off + w, along_y)]
                for x, y in spots:
                    cost = math.hypot(x - (x0 + x1) / 2, y - (y0 + y1) / 2) + (0.5 if turn else 0.0)
                    if best is not None and cost >= best[0]:
                        continue
                    put = affinity.translate(shape, x - mx, y - my)
                    if self.free(put.envelope, own) and not self.mistaken(put.envelope, whose):
                        cost += 2.0 if self.vias.intersects(put) else 0.0
                        if best is None or cost < best[0]:
                            best = cost, put
        return best and best[1]


def placed(model):
    """[(text, shape, its number of the side)] of the texts with a place of their own."""
    s = model.silk
    return [(t, affinity.translate(ink(lines(t.text, t.size or s.size, t.turn, t.align, t.side == "back"),
                                       t.line or s.line), *t.at), fp.SIDES.index(t.side))
            for t in model.texts if t.at]


def draw(model, folder, spots, layout):
    """Puts the print on the board that `layout` is, and returns the references that found no place. In `spots`: where
    the parts are."""
    s, prints = model.silk, {}
    sheets = [_Sheet(layout, n, s.gap) for n in (0, 1)]
    layout.silk, layout.unprinted = [[], []], []
    spots = {ref: p.fixed or spots[ref] for ref, p in model.parts.items()}
    side = {ref: fp.SIDES.index(spot.side) for ref, spot in spots.items()}
    for ref, part in model.parts.items():
        spot = spots[ref]
        key = part.footprint, spot.side
        if key not in prints:
            f = fp.load(fp.file_of(folder, part.footprint))
            prints[key] = fp.flipped(f, layout.layers) if spot.side == "back" else f
        for d in prints[key].drawings:
            if d.on in ("silk front", "silk back"):
                n = fp.SIDES.index(d.on.split()[1])
                path = [tuple(map(sum, zip(spot.at, fp.turned(p, spot.turn), strict=True))) for p in d.path]
                layout.silk[n] += _cut(path, d, sheets[n])
    pads = {c.name: c.shape.bounds for c in layout.copper if c.kind == "pad"}
    todo = placed(model)
    for t in model.texts:
        if not t.at:
            n = fp.SIDES.index(t.side)
            box = pads.get(t.by) or (sheets[n].parts[t.by].bounds if t.by in sheets[n].parts else None)
            todo.append((t, box, n))
    for t, shape, n in todo:
        if t.at:
            shape = shape if sheets[n].free(shape, apart=s.gap) else None
        elif shape:
            shape = sheets[n].near(t.text, shape, t.size or s.size, t.line or s.line, n == 1, (t.turn,),
                                   own=t.by.partition(".")[0] if t.by in pads else "")
        if shape is None:
            layout.unprinted.append("%s, %s%s" % (t.text, t.side, ", by " + t.by if t.by else ""))
        else:
            sheets[n].print(shape)
    unnamed, named = [], {t.by.partition(".")[0] for t in model.texts}
    if s.references:
        todo = [r for r, p in model.parts.items() if p.fitted and p.kind and r not in named
                and r in sheets[side[r]].parts]
        for ref in sorted(todo, key=lambda r: (sheets[side[r]].parts[r].area, r)):
            n = side[ref]
            shape = sheets[n].near(ref, sheets[n].parts[ref].bounds, s.size, s.line, n == 1, far=1.0, whose=ref)
            if shape is None:
                unnamed.append(ref)
            else:
                sheets[n].print(shape)
    for n in (0, 1):
        layout.silk[n] += sheets[n].texts
    return unnamed


def _cut(path, d, sheet):
    """The drawing of a footprint without what lies on openings or beyond the edge."""
    half = d.width / 2
    out = []
    if d.width > 0 and len(path) > 1:
        left = LineString(path).intersection(sheet.out).difference(sheet.wider(half))
        pieces = left.geoms if isinstance(left, MultiLineString) or hasattr(left, "geoms") else [left]
        out += [p.buffer(half, 8) for p in pieces if p.geom_type == "LineString" and p.length >= LEAST]
    if d.fill and len(path) > 3:
        left = shapely.Polygon(path).buffer(0).intersection(sheet.out).difference(sheet.bare)
        out += [p for p in getattr(left, "geoms", [left]) if p.geom_type == "Polygon" and p.area > 0.02]
    return out

"""A finished board as plain geometry: what the checker sees and the fab files are written from.

Millimetres, x to the right, y down. Shapes are shapely geometries. Curves are drawn as polygons
that lie at most `FINE` inside the true curve. Nothing here knows which tool made the board.
"""
import math
from dataclasses import dataclass, field

import shapely
from shapely.geometry import LineString, Point

FINE = 0.0005


def steps(r):
    """Segments per quarter circle for a circle of radius r to be true to FINE."""
    if r <= FINE:
        return 1
    return max(4, math.ceil(math.pi / 4 / math.acos(1 - FINE / r)))


def disc(x, y, r):
    """A filled circle."""
    return Point(x, y).buffer(r, steps(r))


def stroke(points, width):
    """A line of round ends along points."""
    if len(set(points)) < 2:
        return disc(*points[0], width / 2)
    return LineString(points).buffer(width / 2, steps(width / 2))


def arc(a, m, b):
    """Points along the arc from a over m to b."""
    d = 2 * (a[0] * (m[1] - b[1]) + m[0] * (b[1] - a[1]) + b[0] * (a[1] - m[1]))
    if abs(d) < 1e-9:
        return [a, b]
    sq = [p[0] ** 2 + p[1] ** 2 for p in (a, m, b)]
    cx = (sq[0] * (m[1] - b[1]) + sq[1] * (b[1] - a[1]) + sq[2] * (a[1] - m[1])) / d
    cy = (sq[0] * (b[0] - m[0]) + sq[1] * (a[0] - b[0]) + sq[2] * (m[0] - a[0])) / d
    r = math.hypot(a[0] - cx, a[1] - cy)
    t0, t1, t2 = (math.atan2(p[1] - cy, p[0] - cx) for p in (a, m, b))
    via, to = (t1 - t0) % math.tau, (t2 - t0) % math.tau
    if via > to:                                                   # the other way round
        to -= math.tau
    n = max(2, math.ceil(abs(to) / (math.pi / 2 / steps(r))))
    return [a, *((cx + r * math.cos(t0 + to * k / n), cy + r * math.sin(t0 + to * k / n)) for k in range(1, n)), b]


def cover(shape, high=0.25):
    """Rectangles (x0, y0, x1, y1) that together cover a shape: itself if it is one, else bands of that height."""
    out = []
    for p in getattr(shape, "geoms", [shape]):
        if p.is_empty or not p.area:
            continue
        x0, y0, x1, y1 = p.bounds
        if p.area > 0.9999 * (x1 - x0) * (y1 - y0):
            out.append((x0, y0, x1, y1))
            continue
        ys = sorted({y for r in (p.exterior, *p.interiors) for _, y in r.coords})
        rows = [y0]                                    # bands end at corners where these are not too close together
        for y in ys[1:]:
            while y - rows[-1] > high * 1.5:
                rows.append(rows[-1] + high)
            if y - rows[-1] > high / 2 or y == y1:
                rows.append(y)
        for a, b in zip(rows, rows[1:], strict=False):
            band = p.intersection(shapely.box(x0, a, x1, b))
            for q in getattr(band, "geoms", [band]):
                if q.area > 0:
                    out.append((q.bounds[0], a, q.bounds[2], b))
    return out


@dataclass
class Join:
    """How a pad wants to be tied to the pour it stands in; None leaves it to the pour."""
    how: str | None = None                 # "spokes", "solid", "none" or "plated", as in Pour.join
    gap: float | None = None               # round the pad, crossed by the spokes
    width: float | None = None             # of a spoke
    angle: float = 0.0                     # of the first of the four spokes in the pad's own frame, degrees
    turn: float = 0.0                      # how far the pad is turned, degrees anticlockwise


@dataclass
class Copper:
    """One piece of copper on one layer. net "" is copper of no net."""
    kind: str                              # "pad", "track", "via", "pour" or "drawing"
    net: str
    layer: int                             # index into Layout.layers
    shape: object
    name: str                              # for people: "U1.3", "track", ...
    id: str = ""                           # the object it belongs to: the same on every layer
    part: str = ""                         # reference of the part it belongs to
    clearance: float | None = None         # what it asks for itself, in place of its net's
    joined: frozenset = frozenset()        # ids of objects it may touch though their nets differ (net ties)
    tie: bool = False                      # a net tie's own copper: other copper may reach it where its net's pad is
    width: float | None = None             # tracks: as drawn; vias: across
    path: tuple = ()                       # tracks: the points it is drawn along; vias: their middle
    ring: float | None = None              # vias and plated pads: narrowest copper round the hole
    edge: bool = False                     # meant to reach the board's edge (castellated, edge connector)
    join: Join | None = None               # pads: how pours tie to it


@dataclass
class Hole:
    net: str
    shape: object
    size: float                            # the drill or, for a slot, its width
    plated: bool
    name: str
    id: str = ""
    layers: tuple = ()                     # indices of the copper layers it goes through
    kind: str = "pad"                      # "pad" or "via"
    slot: bool = False
    clearance: float | None = None         # what it asks for itself, in place of the board's rule for holes


@dataclass
class Part:
    ref: str
    front: object = None                   # courtyards, None where it has none
    back: object = None
    id: str = ""


@dataclass
class Keepout:
    name: str
    shape: object
    layers: tuple
    bans: frozenset                        # of "track", "via", "pad", "pour"
    id: str = ""


@dataclass
class Pour:
    """An area to be filled with copper of one net round whatever else is there: what is asked for.
    What comes of it is made by pour.fill and is Copper of the same id. Of pours of one rank the
    earlier in Layout.pours goes first."""
    net: str
    shape: object
    layers: tuple
    clearance: float = 0.0                 # what it asks for itself; the nets' and the board's hold as well
    least: float = 0.0                     # no neck of it is narrower
    join: str = "spokes"                   # to pads of its net: "spokes", "solid", "none", or "plated": spokes to
    #                                        plated holes, solid to the rest. Vias are always joined solid
    gap: float = 0.0                       # round a pad on spokes
    spoke: float = 0.0                     # width of a spoke
    rank: int = 0                          # the higher one takes the copper where two overlap
    corner: str = ""                       # "round" or "cut": its outline's outer corners, by `radius`
    radius: float = 0.0
    islands: float | None = None           # keep pieces joined to no pad from this size on, mm2; None keeps none
    name: str = ""
    id: str = ""


@dataclass
class Rules:
    """Least values in mm; 0 asks for nothing."""
    clearance: float = 0.0
    track: float = 0.0
    via: float = 0.0
    ring: float = 0.0
    drill: float = 0.0
    edge: float = 0.0
    hole: float = 0.0                      # copper to a foreign hole
    hole_to_hole: float = 0.0
    default: float = 0.0                   # clearance of nets that are not in `nets`
    nets: dict = field(default_factory=dict)       # net -> clearance
    pairs: dict = field(default_factory=dict)      # frozenset of two nets that run as a pair -> their gap
    apart: dict = field(default_factory=dict)      # frozenset of two nets -> what they keep at least, whatever else

    def of(self, net):
        return self.nets.get(net, self.default)


@dataclass
class Layout:
    name: str
    layers: list                           # copper layers, front to back
    outline: object = None                 # the board with its cut-outs; None if it is not closed
    copper: list = field(default_factory=list)
    holes: list = field(default_factory=list)
    parts: list = field(default_factory=list)
    keepouts: list = field(default_factory=list)
    pours: list = field(default_factory=list)
    rules: Rules = field(default_factory=Rules)
    mask: list = field(default_factory=lambda: [[], []])   # openings, front and back
    paste: list = field(default_factory=lambda: [[], []])
    silk: list | None = None                       # print, front and back; None: nobody has looked at it
    unprinted: list = field(default_factory=list)  # texts that were asked for and found no place
    unread: list = field(default_factory=list)     # (what, x, y): in the source but not in here

    def track(self, net, layer, path, width, id=""):
        """Lay a track along the points."""
        path = tuple((float(x), float(y)) for x, y in path)
        self.copper.append(Copper("track", net, layer, stroke(path, width), "track", id, width=width, path=path))

    def via(self, net, at, size, drill, id=""):
        """Set a via through all layers. The mask covers it."""
        layers, (x, y) = tuple(range(len(self.layers))), at
        self.copper += [Copper("via", net, n, disc(x, y, size / 2), "via", id, ring=(size - drill) / 2, width=size,
                               path=((x, y),)) for n in layers]
        self.holes.append(Hole(net, disc(x, y, drill / 2), drill, True, "via", id, layers, "via"))

"""A finished board as plain geometry: what the checker sees and the fab files are written from.

Millimetres, x to the right, y down. Shapes are shapely geometries. Curves are drawn as polygons
that lie at most `FINE` inside the true curve. Nothing here knows which tool made the board.
"""
import math
from dataclasses import dataclass, field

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
    unread: list = field(default_factory=list)     # (what, x, y): in the source but not in here

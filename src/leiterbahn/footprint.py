"""The land pattern of a part as plain data: its pads, holes, courtyard and drawings.

A Footprint is kept in the project as JSON (`save`, `load`), with the source it came from. `place`
puts it on a board as geometry. `measure` and `fits` hold it against the numbers in a datasheet.

Millimetres, x to the right, y down, seen from the front; angles in degrees, anticlockwise.
"""
import dataclasses
import functools
import json
import math
import os
from collections import Counter
from dataclasses import dataclass, field

from shapely import affinity
from shapely.geometry import LineString, MultiPoint, Polygon, box
from shapely.ops import polygonize, unary_union

from .layout import FINE, Copper, Hole, Join, Keepout, Part, disc, steps, stroke
from .plain import plain

FORMAT = 1
SIDES = ("front", "back")
CORNERS = {"top_left": (-1, -1), "top_right": (1, -1), "bottom_left": (-1, 1), "bottom_right": (1, 1)}


@dataclass
class Pad:
    """One pad. `at` is where its hole is, or its middle."""
    number: str
    at: tuple
    size: tuple                            # across x and y before it is turned
    turn: float = 0.0
    radius: float = 0.0                    # of its corners; half the lesser size makes it round
    cut: float = 0.0                       # how much is cut off the `corners` named
    corners: tuple = ()                    # of "top_left", "top_right", "bottom_left", "bottom_right"
    shape: tuple = ()                      # in place of all these: polygons as (outline, hole, ...), about `at`
    sharp: bool = False                    # a shape whose corners stay sharp where its opening in the mask is larger
    offset: tuple = (0.0, 0.0)             # of the copper from the hole
    drill: tuple = ()                      # across x and y; the lesser is the tool where they differ
    plated: bool = False
    copper: tuple = ("front",)             # of "front", "back", "inner" (all of them) or one inner layer's name
    mask: tuple = ("front",)               # sides on which it is free of solder mask
    paste: tuple = ("front",)
    clearance: float | None = None         # what it asks for itself; None leaves this and the next to the board
    mask_margin: float | None = None       # how much larger the opening is, on each side
    paste_margin: float | None = None
    paste_ratio: float | None = None       # the same as a share of the pad's size, on top
    join: str | None = None                # to a pour, as in layout.Join
    gap: float | None = None
    spoke: float | None = None
    spoke_angle: float = 90.0
    edge: bool = False                     # meant to reach the board's edge
    id: str = ""


@dataclass
class Drawing:
    """A line along `path`, or the area in it. Curves are already points."""
    on: str                                # "copper", "mask", "paste", "silk", "fab" and a side: "silk front"
    path: tuple
    width: float = 0.0
    fill: bool = False
    margin: float = 0.0                    # by which an opening in the mask is larger
    id: str = ""

    def shape(self):
        parts = [stroke(self.path, self.width)] if self.width > 0 else []
        if self.fill and len(self.path) > 3:
            parts.append(Polygon(self.path).buffer(0))
        return unary_union(parts) if parts else None


@dataclass
class Ban:
    """An area where the part allows no copper of some kind."""
    path: tuple
    layers: tuple                          # as Pad.copper
    bans: tuple                            # of "track", "via", "pad", "pour"
    name: str = ""


@dataclass
class Footprint:
    name: str
    pads: list = field(default_factory=list)
    courtyard: dict = field(default_factory=dict)  # side -> closed lines
    drawings: list = field(default_factory=list)
    bans: list = field(default_factory=list)
    edges: list = field(default_factory=list)      # lines of the board's edge that come with the part
    ties: list = field(default_factory=list)       # groups of pad numbers it joins on purpose
    text: str = ""                                 # what it says it is
    flags: list = field(default_factory=list)      # "smd", "through_hole", "exclude_from_bom", ...
    source: dict = field(default_factory=dict)     # {"from": ..., "sha256": ...}
    unread: list = field(default_factory=list)     # (what, x, y): in the source but not in here

    def numbered(self):
        """The pads that have a number, by number."""
        out = {}
        for p in self.pads:
            if p.number:
                out.setdefault(p.number, []).append(p)
        return out


# ---- as JSON
def _tuples(v):
    return tuple(_tuples(x) for x in v) if isinstance(v, list | tuple) else v


def dumps(footprint):
    """The footprint as JSON text, one line for each pad and drawing. What has its usual value is left out."""
    data = {"format": FORMAT, **plain(footprint)}
    lines = []
    for k, v in data.items():
        if isinstance(v, list) and v and isinstance(v[0], dict | list):
            v = "[\n" + ",\n".join("  " + json.dumps(x, ensure_ascii=False) for x in v) + "\n ]"
        else:
            v = json.dumps(v, ensure_ascii=False)
        lines.append(' %s: %s' % (json.dumps(k), v))
    return "{\n" + ",\n".join(lines) + "\n}\n"


def loads(text):
    """The footprint in a JSON text. A key it does not know is an error: it may be a limit that would be lost."""
    data = json.loads(text)
    if data.pop("format", None) != FORMAT:
        raise ValueError("not a footprint of format %d" % FORMAT)
    of = {"pads": Pad, "drawings": Drawing, "bans": Ban}
    for key, kind in of.items():
        data[key] = [kind(**{k: _tuples(v) for k, v in d.items()}) for d in data.get(key, [])]
    data["courtyard"] = {k: [_tuples(p) for p in v] for k, v in data.get("courtyard", {}).items()}
    for key in ("edges", "unread"):
        data[key] = [_tuples(p) for p in data.get(key, [])]
    return Footprint(**data)


def save(footprint, path):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(dumps(footprint))


def file_of(folder, name):
    """Where a project keeps the footprint "library:name"."""
    return os.path.join(folder, name.replace(":", "/") + ".json")


def load(path):
    with open(path, encoding="utf-8") as f:
        return loads(f.read())


# ---- geometry
def turned(p, degrees):
    """The point turned about the origin, anticlockwise as seen on a sheet whose y axis points down."""
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    return p[0] * c + p[1] * s, -p[0] * s + p[1] * c


@functools.lru_cache(4096)
def _rounded(w, h, r, cut=0.0, corners=()):
    """A rectangle about the origin with round corners of radius r, or cut by `cut` where named."""
    if not corners:
        r = min(r, w / 2, h / 2)
        if r > 0 and w == h == 2 * r:
            return disc(0, 0, r)
        core = box(-w / 2 + r, -h / 2 + r, w / 2 - r, h / 2 - r)
        return core.buffer(r, steps(r)) if r > 0 else core
    body = box(-w / 2, -h / 2, w / 2, h / 2)
    for name, (sx, sy) in CORNERS.items():
        x, y = sx * w / 2, sy * h / 2
        if name in corners:
            body = body.difference(Polygon([(x, y), (x - sx * cut, y), (x, y - sy * cut)]))
        elif r > 0:
            corner = Polygon([(x, y), (x - sx * r, y), (x - sx * r, y - sy * r), (x, y - sy * r)])
            body = body.difference(corner.difference(disc(x - sx * r, y - sy * r, r)))
    return body


def _drawn(pad, grow=0.0, ratio=0.0):
    """The copper of a pad about its own middle, unturned; or larger by `grow` and `ratio` of its size. Where that
    is more one way than the other, corners grow with the size, as KiCad has them; else by `grow` themselves."""
    w, h = pad.size
    wide, high = (grow + round(ratio * v, 6) for v in (w, h))
    if pad.shape:
        shape = unary_union([Polygon(rings[0], rings[1:]) for rings in pad.shape])
        return shape.buffer(wide, join_style="mitre") if wide and pad.sharp else shape.buffer(
            wide, steps(abs(wide))) if wide else shape
    if wide != high or pad.cut and wide < 0:
        a, b = w + 2 * wide, h + 2 * high
        if min(a, b) <= 0:
            return Polygon()
        if not pad.radius and not pad.cut:
            return _rounded(a, b, max(wide, 0.0))
        k = min(a, b) / min(w, h)
        return _rounded(a, b, pad.radius * k, pad.cut * k, pad.corners)
    shape = _rounded(w, h, pad.radius, pad.cut, pad.corners)
    return shape.buffer(wide, steps(abs(wide))) if wide else shape


def _put(shape, pad, by=(0.0, 0.0)):
    # (shapely turns the other way round on a y axis that points down)
    return affinity.translate(affinity.rotate(affinity.translate(shape, *by), -pad.turn, origin=(0, 0)), *pad.at)


def outline(pad):
    """The copper of a pad where it lies in the footprint."""
    return _put(_drawn(pad), pad, pad.offset)


def hole(pad):
    """The drilled hole of a pad where it lies in the footprint, or None."""
    return _put(_rounded(*pad.drill, min(pad.drill) / 2), pad) if pad.drill else None


def _ring(pad, shape, bore):
    """The narrowest copper round a plated hole."""
    if shape.geom_type != "Polygon" or not shape.contains(bore):
        return 0.0
    if not pad.shape and not pad.corners and pad.offset == (0.0, 0.0):
        return min(a - b for a, b in zip(pad.size, pad.drill, strict=True)) / 2
    return shape.exterior.distance(bore.exterior) + FINE                      # (the outline lies inside the curve)


def closed(paths):
    """What closed lines enclose, those inside others cut out of them; None where nothing is closed.
    Loose ends up to 0.02 mm apart are joined."""
    spots, paths = [], [list(path) for path in paths]

    def spot(p):                                       # (the same point, but for rounding)
        for q in spots:
            if math.dist(p, q) < 1e-4:
                return q
        spots.append(p)
        return p

    for path in paths:
        path[0], path[-1] = spot(path[0]), spot(path[-1])
    met = Counter(p for path in paths for p in (path[0], path[-1]))
    loose = [p for p in spots if met[p] == 1]          # only these: a real step may be as small as a gap
    near = sorted((round(math.dist(p, q), 6), i, j) for i, p in enumerate(loose) for j, q in enumerate(loose[:i]))
    to = {}
    for d, i, j in near:
        if d <= 0.02 and loose[i] not in to and loose[j] not in to:
            to[loose[i]] = to[loose[j]] = min(loose[i], loose[j])          # (whatever the order of the lines)
    lines = []
    for path in paths:
        path[0], path[-1] = to.get(path[0], path[0]), to.get(path[-1], path[-1])
        lines += [seg for seg in zip(path, path[1:], strict=False) if seg[0] != seg[1]]
    faces = [Polygon(f.exterior) for f in polygonize(unary_union([LineString(s) for s in lines]))] if lines else []
    out = Polygon()
    for f in sorted({f.wkb: f for f in faces}.values(), key=lambda f: -f.area):
        out = out.symmetric_difference(f) if out.contains(f.representative_point()) or not out.intersects(
            f.representative_point()) else out
    return out if not out.is_empty else None


def surround(layout, lines):
    """Give a layout the edge that the lines enclose, and note those that enclose nothing."""
    layout.outline = closed(lines) if lines else None
    left = unary_union([LineString(path) for path in lines if len(path) > 1])
    if layout.outline is not None:
        left = left.difference(layout.outline.boundary.buffer(0.025))
    left = left.buffer(0.01)
    for piece in getattr(left, "geoms", [] if left.is_empty else [left]):
        at = piece.representative_point()
        layout.unread.append(("a line of the board's edge that closes nothing", at.x, at.y))


def flipped(footprint, layers=()):
    """The footprint as it lies on the back: mirrored top to bottom, front and back exchanged. A single inner layer
    has its counterpart only among the board's copper `layers`."""
    other = {"front": "back", "back": "front", **dict(zip(layers[1:-1], layers[-2:0:-1], strict=True))}

    def side(name):
        return " ".join(other.get(w, w) for w in name.split(" "))

    def points(path):
        return tuple((x, 0.0 - y) for x, y in path)

    def pad(p):
        return dataclasses.replace(
            p, at=(p.at[0], 0.0 - p.at[1]), offset=(p.offset[0], 0.0 - p.offset[1]), turn=0.0 - p.turn,
            corners=tuple({"t": "bottom", "b": "top"}[c[0]] + c[c.index("_"):] for c in p.corners),
            shape=tuple(tuple(points(r) for r in rings) for rings in p.shape), spoke_angle=0.0 - p.spoke_angle,
            **{k: tuple(side(n) for n in getattr(p, k)) for k in ("copper", "mask", "paste")})

    return dataclasses.replace(
        footprint, pads=[pad(p) for p in footprint.pads],
        courtyard={side(k): [points(p) for p in v] for k, v in footprint.courtyard.items()},
        drawings=[dataclasses.replace(d, on=side(d.on), path=points(d.path)) for d in footprint.drawings],
        bans=[dataclasses.replace(b, path=points(b.path), layers=tuple(side(n) for n in b.layers))
              for b in footprint.bans],
        edges=[points(p) for p in footprint.edges], unread=[(w, x, 0.0 - y) for w, x, y in footprint.unread])


def layer_indices(names, layers):
    """The indices in `layers` of the copper layers named as in Pad.copper."""
    last, out = len(layers) - 1, set()
    for n in names:
        out |= {0} if n == "front" else {last} if n == "back" else set(range(1, last)) if n == "inner" else (
            {layers.index(n)} if n in layers else set())
    return sorted(out)


def place(layout, footprint, ref, at=(0.0, 0.0), turn=0.0, side="front", nets=None, mask_margin=0.0, paste_margin=0.0,
          paste_ratio=0.0, id=""):
    """Put a footprint on a layout. `nets` gives the net of a pad's number, or is a function of the Pad.
    The margins are the board's, for pads that have none. Lines of the board's edge are not joined to the
    layout's outline but returned, with what was made of each pad: ([(pad, [Copper], hole)], edges)."""
    f = flipped(footprint, layout.layers) if side == "back" else footprint
    known = bool(id)                            # (else the ids of pads are those of every part of this footprint)
    net_of = nets if callable(nets) else lambda p: (nets or {}).get(p.number, "")
    id = id or ref

    def move(p):
        q = turned(p, turn)
        return at[0] + q[0], at[1] + q[1]

    own = {i: known and p.id or "%s/%d" % (id, i) for i, p in enumerate(f.pads)}
    drawn = {i: known and d.id or "%s/d%d" % (id, i) for i, d in enumerate(f.drawings)}
    ids = {}
    for i, p in enumerate(f.pads):
        ids.setdefault(p.number, set()).add(own[i])
    drawings = {drawn[i] for i, d in enumerate(f.drawings) if d.on.startswith("copper")}
    tied = {i for g in f.ties for n in g for i in ids.get(n, ())}
    made = []
    for i, p in enumerate(f.pads):
        mates = {m for g in f.ties if p.number in g for n in g for m in ids.get(n, ())}
        mates |= (drawings if mates else set()) | (ids[p.number] if p.number else set())
        here = dataclasses.replace(p, at=move(p.at), turn=p.turn + turn)
        name, net, copper = "%s.%s" % (ref, p.number), net_of(p), []
        shape, bore = outline(here), hole(here)
        if bore is not None:
            layout.holes.append(Hole(net, bore, min(p.drill), p.plated, name, own[i], tuple(range(len(layout.layers))),
                                     "pad", p.drill[0] != p.drill[1], p.clearance))
        if bore is None or not bore.buffer(1e-4).covers(shape):              # (or the drill takes all of it)
            ring = _ring(p, shape, bore) if p.plated else None
            join = Join(p.join, p.gap, p.spoke, p.spoke_angle, here.turn)
            copper = [Copper("pad", net, n, shape, name, own[i], ref, p.clearance, frozenset(mates), ring=ring,
                             edge=p.edge, join=join) for n in layer_indices(p.copper, layout.layers)]
            layout.copper += copper
        made.append((p, copper, bore))
        mask = mask_margin if p.mask_margin is None else p.mask_margin
        paste = paste_margin if p.paste_margin is None else p.paste_margin
        ratio = paste_ratio if p.paste_ratio is None else p.paste_ratio
        if not p.copper:                                # an opening of its own is drawn at the size it has
            mask = paste = ratio = 0.0
        for n, s in enumerate(SIDES):
            if s in p.mask:
                layout.mask[n].append(_put(_drawn(here, mask), here, p.offset))
            if s in p.paste:
                layout.paste[n].append(_put(_drawn(here, paste, ratio), here, p.offset))
    for i, d in enumerate(f.drawings):
        what, _, where = d.on.partition(" ")
        shape = dataclasses.replace(d, path=tuple(map(move, d.path))).shape() if what in (
            "copper", "mask", "paste") else None
        if shape is None:
            continue
        if what == "copper":
            layout.copper += [Copper("drawing", "", n, shape, (ref + " drawing").strip(), drawn[i], ref,
                                     joined=frozenset(tied | drawings if tied else ()), tie=bool(tied))
                              for n in layer_indices([where], layout.layers)]
        else:
            getattr(layout, what)[SIDES.index(where)].append(shape.buffer(d.margin) if d.margin else shape)
    for b in f.bans:
        layout.keepouts.append(Keepout(b.name, Polygon([move(p) for p in b.path]).buffer(0),
                                       tuple(layer_indices(b.layers, layout.layers)), frozenset(b.bans), id))
    layout.parts.append(Part(ref, *(closed([[move(p) for p in q] for q in f.courtyard[s]]) if f.courtyard.get(s)
                                    else None for s in SIDES), id))
    layout.unread += [(what, *move((x, y))) for what, x, y in f.unread]
    return made, [[move(p) for p in e] for e in f.edges]


# ---- against the datasheet
def measure(footprint):
    """What to hold against the drawing in a datasheet, in mm: how many pads and numbers there are, the least
    distance between neighbours in a row (pitch), the copper from edge to edge (span) and between the rows
    (inside), the commonest pad, the largest one where it is another, the drills and the courtyard."""
    pads = [p for ps in footprint.numbered().values() for p in ps if p.copper]
    out = {"numbers": len(footprint.numbered()), "pads": len(pads)}
    if not pads:
        return out
    shapes = {id(p): outline(p) for p in pads}
    mids = [shapes[id(p)].envelope.centroid.coords[0] for p in pads]

    def size(s):
        x0, y0, x1, y1 = s.bounds
        return round(x1 - x0, 3), round(y1 - y0, 3)

    gaps = [abs(a[1 - k] - b[1 - k]) for i, a in enumerate(mids) for b in mids[i + 1:] for k in (0, 1)
            if abs(a[k] - b[k]) < 0.01 and abs(a[1 - k] - b[1 - k]) > 0.01]
    if gaps:
        out["pitch"] = round(min(gaps), 3)
    out["span"] = size(unary_union(list(shapes.values())))
    usual = Counter(tuple(sorted(size(shapes[id(p)]))) for p in pads).most_common(1)[0][0]
    out["pad"] = usual
    large = max(pads, key=lambda p: shapes[id(p)].area)
    if tuple(sorted(size(shapes[id(large)]))) != usual:
        out["largest"] = (large.number, *size(shapes[id(large)]))
    for k, axis in enumerate("xy"):
        rows = sorted({(shapes[id(p)].bounds[k], shapes[id(p)].bounds[k + 2]) for p in pads if p is not large
                       or "largest" not in out})
        if len(rows) > 1 and rows[-1][0] - rows[0][1] > 0:
            out["inside " + axis] = round(rows[-1][0] - rows[0][1], 3)
    drills = sorted({tuple(round(v, 3) for v in p.drill) for p in footprint.pads if p.drill})
    if drills:
        out["drills"] = drills
    for s in SIDES:
        yard = closed(footprint.courtyard[s]) if footprint.courtyard.get(s) else None
        if yard is not None:
            out["courtyard " + s] = size(yard)
    return out


def leads(pins, pitch, span, length, width, sides=2, across=None):
    """The feet of a package with rows of leads on two or four sides, numbered anticlockwise from the top left:
    {number: (as drawn, as large as it may be)}, for `fits`.

    From the datasheet's drawing, each a number or (least, most): `span` over the tips of opposite leads (`across`
    where the other two sides differ), `length` of the foot that lies on the board, `width` of a lead. For
    packages without leads `span` is the body.
    """
    def two(v):
        return tuple(v) if isinstance(v, list | tuple) else (v, v)

    if pins % sides:
        raise ValueError("%d pins do not divide into %d sides" % (pins, sides))
    (s0, s1), (l0, l1), (w0, w1) = two(span), two(length), two(width)
    a0, a1 = two(across if across is not None else span)
    row, out = pins // sides, {}
    for n in range(pins):
        k, i = divmod(n, row)
        off = (i - (row - 1) / 2) * pitch
        k = k if sides == 4 else 2 * k
        lo, hi = (s0, s1) if k % 2 == 0 else (a0, a1)

        def foot(tip, long, wide, k=k, off=off):
            flat = box(-tip, off - wide / 2, -tip + long, off + wide / 2)      # on the left, going down
            return affinity.rotate(flat, -90 * k, origin=(0, 0))

        mid = foot((lo + hi) / 4, (l0 + l1) / 2, (w0 + w1) / 2)
        out[str(n + 1)] = mid, foot(hi / 2, max(l1, (hi - lo) / 2 + l1), w1)
    return out


def fits(footprint, feet, least=0.9):
    """Do the feet of a package land on the pads of their number? `feet` is what `leads` gives, or
    {number: (x, y, width, height)}. Returns {"turn": the turn at which it fits best, "findings": [...], and the
    copper beyond the feet in mm at "toe", "heel" and "side", the least of all pads}."""
    feet = {str(n): f if isinstance(f, tuple) and len(f) == 2 else (
        box(f[0] - f[2] / 2, f[1] - f[3] / 2, f[0] + f[2] / 2, f[1] + f[3] / 2),) * 2 for n, f in feet.items()}
    pads = {n: unary_union([outline(p) for p in ps if p.copper]) for n, ps in footprint.numbered().items()}
    pads = {n: s for n, s in pads.items() if not s.is_empty}
    findings = ["pad %s: the footprint has none" % n for n in feet if n not in pads]
    both = [n for n in feet if n in pads]
    if not both:
        return {"turn": 0, "findings": findings}
    # (some have their origin at a pin: the middles of feet and pads are laid on each other)
    def middle(shapes):
        return MultiPoint([q for s in shapes for q in ((s.bounds[0], s.bounds[1]), (s.bounds[2], s.bounds[3]))]
                          ).envelope.centroid.coords[0]

    to, best = middle([pads[n] for n in both]), None
    for turn in (0, 90, 180, 270):
        laid = {n: tuple(affinity.rotate(s, -turn, origin=(0, 0)) for s in f) for n, f in feet.items()}
        x, y = middle([laid[n][0] for n in both])
        laid = {n: tuple(affinity.translate(s, to[0] - x, to[1] - y) for s in f) for n, f in laid.items()}
        on = {n: laid[n][0].intersection(pads[n]).area / laid[n][0].area for n in both}
        if best is None or sum(on.values()) > sum(best[2].values()) + 1e-6:
            best = turn, laid, on
    turn, laid, on = best
    margins = {"toe": [], "heel": [], "side": []}
    for n in both:
        foot, large = laid[n]
        if on[n] < least:
            findings.append("pad %s: only %d %% of the lead lies on it" % (n, 100 * on[n]))
        for m, s in pads.items():
            if m != n and s.intersection(large).area > 1e-4:
                findings.append("lead %s: reaches pad %s" % (n, m))
        (a0, b0, a1, b1), (c0, d0, c1, d1) = foot.bounds, pads[n].bounds
        out = {"left": a0 - c0, "right": c1 - a1, "top": b0 - d0, "bottom": d1 - b1}
        dx, dy = (a0 + a1) / 2 - to[0], (b0 + b1) / 2 - to[1]
        long, high = a1 - a0, b1 - b0                                    # (one that is nearly square points outwards)
        flat = long > high if abs(long - high) > 0.2 * max(long, high) else abs(dx) > abs(dy)
        toe = ("left" if dx < 0 else "right") if flat else ("top" if dy < 0 else "bottom")
        heel = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}[toe]
        margins["toe"].append(out.pop(toe))
        margins["heel"].append(out.pop(heel))
        margins["side"].append(min(out.values()))
    extra = sorted(set(pads) - set(feet))
    return {"turn": turn, "findings": findings, **{k: round(min(v), 3) for k, v in margins.items()},
            **({"pads without a lead": extra} if extra else {})}

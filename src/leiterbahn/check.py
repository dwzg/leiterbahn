"""Is a finished board right? Looks at its geometry only and shares no code with what made it.

A finding is a fact with its place, its measure and its limit. What this checker does not look at
is in Report.unchecked, what the reader could not read in Report.unread: a board without findings
is right as far as was looked.
"""
import math
from dataclasses import dataclass, field

import numpy as np
import shapely
from shapely import STRtree, box
from shapely.geometry import LineString, Point
from shapely.ops import nearest_points

from .layout import FINE, Copper

SLACK = 0.0006          # mm: rounding in files and the polygons that stand for curves. With 0.0002, gaps drawn at
#                               exactly their limit are found by the hundred; with this, one up to 0.001 short passes
TOUCH = 1e-6            # mm: nearer than this is touching
UNCHECKED = ("silkscreen", "webs of solder mask between pads and openings that bare two nets",
             "spokes that tie pads to pours", "slivers and narrow necks", "lengths and pairs",
             "holes across the board's edge", "whether the parts are the right ones")


@dataclass
class Finding:
    kind: str           # "short", "clearance", "open", "loose", "edge", "hole", "holes", "track", "via", "ring",
    #                     "drill", "courtyards", "keepout", "silkscreen" or "outline"
    text: str
    at: tuple = (0.0, 0.0)
    layer: str = ""
    items: tuple = ()   # ids of the objects
    value: float | None = None
    limit: float | None = None


@dataclass
class Report:
    findings: list
    unchecked: list = field(default_factory=list)
    unread: list = field(default_factory=list)

    @property
    def ok(self):
        """Nothing found, and nothing in the board that could not be read."""
        return not self.findings and not self.unread


def _pieces(shapes):
    """The shapes with the large ones cut up, and which shape each piece is of. A pour of a hundred
    thousand corners is slow to measure against each of its neighbours; its pieces are not."""
    out, of = [], []
    todo = [(s, n) for n, s in enumerate(shapes)]
    while todo:
        s, n = todo.pop()
        if s.is_empty:
            continue
        if s.geom_type.startswith(("Multi", "Geometry")):
            todo += [(g, n) for g in s.geoms]
            continue
        x0, y0, x1, y1 = s.bounds
        if s.geom_type != "Polygon" or shapely.get_num_coordinates(s) <= 200 or max(x1 - x0, y1 - y0) < 0.1:
            out.append(s)
            of.append(n)
        elif x1 - x0 > y1 - y0:
            todo += [(s.intersection(box(*b)), n) for b in ((x0, y0, (x0 + x1) / 2, y1), ((x0 + x1) / 2, y0, x1, y1))]
        else:
            todo += [(s.intersection(box(*b)), n) for b in ((x0, y0, x1, (y0 + y1) / 2), (x0, (y0 + y1) / 2, x1, y1))]
    return np.array(out, dtype=object), np.array(of, dtype=int)


def _near(a, b, far):
    """(i, j, gap) for the shapes a[i], b[j] no farther apart than far; with b None among a, each pair once."""
    if not len(a) or (b is not None and not len(b)):
        return []
    cut, of = _pieces(a)
    other, whose = (cut, of) if b is None else _pieces(b)
    i, j = STRtree(other).query(cut, predicate="dwithin", distance=far + TOUCH)
    keep = of[i] < whose[j] if b is None else np.ones(len(i), dtype=bool)
    i, j = i[keep], j[keep]
    gaps = {}
    for p, q, gap in zip(of[i].tolist(), whose[j].tolist(), shapely.distance(cut[i], other[j]).tolist(), strict=True):
        gap = 0.0 if gap < TOUCH else gap
        if gap < gaps.get((p, q), math.inf):
            gaps[p, q] = gap
    return [(p, q, gap) for (p, q), gap in sorted(gaps.items())]


def _place(a, b):
    p, q = nearest_points(a, b)
    return round((p.x + q.x) / 2, 3), round((p.y + q.y) / 2, 3)


def _say(c):
    return "%s%s" % (c.name, " [%s]" % c.net if c.net else "")


def _at_its_pad(tie, other, pads):
    """Does `other` meet the copper of a net tie only by the tie's pad of its own net?"""
    if not tie.tie or not other.net:
        return False
    here = shapely.intersection(tie.shape, other.shape)
    if here.is_empty:
        here = nearest_points(tie.shape, other.shape)[0]
    return any(shapely.distance(p.shape, here) < SLACK for p in pads.get((tie.part, tie.layer, other.net), ()))


def _walls(layout):
    """The copper in plated holes, on the layers where the hole has no copper round it."""
    has = {}
    for c in layout.copper:
        has.setdefault(c.id, {})[c.layer] = c
    out = []
    for h in layout.holes:
        ring = has.get(h.id, {}) if h.id else {}
        like = next(iter(ring.values()), None)
        for n in h.layers if h.plated else ():
            if n not in ring:
                out.append(Copper("wall", h.net, n, h.shape, h.name, h.id, like.part if like else "",
                                  like.clearance if like else None, like.joined if like else frozenset()))
    return out


def _exact(a, b, gap):
    """The gap between two pieces of copper, from the middle lines of tracks and vias where they have one:
    a round end is drawn as a polygon just inside its curve, and two of them are off by twice as much."""
    if gap <= 0 or not (a.path and a.width or b.path and b.width):
        return gap
    lines, less = [], 0.0
    for c in (a, b):
        if c.path and c.width:
            lines.append(LineString(c.path) if len(set(c.path)) > 1 else Point(c.path[0]))
            less += c.width / 2
        else:
            lines.append(c.shape)
    return max(0.0, lines[0].distance(lines[1]) - less)


def clearances(layout):
    """Copper of different nets nearer than the larger of what the two ask for."""
    r, found = layout.rules, []
    pads = {}
    for c in layout.copper:
        if c.kind == "pad":
            pads.setdefault((c.part, c.layer, c.net), []).append(c)
    copper = [*layout.copper, *_walls(layout)]
    for n, layer in enumerate(layout.layers):
        cu = [c for c in copper if c.layer == n]
        shapes = [c.shape for c in cu]
        widest = max([r.clearance, r.default, *r.nets.values(), *r.apart.values(), *(c.clearance or 0.0 for c in cu)])
        for i, j, gap in _near(shapes, None, widest):
            a, b = cu[i], cu[j]
            if (a.net and a.net == b.net) or a.id in b.joined or b.id in a.joined or (a.id and a.id == b.id):
                continue
            if a.kind == b.kind == "drawing" and a.part == b.part and not a.net and not b.net:
                continue                                                   # one drawing in several pieces
            own = [c.clearance for c in (a, b) if c.clearance is not None and c.kind != "pour"]
            limit = max(own) if own else max(r.of(a.net), r.of(b.net))
            if not own:
                limit = min(limit, r.pairs.get(frozenset((a.net, b.net)), limit))
                limit = max(limit, *(c.clearance or 0.0 for c in (a, b) if c.kind == "pour"), 0.0)
            limit = max(limit, r.clearance, r.apart.get(frozenset((a.net, b.net)), 0.0))
            gap = _exact(a, b, gap) if gap < limit + 4 * FINE else gap
            if gap <= 0 or gap < limit - SLACK:
                if _at_its_pad(a, b, pads) or _at_its_pad(b, a, pads):
                    continue
                kind = "short" if gap <= 0 else "clearance"
                found.append(Finding(kind, "%s and %s: %.3f mm apart, %.3f asked for" % (_say(a), _say(b), gap, limit),
                                     _place(a.shape, b.shape), layer, (a.id, b.id), gap, limit))
    return found


def connections(layout):
    """Nets whose copper is in more than one piece: "open" where a pad is cut off, "loose" where the
    piece holds no pad (a track or via that leads nowhere)."""
    up = {}

    def root(i):
        while up.setdefault(i, i) != i:
            up[i] = up[up[i]]
            i = up[i]
        return i

    cu = [c for c in layout.copper if c.net]
    first = {}
    for i in range(len(cu)):                      # an object is one piece on all its layers if its hole is plated
        root(i)
    through = {h.id for h in layout.holes if h.plated and h.id}
    for i, c in enumerate(cu):
        if c.id in through and c.kind in ("pad", "via"):
            up[root(i)] = root(first.setdefault(c.id, i))
    for n in range(len(layout.layers)):
        at = [i for i, c in enumerate(cu) if c.layer == n]
        for a, b, _ in _near([cu[i].shape for i in at], None, 0.0):
            if cu[at[a]].net == cu[at[b]].net:
                up[root(at[a])] = root(at[b])
    pieces = {}
    for i, c in enumerate(cu):
        pieces.setdefault(c.net, {}).setdefault(root(i), []).append(c)
    found = []
    for _, groups in sorted(pieces.items()):
        real = [g for g in groups.values() if any(c.kind == "pad" for c in g)]
        if len(real) > 1:
            real.sort(key=len, reverse=True)
            for g in real[1:]:
                pad = next(c for c in g if c.kind == "pad")
                p = pad.shape.representative_point()
                found.append(Finding("open", "%s is not joined to %s" % (_say(pad), next(
                    c.name for c in real[0] if c.kind == "pad")), (round(p.x, 3), round(p.y, 3)),
                    layout.layers[pad.layer], tuple({c.id for c in g})))
        for g in groups.values():
            if g not in real:
                p = g[0].shape.representative_point()
                found.append(Finding("loose", "%s joined to no pad" % _say(g[0]), (round(p.x, 3), round(p.y, 3)),
                                     layout.layers[g[0].layer], tuple({c.id for c in g})))
    return found


def edges(layout):
    """Copper too near the board's edge or beyond it. An unplated slot is milled like the edge and counts as one."""
    if layout.outline is None:
        return [Finding("outline", "the board's outline is not closed")]
    limit, found = layout.rules.edge, []
    line = layout.outline.boundary
    shapely.prepare(layout.outline)
    for c in layout.copper:
        if c.edge:
            continue
        gap = shapely.distance(c.shape, line) if layout.outline.covers(c.shape) else 0.0
        gap = 0.0 if gap < TOUCH else gap
        if gap <= 0 or gap < limit - SLACK:
            found.append(Finding("edge", "%s: %.3f mm from the board's edge, %.3f asked for" % (_say(c), gap, limit),
                                 _place(c.shape, line), layout.layers[c.layer], (c.id,), gap, limit))
    slots, cu = [h for h in layout.holes if h.slot and not h.plated], [c for c in layout.copper if not c.edge]
    for i, j, gap in _near([h.shape for h in slots], [c.shape for c in cu], limit):
        h, c = slots[i], cu[j]
        if h.id != c.id and (gap <= 0 or gap < limit - SLACK):
            found.append(Finding("edge", "%s: %.3f mm from the slot of %s, %.3f asked for"
                                 % (_say(c), gap, _say(h), limit),
                                 _place(c.shape, h.shape), layout.layers[c.layer], (c.id, h.id), gap, limit))
    return found


def holes(layout):
    """Holes too near foreign copper or each other, too small, or with too thin a ring round them."""
    r, found = layout.rules, []
    hs = layout.holes
    shapes = [h.shape for h in hs]
    far = max([r.hole, *(x.clearance or 0.0 for x in (*hs, *layout.copper) if getattr(x, "kind", "") != "pour")])
    for n, layer in enumerate(layout.layers):
        cu = [c for c in layout.copper if c.layer == n]
        for i, j, gap in _near(shapes, [c.shape for c in cu], far):
            h, c = hs[i], cu[j]
            if n not in h.layers or h.id == c.id or (h.net and h.net == c.net) or h.id in c.joined:
                continue
            limit = max(r.hole, h.clearance or 0.0, c.clearance or 0.0 if c.kind != "pour" else 0.0)
            if gap <= 0 or gap < limit - SLACK:
                found.append(Finding("hole", "%s: %.3f mm from the hole of %s, %.3f asked for"
                                     % (_say(c), gap, _say(h), limit), _place(h.shape, c.shape), layer, (c.id, h.id),
                                     gap, limit))
    for i, j, gap in _near(shapes, None, r.hole_to_hole):
        a, b = hs[i], hs[j]
        if a.id != b.id and not a.slot and not b.slot and set(a.layers) & set(b.layers) and (
                gap <= 0 or gap < r.hole_to_hole - SLACK):
            found.append(Finding("holes", "the holes of %s and %s: %.3f mm apart, %.3f asked for"
                                 % (_say(a), _say(b), gap, r.hole_to_hole), _place(a.shape, b.shape), "", (a.id, b.id),
                                 gap, r.hole_to_hole))
    for h in hs:
        if h.size < r.drill - TOUCH:
            p = h.shape.centroid
            found.append(Finding("drill", "the hole of %s: %.3f mm, at least %.3f asked for"
                                 % (_say(h), h.size, r.drill),
                                 (round(p.x, 3), round(p.y, 3)), "", (h.id,), h.size, r.drill))
    return found


def widths(layout):
    """Tracks, vias and the rings round holes below the least the rules allow."""
    r, found = layout.rules, []
    for c in {c.id or id(c): c for c in layout.copper}.values():
        tests = [("track", c.width, r.track)] if c.kind == "track" else []
        tests += [("via", c.width, r.via)] if c.kind == "via" else []
        tests += [("ring", c.ring, r.ring)] if c.ring is not None else []
        for kind, value, limit in tests:
            if value < limit - TOUCH:
                p = c.shape.representative_point()
                found.append(Finding(kind, "%s: %s %.3f mm, at least %.3f asked for" % (
                    _say(c), {"ring": "ring round the hole", "via": "diameter", "track": "width"}[kind], value, limit),
                    (round(p.x, 3), round(p.y, 3)), layout.layers[c.layer], (c.id,), value, limit))
    return found


def courtyards(layout):
    """Parts that stand on each other."""
    found = []
    for side in ("front", "back"):
        parts = [p for p in layout.parts if getattr(p, side) is not None]
        for i, j, _ in _near([getattr(p, side) for p in parts], None, 0.0):
            a, b = parts[i], parts[j]
            both = getattr(a, side).intersection(getattr(b, side))
            if not both.buffer(-0.005).is_empty:                 # (drawn on a grid, neighbours overlap by a hair)
                p = both.representative_point()
                found.append(Finding("courtyards", "%s and %s overlap" % (a.ref, b.ref), (round(p.x, 3), round(p.y, 3)),
                                     side, (a.id, b.id), math.sqrt(both.area), 0.0))
    return found


def keepouts(layout):
    """Copper where a rule area allows none of its kind."""
    found = []
    for k in layout.keepouts:
        for c in layout.copper:
            if c.kind in k.bans and c.layer in k.layers and c.shape.intersects(k.shape) and \
                    c.shape.intersection(k.shape).area > 1e-6:
                found.append(Finding("keepout", "%s in the area %s" % (_say(c), k.name or "without a name"),
                                     _place(c.shape, k.shape), layout.layers[c.layer], (c.id, k.id)))
    return found


def silkscreen(layout):
    """Print on openings of the solder mask or beyond the edge, and texts that found no place."""
    found = [Finding("silkscreen", "no room for the text " + t) for t in layout.unprinted]
    for n, shapes in enumerate(layout.silk or ()):
        side = ("front", "back")[n]
        bare = STRtree(layout.mask[n])
        for s in shapes:
            for i in bare.query(s, predicate="intersects"):
                if s.intersection(layout.mask[n][i]).area > 1e-4:
                    found.append(Finding("silkscreen", "print on an opening of the solder mask",
                                         _place(s, layout.mask[n][i]), side))
            if layout.outline is not None and s.difference(layout.outline).area > 1e-4:
                found.append(Finding("silkscreen", "print beyond the board's edge", _place(s, layout.outline.boundary),
                                     side))
    return found


def check(layout):
    """All of the above: Report(findings, unchecked)."""
    found = []
    for test in (connections, clearances, edges, holes, widths, courtyards, keepouts, silkscreen):
        found += test(layout)
    lost = {}
    for what, _x, _y in layout.unread:
        lost[what] = lost.get(what, 0) + 1
    unchecked = [u for u in UNCHECKED if u != "silkscreen" or layout.silk is None]
    return Report(found, unchecked, ["%s%s" % (w, " (%d times)" % n if n > 1 else "") for w, n in lost.items()])

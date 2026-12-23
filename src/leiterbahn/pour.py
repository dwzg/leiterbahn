"""Fill the pours of a board: copper round everything foreign, tied to the pads of its own net.

`fill(layout)` turns Layout.pours into copper. It gives way to foreign copper, holes, the board's
edge and rule areas; leaves no neck narrower than the pour's least width; ties pads by spokes or
solid; and drops pieces that reach no pad. It shares no code with check.py, which judges the result.
"""
import dataclasses
import math

import numpy as np
import shapely
from shapely import STRtree
from shapely.geometry import Polygon
from shapely.geometry.polygon import orient

from .layout import FINE, Copper

TRUE = 0.0005           # mm: how far a curve round something may be off the true one, always to the safe side
SLIM = 0.0003           # mm: corners that matter less than this are left out of the finished copper
SAFE = 0.0002           # mm: kept on top of every clearance, against rounding
HAIR = 0.0025           # mm: a gap of exactly the least width loses up to twice this to the above, and is still filled;
#                          pours of one net overlap by it
REACH = 0.005           # mm: how far a spoke goes beyond the gap, on top of half the pour's least width
ROUGH = 0.002           # mm: how true the copper of one pour is seen by the next, on top of the clearance
NEAR = 0.01             # mm: a spoke whose end is this near to the filled ground reaches it


def _grow(shapes, by):
    """The union of the shapes, each grown by at least `by`."""
    shapes = np.asarray(shapes, dtype=object)
    if not len(shapes):
        return Polygon()
    by += FINE + 2 * SLIM + SAFE                                  # (the shapes lie inside their true curves)
    n = max(2, math.ceil(math.pi / 4 / math.acos(1 - min(TRUE / by, 0.29))))
    grown = shapely.buffer(shapes, by / math.cos(math.pi / 4 / n), quad_segs=n)
    return shapely.union_all(shapely.simplify(grown, SLIM))


def _parts(shape):
    return [g for g in shapely.get_parts(shape) if g.geom_type == "Polygon" and g.area > 1e-6]


def _opened(shape, least, crumbs=False):
    """What of the shape a disc of the least width can reach; without crumbs unless they are asked for."""
    r = least / 2 - HAIR
    if r <= 0:
        return shape
    n = max(2, math.ceil(math.pi / 4 / math.acos(1 - min(TRUE / r, 0.29))))
    core = [g for g in _parts(shape.buffer(-r / math.cos(math.pi / 4 / n), n))
            if crumbs or max(g.bounds[2] - g.bounds[0], g.bounds[3] - g.bounds[1]) > least]
    return shapely.union_all(core).buffer(r, n) if core else Polygon()


def _cornered(shape, how, radius):
    """The shape with its outer corners rounded or cut off; `radius` is less where an edge is too short."""
    def ring(line):
        pts = [np.array(p) for p in line.coords[:-1]]
        out = []
        for a, p, b in zip(pts[-1:] + pts[:-1], pts, pts[1:] + pts[:1], strict=True):
            u, v = a - p, b - p
            la, lb = np.hypot(*u), np.hypot(*v)
            u, v = u / la, v / lb
            wide = math.acos(max(-1.0, min(1.0, float(u @ v))))                       # the angle between the edges
            if u[0] * v[1] - u[1] * v[0] >= 0 or wide > math.pi - 0.01 or wide < 0.01:    # an inner corner, or none
                out.append(p)
                continue
            back = min(radius if how == "cut" else radius / math.tan(wide / 2), la / 2, lb / 2)
            if how == "cut":
                out += [p + u * back, p + v * back]
                continue
            r = back * math.tan(wide / 2)
            mid = p + (u + v) / np.hypot(*(u + v)) * r / math.sin(wide / 2)
            a0, sweep = math.atan2(*(p + u * back - mid)[::-1]), math.pi - wide
            n = max(1, math.ceil(sweep / (2 * math.acos(1 - min(TRUE / max(r, TRUE), 0.5)))))
            out += [mid + r * np.array([math.cos(a0 + sweep * k / n), math.sin(a0 + sweep * k / n)])
                    for k in range(n + 1)]
        return out

    done = []
    for g in _parts(shape):
        g = orient(g)
        done.append(Polygon(ring(g.exterior), [ring(h) for h in g.interiors]).buffer(0))
    return shapely.union_all(done)


def _spokes(pad, gap, width, reach):
    """The four spokes of a pad as (polygon, the middle of its outer end)."""
    j = pad.join
    t = math.radians(j.turn if j else 0.0)
    c, s = math.cos(t), math.sin(t)
    pts = shapely.get_coordinates(pad.shape) @ np.array([[c, s], [-s, c]])           # into the pad's own frame
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    mid, half = (lo + hi) / 2, (hi - lo) / 2 + gap + reach
    back = np.array([[c, -s], [s, c]])
    angle = math.radians(j.angle if j else 0.0)
    w, h = hi - lo
    circle = abs(w - h) < 4 * FINE and abs(pad.shape.area - math.pi / 4 * w * h) < 0.01 * pad.shape.area
    out = []
    for k in range(4):
        d = np.array([math.cos(angle + k * math.pi / 2), math.sin(angle + k * math.pi / 2)])
        d[np.abs(d) < 1e-9] = 0.0
        if circle:
            end, side = d * half[0], np.array([-d[1], d[0]]) * width / 2
        else:
            far = [half[i] / abs(d[i]) if d[i] else math.inf for i in (0, 1)]
            i = int(far[1] < far[0])                                                  # the side of the box it meets
            end, side = d * far[i], np.zeros(2)
            side[1 - i] = width / 2 / abs(d[i])
        out.append((Polygon([(mid + q) @ back for q in (side, -side, end - side, end + side)]), (mid + end) @ back))
    return out


class _Bed:
    """One pour on one layer: all that does not depend on the other pours."""

    def __init__(self, layout, pour, layer, items, board):
        self.pour, self.layer = pour, layer
        kin = [p for p in layout.pours if p is not pour and p.net == pour.net and layer in p.layers]
        kept = [c for c in items.layers.get(layer, ()) if c.kind == "pour" and c.net == pour.net
                and not pour.shape.contains(c.shape)]               # (from a pour that is not in the layout's list)
        whole, more = pour.shape, [p.shape for p in kin + kept if p.shape.intersects(pour.shape)]
        if more:                                            # no corners and no gap where pours of one net meet
            whole = shapely.union_all([whole, *more])
        whole = whole.intersection(board) if board is not None else whole
        smooth = _cornered(whole, pour.corner, pour.radius) if pour.corner and pour.radius else whole
        self.area = smooth.intersection(pour.shape)
        self.wide = smooth.intersection(pour.shape.buffer(pour.least)) if more else self.area
        box = shapely.box(*pour.shape.bounds)
        cuts, thermal, self.spokes, bores = {}, {}, [], []
        rules = layout.rules
        for c in items.near(layer, box):
            limit = self.limit(rules, c)
            if c.net != pour.net or not c.net:
                if not items.tied(c, pour.net):
                    cuts.setdefault(limit, []).append(c.shape)
                continue
            if c.kind != "pad":
                continue
            j = c.join
            how = j.how if j and j.how else pour.join
            if how == "plated":
                how = "solid" if c.ring is None else "spokes"         # (only plated pads have a ring)
            if how == "none":
                thermal.setdefault(max(pour.clearance, rules.clearance), []).append(c.shape)
            elif how == "spokes" and c.shape.intersects(self.area):
                gap = j.gap if j and j.gap else pour.gap
                width = max(j.width, pour.least) if j and j.width else pour.spoke
                thermal.setdefault(gap, []).append(c.shape)
                bores += [h.shape for h in items.bores.get(c.id, ())]
                width = min(width, items.minor(c))
                if width >= pour.least - 1e-9:
                    self.spokes += _spokes(c, gap, width, REACH + pour.least / 2)
        for h in items.holes_near(layer, box):
            here = items.at.get((h.id, layer)) if h.id else None
            if h.net and h.net == pour.net and (here or h.kind == "via"):
                continue
            limit = rules.hole if h.clearance is None else max(h.clearance, rules.clearance, rules.hole)
            if h.plated:
                own = here or items.any.get(h.id)
                if own or h.clearance is None:
                    limit = max(limit, self.limit(rules, own) if own else max(rules.of(h.net), pour.clearance))
            elif h.slot:
                limit = max(limit, rules.edge)
            cuts.setdefault(limit, []).append(h.shape)
        if layout.outline is not None:
            cuts.setdefault(rules.edge, []).append(layout.outline.boundary)
        bans = [k.shape for k in layout.keepouts if "pour" in k.bans and layer in k.layers and k.shape.intersects(box)]
        self.cuts = shapely.union_all([_grow(s, by) for by, s in cuts.items()] + [_grow(bans, 0.0)])
        self.bare = self.wide.difference(shapely.union_all([_grow(s, by) for by, s in thermal.items()]))
        self.bores = shapely.union_all(bores)

    def limit(self, rules, c):
        """The clearance this pour owes a piece of copper."""
        apart = rules.apart.get(frozenset((self.pour.net, c.net)), 0.0)
        if c.clearance is not None and c.kind != "pour":
            return max(c.clearance, rules.clearance, apart)
        return max(apart, rules.of(self.pour.net), rules.of(c.net), self.pour.clearance, c.clearance or 0.0,
                   rules.clearance)

    def fill(self, foreign, kin):
        """Its pieces beside the copper of the pours that go before it: [(limit, shape)] and shapes."""
        least = self.pour.least
        around = shapely.box(*self.pour.shape.bounds)
        # (pours are large and full of corners: only what is near, and drawn a little coarser)
        foreign = [(by + ROUGH, shapely.simplify(s.intersection(around.buffer(by + 0.1)), ROUGH)) for by, s in foreign]
        cuts = shapely.union_all([self.cuts, *(_grow([s], by) for by, s in foreign)])
        rest = self.bare.difference(cuts)
        if self.spokes:
            ends = shapely.points([e for _, e in self.spokes])
            bars = np.array([s for s, _ in self.spokes], dtype=object)
            good = np.zeros(len(ends), dtype=bool)
            ground = _parts(_opened(rest, least, crumbs=True))
            end, piece = STRtree(ground).query(ends, predicate="dwithin", distance=NEAR)
            for k, g in enumerate(ground):                  # a crumb is worth reaching where spokes meet in it
                here = end[piece == k]
                if len(here) > 1 or len(here) and max(g.bounds[2] - g.bounds[0], g.bounds[3] - g.bounds[1]) > 2 * least:
                    good[here] = True
            i, j = STRtree(bars).query(ends, predicate="intersects")        # the end of i is in the bar j
            pairs = set(zip(i.tolist(), j.tolist(), strict=True))
            for a, b in pairs:
                if a != b and (b, a) in pairs:
                    good[a] = True
            rest = shapely.union_all([rest, shapely.union_all(bars[good]).intersection(self.wide).difference(cuts)])
        done = _opened(rest, least)
        if self.wide is not self.area:
            done = done.intersection(self.area)
        if not self.bores.is_empty:
            done = done.difference(self.bores)
        if kin:
            done = done.difference(shapely.union_all(kin).buffer(-HAIR))
            done = shapely.union_all([g for g in _parts(done) if not g.buffer(HAIR - least / 2).is_empty])
        return _parts(shapely.simplify(done, SLIM, preserve_topology=False))


class _Items:
    """The copper and holes of a board but for what its pours made, ready to be looked up by place."""

    def __init__(self, layout):
        ids = {p.id for p in layout.pours if p.id}
        self.copper = [c for c in layout.copper if not (c.kind == "pour" and c.id in ids)]
        self.layers = {}
        for c in self.copper:
            self.layers.setdefault(c.layer, []).append(c)
        self.trees = {n: STRtree([c.shape for c in cu]) for n, cu in self.layers.items()}
        self.holes, self.bores, self.at, self.any = layout.holes, {}, {}, {}
        for h in layout.holes:
            if h.plated and h.id:
                self.bores.setdefault(h.id, []).append(h)
        for c in self.copper:
            if c.id:
                self.at[c.id, c.layer] = self.any[c.id] = c
        self.hole_tree = STRtree([h.shape for h in layout.holes])
        self.far = max([0.0, layout.rules.clearance, layout.rules.hole, layout.rules.edge, layout.rules.default,
                        *layout.rules.nets.values(), *layout.rules.apart.values(),
                        *(c.clearance or 0.0 for c in self.copper),
                        *(p.clearance for p in layout.pours)]) + 0.1
        self.pads = {}
        for c in self.copper:
            if c.kind == "pad" and c.part:
                self.pads.setdefault((c.part, c.layer), []).append(c)

    def near(self, layer, box):
        if layer not in self.layers:
            return []
        return [self.layers[layer][i] for i in sorted(self.trees[layer].query(box.buffer(self.far)))]

    def holes_near(self, layer, box):
        return [self.holes[i] for i in sorted(self.hole_tree.query(box.buffer(self.far)))
                if layer in self.holes[i].layers]

    def tied(self, c, net):
        """Is it the drawn copper of a net tie, standing on a pad of this net?"""
        return bool(net) and c.kind == "drawing" and bool(c.tie or c.joined) and any(
            p.net == net and p.shape.intersects(c.shape) for p in self.pads.get((c.part, c.layer), ()))

    def minor(self, pad):
        """The pad's lesser width."""
        t = math.radians(pad.join.turn if pad.join else 0.0)
        c, s = math.cos(t), math.sin(t)
        pts = shapely.get_coordinates(pad.shape) @ np.array([[c, s], [-s, c]])
        return float(np.ptp(pts, axis=0).min()) + 2 * FINE


class _Net:
    """Which pieces of pours reach a pad, over tracks, vias and each other."""

    def __init__(self, items, net):
        self.up, self.cu = {}, [c for c in items.copper if c.net == net]
        self.real = [i for i, c in enumerate(self.cu) if c.kind == "pad"]
        self.trees, first = {}, {}
        for i, c in enumerate(self.cu):
            if c.id in items.bores and c.kind in ("pad", "via"):
                self.tie(first.setdefault(c.id, i), i)
            self.trees.setdefault(c.layer, []).append(i)
        for n, at in list(self.trees.items()):
            tree = STRtree([self.cu[i].shape for i in at])
            self.trees[n] = tree, at
            for a, b in tree.query([self.cu[i].shape for i in at], predicate="intersects").T.tolist():
                self.tie(at[a], at[b])

    def root(self, i):
        while self.up.setdefault(i, i) != i:
            self.up[i] = self.up[self.up[i]]
            i = self.up[i]
        return i

    def tie(self, a, b):
        self.up[self.root(a)] = self.root(b)

    def loose(self, pieces):
        """The keys of the pieces {key: (layer, shape)} that reach no pad."""
        before = dict(self.up)
        keys, by = list(pieces), {}
        for k in keys:
            by.setdefault(pieces[k][0], []).append(k)
            self.root(k)
        for n, ks in by.items():
            shapes = [pieces[k][1] for k in ks]
            if n in self.trees:
                tree, at = self.trees[n]
                for a, b in tree.query(shapes, predicate="intersects").T.tolist():
                    self.tie(ks[a], at[b])
            for a, b in STRtree(shapes).query(shapes, predicate="intersects").T.tolist():
                self.tie(ks[a], ks[b])
        real = {self.root(i) for i in self.real}
        out = {k for k in keys if self.root(k) not in real}
        self.up = before
        return out


def fill(layout):
    """The copper of every pour of a layout, as Copper. What an earlier filling left in the layout is not looked at."""
    items = _Items(layout)
    order = sorted(range(len(layout.pours)), key=lambda i: -layout.pours[i].rank)          # (keeps equals in order)
    before = {i: order[:k] for k, i in enumerate(order)}
    beds = {(i, n): _Bed(layout, layout.pours[i], n, items, layout.outline)
            for i in order for n in layout.pours[i].layers}
    done = {}

    def lay(i, n):
        pour, foreign, kin = layout.pours[i], [], []
        for j in before[i]:
            other = layout.pours[j]
            if (j, n) not in done or not other.shape.intersects(pour.shape.buffer(items.far)):
                continue
            if other.net == pour.net and pour.net:
                kin += done[j, n] if other.rank > pour.rank else []
            else:
                other = Copper("pour", other.net, n, None, "", clearance=other.clearance)
                limit = beds[i, n].limit(layout.rules, other)
                foreign += [(limit, s) for s in done[j, n]]
        done[i, n] = beds[i, n].fill(foreign, kin)

    for i in order:
        for n in layout.pours[i].layers:
            lay(i, n)
    nets = {net: _Net(items, net) for net in {p.net for p in layout.pours} if net}
    todo, dropped = set(done), {}
    while todo:                                 # pieces that reach no pad go; what lay below them fills their place
        gone = {}
        for net, graph in nets.items():
            mine = [k for k in done if layout.pours[k[0]].net == net]
            if not todo & set(mine):
                continue
            loose = graph.loose({(*k, m): (k[1], s) for k in mine for m, s in enumerate(done[k])})
            for i in {k[0] for k in mine}:
                pieces = {(i, n, m) for n in layout.pours[i].layers for m in range(len(done[i, n]))}
                if pieces <= loose:                                         # it reaches nothing at all: that is meant
                    continue
                keep = layout.pours[i].islands
                drop = {k for k in pieces & loose if keep is None or Polygon(done[i, k[1]][k[2]].exterior).area < keep}
                for n in {k[1] for k in drop}:
                    was = shapely.union_all([done[i, n][m] for m in range(len(done[i, n])) if (i, n, m) in drop])
                    done[i, n] = [s for m, s in enumerate(done[i, n]) if (i, n, m) not in drop]
                    if (i, n) not in dropped or not dropped[i, n].buffer(HAIR).covers(was):
                        dropped[i, n] = gone[i, n] = was
        todo = {(j, n) for (i, n), was in gone.items() for j in order[order.index(i) + 1:] if (j, n) in done
                and layout.pours[j].shape.dwithin(was, items.far)}
        for i in order:
            for n in layout.pours[i].layers:
                if (i, n) in todo:
                    lay(i, n)
    return [Copper("pour", layout.pours[i].net, n, s, layout.pours[i].name or "pour", layout.pours[i].id,
                   clearance=layout.pours[i].clearance or None) for i, n in done for s in done[i, n]]


def filled(layout):
    """The layout with its pours filled anew."""
    ids = {p.id for p in layout.pours if p.id}
    return dataclasses.replace(layout, copper=[c for c in layout.copper if not (c.kind == "pour" and c.id in ids)]
                               + fill(layout))



"""The tracks of a board: a layout as a problem for `leiterbahn-route`, and its answer as tracks and vias.

Pours count as connections. The router is told what hangs together in a pour as it is filled now, and lays a track
only where other tracks have cut that. Then the pours are filled again round the new tracks, and what is
still apart is routed in a further pass. Inner layers that pours fill for the most part are planes: no tracks
there, and what is not on them reaches them by a via.

The pads of a `path` are joined first, by tracks of their own whatever pour is there, and an area to be `clear` is
closed to other nets then. Of the other requirements `length` makes a net's way dearer, `width` sets the least width,
and the nets of a `gap` keep apart where they find a way to. Whether that was enough, leiterbahn.verdict says; nothing
here is taken for granted.
"""
import dataclasses
import math
import os

import shapely
import shapely.ops
from shapely import STRtree

from . import solver
from .footprint import layer_indices
from .layout import cover
from .result import Track, Via, draw
from .verdict import hull

VIA = 3.0               # what a via costs, mm of track
FIRST = 30.0            # the same for what a `path` joins, where vias are counted
TIGHT = 10.0            # mm: ways that may be no longer are laid before all others
OUT = 0.5               # mm round a pad that stay open for its own net where an area is closed to others
ROOM = 0.8              # mm that tracks keep from a plated pad that hangs in a pour by its spokes, where they can
PLANE = 0.5             # an inner layer filled by more than this share of the board is a plane
ROUNDS = 30             # after so many rounds of the router a freer way of routing is tried
COARSE = 0.01           # mm by which the outline of a pour may be off for the router; it is filled again after it
RACE = 4                # orders of the nets tried then
CELLS = 6e6             # the grid is 0.05 mm where that makes no more cells than this, else 0.1 mm


def _box(shape):
    """(box, angle) of the smallest rectangle round a shape, along the board's axes where that is as small."""
    x0, y0, x1, y1 = shape.bounds
    turned = shape.minimum_rotated_rectangle
    if turned.geom_type != "Polygon" or (x1 - x0) * (y1 - y0) < 1.002 * turned.area:
        return (x0, y0, x1, y1), 0.0
    (a, b, c, _), m = list(turned.exterior.coords)[:4], turned.centroid
    w, h = math.dist(a, b), math.dist(b, c)
    return (m.x - w / 2, m.y - h / 2, m.x + w / 2, m.y + h / 2), -math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))


def outlines(shape, high=0.1):
    """A piece of copper as the router knows it: boxes, turned or not, and lines with round ends, that cover it."""
    if shape.geom_type != "Polygon":
        return [o for p in getattr(shape, "geoms", ()) if p.area > 0 for o in outlines(p, high)]
    box, angle = _box(shape)
    w, h = box[2] - box[0], box[3] - box[1]
    r, (mx, my) = min(w, h) / 2, ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
    if abs(shape.area - (w * h - (4 - math.pi) * r * r)) < 0.004 * w * h:                    # a circle or an oval
        c, s = math.cos(math.radians(-angle)), math.sin(math.radians(-angle))
        x, y = ((w / 2 - r) * c, (w / 2 - r) * s) if w > h else (-(h / 2 - r) * s, (h / 2 - r) * c)
        return [dict(seg=[mx - x, my - y, mx + x, my + y], r=r)]
    if shape.area > 0.78 * w * h:
        return [dict(box=list(box), angle=angle)]
    return [dict(box=list(b)) for b in cover(shape, high)]


def _line(polygon):
    """A polygon with its openings as one line round all: an opening is reached and left by the same way. True to COARSE
    only: a pour has tens of thousands of corners, and the router looks through them again and again."""
    polygon = polygon.simplify(COARSE)
    out = list(polygon.exterior.coords)
    for ring in polygon.interiors:
        out += [*ring.coords, out[0]]
    return [[x, y] for x, y in out]


class _Item:
    """A pad, track or via with all its layers: what the router takes for one."""

    def __init__(self, net, kind, name):
        self.net, self.kind, self.name = net, kind, name
        self.on, self.hole, self.clearance, self.path, self.width, self.plated = {}, 0.0, None, None, 0.0, False

    def shapes(self, index):
        """As shapes on the routing layers {layer: number}."""
        groups = {}
        for layer, shape in self.on.items():
            if layer in index:
                same = next((k for k in groups if k is shape or k.equals(shape)), None)
                groups.setdefault(shape if same is None else same, []).append(index[layer])
        out = []
        for shape, layers in groups.items():
            if self.path:
                own = [dict(seg=[*a, *b], r=self.width / 2) for a, b in zip(self.path, self.path[1:], strict=False)]
                own = own or [dict(seg=[*self.path[0]] * 2, r=self.width / 2)]
            else:
                own = outlines(shape)
            out += [dict(o, layers=sorted(layers), hole=0.0, pad=self.kind == "pad") for o in own]
        if self.hole and out:
            out[0]["hole"] = self.hole
        return out


def _items(layout):
    """{id: _Item} of all copper but pours, and holes without copper as (shape, radius)."""
    items, bare = {}, []
    for n, c in enumerate(layout.copper):
        if c.kind != "pour":
            it = items.setdefault(c.id or n, _Item(c.net, c.kind, c.name))
            it.on[c.layer] = c.shape if c.layer not in it.on else it.on[c.layer].union(c.shape)
            it.clearance = c.clearance
            if c.kind in ("track", "via"):
                it.path, it.width = c.path, c.width
    for h in layout.holes:
        x0, y0, x1, y1 = h.shape.bounds
        if h.id in items and items[h.id].on:
            items[h.id].hole, items[h.id].plated = h.size / 2, h.plated
        if h.id not in items or not h.plated:
            bare.append((h.shape, max(x1 - x0, y1 - y0) / 2, h.net))
    return items, bare


class _Groups:
    """What hangs together."""

    def __init__(self):
        self.up = {}

    def root(self, a):
        self.up.setdefault(a, a)
        while self.up[a] != a:
            self.up[a] = self.up[self.up[a]]
            a = self.up[a]
        return a

    def join(self, a, b):
        self.up[self.root(a)] = self.root(b)


def planes(layout, few=False):
    """The inner layers that pours fill for the most part. few: of these only the fullest one of each net."""
    area, last = {}, len(layout.layers) - 1
    for c in layout.copper:
        if c.kind == "pour" and 0 < c.layer < last:
            of = area.setdefault(c.layer, {})
            of[c.net] = of.get(c.net, 0.0) + c.shape.area
    full = {n for n, of in area.items() if sum(of.values()) > PLANE * layout.outline.area}
    if few:                                              # (of equals the one nearest to a face: most tracks run there)
        nets = {net for n in full for net in area[n]}
        full = {max((n for n in full if net in area[n]), key=lambda n: (round(area[n][net]), -min(n, last - n), -n))
                for net in nets}
    return full


def apart(layout):
    """{net: number of pieces its pads are in}, for the nets in more than one, pours counted as filled."""
    items, _ = _items(layout)
    groups, by_net = _joined(layout, items, range(len(layout.layers)))
    return {net: n for net, mine in by_net.items()
            if (n := len({groups.root(i) for i in mine if items[i].kind == "pad"})) > 1}


def _joined(layout, items, solid):
    """Which items touch, and which hang in one pour on a layer of `solid`: (_Groups, {net: [id]})."""
    groups, by_net = _Groups(), {}
    for i, it in items.items():
        if it.net:
            by_net.setdefault(it.net, []).append(i)
    pours = {}
    for k, c in enumerate(layout.copper):
        if c.kind == "pour" and c.layer in solid:
            pours.setdefault(c.net, []).append((("pour", k), c.layer, c.shape))
    for net, mine in by_net.items():
        for layer in range(len(layout.layers)):
            here = [(i, items[i].on[layer]) for i in mine if layer in items[i].on]
            here += [(k, s) for k, n, s in pours.get(net, ()) if n == layer]
            if len(here) > 1:
                shapes = [s for _, s in here]
                a, b = STRtree(shapes).query(shapes, predicate="intersects")
                for x, y in zip(a.tolist(), b.tolist(), strict=True):
                    if x < y:
                        groups.join(here[x][0], here[y][0])
        for i in mine:
            groups.root(i)
    return groups, by_net


def _sides(model):
    """({net: "quiet" or "noisy"}, how far apart) from the gaps asked for, as far as two sides can hold them."""
    role, far = {}, 0.0
    for r in model.requirements:
        if r.kind != "gap" or not r.limit:
            continue
        a, b = [{role[n] for n in names if n in role} for names in (r.of, r.to)]
        first = "noisy" if "noisy" in a or "quiet" in b else "quiet"
        second = "quiet" if first == "noisy" else "noisy"
        if a <= {first} and b <= {second}:                             # (else the verdict will have to say so)
            role.update({n: first for n in r.of} | {n: second for n in r.to})
            far = max(far, r.limit)
    return role, far


def _first(model, short):
    """The pads that a `path` joins, as [(net, [pads], weight)]: those that hang together by such ways are laid as one.
    short: only ways of at most TIGHT mm, else all."""
    groups, on, least = _Groups(), {p: n for n, net in model.nets.items() for p in net.pads}, {}
    ways = [r for r in model.requirements if r.kind == "path" and on.get(r.of[0]) and on[r.of[0]] == on.get(r.to[0])
            and (r.limit <= TIGHT or not short)]
    for r in ways:
        groups.join(r.of[0], r.to[0])
    # what may run through an area kept for some nets has to do so before it is closed
    filled = {f.net for f in model.fills}
    for r in model.requirements:
        here = {}
        for pad in r.of if r.kind == "clear" else ():
            if on.get(pad) in r.to and on[pad] not in filled:
                here.setdefault(on[pad], []).append(pad)
        for pads in here.values():
            for pad in pads[1:]:
                groups.join(pads[0], pad)
    out = {}
    for pad in groups.up:
        out.setdefault(groups.root(pad), []).append(pad)
    for r in ways:
        root = groups.root(r.of[0])
        least[root] = min(r.limit, least.get(root, math.inf))
    return sorted((on[root], sorted(pads), max(1.0, 2 * TIGHT / least.get(root, math.inf)))
                  for root, pads in out.items())


def _closed(layout, model, first):
    """[(layer, shape)] that no track or via may enter, for the areas to be `clear`. Where nets without a fill are
    allowed in one, theirs are the first ones laid, and only after them it is closed, but for the way out of their
    own pads."""
    out, pads, filled = [], {}, {f.net for f in model.fills}
    for c in layout.copper:
        if c.kind == "pad":
            pads.setdefault(c.name, []).append(c)
    for r in model.requirements:
        if r.kind != "clear" or first and not set(r.to) <= filled:
            continue
        area = hull([c for name in r.of for c in pads.get(name, ())]).buffer(r.limit or 0.0)
        for n in layer_indices(r.layers, layout.layers):
            ways = [c.shape.buffer(OUT) for c in layout.copper if c.kind == "pad" and c.net in r.to and c.layer == n]
            out.append((n, area.difference(shapely.union_all(ways))))
    return [(n, s) for n, s in out if not s.is_empty]


def problem(layout, model, narrow=False, step=None, few=False, rounds=ROUNDS, first=()):
    """(problem for leiterbahn-route, the copper layers it lays tracks on) for a layout with its pours filled.
    narrow: a connection without a way at its width may be as narrow as the manufacturer allows, not only as narrow as
    the usual track. first: what `_first` says is to be joined now, and nothing else. few: tracks may also run through
    inner layers that are poured, but for one of each net."""
    rules, limits, usual = layout.rules, model.limits, model.usual
    inner = planes(layout, few)
    routing = [n for n in range(len(layout.layers)) if n not in inner]
    index = {n: k for k, n in enumerate(routing)}
    items, bare = _items(layout)
    groups, by_net = _joined(layout, items, inner)
    board = layout.outline
    area = list(board.bounds)
    if step is None:
        cells = (area[2] - area[0]) * (area[3] - area[1]) * len(routing) / 0.05 ** 2
        step = 0.05 if cells < CELLS else 0.1

    wide = {n for r in model.requirements if r.kind == "width" for n in r.of}
    least = {n: max(r.limit for r in model.requirements if r.kind == "width" and n in r.of) for n in wide}
    short = {n for r in model.requirements if r.kind == "length" for n in r.of}
    role, far = _sides(model)
    biggest = max([usual.via[0], *(n.via[0] for n in model.nets.values() if n.via)])
    drill = max([usual.via[1], *(n.via[1] for n in model.nets.values() if n.via)])
    keep = lambda net: max(rules.clearance, rules.of(net))                                    # noqa: E731

    def owes(it):
        return keep(it.net) if it.clearance is None else max(it.clearance, rules.clearance)

    def base_of(net):
        width = max(model.nets[net].track or usual.track, least.get(net, 0.0))
        thin = max(limits.track, 0.01) if narrow else min(width, usual.track)
        return dict(name=net, width=width, narrow=min(width, max(thin, least.get(net, 0.0))),
                    role=role.get(net, "none"), clearance=keep(net), weight=3.0 if net in short else 1.0)

    nets, routed, rooms, held = [], set(), [], set()
    own = set()
    if first:
        bound, _ = _joined(layout, items, ())
    for net, pads, weight in first:
        ids = {}
        for i in by_net.get(net, ()):
            ids.setdefault(bound.root(i), []).append(i)
        ids = [of for of in ids.values() if any(items[i].kind == "pad" and items[i].name in pads for i in of)]
        shapes = [s for of in ids if (s := [s for i in of for s in items[i].shapes(index)])]
        if len(shapes) > 1:
            nets.append(dict(base_of(net), pieces=shapes, pours=[], weight=weight))
            own |= {i for of in ids for i in of}
    pours = {}
    for k, c in enumerate(layout.copper):
        if c.kind == "pour" and c.net:
            pours.setdefault(c.net, []).append((k, c))
    trees = {}
    for net, mine in sorted(by_net.items()) if not first else ():
        if net not in model.nets:
            continue
        pieces = {}
        for i in mine:
            pieces.setdefault(groups.root(i), []).append(i)
        hangs = []                                                     # the pours on layers with tracks: (copper, ids)
        for _, c in pours.get(net, ()):
            if c.layer in index:
                on = [i for i in mine if c.layer in items[i].on]
                tree = trees.setdefault((net, c.layer), STRtree([items[i].on[c.layer] for i in on]))
                hangs.append((c, {on[j] for j in tree.query(c.shape, predicate="intersects").tolist()}))
        for c, ids in hangs:
            rooms += [dict(o, layers=[index[c.layer]], room=ROOM) for i in sorted(ids, key=str)
                      if items[i].kind == "pad" and items[i].plated for o in outlines(items[i].on[c.layer])]
        # of several pours on planes that no copper joins, the largest is the plane
        islands = [(k, c) for k, c in pours.get(net, ()) if c.layer in inner]
        main = max(islands, key=lambda p: (p[1].shape.area, -p[0]), default=None)
        root = groups.root(("pour", main[0])) if main else None
        polygons = [_line(p) for k, c in islands if groups.root(("pour", k)) == root
                    for p in getattr(c.shape, "geoms", [c.shape])]
        left = [ids for r, ids in sorted(pieces.items(), key=lambda p: str(p[1][0])) if not main or r != root]
        if not main and len(left) < 2 or not left:
            continue
        routed.add(net)
        base = base_of(net)
        shapes = [[s for i in ids for s in items[i].shapes(index)] for ids in left]
        left = [ids for ids, s in zip(left, shapes, strict=True) if s]
        shapes = [s for s in shapes if s]
        if main:
            held.update(pieces.get(root, ()))
            nets += [dict(base, pieces=[s], plane=polygons) for s in shapes]
            continue
        filled = [dict(layer=index[c.layer], outline=_line(c.shape), pieces=on, width=_least(layout, c),
                       clearance=max(c.clearance or 0.0, keep(net)))
                  for c, ids in hangs if len(on := [p for p, own in enumerate(left) if ids & set(own)]) > 1]
        nets.append(dict(base, pieces=shapes, pours=filled))
    fixed = [dict(s, clearance=owes(it), role=role.get(it.net, "none")) for i, it in items.items()
             if (it.net not in routed or i in held) and i not in own for s in it.shapes(index)]
    every = list(range(len(routing)))
    for shape, r, _ in bare:
        if r > 0 and abs(shape.area - math.pi * r * r) > 0.05 * shape.area:                                  # a slot
            fixed += [dict(o, layers=every, clearance=rules.hole) for o in outlines(shape)]
        else:
            m = shape.centroid
            fixed.append(dict(seg=[m.x, m.y, m.x, m.y], r=r, hole=r, layers=every, clearance=rules.hole))
    if board.area < 0.99999 * board.envelope.area:                                 # the edge is more than a rectangle
        for ring in (g for p in getattr(board, "geoms", [board]) for g in (p.exterior, *p.interiors)):
            line = list(ring.simplify(0.002).coords)
            fixed += [dict(seg=[*a, *b], r=0.002, layers=every, clearance=rules.edge)
                      for a, b in zip(line, line[1:], strict=False)]
    keepouts = [dict(box=list(b), layers=[index[n] for n in k.layers if n in index], tracks="track" in k.bans,
                     vias="via" in k.bans)
                for k in layout.keepouts if k.bans & {"track", "via"} for b in cover(k.shape, 0.2)]
    keepouts += [dict(box=list(b), layers=[index[n]], tracks=True, vias=True)
                 for n, shape in (*_bare(layout), *_closed(layout, model, bool(first))) if n in index
                 for b in cover(shape, 0.2)]
    return dict(box=area, step=step, layers=len(routing), via=dict(d=biggest, hole=drill, cost=FIRST if first else VIA),
                hole_clear=rules.hole, hole_to_hole=rules.hole_to_hole, edge=area, edge_clear=rules.edge,
                keepouts=[k for k in keepouts if k["layers"]], fixed=fixed, rooms=rooms, nets=nets,
                apart=far, shy=20.0 if role else 3.0,
                max_iter=rounds), routing


def _bare(layout):
    """[(copper layer, shape)] of openings in the mask that are not for a pad: a track there would lie bare."""
    out = []
    for n, side in ((0, 0), (len(layout.layers) - 1, 1)):
        pads = STRtree([c.shape for c in layout.copper if c.kind == "pad" and c.layer == n])
        for shape in layout.mask[side]:
            if not len(pads.query(shape, predicate="intersects")):
                out.append((n, shape))
    return out


def _least(layout, copper):
    """The least width of the pour this copper is of."""
    return next((p.least for p in layout.pours if p.id == copper.id), 0.2)


def _snap(shape, p):
    """Where a track that ends at p has to end to be joined: on a track's line, in a round pad's or via's middle.
    In any other pad it is joined where it is."""
    if not shape.get("seg"):
        return p
    ax, ay, bx, by = shape["seg"]
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / (dx * dx + dy * dy))) if dx or dy else 0.0
    return ax + t * dx, ay + t * dy


def tracks(prob, answer, routing, layers, model):
    """The answer as ([Track], [Via])."""
    (x0, y0), step = prob["box"][:2], prob["step"]
    out, vias, seen = [], [], set()
    for net, laid in zip(prob["nets"], answer["nets"], strict=True):
        size, drill = model.nets[net["name"]].via or model.usual.via
        for path in laid["paths"]:
            runs = []
            for layer, i, j in path["cells"]:
                if not runs or runs[-1][0] != layer:
                    runs.append((layer, []))
                runs[-1][1].append((x0 + i * step, y0 + j * step))
            for (_, a), (_, b) in zip(runs, runs[1:], strict=False):                       # a layer changes on one cell
                at = tuple(round(v, 4) for v in b[0])
                if a[-1] != b[0]:
                    raise RuntimeError("the router's way for %s changes place with its layer" % net["name"])
                if (net["name"], at) not in seen:
                    seen.add((net["name"], at))
                    vias.append(Via(net["name"], at, size, drill))
            for k, (layer, line) in enumerate(runs):
                for end, last in (("from", False), ("to", True)):
                    if path[end] and (k == len(runs) - 1 if last else k == 0):
                        p = line[-1] if last else line[0]
                        q = _snap(net["pieces"][path[end][0]][path[end][1]], p)
                        if math.dist(p, q) > 1e-6:                   # the end moves there: a piece more could fold back
                            if last:
                                line[len(line) - (len(line) > 1 + (k == 0)):] = [q]
                            else:
                                line[0:len(line) > 1] = [q]
                line = [tuple(round(v, 4) for v in p) for p in line]
                line = [p for n, p in enumerate(line) if n == 0 or p != line[n - 1]]
                key = (net["name"], layer, min(line, line[::-1]) and tuple(min(line, line[::-1])))
                if len(line) > 1 and key not in seen:
                    seen.add(key)
                    out.append(Track(net["name"], layers[routing[layer]], round(path["width"], 6), line))
    return out, vias


def route(model, folder, result, tmp_dir, passes=4, say=None, race=1, ways="both"):
    """Lay what is missing in a Result, in place: tracks and vias are added to those it has. Returns the layout with its
    pours filled round them and {net: pieces} of what stayed apart.

    What does not come out with the planes whole and tracks at their width is begun anew, with tracks on inner layers
    that are poured, all but one for each net, and with every track free to be narrower where it finds no way; and in
    several orders of the nets side by side, of which the first to come clean is taken. ways: "first" or "second" for
    only one of the two: the second takes many times as long, and another placement may do without it."""
    bare = draw(model, folder, result)

    def lay(few, narrow, rounds, race):
        name = "planes %s, %s" % ("shared" if few else "whole", "narrower where needed" if narrow else "full width")
        return _passes(model, folder, result, bare, os.path.join(tmp_dir, "way%d%d" % (few, narrow)), passes,
                       say and (lambda text: say("%s: %s" % (name, text))), race, few, narrow, rounds)

    found = [lay(False, False, ROUNDS, race)] if ways != "second" else []
    if ways == "second" or ways == "both" and found[0][3]:
        found.append(lay(planes(bare, True) != planes(bare), True, 2 * ROUNDS, max(race, RACE)))
    best = min(found, key=lambda way: len(way[3]))
    result.tracks, result.vias = best[:2]
    if not any(f.stitch for f in model.fills):
        return best[2:]
    # a piece of a fill that is joined to nothing yet may be just what a via would join
    loose = dataclasses.replace(model, fills=[dataclasses.replace(f, islands=0.0) if f.stitch else f
                                              for f in model.fills])
    more = _stitches(draw(loose, folder, result), model)
    layout = draw(model, folder, dataclasses.replace(result, vias=result.vias + more))
    pours = {}
    for c in layout.copper:
        if c.kind == "pour":
            pours.setdefault(c.net, {}).setdefault(c.layer, []).append(c.shape)
    good = [v for v in more if sum(any(s.covers(shapely.Point(v.at).buffer(v.size / 2)) for s in shapes)
                                   for shapes in pours.get(v.net, {}).values()) > 1]
    if say:
        say("%d vias to join fills" % len(good))
    result.vias += good
    if len(good) < len(more):
        layout = draw(model, folder, result)
    return layout, apart(layout)


def _stitches(layout, model):
    """[Via] that join the fills of a net from layer to layer, as far apart as the fill's `stitch` says and where whole
    copper of the net is on two layers at least: not in pads, and away from what lies on other layers."""
    out, rules = [], layout.rules
    pitches = {}
    for f in model.fills:
        if f.stitch:
            pitches[f.net] = min(f.stitch, pitches.get(f.net, math.inf))
    for net, pitch in sorted(pitches.items()):
        size, drill = model.nets[net].via or model.usual.via
        r = size / 2
        by_layer = {}
        for c in layout.copper:
            if c.kind == "pour" and c.net == net:
                by_layer.setdefault(c.layer, []).append(c.shape)
        whole = [shapely.union_all(shapes).buffer(-r - 0.01) for shapes in by_layer.values()]
        twice = [a.intersection(b) for i, a in enumerate(whole) for b in whole[i + 1:]]
        room = shapely.union_all(twice) if twice else shapely.Polygon()
        apart_ = max(rules.clearance, rules.of(net))
        bars = [c.shape.buffer(r + (0.1 if c.net == net else max(apart_, rules.of(c.net), c.clearance or 0.0)))
                for c in layout.copper if c.kind in ("pad", "drawing") or c.kind != "pour" and c.net != net
                or c.kind == "via"]
        bars += [h.shape.buffer(drill / 2 + max(rules.hole_to_hole, rules.hole)) for h in layout.holes]
        bars += [s.buffer(r) for side in layout.mask for s in side]
        bars += [k.shape.buffer(r) for k in layout.keepouts if "via" in k.bans]
        room = room.difference(shapely.union_all(bars))
        x0, y0, x1, y1 = layout.outline.bounds
        nx, ny = max(1, round((x1 - x0) / pitch)), max(1, round((y1 - y0) / pitch))
        w, h = (x1 - x0) / nx, (y1 - y0) / ny
        for i in range(nx):
            for j in range(ny):
                # (the middle half of each square: two in neighbouring squares are at least half the distance apart)
                a, b = x0 + (i + 0.25) * w, y0 + (j + 0.25) * h
                here = room.intersection(shapely.box(a, b, a + w / 2, b + h / 2))
                if here.area < 1e-4:
                    continue
                p = shapely.ops.nearest_points(here, shapely.Point(a + w / 4, b + h / 4))[0]
                at = round(p.x, 3), round(p.y, 3)
                out.append(Via(net, at, size, drill, True))
    return out


def _passes(model, folder, result, layout, tmp_dir, passes, say, race, few, narrow, rounds):
    """([Track], [Via], layout, what is apart), begun from what the Result has."""
    now = dataclasses.replace(result, tracks=list(result.tracks), vias=list(result.vias))
    done = []
    for short in (True, False):
        first = _first(model, short)
        if not first or first == done:
            continue
        done = first
        prob, routing = problem(layout, model, narrow, few=few, rounds=rounds, first=first)
        if not prob["nets"]:
            continue
        answer = solver.solve(prob, tmp_dir, race=race)
        now.tracks, now.vias = map(list.__add__, (now.tracks, now.vias), tracks(prob, answer, routing, layout.layers,
                                                                              model))
        layout = draw(model, folder, now)
        if say:
            say("first %d groups of pads that ask for a short way" % len(prob["nets"]))
    left = apart(layout)
    for n in range(passes):
        if n and not left:
            break
        prob, routing = problem(layout, model, narrow, few=few, rounds=rounds)
        if not prob["nets"]:
            break
        answer = solver.solve(prob, tmp_dir, race=race)
        new, vias = tracks(prob, answer, routing, layout.layers, model)
        now.tracks += new
        now.vias += vias
        layout = draw(model, folder, now)
        was, left = left, apart(layout)
        if say:
            say("pass %d: %d tracks, %d vias, %d rounds; %d nets still apart%s" % (
                n + 1, len(new), len(vias), answer["iterations"], len(left),
                ": " + ", ".join(sorted(left)[:5]) if left else ""))
        if left and (narrow and left == was or not few and not narrow and answer["iterations"] >= rounds):
            break                                      # it is too tight this way: more of the same does not help
        narrow = narrow or bool(left)
    return now.tracks, now.vias, layout, left

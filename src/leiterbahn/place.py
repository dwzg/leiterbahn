"""Where the parts of a design go: the design as a problem for `leiterbahn-route place`, and its answer as places.

Of the requirements `near` and `path` pull two pads together, `edge` keeps a part in a strip along the board's edge,
`side` says where it may be, and `length` makes a net's pads stay closer. What is fixed in the design stays. The
placer counts lengths and knows nothing of tracks: whether a placement can be routed, routing it shows.
"""
import dataclasses
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import shapely

from . import design, silk, solver, verdict
from . import footprint as fp
from .check import check
from .layout import Layout, cover

RAIL = 5                # a net with more pads than this is a supply rail: it is everywhere, and pulls less
GAP = 0.2               # mm between courtyards: room for a track's edge
PULL = 0.5              # what a millimetre between two pads that are to be near counts, against one of a net's box;
#                         beyond the limit it is far more
WARM = 25.0             # mm: how much worse a move may be at the start where such limits hold. From a colder start the
#                         parts of a tight group blocked each other: of 8 placements one met every limit, not six
WAY = 0.7               # of the length a way through copper may have, this much is left for the straight line
BARE = 0.25             # mm round the pads of a part that has no courtyard
FULL = 0.6              # share of the front that courtyards may take before parts are put on the back
BACK = 2.5              # mm that must be saved for a part to go to the back, once parts may be there


@dataclass
class Placed:
    spots: dict         # reference -> design.Spot, of all parts
    wrong: int          # parts that overlap, hang over the edge and the like
    unmet: list         # answers to requirements about places that are not met
    cost: float         # the placer's, mm
    seed: int


def _forms(model, prints, ref, turns, sides):
    """({"90/F": shape}, whether it is in the way on both sides, its area, what the box is larger by) for one part."""
    out, through, area = {}, False, 0.0
    for side in sides:
        for turn in turns:
            t = Layout("", list(model.layers))
            made, _ = fp.place(t, prints[model.parts[ref].footprint], ref, (0.0, 0.0), turn, side)
            yards = [s for s in (t.parts[0].front, t.parts[0].back) if s is not None]
            pads = [c.shape for c in t.copper] + [h.shape for h in t.holes]
            through = through or bool(t.holes) or len(yards) == 2 or len({c.layer for c in t.copper}) > 1
            whole = shapely.union_all(yards + [p if yards else p.buffer(BARE) for p in pads])
            box = whole.bounds if not whole.is_empty else (0.0, 0.0, 0.0, 0.0)
            area = (box[2] - box[0]) * (box[3] - box[1])
            at = {}
            for pad, copper, bore in made:
                shape = copper[0].shape if copper else bore
                if pad.number and shape is not None:
                    at.setdefault(pad.number, [shape.centroid.x, shape.centroid.y])
            key = "%d/%s" % (turn if len(turns) > 1 else 0, "F" if side == "front" else "B")
            out[key] = dict(box=list(box), pads=at)
    return out, through, area, 0.0 if yards else BARE


def _held(model, prints, ref, spot):
    """(the largest rectangle of a part that stays, [(rectangle, sides)] of what else is in the way) about its origin.
    Where it stays, its true form is known: others may go into a corner its courtyard leaves, or behind it."""
    t = Layout("", list(model.layers))
    fp.place(t, prints[model.parts[ref].footprint], ref, (0.0, 0.0), spot.turn, spot.side)
    yards, last = (t.parts[0].front, t.parts[0].back), len(model.layers) - 1
    boxes = []
    for n, side, yard in ((0, "F", yards[0]), (last, "B", yards[1])):
        bare = [c.shape for c in t.copper if c.layer == n] + [h.shape for h in t.holes]
        least = max(model.usual.clearance, BARE)
        shapes = ([yard] if yard is not None else []) + [s.buffer(least, 4) for s in bare
                                                         if yard is None or not yard.covers(s)]
        boxes += [(b, side) for b in cover(shapely.union_all(shapes))] if shapes else []
    own = "F" if spot.side == "front" else "B"
    first = max((b for b in boxes if b[1] == own), key=lambda b: (b[0][2] - b[0][0]) * (b[0][3] - b[0][1]),
                default=((0.0, 0.0, 0.0, 0.0), own))
    return first[0], [b for b in boxes if b is not first]


def _sides(model, ref):
    """The sides a part may be on."""
    part, may = model.parts[ref], {"front", "back"}
    if part.side:
        may &= {part.side}
    for r in model.requirements:
        if r.kind == "side" and ref in r.of:
            may &= set(r.to)
    return sorted(may, reverse=True)                                                                    # front first


def _strips(model, ref, forms, more, w, h):
    """The rectangles a part has to be in to be as near to the board's edge as asked."""
    limits = [r.limit for r in model.requirements if r.kind == "edge" and ref in r.of]
    if not limits:
        return []
    boxes = [f["box"] for f in forms.values()]
    deep = min(limits) - more + min(min(b[2] - b[0], b[3] - b[1]) for b in boxes)
    return [[[0, 0, deep, h], [w - deep, 0, w, h], [0, 0, w, deep], [0, h - deep, w, h]]]


def problem(model, folder, held=None, seed=1, moves=20000, pulls=None, back=False):
    """(the problem, its origin on the board). held: {reference: Spot} of parts that stay where they are though the
    design does not fix them. pulls: {index of a requirement: weight}. back: parts that may go to the back do."""
    held, pulls = dict(held or {}), pulls or {}
    held.update({ref: p.fixed for ref, p in model.parts.items() if p.fixed})
    prints = {n: fp.load(os.path.join(folder, n.replace(":", "/") + ".json"))
              for n in {p.footprint for p in model.parts.values()}}
    lines = model.edge.paths()
    for ref, spot in held.items():
        f = prints[model.parts[ref].footprint]
        lines += fp.place(Layout("", list(model.layers)), f, ref, spot.at, spot.turn, spot.side)[1] if f.edges else []
    board = fp.closed(lines)
    if board is None:
        raise ValueError("the board's edge is not closed")
    x0, y0, x1, y1 = board.bounds
    w, h = x1 - x0, y1 - y0
    last = len(model.layers) - 1

    parts, area, free, keeps = [], 0.0, [], []
    for ref in sorted(model.parts):
        spot = held.get(ref)
        if spot:
            forms = _forms(model, prints, ref, [spot.turn], [spot.side])[0]
            (form,), (sx, sy) = forms.values(), spot.at
            form["box"], more = _held(model, prints, ref, spot)
            keeps += [dict(box=[b[0] + sx, b[1] + sy, b[2] + sx, b[3] + sy], sides=s) for b, s in more]
            parts.append(dict(name=ref, at=[sx - x0, sy - y0, 0, spot.side == "back"], fixed=True, through=False,
                              shapes=forms))
            continue
        may = _sides(model, ref)
        if not may:
            raise ValueError("%s may be on neither side" % ref)
        forms, through, size, more = _forms(model, prints, ref, [0, 90, 180, 270], may)
        parts.append(dict(name=ref, at=[0, 0, 0, may[0] == "back"], fixed=False, through=through, shapes=forms,
                          inside=_strips(model, ref, forms, more, w, h)))
        free.append((size, ref, parts[-1], len(may) == 2 and not through))
        area += size
    room = FULL * board.area
    for size, _, part, both in sorted(free, key=lambda t: t[:2]):
        if not both:
            continue
        if back and area > room:                                      # the smallest ones, until the front has room
            part["at"][3], area = True, area - size
        if not back:
            del part["shapes"]["0/B"], part["shapes"]["90/B"], part["shapes"]["180/B"], part["shapes"]["270/B"]
    # a start on a raster: the forces need somewhere to begin, and parts on one spot do not come apart
    across = max(1, round((len(free) * w / h) ** 0.5))
    down = -(-len(free) // across)
    for k, (_, _, part, _) in enumerate(free):
        part["at"][:2] = [w * (k % across + 0.5) / across, h * (k // across + 0.5) / max(down, 1)]

    index = {p["name"]: i for i, p in enumerate(parts)}
    pads = {(p["name"], n) for p in parts for n in next(iter(p["shapes"].values()))["pads"]}

    def pin(pad):
        ref, _, number = pad.partition(".")
        return [index[ref], number] if (ref, number) in pads else None

    poured = {f.net for f in model.fills if f.area is None or shapely.Polygon(f.area).area > 0.5 * board.area}
    short = {n for r in model.requirements if r.kind == "length" for n in r.of}
    nets = []
    for name, net in sorted(model.nets.items()):
        pins = [p for p in map(pin, net.pads) if p]
        if len(pins) > 1 and name not in poured:
            nets.append(dict(name=name, pins=pins, weight=(3.0 if name in short else 1.0) * (
                0.25 if len(pins) > RAIL else 1.0)))
    ties, on = [], {p: n for n, net in model.nets.items() for p in net.pads}
    flat = {i: on.get(r.of[0], "") for i, r in enumerate(model.requirements) if r.kind == "path" and not r.vias}
    for i, r in enumerate(map(_apart, model.requirements)):
        if r.kind == "near" and pin(r.of[0]) and pin(r.to[0]):
            ties.append({"from": pin(r.of[0]), "to": pin(r.to[0]), "weight": pulls.get(i, PULL),
                         "limit": 0.98 * r.limit, "flat": flat.get(i, "")})

    outside = shapely.box(x0, y0, x1, y1).difference(board.buffer(1e-6))
    keeps += [dict(box=list(b), sides="FB") for b in cover(outside)]
    for a in model.areas:
        on = fp.layer_indices(a.layers, model.layers)
        sides = ("F" if 0 in on else "") + ("B" if last in on else "")
        if "pad" in a.bans and sides:
            keeps += [dict(box=list(b), sides=sides) for b in cover(shapely.Polygon(a.area).buffer(0))]
    keeps += [dict(box=list(shape.buffer(model.silk.gap).bounds), sides="FB"[n]) for _, shape, n in silk.placed(model)]
    for k in keeps:
        k["box"] = [k["box"][0] - x0, k["box"][1] - y0, k["box"][2] - x0, k["box"][3] - y0]
    if ties:
        moves, warm = round(2.5 * moves), dict(warm=WARM)
    else:
        warm = {}
    return dict(warm, size=[w, h], edge=model.limits.edge, gap=GAP, back_cost=BACK, keeps=keeps, parts=parts, nets=nets,
                tethers=ties, moves=moves, seed=seed, spread=True), (x0, y0)


def _apart(r):
    """A requirement as far as places alone can meet it: a way through copper is longer than the straight one."""
    return dataclasses.replace(r, kind="near", limit=WAY * r.limit) if r.kind == "path" else r


def _try(model, folder, held, seed, moves, tmp_dir, back):
    """One placement. A requirement that is not met pulls three times as hard in the next go."""
    asked = [(i, r) for i, r in enumerate(map(_apart, model.requirements)) if r.kind in ("near", "side", "edge")]
    pulls, best = {}, None
    for go in range(4):
        prob, (x0, y0) = problem(model, folder, held, seed, moves, pulls, back)
        answer = solver.place(prob, tmp_dir, "place-%d%s" % (seed, "b" if back else ""))
        spots = dict(held or {})
        for ref, x, y, turn, behind in answer["parts"]:
            spots[ref] = design.Spot((round(x + x0, 4), round(y + y0, 4)), float(turn), "back" if behind else "front")
        spots.update({ref: p.fixed for ref, p in model.parts.items() if p.fixed})
        layout = design.assemble(model, folder, spots)
        moved = {ref for ref, *_ in answer["parts"]}       # (what lies between fixed parts is not its fault)
        wrong = sum(f.kind not in ("open", "loose") and any(i.split("/")[0] in moved for i in f.items)
                    for f in check(layout).findings)
        answers = verdict.answer(layout, [r for _, r in asked])
        unmet = [a for a in answers if a.state != "met"]
        new = Placed(spots, wrong, unmet, sum(answer["after"].values()), seed)
        if best is None or rank(new) < rank(best):
            best = new
        far = [i for (i, r), a in zip(asked, answers, strict=True) if a.state != "met" and r.kind == "near"]
        if not far or go and wrong:
            break
        pulls.update({i: 3 * pulls.get(i, PULL) for i in far})
    return best


def rank(placed):
    """Lower is better."""
    return placed.wrong, len(placed.unmet), placed.cost


def place(model, folder, tmp_dir, held=None, seeds=range(1, 5), moves=20000):
    """Several placements, each from another of the `seeds`, the best first. Parts whose side is left open are put on
    the front as long as they have room there: a second side to solder costs more than a short track saves."""
    solver.binary()                                                     # (built once, not by several at a time)

    def all_of(back):
        with ThreadPoolExecutor(min(len(seeds), os.cpu_count() or 1)) as pool:
            return sorted(pool.map(lambda s: _try(model, folder, held, s, moves, tmp_dir, back), seeds), key=rank)

    found = all_of(False)
    if found[0].wrong and any(len(_sides(model, ref)) == 2 for ref in model.parts if not model.parts[ref].fixed):
        found = sorted(found + all_of(True), key=rank)
    return found

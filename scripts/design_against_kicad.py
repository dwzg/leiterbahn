#!/usr/bin/env python3
"""Can a design hold a finished KiCad board? Take one into the model, build it again from that, and compare.

    python3 scripts/design_against_kicad.py board.kicad_pcb [folder]

The board becomes design.json, footprints and places (kicad.read.adopt). From these alone, read back from their files,
its parts are put together again and held against the board: pads with their nets, holes, openings,
courtyards, areas, pours, rules and edge. Then the board is judged against the design it came from. Needs no KiCad.
"""
import os
import sys
import tempfile
from collections import Counter

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
import shapely  # noqa: E402

from leiterbahn import design  # noqa: E402
from leiterbahn.kicad.read import adopt, read  # noqa: E402

TOL = 0.0025


def apart(a, b):
    if a is None or b is None or a.is_empty or b.is_empty:
        return 0.0 if (a is None or a.is_empty) and (b is None or b.is_empty) else 9.0
    d = shapely.hausdorff_distance(a, b)
    return 0.0 if d < TOL or (b.buffer(TOL).covers(a) and a.buffer(TOL).covers(b)) else d


def pair(ours, theirs, key, shape):
    """(only ours, only theirs, those of one key and place whose shapes differ)"""
    ours, theirs = ([x for x in xs if not shape(x).is_empty] for xs in (ours, theirs))
    tree, free = shapely.STRtree([shape(t) for t in theirs]), set(range(len(theirs)))
    lone, unlike, rest = [], [], []

    def near(o):
        return [int(i) for i in tree.query(shape(o).buffer(TOL)) if i in free and key(theirs[i]) == key(o)]

    for o in ours:
        same = next((i for i in near(o) if apart(shape(o), shape(theirs[i])) == 0), None)
        if same is None:
            rest.append(o)
        else:
            free.remove(same)
    for o in rest:
        some = next((i for i in near(o) if shape(o).intersects(shape(theirs[i]))), None)
        if some is None:
            lone.append(o)
        else:
            unlike.append((o, theirs[some]))
            free.remove(some)
    return lone, [theirs[i] for i in sorted(free)], unlike


def main(path, folder=None):
    folder = folder or tempfile.mkdtemp()
    model, spots, left = adopt(path, folder)
    text = design.dumps(model)
    with open(os.path.join(folder, "design.json"), "w", encoding="utf-8") as f:
        f.write(text)
    again = design.loads(text)
    assert again == model or design.dumps(again) == text, "the JSON does not come back as it was"
    ours, theirs = design.assemble(again, folder, spots), read(path)
    alone = {n for n in {c.net for c in theirs.copper} if n not in again.nets}                # nets of one pad

    def net(c):
        return "" if c.net in alone else c.net

    bad = Counter()

    def note(what, sides):
        for where, things in zip(("only ours", "only KiCad's", "of another shape"), sides, strict=True):
            if things:
                bad["%s %s" % (what, where)] += len(things)
                if "-v" in sys.argv:
                    print("  ", what, where, [str(t)[:300] for t in things[:3]])

    joins = lambda c: tuple(c.join and (c.join.how, c.join.gap, c.join.width,                   # noqa: E731
                                        round((c.join.angle + c.join.turn) % 90, 2) % 90) or ())
    pads = [[c for c in o.copper if c.part and c.kind in ("pad", "drawing")] for o in (ours, theirs)]
    # KiCad leaves out the rings of some pads on inner layers; the model says so in the footprint's `unread`
    there = {(c.name, c.layer) for c in pads[1]}
    rings = [c for c in pads[0] if (c.name, c.layer) not in there and 0 < c.layer < len(ours.layers) - 1
             and any(n == c.name for n, _ in there)]
    pads[0] = [c for c in pads[0] if not any(c is r for r in rings)]
    count = Counter(p.ref for p in theirs.parts)                  # (several parts of one name get names of their own)
    known = {p.ref for p in ours.parts if count[p.ref] == 1}
    note("pads", pair(*pads, lambda c: (c.kind, net(c), c.layer, c.clearance, c.edge, joins(c),
                                        None if c.ring is None else round(c.ring, 4)), lambda c: c.shape))
    note("names of pads", pair(*([c for c in p if c.part in known] for p in pads),
                               lambda c: (c.name, c.layer), lambda c: c.shape))
    note("holes", pair(ours.holes, [h for h in theirs.holes if h.kind == "pad"],
                       lambda h: (net(h), round(h.size, 4), h.plated, h.slot, h.clearance), lambda h: h.shape))
    note("courtyards", pair(*([(s, getattr(p, s)) for p in o.parts for s in ("front", "back")
                               if getattr(p, s) is not None] for o in (ours, theirs)), lambda c: c[0], lambda c: c[1]))
    note("areas", pair(ours.keepouts, theirs.keepouts, lambda k: (sorted(k.layers), k.bans), lambda k: k.shape))
    note("pours", pair(ours.pours, theirs.pours, lambda p: list(
        sorted(v) if k == "layers" else round(v, 6) if isinstance(v, float) else v
        for k, v in vars(p).items() if k not in ("shape", "id")),
        lambda p: p.shape))
    for what in ("mask", "paste"):                              # (openings of vias and drawings belong to no part)
        for n, side in enumerate(("front", "back")):
            a, _, c = pair(getattr(ours, what)[n], getattr(theirs, what)[n],
                           lambda s: 0, lambda s: s)
            note("%s %s" % (what, side), (a, [], c))
    if apart(ours.outline, theirs.outline):
        bad["edge"] += 1
    rules = [{k: v for k, v in vars(o.rules).items() if k not in ("nets", "pairs")} for o in (ours, theirs)]
    if rules[0] != rules[1] or any(ours.rules.of(n) != theirs.rules.of(n) for n in again.nets):
        bad["rules"] += 1
    verdict_ = design.judge(again, theirs)
    away = [f for f in verdict_.nets if not any(count[w] != 1 for w in f.text.replace(".", " ").split()
                                                if w in again.parts or w in count)]
    renamed = [w for w in left if w.startswith("the part")]
    print("%s: %d parts, %d nets, %d footprints, design.json %.0f kB; differences: %s; rings left on %d; "
          "the board has %d differences from its design" % (
              model.name, len(model.parts), len(model.nets), len({p.footprint for p in model.parts.values()}),
              len(text) / 1000, dict(bad) or "none", len(rings), len(away)))
    for f in away[:3]:
        print("   ", f.text)
    print("    not in the design:", [w for w in left if w not in renamed] + (["%d parts renamed" % len(renamed)]
                                                                           if renamed else []))
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main(*[a for a in sys.argv[1:] if a != "-v"]))

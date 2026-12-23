#!/usr/bin/env python3
"""Hold footprints imported from KiCad's libraries against what KiCad itself makes of them.

    python3 scripts/footprints_against_kicad.py make libraries-folder out-folder [boards [seed [only board n]]]
    python3 scripts/footprints_against_kicad.py board.kicad_pcb libraries-folder

`make` needs KiCad's pcbnew. It has KiCad put every footprint of the libraries on boards, each at a place, turn
and side drawn at random.
Then each is imported from its library file, written to JSON, read back, placed the same way, and compared with
what the board file has: copper, holes, openings, courtyards and areas. For the shapes themselves, hold the
same boards against KiCad's Gerbers with gerbers_against_kicad.py.
"""
import glob
import os
import random
import shutil
import sys
import tempfile
from collections import Counter

TOL = 0.002                      # mm: a difference counts where it is more than twice as wide


def make(libraries, out, boards=16, seed=1, only=None):
    import pcbnew
    mm = pcbnew.FromMM
    names = sorted(glob.glob(os.path.join(libraries, "*.pretty", "*.kicad_mod")))
    random.Random(seed).shuffle(names)
    os.makedirs(out, exist_ok=True)
    for n in range(boards) if only is None else [only]:
        rng, board = random.Random("%d %d" % (seed, n)), pcbnew.BOARD()
        board.SetCopperLayerCount(4)
        x = y = tall = 0
        for i, path in enumerate(names[n::boards]):
            folder, name = os.path.split(path)
            with tempfile.TemporaryDirectory(suffix=".pretty") as alone:  # (it reads the whole library every time)
                shutil.copy(path, alone)
                f = pcbnew.FootprintLoad(alone, name[:-len(".kicad_mod")])
            f.SetFPIDAsString("%s:%s" % tuple(os.path.splitext(n)[0] for n in (os.path.basename(folder), name)))
            f.SetReference("X%d" % i)
            board.Add(f)                                            # (it crashes when it flips one without a board)
            f.SetOrientationDegrees(rng.choice((0, 90, 180, 270, round(rng.uniform(0, 360), 1))))
            if rng.random() < 0.5:
                f.Flip(f.GetPosition(), pcbnew.FLIP_DIRECTION_TOP_BOTTOM)
            b = f.GetBoundingBox(False)
            if not 0 < b.GetWidth() < mm(1800):                            # (one that is empty but for texts)
                f.Move(pcbnew.VECTOR2I(x, y))
                continue
            if x + b.GetWidth() > mm(1800):
                x, y, tall = 0, y + tall + mm(1), 0
            f.Move(pcbnew.VECTOR2I(x - b.GetX(), y - b.GetY()))
            x, tall = x + b.GetWidth() + mm(1), max(tall, b.GetHeight())
        edge = pcbnew.PCB_SHAPE(board, pcbnew.SHAPE_T_RECT)
        edge.SetStart(pcbnew.VECTOR2I(mm(-5), mm(-5)))
        edge.SetEnd(pcbnew.VECTOR2I(mm(1805), y + tall + mm(5)))
        edge.SetLayer(pcbnew.Edge_Cuts)
        board.Add(edge)
        board.Save(os.path.join(out, "library-%d.kicad_pcb" % n))


def compare(path, libraries):
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
    import numpy as np
    import shapely

    from leiterbahn.footprint import dumps, loads, place
    from leiterbahn.kicad.read import footprint, read
    from leiterbahn.kicad.sexp import find, find1, parse
    from leiterbahn.layout import Layout

    def gather(layout):
        """part -> kind of thing -> shape; openings go to the part whose number is noted beside them"""
        out = {}
        for c in layout.copper:
            key = "copper %d %s" % (c.layer, c.name.split(".", 1)[-1] if c.kind == "pad" else "drawing")
            out.setdefault(c.part, {}).setdefault(key, []).append(c.shape)
        for h in layout.holes:
            ref, _, number = h.name.partition(".")
            out.setdefault(ref, {}).setdefault("hole %s %s %.4f" % (number, h.plated, h.size), []).append(h.shape)
        for p in layout.parts:
            for side, yard in (("front", p.front), ("back", p.back)):
                if yard is not None:
                    out.setdefault(p.ref, {})["courtyard " + side] = [yard]
        return out

    def differs(a, b):
        if len(a) == len(b) == 1 and max(map(abs, a[0].bounds - np.array(b[0].bounds)), default=0) > TOL:
            return True
        a, b = (v[0] if len(v) == 1 else shapely.union_all(v) for v in (a, b))
        if a.geom_type == b.geom_type == "Polygon" and len(a.exterior.coords) == len(b.exterior.coords) and not (
                a.interiors or b.interiors) and shapely.hausdorff_distance(a, b) < TOL:
            return False
        return not (b.buffer(TOL).covers(a) and a.buffer(TOL).covers(b))

    def settings(copper):
        return Counter((c.name, c.layer, c.clearance, c.edge, None if c.ring is None else round(c.ring + 1e-6, 3),
                        c.join.how, c.join.gap, c.join.width, round((c.join.angle + c.join.turn) % 90, 2) % 90)
                       for c in copper if c.join)

    theirs = read(path)
    with open(path, encoding="utf-8") as f:
        root = parse(f.read())
    board, bad, count, size = gather(theirs), {}, 0, 0
    openings = [(shapely.STRtree(shapes), np.array([s.bounds for s in shapes] or np.zeros((0, 4))), shapes)
                for shapes in ([s for s in v if not s.is_empty] for v in (*theirs.mask, *theirs.paste))]
    by_part = {}
    for c in theirs.copper:
        by_part.setdefault(c.part, []).append(c)
    for item in find(root, "footprint"):
        name, at = str(item[1]), [float(v) for v in find1(item, "at")[1:]]
        ref = next(str(p[2]) for p in find(item, "property") if p[1] == "Reference")
        library, _, part = name.partition(":")
        text = dumps(footprint(os.path.join(libraries, library + ".pretty", part + ".kicad_mod"), name))
        ours = Layout("one", theirs.layers)
        place(ours, loads(text), ref, at[:2], at[2] if len(at) > 2 else 0.0,
              "back" if str(find1(item, "layer")[1]) == "B.Cu" else "front")
        count, size = count + 1, size + len(text)
        a, b, wrong = board.get(ref, {}), gather(ours).get(ref, {}), set()
        for key in a.keys() | b.keys():
            if key not in a or key not in b or len(a[key]) != len(b[key]) or differs(a[key], b[key]):
                wrong.add(key)
        for n, shapes in enumerate((*ours.mask, *ours.paste)):
            what = ("mask front", "mask back", "paste front", "paste back")[n]
            tree, bounds, there = openings[n]
            if any(all(differs([s], [there[i]]) for i in near[abs(bounds[near] - s.bounds).max(axis=1) < TOL])
                   for s in shapes if not s.is_empty for near in [tree.query(s)]):
                wrong.add(what)
        if settings(ours.copper) != settings(by_part.get(ref, [])):
            wrong.add("settings of its pads")
        for k in ours.keepouts:
            if not any(t.bans == k.bans and t.layers == k.layers and not differs([k.shape], [t.shape])
                       for t in theirs.keepouts if t.shape.intersects(k.shape)):
                wrong.add("areas")
        if wrong:
            bad[name] = sorted(wrong)
    total = [sum(len(v) for v in (theirs.mask + theirs.paste)), len(theirs.keepouts)]
    print("%s: %d footprints, %d differ, %d openings, %d areas, %.1f kB of JSON each" % (
        os.path.basename(path), count, len(bad), *total, size / 1000 / max(1, count)))
    for name, wrong in sorted(bad.items()):
        print("  %s: %s" % (name, ", ".join(wrong[:6])))
    print("  not read:", dict(Counter(w for w, *_ in theirs.unread)))


if __name__ == "__main__":
    if sys.argv[1] == "make":
        make(*sys.argv[2:4], *map(int, sys.argv[4:]))
    else:
        compare(*sys.argv[1:3])

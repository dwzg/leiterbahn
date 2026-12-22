#!/usr/bin/env python3
"""Put defects into a finished board, to see whether a checker finds them.

    python3 scripts/break_board.py in.kicad_pcb out.kicad_pcb [seed] [count]

Moves, thins and deletes tracks, moves vias and makes their holes larger, moves parts and gives
tracks to other nets, `count` things in all. The .kicad_pro is copied along.

KiCad's DRC first gives tracks and vias the net of the pad they touch. Load the broken board in
pcbnew and save it before both look at it, or they judge different nets:
    b = pcbnew.LoadBoard(f); b.BuildConnectivity(); pcbnew.SaveBoard(f, b)      # and put the .kicad_pro back
"""
import os
import random
import shutil
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from leiterbahn.kicad.sexp import Sym, dump, find, find1, parse  # noqa: E402


def shift(node, dx, dy):
    node[1], node[2] = (Sym("%.4f" % (float(v) + d)) for v, d in ((node[1], dx), (node[2], dy)))


def main(src, dst, seed=1, count=30):
    rng = random.Random(int(seed))
    with open(src, encoding="utf-8") as f:
        root = parse(f.read())
    tracks, vias, parts = find(root, "segment"), find(root, "via"), find(root, "footprint")
    done = []
    for _ in range(int(count)):
        kind = rng.choice(["move", "move", "thin", "delete", "net", "via", "via", "drill", "drop", "part"])
        pool = {"via": vias, "drill": vias, "drop": vias, "part": parts}.get(kind, tracks)
        if not pool:
            continue
        item = rng.choice(pool)
        by = [rng.choice((-1, 1)) * rng.uniform(0.03, 0.6) for _ in range(2)]
        if kind == "move":
            shift(find1(item, "start"), *by)
            shift(find1(item, "end"), *by)
        elif kind == "thin":
            find1(item, "width")[1] = Sym("%.3f" % rng.uniform(0.03, 0.12))
        elif kind == "net":
            find1(item, "net")[1:] = find1(rng.choice(tracks), "net")[1:]
        elif kind == "via":
            shift(find1(item, "at"), *by)
        elif kind == "drill":
            find1(item, "drill")[1] = Sym("%.3f" % (float(find1(item, "size")[1]) - rng.uniform(0.02, 0.2)))
        elif kind == "part":
            shift(find1(item, "at"), 3 * by[0], 3 * by[1])
        else:
            root.remove(item)
            pool.remove(item)
        done.append(kind)
    with open(dst, "w", encoding="utf-8") as f:
        f.write(dump(root) + "\n")
    pro = os.path.splitext(src)[0] + ".kicad_pro"
    if os.path.exists(pro):
        shutil.copy(pro, os.path.splitext(dst)[0] + ".kicad_pro")
    print(os.path.basename(dst), " ".join(done))


if __name__ == "__main__":
    main(*sys.argv[1:])

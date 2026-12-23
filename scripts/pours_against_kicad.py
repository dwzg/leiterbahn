#!/usr/bin/env python3
"""Hold leiterbahn's pours against KiCad's.

    python3 scripts/pours_against_kicad.py board.kicad_pcb [out.kicad_pcb]

The board should have been filled by KiCad just now, or old fills are compared. Tells for each pour
and layer the area of both, and where one has copper farther than 0.02 mm from the other's. With a
second name it writes the board with leiterbahn's copper in place of KiCad's, for KiCad to judge
(kicad-cli refills nothing unless asked to):
    kicad-cli pcb drc --severity-all --all-track-errors --format json -o drc.json out.kicad_pcb
"""
import os
import shutil
import sys
import time

import numpy as np
import shapely

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from leiterbahn.kicad.read import read  # noqa: E402
from leiterbahn.kicad.sexp import find, find1, parse  # noqa: E402
from leiterbahn.pour import fill  # noqa: E402

FAR, LEAST = 0.02, 0.05          # mm, mm2


def ring(shape):
    """One closed line round a polygon and, over cuts of no width, round its holes: KiCad's way to store them."""
    line = np.array(shape.exterior.coords[:-1])
    for hole in sorted(shape.interiors, key=lambda h: h.bounds[0]):
        h = np.array(hole.coords[:-1])
        k = int(h[:, 0].argmin())
        x, y = h[k]
        a, b = line, np.roll(line, -1, axis=0)
        hit = (a[:, 1] <= y) != (b[:, 1] <= y)
        at = np.full(len(line), -np.inf)
        at[hit] = a[hit, 0] + (y - a[hit, 1]) * (b[hit, 0] - a[hit, 0]) / (b[hit, 1] - a[hit, 1])
        at[at > x] = -np.inf
        n = int(at.argmax())
        door = np.array([[at[n], y]])
        line = np.concatenate([line[:n + 1], door, h[k:], h[:k + 1], door, line[n + 1:]])
    return line


def write(source, out, layout, copper):
    """The board file with the fills of the layout's pours replaced."""
    with open(source, encoding="utf-8") as f:
        text = f.read()
    by = {}
    for c in copper:
        by.setdefault(c.id, []).append(c)
    done, at = [], 0
    for start, end in blocks(text, "zone"):
        zone = text[start:end]
        node = parse(zone)
        uid = str((find1(node, "uuid") or find1(node, "tstamp") or ["", ""])[1])
        if uid not in {p.id for p in layout.pours}:
            continue
        kept, pos = [], 0
        for a, b in blocks(zone, "filled_polygon"):
            kept.append(zone[pos:a].rstrip())
            pos = b
        kept.append(zone[pos:].rstrip()[:-1])
        if not find(node, "filled_polygon"):
            kept = [zone.rstrip()[:-1]]
        new = "".join('\n(filled_polygon (layer "%s") (pts %s))' % (layout.layers[c.layer], " ".join(
            "(xy %.6f %.6f)" % tuple(p) for p in ring(c.shape))) for c in by.get(uid, ()))
        done += [text[at:start], "".join(kept), new, ")"]
        at = end
    with open(out, "w", encoding="utf-8") as f:
        f.write("".join([*done, text[at:]]))
    for ext in (".kicad_pro", ".kicad_dru"):
        side = os.path.splitext(source)[0] + ext
        if os.path.exists(side):
            shutil.copy(side, os.path.splitext(out)[0] + ext)


def blocks(text, word):
    """(start, end) of each outermost (word ...) in the text."""
    out, start = [], text.find("(" + word)
    while start >= 0:
        if text[start + len(word) + 1] not in " \t\n":
            start = text.find("(" + word, start + 1)
            continue
        depth, i, quoted = 0, start, False
        while True:
            c = text[i]
            if quoted:
                i += c == "\\"
                quoted = c != '"'
            elif c == '"':
                quoted = True
            elif c in "()":
                depth += 1 if c == "(" else -1
                if not depth:
                    break
            i += 1
        out.append((start, i + 1))
        start = text.find("(" + word, i)
    return out


def main(args):
    layout = read(args[0])
    t = time.time()
    copper = fill(layout)
    t = time.time() - t
    print("%s: %d pours, %.1f s%s" % (os.path.basename(args[0]), len(layout.pours), t,
                                      ", %d not read" % len(layout.unread) if layout.unread else ""))
    for p in layout.pours:
        for n in p.layers:
            theirs, ours = (shapely.union_all([c.shape for c in cu if c.id == p.id and c.layer == n])
                            for cu in (layout.copper, copper))
            lost, more = ([g for g in shapely.get_parts(a.difference(b.buffer(FAR))) if g.area > LEAST]
                          for a, b in ((theirs, ours), (ours, theirs)))
            print("  %s on %s: KiCad %.2f mm2, here %.2f" % (p.net, layout.layers[n], theirs.area, ours.area)
                  + "".join("; %s %s" % (w, ", ".join("%.2f @ %.1f,%.1f" % (g.area, *g.representative_point().coords[0])
                                                       for g in sorted(gs, key=lambda g: -g.area)[:4]))
                            for w, gs in (("missing", lost), ("extra", more)) if gs))
    if len(args) > 1:
        write(args[0], args[1], layout, copper)


if __name__ == "__main__":
    main(sys.argv[1:])

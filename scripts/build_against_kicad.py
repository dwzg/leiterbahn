#!/usr/bin/env python3
"""What does KiCad say of a board that was built without it?

    python3 scripts/build_against_kicad.py design.json layout.json out.kicad_pcb library-folder [board.kicad_pcb]
    kicad-cli pcb drc --refill-zones --save-board --format json --severity-all -o out.json out.kicad_pcb
    python3 scripts/build_against_kicad.py report out.json

The first runs with KiCad's Python (`pcbnew`) and uses nothing of this library: KiCad loads the footprints from its own
library, or takes the parts of the board the design was adopted from, puts them where layout.json says, joins the pads
as design.json says and lays the tracks and vias. Its DRC fills the pours itself, by the rules in the project file (not
in the first step: there KiCad does not know them yet), and is then a second opinion on all of it. `report` counts what
it found.
"""
import json
import os
import shutil
import sys
from collections import Counter


def outline(edge):
    """The lines of the board's edge: [[(x, y)]]; the corners of a rounded rectangle as arcs (start, mid, end)."""
    lines, arcs = [list(map(tuple, line)) for line in edge.get("lines", [])], []
    if edge.get("size"):
        (w, h), r = edge["size"], edge.get("radius", 0.0)
        k = r * (1 - 0.5 ** 0.5)
        lines += [[(r, 0), (w - r, 0)], [(w, r), (w, h - r)], [(w - r, h), (r, h)], [(0, h - r), (0, r)]]
        if r:
            arcs = [((0, r), (k, k), (r, 0)), ((w - r, 0), (w - k, k), (w, r)),
                    ((w, h - r), (w - k, h - k), (w - r, h)), ((r, h), (k, h - k), (0, h - r))]
    return lines, arcs


def make(design, layout, out, library, base=None):
    import pcbnew
    mm, at = pcbnew.FromMM, lambda p: pcbnew.VECTOR2I(pcbnew.FromMM(float(p[0])), pcbnew.FromMM(float(p[1])))
    with open(design) as f:
        d = json.load(f)
    with open(layout) as f:
        made = json.load(f)
    names = d.get("layers", ["F.Cu", "B.Cu"])
    board = pcbnew.LoadBoard(base) if base else pcbnew.BOARD()
    if not base:
        board.SetCopperLayerCount(len(names))
    ids = {n: board.GetLayerID(n) for n in names}
    nets = {}
    for name in d.get("nets", {}):
        nets[name] = board.FindNet(name)
        if nets[name] is None:
            nets[name] = pcbnew.NETINFO_ITEM(board, name)
            board.Add(nets[name])
    on = {pad: name for name, net in d["nets"].items() for pad in net.get("pads", [])}
    if base:
        for t in list(board.GetTracks()):
            board.Delete(t)
        seen, parts = Counter(), {}
        for f in board.GetFootprints():                       # (as adopt() names several parts of one name)
            ref = f.GetReference() or "X"
            seen[ref] += 1
            parts[ref if seen[ref] == 1 else "%s~%d" % (ref, seen[ref])] = f
    else:
        parts = {}
        for ref, part in d["parts"].items():
            lib, name = part["footprint"].split(":")
            f = pcbnew.FootprintLoad(os.path.join(library, lib + ".pretty"), name)
            f.SetReference(ref)
            board.Add(f)
            parts[ref] = f
            for pad in f.Pads():
                if on.get("%s.%s" % (ref, pad.GetNumber())):
                    pad.SetNet(nets[on["%s.%s" % (ref, pad.GetNumber())]])
    for ref, spot in made["spots"].items():
        f, back = parts[ref], spot.get("side") == "back"
        if f.IsFlipped() != back:
            f.Flip(f.GetPosition(), pcbnew.FLIP_DIRECTION_TOP_BOTTOM)
        f.SetPosition(at(spot["at"]))
        f.SetOrientationDegrees(spot.get("turn", 0.0))
    for t in made.get("tracks", []):
        for a, b in zip(t["path"], t["path"][1:]):  # noqa: B905
            s = pcbnew.PCB_TRACK(board)
            s.SetStart(at(a))
            s.SetEnd(at(b))
            s.SetWidth(mm(t["width"]))
            s.SetLayer(ids[t["layer"]])
            s.SetNet(nets[t["net"]])
            board.Add(s)
    for v in made.get("vias", []):
        s = pcbnew.PCB_VIA(board)
        s.SetPosition(at(v["at"]))
        s.SetWidth(mm(v["size"]))
        s.SetDrill(mm(v["drill"]))
        s.SetNet(nets[v["net"]])
        board.Add(s)
    if not base:
        lines, arcs = outline(d["edge"])
        for line in lines:
            for a, b in zip(line, line[1:]):  # noqa: B905
                s = pcbnew.PCB_SHAPE(board, pcbnew.SHAPE_T_SEGMENT)
                s.SetStart(at(a))
                s.SetEnd(at(b))
                s.SetLayer(pcbnew.Edge_Cuts)
                board.Add(s)
        for a, m, b in arcs:
            s = pcbnew.PCB_SHAPE(board, pcbnew.SHAPE_T_ARC)
            s.SetArcGeometry(at(a), at(m), at(b))
            s.SetLayer(pcbnew.Edge_Cuts)
            board.Add(s)
        for f in d.get("fills", []):
            z = pcbnew.ZONE(board)
            words = {"front": names[:1], "back": names[-1:], "inner": names[1:-1]}
            layers = pcbnew.LSET()
            for n in f.get("layers", ["front", "inner", "back"]):
                for name in words.get(n, [n]):
                    layers.AddLayer(ids[name])
            z.SetLayerSet(layers)
            z.SetNet(nets[f["net"]])
            w, h = d["edge"]["size"]
            corners = f.get("area") or [(0, 0), (w, 0), (w, h), (0, h)]
            z.AddPolygon(pcbnew.VECTOR_VECTOR2I([at(p) for p in corners]))
            z.SetLocalClearance(mm(f.get("clearance", 0.0)))
            z.SetMinThickness(mm(f.get("least", 0.2)))
            z.SetThermalReliefGap(mm(f.get("gap", 0.3)))
            z.SetThermalReliefSpokeWidth(mm(f.get("spoke", 0.3)))
            z.SetAssignedPriority(f.get("rank", 0))
            board.Add(z)
    pcbnew.SaveBoard(out, board)
    pro = os.path.splitext(out)[0] + ".kicad_pro"
    if base:
        shutil.copyfile(os.path.splitext(base)[0] + ".kicad_pro", pro)
    else:
        project(d, pro)


def project(d, path):
    """The design's rules as a project file of KiCad."""
    p = {"meta": {"filename": os.path.basename(path), "version": 3}, "board": {"design_settings": {}},
         "net_settings": {"meta": {"version": 5}, "classes": [{"name": "Default", "priority": 2147483647}]}}
    lim, usual = d.get("limits", {}), d.get("usual", {})
    p["board"]["design_settings"].setdefault("rules", {}).update({
        "min_clearance": lim["clearance"], "min_track_width": lim["track"], "min_via_diameter": lim["via"],
        "min_via_annular_width": lim["ring"], "min_through_hole_diameter": lim["drill"],
        "min_copper_edge_clearance": lim["edge"], "min_hole_clearance": lim["hole"],
        "min_hole_to_hole": lim["hole_to_hole"]})
    default = p["net_settings"]["classes"][0]
    via = usual.get("via", [0.6, 0.3])
    default.update(clearance=usual.get("clearance", 0.2), track_width=usual.get("track", 0.2), via_diameter=via[0],
                   via_drill=via[1])
    for name, net in d["nets"].items():
        if net.get("clearance") is not None:
            p["net_settings"]["classes"].append(dict(default, name="c " + name, clearance=net["clearance"], priority=1))
            p["net_settings"].setdefault("netclass_patterns", []).append({"netclass": "c " + name, "pattern": name})
    with open(path, "w") as f:
        json.dump(p, f)


def report(path):
    with open(path) as f:
        r = json.load(f)
    kinds = Counter(v["type"] for v in r["violations"])
    print("%s: %d unconnected; %s" % (
        os.path.basename(path), len(r["unconnected_items"]), dict(kinds) or "nothing else"))
    for v in r["violations"] + r["unconnected_items"]:
        if not v["type"].startswith(("silk", "lib_", "text", "footprint_symbol", "missing_courtyard")):
            print("   %s: %s" % (v["description"][:110], [
                (i["description"][:50], round(i["pos"]["x"], 2), round(i["pos"]["y"], 2)) for i in v["items"]]))


if __name__ == "__main__":
    if sys.argv[1] == "report":
        report(sys.argv[2])
    else:
        make(*sys.argv[1:])

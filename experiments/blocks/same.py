"""Do the classes make the board of examples/probe-wink? Same parts, nets and rules; and does the finished layout pass?"""
import os
import sys

from probe_wink import HERE, system

from leiterbahn import design, result

FOLDER = os.path.join(HERE, "..", "..", "examples", "probe-wink")


def compare():
    made = design.Design("probe-wink", folder=os.path.join(FOLDER, "parts"))
    s = system()
    s.onto(made)
    mine, theirs = made.model, design.load(os.path.join(FOLDER, "design.json"))
    prints = {r: p.footprint for r, p in theirs.parts.items() if not r.startswith("FID")}
    rule = lambda r: (r.kind, *sorted((tuple(sorted(r.of)), tuple(sorted(r.to)))), r.limit, r.vias, tuple(r.layers))       # noqa: E731
    nets = [{n: sorted(v.pads) for n, v in m.nets.items()} for m in (mine, theirs)]
    a, b = {rule(r) for r in mine.requirements}, {rule(r) for r in theirs.requirements}
    print("parts:  %d, %s" % (len(mine.parts), "the same" if {r: p.footprint for r, p in mine.parts.items()} == prints
                              else set({r: p.footprint for r, p in mine.parts.items()}.items()) ^ set(prints.items())))
    print("nets:   %d, %s" % (len(mine.nets), "the same" if nets[0] == nets[1] else [
        (n, nets[0].get(n), nets[1].get(n)) for n in set(nets[0]) | set(nets[1]) if nets[0].get(n) != nets[1].get(n)]))
    print("rules:  %d, %s" % (len(mine.requirements), "the same" if a == b else (sorted(a - b), sorted(b - a))))
    theirs.requirements = mine.requirements
    theirs.nets = {n: design.Net(mine.nets[n].pads, v.track, v.clearance, v.via) for n, v in theirs.nets.items()}
    layout, _ = result.finish(theirs, os.path.join(FOLDER, "parts", "footprints"),
                              result.load(os.path.join(FOLDER, "layout.json")))
    verdict = design.judge(theirs, layout)
    print("the layout of examples/probe-wink, held against the rules of the classes: %s" % str(verdict).splitlines()[0])
    return nets[0] == nets[1] and a == b and verdict.state == "passed"


if __name__ == "__main__":
    sys.exit(not compare())

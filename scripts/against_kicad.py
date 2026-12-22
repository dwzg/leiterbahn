#!/usr/bin/env python3
"""Hold leiterbahn's checker against KiCad's DRC, finding by finding.

    python3 scripts/against_kicad.py board.kicad_pcb drc.json [board.kicad_pcb drc.json ...]

drc.json is KiCad's own report of the same board:
    kicad-cli pcb drc --severity-all --all-track-errors --format json -o drc.json board.kicad_pcb

Findings are matched by the objects they name. "missed" is what KiCad has and the checker has
not: a bad board it would pass. "extra" is the other way round.
"""
import collections
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from leiterbahn.check import check  # noqa: E402
from leiterbahn.kicad.read import read  # noqa: E402

KINDS = {"clearance": "gap", "shorting_items": "gap", "tracks_crossing": "gap", "copper_edge_clearance": "edge",
         "hole_clearance": "hole", "hole_to_hole": "holes", "holes_co_located": "holes", "drill_out_of_range": "drill",
         "annular_width": "ring", "track_width": "track", "via_diameter": "via", "courtyards_overlap": "courtyards",
         "items_not_allowed": "keepout", "invalid_outline": "outline"}
OURS = {"short": "gap", "clearance": "gap"}
CAP = 199                        # KiCad stops counting a kind here


def compare(board, report):
    """dict(same, missed, extra): missed and extra as [(kind, text, (x, y))]."""
    with open(report) as f:
        drc = json.load(f)
    layout = read(board)
    ours = check(layout).findings
    loose = {"edge", "outline", "keepout"}               # KiCad names the edge's line, or leaves the area out
    theirs = {}
    for v in drc["violations"]:
        kind = KINDS.get(v["type"])
        if kind:
            ids = frozenset(i["uuid"] for i in v["items"])
            theirs.setdefault((kind, ids), v)
    mine = {}
    for f in ours:
        if f.kind not in ("open", "loose"):
            mine.setdefault((OURS.get(f.kind, f.kind), frozenset(i for i in f.items if i)), f)
    count = collections.Counter(k for k, _ in theirs)
    silent = {KINDS[c["key"]] for c in drc.get("ignored_checks", []) if c.get("key") in KINDS}

    def same(a, b):
        return a[0] == b[0] and (a[1] == b[1] or (a[0] in loose and a[1] & b[1]) or (len(b[1]) == 1 and b[1] <= a[1]))

    missed = [k for k in theirs if k not in mine and not any(same(k, m) for m in mine)]
    # (another word for a defect found here: two holes on one spot leave no ring round either)
    named = {i for k in mine if k[0] == "holes" for i in k[1]}
    other = [k for k in missed if k[0] == "ring" and k[1] <= named]
    missed = [k for k in missed if k not in other]
    extra = [k for k in mine if k not in theirs and not any(same(t, k) for t in theirs)]
    # (KiCad stops at the first defect between two objects: copper too near is not told again for its hole)
    pairs = {i for k, i in theirs if k in ("gap", "hole", "holes", "edge")}
    again = [k for k in extra if k[0] in ("gap", "hole", "holes") and k[1] in pairs]
    extra = [k for k in extra if k not in again]
    capped = [k for k in extra if count[k[0]] >= CAP]
    muted = [k for k in extra if k[0] in silent and k not in capped]
    extra = [k for k in extra if k not in capped and k not in muted]
    opens = "%d+%d" % tuple(sum(f.kind == k for f in ours) for k in ("open", "loose"))
    res = dict(same=len(theirs) - len(missed) - len(other), other=len(other), again=len(again),
               capped=len(capped), muted=len(muted), opens=(len(drc["unconnected_items"]), opens),
               missed=[(k[0], theirs[k]["description"] + ": " + "; ".join(i["description"] for i in theirs[k]["items"]),
                        tuple(theirs[k]["items"][0]["pos"].values())) for k in missed],
               extra=[(k[0], mine[k].text, (*mine[k].at, mine[k].layer)) for k in extra], unread=layout.unread)
    return res


def main(args):
    bad = 0
    for board, report in zip(args[::2], args[1::2], strict=True):
        r = compare(board, report)
        print("%s: same %d, missed %d, extra %d, open %d/%s (KiCad/here open+loose)%s%s%s%s" % (
            os.path.basename(board), r["same"], len(r["missed"]), len(r["extra"]), *r["opens"],
            ", %d told as another kind" % r["other"] if r["other"] else "",
            ", %d beyond KiCad's count" % r["capped"] if r["capped"] else "",
            ", %d in checks the project has switched off" % r["muted"] if r["muted"] else "",
            ", %d not read" % len(r["unread"]) if r["unread"] else ""))
        for what in ("missed", "extra"):
            seen = collections.Counter()
            for kind, text, at in r[what]:
                seen[kind] += 1
                if seen[kind] <= 4:
                    print("  %s %s: %s @ %s" % (what, kind, text, at))
            for kind, n in seen.items():
                if n > 4:
                    print("  %s %s: %d in all" % (what, kind, n))
        bad += len(r["missed"]) + (sum(map(int, r["opens"][1].split("+"))) < r["opens"][0])
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

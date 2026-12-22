"""The checker, on a board small enough to know the right answer by heart. Needs no KiCad."""
import json
import math

import pytest

pytest.importorskip("shapely")
from leiterbahn import gerber  # noqa: E402
from leiterbahn.check import check  # noqa: E402
from leiterbahn.kicad.read import read  # noqa: E402

RULES = dict(min_clearance=0.1, min_track_width=0.15, min_via_diameter=0.5, min_via_annular_width=0.1,
             min_through_hole_diameter=0.3, min_copper_edge_clearance=0.3, min_hole_clearance=0.25,
             min_hole_to_hole=0.25)
PROJECT = {"board": {"design_settings": {"rules": RULES}},
           "net_settings": {"classes": [{"name": "Default", "clearance": 0.2},
                                        {"name": "Fast", "clearance": 0.2, "diff_pair_gap": 0.12, "priority": 1}],
                            "netclass_patterns": [{"pattern": "D_*", "netclass": "Fast"}]}}


def track(x1, y1, x2, y2, net="A", layer="F.Cu", width=0.2, uid="t"):
    return '(segment (start %s %s) (end %s %s) (width %s) (layer "%s") (net "%s") (uuid "%s"))' % (
        x1, y1, x2, y2, width, layer, net, uid)


def via(x, y, net="A", size=0.6, drill=0.3, uid="v"):
    return '(via (at %s %s) (size %s) (drill %s) (layers "F.Cu" "B.Cu") (net "%s") (uuid "%s"))' % (
        x, y, size, drill, net, uid)


def pad(number, x, y, net="A", uid="p", kind="smd", more='(size 1 1) (layers "F.Cu" "F.Mask" "F.Paste")', shape="rect"):
    return '(pad "%s" %s %s (at %s %s) %s (net "%s") (uuid "%s"))' % (number, kind, shape, x, y, more, net, uid)


def part(ref, x, y, *body, turn=0, attr=""):
    return '(footprint "f" (layer "F.Cu") (uuid "%s") (at %s %s %s) (property "Reference" "%s") %s %s)' % (
        ref, x, y, turn, ref, attr, " ".join(body))


def pour(net, *points, layer="F.Cu", clearance=0.2, uid="z"):
    return ('(zone (net "%s") (layer "%s") (uuid "%s") (connect_pads (clearance %s)) '
            '(filled_polygon (layer "%s") (pts %s)))' % (
                net, layer, uid, clearance, layer, " ".join("(xy %s %s)" % p for p in points)))


def board(tmp_path, *items, project=PROJECT, edge=(0, 0, 20, 10)):
    path = tmp_path / "b.kicad_pcb"
    path.write_text('(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))'
                    '(gr_rect (start %s %s) (end %s %s) (layer "Edge.Cuts") (uuid "edge")) %s)'
                    % (*edge, "\n".join(items)))
    (tmp_path / "b.kicad_pro").unlink(missing_ok=True)
    if project:
        (tmp_path / "b.kicad_pro").write_text(json.dumps(project))
    return read(str(path))


def kinds(layout):
    return sorted(f.kind for f in check(layout).findings)


TWO = part("R1", 3, 5, pad(1, 0, 0, uid="p1")), part("R2", 9, 5, pad(1, 0, 0, uid="p2"))


def test_a_right_board_has_no_findings(tmp_path):
    report = check(board(tmp_path, *TWO, track(3, 5, 9, 5)))
    assert report.ok and report.findings == [] and report.unread == []
    assert report.unchecked                                  # and it says what it did not look at


def test_open_net(tmp_path):
    assert kinds(board(tmp_path, *TWO)) == ["open"]
    assert kinds(board(tmp_path, *TWO, track(3, 5, 9, 5, layer="B.Cu"))) == ["loose", "open"]
    # a via at each end takes it there
    assert kinds(board(tmp_path, *TWO, track(3, 5, 9, 5, layer="B.Cu"), via(3, 5, uid="v1"), via(9, 5, uid="v2"))) == []


def test_clearance_is_measured_to_the_micrometre(tmp_path):
    # a 0.2 mm track from y = 6 up; the other's edge ends `gap` above it
    for gap, want in ((0.2, []), (0.198, ["clearance"]), (0.0, ["short"]), (-0.05, ["short"])):
        got = check(board(tmp_path, *TWO, track(3, 5, 9, 5), track(5, 5.2 + gap, 7, 5.2 + gap, "B", uid="b"))).findings
        assert [f.kind for f in got if f.kind != "loose"] == want, gap
    f = next(f for f in check(board(tmp_path, *TWO, track(3, 5, 9, 5), track(5, 5.35, 7, 5.35, "B", uid="b"))).findings
             if f.kind == "clearance")
    assert f.value == pytest.approx(0.15, abs=1e-6) and f.limit == 0.2
    assert set(f.items) == {"t", "b"} and f.layer == "F.Cu"


def test_round_ends_are_measured_from_their_middle(tmp_path):
    # 0.1488 mm from a track's end to a via, at an angle where the corners of both polygons are farthest
    a = board(tmp_path, track(5, 5, 8, 9, uid="t"), via(5 - 0.5488 * 0.76, 5 - 0.5488 * 0.65, "B"))
    gap = 0.5488 * math.hypot(0.76, 0.65) - 0.4
    assert [f.value for f in check(a).findings if f.kind == "clearance"] == [pytest.approx(gap, abs=1e-6)]


def test_a_pair_may_run_at_its_own_gap(tmp_path):
    pair = [track(5, 2, 9, 2, "D_P", uid="p"), track(5, 2.33, 9, 2.33, "D_N", uid="n")]
    assert "clearance" not in kinds(board(tmp_path, *pair))
    assert "clearance" in kinds(board(tmp_path, *pair, track(5, 1.67, 9, 1.67, "B", uid="b")))


def test_a_pour_keeps_its_own_clearance(tmp_path):
    square = [(5, 6), (9, 6), (9, 8), (5, 8)]
    got = [board(tmp_path, *TWO, track(3, 5, 9, 5), pour("G", *((x, y - 0.6) for x, y in square), clearance=c))
           for c in (0.2, 0.5)]
    assert ["clearance" in kinds(b) for b in got] == [False, True]


def test_edge_and_beyond(tmp_path):
    assert "edge" not in kinds(board(tmp_path, track(5, 0.4, 9, 0.4)))
    assert "edge" in kinds(board(tmp_path, track(5, 0.35, 9, 0.35)))
    assert "edge" in kinds(board(tmp_path, track(5, -3, 9, -3)))            # off the board altogether
    loose = dict(PROJECT, board={"design_settings": {"rules": {}}})
    assert "edge" in kinds(board(tmp_path, track(5, 0, 9, 0), project=loose))        # whatever the limit


def test_holes_drills_and_rings(tmp_path):
    assert "hole" in kinds(board(tmp_path, via(5, 5, size=0.7, drill=0.65), track(4, 5.65, 6, 5.65, "B")))
    assert "holes" in kinds(board(tmp_path, via(5, 5, uid="a"), via(5.5, 5, uid="b")))
    assert "holes" in kinds(board(tmp_path, via(5, 5, uid="a"), via(5, 5, uid="b"),
                                  project=dict(PROJECT, board={"design_settings": {"rules": {}}})))
    assert "drill" in kinds(board(tmp_path, via(5, 5, drill=0.25)))
    assert "ring" in kinds(board(tmp_path, via(5, 5, drill=0.401)))          # half a micrometre short
    assert "ring" not in kinds(board(tmp_path, via(5, 5, drill=0.4)))
    assert "via" in kinds(board(tmp_path, via(5, 5, size=0.45, drill=0.3)))
    assert "track" in kinds(board(tmp_path, track(5, 5, 6, 5, width=0.12)))


def test_an_unplated_hole_in_a_pour(tmp_path):
    # the pad names the outer layers only; the drill goes through all
    peg = part("J1", 5, 5, '(pad "" np_thru_hole circle (at 0 0) (size 0.8 0.8) (drill 0.8) (layers "F&B.Cu") '
                           '(uuid "peg"))')
    assert "hole" in kinds(board(tmp_path, peg, pour("G", (3, 3), (8, 3), (8, 8), (3, 8), layer="B.Cu")))


def test_courtyards_and_rule_areas(tmp_path):
    yard = '(fp_rect (start -1 -1) (end 1 1) (layer "F.CrtYd") (uuid "c%s"))'
    parts = [part("R1", 5, 5, yard % 1), part("R2", 6.9, 5, yard % 2)]
    assert kinds(board(tmp_path, *parts)) == ["courtyards"]
    assert kinds(board(tmp_path, parts[0], part("R2", 7, 5, yard % 2))) == []
    area = ('(zone (layers "F.Cu") (uuid "k") (name "antenna") (keepout (tracks not_allowed) (vias allowed) '
            '(pads allowed) (copperpour allowed)) (polygon (pts (xy 4 4) (xy 8 4) (xy 8 6) (xy 4 6))))')
    assert "keepout" in kinds(board(tmp_path, area, track(3, 5, 9, 5)))
    assert "keepout" not in kinds(board(tmp_path, area, track(3, 5, 9, 5, layer="B.Cu")))


def test_net_tie_joins_its_own_nets_only(tmp_path):
    tie = part("NT1", 5, 5, pad(1, -1, 0, "A", "p1"), pad(2, 1, 0, "B", "p2"),
               '(fp_poly (pts (xy -1 -0.2) (xy 1 -0.2) (xy 1 0.2) (xy -1 0.2)) (width 0) (fill solid) '
               '(layer "F.Cu") (uuid "d"))',
               attr='(net_tie_pad_groups "1,2")')
    assert kinds(board(tmp_path, tie, track(2, 5, 4, 5, "A", uid="a"), track(6, 5, 8, 5, "B", uid="b"))) == []
    assert "short" in kinds(board(tmp_path, tie, track(5, 5, 5, 8, "C", uid="c")))


def test_what_cannot_be_read_is_told(tmp_path):
    text = '(gr_text "hello" (at 5 5) (layer "F.Cu") (uuid "x"))'
    report = check(board(tmp_path, text))
    assert report.unread and not report.ok and not report.findings
    assert any("rules" in w for w in check(board(tmp_path, project=None)).unread)


def test_large_pours_are_measured_right(tmp_path):
    # a comb of a thousand corners round a track: cut up for speed, and as near as before
    comb = [(1, 9), *((1 + i * 0.018, 6 + (0.3 if i % 2 else 0.0)) for i in range(1000)), (19, 9)]
    report = check(board(tmp_path, pour("G", *comb), track(3, 5.75, 9, 5.75)))
    found = [f for f in report.findings if f.kind == "clearance"]
    assert len(found) == 1 and found[0].value == pytest.approx(0.15, abs=1e-6)


def test_gerbers_hold_what_was_checked(tmp_path):
    rows = pytest.importorskip("gerbonara")
    slot = pad(3, 6, 2, "B", "s", "thru_hole", '(size 1 2) (drill oval 0.6 1.4) (layers "*.Cu" "*.Mask")', "oval")
    ring = pour("G", (12, 2), (18, 2), (18, 8), (12, 8), (12, 5), (14, 5), (14, 6), (16, 6), (16, 4), (14, 4), (14, 5),
                (12, 5))
    layout = board(tmp_path, *TWO, track(3, 5, 9, 5), via(7, 5), part("J1", 3, 5, slot, turn=90), ring)
    names = gerber.write(layout, str(tmp_path / "fab"))
    assert set(names) == {"b-" + n for n in (
        "F_Cu.gbr", "B_Cu.gbr", "F_Mask.gbr", "B_Mask.gbr", "F_Paste.gbr", "B_Paste.gbr", "Edge_Cuts.gbr", "PTH.drl")}
    top = rows.GerberFile.open(str(tmp_path / "fab" / "b-F_Cu.gbr"))
    (x0, y0), (x1, y1) = top.bounding_box(rows.utils.MM)
    assert (x0, x1, y0, y1) == pytest.approx((2.5, 18, -8, 2), abs=0.001)            # y up in the file
    text = (tmp_path / "fab" / "b-F_Cu.gbr").read_text()
    assert text.count("%LPC*%") == 1 and "X7000000Y-5000000D03*" in text          # the pour's opening; the via
    drill = (tmp_path / "fab" / "b-PTH.drl").read_text()
    assert "X7.0000Y-5.0000" in drill and "G85" in drill


def test_no_fab_files_without_an_outline(tmp_path):
    layout = board(tmp_path)
    layout.outline = None
    assert kinds(layout) == ["outline"]
    with pytest.raises(ValueError):
        gerber.write(layout, str(tmp_path / "fab"))


def test_a_ring_goes_from_the_layers_where_nothing_touches_it(tmp_path):
    def rings(*items):
        board(tmp_path, *items)
        path = tmp_path / "b.kicad_pcb"
        path.write_text(path.read_text().replace('(2 "B.Cu"', '(4 "In1.Cu" signal) (6 "In2.Cu" signal) (2 "B.Cu"'))
        return sorted(c.layer for c in read(str(path)).copper if c.id == "v")

    v = via(5, 5)[:-1] + " (remove_unused_layers yes) (keep_end_layers yes)%s)"
    assert rings(v % "") == [0, 3]
    assert rings(v % ' (zone_layer_connections "In2.Cu")') == [0, 2, 3]
    assert rings(v % "", track(5, 5, 9, 5, layer="In1.Cu")) == [0, 1, 3]
    assert rings(v % "", track(5, 5, 9, 5, layer="In1.Cu", net="B")) == [0, 3]
    assert rings(v % "", track(5, 5.3, 9, 5.3, layer="In1.Cu")) == [0, 3]      # on the ring, but not on the hole
    assert rings(v % "", via(5.5, 5, uid="w")) == [0, 1, 2, 3]                 # a via of its net counts on all
    assert rings(v % "", via(5.6, 5, uid="w")) == [0, 3]                       # edge to edge is not touching
    assert rings(v % "", part("R1", 5.5, 5, pad(1, 0, 0))) == [0, 3]           # a pad only on its own layer

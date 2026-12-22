"""The pours, on a board small enough to know the right answer by heart. Needs no KiCad."""
import math

import pytest

pytest.importorskip("shapely")
import shapely  # noqa: E402
from shapely.geometry import Point, box  # noqa: E402
from test_check import board, kinds, pad, part  # noqa: E402

from leiterbahn.check import check  # noqa: E402
from leiterbahn.layout import Copper, Hole, Join, Keepout, Layout, Pour, Rules, disc, stroke  # noqa: E402
from leiterbahn.pour import fill, filled  # noqa: E402

RULES = dict(clearance=0.1, default=0.2, edge=0.3, hole=0.25)


def pad_of(net, x, y, w=1.0, h=1.0, uid="p", **more):
    return Copper("pad", net, 0, box(x - w / 2, y - h / 2, x + w / 2, y + h / 2), uid, uid, part="R", **more)


def wall(net, layer, shape, name, uid):
    return Copper("track", net, layer, shape, name, uid, width=0.2)


def pour_of(net="G", shape=None, **more):
    return Pour(**{"net": net, "shape": shape or box(0, 0, 20, 10), "layers": (0,), "clearance": 0.2,
                   "least": 0.2, "gap": 0.3, "spoke": 0.4, "id": "z", **more})


def lay(*copper, pours=None, **more):
    return Layout("b", ["F.Cu", "B.Cu"], box(0, 0, 20, 10), list(copper), pours=pours or [pour_of()],
                  rules=Rules(**RULES), **more)


def shape(layout, **which):
    return shapely.union_all([c.shape for c in fill(layout) if all(getattr(c, k) == v for k, v in which.items())])


G = pad_of("G", 4, 5, uid="g")


def test_it_gives_way_to_the_edge_foreign_copper_and_holes_and_no_more_than_asked_for():
    a = lay(G, wall("A", 0, stroke([(9, 2), (9, 8)], 0.2), "t", "t"),
            holes=[Hole("", disc(14, 5, 1), 2, False, "H", "h", (0, 1))])
    s = shape(a)
    for what, limit in ((a.outline.boundary, 0.3), (a.copper[1].shape, 0.2), (a.holes[0].shape, 0.25)):
        assert limit - 1e-4 < s.distance(what) < limit + 0.004
    assert kinds(filled(a)) == ["loose"]                                       # (the track, which leads nowhere)


def test_a_hole_may_ask_for_more_than_the_board_does():
    h = Hole("", disc(14, 5, 1), 2, False, "H", "h", (0, 1), clearance=1.5)
    s = shape(lay(G, holes=[h]))
    assert 1.5 - 1e-4 < s.distance(h.shape) < 1.505
    near = wall("A", 0, stroke([(14, 7), (14, 8)], 0.2), "t", "t")
    assert [f.kind for f in check(lay(near, holes=[h])).findings if f.kind == "hole"] == ["hole"]


def test_a_pad_hangs_on_four_spokes_of_the_width_asked_for():
    s = shape(lay(G))
    ring = box(3.5, 4.5, 4.5, 5.5).buffer(0.15).exterior                       # half way through the gap
    cuts = shapely.get_parts(s.intersection(ring))
    assert len(cuts) == 4
    assert all(abs(c.length - 0.4) < 0.002 for c in cuts)
    assert s.intersects(G.shape)


@pytest.mark.parametrize("turn, angle, at", [(0, 0, (5, 0)), (30, 0, (5, 30)), (0, 45, (5, 45)), (90, 45, (5, 45))])
def test_spokes_turn_with_the_pad(turn, angle, at):
    p = Copper("pad", "G", 0, disc(10, 5, 1), "p", "p", join=Join(angle=angle, turn=turn))
    s = shape(lay(p))
    r, a = 1.15, math.radians(at[1])
    assert s.intersects(Point(10 + r * math.cos(a), 5 - r * math.sin(a)))      # (y points down)
    assert not s.intersects(Point(10 + r * math.cos(a + math.pi / 4), 5 - r * math.sin(a + math.pi / 4)))


@pytest.mark.parametrize("how, ring, covered", [("solid", None, True), ("none", None, False), ("plated", None, True),
                                                ("plated", 0.2, False), ("spokes", None, False)])
def test_how_a_pad_is_joined(how, ring, covered):
    for p, j in ((how, None), ("none" if how != "none" else "solid", Join(how))):          # the pad's word goes first
        other = pad_of("G", 15, 5, uid="o", join=Join("solid"))                # (or the pour reaches nothing at all)
        s = shape(lay(pad_of("G", 4, 5, uid="g", join=j, ring=ring), other, pours=[pour_of(join=p)]))
        assert s.covers(G.shape) == covered
        assert s.intersects(G.shape) == (how != "none")


def test_no_neck_is_narrower_than_the_least_and_one_of_exactly_that_stays():
    for gap, joined in ((0.2, True), (0.18, False)):
        half = 0.2 + gap / 2                                                   # two walls with a gate between them
        walls = [wall("A", 0, box(9, 0, 10, 5 - half), "t", "1"),
                 wall("B", 0, box(9, 5 + half, 10, 10), "t", "2")]
        far = pad_of("G", 15, 5, uid="far")
        pieces = fill(lay(G, far, *walls))
        assert len(pieces) == (1 if joined else 2)
        thin = shapely.union_all([p.shape for p in pieces])
        core = thin.buffer(-0.096).buffer(0.0965)
        assert thin.difference(core).area < 0.01


def test_pieces_that_reach_no_pad_go_unless_they_are_kept():
    dam = wall("A", 0, box(9, 0, 9.2, 10), "t", "t")
    assert shape(lay(G, dam)).bounds[2] < 9
    assert shape(lay(G, dam, pours=[pour_of(islands=0.0)])).bounds[2] > 19
    assert shape(lay(G, dam, pours=[pour_of(islands=500.0)])).bounds[2] < 9
    assert shape(lay(dam)).bounds[2] > 19                       # it reaches nothing at all: that is meant


def test_a_piece_reaches_a_pad_over_a_via_and_the_other_side():
    dam = wall("A", 0, box(9, 0, 9.2, 10), "t", "t")
    vias = [Copper("via", "G", n, disc(x, 5, 0.3), "via", "v%d" % x) for x in (7, 12) for n in (0, 1)]
    holes = [Hole("G", disc(x, 5, 0.15), 0.3, True, "via", "v%d" % x, (0, 1), "via") for x in (7, 12)]
    back = wall("G", 1, stroke([(7, 5), (12, 5)], 0.3), "b", "b")
    assert shape(lay(G, dam, back, *vias, holes=holes)).bounds[2] > 19
    assert shape(lay(G, dam, *vias, holes=holes)).bounds[2] < 9


def test_the_higher_rank_goes_first_and_the_lower_one_takes_what_it_leaves():
    small = pour_of("V", box(8, 2, 14, 8), rank=1, id="v")
    v = pad_of("V", 11, 5, uid="v1")
    a = lay(G, v, pours=[pour_of(), small])
    s, t = shape(a, net="G"), shape(a, net="V")
    assert t.area > 30 and 0.2 - 1e-4 < s.distance(t) < 0.206
    lost = lay(G, v, wall("A", 0, box(11.9, 2, 12, 8), "t", "t"), pours=[pour_of(), small])
    assert shape(lost, net="V").bounds[2] < 12                                 # its right part reached no pad ...
    assert shape(lost, net="G").intersects(Point(13, 5))                       # ... and is G's now
    assert not [f for f in check(filled(lost)).findings if f.kind in ("short", "clearance")]


def test_pours_of_one_net_join():
    a = lay(G, pours=[pour_of(shape=box(0, 0, 10, 10)), pour_of(shape=box(8, 0, 20, 10), rank=1, id="y")])
    assert len(shapely.get_parts(shape(a))) == 1
    assert {c.id for c in fill(a)} == {"y", "z"}


def test_pours_drawn_edge_to_edge_join():
    left, right = box(0, 0, 10, 10), box(10, 0, 20, 10)
    a, b = fill(lay(G, pad_of("G", 16, 5, uid="h"), pours=[pour_of(shape=left), pour_of(shape=right, id="y")]))
    assert a.shape.distance(b.shape) == 0
    kept = Copper("pour", "G", 0, right, "pour", "not in the list")
    assert shape(lay(G, kept, pours=[pour_of(shape=left)]), id="z").distance(right) == 0


def test_rule_areas_net_ties_and_copper_of_no_net():
    k = Keepout("k", box(8, 2, 12, 8), (0,), frozenset(["pour"]))
    assert not shape(lay(G, keepouts=[k])).intersects(box(8.01, 2.01, 11.99, 7.99))
    k.bans = frozenset(["track"])
    assert shape(lay(G, keepouts=[k])).covers(k.shape)
    drawn = dict(kind="drawing", net="", layer=0, shape=stroke([(4, 5), (7, 5)], 0.3), name="d", id="d", part="R")
    assert shape(lay(G, Copper(**drawn))).distance(Point(7, 5)) > 0.3
    assert shape(lay(G, Copper(**drawn, tie=True))).covers(Point(7, 5))


def test_corners():
    for corner, area in (("", 0), ("cut", 4 * 0.5), ("round", 4 * (1 - math.pi / 4))):
        s = shape(lay(pad_of("G", 10, 5, uid="g", join=Join("solid")),
                      pours=[pour_of(shape=box(5, 2, 15, 8), corner=corner, radius=1.0)]))
        assert abs(60 - s.area - area) < 0.03


def test_a_pour_read_from_kicad(tmp_path):
    zone = ('(zone (net "A") (layer "F.Cu") (uuid "z") (priority 2) (connect_pads thru_hole_only (clearance 0.4)) '
            '(min_thickness 0.25) (fill yes (thermal_gap 0.3) (thermal_bridge_width 0.5) (smoothing fillet) (radius 1) '
            '(island_removal_mode 2) (island_area_min 7)) '
            '(polygon (pts (xy 1 1) (xy 19 1) (xy 19 9) (xy 1 9))))')
    thru = '(size 1.6 1.6) (drill 0.8) (layers "*.Cu") (zone_connect 1) (thermal_gap 0.6)'
    j1 = pad(1, 0, 0, uid="p1", kind="thru_hole", shape="circle", more=thru)
    a = board(tmp_path, zone, part("J1", 5, 5, j1, turn=90), part("R1", 12, 5, pad(1, 0, 0, uid="p2"),
                                                                pad(2, 2, 0, "B", uid="p3")))
    (p,), q = a.pours, next(c for c in a.copper if c.id == "p1")
    assert (p.net, p.layers, p.rank, p.join, p.clearance) == ("A", (0,), 2, "plated", 0.4)
    assert (p.least, p.gap, p.spoke, p.corner, p.radius, p.islands) == (0.25, 0.3, 0.5, "round", 1.0, 7.0)
    assert (q.join.how, q.join.gap, q.join.width, abs(q.join.angle)) == ("spokes", 0.6, None, 45)
    assert kinds(a) == ["open"] and kinds(filled(a)) == []

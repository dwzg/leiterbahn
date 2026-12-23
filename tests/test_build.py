"""From a design to a checked board: placing, routing, judging, keeping what still fits. No KiCad, but the router."""
import copy
import dataclasses
import json
import math
import shutil

import pytest

pytest.importorskip("shapely")
from shapely.geometry import LineString, Point, Polygon, box  # noqa: E402

from leiterbahn import __main__ as cli  # noqa: E402
from leiterbahn import build, check, design, place, pour, result, route, solver  # noqa: E402
from leiterbahn import footprint as fp  # noqa: E402
from leiterbahn.layout import Copper, Keepout, cover  # noqa: E402
from leiterbahn.verdict import clear, edge, gap, length, near, path, side, width  # noqa: E402

LIMITS = dict(clearance=0.1, track=0.1, via=0.45, ring=0.1, drill=0.2, edge=0.3, hole=0.25, hole_to_hole=0.25)


@pytest.fixture(autouse=True)
def router():
    if shutil.which("cargo") is None:
        try:
            solver.binary()
        except (OSError, RuntimeError):
            pytest.skip("neither leiterbahn-route nor cargo")


@pytest.fixture
def lib(tmp_path):
    folder = tmp_path / "parts" / "footprints" / "Lib"
    folder.mkdir(parents=True)

    def smd(numbers, step=1.0, radius=0.0):
        return [fp.Pad(n, (i * step, 0.0), (0.6, 0.6), radius=radius, copper=("front",), mask=("front",),
                       paste=("front",)) for i, n in enumerate(numbers)]
    for name, pads in (("Two", smd("12")), ("Six", smd("123456")), ("Round", smd("12", 1.5, 0.3))):
        fp.save(fp.Footprint("Lib:" + name, pads), folder / (name + ".json"))
    return tmp_path


def start(lib, size=(20, 10), **more):
    return design.Design("t", size=size, folder=str(lib / "parts"),
                         **{"limits": LIMITS, "clearance": 0.15, "track": 0.2, "via": (0.6, 0.3), **more})


def part(d, ref, kind="Two", at=None, **more):
    n = {"Two": 2, "Six": 6, "Round": 2}[kind]
    return d.part(ref, kind, "Lib:" + kind, pins={i + 1: "" for i in range(n)}, at=at, **more)


def made(d, before=None, **more):
    return build.build(d.model, d.footprints, before, **more)


def joined(d, spots=None, **more):
    """Only routed: the parts are where the design has them."""
    res = result.Result("t", dict({r: p.fixed for r, p in d.model.parts.items() if p.fixed}, **(spots or {})))
    layout, left = route.route(d.model, d.footprints, res, str(d.footprints), **more)
    return res, layout, left


def long(res, net):
    return sum(math.dist(a, b) for t in res.tracks if t.net == net for a, b in zip(t.path, t.path[1:], strict=False))


def circuit(lib, **more):
    """An IC with a capacitor and a connector at the edge."""
    d = start(lib, **more)
    u, c, j = part(d, "U1", "Six"), part(d, "C1"), part(d, "J1", "Six")
    d.net("3V3", u[1], c[1], j[1])
    d.net("GND", u[2], c[2], j[2])
    for i in (3, 4, 5, 6):
        d.net("S%d" % i, u[i], j[9 - i])
    d.fill("GND")
    d.require(near(c[1], u[1], 2.5), why="datasheet")
    d.require(edge(j, 1), why="a cable")
    return d


def test_a_design_becomes_a_board_with_nothing_wrong_and_the_same_one_each_time(lib):
    d = circuit(lib)
    a, b = made(d, tries=2), made(d, tries=2)
    assert a.verdict.state == "passed", str(a.verdict)
    assert not check.check(a.layout).findings
    assert result.dumps(a.result) == result.dumps(b.result)
    assert result.dumps(result.loads(result.dumps(a.result))) == result.dumps(a.result)


def test_a_small_change_moves_only_what_it_has_to(lib):
    d = circuit(lib, size=(24, 14))
    first = made(d).result
    same = made(d, copy.deepcopy(first))
    assert result.dumps(same.result) == result.dumps(first)

    r = part(d, "R1")
    d.net("S3", r[1])
    d.net("GND", r[2])
    more = made(d, copy.deepcopy(first))
    assert more.verdict.state == "passed", str(more.verdict)
    assert {ref: s for ref, s in more.result.spots.items() if ref != "R1"} == first.spots
    old = [t for t in first.tracks if t.net != "S3"]
    assert old and all(t in more.result.tracks for t in old if t.net in ("S4", "S5"))


def test_a_part_put_on_a_track_moves_that_track_only(lib):
    d = start(lib, size=(24, 14))
    a, b, c, e = (part(d, r, at=at) for r, at in (("A", (3, 3)), ("B", (20, 3)), ("C", (3, 11)), ("E", (20, 11))))
    d.net("X", a[2], b[1])
    d.net("Y", c[2], e[1])
    d.open(a[1], b[2], c[1], e[2])
    first = made(d).result
    r = part(d, "R1", at=(12, 3))
    d.open(r[1], r[2])
    said = []
    b = made(d, copy.deepcopy(first), say=said.append)
    assert b.verdict.state == "passed", str(b.verdict)
    of = {n: [[t for t in x.tracks if t.net == n] for x in (first, b.result)] for n in "XY"}
    assert of["Y"][0] == of["Y"][1] and of["X"][0] != of["X"][1]
    assert not [t for t in said if "anew" in t]


def test_what_is_to_be_near_is_so_even_without_a_net_between(lib):
    d = start(lib, size=(30, 20))
    a, b = part(d, "A", at=(3, 3)), part(d, "B")
    c = part(d, "C", at=(27, 17))
    d.net("X", b[1], c[1])                                                                  # it pulls the other way
    d.net("Y", b[2], c[2])
    d.open(a[1], a[2])
    d.require(near(b[1], a[1], 2.5), why="heat")
    found = place.place(d.model, d.footprints, str(lib), seeds=[1])[0]
    assert not found.wrong and not found.unmet


def test_tracks_go_round_a_notch_in_the_board(lib):
    d = design.Design("t", folder=str(lib / "parts"), limits=LIMITS, clearance=0.15, track=0.2, via=(0.6, 0.3))
    corners = [(0, 0), (8, 0), (8, 7), (12, 7), (12, 0), (20, 0), (20, 10), (0, 10), (0, 0)]
    d.cut(corners)
    a, b = part(d, "A", at=(4, 2)), part(d, "B", at=(15, 2))
    d.net("X", a[1], b[1])
    d.open(a[2], b[2])
    res, layout, left = joined(d)
    assert not left and not check.check(layout).findings
    assert all(Polygon(corners).buffer(-0.299).covers(c.shape) for c in layout.copper)


def test_a_new_requirement_moves_its_part_and_a_new_width_lays_its_net_anew(lib):
    d = circuit(lib, size=(24, 14))
    r = part(d, "R1", side="front")
    d.net("S3", r[1])
    d.net("GND", r[2])
    first = made(d).result
    d.require(near(r[2], d.model.nets["GND"].pads[0], 2.0), why="asked for later")
    b = made(d, copy.deepcopy(first))
    assert b.verdict.state == "passed", str(b.verdict)
    assert {ref for ref in first.spots if first.spots[ref] != b.result.spots[ref]} <= {"R1"}

    d.net("S6", track=0.4)
    wide = made(d, copy.deepcopy(b.result))
    assert max(t.width for t in wide.result.tracks if t.net == "S6") == 0.4
    assert wide.result.spots == b.result.spots


def test_where_parts_do_not_fit_nothing_is_routed_and_it_is_said(lib):
    d = start(lib, size=(5, 3))
    for i in range(6):
        d.net("N%d" % (i // 2), part(d, "R%d" % i, "Six")[1])
    for ref in d.model.parts:
        d.open(*("%s.%d" % (ref, i) for i in range(2, 7)))
    b = made(d, tries=1)
    assert b.verdict.state == "failed" and not b.result.tracks
    assert "do not fit" in b.notes[0]


def test_a_side_is_kept_and_the_back_is_only_used_where_the_front_is_full(lib):
    d = circuit(lib)
    assert {s.side for s in made(d).result.spots.values()} == {"front"}
    d.require(side("C1", "back"), why="height")
    b = made(d)
    assert b.verdict.state == "passed", str(b.verdict)
    assert b.result.spots["C1"].side == "back"

    d = start(lib, size=(8, 5))
    for i in range(12):
        d.net("N%d" % (i // 2), *(part(d, "R%d" % i)[k] for k in (1,)))
        d.open("R%d.2" % i)
    found = place.place(d.model, d.footprints, str(lib))[0]
    assert not found.wrong
    assert {s.side for s in found.spots.values()} == {"front", "back"}


def test_parts_stay_on_a_board_that_is_no_rectangle_and_out_of_areas(lib):
    d = design.Design("t", folder=str(lib / "parts"), limits=LIMITS, clearance=0.15, track=0.2, via=(0.6, 0.3))
    corners = [(5, 5), (25, 5), (25, 12), (13, 12), (13, 20), (5, 20), (5, 5)]
    d.cut(corners)
    for i in range(8):
        r = part(d, "R%d" % i)
        d.net("N%d" % (i % 3), r[1])
        d.net("GND", r[2])
    d.keep_free([(5, 5), (15, 5), (15, 9), (5, 9)], bans=("pad", "track", "via"))
    b = made(d)
    assert b.verdict.state == "passed", str(b.verdict)
    inside = Polygon(corners).buffer(-0.299)
    free = box(5, 5, 15, 9).buffer(-0.001)
    for c in b.layout.copper:
        assert inside.covers(c.shape) and not free.intersects(c.shape), c.name


def test_a_rebuilt_ground_counts_as_joined_and_what_tracks_cut_off_is_joined_again(lib):
    d = start(lib)
    a, b = part(d, "A", at=(3, 3)), part(d, "B", at=(16, 7))
    d.net("GND", a[1], b[1])
    d.net("X", a[2], b[2])
    d.fill("GND", layers=("front",))
    res, layout, left = joined(d)
    assert not left and not [f for f in check.check(layout).findings]
    assert {t.net for t in res.tracks} == {"X"}                                   # the ground needed no track
    prob, _ = route.problem(pour.filled(design.assemble(d.model, d.footprints)), d.model)
    (p,), = (n["pours"] for n in prob["nets"] if n["name"] == "GND")
    assert (p["layer"], p["pieces"], p["clearance"]) == (0, [0, 1], 0.15)

    # a wall across the whole front: the pour is in two, so the ground has to go over the back
    d.keep_free([(9.5, 0), (10.5, 0), (10.5, 10), (9.5, 10)], layers=("front",), bans=("track", "via", "pour"))
    res, layout, left = joined(d)
    assert not left and not [f for f in check.check(layout).findings if f.kind != "loose"]
    assert "GND" in {t.net for t in res.tracks if t.layer == "B.Cu"}


def test_planes_are_reached_by_vias_and_stay_whole_where_that_is_enough(lib):
    d = start(lib, layers=4)
    a, b = part(d, "A", at=(3, 3)), part(d, "B", at=(16, 7))
    d.net("GND", a[1], b[1])
    d.net("V", a[2], b[2])
    d.fill("GND", layers=("In1.Cu",))
    d.fill("V", layers=("In2.Cu",))
    res, layout, left = joined(d)
    assert not left and not check.check(layout).findings
    assert len(res.vias) == 4 and {t.layer for t in res.tracks} <= {"F.Cu", "B.Cu"}
    assert long(res, "GND") < 3
    assert route.planes(layout) == {1, 2}
    d.fill("GND", layers=("In2.Cu",), rank=-1)
    pours = [Copper("pour", net, n, box(0, 0, 20, 10), "") for net, n in (("GND", 1), ("GND", 2), ("V", 2), ("GND", 3))]
    layout = dataclasses.replace(layout, layers=[""] * 6, copper=pours)
    assert route.planes(layout) == {1, 2, 3} and route.planes(layout, few=True) == {1, 2}


def test_tracks_run_through_an_inner_layer_only_where_the_faces_are_closed(lib):
    d = start(lib, layers=4)
    a, b = part(d, "A", at=(3, 3)), part(d, "B", at=(16, 7))
    d.net("GND", a[1], b[1])
    d.net("X", a[2], b[2])
    d.fill("GND", layers=("inner",))
    d.keep_free([(9.5, 0), (10.5, 0), (10.5, 10), (9.5, 10)], layers=("front", "back"), bans=("track", "via"))
    res, layout, left = joined(d)
    assert not left and not check.check(layout).findings
    assert {t.layer for t in res.tracks} & {"In1.Cu", "In2.Cu"}


def test_quiet_nets_keep_away_from_noisy_ones_and_so_do_pours(lib):
    d = start(lib)
    a, b, c, e = (part(d, r, at=at) for r, at in (("A", (3, 4)), ("B", (16, 4)), ("C", (3, 7)), ("E", (16, 7))))
    d.net("Q", a[1], b[1])
    d.net("N", c[1], e[1])
    d.open(a[2], b[2], c[2], e[2])
    d.fill("N", layers=("front",))
    d.require(gap("Q", "N", 1.2), why="isolation")
    assert d.model.rules().apart == {frozenset(("Q", "N")): 1.2}
    prob, _ = route.problem(pour.filled(design.assemble(d.model, d.footprints)), d.model)
    assert prob["apart"] == 1.2 and [n["role"] for n in prob["nets"] if n["name"] == "Q"] == ["quiet"]
    b = made(d)
    assert b.verdict.state == "passed", str(b.verdict)
    of = {n: [x.shape for x in b.layout.copper if x.net == n and x.layer == 0] for n in "QN"}
    assert min(q.distance(n) for q in of["Q"] for n in of["N"]) > 1.199
    # the checker says so by itself, from the rules
    x, y = b.result.tracks[[t.net for t in b.result.tracks].index("Q")].path[0]
    b.layout.track("N", 0, [(x, y - 1), (x, y - 0.9)], 0.2)
    assert {f.limit for f in check.check(b.layout).findings if f.kind == "clearance"} == {1.2}


def test_a_required_width_is_laid_and_a_required_length_goes_first(lib):
    d = start(lib)
    a, b = part(d, "A", at=(3, 3)), part(d, "B", at=(16, 7))
    d.net("P", a[1], b[1])
    d.net("X", a[2], b[2])
    d.require(width("P", 0.5), why="2 A")
    d.require(length("X", 16), why="fast")
    prob, _ = route.problem(pour.filled(design.assemble(d.model, d.footprints)), d.model, narrow=True)
    by = {n["name"]: n for n in prob["nets"]}
    assert (by["P"]["width"], by["P"]["narrow"]) == (0.5, 0.5)
    assert (by["X"]["width"], by["X"]["narrow"], by["X"]["weight"]) == (0.2, 0.1, 3.0)
    b = made(d)
    assert b.verdict.state == "passed", str(b.verdict)
    assert {t.width for t in b.result.tracks if t.net == "P"} == {0.5} and not b.notes
    d.pair("P", "X", 0.2)
    assert "pair" in made(d).notes[0]


def test_a_net_with_larger_vias_gets_them_and_a_narrowed_track_is_told(lib):
    d = start(lib)
    a, b = part(d, "A", at=(3, 5)), part(d, "B", at=(16, 5), side="back")
    d.net("P", a[1], b[1], via=(0.9, 0.5), track=0.6)
    d.open(a[2], b[2])
    res, layout, left = joined(d)
    assert not left and {(v.size, v.drill) for v in res.vias} == {(0.9, 0.5)}
    assert not check.check(layout).findings
    prob, _ = route.problem(design.assemble(d.model, d.footprints), d.model)
    assert (prob["via"]["d"], prob["via"]["hole"]) == (0.9, 0.5)
    d.keep_free([(9.5, 0), (10.5, 0), (10.5, 4.85), (9.5, 4.85)], bans=("track", "via"))
    d.keep_free([(9.5, 5.15), (10.5, 5.15), (10.5, 10), (9.5, 10)], bans=("track", "via"))
    b = made(d)
    assert b.verdict.state == "passed", str(b.verdict)
    assert min(t.width for t in b.result.tracks) < 0.3 and b.notes[0].startswith("P: ")
    # as narrow as the limit, and not a hair below it because of its fourth decimal
    d.model.limits.track = 0.19812
    d.keep_free([(9.5, 4.85), (10.5, 4.85), (10.5, 4.9005), (9.5, 4.9005)], bans=("track", "via"))
    d.keep_free([(9.5, 5.0995), (10.5, 5.0995), (10.5, 5.15), (9.5, 5.15)], bans=("track", "via"))
    b = made(d)
    assert b.verdict.state == "passed", str(b.verdict)
    assert min(t.width for t in b.result.tracks) == 0.19812


def test_no_via_in_a_pad_and_no_track_below_an_opening_in_the_mask(lib):
    d = start(lib)
    a, b = part(d, "A", "Round", at=(5, 5)), part(d, "B", "Round", at=(5, 5), side="back")
    d.net("X", a[1], b[1])
    d.open(a[2], b[2])
    res, layout, left = joined(d)
    assert not left and res.vias
    for v in res.vias:
        hole = Point(v.at).buffer(v.drill / 2 - 0.001)
        assert not any(c.kind == "pad" and c.shape.intersects(hole) for c in layout.copper)

    layout = design.assemble(d.model, d.footprints)
    layout.mask[0].append(box(8, 0, 9, 10))
    prob, _ = route.problem(layout, d.model)
    assert [k for k in prob["keepouts"] if k["layers"] == [0] and k["box"] == [8, 0, 9, 10]]
    assert not [k for k in prob["keepouts"] if k["layers"] == [1]]


def test_shapes_for_the_router_cover_the_copper():
    def covered(outline):
        if "seg" in outline:
            x0, y0, x1, y1 = outline["seg"]
            line = LineString([(x0, y0), (x1, y1)]) if (x0, y0) != (x1, y1) else Point(x0, y0)
            return line.buffer(outline["r"] + 0.002, 64)
        from shapely.affinity import rotate
        return rotate(box(*outline["box"]), -outline.get("angle", 0.0)).buffer(0.001)

    from shapely.affinity import rotate
    from shapely.ops import unary_union
    slot = LineString([(0, 0), (2, 0)]).buffer(0.5, 32)
    ell = Polygon([(0, 0), (3, 0), (3, 1), (1, 1), (1, 3), (0, 3)])
    for shape, kinds in ((Point(1, 2).buffer(0.7, 32), "seg"), (rotate(slot, 90), "seg"),
                         *((rotate(slot, a), "seg") for a in (30, 60, 120, 150)),
                         (box(0, 0, 2, 1), "box"), (rotate(box(0, 0, 2, 1), 25), "box"), (ell, "box")):
        out = route.outlines(shape)
        whole = unary_union([covered(o) for o in out])
        assert whole.buffer(1e-6).covers(shape) and whole.area < 1.1 * shape.area
        assert all(kinds in o for o in out)
    ring = box(0, 0, 10, 10).difference(box(2, 2, 8, 8))
    bands = unary_union([box(*b) for b in cover(ring)])
    assert bands.symmetric_difference(ring).area < 1e-6
    assert route.outlines(rotate(slot, 90))[0]["seg"][1::2] != route.outlines(slot)[0]["seg"][1::2]


def test_holes_without_copper_and_slots_are_in_the_way(lib):
    d = start(lib)
    a, b = part(d, "A", at=(3, 5)), part(d, "B", at=(16, 5))
    d.net("X", a[1], b[1])
    d.open(a[2], b[2])
    layout = design.assemble(d.model, d.footprints)
    from leiterbahn.layout import Hole
    slot = LineString([(10, 2), (10, 8)]).buffer(0.5)
    layout.holes.append(Hole("", slot, 1.0, False, "slot", "s", (0, 1), "", True))
    layout.keepouts += [Keepout("k", box(0, 9, 1, 10), (0,), frozenset({"pour"})),
                        Keepout("v", box(5, 9, 6, 10), (0, 1), frozenset({"via"}))]
    prob, routing = route.problem(layout, d.model)
    assert [(k["box"], k["layers"], k["tracks"], k["vias"]) for k in prob["keepouts"]] == [
        ([5, 9, 6, 10], [0, 1], False, True)]
    answer = solver.solve(prob, str(lib))
    tracks, vias = route.tracks(prob, answer, routing, layout.layers, d.model)
    assert not answer["nets"][0]["open"]
    for t in tracks:
        assert LineString(t.path).distance(slot) > 0.25 + 0.1 - 0.005


def test_the_command_writes_a_board_and_files_only_for_a_good_one(lib, capsys):
    (lib / "board.py").write_text('''
from leiterbahn.design import Design
d = Design("small", size=(20, 10), folder="parts", limits=%r, clearance=0.15, track=0.2, via=(0.6, 0.3))
a = d.part("A", "part", "Lib:Two", pins={1: "", 2: ""})
b = d.part("B", "part", "Lib:Two", pins={1: "", 2: ""})
d.net("X", a[1], b[2])
d.net("GND", a[2], b[1])
''' % LIMITS)
    path, out = str(lib / "board.py"), lib / "out"
    assert cli.main(["build", path, "--out", str(out), "--tries", "1"]) == 0
    files = sorted(p.name for p in (out / "fab").iterdir())
    assert "small-F_Cu.gbr" in files and "passed" in capsys.readouterr().out
    assert json.loads((out / "verdict.json").read_text())["state"] == "passed"
    assert cli.main(["check", path, "--out", str(out)]) == 0

    # the JSON it wrote says the same, once the footprints are beside it
    shutil.copytree(lib / "parts", out / "parts")
    before = (out / "layout.json").read_text()
    assert cli.main(["build", str(out / "design.json")]) == 0
    assert (out / "layout.json").read_text() == before

    # something no check can tell: not everything is known, and that is no pass
    text = (lib / "board.py").read_text()
    (lib / "board.py").write_text(text + 'from leiterbahn.verdict import other\nd.require(other("look"), why="x")\n')
    assert cli.main(["build", path, "--out", str(out)]) == 2

    # something wrong: the files of the good board go, and nothing else in their folder
    (out / "fab" / "mine.txt").write_text("")
    short = 'from leiterbahn.verdict import length\nd.require(length("X", 0.01), why="x")\n'
    (lib / "board.py").write_text(text + short)
    assert cli.main(["build", path, "--out", str(out), "--tries", "1"]) == 1
    assert [p.name for p in (out / "fab").iterdir()] == ["mine.txt"]
    assert cli.main(["check", path, "--out", str(out)]) == 1

    # a design that is not whole: said, and nothing is touched
    before = (out / "layout.json").read_text()
    (lib / "board.py").write_text(text.replace('d.net("GND", a[2], b[1])', ""))
    capsys.readouterr()
    assert cli.main(["build", path, "--out", str(out)]) == 3
    assert "A.2" in capsys.readouterr().err and (out / "layout.json").read_text() == before


def test_parts_of_one_footprint_do_not_share_the_identity_of_their_pads(lib):
    """A missing join between pads of the same number looked joined, and a short between them might have been missed."""
    file = lib / "parts" / "footprints" / "Lib" / "Two.json"
    f = fp.load(file)
    fp.save(dataclasses.replace(f, pads=[dataclasses.replace(p, id="id%d" % i) for i, p in enumerate(f.pads)]), file)
    d = start(lib)
    a, b = part(d, "A", at=(3, 3)), part(d, "B", at=(12, 3))
    d.net("X", a[1], b[1])
    d.net("Y", a[2], b[2])
    layout = design.assemble(d.model, d.footprints)
    assert len({c.id for c in layout.copper}) == len(layout.copper) == 4
    assert route.apart(layout) and made(d).verdict.state == "passed"
    layout = design.assemble(d.model, d.footprints, {})
    layout.track("Z", 0, ((3, 3), (12, 3)), 0.2, "t")
    assert sum(f.kind == "short" for f in check.check(layout).findings) >= 3


def test_a_way_that_has_to_be_short_is_laid_first_and_on_one_layer(lib):
    d = start(lib, size=(24, 14))
    u, a, b = part(d, "U", "Six", at=(9, 7)), part(d, "A", at=(9, 4.5)), part(d, "B", at=(11, 9.5))
    c = part(d, "C", "Six", at=(9, 2))
    d.net("N", u[2], a[2], c[3])
    d.net("M", u[3], b[1], c[2])
    d.net("K", u[1], c[1], a[1])
    d.open(u[4], u[5], u[6], c[4], c[5], c[6], b[2])
    d.require(path(a[2], u[2], 3), why="short")
    d.require(path(b[1], u[3], 3), why="short")
    built = made(d)
    assert built.verdict.state == "passed", str(built.verdict)


def test_an_area_kept_for_some_nets_has_no_other(lib):
    d = start(lib, size=(24, 14), layers=1)
    a, b = part(d, "A", at=(8, 7)), part(d, "B", at=(14, 7))
    c, e = part(d, "C", at=(11, 2)), part(d, "E", at=(11, 12))
    d.net("N", a[2], b[1])
    d.net("M", c[1], e[1])
    d.open(a[1], b[2], c[2], e[2])
    free = clear([*a[2], *b[1]], ["N"], margin=1)
    _, layout, left = joined(d)
    assert not left
    d.require(free, why="a loop")
    _, layout, left = joined(d)
    assert not left and design.judge(d.model, layout).answers[0].state == "met"


def test_vias_join_fills_and_are_set_anew_each_time(lib):
    d = start(lib, size=(24, 14))
    a, b = part(d, "A", at=(4, 4)), part(d, "B", at=(18, 10))
    d.net("GND", a[1], b[1])
    d.net("S", a[2], b[2])
    d.fill("GND", stitch=3)
    d.keep_free([(10, 0), (14, 0), (14, 14), (10, 14)], bans=["via"], name="no vias")
    built = made(d)
    assert built.verdict.state == "passed", str(built.verdict)
    sewn = [v for v in built.result.vias if v.stitch]
    assert 12 <= len(sewn) <= 40 and not any(9.7 < v.at[0] < 14.3 for v in sewn)
    pads = [c.shape for c in built.layout.copper if c.kind == "pad"]
    assert not any(Point(v.at).buffer(0.3).intersects(p) for v in sewn for p in pads)
    assert min(math.dist(v.at, w.at) for v in sewn for w in sewn if v is not w) > 1.4
    again = made(d, copy.deepcopy(built.result))
    assert result.dumps(again.result) == result.dumps(built.result)
    d.model.fills[0].stitch = None
    assert not any(v.stitch for v in made(d, copy.deepcopy(built.result)).result.vias)


def test_a_fixed_part_is_only_in_the_way_where_it_is(lib):
    """What stands on the front leaves its back free, unless it has holes."""
    d = start(lib, size=(9, 4))
    part(d, "U", "Six", at=(2, 2), turn=0)
    d.part("B", "Two", "Lib:Two", pins={1: "", 2: ""}, side="back")
    d.open(*("U.%d" % i for i in range(1, 7)), "B.1", "B.2")
    d.keep_free([(0, 0), (9, 0), (9, 1.2), (0, 1.2)], bans=["pad"])
    d.keep_free([(0, 2.8), (9, 2.8), (9, 4), (0, 4)], bans=["pad"])
    found = place.place(d.model, d.footprints, str(lib), seeds=[1])[0]
    assert not found.wrong and found.spots["B"].side == "back"


def test_files_for_fab_and_assembler_are_all_there_and_the_same_each_time(lib):
    d = start(lib)
    a, b = part(d, "A", at=(4, 4), LCSC="C1"), part(d, "B", at=(14, 4))
    d.net("X", a[1], b[1])
    d.net("Y", a[2], b[2])
    built = made(d)
    files = build.files(d.model, built)
    assert {"t-gerbers.zip", "t-bom.csv", "t-placement.csv", "t-assembly-front.svg", "t-F_Silkscreen.gbr"} <= set(files)
    assert files == build.files(d.model, made(d))
    assert files == build.files(d.model, made(d, copy.deepcopy(built.result)))
    assert any("LCSC: B" in n for n in built.notes)

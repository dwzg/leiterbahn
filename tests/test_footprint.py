"""Footprints: read from a library file, kept as JSON, placed, held against a datasheet. Needs no KiCad."""
import dataclasses

import pytest

pytest.importorskip("shapely")
from shapely.geometry import Point, box  # noqa: E402
from test_check import board  # noqa: E402

from leiterbahn.footprint import Drawing, Footprint, Pad, closed, dumps, fits, leads, loads, measure, outline, place  # noqa: E402
from leiterbahn.kicad.read import changed, footprint, take  # noqa: E402
from leiterbahn.layout import Layout  # noqa: E402

MOD = """(footprint "X" (version 20241229) (generator "pcbnew") (generator_version "9.0") (layer "F.Cu")
 (descr "a test") (attr smd) (solder_mask_margin 0.05) (net_tie_pad_groups "1, 2")
 (property "Reference" "REF**" (at 0 0 0) (layer "F.SilkS"))
 (fp_text user "hello" (at 1 2) (layer "F.Cu"))
 (fp_line (start -2 -2) (end 2 -2) (stroke (width 0.05) (type solid)) (layer "F.CrtYd"))
 (fp_line (start 2 -2) (end 2 1) (stroke (width 0.05) (type solid)) (layer "F.CrtYd"))
 (fp_line (start 2 1) (end -2 1) (stroke (width 0.05) (type solid)) (layer "F.CrtYd"))
 (fp_line (start -2 1) (end -2 -2) (stroke (width 0.05) (type solid)) (layer "F.CrtYd"))
 (fp_line (start -1 0) (end 1 0) (stroke (width 0.2) (type solid)) (layer "F.Cu"))
 (fp_circle (center -1.5 -1.5) (end -1.4 -1.5) (stroke (width 0) (type solid)) (fill yes) (layer "F.SilkS"))
 (pad "1" smd roundrect (at -1 0 90) (size 1 0.5) (layers "F.Cu" "F.Mask" "F.Paste") (roundrect_rratio 0.25)
  (chamfer_ratio 0.2) (chamfer top_left) (solder_paste_margin -0.05) (solder_paste_margin_ratio -0.00000001))
 (pad "2" thru_hole oval (at 1 0) (size 1.2 0.8) (drill oval 0.6 0.4 (offset 0.1 0)) (layers "*.Cu" "*.Mask")
  (zone_connect 2))
 (pad "" smd rect (at 0 -1) (size 0.4 0.2) (layers "F.Paste"))
 (pad "" np_thru_hole circle (at 0 0.6) (size 0.5 0.5) (drill 0.5) (layers "*.Cu" "*.Mask"))
 (zone (layers "In1.Cu") (name "quiet") (connect_pads (clearance 0)) (min_thickness 0.25)
  (keepout (tracks not_allowed) (vias not_allowed) (pads allowed) (copperpour not_allowed) (footprints allowed))
  (polygon (pts (xy -1 0.5) (xy 1 0.5) (xy 1 1) (xy -1 1)))))"""


@pytest.fixture
def library(tmp_path):
    folder = tmp_path / "libs" / "Lib.pretty"
    folder.mkdir(parents=True)
    (folder / "X.kicad_mod").write_text(MOD)
    return tmp_path / "libs"


def empty(layers=("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")):
    return Layout("b", list(layers))


def same(a, b):
    return a.hausdorff_distance(b) < 0.002


def test_a_library_file_is_read_and_says_what_is_missing(library):
    f = footprint(library / "Lib.pretty" / "X.kicad_mod", "Lib:X")
    one, two, paste, bare = f.pads
    assert (one.number, one.turn, one.copper, one.mask, one.paste) == ("1", 90, ("front",), ("front",), ("front",))
    assert (one.radius, one.cut, one.corners, one.mask_margin) == (0.125, 0.1, ("top_left",), 0.05)
    assert (two.copper, two.drill, two.offset, two.plated, two.join) == (
        ("front", "inner", "back"), (0.6, 0.4), (0.1, 0), True, "solid")
    assert paste.copper == () and paste.paste == ("front",) and bare.drill and not bare.plated
    assert f.ties == [["1", "2"]] and f.flags == ["smd"] and f.bans[0].layers == ("In1.Cu",)
    assert sorted(f.bans[0].bans) == ["pour", "track", "via"]
    assert f.unread == [("text or picture on copper", 1, 2)]
    assert {d.on for d in f.drawings} == {"copper front", "silk front"}
    assert f.source["from"] == "Lib:X" and len(f.source["sha256"]) == 64


def test_rings_that_should_go_are_reported(library):
    path = library / "Lib.pretty" / "X.kicad_mod"
    path.write_text(MOD.replace("(zone_connect 2)", "(remove_unused_layers yes) (keep_end_layers yes)"))
    f = footprint(path)
    assert len(f.unread) == 2 and "without rings" in f.unread[1][0]


def test_json_keeps_everything(library):
    f = footprint(library / "Lib.pretty" / "X.kicad_mod")
    g = loads(dumps(f))
    assert g.pads[2].copper == ()                              # not the usual ("front",)
    assert g.pads[0].paste_ratio == -1e-8                      # (as in KiCad's own libraries)
    assert g.pads == f.pads and g.bans == f.bans and g.unread == f.unread and g.courtyard == f.courtyard
    assert [same(a.shape(), b.shape()) for a, b in zip(f.drawings, g.drawings, strict=True)] == [True, True]
    assert dumps(g) == dumps(f)
    with pytest.raises(TypeError):                             # a limit it does not know must not be lost in silence
        loads(dumps(f).replace('"mask_margin"', '"mask_gap"'))
    with pytest.raises(ValueError):
        loads(dumps(f).replace('"format": 1', '"format": 2'))


def test_it_is_placed_where_a_board_file_has_it(tmp_path, library):
    # turned by 30 degrees, once from a board (the angles of its pads are whole there) and once from the library
    item = MOD.replace('"X"', '"Lib:X" (at 10 5 30)', 1).replace("(at -1 0 90)", "(at -1 0 120)").replace(
        "(at 1 0)", "(at 1 0 30)").replace("(at 0 -1)", "(at 0 -1 30)").replace("REF**", "U1")
    item = item[:item.index("\n (zone (")] + ")"
    theirs, ours = board(tmp_path, item), empty(("F.Cu", "B.Cu"))
    place(ours, footprint(library / "Lib.pretty" / "X.kicad_mod"), "U1", (10, 5), 30, nets={"1": "A", "2": "B"})
    assert len(ours.copper) == len(theirs.copper) == 4 and len(ours.holes) == len(theirs.holes) == 2
    for a, b in zip(ours.copper + ours.holes, theirs.copper + theirs.holes, strict=True):
        assert same(a.shape, b.shape) and a.name == b.name
    for a, b in zip(ours.mask[0] + ours.mask[1] + ours.paste[0], theirs.mask[0] + theirs.mask[1] + theirs.paste[0],
                    strict=True):
        assert same(a, b)
    assert same(ours.parts[0].front, theirs.parts[0].front) and ours.unread[0][0] == "text or picture on copper"
    assert [c.net for c in ours.copper] == ["A", "B", "B", ""]
    assert ours.copper[1].id in ours.copper[0].joined                                              # the net tie


def test_on_the_back_it_is_mirrored_with_its_layers(library):
    f, a = footprint(library / "Lib.pretty" / "X.kicad_mod"), empty()
    place(a, f, "U1", (0, 0), side="back")
    one = a.copper[0]
    assert one.layer == 3 and one.shape.centroid.x < 0 and not a.paste[0] and len(a.paste[1]) == 2
    front = empty()
    place(front, f, "U1", (0, 0))
    x, y = front.copper[0].shape.centroid.coords[0]
    assert one.shape.centroid.coords[0] == pytest.approx((x, -y), abs=1e-6)                        # the cut corner
    assert a.parts[0].front is None and a.parts[0].back.bounds == (-2, -1, 2, 2)
    assert front.keepouts[0].layers == (1,) and a.keepouts[0].layers == (2,)


def test_turning_is_anticlockwise_on_the_sheet():
    a = empty()
    place(a, Footprint("p", [Pad("1", (1, 0), (0.2, 0.2))]), "U1", (5, 5), 90)
    assert a.copper[0].shape.centroid.coords[0] == pytest.approx((5, 4))


def test_openings():
    a = empty()
    pads = [Pad("1", (0, 0), (1, 1)), Pad("2", (3, 0), (1, 1), mask_margin=0.2, paste_margin=-0.1),
            Pad("", (6, 0), (1, 1), copper=(), mask=(), paste=("front",))]
    place(a, Footprint("p", pads), "U1", mask_margin=0.1, paste_ratio=-0.1)
    assert [round(s.bounds[2] - s.bounds[0], 6) for s in a.mask[0]] == [1.2, 1.4]
    assert [round(s.bounds[2] - s.bounds[0], 6) for s in a.paste[0]] == [0.8, 0.6, 1.0]


def test_corners_of_an_opening():
    """The corner radius moves with an even margin; it is scaled where the margin differs between the two ways."""
    def opening(size, **kw):
        a = empty()
        place(a, Footprint("p", [Pad("1", (0, 0), size, **kw)]), "U1")
        return a.paste[0][0]

    def rounded(w, h, r):
        return box(r - w / 2, r - h / 2, w / 2 - r, h / 2 - r).buffer(r, 64)

    even = opening((0.7, 0.7), radius=0.175, paste_ratio=-0.15)
    assert even.hausdorff_distance(rounded(0.49, 0.49, 0.07)) < 0.002
    uneven = opening((2, 1), radius=0.25, paste_ratio=-0.1)
    assert uneven.hausdorff_distance(rounded(1.6, 0.8, 0.2)) < 0.002
    assert opening((2, 1), paste_ratio=0.1).hausdorff_distance(rounded(2.4, 1.2, 0.2)) < 0.002
    cut = opening((1, 1), cut=0.2, corners=("top_left",), paste_margin=-0.1)
    assert cut.area == pytest.approx(0.64 - 0.16 ** 2 / 2)


def test_the_project_keeps_its_copy(tmp_path, library):
    parts = tmp_path / "parts"
    f = take("Lib:X", parts, [tmp_path / "nowhere", library])
    assert (parts / "Lib" / "X.json").exists() and not changed(f, [library])
    file = library / "Lib.pretty" / "X.kicad_mod"
    file.write_text(MOD.replace("(size 1 0.5)", "(size 2 0.5)"))
    again = take("Lib:X", parts, [library])
    assert again.pads == f.pads and changed(again, [library])
    file.unlink()
    assert take("Lib:X", parts, []).pads == f.pads                                 # it needs the library no more
    with pytest.raises(FileNotFoundError):
        take("Lib:Y", parts, [library])


def test_files_of_kicad_5(tmp_path):
    path = tmp_path / "old.kicad_mod"
    path.write_text('(module old (layer F.Cu) (tedit 5A02) (fp_arc (start 0 0) (end 1 0) (angle 90) (layer F.SilkS)'
                    ' (width 0.1)) (pad 1 smd rect (at 0 0) (size 1 2) (layers F.Cu F.Mask)))')
    f = footprint(path)
    assert f.pads[0].size == (1, 2) and f.drawings[0].path[-1] == pytest.approx((0, 1), abs=1e-9)     # clockwise


def two_rows(pins=8, pitch=1.27, across=4.95, size=(1.95, 0.6)):
    row = pins // 2
    return Footprint("so", [Pad(str(n + 1), ((-1 if n < row else 1) * across / 2, (1 if n < row else -1) * (
        n % row - (row - 1) / 2) * pitch), size) for n in range(pins)])


SO8 = dict(pins=8, pitch=1.27, span=(5.8, 6.2), length=(0.4, 1.27), width=(0.31, 0.51))


def test_a_package_on_its_footprint():
    r = fits(two_rows(), leads(**SO8))
    assert r["findings"] == [] and r["turn"] == 0
    assert (r["toe"], r["heel"], r["side"]) == pytest.approx((0.45, 0.665, 0.095), abs=1e-3)
    turned = dataclasses.replace(two_rows(), pads=[dataclasses.replace(p, at=(p.at[1], -p.at[0]), turn=90)
                                                   for p in two_rows().pads])
    assert fits(turned, leads(**SO8))["turn"] == 90 and not fits(turned, leads(**SO8))["findings"]


@pytest.mark.parametrize("wrong", [
    two_rows(across=7.2, size=(1.6, 0.6)),                                                          # the wide one
    two_rows(pitch=1.0),
    two_rows(pins=6),
    dataclasses.replace(two_rows(), pads=[dataclasses.replace(p, at=(-p.at[0], p.at[1])) for p in two_rows().pads]),
    dataclasses.replace(two_rows(), pads=[dataclasses.replace(p, number={"3": "4", "4": "3"}.get(p.number, p.number))
                                          for p in two_rows().pads]),
], ids=["wide", "pitch", "pins", "mirrored", "swapped"])
def test_a_package_on_another_one(wrong):
    assert fits(wrong, leads(**SO8))["findings"]


def test_feet_by_hand_and_on_four_sides():
    sot = Footprint("sot", [Pad("1", (-0.94, -0.95), (1.5, 0.6)), Pad("2", (-0.94, 0.95), (1.5, 0.6)),
                            Pad("3", (0.94, 0), (1.5, 0.6))])
    r = fits(sot, {1: (-1, -0.95, 0.4, 0.42), 2: (-1, 0.95, 0.4, 0.42), 3: (1, 0, 0.4, 0.42)})
    assert r["findings"] == [] and r["side"] == pytest.approx(0.09)
    quad = leads(16, 0.5, 3, 0.4, 0.25, sides=4)
    mid = {n: foot.centroid.coords[0] for n, (foot, _) in quad.items()}
    assert mid["1"] == pytest.approx((-1.3, -0.75)) and mid["5"] == pytest.approx((-0.75, 1.3))
    assert mid["9"] == pytest.approx((1.3, 0.75)) and mid["13"] == pytest.approx((0.75, -1.3))


def test_measure():
    f = two_rows()
    f.pads.append(Pad("9", (0, 0), (2.3, 3.0)))
    f.pads.append(Pad("", (0, 5), (1, 1), copper=(), drill=(1.0, 1.0)))
    f.courtyard = {"front": [((-4, -3), (4, -3), (4, 3), (-4, 3), (-4, -3))]}
    m = measure(f)
    assert (m["numbers"], m["pitch"], m["span"], m["pad"]) == (9, 1.27, (6.9, 4.41), (0.6, 1.95))
    assert m["largest"] == ("9", 2.3, 3.0) and m["inside x"] == 3.0 and m["drills"] == [(1.0, 1.0)]
    assert m["courtyard front"] == (8, 6)


def test_an_open_line_of_the_boards_edge_is_reported(tmp_path):
    line = '(gr_line (start %s) (end %s) (layer "Edge.Cuts") (uuid "e"))'
    b = board(tmp_path, line % ("5 5", "8 5"), line % ("8 5", "8 7"), line % ("12 5", "13 5"))
    assert b.outline.bounds == (0, 0, 20, 10)
    assert [w for w, *_ in b.unread] == ["a line of the board's edge that closes nothing"] * 2
    assert not board(tmp_path).unread


def test_closing_lines():
    """A gap of 0.02 mm is joined, but a step of that size is not a gap."""
    def sides(*points):
        return list(zip(points, points[1:] + points[:1], strict=True))

    step = ((0, 0), (2, 0), (2, 0.02), (4, 0.02), (4, 3), (0, 3))
    assert closed(sides(*step)).area == pytest.approx(12 - 0.04)
    gap = [((0, 0), (4, 0)), ((4.01, 0.01), (4, 3)), ((4, 3), (0, 3)), ((0, 3), (0, 0))]
    assert closed(gap).area == pytest.approx(12, abs=0.05)
    assert closed([((0, 0), (4, 0)), ((4.05, 0), (4, 3)), ((4, 3), (0, 3)), ((0, 3), (0, 0))]) is None
    ring = closed(sides((0, 0), (4, 0), (4, 4), (0, 4)) + sides((1, 1), (2, 1), (2, 2), (1, 2)))
    assert ring.area == 15


def test_shapes():
    assert outline(Pad("1", (2, 3), (1, 1), radius=0.5)).symmetric_difference(Point(2, 3).buffer(0.5, 64)).area < 1e-3
    ring = Pad("1", (0, 0), (1, 1), shape=((((-1, -1), (1, -1), (1, 1), (-1, 1)), ((0, 0), (0.5, 0), (0.5, 0.5))),))
    assert outline(ring).area == pytest.approx(4 - 0.125)
    assert Drawing("silk front", ((0, 0), (1, 0), (1, 1), (0, 0)), fill=True).shape().area == pytest.approx(0.5)
    assert outline(Pad("1", (0, 0), (2, 1), turn=90)).equals(box(-0.5, -1, 0.5, 1)) or outline(
        Pad("1", (0, 0), (2, 1), turn=90)).bounds == pytest.approx((-0.5, -1, 0.5, 1))


def test_which_of_two_loose_ends_gives_way_does_not_depend_on_the_order():
    lines = [[(0, 0), (10, 0)], [(10.01, 0), (10, 5)], [(10, 5), (0, 5)], [(0, 5), (0, 0)]]
    assert closed(lines).equals(closed(lines[::-1])) and closed(lines).equals(closed(lines[1:] + lines[:1]))

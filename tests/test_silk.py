"""Print, parts list, placement file and assembly drawing. No KiCad, no router."""
import csv
import io

import pytest

pytest.importorskip("shapely")
from shapely.geometry import box  # noqa: E402

from leiterbahn import assembly, check, design, gerber, result, silk  # noqa: E402
from leiterbahn import footprint as fp  # noqa: E402


@pytest.fixture
def lib(tmp_path):
    folder = tmp_path / "parts" / "footprints" / "Lib"
    folder.mkdir(parents=True)
    pads = [fp.Pad(n, (x, 0.0), (1.0, 1.0), copper=("front",), mask=("front",), paste=("front",))
            for n, x in (("1", -1.0), ("2", 1.0))]
    frame = fp.Drawing("silk front", ((-2.0, 0.0), (2.0, 0.0)), 0.12)                    # right across both pads
    yard = {"front": [((-1.8, -0.8), (1.8, -0.8), (1.8, 0.8), (-1.8, 0.8), (-1.8, -0.8))]}
    fp.save(fp.Footprint("Lib:Two", pads, drawings=[frame], courtyard=yard), folder / "Two.json")
    return tmp_path


def start(lib, **parts):
    d = design.Design("t", size=(20, 10), folder=str(lib / "parts"))
    for ref, (at, more) in parts.items():
        d.part(ref, "Two", "Lib:Two", pins={1: "", 2: ""}, at=at, **more)
    return d


def printed(d):
    return result.finish(d.model, d.footprints, result.Result("t", {r: p.fixed for r, p in d.model.parts.items()}))


def test_every_letter_is_as_high_as_said_and_unknown_ones_are_refused():
    for c in silk._LETTERS:
        x0, y0, x1, y1 = silk.ink(silk.lines(c, 1.2), 0.15).bounds
        assert x1 - x0 <= 0.95 and y1 - y0 <= 1.2 * 8 / 6 + 0.16, c
    for c in "ABCXYZ0189":
        _, y0, _, y1 = silk.ink(silk.lines(c, 1.2), 0.15).bounds
        assert y1 - y0 == pytest.approx(1.35, abs=0.01), c
    assert silk.unknown("Größe 漢") == ["ß", "ö", "漢"]
    with pytest.raises(ValueError, match="漢"):
        silk.lines("漢", 1)


def test_what_a_footprint_prints_is_cut_at_the_openings(lib):
    d = start(lib, A=((10, 5), {}))
    layout, unnamed = printed(d)
    assert unnamed == [] and not [f for f in check.check(layout).findings if f.kind == "silkscreen"]
    assert "silkscreen" not in check.check(layout).unchecked
    line = [s for s in layout.silk[0] if s.intersects(box(9.4, 4.9, 10.6, 5.1))]
    assert line and all(s.distance(m) >= d.model.silk.gap - 0.001 for s in line for m in layout.mask[0])


def test_texts_stand_where_asked_beside_what_is_named_or_are_missed_aloud(lib):
    d = start(lib, A=((10, 5), {}))
    d.text("IN", by=d.model and "A.1")
    d.text("BACK", at=(10, 5), side="back")
    layout, unnamed = printed(d)
    assert unnamed == [] and not layout.unprinted
    near = min(layout.silk[0], key=lambda s: s.distance(box(8.5, 4.5, 9.5, 5.5)) + (s.area < 0.3))
    assert near.distance(box(8.5, 4.5, 9.5, 5.5)) < 0.5
    assert layout.silk[1][0].envelope.centroid.distance(box(9.9, 4.9, 10.1, 5.1)) < 0.3

    d.text("much too long for a board of 20 mm", at=(10, 8))
    layout, _ = printed(d)
    found = [f.text for f in check.check(layout).findings if f.kind == "silkscreen"]
    assert len(found) == 1 and "much too long" in found[0]


def test_print_on_the_back_reads_from_the_back():
    front, back = silk.lines("L", 1), silk.lines("L", 1, mirror=True)
    assert [[(-x, y) for x, y in line] for line in back] == front


def test_a_name_that_could_be_that_of_another_part_is_not_printed(lib):
    a = start(lib, A1=((4, 5), {}), B1=((14, 5), {}))
    assert printed(a)[1] == []
    tight = {"P%d%d" % (i, j): ((2.1 + 3.7 * i, 1.7 + 1.7 * j), {}) for i in range(5) for j in range(5)}
    layout, unnamed = printed(start(lib, **tight))
    assert "P22" in unnamed                                                          # no free place that is its own


def test_the_checker_finds_print_on_a_pad_and_beyond_the_edge(lib):
    layout, _ = printed(start(lib, A=((10, 5), {})))
    layout.silk[0] += [box(8.8, 4.8, 9.2, 5.2), box(19.5, 1, 20.5, 2)]
    assert sorted(f.text for f in check.check(layout).findings if f.kind == "silkscreen") == [
        "print beyond the board's edge", "print on an opening of the solder mask"]
    layout.silk = None
    assert "silkscreen" in check.check(layout).unchecked


def test_print_goes_into_files_of_its_own(lib):
    d = start(lib, A=((10, 5), {}))
    files = gerber.files(printed(d)[0])
    assert "Legend,Top" in files["t-F_Silkscreen.gbr"] and "t-B_Silkscreen.gbr" not in files


def test_problems_with_texts_are_said_before_anything_is_built(lib):
    d = start(lib, A=((10, 5), {}))
    d.open("A.1", "A.2")
    d.model.limits = design.Limits(*[0.1] * 8)
    assert not d.problems()
    for how in ({}, {"by": "A", "at": (1, 1)}, {"by": "A.7"}, {"by": "Z"}):
        d.model.texts = [design.Text("x", **how)]
        assert len(d.problems()) == 1, how
    d.model.texts = [design.Text("漢", by="A")]
    assert "漢" in d.problems()[0]
    d.model.texts, d.model.assembly.turns = [], {"Lib:Tow": 90}
    assert "Lib:Tow" in d.problems()[0]


def test_parts_list_and_placement_hold_what_a_machine_places(lib):
    d = start(lib, R10=((3, 2), dict(LCSC="C1", value="1k")), R2=((9, 2), dict(LCSC="C1", value="1k", turn=90)),
              C1=((15, 5), dict(LCSC="C2", value="1u", turn=270, side="back")), J1=((3, 7), dict(by_hand=True)),
              X1=((9, 7), dict(fitted=False, LCSC="C3")), Q1=((15, 8.5), {}))
    d.model.assembly.turns = {"Lib:Two": 180}
    read = lambda text: list(csv.DictReader(io.StringIO(text)))                               # noqa: E731
    assert [tuple(r.values()) for r in read(assembly.bom(d.model))] == [
        ("1u", "C1", "Two", "C2"), ("1k", "R2,R10", "Two", "C1")]
    spots = {r: p.fixed for r, p in d.model.parts.items()}
    assert [tuple(r.values()) for r in read(assembly.placement(d.model, spots))] == [
        ("C1", "15.0000mm", "-5.0000mm", "Bottom", "90"), ("R2", "9.0000mm", "-2.0000mm", "Top", "270"),
        ("R10", "3.0000mm", "-2.0000mm", "Top", "180")]
    assert assembly.numberless(d.model) == ["Q1"]                                     # and not J1, which is by hand
    d.model.parts = {"Q1": d.model.parts["Q1"]}
    assert assembly.numberless(d.model) == []                                         # nobody asked for a parts list


def test_the_drawing_has_every_part_on_its_side(lib):
    d = start(lib, A=((5, 5), {}), B=((15, 5), dict(side="back", fitted=False)))
    layout, _ = printed(d)
    spots = {r: p.fixed for r, p in d.model.parts.items()}
    front, back = (assembly.drawing(d.model, spots, layout, s) for s in ("front", "back"))
    assert front.count('class="part"') == 1 and front.count('class="pad one"') == 1 and "part out" not in front
    assert back.count('class="part out"') == 1 and 'class="part"' not in back
    x = float(back.split('class="part out" d="M')[1].split(" ")[0])
    assert 2 < x < 8                                                    # at x = 15 of 20, seen from behind: at 5

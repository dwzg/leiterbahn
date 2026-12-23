"""The design: written from Python or as JSON, judged by itself, put together, and held against a board. No KiCad."""
import copy
import json
import os

import pytest

pytest.importorskip("shapely")
from test_check import PROJECT, board  # noqa: E402

from leiterbahn import design as D  # noqa: E402
from leiterbahn import footprint as fp  # noqa: E402
from leiterbahn.kicad.read import adopt, symbol  # noqa: E402
from leiterbahn.verdict import gap, length, near, side  # noqa: E402

LIMITS = dict(clearance=0.1, track=0.1, via=0.45, ring=0.1, drill=0.2, edge=0.3, hole=0.25, hole_to_hole=0.25)
PIN = '(pin %s line (at 0 0 0) (length 1) (name "%s") (number "%s"))'
SYMBOLS = """(kicad_symbol_lib (version 20241209) (generator "x")
 (symbol "Base" (property "Reference" "U") (property "Footprint" "Lib:Four") (property "Description" "a base")
  (symbol "Base_1_1" %s %s) (symbol "Base_2_1" %s) (symbol "Base_1_2" %s) (symbol "Base_0_1" %s))
 (symbol "Child" (extends "Base") (property "Footprint" "Lib:Four") (property "Description" "a child"))
 (symbol "Twice" (symbol "Twice_1_1" %s %s))
 (symbol "Many" (symbol "Many_1_1" %s %s)))""" % (
    PIN % ("power_in", "VDD", "1"), PIN % ("input", "~{RST}", "2"), PIN % ("output", "OUT", "3"),
    PIN % ("input", "OTHER STYLE", "1"), PIN % ("power_in", "GND", "4"),
    PIN % ("input", "A", "1"), PIN % ("input", "B", "1"),
    PIN % ("power_in", "GND", "[1-3,7]"), PIN % ("passive", "~", "A4"))


def pads(names, step=1.0):
    return [fp.Pad(n, (i * step, 0.0), (0.6, 0.6), copper=("front",), mask=("front",), paste=("front",))
            for i, n in enumerate(names)]


@pytest.fixture
def lib(tmp_path):
    (tmp_path / "libs").mkdir()
    (tmp_path / "libs" / "Lib.kicad_sym").write_text(SYMBOLS)
    folder = tmp_path / "parts" / "footprints" / "Lib"
    folder.mkdir(parents=True)
    for name, numbers in (("Two", "12"), ("Four", "1234"), ("Ball", ["A1", "A2"]), ("Pad5", "12345")):
        fp.save(fp.Footprint("Lib:" + name, pads(list(numbers))), folder / (name + ".json"))
    return tmp_path


def start(lib, **more):
    return D.Design("t", size=(20, 10), folder=str(lib / "parts"), libraries=[lib / "libs"],
                    **{"limits": LIMITS, "clearance": 0.15, "track": 0.2, "via": (0.6, 0.3), **more})


def small(lib):
    d = start(lib)
    u, c = d.part("U1", "Lib:Child"), d.part("C1", "C", "Lib:Two", "100n", pins={1: "", 2: ""}, mpn="X")
    d.net("3V3", u["VDD"], c[1])
    d.net("GND", c[2], u["GND"])
    d.open(u["RST"], u["OUT"])
    d.fill("GND")
    d.require(near(c[1], u["VDD"], 3), why="datasheet, page 7")
    return d, u, c


SPOTS = {"U1": D.Spot((5, 5)), "C1": D.Spot((5, 7))}


def test_a_symbol_gives_the_pins_of_all_units_and_of_the_one_it_is_made_after(lib):
    k = symbol("Lib:Child", [lib / "libs"])
    assert k.pins == {"1": ("VDD", "power_in"), "2": ("~{RST}", "input"), "3": ("OUT", "output"),
                      "4": ("GND", "power_in")}
    assert (k.text, k.footprint) == ("a child", "Lib:Four")
    many = symbol("Lib:Many", [lib / "libs"]).pins
    assert list(many) == ["1", "2", "3", "7", "A4"] and many["7"] == ("GND", "power_in") and many["A4"][0] == ""


def test_a_symbol_that_contradicts_itself_or_is_not_there_is_refused(lib):
    with pytest.raises(ValueError, match="pin 1 twice, as A .* and as B"):
        symbol("Lib:Twice", [lib / "libs"])
    with pytest.raises(LookupError, match="did you mean Child"):
        symbol("Lib:Chld", [lib / "libs"])


def test_the_pins_are_copied_once_and_the_library_is_not_needed_again(lib):
    small(lib)
    os.remove(lib / "libs" / "Lib.kicad_sym")
    assert small(lib)[0].problems() == []


def test_pads_are_found_by_number_and_by_name(lib):
    d = start(lib)
    u = d.part("U1", "Lib:Base")
    assert u[1] == u["VDD"] == u["1"] == ("U1.1",) and u["RST"] == u["~{RST}"] == ("U1.2",)
    with pytest.raises(LookupError, match="U1 has no pin VDDD, did you mean VDD"):
        u["VDDD"]
    with pytest.raises(LookupError, match="U1 has no pad 9; it has 1, 2, 3, 4"):
        u[9]
    b = d.part("U2", "ball", "Lib:Ball", pins={"A1": "A2", "A2": "DATA"})
    with pytest.raises(LookupError, match="A2 is the number of one pad and the name of pin A1"):
        b["A2"]
    assert b.pin("A2") == ("U2.A1",) and b.pad("A2") == ("U2.A2",)


def test_a_whole_design_has_no_problems_and_survives_its_file(lib):
    d, *_ = small(lib)
    assert d.problems() == []
    d.save(lib / "design.json")
    again = D.load(lib / "design.json")
    assert again == d.model and D.dumps(again) == D.dumps(d.model) and '"size": [20.0, 10.0]' in D.dumps(d.model)
    assert json.loads(D.dumps(d.model))["parts"]["C1"] == {
        "footprint": "Lib:Two", "kind": "C", "value": "100n", "fields": {"mpn": "X"}}


def test_all_problems_are_named_at_once(lib):
    d, u, c = small(lib)
    m = d.model
    d.part("J1", "conn", "Lib:Two", pins={1: "A", 2: "B", 3: "C"})
    d.part("U9", "Lib:Child", "Lib:Pad5")
    m.parts["R1"] = D.Component("Lib:None", "nothing")
    m.nets["GND"].pads += ["C1.1", "U1.GND", "X1.1"]
    d.net("LONE", "J1.1", track=0.05)
    m.limits.edge = 0
    m.usual.via = (0.4, 0.3)
    d.fill("GDN", layers=["top"])
    d.keep_free([(0, 0), (1, 1)])
    d.pair("3V3", "3V4", 0.1)
    d.require(near(c[1], u[1], 3), why=" ")
    d.require(near(["C1.1", "C1.2"], u[1], 3), why="x")
    d.require(length("NRST", 15), why="x")
    d.require(gap("GND", ["GND", "3V3"], 0), why="x")
    d.require(side("U1", "top"), why="x")
    m.edge.size = None
    text = "\n".join(d.problems())
    for part in ("there is no", "footprint Lib:None", "no kind nothing", "J1: its pin 3 (C) has no pad in Lib:Two",
                 "C1.1 is on 3V3 too", "GND is the name of U1.4", "there is no part X1", "LONE joins nothing",
                 "track of 0.05 is below the limit of 0.1", "limits.edge is 0: nothing would be checked",
                 "via of 0.4 is below", "via's ring", "no net GDN, did you mean GND", "no layer top",
                 "do not make an area", "no net 3V4, did you mean 3V3", "says no why", "between one pad and one other",
                 "no net NRST", "needs a limit above 0", "GND on both sides", "needs front or back", "edge: a size",
                 "J1.2 (B) is in no net", "U9.5 is in no net", "U9.1 (VDD) is in no net"):
        assert part in text, part
    with pytest.raises(ValueError, match="problems:"):
        d.save(lib / "design.json")
    assert not (lib / "design.json").exists()


def test_said_twice_and_differently_is_refused(lib):
    d, u, _ = small(lib)
    with pytest.raises(ValueError, match="there is a U1 already"):
        d.part("U1", "Lib:Child")
    d.net("3V3", u[1], track=0.3)
    assert d.model.nets["3V3"].pads == ["U1.1", "C1.1"] and d.model.nets["3V3"].track == 0.3
    with pytest.raises(ValueError, match="its track is 0.3 already"):
        d.net("3V3", track=0.4)
    with pytest.raises(ValueError, match="other pins"):
        d.part("C2", "C", "Lib:Two", pins={1: "A", 2: "K"})


def test_a_file_with_mistakes_names_each_with_its_place(lib):
    data = json.loads(D.dumps(small(lib)[0].model))
    data["parts"]["U1"]["footprnt"] = 1
    data["limits"]["track"] = "thin"
    data["requirements"][0]["kind"] = "neer"
    del data["requirements"][0]["why"]
    with pytest.raises(ValueError) as e:
        D.loads(json.dumps(data))
    for part in ("parts.U1.footprnt: there is no such key, did you mean footprint",
                 "limits.track: a number is expected", "requirements[0].kind", "requirements[0].why is missing"):
        assert part in str(e.value), part
    with pytest.raises(ValueError, match="format"):
        D.loads("{}")
    with pytest.raises(ValueError, match="R1 is there twice"):
        D.loads('{"format": 1, "name": "x", "parts": {"R1": {"footprint": "a:b"}, "R1": {"footprint": "a:c"}}}')


def test_the_published_schema_is_the_one_of_the_code():
    path = os.path.join(os.path.dirname(__file__), "..", "docs", "design.schema.json")
    with open(path, encoding="utf-8") as f:
        assert json.load(f) == json.loads(json.dumps(D.schema())), "run scripts/gen_api.py"


def test_the_parts_come_together_on_their_nets(lib):
    d, *_ = small(lib)
    d.model.areas.append(D.Area([(0, 0), (2, 0), (2, 2)], ["front"]))
    layout = D.assemble(d.model, d.footprints, SPOTS)
    assert {c.name: c.net for c in layout.copper} == {
        "U1.1": "3V3", "U1.2": "", "U1.3": "", "U1.4": "GND", "C1.1": "3V3", "C1.2": "GND"}
    assert layout.outline.bounds == (0, 0, 20, 10) and layout.rules.of("GND") == 0.15 and layout.rules.edge == 0.3
    assert layout.pours[0].layers == (0, 1) and layout.keepouts[0].layers == (0,)
    with pytest.raises(ValueError, match="C1 has no place"):
        D.assemble(d.model, d.footprints, {"U1": D.Spot((5, 5))})
    d.model.parts["U1"].fixed = D.Spot((6, 5))
    with pytest.raises(ValueError, match="U1 is fixed at"):
        D.assemble(d.model, d.footprints, SPOTS)


def test_a_value_of_the_wrong_type_is_named_from_python_too(lib):
    d, *_ = small(lib)
    d.fill("GND", layers="front")
    assert d.problems() == ["fills[1].layers: a list is expected, not 'front'"]


def test_layers_by_their_number(lib):
    for n, names in ((1, ["F.Cu"]), (2, ["F.Cu", "B.Cu"]), (4, ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"])):
        assert start(lib, layers=n).model.layers == names


def test_a_board_that_is_not_the_design_is_found(lib):
    d, *_ = small(lib)
    layout = D.assemble(d.model, d.footprints, SPOTS)
    assert D.judge(d.model, layout).nets == []

    def after(change):
        m = copy.deepcopy(d.model)
        change(m)
        return " / ".join(f.text for f in D.judge(m, layout).nets)

    def swap(m):
        m.nets["3V3"].pads[1], m.nets["GND"].pads[0] = "C1.2", "C1.1"

    assert "C1.1 is on 3V3, the design has it on GND" in after(swap)
    assert "C1 is on the board but not in the design" in after(lambda m: m.parts.pop("C1"))
    assert "the board has no C2" in after(lambda m: m.parts.update(C2=m.parts["C1"]))
    assert "U1.2 is on no net, the design has it on 3V3" in after(lambda m: m.nets["3V3"].pads.append("U1.2"))
    assert "the rule track is 0.1 on the board, the design asks for 0.2" in after(
        lambda m: setattr(m.limits, "track", 0.2))
    layout.rules.pairs[frozenset(("3V3", "GND"))] = 0.05
    assert "gap of the pair 3V3 and GND is 0.05 on the board, the design asks for 0.15" in after(lambda m: None)


def test_a_finished_board_becomes_a_design_and_the_same_board_again(tmp_path):
    def part(ref, at, side, one, two, value="100n"):
        return """(footprint "Lib:Two" (layer "%s.Cu") (uuid "%s%s") (at %s) (property "Reference" "%s" (at 0 0 0))
          (property "Value" "%s" (at 0 0 0))
          (pad "1" smd rect (at -1 %s %s) (size 1 0.5) (layers "%s.Cu" "%s.Mask") (net "%s") (pinfunction "K")
           (pintype "passive"))
          (pad "2" smd rect (at 1 0 %s) (size 1 0.5) (layers "%s.Cu" "%s.Mask") (net "%s")))""" % (
            side, ref, at, at, ref, value, -0.2 if side == "B" else 0.2, at.split()[2], side, side, one,
            at.split()[2], side, side, two)                       # (KiCad mirrors what is on the back)

    theirs = board(tmp_path, part("C1", "5 5 90", "F", "A", "GND"), part("C2", "12 5 30", "B", "A", "GND"),
                   part("C2", "16 5 0", "F", "A", "unconnected-(C2-Pad2)"),
                   '(zone (net "GND") (layers "F.Cu" "B.Cu") (uuid "z") (connect_pads (clearance 0.2)) '
                   '(min_thickness 0.25) (fill yes (thermal_gap 0.3) (thermal_bridge_width 0.4)) '
                   '(polygon (pts (xy 1 1) (xy 19 1) (xy 19 9) (xy 1 9))))')
    model, spots, left = adopt(str(tmp_path / "b.kicad_pcb"), str(tmp_path / "parts"))
    assert left == ["the part 'C2' is called C2~2"] and PROJECT
    assert {n: v.pads for n, v in model.nets.items()} == {"A": ["C1.1", "C2.1", "C2~2.1"], "GND": ["C1.2", "C2.2"]}
    assert model.open == ["C2~2.2"] and spots["C2"] == D.Spot((12, 5), 30, "back")
    assert {p.footprint for p in model.parts.values()} == {"Lib:Two"}                 # the same, however it is turned
    ours = D.assemble(D.loads(D.dumps(model)), str(tmp_path / "parts"), spots)
    assert len(ours.copper) == len(theirs.copper) == 6
    for a, b in zip(ours.copper, theirs.copper, strict=True):
        assert (a.layer, a.name.replace("~2", "")) == (b.layer, b.name) and a.shape.hausdorff_distance(b.shape) < 1e-6
    assert ours.outline.equals(theirs.outline) and ours.rules.of("A") == theirs.rules.of("A")
    assert (ours.pours[0].least, ours.pours[0].gap, ours.pours[0].spoke) == (0.25, 0.3, 0.4)

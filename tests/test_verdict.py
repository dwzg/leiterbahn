"""Requirements against geometry: each kind met, failed and not checked. Needs no KiCad."""
import json

import pytest

pytest.importorskip("shapely")
from shapely.geometry import Point, box  # noqa: E402

from leiterbahn import verdict as V  # noqa: E402
from leiterbahn.layout import Copper, Hole, Layout, Part, stroke  # noqa: E402


def pad(name, x, y, net, layer=0, id=""):
    return Copper("pad", net, layer, box(x - .3, y - .3, x + .3, y + .3), name, id or name, name.split(".")[0])


def track(net, *path, width=0.2, layer=0, id=""):
    return Copper("track", net, layer, stroke(path, width), "a track", id, width=width, path=path)


@pytest.fixture
def b():
    cu = [pad("U1.1", 2, 2, "A"), pad("U1.2", 4, 2, "B"), pad("C1.1", 2, 5, "A"), pad("J1.1", 18, 8, "B", 1),
          track("A", (2, 2), (2, 4), id="t1"), track("A", (2, 4), (2, 5), width=0.15, id="t2")]
    parts = [Part("U1", box(1, 1, 5, 3)), Part("C1", box(1, 4, 3, 6)), Part("J1", None, box(17, 7, 19.5, 9))]
    return Layout("b", ["F.Cu", "B.Cu"], box(0, 0, 20, 10), cu, parts=parts)


CASES = [
    (V.near("U1.1", "C1.1", 3), "met", 3.0), (V.near("U1.1", "C1.1", 2.9), "failed", 3.0),
    (V.near("U1.1", "C9.1", 3), "not checked", None),
    (V.length("A", 3), "met", 3.0), (V.length("A", 2.9), "failed", 3.0), (V.length("B", 9), "not checked", None),
    (V.width("A", 0.15), "met", 0.15), (V.width("A", 0.2), "failed", 0.15), (V.width("B", 0.2), "not checked", None),
    (V.gap("A", "B", 1.4), "met", 1.4), (V.gap("A", "B", 1.5), "failed", 1.4),
    (V.gap("A", "X", 1), "not checked", None),
    (V.side("J1", "back"), "met", None), (V.side(["J1", "U1"], "back"), "failed", None),
    (V.side("X1", "back"), "not checked", None),
    (V.edge("J1", 0.5), "met", 0.5), (V.edge(["J1", "U1"], 0.9), "failed", 1.0), (V.edge("X1", 1), "not checked", None),
    (V.other("the antenna is outside the housing"), "not checked", None),
]


CASES += [
    (V.path("U1.1", "C1.1", 3), "met", 3.0), (V.path("U1.1", "C1.1", 2.9), "failed", 3.0),
    (V.path("U1.2", "J1.1", 99), "failed", None), (V.path("U1.1", "C9.1", 3), "not checked", None),
    (V.clear(["U1.1", "C1.1"], ["A"]), "met", None), (V.clear(["U1.1", "U1.2"], ["A"]), "met", None),
    (V.clear("U1.1", ["B"]), "failed", None), (V.clear(["X1.1"], ["A"]), "not checked", None),
]


@pytest.mark.parametrize("r, state, value", CASES, ids=[str(c[0]) for c in CASES])
def test_each_kind(b, r, state, value):
    a, = V.answer(b, [r])
    assert a.state == state, a
    assert a.value == (None if value is None else pytest.approx(value, abs=0.001))
    assert state == "met" or a.text


def test_a_net_that_a_pour_joins_has_no_length(b):
    b.copper.append(Copper("pour", "A", 0, box(6, 6, 8, 8), "a pour"))
    a, = V.answer(b, [V.length("A", 99)])
    assert a.state == "not checked" and "pour" in a.text


def test_a_gap_is_measured_to_the_walls_of_holes_too():
    # the ring is on the front only, the hole goes through; on the back the other net runs close by
    shape = Point(5, 5).buffer(0.5)
    b = Layout("b", ["F.Cu", "B.Cu"], box(0, 0, 10, 10), [
        Copper("pad", "HV", 0, shape, "J1.1", "p", "J1"), track("LV", (0, 6), (10, 6), layer=1)],
        [Hole("HV", Point(5, 5).buffer(0.4), 0.8, True, "J1.1", "p", (0, 1))])
    a, = V.answer(b, [V.gap("HV", "LV", 1)])
    assert a.state == "failed" and a.value == pytest.approx(0.5, abs=0.01)


def test_nets_on_no_common_layer_have_a_gap_that_no_number_says(b):
    b.copper = [track("A", (1, 1), (5, 1)), track("B", (1, 1), (5, 1), layer=1)]
    a, = V.answer(b, [V.gap("A", "B", 1)])
    assert a.state == "met" and a.value is None and "no layer in common" in a.text


def test_what_was_not_checked_never_passes(b):
    b.copper = [c for c in b.copper if c.net == "A"]
    good = V.near("U1.1", "C1.1", 3)
    assert V.judge(b, [good]).state == "passed", V.judge(b, [good])
    assert V.judge(b, [good, V.other("look at it")]).state == "open"
    assert V.judge(b, [V.near("U1.1", "C1.1", 1), V.other("look at it")]).state == "failed"
    b.unread.append(("text on copper", 1, 1))
    assert V.judge(b, [good]).state == "open"


def test_the_verdict_says_the_reason_and_is_json(b):
    r = V.near("U1.1", "C1.1", 1)
    r.why = "datasheet, page 7"
    v = V.judge(b, [r], {"A": ["U1.1", "C1.1"], "B": ["U1.2", "J1.1"]}, ["U1", "C1", "J1"])
    assert "failed: U1.1 within 1 mm of C1.1: 3.00 mm (datasheet, page 7)" in str(v)
    data = json.loads(v.json())
    assert data["state"] == "failed" and data["answers"][0]["value"] == 3.0
    assert data["answers"][0]["requirement"]["why"] == "datasheet, page 7"


def test_a_way_through_vias_is_only_one_where_they_are_allowed():
    def board(*more):
        cu = [pad("A.1", 2, 2, "N"), pad("B.1", 12, 2, "N"), track("N", (2, 2), (4, 2)), track("N", (10, 2), (12, 2)),
              track("N", (4, 2), (10, 2), layer=1), *more]
        layout = Layout("b", ["F.Cu", "B.Cu"], box(0, 0, 20, 10), cu)
        layout.via("N", (4, 2), 0.6, 0.3)
        layout.via("N", (10, 2), 0.6, 0.3)
        return layout
    two, none = V.path("A.1", "B.1", 11, vias=2), V.path("A.1", "B.1", 11)
    assert [a.state for a in V.answer(board(), [two, none])] == ["met", "failed"]
    # with a longer way on the front that one counts where vias do not
    round_ = track("N", (2, 2), (2, 6), (12, 6), (12, 2))
    a, b, c = V.answer(board(round_), [two, none, V.path("A.1", "B.1", 19)])
    assert (a.state, b.state, c.state) == ("met", "failed", "met")
    assert b.value == pytest.approx(17.7, abs=0.4)          # (within the tracks, corners cut)


def test_a_way_goes_through_a_pour_and_round_its_gaps():
    whole = box(1, 1, 13, 9)
    cu = [pad("A.1", 2, 2, "N"), pad("B.1", 12, 2, "N")]
    layout = Layout("b", ["F.Cu", "B.Cu"], box(0, 0, 20, 10), [*cu, Copper("pour", "N", 0, whole, "pour", "p")])
    a, = V.answer(layout, [V.path("A.1", "B.1", 10.1)])
    assert a.state == "met" and a.value == pytest.approx(10, abs=0.05)
    layout.copper[-1] = Copper("pour", "N", 0, whole.difference(box(6, 0, 7, 6)), "pour", "p")
    a, = V.answer(layout, [V.path("A.1", "B.1", 10.1)])
    straight = 2 * ((4 ** 2 + 4 ** 2) ** 0.5) + 1 + 1                   # at least: down to the slot's end and up again
    assert a.state == "failed" and straight - 0.6 < a.value < 14

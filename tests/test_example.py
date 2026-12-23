"""The example is a board that passes, with the parts and the layout that are committed. No KiCad, no router."""
import os

import pytest

pytest.importorskip("shapely")
from leiterbahn import __main__ as cli  # noqa: E402

HERE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "examples")


@pytest.mark.parametrize("name", ["probe-wink"])
def test_the_committed_layout_is_still_a_good_one(name, monkeypatch, capsys):
    monkeypatch.delenv("KICAD_LIBRARIES", raising=False)
    assert cli.main(["check", os.path.join(HERE, name, "design.py")]) == 0, capsys.readouterr().out

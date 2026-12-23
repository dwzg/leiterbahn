"""What the solvers made of a design: where each part is, and the tracks and vias between them.

Kept as layout.json beside design.json and committed like a lock file. Pours are not in it: they follow from
the rest and are filled anew each time, so they are never out of date.
"""
import json
from dataclasses import dataclass

from . import design, pour, silk
from .plain import build, plain, say

FORMAT = 1


@dataclass
class Track:
    """A track along the points of `path`."""
    net: str = say("its name")
    layer: str = say("of copper, by name")
    width: float = say("mm")
    path: list[tuple[float, float]] = say("its points")


@dataclass
class Via:
    """A via through all layers, covered by the solder mask."""
    net: str = say("its name")
    at: tuple[float, float] = say("its middle")
    size: float = say("diameter of its copper")
    drill: float = say("diameter of its hole")
    stitch: bool = say("set only to join fills, after everything else, and set anew each time", False)


@dataclass
class Result:
    """Places, tracks and vias."""
    name: str = say("of the design")
    spots: dict[str, design.Spot] = say("of the parts, by reference", make=dict)
    tracks: list[Track] = say("all", make=list)
    vias: list[Via] = say("all", make=list)


def dumps(result):
    """The result as JSON text, one line for each part, track and via, in an order that does not depend on how they
    were found: a small change shows as a small difference."""
    one = lambda v: json.dumps(v, ensure_ascii=False)                                         # noqa: E731
    spots = ["  %s: %s" % (one(ref), one(plain(s))) for ref, s in sorted(result.spots.items())]
    parts = [' "format": %d' % FORMAT, ' "name": %s' % one(result.name)]
    parts.append(' "spots": {%s}' % ("\n" + ",\n".join(spots) + "\n " if spots else ""))
    for key in ("tracks", "vias"):
        lines = sorted("  " + one(plain(v)) for v in getattr(result, key))
        parts.append(' "%s": [%s]' % (key, "\n" + ",\n".join(lines) + "\n " if lines else ""))
    return "{\n" + ",\n".join(parts) + "\n}\n"


def loads(text):
    """The result in a JSON text."""
    data, wrong = json.loads(text), []
    if not isinstance(data, dict) or data.pop("format", None) != FORMAT:
        raise ValueError("not a layout of format %d" % FORMAT)
    result = build(Result, data, wrong)
    if wrong:
        raise ValueError("\n".join(wrong))
    return result


def save(result, path):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(dumps(result))


def load(path):
    with open(path, encoding="utf-8") as f:
        return loads(f.read())


def draw(model, folder, result, pours=True):
    """The board as a Layout: the design's parts at their places, joined, and its pours filled round that."""
    layout = design.assemble(model, folder, result.spots)
    for i, t in enumerate(result.tracks):
        layout.track(t.net, layout.layers.index(t.layer), t.path, t.width, "t%d" % i)
    for i, v in enumerate(result.vias):
        layout.via(v.net, v.at, v.size, v.drill, "v%d" % i)
    return pour.filled(layout) if pours and layout.pours else layout


def finish(model, folder, result):
    """(the board as a Layout with everything on it, the references for which there was no room in print)."""
    layout = draw(model, folder, result)
    return layout, silk.draw(model, folder, result.spots, layout)

"""A board as it is meant to be: parts, nets, rules and requirements, and no geometry but what is fixed.

`Model` is the data, one JSON file. `Design` is a way to write it from Python that only declares:
the order of its calls does not matter, and nothing is placed or drawn. An agent may as well write
the JSON itself; `schema()` describes it. problems() names every mistake at once.

    d = Design("sensor", size=(26, 20), clearance=0.15, track=0.2, via=(0.6, 0.3), limits=LIMITS)
    mcu = d.part("U1", "MCU_ST_STM32G0:STM32G030F6Px", "Package_SO:TSSOP-20_4.4x6.5mm_P0.65mm")
    c1 = d.part("C1", "Device:C", "Capacitor_SMD:C_0402_1005Metric", value="100n")
    d.net("3V3", mcu["VDD"], c1[1])
    d.net("GND", mcu["VSS"], c1[2])
    d.require(near(c1[1], mcu["VDD"], 3), why="STM32G030 datasheet, power supply scheme")
    d.save("design.json")

Lengths are millimetres. The board's top left corner is (0, 0), x to the right, y down, seen from the front.
"""
import json
import os
import re
from dataclasses import dataclass
from typing import Literal

from shapely.geometry import Polygon

from . import footprint as fp
from . import silk, verdict
from .layout import Keepout, Layout, Pour, Rules, arc
from .plain import build, like, plain, say
from .plain import schema as _schema

FORMAT = 1
Point = tuple[float, float]
IDLE = ("no_connect", "free")                      # pins a symbol says are joined to nothing


@dataclass
class Edge:
    """The board's edge: a rectangle, or lines, or both."""
    size: Point | None = say("width and height of a rectangle whose top left corner is (0, 0)", None)
    radius: float = say("of its corners", 0.0)
    lines: list[list[Point]] = say("further lines of the edge. Closed ones inside another are cut out", make=list)

    def paths(self):
        out = [[tuple(p) for p in line] for line in self.lines]
        if self.size:
            w, h = self.size
            r = min(self.radius, w / 2, h / 2)
            if r <= 0:
                return [[(0.0, 0.0), (w, 0.0), (w, h), (0.0, h), (0.0, 0.0)], *out]
            k, path = r * (1 - 0.5 ** 0.5), []
            for a, m, b in (((0, r), (k, k), (r, 0)), ((w - r, 0), (w - k, k), (w, r)),
                            ((w, h - r), (w - k, h - k), (w - r, h)), ((r, h), (k, h - k), (0, h - r))):
                path += arc(a, m, b)
            out.insert(0, [*path, path[0]])
        return out


@dataclass
class Limits:
    """What the manufacturer can make. Nothing on the board may be less; 0 asks for nothing."""
    clearance: float = say("between copper of different nets", 0.0)
    track: float = say("width", 0.0)
    via: float = say("diameter", 0.0)
    ring: float = say("copper round a plated hole", 0.0)
    drill: float = say("diameter", 0.0)
    edge: float = say("copper to the board's edge", 0.0)
    hole: float = say("copper to a hole of another net", 0.0)
    hole_to_hole: float = say("between the walls of two holes", 0.0)


@dataclass
class Usual:
    """What holds for every net that says nothing else."""
    clearance: float = say("to other nets", 0.2)
    track: float = say("width", 0.2)
    via: Point = say("diameter and hole", (0.6, 0.3))


@dataclass
class Openings:
    """How much larger than a pad its opening is, on each side, where its footprint says nothing."""
    mask: float = say("mm", 0.0)
    paste: float = say("mm, less than 0 for a smaller one", 0.0)
    paste_ratio: float = say("the same as a share of the pad's size, on top", 0.0)


@dataclass
class Kind:
    """What the pins of a part are, by their numbers."""
    pins: dict[str, tuple[str, str]] = say(
        "number: [name, type]. Types are KiCad's: input, output, bidirectional, tri_state, passive, power_in, "
        "power_out, open_collector, open_emitter, free, unspecified, no_connect", make=dict)
    footprint: str = say("the usual one", "")
    text: str = say("what it is", "")
    source: dict[str, str] = say("where this comes from", make=dict)

    def names(self):
        out = {}
        for number, (name, _) in self.pins.items():
            if name:
                out.setdefault(clean(name), []).append(number)
        return out


@dataclass
class Spot:
    """Where a part is."""
    at: Point = say("its footprint's origin")
    turn: float = say("degrees anticlockwise, seen from the front", 0.0)
    side: Literal["front", "back"] = say("of the board", "front")


@dataclass
class Component:
    """One part on the board."""
    footprint: str = say("library:name, in the project's folder of footprints")
    kind: str = say("in `kinds`; a part without pins (a hole, a mark) has none", "")
    value: str = say("100n, 10k, ...", "")
    fixed: Spot | None = say("only where something outside the board demands it: a connector, a housing", None)
    side: Literal["front", "back"] | None = say("where it may be; nothing: on either side", None)
    fitted: bool = say("false: its pads are there, the part is not", True)
    by_hand: bool = say("fitted, but not by the machine: it is in no file for the assembler", False)
    fields: dict[str, str] = say("manufacturer's number, supplier's number, ...", make=dict)


@dataclass
class Net:
    """Pads that are joined."""
    pads: list[str] = say("\"U1.3\": part and number of the pad", make=list)
    track: float | None = say("width of its tracks", None)
    clearance: float | None = say("to other nets", None)
    via: Point | None = say("diameter and hole", None)


@dataclass
class Pair:
    """Two nets that run side by side and may come nearer to each other than to the rest."""
    nets: tuple[str, str] = say("their names")
    gap: float = say("between the two")


@dataclass
class Fill:
    """An area filled with the copper of a net, round everything else in it."""
    net: str = say("its name")
    layers: list[str] = say("\"front\", \"inner\" (all of them), \"back\" or names such as In1.Cu",
                            make=lambda: ["front", "inner", "back"])
    area: list[Point] | None = say("its corners; nothing: the whole board", None)
    clearance: float = say("the nets' own hold as well", 0.0)
    least: float = say("no neck of it is narrower", 0.2)
    join: Literal["spokes", "solid", "none", "plated"] = say("to pads of its net; plated: spokes to plated holes, "
                                                             "solid to the rest", "spokes")
    gap: float = say("round a pad on spokes", 0.3)
    spoke: float = say("width of a spoke", 0.3)
    rank: int = say("where two overlap the higher one takes the copper", 0)
    corner: Literal["", "round", "cut"] = say("its outer corners, by `radius`", "")
    radius: float = say("of its corners", 0.0)
    islands: float | None = say("keep pieces joined to no pad from this size on, mm2; nothing: keep none", None)
    name: str = say("for people", "")
    stitch: float | None = say("vias that join the net's fills on several layers, about this far apart", None)


@dataclass
class Area:
    """An area that stays free of some kinds of copper."""
    area: list[Point] = say("its corners")
    layers: list[str] = say("as in a fill", make=lambda: ["front", "inner", "back"])
    bans: list[Literal["track", "via", "pad", "pour"]] = say("what may not be there",
                                                             make=lambda: ["track", "via", "pour"])
    name: str = say("for people", "")


@dataclass
class Silk:
    """How the print looks."""
    size: float = say("height of a capital", 1.0)
    line: float = say("width of the pen", 0.15)
    gap: float = say("to openings in the solder mask", 0.15)
    references: bool = say("print the parts' references where there is room", True)


@dataclass
class Text:
    """A text on the board. It has either a place or something it stands beside."""
    text: str = say("one line")
    by: str = say("the part or the pad it stands beside, as near as there is room", "")
    at: Point | None = say("its middle, or the end that `align` names", None)
    side: Literal["front", "back"] = say("of the board", "front")
    turn: float = say("degrees anticlockwise, seen from the front", 0.0)
    align: Literal["left", "center", "right"] = say("which end is at `at`; as read", "center")
    size: float | None = say("height of a capital", None)
    line: float | None = say("width of the pen", None)


@dataclass
class Assembly:
    """What the files for the assembler need beyond the board."""
    number: str = say("the field of a part that has the supplier's number", "LCSC")
    turns: dict[str, float] = say("by footprint: degrees by which the assembler's model of it is turned from ours",
                                  make=dict)


@dataclass
class Model:
    """A board as it is meant to be."""
    name: str = say("of the board and its files")
    edge: Edge = say("of the board", make=Edge)
    layers: list[str] = say("of copper, front to back", make=lambda: ["F.Cu", "B.Cu"])
    limits: Limits = say("of the manufacturer", make=Limits)
    usual: Usual = say("for nets that say nothing else", make=Usual)
    openings: Openings = say("in mask and paste", make=Openings)
    kinds: dict[str, Kind] = say("the pins of the parts, by a name of your choice", make=dict)
    parts: dict[str, Component] = say("by reference: U1, R3", make=dict)
    nets: dict[str, Net] = say("by name", make=dict)
    open: list[str] = say("pads that are joined to nothing on purpose", make=list)
    pairs: list[Pair] = say("nets that run side by side", make=list)
    fills: list[Fill] = say("ground areas and the like", make=list)
    areas: list[Area] = say("to be kept free", make=list)
    silk: Silk = say("how texts are printed", make=Silk)
    texts: list[Text] = say("to be printed, besides the references", make=list)
    assembly: Assembly = say("for the parts list and the placement file", make=Assembly)
    requirements: list[verdict.Requirement] = say("what must be true of the finished board", make=list)

    def rules(self):
        """As the checker takes them."""
        apart = {}
        for r in self.requirements:
            if r.kind == "gap" and r.limit:
                for pair in (frozenset((a, b)) for a in r.of for b in r.to if a != b):
                    apart[pair] = max(apart.get(pair, 0.0), r.limit)
        return Rules(**vars(self.limits), default=self.usual.clearance,
                     nets={n: v.clearance for n, v in self.nets.items() if v.clearance is not None},
                     pairs={frozenset(p.nets): p.gap for p in self.pairs}, apart=apart)


def clean(name):
    """A pin's name without KiCad's marks for a line above it."""
    return re.sub(r"~\{([^}]*)\}", r"\1", name)


# ---- as JSON
def _typed(model):
    """(the model with each value of the type it is declared as, what cannot be that)"""
    wrong = []
    return build(Model, plain(model), wrong), wrong


def dumps(model):
    """The model as JSON text, one line for each part, net and requirement."""
    lines, one = [], lambda v: json.dumps(v, ensure_ascii=False)
    model, wrong = _typed(model)                                   # (so that 20 and 20.0 are written the same)
    if wrong:
        raise ValueError("\n".join(wrong))
    for k, v in {"format": FORMAT, **plain(model)}.items():
        text = one(v)
        if isinstance(v, dict) and k in ("kinds", "parts", "nets"):
            text = "{\n" + ",\n".join("  %s: %s" % (one(n), one(x)) for n, x in v.items()) + "\n }"
        elif isinstance(v, list) and v and isinstance(v[0], dict):
            text = "[\n" + ",\n".join("  " + one(x) for x in v) + "\n ]"
        lines.append(" %s: %s" % (json.dumps(k), text))
    return "{\n" + ",\n".join(lines) + "\n}\n"


def loads(text):
    """The model in a JSON text. All that is wrong with its form is in the one ValueError."""
    wrong = []

    def once(pairs):
        for k in sorted({k for k, _ in pairs if [n for n, _ in pairs].count(k) > 1}):
            wrong.append("%s is there twice in one object" % k)
        return dict(pairs)

    data = json.loads(text, object_pairs_hook=once)
    if not isinstance(data, dict) or data.pop("format", None) != FORMAT:
        raise ValueError("not a design of format %d: \"format\": %d is missing" % (FORMAT, FORMAT))
    model = build(Model, data, wrong)
    if wrong:
        raise ValueError("\n".join(wrong))
    return model


def save(model, path):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(dumps(model))


def load(path):
    with open(path, encoding="utf-8") as f:
        return loads(f.read())


def schema():
    """The JSON schema of the file, for whoever writes it without this library."""
    out = _schema(Model, "leiterbahn design")
    out["properties"] = {"format": {"const": FORMAT}, **out["properties"]}
    out["required"] = ["format", *out["required"]]
    return out


# ---- is it whole?
def _footprints(model, folder, wrong):
    out = {}
    for name in sorted({p.footprint for p in model.parts.values()}):
        path = fp.file_of(folder, name)
        if os.path.exists(path):
            out[name] = fp.load(path)
        else:
            wrong.append("footprint %s: there is no %s; kicad.read.take() copies it there" % (name, path))
    return out


def problems(model, folder):
    """Everything that is wrong with a model by itself, as texts. folder: the project's footprints."""
    model, wrong = _typed(model)
    if wrong:                                                      # nothing more can be said of such a model
        return wrong
    prints = _footprints(model, folder, wrong)
    pads, known = {}, set()                                               # pad -> type of its pin; parts to be judged
    for ref, part in model.parts.items():
        where, kind = "parts.%s" % ref, model.kinds.get(part.kind)
        if not re.fullmatch(r"[^.\s]+", ref):
            wrong.append("%s: a reference has neither dots nor spaces" % where)
        if part.kind and kind is None:
            wrong.append("%s.kind: there is no kind %s%s" % (where, part.kind, like(part.kind, model.kinds)))
        if part.fixed and part.side and part.fixed.side != part.side:
            wrong.append("%s is fixed on the %s but may only be on the %s" % (where, part.fixed.side, part.side))
        if part.footprint not in prints or part.kind and kind is None:
            continue
        known.add(ref)
        there = prints[part.footprint].numbered()
        for n, (name, type_) in (kind.pins if kind else {}).items():
            if n in there:
                pads["%s.%s" % (ref, n)] = type_
            elif type_ not in IDLE:
                wrong.append("%s: its pin %s (%s) has no pad in %s, which has %s" % (
                    where, n, clean(name) or type_, part.footprint, ", ".join(there) or "none"))
        for n in there:
            pads.setdefault("%s.%s" % (ref, n), "")
    on = {}

    def exists(pad, where):
        ref, _, number = pad.partition(".")
        if ref not in model.parts:
            wrong.append("%s: %s: there is no part %s%s" % (where, pad, ref, like(ref, model.parts)))
        elif ref in known and pad not in pads:
            part = model.parts[ref]
            names = model.kinds[part.kind].names() if part.kind else {}
            hint = "; %s is the name of %s" % (number, " and ".join("%s.%s" % (ref, n) for n in names[number])) \
                if number in names else "; it has " + ", ".join(prints[part.footprint].numbered())
            wrong.append("%s: %s has no pad %s%s" % (where, ref, number or "\"\"", hint))
        else:
            return True
        return False

    for name, net in model.nets.items():
        where = "nets.%s" % name
        for pad in net.pads:
            exists(pad, where)
            if pad in on:
                wrong.append("%s: %s is %s" % (where, pad, "there twice" if on[pad] == name else "on %s too" % on[pad]))
            on[pad] = name
        if len(net.pads) < 2:
            wrong.append("%s joins nothing: it has %s" % (where, "only " + net.pads[0] if net.pads else "no pads"))
        for what, value, least in (("track", net.track, model.limits.track), ("via", net.via and net.via[0],
                                   model.limits.via), ("via's hole", net.via and net.via[1], model.limits.drill),
                                   ("clearance", net.clearance, model.limits.clearance)):
            if value is not None and value < least:
                wrong.append("%s: its %s of %g is below the limit of %g" % (where, what, value, least))
    for pad in model.open:
        if exists(pad, "open") and pad in on:
            wrong.append("open: %s is on %s" % (pad, on[pad]))
    for pad, type_ in pads.items():
        if pad not in on and pad not in model.open and type_ not in IDLE:
            ref, _, number = pad.partition(".")
            kind = model.kinds.get(model.parts[ref].kind)
            name = clean(kind.pins[number][0]) if kind and number in kind.pins else ""
            wrong.append("%s%s is in no net; if that is meant, list it in `open`" % (
                pad, " (%s)" % name if name else ""))
    _limits(model, wrong)
    for i, t in enumerate(model.texts):
        where = "texts.%d (%s)" % (i, t.text)
        if (t.at is None) == (not t.by):
            wrong.append("%s needs either a place or a part or pad to stand by" % where)
        if t.by and t.by not in model.parts:
            exists(t.by, where)
        if not t.text.strip() or silk.unknown(t.text):
            wrong.append("%s: there are no letters for %s" % (where, " ".join(silk.unknown(t.text)) or "nothing"))
    for name in model.assembly.turns:
        if name not in {p.footprint for p in model.parts.values()}:
            wrong.append("assembly.turns: no part has the footprint %s" % name)
    _shapes(model, wrong)
    for i, r in enumerate(model.requirements):
        wrong += ["requirements[%d] (%s): %s" % (i, r, text) for text in _asked(model, r, on)]
        if r.kind in ("near", "path", "clear"):
            for pad in (*r.of, *(r.to if r.kind != "clear" else ())):
                exists(pad, "requirements[%d]" % i)
    return wrong


def _limits(model, wrong):
    for name, value in vars(model.limits).items():
        if value <= 0:
            wrong.append("limits.%s is %g: nothing would be checked; see the manufacturer's table" % (name, value))
    u, least_ = model.usual, model.limits
    for what, value, least in (("clearance", u.clearance, least_.clearance), ("track", u.track, least_.track),
                               ("via", u.via[0], least_.via), ("via's hole", u.via[1], least_.drill),
                               ("via's ring", (u.via[0] - u.via[1]) / 2, least_.ring)):
        if value < least - 1e-9:
            wrong.append("usual: the %s of %g is below the limit of %g" % (what, value, least))
    for i, p in enumerate(model.pairs):
        wrong += ["pairs[%d]: there is no net %s%s" % (i, n, like(n, model.nets))
                  for n in p.nets if n not in model.nets]


def _shapes(model, wrong):
    if len(model.layers) < 1 or len(set(model.layers)) < len(model.layers):
        wrong.append("layers: names of the copper layers, each once")
    if fp.closed(model.edge.paths()) is None:
        wrong.append("edge: a size, or lines that close, are needed")
    for what, things in (("fills", model.fills), ("areas", model.areas)):
        for i, x in enumerate(things):
            where = "%s[%d]" % (what, i)
            if what == "fills" and x.net not in model.nets:
                wrong.append("%s: there is no net %s%s" % (where, x.net, like(x.net, model.nets)))
            for layer in x.layers:
                if layer not in ("front", "inner", "back", *model.layers):
                    wrong.append("%s: there is no layer %s; there are front, inner, back, %s" % (
                        where, layer, ", ".join(model.layers)))
            if x.area is not None and (len(x.area) < 3 or not Polygon(x.area).is_valid):
                wrong.append("%s: its corners do not make an area" % where)


def _asked(model, r, on):
    """What is wrong with the form of a requirement."""
    if not r.why.strip():
        yield "says no why: without a reason nobody can tell later whether it may be loosened"
    if r.kind == "other":
        if not r.text.strip():
            yield "says nothing in `text`"
        return
    if not r.of:
        yield "names nothing in `of`"
    if r.kind not in ("side", "clear") and (r.limit is None or r.limit <= 0):
        yield "needs a limit above 0"
    if r.kind in ("near", "path") and (len(r.of) != 1 or len(r.to) != 1):
        yield "is between one pad and one other; a pin's name may stand for several"
    if r.kind == "path" and r.of and r.to and on.get(r.of[0]) != on.get(r.to[0]):
        yield "is between two nets: %s is on %s and %s on %s" % (r.of[0], on.get(r.of[0]) or "none", r.to[0],
                                                                 on.get(r.to[0]) or "none")
    if r.kind == "side" and r.to not in (["front"], ["back"]):
        yield "needs front or back in `to`"
    if r.kind == "gap" and not r.to:
        yield "names nothing in `to`"
    if r.kind == "gap" and set(r.of) & set(r.to):
        yield "has %s on both sides" % ", ".join(sorted(set(r.of) & set(r.to)))
    names = {"length": (r.of, model.nets, "net"), "width": (r.of, model.nets, "net"), "gap": (r.of + r.to, model.nets,
             "net"), "side": (r.of, model.parts, "part"), "edge": (r.of, model.parts, "part"),
             "clear": (r.to, model.nets, "net")}.get(r.kind)
    for n in names[0] if names else ():
        if n not in names[1]:
            yield "there is no %s %s%s" % (names[2], n, like(n, names[1]))


# ---- as geometry
def assemble(model, folder, spots=None):
    """The board with its parts and nothing joined yet, as a Layout: pads on their nets, edge, rules, and the pours
    still to be filled. spots: {reference: Spot} of the parts that are not fixed."""
    spots, wrong = dict(spots or {}), []
    prints = _footprints(model, folder, wrong)
    for ref, part in model.parts.items():
        if part.fixed:
            if spots.get(ref, part.fixed) != part.fixed:
                wrong.append("%s is fixed at %s and cannot be elsewhere" % (ref, part.fixed))
            spots[ref] = part.fixed
        elif ref not in spots:
            wrong.append("%s has no place" % ref)
        if ref in spots and part.side and spots[ref].side != part.side:
            wrong.append("%s may only be on the %s" % (ref, part.side))
    wrong += ["there is no part %s to be placed" % ref for ref in spots if ref not in model.parts]
    if wrong:
        raise ValueError("\n".join(wrong))
    layout, lines = Layout(model.name, list(model.layers), rules=model.rules()), model.edge.paths()
    on = {pad: name for name, net in model.nets.items() for pad in net.pads}
    for ref, part in model.parts.items():
        s = spots[ref]
        _, edges = fp.place(layout, prints[part.footprint], ref, tuple(s.at), s.turn, s.side,
                            lambda p, ref=ref: on.get("%s.%s" % (ref, p.number), ""), model.openings.mask,
                            model.openings.paste, model.openings.paste_ratio)
        lines += edges
    fp.surround(layout, lines)
    for i, f in enumerate(model.fills):
        shape = Polygon(f.area).buffer(0) if f.area is not None else layout.outline
        if shape is not None:
            layout.pours.append(Pour(f.net, shape, tuple(fp.layer_indices(f.layers, layout.layers)), f.clearance,
                                     f.least, f.join, f.gap, f.spoke, f.rank, f.corner, f.radius, f.islands, f.name,
                                     "fill%d" % i))
    for i, a in enumerate(model.areas):
        layers = tuple(fp.layer_indices(a.layers, layout.layers))
        layout.keepouts.append(Keepout(a.name, Polygon(a.area).buffer(0), layers, frozenset(a.bans), "area%d" % i))
    return layout


def judge(model, layout):
    """The verdict on a finished layout: verdict.judge with all this design asks for."""
    return verdict.judge(layout, model.requirements, {n: v.pads for n, v in model.nets.items()}, set(model.parts),
                         model.rules())


# ---- written from Python
class Pads(tuple):
    """Pads of one part, as texts such as "U1.3"."""


class Part:
    """A part of a Design. part["VDD"] or part[3]: its pads of that name or number."""

    def __init__(self, ref, kind, numbers):
        self.ref, self._names, self._numbers = ref, kind.names(), list(numbers)

    def pad(self, number):
        """The pad of that number."""
        if str(number) not in self._numbers:
            raise LookupError("%s has no pad %s; it has %s" % (self.ref, number, ", ".join(self._numbers)))
        return Pads(["%s.%s" % (self.ref, number)])

    def pin(self, name):
        """All pads whose pin has that name."""
        numbers = self._names.get(clean(name))
        if not numbers:
            part = [n for n in self._names if name.lower() in n.lower()]
            hint = like(name, self._names) or (", did you mean %s?" % " or ".join(part[:4]) if part else "")
            raise LookupError("%s has no pin %s%s" % (self.ref, name, hint or "; it has " + ", ".join(self._names)))
        return Pads("%s.%s" % (self.ref, n) for n in numbers)

    def __getitem__(self, key):
        number, names = str(key) in self._numbers, self._names.get(clean(str(key)), [])
        if number and names and names != [str(key)]:
            raise LookupError("%s: %s is the number of one pad and the name of pin %s: say pad(%r) or pin(%r)" % (
                self.ref, key, ", ".join(names), key, key))
        return self.pad(key) if number or isinstance(key, int) else self.pin(key)


class Design:
    """Writes a Model. Libraries: folders of KiCad's symbols and footprints, needed only the first time a part is
    used: it is copied into `folder` then (parts/symbols and parts/footprints) and read from there."""

    def __init__(self, name, size=None, layers=2, radius=0.0, folder="parts", libraries=(), limits=None, openings=None,
                 **usual):
        if isinstance(layers, int):
            layers = ["F.Cu", *("In%d.Cu" % i for i in range(1, layers - 1)), "B.Cu"][:max(layers, 1)]
        self.model = Model(name, Edge(tuple(size) if size else None, radius), list(layers),
                           Limits(**(limits or {})), Usual(**usual), Openings(**(openings or {})))
        self.folder, self.libraries = folder, [str(p) for p in libraries]
        self.footprints = os.path.join(folder, "footprints")

    def part(self, ref, kind="", footprint="", value="", pins=None, at=None, turn=0.0, side=None, fitted=True,
             by_hand=False, **fields):
        """Add a part. kind: a symbol "library:name" of KiCad, or, with `pins` ({number: name}, or {number: (name,
        type)}), a name of your own; "" for a part without pins. footprint: "library:name"; "" for the
        symbol's usual one. at: only if something outside the board fixes it. fields: manufacturer's number and such."""
        from .kicad import read
        m = self.model
        if ref in m.parts:
            raise ValueError("there is a %s already: %s" % (ref, m.parts[ref]))
        if pins is not None:
            made = Kind({str(n): (v, "unspecified") if isinstance(v, str) else tuple(v) for n, v in pins.items()})
        elif kind:
            made = m.kinds.get(kind) or read.take_symbol(kind, os.path.join(self.folder, "symbols"), self.libraries)
        else:
            made = Kind()
        if kind and m.kinds.setdefault(kind, made) != made:
            raise ValueError("%s: a kind %s with other pins is there already" % (ref, kind))
        footprint = footprint or made.footprint
        if not footprint:
            raise ValueError("%s: %s names no usual footprint: say which" % (ref, kind or "it"))
        there = read.take(footprint, self.footprints, self.libraries).numbered()
        fixed = Spot((float(at[0]), float(at[1])), float(turn), side or "front") if at is not None else None
        m.parts[ref] = Component(footprint, kind, str(value), fixed, side, fitted, by_hand,
                                 {k: str(v) for k, v in fields.items()})
        return Part(ref, made, [*there, *(n for n in made.pins if n not in there)])

    def net(self, name, *pads, track=None, clearance=None, via=None):
        """Join pads. May be said several times for one net: the pads add up."""
        net = self.model.nets.setdefault(name, Net())
        for key, value in (("track", track), ("clearance", clearance), ("via", via and tuple(via))):
            if value is not None and getattr(net, key) not in (None, value):
                raise ValueError("%s: its %s is %s already, not %s" % (name, key, getattr(net, key), value))
            if value is not None:
                setattr(net, key, value)
        net.pads += [p for p in verdict._names(pads) if p not in net.pads]
        return name

    def open(self, *pads):
        """Pads that are joined to nothing on purpose."""
        self.model.open += [p for p in verdict._names(pads) if p not in self.model.open]

    def pair(self, a, b, gap):
        """Two nets that run side by side."""
        self.model.pairs.append(Pair((a, b), float(gap)))

    def fill(self, net, **how):
        """Fill an area, by default the whole board, with a net's copper: see Fill."""
        self.model.fills.append(Fill(net, **how))

    def keep_free(self, area, **how):
        """Keep an area free of copper: see Area."""
        self.model.areas.append(Area([tuple(p) for p in area], **how))

    def text(self, text, **how):
        """Print a text beside a part or a pad (`by`) or at a place of its own (`at`): see Text."""
        if how.get("at") is not None:
            how["at"] = tuple(how["at"])
        if "by" in how:
            how["by"], = verdict._names([how["by"]]) if not isinstance(how["by"], Part) else [how["by"].ref]
        self.model.texts.append(Text(text, **how))

    def cut(self, *lines):
        """Further lines of the board's edge; closed ones inside it are cut out."""
        self.model.edge.lines += [[tuple(p) for p in line] for line in lines]

    def require(self, requirement, why):
        """State what must be true of the finished board (near(), length(), ... of leiterbahn.verdict), and why."""
        requirement.why = why
        self.model.requirements.append(requirement)

    def problems(self):
        """Everything that is wrong with the design by itself, as texts."""
        return problems(self.model, self.footprints)

    def save(self, path):
        """Write design.json. A design with problems is not written: they are in the ValueError."""
        wrong = self.problems()
        if wrong:
            raise ValueError("%d problems:\n%s" % (len(wrong), "\n".join(wrong)))
        save(self.model, path)

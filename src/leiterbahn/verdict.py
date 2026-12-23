"""What must be true of a board, and whether it is.

A requirement is stated once, with its reason. judge() holds a finished layout against the
requirements, against the nets of the design and against the ordinary rules. It looks at the
geometry only and knows nothing of how it was made. A requirement is met, failed or not checked, and
one that is not checked never counts as met.
"""
import json
import math
from dataclasses import dataclass
from typing import Literal

import shapely
from shapely.ops import nearest_points

from .check import SLACK, Finding, _walls, check
from .footprint import layer_indices
from .plain import plain, say
from .trace import way

KINDS = Literal["near", "path", "length", "width", "gap", "clear", "side", "edge", "other"]


@dataclass
class Requirement:
    """Something that must be true of the finished board."""
    kind: KINDS = say("near: the pad in `of` within `limit` mm of the pad in `to`, by their middles. path: the way "
                      "through the copper from the pad in `of` to that in `to`, pours included, at most `limit` mm and "
                      "`vias` vias long. length: tracks of a net in `of` at most `limit` mm in all. width: each track "
                      "of the nets in `of` at least `limit` mm. gap: copper of the nets in `of` at least `limit` mm "
                      "from that of the nets in `to`, on every layer. clear: in the area round the pads in `of`, "
                      "larger by `limit` mm, on `layers`, no copper but that of their parts and of the nets in `to`. "
                      "side: the parts in `of` on the side in `to`. edge: the parts in `of` at most `limit` mm from "
                      "the board's edge. other: what `text` says, for a person to look at")
    why: str = say("the reason, and where it comes from: a datasheet and its page, a measurement")
    of: list[str] = say("pads (\"U1.3\"), nets or parts", make=list)
    to: list[str] = say("pads, nets, or \"front\" or \"back\"", make=list)
    limit: float | None = say("mm", None)
    vias: int = say("for kind path: so many at most", 0)
    layers: list[str] = say("for kind clear: \"front\", \"inner\", \"back\" or names", make=lambda: ["front"])
    text: str = say("for kind other", "")

    def __str__(self):
        a, b = ", ".join(self.of), ", ".join(self.to)
        n = "%g mm" % self.limit if self.limit is not None else "?"
        return {"near": "%s within %s of %s" % (a, n, b), "length": "%s no longer than %s" % (a, n),
                "path": "copper from %s to %s no longer than %s, with %s" % (
                    a, b, n, "%d vias at most" % self.vias if self.vias else "no via"),
                "clear": "nothing but %s round %s on %s" % (b or "their nets", a, ", ".join(self.layers)),
                "width": "%s at least %s wide" % (a, n), "gap": "%s at least %s from %s" % (a, n, b),
                "side": "%s on the %s" % (a, b), "edge": "%s within %s of the edge" % (a, n)}.get(self.kind, self.text)


def _names(v):
    """The names in a text, a part, or lists of them."""
    if hasattr(v, "ref"):
        return [v.ref]
    return [v] if isinstance(v, str) else [n for x in v for n in _names(x)]


def near(a, b, limit):
    """Pad `a` within `limit` mm of pad `b`, middle to middle."""
    return Requirement("near", "", _names(a), _names(b), float(limit))


def path(a, b, limit, vias=0):
    """The way through the copper from pad `a` to pad `b` at most `limit` mm long, with at most so many vias."""
    return Requirement("path", "", _names(a), _names(b), float(limit), vias=vias)


def clear(pads, nets, margin=0.0, layers=("front",)):
    """The area round `pads`, and `margin` mm more, holds no copper but that of `nets` and of the pads' own parts: the
    loop of a converter, or whole ground under it (layers=["back"])."""
    return Requirement("clear", "", _names(pads), _names(nets), float(margin), layers=_names(layers))


def length(nets, limit):
    """The tracks of a net at most `limit` mm long in all."""
    return Requirement("length", "", _names(nets), [], float(limit))


def width(nets, limit):
    """Every track of a net at least `limit` mm wide."""
    return Requirement("width", "", _names(nets), [], float(limit))


def gap(a, b, limit):
    """The nets `a` at least `limit` mm from the nets `b`, on every layer: isolation, or quiet from noisy."""
    return Requirement("gap", "", _names(a), _names(b), float(limit))


def side(parts, which):
    """Parts on the "front" or the "back"."""
    return Requirement("side", "", _names(parts), [which])


def edge(parts, limit):
    """Parts at most `limit` mm from the board's edge."""
    return Requirement("edge", "", _names(parts), [], float(limit))


def other(text):
    """Something no check here can tell. It stays open in every verdict until a person has looked."""
    return Requirement("other", "", text=text)


@dataclass
class Answer:
    requirement: Requirement
    state: str                             # "met", "failed" or "not checked"
    value: float | None = None             # as measured, mm
    at: tuple | None = None
    text: str = ""                         # what was seen, or why it was not checked

    def __str__(self):
        return "%s: %s%s (%s)" % (self.state, self.requirement, ": " + self.text if self.text else "",
                                  self.requirement.why)


@dataclass
class Verdict:
    answers: list                          # an Answer per requirement
    nets: list                             # Finding: where the layout has not the parts, nets and rules of the design
    report: object                         # check.Report: the ordinary rules

    @property
    def state(self):
        """"failed": something is wrong. "open": nothing is, but something was not checked or could not be read.
        "passed": every requirement is met and nothing else was found."""
        if self.nets or self.report.findings or any(a.state == "failed" for a in self.answers):
            return "failed"
        return "open" if self.report.unread or any(a.state != "met" for a in self.answers) else "passed"

    def json(self):
        """The same for programs, as JSON text."""
        return json.dumps({"state": self.state, **plain(self)}, ensure_ascii=False, indent=1)

    def __str__(self):
        count = [sum(a.state == s for a in self.answers) for s in ("met", "failed", "not checked")]
        lines = ["%s: %d requirements met, %d failed, %d not checked; %d differences from the design; "
                 "%d other findings" % (self.state, *count, len(self.nets), len(self.report.findings))]
        lines += [str(a) for s in ("failed", "not checked", "met") for a in self.answers if a.state == s]
        lines += ["%s: %s at %s, %s%s" % (f.kind, f.text, *f.at, " on " + f.layer if f.layer else "")
                  for f in (*self.nets, *self.report.findings)]
        lines += ["could not be read: " + u for u in self.report.unread]
        lines += ["never looked at: " + ", ".join(self.report.unchecked)]
        return "\n".join(lines)


# ---- measuring
class _Board:
    def __init__(self, layout):
        self.layout, self.pads, self.nets = layout, {}, {}
        for c in layout.copper:
            if c.kind == "pad":
                self.pads.setdefault(c.name, {}).setdefault(c.id, []).append(c)
            if c.net:
                self.nets.setdefault(c.net, []).append(c)
        self.parts = {p.ref: p for p in layout.parts}
        self.walls = _walls(layout)

    def tracks(self, net):
        """The tracks of a net, one for each object, or why there is nothing to measure."""
        cu = self.nets.get(net, ())
        tracks = list({(c.id or id(c), c.layer): c for c in cu if c.kind == "track"}.values())
        if any(c.kind == "pour" for c in cu):
            return tracks, "%s is joined by a pour" % net
        return tracks, "" if tracks else "%s has no tracks" % net

    def shape(self, ref):
        """The courtyard of a part, or its pads where it has none."""
        p = self.parts[ref]
        yards = [s for s in (p.front, p.back) if s is not None]
        yards = yards or [c.shape for c in self.layout.copper if c.kind == "pad" and c.part == ref]
        return shapely.union_all(yards) if yards else None


def _spot(p):
    return round(p.x, 3), round(p.y, 3)


def _near(b, r):
    ends = []
    for name in (r.of[0], r.to[0]):
        if name not in b.pads:
            return Answer(r, "not checked", text="the board has no pad %s" % name)
        ends.append([shapely.union_all([c.shape for c in cu]).centroid for cu in b.pads[name].values()])
    d, p = min(((p.distance(q), p) for p in ends[0] for q in ends[1]), key=lambda t: t[0])
    return _held(r, d, d <= r.limit, _spot(p))


def _held(r, value, met, at=None, text=""):
    text = text or ("%.2f mm" % value if value is not None and math.isfinite(value) else "")
    return Answer(r, "met" if met else "failed", value, at, text)


def hull(pads):
    """The area round pads, a list of Copper."""
    return shapely.union_all([c.shape for c in pads]).convex_hull


def _path(b, r):
    ends = []
    for name in (r.of[0], r.to[0]):
        if name not in b.pads:
            return Answer(r, "not checked", text="the board has no pad %s" % name)
        ends.append([(c.layer, _middle(c.shape)) for cu in b.pads[name].values() for c in cu])
    net = next(iter(b.pads[r.of[0]].values()))[0].net
    if net != next(iter(b.pads[r.to[0]].values()))[0].net or not net:
        return Answer(r, "failed", text="%s and %s are not on one net" % (r.of[0], r.to[0]))
    copper, layers = {}, {}
    for c in b.nets[net]:
        copper.setdefault(c.layer, []).append(c.shape)
    barrels = [(h.shape.centroid.coords[0], h.layers, h.kind == "via") for h in b.layout.holes
               if h.net == net and h.plated]
    layers = {n: shapely.union_all(shapes) for n, shapes in copper.items()}
    at = _spot(shapely.Point(ends[0][0][1]))
    # (first as asked; if there is no such way, any way at all, for the report)
    found = way(layers, barrels, *ends, r.limit * 1.02, r.vias) or way(layers, barrels, *ends, 3 * r.limit + 10, 6)
    if found is None:
        return Answer(r, "failed", at=at, text="no way within %g mm" % (3 * r.limit + 10))
    long, vias, _ = found
    return _held(r, long, long <= r.limit + 0.005 and vias <= r.vias, at,
                 "%.2f mm%s" % (long, " and %d vias" % vias if vias else ""))


def _middle(shape):
    p = shape.centroid
    return (p if shape.covers(p) else shape.representative_point()).coords[0]


def _clear(b, r):
    pads = [c for name in r.of for cu in b.pads.get(name, {}).values() for c in cu]
    gone = [name for name in r.of if name not in b.pads]
    if gone:
        return Answer(r, "not checked", text="the board has no pad " + ", ".join(gone))
    area = hull(pads).buffer(r.limit or 0.0)
    own = {c.part for c in pads}
    for n in layer_indices(r.layers, b.layout.layers):
        for c in (*b.layout.copper, *b.walls):
            if c.layer == n and c.net not in r.to and c.part not in own and c.shape.intersects(area) and (
                    both := c.shape.intersection(area)).area > SLACK:
                return _held(r, None, False, _spot(both.representative_point()), "%s [%s] on %s" % (
                    c.name, c.net, b.layout.layers[n]))
    return Answer(r, "met")


def _length(b, r):
    worst = (-1.0, None, "")
    for net in r.of:
        tracks, not_so = b.tracks(net)
        if not_so:
            return Answer(r, "not checked", text=not_so)
        total = sum(math.dist(p, q) for t in tracks for p, q in zip(t.path, t.path[1:], strict=False))
        vias = len({c.id for c in b.nets[net] if c.kind == "via"})
        text = "%s has %.2f mm%s" % (net, total, " and %d vias" % vias if vias else "")
        worst = max(worst, (total, _spot(tracks[0].shape.representative_point()), text), key=lambda t: t[0])
    return _held(r, worst[0], worst[0] <= r.limit, worst[1], worst[2])


def _width(b, r):
    least = (math.inf, None, "")
    for net in r.of:
        tracks, not_so = b.tracks(net)
        if not_so and not tracks:
            return Answer(r, "not checked", text=not_so)
        t = min(tracks, key=lambda t: t.width)
        least = min(least, (t.width, _spot(t.shape.representative_point()), "%s is %.3f mm wide on %s" % (
            net, t.width, b.layout.layers[t.layer])), key=lambda t: t[0])
    return _held(r, least[0], least[0] >= r.limit - 1e-6, least[1], least[2])


def _gap(b, r):
    for net in (*r.of, *r.to):
        if net not in b.nets:
            return Answer(r, "not checked", text="the board has no copper of %s" % net)
    best = (math.inf, None, "on no layer in common")
    for n, layer in enumerate(b.layout.layers):
        sides = [[c for c in (*b.layout.copper, *b.walls) if c.layer == n and c.net in nets] for nets in (r.of, r.to)]
        if not all(sides):
            continue
        tree = shapely.STRtree([c.shape for c in sides[1]])
        near, gaps = tree.query_nearest([c.shape for c in sides[0]], return_distance=True, all_matches=False)
        k = int(gaps.argmin())
        x, y = sides[0][near[0][k]], sides[1][near[1][k]]
        if gaps[k] < best[0]:
            best = (float(gaps[k]), _spot(nearest_points(x.shape, y.shape)[0]),
                    "%.3f mm between %s [%s] and %s [%s] on %s" % (gaps[k], x.name, x.net, y.name, y.net, layer))
    return _held(r, best[0] if best[1] else None, best[0] >= r.limit - SLACK, best[1], best[2])


def _side(b, r):
    for ref in r.of:
        p = b.parts[ref]
        there = {s for s in ("front", "back") if getattr(p, s) is not None}
        if len(there) != 1:                                             # no courtyard, or one on each side
            on = [c for c in b.layout.copper if c.kind == "pad" and c.part == ref]
            deep = {c.id for c in on if any(d.id == c.id and d.layer != c.layer for d in on)}
            there = {"front" if c.layer == 0 else "back" for c in on if c.id not in deep}
        if len(there) != 1:
            return Answer(r, "not checked", text="cannot tell on which side %s is" % ref)
        if there != set(r.to):
            return Answer(r, "failed", at=_spot(b.shape(ref).centroid), text="%s is on the %s" % (ref, there.pop()))
    return Answer(r, "met")


def _edge(b, r):
    if b.layout.outline is None:
        return Answer(r, "not checked", text="the board's outline is not closed")
    worst = (-1.0, None, "")
    for ref in r.of:
        shape = b.shape(ref)
        if shape is None:
            return Answer(r, "not checked", text="%s has neither courtyard nor pads" % ref)
        d = shape.distance(b.layout.outline.boundary)
        worst = max(worst, (d, _spot(shape.centroid), "%s is %.2f mm from the edge" % (ref, d)), key=lambda t: t[0])
    return _held(r, worst[0], worst[0] <= r.limit, worst[1], worst[2])


_TESTS = {"near": _near, "path": _path, "clear": _clear,
          "length": _length, "width": _width, "gap": _gap, "side": _side, "edge": _edge}


def answer(layout, requirements):
    """An Answer for each requirement."""
    b, out = _Board(layout), []
    for r in requirements:
        gone = [p for p in r.of if p not in b.parts] if r.kind in ("side", "edge") else []
        if r.kind not in _TESTS:
            out.append(Answer(r, "not checked", text="for a person to look at"))
        elif gone:
            out.append(Answer(r, "not checked", text="the board has no part " + ", ".join(gone)))
        else:
            out.append(_TESTS[r.kind](b, r))
    return out


def differences(layout, nets, parts, rules=None):
    """Where a layout has not the parts and nets of a design, or milder rules, as Findings of kind "design".
    nets: {net: ["U1.3", ...]}, parts: their references, rules: layout.Rules as the design has them."""
    found = []

    def say_so(text, shape=None):
        found.append(Finding("design", text, _spot(shape.representative_point()) if shape is not None else (0.0, 0.0)))

    want = {pad: net for net, pads in nets.items() for pad in pads}
    has = [p.ref for p in layout.parts if p.ref]
    for ref in sorted(set(parts) - set(has)):
        say_so("the board has no %s" % ref)
    for ref in sorted({r for r in has if r not in parts or has.count(r) > 1}):
        many = "%d times" % has.count(ref) if ref in parts else "but not in the design"
        say_so("%s is on the board %s" % (ref, many))
    seen, foreign, members = {}, {}, {}
    for c in layout.copper:
        if c.kind == "pad":
            seen.setdefault((c.name, c.net), c)
        elif c.net and c.net not in nets:
            foreign.setdefault(c.net, c)
    for name, net in seen:
        members.setdefault(net, set()).add(name)
    alone = {net for net, names in members.items() if len(names) == 1 and net not in nets}       # that is no net
    for (name, net), c in seen.items():
        net = "" if net in alone else net
        if net != want.get(name, "") and c.part in parts:
            say_so("%s is on %s, the design has it on %s" % (
                name, net or "no net", want.get(name) or "no net"), c.shape)
    for pad in sorted(set(want) - {name for name, _ in seen}):
        if pad.partition(".")[0] in has:
            say_so("%s has no copper on the board, the design has it on %s" % (pad, want[pad]))
    for net, c in foreign.items():
        if net in alone:
            continue
        say_so("%s on %s, a net the design does not have" % (c.name, net), c.shape)
    if rules is not None:
        pairs = [(k, getattr(layout.rules, k), v) for k, v in vars(rules).items() if isinstance(v, int | float)]
        pairs += [("clearance of %s" % n, layout.rules.of(n), rules.of(n)) for n in nets]
        pairs += [("gap of the pair %s" % " and ".join(sorted(p)), gap, rules.pairs.get(p, max(map(rules.of, p))))
                  for p, gap in layout.rules.pairs.items()]
        for what, there, asked in pairs:
            if there < asked - 1e-9:
                say_so("the rule %s is %g on the board, the design asks for %g" % (what, there, asked))
    return found


def judge(layout, requirements=(), nets=None, parts=None, rules=None):
    """The one verdict on a finished board. Without `nets` and `parts` it is not held against a design."""
    away = differences(layout, nets, parts or (), rules) if nets is not None else []
    return Verdict(answer(layout, requirements), away, check(layout))

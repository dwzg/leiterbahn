"""From a design to a checked board and its files for the fab: place, route, pour, judge.

    python -m leiterbahn build design.py

The solvers propose and the verdict decides. Several placements are tried and routed until one has nothing wrong with
it; if none has, the best one is kept and what is wrong with it is said. Files for the fab are only written for a
board with nothing wrong.
"""
import dataclasses
import math
import os
import tempfile
from dataclasses import dataclass

from . import design, gerber, place, result, route, verdict
from .check import check


@dataclass
class Built:
    result: object          # result.Result: places, tracks, vias
    layout: object          # layout.Layout: the board as geometry
    verdict: object         # verdict.Verdict
    notes: list             # what is not wrong and still worth knowing, as texts


def _score(built):
    """Lower is better."""
    v = built.verdict
    kinds = [f.kind for f in (*v.nets, *v.report.findings)]
    return (len(kinds) - kinds.count("open"), kinds.count("open"), sum(a.state == "failed" for a in v.answers),
            len(built.result.vias) * route.VIA
            + sum(math.dist(p, q) for t in built.result.tracks for p, q in zip(t.path, t.path[1:], strict=False)))


def _with(model, folder, spots):
    """The board with only the parts that have a place."""
    parts = {ref: p for ref, p in model.parts.items() if ref in spots}
    nets = {n: dataclasses.replace(v, pads=[p for p in v.pads if p.partition(".")[0] in parts])
            for n, v in model.nets.items()}
    return design.assemble(dataclasses.replace(model, parts=parts, nets=nets), folder, spots)


def _given(model, folder):
    """What is wrong with the parts the design fixes among themselves, as texts: no solver can help that."""
    layout = _with(model, folder, {ref: p.fixed for ref, p in model.parts.items() if p.fixed})
    return {f.text for f in check(layout).findings if f.kind not in ("open", "loose", "outline")}


def _notes(model, res):
    """Tracks narrower than their net is meant to have, and pairs, which the router does not know."""
    out = {}
    for t in res.tracks:
        want = model.nets[t.net].track or model.usual.track
        if t.width < want - 1e-6:
            n, least, _ = out.get(t.net, (0, want, want))
            out[t.net] = n + 1, min(least, t.width), want
    return ["%s: %d tracks are only %g mm wide, not %g; require a width() if that matters" % (net, n, least, want)
            for net, (n, least, want) in sorted(out.items())] + [
                "%s and %s are a pair and were routed as two single nets: look at them" % tuple(p.nets)
                for p in model.pairs]


def _judged(model, folder, res, tmp_dir, say, passes=4):
    layout, _ = route.route(model, folder, res, tmp_dir, passes, say)
    return Built(res, layout, design.judge(model, layout), _notes(model, res))


def _fine(built, given):
    """Is nothing wrong that a solver could mend?"""
    v = built.verdict
    return not v.nets and {f.text for f in v.report.findings} <= given and all(a.state != "failed" for a in v.answers)


def _kept(model, folder, before, given):
    """What of an earlier result still fits the design: ({reference: Spot}, [Track], [Via]). A part that is in another's
    way now, or not where a requirement wants it, has no place any more."""
    spots = {ref: s for ref, s in before.spots.items() if ref in model.parts
             and (model.parts[ref].side or s.side) == s.side}
    spots.update({ref: p.fixed for ref, p in model.parts.items() if p.fixed})
    layout = _with(model, folder, spots)
    free = set()
    for f in check(layout).findings:
        if f.kind not in ("open", "loose") and f.text not in given:
            free |= {i.split("/")[0] for i in f.items}
    asked = [r for r in model.requirements if r.kind in ("near", "edge", "side")]
    for r, a in zip(asked, verdict.answer(layout, asked), strict=True):
        if a.state != "met":
            free |= {pad.partition(".")[0] for pad in r.of}
    spots = {ref: s for ref, s in spots.items() if ref not in free or model.parts[ref].fixed}

    new = set()                                         # nets that are to have other tracks or vias now
    for net, of in model.nets.items():
        widths = {t.width for t in before.tracks if t.net == net}
        if widths and not any(abs(w - (of.track or model.usual.track)) < 1e-6 for w in widths) or any(
                (v.size, v.drill) != tuple(of.via or model.usual.via) for v in before.vias if v.net == net):
            new.add(net)
    alive = set(model.nets) - new
    return (spots, [t for t in before.tracks if t.net in alive and t.layer in model.layers],
            [v for v in before.vias if v.net in alive])


def _mend(model, folder, before, tmp_dir, say, given):
    """The earlier result with as little changed as the design asks for, or None if that does not come out right."""
    spots, tracks, vias = _kept(model, folder, before, given)
    if set(spots) != set(model.parts):
        if say:
            say("to be placed: " + ", ".join(sorted(set(model.parts) - set(spots))))
        found = place.place(model, folder, tmp_dir, spots)
        if found[0].wrong or found[0].unmet:
            return None
        spots = found[0].spots
    res = result.Result(model.name, spots, tracks, vias)
    for _ in range(5):                                # copper that is in the way or on nothing goes, with its whole net
        layout = result.draw(model, folder, res)
        nets = _guilty(design.judge(model, layout), res)
        if not nets:
            break
        res.tracks = [t for t in res.tracks if t.net not in nets]
        res.vias = [v for v in res.vias if v.net not in nets]
    kept = len(res.tracks)
    built = _judged(model, folder, res, tmp_dir, say)
    if not _fine(built, given) and kept:
        if say:
            say("the kept tracks leave no way: all of them anew, the parts stay")
        kept, built = 0, _judged(model, folder, result.Result(model.name, spots), tmp_dir, say)
    if say:
        say("kept %d of %d tracks of the earlier layout" % (kept, len(before.tracks)))
    return built if _fine(built, given) else None


def _guilty(judged, res):
    """The nets whose tracks or vias have a part in a finding."""
    nets = set()
    for f in judged.report.findings:
        for i in f.items:
            if i[:1] in "tv" and i[1:].isdigit() and f.kind != "open":
                nets.add((res.tracks if i[0] == "t" else res.vias)[int(i[1:])].net)
    return nets


def build(model, folder, before=None, tmp_dir=None, tries=4, seeds=4, say=None):
    """The design as a board: a Built. folder: the project's footprints. before: the Result of an earlier build; what it
    has stays where the design still allows it. tries: placements that are routed at most, of `seeds` made."""
    wrong = design.problems(model, folder)
    if wrong:
        raise ValueError("%d problems:\n%s" % (len(wrong), "\n".join(wrong)))
    with tempfile.TemporaryDirectory() as own:
        tmp_dir = tmp_dir or own
        given = _given(model, folder)
        if given and say:
            say("%d faults between the parts that the design fixes: no placement can mend these" % len(given))
        if before is not None:
            built = _mend(model, folder, before, tmp_dir, say, given)
            if built:
                return built
            if say:
                say("the earlier layout does not fit the design any more: made anew")
        best = None
        if all(p.fixed for p in model.parts.values()):
            places = [place.Placed({ref: p.fixed for ref, p in model.parts.items()}, 0, [], 0.0, 0)]
        else:
            places = place.place(model, folder, tmp_dir, seeds=seeds)
        fit = [p for p in places if not p.wrong]
        for p in fit[:tries] or places[:1]:
            if say:
                say("placement %d: %d faults, %d requirements not met, %.0f mm" % (
                    p.seed, p.wrong, len(p.unmet), p.cost))
            if p.wrong:                                       # what does not fit is not worth routing: say where
                layout = result.draw(model, folder, result.Result(model.name, p.spots))
                built = Built(result.Result(model.name, p.spots), layout, design.judge(model, layout), [
                    "not routed: the parts do not fit. More room, the back side, or a fixed place for a part that "
                    "hangs over the edge can help"])
            else:
                built = _judged(model, folder, result.Result(model.name, dict(p.spots)), tmp_dir, say)
            if best is None or _score(built) < _score(best):
                best = built
            if _fine(best, given):
                break
        return best


def write(built, out):
    """layout.json, verdict.json and, for a board with nothing wrong, the files for the fab in fab/. Of a board with
    something wrong no such files stay there from an earlier build either."""
    os.makedirs(out, exist_ok=True)
    result.save(built.result, os.path.join(out, "layout.json"))
    with open(os.path.join(out, "verdict.json"), "w", encoding="utf-8", newline="\n") as f:
        f.write(built.verdict.json() + "\n")
    fab = os.path.join(out, "fab")
    if built.verdict.state != "failed":
        return gerber.write(built.layout, fab)
    if os.path.isdir(fab):
        for name in os.listdir(fab):
            if name.startswith(built.layout.name + "-") and name.endswith((".gbr", ".drl")):
                os.remove(os.path.join(fab, name))
    return {}

"""From a design to a checked board and its files for the fab: place, route, pour, judge.

    python -m leiterbahn build design.py

The solvers propose and the verdict decides. Several placements are tried and routed until one has nothing wrong with
it; if none has, the best one is kept and what is wrong with it is said. Files for the fab are only written for a
board with nothing wrong.
"""
import dataclasses
import io
import math
import os
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from . import assembly, design, gerber, place, result, route, silk, verdict
from .check import check

SIDE = 4                # placements routed side by side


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
            sum(not x.stitch for x in built.result.vias) * route.VIA
            + sum(math.dist(p, q) for t in built.result.tracks for p, q in zip(t.path, t.path[1:], strict=False)))


def _with(model, folder, spots):
    """The board with only the parts that have a place."""
    parts = {ref: p for ref, p in model.parts.items() if ref in spots}
    nets = {n: dataclasses.replace(v, pads=[p for p in v.pads if p.partition(".")[0] in parts])
            for n, v in model.nets.items()}
    model = dataclasses.replace(model, parts=parts, nets=nets, texts=[t for t in model.texts if t.at])
    layout = design.assemble(model, folder, spots)
    silk.draw(model, folder, spots, layout)
    return layout


def _given(model, folder):
    """What is wrong with the parts the design fixes and the texts among themselves: no solver can help that."""
    layout = _with(model, folder, {ref: p.fixed for ref, p in model.parts.items() if p.fixed})
    return {f.text for f in check(layout).findings if f.kind not in ("open", "loose", "outline")}


def _notes(model, res, unnamed=()):
    """Tracks narrower than their net is meant to have, pairs, which the router does not know, and what print and
    parts list lack."""
    out = {}
    for t in res.tracks:
        want = model.nets[t.net].track or model.usual.track
        if t.width < want - 1e-6:
            n, least, _ = out.get(t.net, (0, want, want))
            out[t.net] = n + 1, min(least, t.width), want
    return ["%s: %d tracks are only %g mm wide, not %g; require a width() if that matters" % (net, n, least, want)
            for net, (n, least, want) in sorted(out.items())] + [
                "%s and %s are a pair and were routed as two single nets: look at them" % tuple(p.nets)
                for p in model.pairs] + [
                "%s: %s" % (what, ", ".join(refs)) for what, refs in (
                    ("no room to print the references (the assembly drawing has them)", unnamed),
                    ("not in the parts list, as they have no field %s" % model.assembly.number,
                     assembly.numberless(model))) if refs]


def _judged(model, folder, res, tmp_dir, say, ways="both"):
    route.route(model, folder, res, tmp_dir, say=say, ways=ways)
    res = result.loads(result.dumps(res))       # (the order a later build reads: the same board, the same files)
    layout = result.draw(model, folder, res)
    unnamed = silk.draw(model, folder, res.spots, layout)
    built = Built(res, layout, design.judge(model, layout), _notes(model, res, unnamed))
    if say:
        lacks = [a for a in str(built.verdict).splitlines()[1:] if not a.startswith(("never", "met:"))]
        say("; ".join(lacks[:3]) + (" and %d more" % (len(lacks) - 3) if len(lacks) > 3 else "") or "nothing wrong")
    return built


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
            [v for v in before.vias if v.net in alive and not v.stitch])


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


def _placed(model, folder, place_, tmp_dir, say, ways="both"):
    """A placement routed and judged; one whose parts do not fit is only judged: that is not worth routing."""
    tell = say and (lambda text: say("placement %d: %s" % (place_.seed, text)))
    res = result.Result(model.name, dict(place_.spots))
    if not place_.wrong:
        return _judged(model, folder, res, os.path.join(tmp_dir, "placement%d" % place_.seed), tell, ways)
    layout = result.draw(model, folder, res)
    return Built(res, layout, design.judge(model, layout), [
        "not routed: the parts do not fit. More room, the back side, or a fixed place for a part that hangs over the "
        "edge can help"])


def _anew(model, folder, tmp_dir, tries, say, given):
    """The best of so many placements, or the first four that hold one with nothing wrong. Each is routed the quick way;
    only the best of four also the slow way, and only if some connection is all it lacks."""
    if all(p.fixed for p in model.parts.values()):
        return _placed(model, folder, place.Placed({ref: p.fixed for ref, p in model.parts.items()}, 0, [], 0.0, 0),
                       tmp_dir, say)
    best = None
    for first in range(1, tries + 1, SIDE):
        found = place.place(model, folder, tmp_dir, seeds=range(first, min(first + SIDE, tries + 1)))
        for p in found if say else ():
            say("placement %d: %d faults, %d requirements not met, %.0f mm" % (p.seed, p.wrong, len(p.unmet), p.cost))
        fit = [p for p in found if not p.wrong]
        with ThreadPoolExecutor(SIDE) as pool:
            made = list(zip(pool.map(lambda p: _placed(model, folder, p, tmp_dir, say, "first"), fit or found[:1]),
                            fit or found[:1], strict=True))
        built, p = min(made, key=lambda m: _score(m[0]))
        if fit and _score(built)[0] == 0 < _score(built)[1]:
            built = min(built, _placed(model, folder, p, tmp_dir, say, "second"), key=_score)
        if best is None or _score(built) < _score(best):
            best = built
        if _fine(best, given) or not fit:
            break
    return best


def build(model, folder, before=None, tmp_dir=None, tries=12, say=None):
    """The design as a board: a Built. folder: the project's footprints. before: the Result of an earlier build; what it
    has stays where the design still allows it. tries: placements that are made and routed at most."""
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
        return _anew(model, folder, tmp_dir, tries, say, given)


def files(model, built):
    """The files for whoever makes the board and puts its parts on, as {name: text or bytes}."""
    out, name, spots = gerber.files(built.layout), model.name, built.result.spots
    pack = io.BytesIO()
    with zipfile.ZipFile(pack, "w", zipfile.ZIP_DEFLATED) as z:
        for file, text in sorted(out.items()):                   # (always the same date: the same board, the same file)
            z.writestr(zipfile.ZipInfo(file, (1980, 1, 1, 0, 0, 0)), text, zipfile.ZIP_DEFLATED)
    out[name + "-gerbers.zip"] = pack.getvalue()
    if assembly.machine(model):
        out[name + "-bom.csv"] = assembly.bom(model)
        out[name + "-placement.csv"] = assembly.placement(model, spots)
    for side in ("front", "back"):
        out["%s-assembly-%s.svg" % (name, side)] = assembly.drawing(model, spots, built.layout, side)
    return out


def write(model, built, out):
    """layout.json, verdict.json and, for a board with nothing wrong, the files for the fab in fab/. Of a board with
    something wrong no such files stay there from an earlier build either."""
    os.makedirs(out, exist_ok=True)
    result.save(built.result, os.path.join(out, "layout.json"))
    with open(os.path.join(out, "verdict.json"), "w", encoding="utf-8", newline="\n") as f:
        f.write(built.verdict.json() + "\n")
    fab = os.path.join(out, "fab")
    if os.path.isdir(fab):
        for name in os.listdir(fab):
            if name.startswith(model.name + "-") and name.endswith((".gbr", ".drl", ".zip", ".csv", ".svg")):
                os.remove(os.path.join(fab, name))
    if built.verdict.state == "failed":
        return []
    made = files(model, built)
    os.makedirs(fab, exist_ok=True)
    for name, data in made.items():
        with open(os.path.join(fab, name), "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode("utf-8"))
    return sorted(made)

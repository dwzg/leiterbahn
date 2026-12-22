"""Read a finished .kicad_pcb and its .kicad_pro into a Layout, without KiCad.

What is in the file and cannot be read ends up in Layout.unread, never silently nowhere.
"""
import fnmatch
import hashlib
import json
import math
import os

from shapely import STRtree
from shapely.geometry import LineString, Polygon, box
from shapely.ops import unary_union

from ..footprint import Ban, Drawing, Footprint, Pad, closed, layer_indices, load, place, save, turned
from ..layout import Copper, Hole, Keepout, Layout, Pour, Rules, arc, disc, steps, stroke
from .sexp import find, find1, parse


def _num(node, key, default=None, at=1):
    n = find1(node, key)
    return default if n is None or len(n) <= at else float(n[at])


def _text(node, key, default=""):
    n = find1(node, key)
    return default if n is None or len(n) < 2 else str(n[1])


def _xy(node):
    return float(node[1]), float(node[2])


def _points(node):
    """The points of a (pts ...) list, arcs in it walked."""
    out = []
    for p in find1(node, "pts", [])[1:]:
        if p[0] == "xy":
            out.append(_xy(p))
        elif p[0] == "arc":
            out += arc(*(_xy(find1(p, k)) for k in ("start", "mid", "end")))
    return out


def _path(item):
    """The line of a drawn shape as points, or None for what is not a line (texts)."""
    kind = item[0].split("_", 1)[-1]
    get = {k: _xy(find1(item, k)) for k in ("start", "mid", "end", "center") if find1(item, k) is not None}
    if kind == "line":
        return [get["start"], get["end"]]
    if kind == "arc" and "mid" not in get:                            # (until KiCad 5: middle, one end, angle)
        c, a, turn = get["start"], get["end"], _num(item, "angle")
        mid, end = ((c[0] + q[0], c[1] + q[1]) for q in (
            turned((a[0] - c[0], a[1] - c[1]), -turn * k) for k in (0.5, 1)))
        return arc(a, mid, end)
    if kind == "arc":
        return arc(get["start"], get["mid"], get["end"])
    if kind == "rect":
        (a, b), (c, d) = get["start"], get["end"]
        return [(a, b), (c, b), (c, d), (a, d), (a, b)]
    if kind == "circle":
        (x, y), r = get["center"], math.dist(get["center"], get["end"])
        n = 4 * steps(r)
        return [(x + r * math.cos(math.tau * k / n), y + r * math.sin(math.tau * k / n)) for k in range(n + 1)]
    if kind == "poly":
        pts = _points(item)
        return pts + pts[:1]
    if kind == "curve":
        a, b, c, d = _points(item)
        return [tuple(a[i] * (1 - t) ** 3 + 3 * b[i] * t * (1 - t) ** 2 + 3 * c[i] * t * t * (1 - t) + d[i] * t ** 3
                      for i in (0, 1)) for t in (k / 64 for k in range(65))]
    return None


def _pen(item):
    """(line width, filled?) of a drawn shape."""
    s = find1(item, "stroke")
    f = find1(item, "fill")
    return (_num(s, "width", 0.0) if s is not None else _num(item, "width", 0.0),
            f is not None and len(f) > 1 and str(f[1] if not isinstance(f[1], list) else f[1][-1]) in ("yes", "solid"))


def _drawn(item):
    """What a drawn shape covers."""
    path = _path(item)
    if path is None:
        return None
    width, filled = _pen(item)
    return Drawing("", tuple(path), width, filled).shape()


def _on(item, layers=None):
    """(copper as in Pad.copper, other layer names) of an item; `layers` are the board's copper layers."""
    node = find1(item, "layers") or find1(item, "layer") or []
    cu, rest = set(), set()
    for n in map(str, node[1:]):
        if n == "*.Cu":
            cu |= {"front", "inner", "back"}
        elif n in ("F.Cu", "B.Cu", "F&B.Cu"):
            cu |= {"front", "back"} if n[1] == "&" else {{"F": "front", "B": "back"}[n[0]]}
        elif n.endswith(".Cu"):
            cu.add(n)
        elif n.startswith("*."):
            rest |= {"F" + n[1:], "B" + n[1:]}
        else:
            rest.add(n)
    if not layers and {"In%d.Cu" % k for k in range(1, 31)} <= cu:                  # (a library lists all there can be)
        cu = {n for n in cu if not n.startswith("In")} | {"inner"}
    return tuple(sorted(cu, key=lambda n: (n != "front", n == "back", n))), rest


def _sides(names, kind):
    return tuple(side for s, side in (("F", "front"), ("B", "back")) if "%s.%s" % (s, kind) in names)


def _uid(item):
    return _text(item, "uuid") or _text(item, "tstamp")


def _pad(p, footprint, angle, layers=None):
    """A (pad ...) as Pad. Its angle in a board is the whole one, with that of its footprint."""
    at, form, kind = find1(p, "at"), str(p[3]), str(p[2])
    turn = (float(at[3]) if len(at) > 3 else 0.0) - angle
    size = _xy(find1(p, "size"))
    if form == "circle":
        size = size[0], size[0]
    cu, rest = _on(p, layers)
    out = Pad(str(p[1]), _xy(at), size, turn, copper=cu, mask=_sides(rest, "Mask"), paste=_sides(rest, "Paste"),
              id=_uid(p))
    drill = find1(p, "drill")
    if drill is not None:
        sizes = [float(v) for v in drill[1:] if not isinstance(v, list) and v != "oval"]
        if sizes:
            out.drill = (sizes[0], sizes[1] if str(drill[1]) == "oval" and len(sizes) > 1 else sizes[0])
            out.plated = kind != "np_thru_hole"
        if find1(drill, "offset") is not None:
            out.offset = _xy(find1(drill, "offset"))
    w, h = size
    anchor = _text(find1(p, "options", []), "anchor", "circle")
    if form in ("circle", "oval"):
        out.radius = min(w, h) / 2
    elif form == "roundrect":
        out.radius = _num(p, "roundrect_rratio", 0.0) * min(w, h)
        out.corners = tuple(str(c) for c in find1(p, "chamfer", [])[1:])
        out.cut = _num(p, "chamfer_ratio", 0.0) * min(w, h) if out.corners else 0.0
    elif form == "trapezoid":
        dy, dx = _xy(find1(p, "rect_delta", [None, 0, 0]))
        out.sharp = True                                                            # (it rounds other shapes)
        out.shape = ((((-w / 2 - dx / 2, h / 2 + dy / 2), (w / 2 + dx / 2, h / 2 - dy / 2),
                       (w / 2 - dx / 2, -h / 2 + dy / 2), (-w / 2 + dx / 2, -h / 2 - dy / 2)),),)
    elif form == "custom":
        parts = [box(-w / 2, -h / 2, w / 2, h / 2) if anchor == "rect" else disc(0, 0, w / 2)]
        parts += [s for s in map(_drawn, find1(p, "primitives", [])[1:]) if s is not None]
        whole = unary_union(parts)
        out.shape = tuple(tuple(tuple(ring.coords[:-1]) for ring in (g.exterior, *g.interiors))
                          for g in getattr(whole, "geoms", [whole]))
    for name, key in (("clearance", "clearance"), ("mask_margin", "solder_mask_margin"),
                      ("paste_margin", "solder_paste_margin"), ("paste_ratio", "solder_paste_margin_ratio")):
        setattr(out, name, _num(p, key, _num(footprint, key)))
    if out.paste_ratio is None:                                                     # (a footprint calls it so)
        out.paste_ratio = _num(footprint, "solder_paste_ratio")
    how = _num(p, "zone_connect", _num(footprint, "zone_connect"))
    out.join = {0: "none", 1: "spokes", 2: "solid", 3: "plated"}.get(how)
    out.gap = _num(p, "thermal_gap")
    out.spoke = _num(p, "thermal_bridge_width", _num(p, "thermal_width"))
    ring = form == "circle" or form == "custom" and anchor == "circle"
    angle = _num(p, "thermal_bridge_angle", 45.0 if ring else 90.0)
    if form == "circle" or form == "oval" and w == h:                              # (it turns these the other way)
        angle = -angle
    out.spoke_angle = angle
    out.edge = _text(p, "property") == "pad_prop_castellated"
    return out


def _trimmed(item):
    return _text(item, "remove_unused_layers", "no") == "yes" or "remove_unused_layers" in map(
        str, (c for c in item if not isinstance(c, list)))


BANS = {"tracks": "track", "vias": "via", "pads": "pad", "copperpour": "pour"}


def _bans(zone):
    """What a (zone ...) with a (keepout ...) in it forbids."""
    return tuple(v for k, v in BANS.items() if _text(find1(zone, "keepout"), k) == "not_allowed")


def _footprint(item, name, angle=0.0, layers=None):
    """A (footprint ...) as Footprint. Areas in it are left to the caller: a board gives them its own coordinates."""
    f = Footprint(name, text=_text(item, "descr"), flags=[str(a) for a in find1(item, "attr", [])[1:]])
    f.ties = [str(g).replace(" ", "").split(",") for g in find1(item, "net_tie_pad_groups", [])[1:]]

    def lost(what, d):
        at = find1(d, "at") or find1(d, "start")
        f.unread.append((what, *(_xy(at) if at is not None else (0.0, 0.0))))

    for p in find(item, "pad"):
        if find1(p, "padstack") is not None:
            lost("a pad with a shape of its own per layer (%s)" % p[1], p)
        f.pads.append(_pad(p, item, angle, layers))
    for d in item:
        if not isinstance(d, list) or not str(d[0]).startswith(("fp_", "property", "image", "barcode")):
            continue
        cu, rest = _on(d, layers)
        path = _path(d) if d[0].startswith("fp_") and not d[0].startswith("fp_text") else None
        if path is None:
            for where in _written(cu, rest) if _text(d, "hide") != "yes" else ():
                lost(where, d)
            continue
        if "Margin" in rest:
            lost("a line on the Margin layer", d)
        if "Edge.Cuts" in rest:
            f.edges.append(tuple(path))
        for side in _sides(rest, "CrtYd"):
            f.courtyard.setdefault(side, []).append(tuple(path))
        width, filled = _pen(d)
        on = ["copper " + n for n in cu]
        on += ["%s %s" % (what, side) for what, layer in (("mask", "Mask"), ("paste", "Paste"), ("silk", "SilkS"),
                                                          ("fab", "Fab")) for side in _sides(rest, layer)]
        f.drawings += [Drawing(where, tuple(path), width, filled,
                               _num(d, "solder_mask_margin", 0.0) if where.startswith("mask") else 0.0, _uid(d))
                       for where in on]
    return f


def _written(cu, rest):
    """What to say of a text or picture on layers whose content reaches the copper, the mask or the paste."""
    reached = ("copper", cu), ("the mask", _sides(rest, "Mask")), ("the paste", _sides(rest, "Paste"))
    return ["text or picture on " + w for w, there in reached if there]


def footprint(path, name=None):
    """The footprint in a .kicad_mod file."""
    with open(path, "rb") as f:
        raw = f.read()
    root = parse(raw.decode("utf-8"))
    if root[0] not in ("footprint", "module"):
        raise ValueError("%s: not a footprint" % path)
    f = _footprint(root, name or os.path.splitext(os.path.basename(path))[0])
    for z in find(root, "zone"):
        if find1(z, "keepout") is None:
            f.unread.append(("a pour that comes with the part", 0.0, 0.0))
            continue
        f.bans += [Ban(tuple(_points(poly)), _on(z)[0], _bans(z), _text(z, "name")) for poly in find(z, "polygon")]
    if any(_trimmed(p) for p in find(root, "pad")):
        f.unread.append(("pads to be without rings where nothing joins them: the rings stay", 0.0, 0.0))
    f.source = {"from": name or os.path.basename(path), "sha256": hashlib.sha256(raw).hexdigest()}
    made = " ".join(filter(None, (_text(root, "generator"), _text(root, "generator_version"))))
    if made:
        f.source["made by"] = made
    return f


def take(name, folder, libraries):
    """The footprint "library:name" from the project's folder of footprints. If it is not there yet it is read from the
    first of the `libraries` (folders of .pretty folders) that has it, and written there. What is in the
    project stays as it is, whatever becomes of the library: see `changed`."""
    path = os.path.join(folder, name.replace(":", "/") + ".json")
    if not os.path.exists(path):
        f = footprint(_find(name, libraries), name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        save(f, path)
    return load(path)


def changed(footprint_, libraries):
    """Is the library's footprint another one now than when this one was taken from it?"""
    with open(_find(footprint_.source["from"], libraries), "rb") as f:
        return hashlib.sha256(f.read()).hexdigest() != footprint_.source["sha256"]


def _find(name, libraries):
    library, _, part = name.partition(":")
    tried = [os.path.join(d, library + ".pretty", part + ".kicad_mod") for d in libraries]
    for path in tried:
        if part and os.path.exists(path):
            return path
    raise FileNotFoundError("no footprint %s in %s" % (name, ", ".join(tried) or "no library"))


def _partner(net):
    """The other half of a differential pair by KiCad's naming (D_P and D_N, CK+ and CK-), or None."""
    for i in range(len(net) - 1, -1, -1):
        if net[i].isdigit() or net[i] == "_":
            continue
        other = {"+": "-", "-": "+", "P": "N", "N": "P"}.get(net[i])
        return net[:i] + other + net[i + 1:] if other else None
    return None


def _rules(project, nets):
    """The least values and net clearances of a project file (a dict)."""
    limits = project.get("board", {}).get("design_settings", {}).get("rules", {})
    settings = project.get("net_settings", {})
    classes = {c["name"]: c for c in settings.get("classes", [])}

    def least(key):
        return float(limits.get(key) or 0.0)

    r = Rules(clearance=least("min_clearance"), track=least("min_track_width"), via=least("min_via_diameter"),
              ring=least("min_via_annular_width"), drill=least("min_through_hole_diameter"),
              edge=least("min_copper_edge_clearance"), hole=least("min_hole_clearance"),
              hole_to_hole=least("min_hole_to_hole"))
    r.default = float(classes.get("Default", {}).get("clearance") or 0.0)
    member = {}
    for entry in settings.get("netclass_patterns") or []:
        for net in nets:
            if net == entry["pattern"] or fnmatch.fnmatchcase(net, entry["pattern"].replace("[", "[[]")):
                member.setdefault(net, []).append(entry["netclass"])
    for net, named in (settings.get("netclass_assignments") or {}).items():
        member.setdefault(net, []).extend([named] if isinstance(named, str) else named)
    for net in nets:
        # a pair's own gap goes before the clearance of its class where it is the smaller one
        gaps = [classes[n].get("diff_pair_gap") for n in member.get(net, ["Default"]) if n in classes]
        if gaps and gaps[0] and _partner(net) in nets:
            r.pairs[frozenset((net, _partner(net)))] = float(gaps[0])
    for net, names in member.items():
        # of several classes the one of the highest priority (the least number) that says anything decides
        said = sorted((classes[n].get("priority", 0), classes[n]["clearance"]) for n in names
                      if n in classes and classes[n].get("clearance") is not None)
        if said:
            r.nets[net] = float(said[0][1])
    return r


class _Reader:
    def __init__(self, root, name):
        self.root = root
        table = [n for n in find1(root, "layers")[1:] if isinstance(n, list) and str(n[1]).endswith(".Cu")]
        names = [str(n[1]) for n in table]
        inner = [n for n in names if n not in ("F.Cu", "B.Cu")]
        self.layout = Layout(name, ["F.Cu", *sorted(inner, key=lambda n: int(n[2:-3])), "B.Cu"])
        self.index = {n: i for i, n in enumerate(self.layout.layers)}
        self.numbers = {str(n[1]): str(n[2]) for n in find(root, "net") if len(n) > 2}
        self.edges, self.tracks, self.zones, self.barrels = [], {}, [], []
        setup = find1(root, "setup", [])
        self.mask_margin = _num(setup, "pad_to_mask_clearance", 0.0)
        self.paste_margin = _num(setup, "pad_to_paste_clearance", 0.0)
        self.paste_ratio = _num(setup, "pad_to_paste_clearance_ratio", 0.0)
        tent = find1(setup, "tenting")
        if tent is None:
            self.tented = (True, True)
        elif find1(tent, "front") is not None:
            self.tented = tuple(_text(tent, k, "yes") == "yes" for k in ("front", "back"))
        else:
            self.tented = tuple(k in map(str, tent[1:]) for k in ("front", "back"))

    def net(self, item):
        n = find1(item, "net")
        if n is None or len(n) < 2:
            return _text(item, "net_name")
        if len(n) > 2:
            return str(n[2])
        return self.numbers.get(str(n[1]), "" if self.numbers else str(n[1]))

    def on(self, item):
        """(copper layer indices, other layer names) of an item."""
        cu, rest = _on(item, self.layout.layers)
        return set(layer_indices(cu, self.layout.layers)), rest

    def lost(self, what, item):
        at = find1(item, "at") or find1(item, "start")
        self.layout.unread.append((what, *(_xy(at) if at is not None else (0.0, 0.0))))

    # ---- one method per kind of thing in the file
    def track(self, item):
        a, b = _xy(find1(item, "start")), _xy(find1(item, "end"))
        w = _num(item, "width")
        path = arc(a, _xy(find1(item, "mid")), b) if item[0] == "arc" else [a, b]
        net, uid = self.net(item), _uid(item)
        for layer in self.on(item)[0]:
            piece = Copper("track", net, layer, stroke(path, w), "track", uid, width=w, path=tuple(path))
            self.layout.copper.append(piece)
            self.tracks.setdefault((layer, net), []).append(piece)

    def via(self, item):
        x, y = _xy(find1(item, "at"))
        d, hole = _num(item, "size"), _num(item, "drill", 0.0)
        named = sorted(self.on(item)[0])
        layers = tuple(range(named[0], named[-1] + 1))
        uid, net = _uid(item), self.net(item)
        if find1(item, "padstack") is not None:
            self.lost("a via with a shape of its own per layer", item)
        own = [Copper("via", net, layer, disc(x, y, d / 2), "via", uid, ring=(d - hole) / 2, width=d, path=((x, y),))
               for layer in layers]
        self.layout.copper += own
        self.barrel(item, own, layers, named, disc(x, y, hole / 2), None)
        self.layout.holes.append(Hole(net, disc(x, y, hole / 2), hole, True, "via", uid, layers, "via"))
        tent = find1(item, "tenting")
        for side, layer in ((0, 0), (1, len(self.layout.layers) - 1)):
            closed = self.tented[side]
            if tent is not None:
                own = _text(tent, ("front", "back")[side], "none")
                closed = closed if own == "none" else own == "yes"
            if layer in layers and not closed:
                self.layout.mask[side].append(disc(x, y, d / 2 + self.mask_margin))

    def barrel(self, item, copper, layers, ends, hole, footprint):
        """Note a via or pad for `unused`: where its copper may be absent, and where nothing yet says it stays."""
        off = set()
        if hole is not None and _trimmed(item):
            off = set(layers) - ({ends[0], ends[-1]} if _text(item, "keep_end_layers", "no") == "yes" else set())
        keep = set(map(str, find1(item, "zone_layer_connections", [])[1:])) if off else ()
        self.barrels.append((copper, set(layers), off, {n for n in off if self.layout.layers[n] not in keep}, hole,
                             footprint))

    def unused(self):
        """Take the copper of vias and pads off the layers where nothing joins them, as KiCad does.

        A track counts on its own layer. A via or pad that touches anywhere counts on every layer it
        passes; to meet edge to edge is not to touch. Where copper may be absent, the hole has to be touched.
        """
        nets = {}
        for b in self.barrels:
            nets.setdefault(b[0][0].net, []).append(b)
        gone = set()
        for net, group in nets.items():
            if not any(b[3] for b in group):
                continue
            near = STRtree([b[0][0].shape for b in group])
            for b in group:
                copper, layers, off, open_, hole, footprint = b
                left = {n for n in open_ if not any(t.shape.intersects(hole) for t in self.tracks.get((n, net), ()))}
                for i in near.query(copper[0].shape) if left else ():
                    other, passes, bare, _, bore, home = group[i]
                    if other is copper or home is not None and home is footprint or (
                            home is not None and footprint is not None and off and bare):
                        continue
                    if any((hole if n in off else copper[0].shape).intersection(
                            bore if n in bare else other[0].shape).area > 1e-6 for n in layers & passes):
                        left -= passes
                gone |= {id(c) for c in copper if c.layer in left}
        self.layout.copper = [c for c in self.layout.copper if id(c) not in gone]

    def zone(self, item):
        cu, _ = self.on(item)
        uid, name = _uid(item), _text(item, "name")
        if find1(item, "keepout") is not None:
            for poly in find(item, "polygon"):
                self.layout.keepouts.append(Keepout(name, Polygon(_points(poly)).buffer(0), tuple(cu),
                                                    frozenset(_bans(item)), uid))
            return
        own = _num(find1(item, "connect_pads", []), "clearance")
        tear = find1(find1(item, "attr", []), "teardrop") is not None
        if not tear and cu:
            self.pour(item, tuple(sorted(cu)), own or 0.0, uid, name)
        for fill in find(item, "filled_polygon"):
            layer = self.index.get(_text(fill, "layer"), min(cu, default=0))
            pts = _points(fill)
            if len(pts) > 2:
                self.layout.copper.append(Copper("pour", self.net(item), layer, Polygon(pts).buffer(0),
                                                 "teardrop" if tear else "pour", uid, clearance=own))

    def pour(self, item, layers, clearance, uid, name):
        how, f = find1(item, "connect_pads", []), find1(item, "fill", [])
        words = {"yes": "solid", "no": "none", "thru_hole_only": "plated"}
        if _text(f, "mode") == "hatch":
            self.lost("a hatched pour", item)
            return
        mode = int(_num(f, "island_removal_mode", 0))
        for poly in find(item, "polygon"):
            self.zones.append(Pour(
                self.net(item), Polygon(_points(poly)).buffer(0), layers, clearance, _num(item, "min_thickness", 0.0),
                next((words[str(w)] for w in how[1:] if str(w) in words), "spokes"), _num(f, "thermal_gap", 0.0),
                _num(f, "thermal_bridge_width", 0.0), int(_num(item, "priority", 0)),
                {"fillet": "round", "chamfer": "cut"}.get(_text(f, "smoothing"), ""), _num(f, "radius", 0.0),
                {0: None, 1: 0.0}.get(mode, _num(f, "island_area_min", 0.0)), name, uid))

    def drawing(self, item):
        cu, rest = self.on(item)
        if item[0].endswith(("_text", "_text_box", "image", "dimension", "table", "barcode")):
            for where in _written(cu, rest) if _text(item, "hide") != "yes" else ():
                self.lost(where, item)
            return
        if "Margin" in rest:
            self.lost("a line on the Margin layer", item)
        if "Edge.Cuts" in rest:
            self.edges.append(_path(item))
        shape = _drawn(item) if cu or rest & {"F.Mask", "B.Mask", "F.Paste", "B.Paste"} else None
        if shape is None:
            return
        for layer in cu:
            self.layout.copper.append(Copper("drawing", self.net(item), layer, shape, "drawing", _uid(item)))
        for side, s in enumerate("FB"):
            if s + ".Mask" in rest:
                self.layout.mask[side].append(shape.buffer(_num(item, "solder_mask_margin", 0.0)))
            if s + ".Paste" in rest:
                self.layout.paste[side].append(shape)

    def footprint(self, item):
        at = find1(item, "at")
        angle = float(at[3]) if len(at) > 3 else 0.0
        ref = next((str(p[2]) for p in find(item, "property") if p[1] == "Reference"), None) or next(
            (str(t[2]) for t in find(item, "fp_text") if t[1] == "reference"), "")
        f = _footprint(item, str(item[1]), angle, self.layout.layers)
        source = {id(p): n for p, n in zip(f.pads, find(item, "pad"), strict=True)}
        made, edges = place(self.layout, f, ref, _xy(at), angle, nets=lambda p: self.net(source[id(p)]),
                            mask_margin=self.mask_margin, paste_margin=self.paste_margin, paste_ratio=self.paste_ratio,
                            id=_uid(item))
        for pad, copper, bore in made:
            if copper:
                named = [c.layer for c in copper]
                self.barrel(source[id(pad)], copper, named, named, bore if pad.plated else None, item)
        self.edges += edges
        for zone in find(item, "zone"):
            self.zone(zone)

    def read(self):
        order = ("segment", "arc", "via", "footprint", "zone")
        for kind in order:
            for item in find(self.root, kind):
                {"segment": self.track, "arc": self.track, "via": self.via, "footprint": self.footprint,
                 "zone": self.zone}[kind](item)
        known = {*order, "version", "generator", "generator_version", "general", "paper", "layers", "setup", "net",
                 "embedded_fonts", "embedded_files", "group", "property", "title_block", "generated", "target",
                 "variants", "component_classes", "net_class"}
        for item in self.root[1:]:
            if not isinstance(item, list):
                continue
            if item[0].startswith("gr_") or item[0] in ("image", "dimension", "table", "barcode"):
                self.drawing(item)
            elif item[0] not in known:
                self.lost("(%s ...)" % item[0], item)
        self.unused()
        # (of two pours of one priority KiCad puts the one with the greater id first)
        self.layout.pours = sorted(self.zones, key=lambda p: p.id, reverse=True)
        self.layout.outline = closed(self.edges) if self.edges else None
        lines = unary_union([LineString(path) for path in self.edges if len(path) > 1])
        if self.layout.outline is not None:
            lines = lines.difference(self.layout.outline.boundary.buffer(0.025))
        left = lines.buffer(0.01)
        for piece in getattr(left, "geoms", [] if left.is_empty else [left]):
            at = piece.representative_point()
            self.layout.unread.append(("a line of the board's edge that closes nothing", at.x, at.y))
        return self.layout


def read(path):
    """The board in a .kicad_pcb as a Layout; its rules from the .kicad_pro beside it."""
    with open(path, encoding="utf-8") as f:
        root = parse(f.read())
    name = os.path.splitext(os.path.basename(path))[0]
    layout = _Reader(root, name).read()
    pro = os.path.splitext(path)[0] + ".kicad_pro"
    if os.path.exists(pro):
        with open(pro, encoding="utf-8") as f:
            layout.rules = _rules(json.load(f), {c.net for c in layout.copper} | {h.net for h in layout.holes})
    else:
        layout.unread.append(("the rules: no " + os.path.basename(pro), 0.0, 0.0))
    if os.path.exists(os.path.splitext(path)[0] + ".kicad_dru"):
        layout.unread.append(("custom rules in the .kicad_dru", 0.0, 0.0))
    return layout

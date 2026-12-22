"""Read a finished .kicad_pcb and its .kicad_pro into a Layout, without KiCad.

What is in the file and cannot be read ends up in Layout.unread, never silently nowhere.
"""
import fnmatch
import json
import math
import os

from shapely import STRtree, affinity
from shapely.geometry import LineString, Polygon, box
from shapely.ops import polygonize, unary_union

from ..layout import FINE, Copper, Hole, Join, Keepout, Layout, Part, Pour, Rules, arc, disc, steps, stroke
from .sexp import find, find1, parse


def _num(node, key, default=None, at=1):
    n = find1(node, key)
    return default if n is None or len(n) <= at else float(n[at])


def _text(node, key, default=""):
    n = find1(node, key)
    return default if n is None or len(n) < 2 else str(n[1])


def _xy(node):
    return float(node[1]), float(node[2])


def _turn(p, degrees):
    """KiCad turns anticlockwise on a sheet whose y axis points down."""
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    return p[0] * c + p[1] * s, -p[0] * s + p[1] * c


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


def _drawn(item, place=lambda p: p):
    """What a drawn shape covers."""
    path = _path(item)
    if path is None:
        return None
    path = [place(p) for p in path]
    s = find1(item, "stroke")
    width = _num(s, "width", 0.0) if s is not None else _num(item, "width", 0.0)
    f = find1(item, "fill")
    filled = f is not None and len(f) > 1 and str(f[1] if not isinstance(f[1], list) else f[1][-1]) in ("yes", "solid")
    shapes = []
    if width > 0:
        shapes.append(stroke(path, width))
    if filled and len(path) > 3:
        shapes.append(Polygon(path).buffer(0))
    return unary_union(shapes) if shapes else None


def _rounded(w, h, r, cut=0.0, corners=()):
    """A rectangle about the origin with round corners of radius r, or cut by `cut` where named."""
    if not corners:
        r = min(r, w / 2, h / 2)
        core = box(-w / 2 + r, -h / 2 + r, w / 2 - r, h / 2 - r)
        return core.buffer(r, steps(r)) if r > 0 else core
    signs = {"top_left": (-1, -1), "top_right": (1, -1), "bottom_left": (-1, 1), "bottom_right": (1, 1)}
    body = box(-w / 2, -h / 2, w / 2, h / 2)
    for name, (sx, sy) in signs.items():
        x, y = sx * w / 2, sy * h / 2
        if name in corners:
            body = body.difference(Polygon([(x, y), (x - sx * cut, y), (x, y - sy * cut)]))
        elif r > 0:
            corner = Polygon([(x, y), (x - sx * r, y), (x - sx * r, y - sy * r), (x, y - sy * r)])
            body = body.difference(corner.difference(disc(x - sx * r, y - sy * r, r)))
    return body


def _pad_shape(pad, grow=0.0, ratio=0.0):
    """The copper of a pad about its place, unturned; grown by `grow` as KiCad grows an opening in the
    mask, and by `ratio` of its size as it does one in the paste."""
    kind = str(pad[3])
    w, h = _xy(find1(pad, "size"))
    if ratio:
        w, h = max(0.0, w + 2 * (grow + ratio * w)), max(0.0, h + 2 * (grow + ratio * h))
        if min(w, h) <= 0:
            return Polygon()
        if kind != "custom":
            sized = [["size", w, h] if isinstance(n, list) and n[0] == "size" else n for n in pad]
            return _pad_shape(sized)
        grow, (w, h) = grow + ratio * min(_xy(find1(pad, "size"))), _xy(find1(pad, "size"))
    if kind == "custom":
        anchor = _text(find1(pad, "options", []), "anchor", "circle")
        parts = [box(-w / 2, -h / 2, w / 2, h / 2) if anchor == "rect" else disc(0, 0, w / 2)]
        parts += [s for s in map(_drawn, find1(pad, "primitives", [])[1:]) if s is not None]
        shape = unary_union(parts)
        return shape.buffer(grow, steps(abs(grow))) if grow else shape
    if grow and (kind == "trapezoid" or kind == "rect" and grow < 0):              # (it rounds what it enlarges)
        shape = _pad_shape(pad)
        return shape.buffer(grow, join_style="mitre")
    if grow:
        return _pad_shape(pad).buffer(grow, steps(abs(grow)))
    if kind == "circle":
        return disc(0, 0, w / 2)
    if kind == "oval":
        return _rounded(w, h, min(w, h) / 2)
    if kind == "roundrect":
        least = min(w, h)
        c = find1(pad, "chamfer", [])
        return _rounded(w, h, _num(pad, "roundrect_rratio", 0.0) * least, _num(pad, "chamfer_ratio", 0.0) * least,
                        [str(x) for x in c[1:]])
    if kind == "trapezoid":
        dy, dx = _xy(find1(pad, "rect_delta", [None, 0, 0]))
        return Polygon([(-w / 2 - dx / 2, h / 2 + dy / 2), (w / 2 + dx / 2, h / 2 - dy / 2),
                        (w / 2 - dx / 2, -h / 2 + dy / 2), (-w / 2 + dx / 2, -h / 2 - dy / 2)])
    return box(-w / 2, -h / 2, w / 2, h / 2)


def _join(pad, footprint, turn):
    """How a pad asks to be tied to a pour."""
    how = _num(pad, "zone_connect", _num(footprint, "zone_connect"))
    ring = pad[3] == "circle" or pad[3] == "custom" and _text(find1(pad, "options", []), "anchor", "circle") == "circle"
    angle = _num(pad, "thermal_bridge_angle", 45.0 if ring else 90.0)
    size = find1(pad, "size")
    if pad[3] == "circle" or pad[3] == "oval" and size[1] == size[2]:              # (it turns these the other way)
        angle = -angle
    return Join({0: "none", 1: "spokes", 2: "solid", 3: "plated"}.get(how), _num(pad, "thermal_gap"),
                _num(pad, "thermal_bridge_width", _num(pad, "thermal_width")), angle, turn)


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


def _rings(paths):
    """The areas closed by lines whose ends meet, as polygons; ends up to 0.02 mm apart are joined."""
    ends = {}

    def snap(p):
        for q in ends:
            if math.dist(p, q) < 0.02:
                return q
        ends[p] = True
        return p

    lines = []
    for path in paths:
        path = [snap(path[0]), *path[1:-1], snap(path[-1])]
        lines += [seg for seg in zip(path, path[1:], strict=False) if seg[0] != seg[1]]
    return list(polygonize(unary_union([LineString(s) for s in lines]))) if lines else []


def _area(paths):
    """What closed lines enclose, those inside others cut out of them."""
    faces = [Polygon(f.exterior) for f in _rings(paths)]
    out = Polygon()
    for f in sorted({f.wkb: f for f in faces}.values(), key=lambda f: -f.area):
        out = out.symmetric_difference(f) if out.contains(f.representative_point()) or not out.intersects(
            f.representative_point()) else out
    return out if not out.is_empty else None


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
        node = find1(item, "layers") or find1(item, "layer") or []
        cu, rest = set(), set()
        for n in map(str, node[1:]):
            if n in ("*.Cu", "F&B.Cu"):
                cu |= set(range(len(self.layout.layers))) if n == "*.Cu" else {0, len(self.layout.layers) - 1}
            elif n in self.index:
                cu.add(self.index[n])
            elif n.startswith("*."):
                rest |= {"F" + n[1:], "B" + n[1:]}
            else:
                rest.add(n)
        return cu, rest

    def lost(self, what, item, place=lambda p: p):
        at = find1(item, "at") or find1(item, "start")
        self.layout.unread.append((what, *(place(_xy(at)) if at is not None else (0.0, 0.0))))

    # ---- one method per kind of thing in the file
    def track(self, item):
        a, b = _xy(find1(item, "start")), _xy(find1(item, "end"))
        w = _num(item, "width")
        path = arc(a, _xy(find1(item, "mid")), b) if item[0] == "arc" else [a, b]
        net, uid = self.net(item), _text(item, "uuid") or _text(item, "tstamp")
        for layer in self.on(item)[0]:
            piece = Copper("track", net, layer, stroke(path, w), "track", uid, width=w, path=tuple(path))
            self.layout.copper.append(piece)
            self.tracks.setdefault((layer, net), []).append(piece)

    def via(self, item):
        x, y = _xy(find1(item, "at"))
        d, hole = _num(item, "size"), _num(item, "drill", 0.0)
        named = sorted(self.on(item)[0])
        layers = tuple(range(named[0], named[-1] + 1))
        uid, net = _text(item, "uuid") or _text(item, "tstamp"), self.net(item)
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
        if hole is not None and (_text(item, "remove_unused_layers", "no") == "yes" or "remove_unused_layers" in map(
                str, (c for c in item if not isinstance(c, list)))):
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
        uid, name = _text(item, "uuid") or _text(item, "tstamp"), _text(item, "name")
        ban = find1(item, "keepout")
        if ban is not None:
            words = {"tracks": "track", "vias": "via", "pads": "pad", "copperpour": "pour"}
            bans = frozenset(v for k, v in words.items() if _text(ban, k) == "not_allowed")
            for poly in find(item, "polygon"):
                self.layout.keepouts.append(Keepout(name, Polygon(_points(poly)).buffer(0), tuple(cu), bans, uid))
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

    def drawing(self, item, place=lambda p: p, part="", joined=frozenset()):
        cu, rest = self.on(item)
        if item[0].endswith(("_text", "_text_box", "image", "dimension", "table", "barcode")) or item[0] == "property":
            hidden = _text(item, "hide") == "yes"
            for where in ("copper",) * bool(cu) + ("the mask",) * bool(rest & {"F.Mask", "B.Mask"}) + (
                    "the paste",) * bool(rest & {"F.Paste", "B.Paste"}):
                if not hidden:
                    self.lost("text or picture on " + where, item, place)
            return
        if "Margin" in rest:
            self.lost("a line on the Margin layer", item, place)
        if "Edge.Cuts" in rest:
            path = _path(item)
            self.edges.append([place(p) for p in path])
        shape = _drawn(item, place) if cu or rest & {"F.Mask", "B.Mask", "F.Paste", "B.Paste"} else None
        if shape is None:
            return
        for layer in cu:
            self.layout.copper.append(Copper("drawing", self.net(item), layer, shape, (part + " drawing").strip(),
                                             _text(item, "uuid") or _text(item, "tstamp"), part, joined=joined,
                                             tie=bool(joined)))
        for side, s in enumerate("FB"):
            if s + ".Mask" in rest:
                self.layout.mask[side].append(shape.buffer(_num(item, "solder_mask_margin", 0.0)))
            if s + ".Paste" in rest:
                self.layout.paste[side].append(shape)

    def footprint(self, item):
        at = find1(item, "at")
        origin, angle = _xy(at), float(at[3]) if len(at) > 3 else 0.0

        def place(p):
            t = _turn(p, angle)
            return origin[0] + t[0], origin[1] + t[1]

        ref = next((str(p[2]) for p in find(item, "property") if p[1] == "Reference"), None) or next(
            (str(t[2]) for t in find(item, "fp_text") if t[1] == "reference"), "")
        pads = find(item, "pad")
        groups = [set(g.replace(" ", "").split(",")) for g in map(str, find1(item, "net_tie_pad_groups", [])[1:])]
        jumps = _text(item, "duplicate_pad_numbers_are_jumpers", "no") == "yes"
        ids = {}
        for p in pads:
            ids.setdefault(str(p[1]), set()).add(_text(p, "uuid") or _text(p, "tstamp"))
        drawings = {_text(d, "uuid") or _text(d, "tstamp") for d in item
                    if isinstance(d, list) and str(d[0]).startswith("fp_")}
        tied = frozenset(i for g in groups for n in g for i in ids.get(n, ()))
        for p in pads:
            number = str(p[1])
            mates = {i for g in groups if number in g for n in g for i in ids.get(n, ())}
            if mates:
                mates |= drawings
            if number:
                mates |= ids[number]
            self.pad(p, ref, place, angle, item, frozenset(mates), jumps)
        yards = {"F.CrtYd": [], "B.CrtYd": []}
        for d in item:
            if not isinstance(d, list) or not str(d[0]).startswith(("fp_", "property", "image", "barcode")):
                if isinstance(d, list) and d[0] == "zone":
                    self.zone(d)
                continue
            layer = _text(d, "layer")
            if layer in yards and _path(d) is not None:
                yards[layer].append([place(q) for q in _path(d)])
            else:
                self.drawing(d, place, ref, tied | drawings if tied else frozenset())
        self.layout.parts.append(Part(ref, *(_area(yards[k]) if yards[k] else None for k in yards),
                                      _text(item, "uuid") or _text(item, "tstamp")))

    def pad(self, p, ref, place, angle, footprint, joined, jumps):
        at = find1(p, "at")
        turn = float(at[3]) if len(at) > 3 else 0.0
        x, y = place(_xy(at))
        uid, net = _text(p, "uuid") or _text(p, "tstamp"), self.net(p)
        name = "%s.%s" % (ref, p[1])
        drill = find1(p, "drill")
        off = _xy(find1(drill, "offset")) if drill is not None and find1(drill, "offset") is not None else (0.0, 0.0)

        def put(shape, by=off):
            # (shapely turns the other way round on a y axis that points down)
            return affinity.translate(affinity.rotate(affinity.translate(shape, *by), -turn, origin=(0, 0)), x, y)

        cu, rest = self.on(p)
        own = _num(p, "clearance", _num(footprint, "clearance"))
        hole = None
        if drill is not None:
            oval = len(drill) > 1 and str(drill[1]) == "oval"
            sizes = [float(v) for v in drill[1:] if not isinstance(v, list) and v != "oval"]
            if sizes:
                w, h = sizes[0], sizes[1] if oval and len(sizes) > 1 else sizes[0]
                hole = put(_rounded(w, h, min(w, h) / 2), (0, 0))
                self.layout.holes.append(Hole(net, hole, min(w, h), str(p[2]) != "np_thru_hole", name, uid,
                                              tuple(range(len(self.layout.layers))), "pad", w != h, own))
        if find1(p, "padstack") is not None:
            self.lost("a pad with a shape of its own per layer (%s)" % name, p, place)
        shape = put(_pad_shape(p))
        plated = hole is not None and str(p[2]) != "np_thru_hole"
        bare = hole is not None and hole.buffer(1e-4).covers(shape)          # a bare hole: the drill takes all of it
        prop = _text(p, "property")
        if cu and not bare:
            ring = (0.0 if plated else None)
            if plated and shape.geom_type == "Polygon" and shape.contains(hole):
                plain = p[3] in ("circle", "oval", "rect", "roundrect") and find1(p, "chamfer") is None
                if plain and off == (0.0, 0.0):
                    ring = min(a - b for a, b in zip(_xy(find1(p, "size")), (w, h), strict=True)) / 2
                else:
                    ring = shape.exterior.distance(hole.exterior) + FINE       # (the outline lies inside the curve)
            join = _join(p, footprint, turn)
            named = sorted(cu)
            copper = [Copper("pad", net, layer, shape, name, uid, ref, own, joined, ring=ring,
                             edge=prop in ("pad_prop_castellated",), join=join) for layer in named]
            self.layout.copper += copper
            self.barrel(p, copper, named, named, hole if plated else None, footprint)
        mask = _num(p, "solder_mask_margin", _num(footprint, "solder_mask_margin", self.mask_margin))
        paste = _num(p, "solder_paste_margin", _num(footprint, "solder_paste_margin", self.paste_margin))
        ratio = _num(p, "solder_paste_margin_ratio", _num(footprint, "solder_paste_margin_ratio", self.paste_ratio))
        if not cu:                                      # an opening of its own is drawn at the size it has
            mask = paste = ratio = 0.0
        for side, s in enumerate("FB"):
            if s + ".Mask" in rest:
                self.layout.mask[side].append(put(_pad_shape(p, mask)))
            if s + ".Paste" in rest:
                self.layout.paste[side].append(put(_pad_shape(p, paste, ratio)))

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
        self.layout.outline = _area(self.edges) if self.edges else None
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

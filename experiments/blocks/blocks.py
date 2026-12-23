"""Electronics as classes: a trial of the idea, not part of the library.

A Block has ports and is made of other blocks; a Part is a block one can buy. Whatever a class knows, it says once:

    build()     its parts and how they are joined
    needs()     what must be true: values that the numbers have to give, and rules for the finished board
    spice()     (parts) how it behaves, as equations a simulator solves

A block that inherits from another promises to be usable in its place. From the finished tree come, each from the same
source: a leiterbahn Design, a list of answers without any simulation or layout, and a circuit for ngspice.
"""
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass


# ---- quantities: a range with its unit
@dataclass(frozen=True)
class Q:
    """From lo to hi, in volts^v * amperes^a * seconds^s. What does not fit together does not add up."""
    lo: float
    hi: float
    unit: tuple = (0, 0, 0)

    def _same(self, o, what):
        o = o if isinstance(o, Q) else Q(o, o)
        if o.unit != self.unit:
            raise TypeError("cannot %s %s and %s" % (what, self, o))
        return o

    def __add__(self, o):
        o = self._same(o, "add")
        return Q(self.lo + o.lo, self.hi + o.hi, self.unit)

    def __sub__(self, o):
        o = self._same(o, "subtract")
        return Q(self.lo - o.hi, self.hi - o.lo, self.unit)

    def __mul__(self, o):
        o = o if isinstance(o, Q) else Q(o, o)
        all_ = [a * b for a in (self.lo, self.hi) for b in (o.lo, o.hi)]
        return Q(min(all_), max(all_), tuple(a + b for a, b in zip(self.unit, o.unit, strict=True)))

    def __truediv__(self, o):
        o = o if isinstance(o, Q) else Q(o, o)
        if o.lo <= 0 <= o.hi:
            raise ZeroDivisionError("%s may be zero" % o)
        return self * Q(1 / o.hi, 1 / o.lo, tuple(-u for u in o.unit))

    __radd__, __rmul__ = __add__, __mul__

    def __rtruediv__(self, o):
        return Q(o, o) / self

    def within(self, o):
        """Does all of it lie in the other range?"""
        o = self._same(o, "compare")
        return o.lo <= self.lo and self.hi <= o.hi

    @property
    def mid(self):
        return (self.lo + self.hi) / 2

    def __str__(self):
        unit = UNITS.get(self.unit, "V^%d A^%d s^%d" % self.unit)
        if self.lo == self.hi:
            return "%.3g %s" % (self.lo, unit)
        return "%.3g to %.3g %s" % (self.lo, self.hi, unit)


UNITS = {(0, 0, 0): "", (1, 0, 0): "V", (0, 1, 0): "A", (1, -1, 0): "ohm", (-1, 1, 1): "F", (1, -1, 1): "H",
         (0, 0, 1): "s", (1, 1, 0): "W"}


def _maker(unit):
    def make(a, b=None, tol=0.0):
        """One value with a tolerance (0.01: 1 %), or a range."""
        return Q(a, b, unit) if b is not None else Q(a * (1 - tol), a * (1 + tol), unit)
    return make


volts, amps, ohms, farads, henries, seconds, watts = map(
    _maker, ((1, 0, 0), (0, 1, 0), (1, -1, 0), (-1, 1, 1), (1, -1, 1), (0, 0, 1), (1, 1, 0)))


# ---- what can be joined
class Node:
    """A point of a block. Joined nodes are one net."""

    def __init__(self, block=None, name="", **says):
        self.block, self.name, self.up = block, name, self
        for key, value in says.items():
            setattr(self, key, value)

    def root(self):
        while self.up is not self:
            self.up = self.up.up
            self = self.up
        return self

    def __str__(self):
        return (self.block.path + "." if self.block and self.block.path else "") + self.name


class Pin(Node):
    """A pin of a part."""


class Source(Node):
    """Supplies `volts`, and no more than `amps`."""


class Load(Node):
    """Works with `volts`, and takes up to `amps`."""


class Wire(Node):
    """Anything else."""


class Block:
    """Something with ports, made of other blocks. Attributes that are blocks or nodes become its children."""

    def __init__(self, **params):
        self.__dict__.update(parent=None, name="", children=[], ports=[], joins=[])
        for key, value in params.items():
            if not hasattr(type(self), key):
                raise TypeError("%s has no parameter %s" % (type(self).__name__, key))
            self.__dict__[key] = value
        self.build()

    def __setattr__(self, name, value):
        if isinstance(value, Block) and value.parent is None:
            value.__dict__.update(parent=self, name=name)
            self.children.append(value)
        elif isinstance(value, Node) and value.block is None:
            value.block, value.name = self, name
            self.ports.append(value)
        self.__dict__[name] = value

    @property
    def path(self):
        return (self.parent.path + "." if self.parent and self.parent.path else "") + self.name

    def build(self):
        """Its parts, and how they are joined."""

    def needs(self):
        """What must be true, as the results of `that()`, and rules for the layout as (requirement, why)."""
        return []

    def join(self, *nodes):
        """Make one net of these."""
        first = nodes[0].root()
        for n in nodes[1:]:
            n.root().up = first
        return nodes[0]

    def walk(self):
        yield self
        for c in self.children:
            yield from c.walk()


class Part(Block):
    """Something one can buy. kind: KiCad's symbol; own: pins of its own instead; more: what Design.part() takes."""
    kind = footprint = value = ""
    own = None
    more = {}

    def __getitem__(self, key):
        pins = self.__dict__.setdefault("pins", {})
        if key not in pins:
            pins[key] = Pin(self, str(key))
        return pins[key]

    def spice(self, n):
        """Lines for ngspice, with n(pin) the net of a pin; None: nobody has said how it behaves."""
        return None


@dataclass
class That:
    """A claim and what the numbers give."""
    text: str
    ok: bool
    why: str = ""
    leans_on: str = ""              # what outside the circuit sees to it, where the circuit alone does not

    @property
    def state(self):
        return "met" if self.ok else "leans on something else" if self.leans_on else "failed"


def that(what, value, allowed, why="", leans_on=""):
    return That("%s: %s, allowed %s" % (what, value, allowed), value.within(allowed), why, leans_on)


# ---- three things made from one tree
class System:
    """A finished tree of blocks. names: {"parts": {path: reference}, "nets": {path of a node: name}}, which is kept in a
    file like a lock file, so that a reference stays with its part."""

    def __init__(self, top, names=None):
        self.top, self.names = top, names or {"parts": {}, "nets": {}}
        self.parts = [b for b in top.walk() if isinstance(b, Part)]
        self.refs = {p: self.names["parts"].get(p.path, p.path.replace(".", "_")) for p in self.parts}
        self.nodes = [n for b in top.walk() for n in (*b.ports, *getattr(b, "pins", {}).values())]
        self.called, given = {}, {}
        for n in self.nodes:
            if str(n) in self.names["nets"]:
                given[n.root()] = self.names["nets"][str(n)]
        for n in sorted(self.nodes, key=lambda n: (isinstance(n, Pin), str(n).count("."), str(n))):
            self.called.setdefault(n.root(), given.get(n.root(), str(n).replace(".", "_")))

    def net(self, node):
        return self.called[node.root()]

    # -- numbers
    def claims(self):
        """What every block says of itself, and whether each supply suits all that hang on it."""
        out = [c for b in self.top.walk() for c in b.needs() if isinstance(c, That)]
        nets = {}
        for n in self.nodes:
            nets.setdefault(n.root(), []).append(n)
        for nodes in nets.values():
            sources, loads = ([n for n in nodes if isinstance(n, k)] for k in (Source, Load))
            for load in loads:
                if not sources:
                    out.append(That("%s: nothing supplies it" % load, False))
            for s in sources:
                out += [that("%s on %s" % (load, s), s.volts, load.volts) for load in loads]
                taken = sum((load.amps for load in loads), amps(0))
                out.append(that("%s has to give" % s, Q(0, taken.hi, taken.unit), amps(0, s.amps.lo)))
        return out

    # -- the board
    def onto(self, design):
        """Parts, nets and layout rules, as a leiterbahn Design."""
        made = {}
        for p in sorted(self.parts, key=lambda p: self.refs[p]):
            made[p] = design.part(self.refs[p], p.kind, p.footprint, p.value, pins=p.own, **p.more)
        nets = {}
        for p in self.parts:
            for key, pin in getattr(p, "pins", {}).items():
                nets.setdefault(pin.root(), []).append((p, key))
        self.pads = lambda node: made[node.block][int(node.name) if node.name.isdigit() else node.name]
        for root, pins in nets.items():
            if len(pins) > 1:
                design.net(self.called[root], *(made[p][key] for p, key in pins))
        for b in self.top.walk():
            for claim in b.needs():
                if isinstance(claim, tuple):
                    make, why = claim
                    design.require(make(self), why)
        return made

    # -- behaviour
    def circuit(self):
        """(lines for ngspice, parts of which nobody has said how they behave)."""
        lines, silent = [], []
        for p in self.parts:
            told = p.spice(lambda key, p=p: self.net(p[key]).replace("+", "p"))
            if told is None:
                silent.append(self.refs[p])
            else:
                lines += [line.replace("@", self.refs[p]) for line in told]
        return lines, silent

    def simulate(self, stimuli, time, measure, step=None):
        """Run it. measure: {name: "MAX v(net) from=... to=..."} -> {name: value}."""
        lines, _ = self.circuit()
        text = ["* " + type(self.top).__name__, *lines, *stimuli, ".options reltol=0.003 gmin=1e-11",
                ".tran %g %g 0 %g uic" % (step or time / 1000, time, step or time / 1000),
                *(".meas tran %s %s" % (k.lower(), m) for k, m in measure.items()), ".end"]
        text = [t.replace("GND", "0") for t in text]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "circuit.cir")
            with open(path, "w") as f:
                f.write("\n".join(text) + "\n")
            run = subprocess.run(["ngspice", "-b", path], capture_output=True, text=True, timeout=60)
        found = dict(re.findall(r"^(\w+)\s+=\s+(\S+)", run.stdout, re.M))
        missing = [k for k in measure if k.lower() not in found]
        if missing:
            raise RuntimeError("no value for %s:\n%s" % (missing, (run.stdout + run.stderr)[-1500:]))
        return {k: float(found[k.lower()]) for k in measure}

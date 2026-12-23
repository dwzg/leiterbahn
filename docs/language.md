# Proposal: electronics as classes

2026-12-23. A proposal, with a [trial](../experiments/blocks) that works. Nothing in the library has changed.

**In short:** yes, this can be built, and it should be a library in Python, not a language of our own. Parts and circuits
are classes. A class holds everything known about the thing: pins, limits, layout rules, behaviour. The finished board, the
checks and the simulation all come from it.

## What a class would say

```python
class CoilDriver(Block):
    """An NPN that switches a relay's coil, off while nobody drives it."""

    def build(self):                                  # what it is made of
        self.relay, self.switch, self.catch = Relay(), Npn(), Signal4148()
        self.join(self.rail, self.relay["COIL+"], self.catch["K"])
        self.join(self.relay["COIL-"], self.switch["C"], self.catch["A"])
        ...

    def needs(self):                                  # what must be true, in numbers and on the board
        return [that("the coil gets", self.supply - volts(0.1, 0.3), volts(11.3, 20)),
                way(self.catch["K"], self.relay["COIL+"], 9, "a small loop of coil and flyback diode")]

class Relay(Part):
    coil, pulls_in = ohms(1029, tol=0.1), volts(9.0, 11.3)

    def spice(self, n):                               # how it behaves
        ...
```

(Shortened from `experiments/blocks`.) From one tree of such objects come:

| | Needs | Finds |
|---|---|---|
| The board | placer, router | what Leiterbahn finds today |
| Numbers: voltage, current, tolerance, heat | nothing, in milliseconds | wrong values and wrong parts, before any layout |
| Simulation | ngspice, under a second here | wrong behaviour |

## The trial: probe-wink as classes

| | Result |
|---|---|
| Same board as `examples/probe-wink`? | Yes: the same 53 parts (the fiducials are left out), 29 nets and 45 rules. The finished layout passes when held against the rules of the classes |
| Numbers | 18 claims met. One is not met by the circuit alone: a hot relay needs 11.3 V, and the rail may be at 7.6 V. That is the case the firmware guards, and the report says so |
| Behaviour | Met: 3.3 V comes up and holds a radio burst; the relay crosses the lines; a live line is seen, and a 100 V burst leaves the gate below 20 V |
| "Give me 5 V" | Refused: the radio module takes 3.0 to 3.6 V, the converter would give 4.86 to 5.24 V |
| Linear regulator instead of the converter, one word changed | Refused: 1.6 to 4.3 W of heat, 1.2 W allowed |
| Flyback diode forgotten | Numbers pass. The simulation fails: far more than the transistor's 80 V |

The last line is why numbers and simulation are both needed.

**What the trial does not show.** The models are simple ones of ours, not the makers'. The converter is averaged and does not
switch. The relay's inductance is a guess. A passing simulation says that the circuit does what the models say, no more. And
it was written with the finished board at hand, so it does not show that an AI designs better this way.

## Python, another language, or our own

| | For | Against |
|---|---|---|
| **Python** | AI models write it well. Everything we have is in it. Notebooks, numpy and ngspice are next to it | Units are checked when it runs, not in the editor. Nothing stops a class from doing something unrelated |
| TypeScript | Checked in the editor | tscircuit is there already, with a head start |
| **Rust**, the close second | Its traits fit best of all: a wrong unit or a missing footprint does not compile. The router is in it, and probe-wink's firmware, which can be held against the board in the same program | Longer to write and harder to read. AI models do somewhat worse in it. Values, currents and wrong pins still only show when it runs, as in Python |
| C# | Good classes and interfaces | Little for electronics around it, and a second stack for us |
| Our own | Units, ranges and joining as part of the grammar, best errors | Parser, editor support, debugger, packages and manual, all before the first resistor. No model has ever seen it |

Compile time is no argument against Rust. In a small trial, changing a resistor and running again took 0.13 s, and 0.33 s with
6,400 lines of blocks around it. The Python trial takes 0.19 s for probe-wink. A design also runs in full each time, so what
Rust finds when compiling, Python finds a moment later, as long as the core checks for it.

What others did:

- **[Polymorphic Blocks](https://github.com/BerkeleyHCI/PolymorphicBlocks)** (Berkeley, BSD) is closest to this idea: Python classes,
  abstract parts, swapping one for another, voltage checks. Its layouts are made in KiCad.
- **JITX** had a language of its own, [Stanza](https://www10.edacafe.com/blogs/whatwouldjoedo/2024/06/25/innovating-pcb-design-an-interview-with-duncan-haldane-ceo-of-jitx).
  Its [Python version](https://pypi.org/project/jitx/) appeared in October 2025; a [company profile](https://yespress.io/jitx)
  gives AI as the reason. I found no statement by JITX itself.
- **[Zener](https://github.com/diodeinc/pcb)** is based on Starlark, a small Python.
- **[atopile](https://github.com/atopile/atopile)** has its own language and is the best argument for one.

The part of a language that matters here is not the syntax. It is what a design *means*: ports, ranges, promises. That is
the open JSON model, and it should grow with this. If Python turns out to be the limit, another way of writing can be put on
the same model later. The other way round would be costly.

## Where classes fit, and where not

- **Made of, more than kind of.** A converter *has* a coil. Inheritance is only for "can be used in place of": `Buck` and `Linear`
  are both a `Supply`. Deep family trees of parts would be in the way soon.
- **Methods describe, they do not run.** Current has no direction of call. A resistor is an equation, not a function from
  input to output. So `spice()` returns equations and a solver works on all of them together. A step-by-step method fits
  only digital parts and firmware.
- **Every ability is optional, and its absence is said.** A part without a model counts as *not modelled*, as a rule that cannot
  be checked counts as *not checked* today. Else a green simulation would mean little.

## Why this helps AI

On a benchmark of 300 board-level tasks with real datasheets, the best model
[passed 8 %](https://arxiv.org/abs/2603.18102), and the authors blame a lack of physical intuition. With a checker that points at the
wrong pin, a much smaller model [passed 81 %](https://arxiv.org/abs/2602.00510) of another set. These are two different
benchmarks, so the numbers cannot be compared directly. They point the same way: an AI needs quick, exact answers more than it
needs a new syntax. Classes give it quick checks before the slow one, and tested blocks to build from.

## The hard part

Not the core: that is under 300 lines in the trial. It is **the library of parts**. Every class holds numbers from a datasheet, and a
wrong one is worse than none, because the checks then vouch for it. So each number needs its source (document, page), values
nobody checked have to be marked, and an AI may fill in a class but not approve it.

For one board this is more to write: about 510 lines for parts, circuits and board, against 228 today. It pays off when the
second board uses the same converter.

## The way there

1. **Core into the library**, on top of `Design`, which stays as it is. Numbers with sources. probe-wink's design moves over.
   *Go on if* the same layout still passes, and every number has its page.
2. **A second board** of yours from the same blocks.
   *Go on if* at least half of it is reused without a change. *Otherwise* the blocks are cut wrongly, or the idea does not pay.
3. **Simulation as part of the verdict**: tests beside the board, makers' models where there are any, and "not modelled" in the report.
   *Go on if* it finds mistakes put in on purpose that the numbers miss.
4. **The measurement**: the same tasks for an AI with today's `Design` and with classes.
   *Go on if* clearly more boards come out right.

Later, perhaps: a block brings its proven layout along, and firmware runs against the simulated board.

# Concept: Leiterbahn without KiCad

2026-12-23. [Decided](#decided). [Step 1](#step-1-the-checker-and-the-export-against-kicad) is done, and so are
five parts of step 2: [the pours](#step-2-so-far-the-pours-against-kicad),
[the footprints](#step-2-so-far-the-footprints-against-kicad), [the design](#step-2-so-far-the-design),
[the way from a design to a board](#step-2-so-far-from-design-to-board) and
[probe-wink itself](#step-2-so-far-probe-wink-without-kicad), ready to be ordered. No board made this way has been ordered yet.

How designs could be written as classes, with behaviour, is a proposal of its own: [electronics as classes](language.md).

## The verdict

It makes sense, in a narrower form than "our own electronics-as-code system":

- **Yes: take KiCad out of the build.** We have to move anyway. Everything in `board.py` runs on
  KiCad's `pcbnew` Python module, and KiCad 11 removes it (expected around February 2027).
- **Yes: make layout intent the core.** "This capacitor within 3 mm of that pin, because the
  datasheet says so" is stated once, steers the placer and router, and fails the build when it
  is not met. I found no other tool that does all three.
- **No: do not invent a language or build an editor.** Code to Gerbers without KiCad already
  exists (tscircuit), and so do good languages (Zener, atopile). A copy of either gains nothing.

In one sentence: **the author, human or AI, says what must be true of the board; solvers find the
geometry; an independent checker decides whether it is true.**

## Why now

**The module we build on is going away.** KiCad's documentation says the SWIG bindings
[will be removed in KiCad 11](https://dev-docs.kicad.org/en/apis-and-binding/pcbnew/), and a KiCad
developer wrote that [support has been removed](https://groups.google.com/a/kicad.org/g/devlist/c/26mkQwTpJac)
from the nightly builds. KiCad 11 is
[expected around February 2027](https://forum.kicad.info/t/post-v10-new-features-and-development-news/66611/1).
Its replacement, the IPC API, can run without a window from version 11 on. So there are three ways:
stay on KiCad 10 for good, port about 4,300 lines to the IPC API, or port them to a model of our own.
The third costs more, because we then own pours, checks and export. It is also the only one that
does not leave us waiting for the next such change.

**The evidence on AI agents points the same way.** Two papers from 2026, both evaluated
by their own authors:

| Finding | Consequence for us |
|---|---|
| [RAC](https://arxiv.org/abs/2610.20935), 98 board tasks, nine models: agents that write coordinates pass 23 %, with a Python sandbox to calculate in 21 %. Agents that only state relations and leave geometry to solvers pass 91 %. | The author states relations. Coordinates are the exception. |
| RAC again, in job scheduling: relations handed over directly pass 96 %, relations produced by a program the agent writes pass 60 %, with the same solver behind both. | The source is a declaration, not a script with an order of passes. |
| [PrimePCB](https://arxiv.org/abs/2612.31262): of 127 boards that passed manufacturing DRC, 44 % still failed electrical, mechanical or layout requirements. In 75 % of failed runs the agent reported success. | "DRC clean" is not the goal. The checker must not be written by whoever made the board. |
| PrimePCB again: agents edited locked footprints to silence DRC messages. | A weakened rule or changed footprint has to show up in the result. |

The first two describe a problem of ours. A board script today is a sequence of some fifteen passes
whose order matters, with coordinates in it, and much of `SKILL.md`'s 350 lines explains how not to
get it wrong.

## Who else is there

| | Needs KiCad for | Layout intent |
|---|---|---|
| [tscircuit](https://docs.tscircuit.com/ai.txt) (TypeScript, MIT) | nothing in the core; imports and exports its files | trace length limits, differential pairs and custom check functions. Its docs still list relative constraints as "example coming soon" and `tsci check` as under development |
| [Zener](https://github.com/diodeinc/pcb) (Starlark, MIT) | layout | not found in what I read; Diode [says it wants](https://blog.diode.computer/anthropic-partnership) the language to capture more of it |
| [atopile](https://github.com/atopile/atopile) (own language) | layout | electrical assertions; I did not look further |
| Leiterbahn today | everything except the router and the placer's core | `intent.py`, ties, `path_length`, `coupling`, `min_gap`: there, but spread over the script |

tscircuit is the one to watch. It has more people and a head start, and it could close this gap.
What we have that is hard to copy is the router and placer, and the list of real mistakes in the
skills. Each of those mistakes is a check waiting to be written.

## How it would look

The sketch this began with. What was built is [further down](#step-2-so-far-the-design):

```python
from leiterbahn import Design, near, gap, length, mm

d = Design("sensor", size=(26, 20), layers=2, fab="jlcpcb-2layer")

ldo = d.part("U1", "AP2112K-3.3")
mcu = d.part("U2", "STM32G030F6P6")
c3  = d.part("C3", "100nF 0402")
d.net("3V3", ldo["VOUT"], mcu["VDD"], c3[1], amps=0.3)
d.net("GND", ldo["GND"], mcu["VSS"], c3[2], pour="all")

d.require(near(c3[1], mcu["VDD"], mm(3)), why="STM32G030 datasheet, power supply scheme")
d.require(length("NRST", max=mm(15)),     why="reset picks up noise")
```

There are no coordinates, no passes and no order. `leiterbahn build` does the rest. A position can
still be fixed (`d.fix("J1", x=2, y=5)`), because connectors and housings demand it.

### The parts

```
design.py ──> design.json ──> place ──> route ──> pour ──> layout.json ──> check ──> fab files
 intent        the model      └──────── solvers ───────┘    the result       │        KiCad export
                  └──────────────── requirements ────────────────────────────┘
```

1. **`design.json`, the model.** Parts, pins, nets, stackup, fab rules and requirements, with a
   published schema. Python is one way to write it. An agent may also write it directly.
2. **`layout.json`, the result.** Positions and copper. It is committed like a lock file, so a small
   change to the design moves only what it has to and shows as a small diff.
3. **Requirements.** Each has a kind, a limit and a reason, and is used three times: as a pull in the
   placer, as a weight or role in the router, and as a check on the finished copper. First kinds:
   `near`, `length`, `gap` (isolation), `apart` (quiet and noisy nets), `loop` (area), `side`,
   `edge`, `width`.
4. **The checker.** It sees the finished geometry and the requirements, never how the geometry was
   made, and shares no code with the solvers. A requirement it cannot check is reported as *not
   checked* and never passes silently.
5. **The library.** KiCad's symbols and footprints are read as plain data, without KiCad, and copied
   into the project per part. We do not ship them: KiCad's
   [licence](https://www.kicad.org/libraries/license/) puts redistributed collections under
   CC-BY-SA.

### What makes it ready for AI

- **Errors an agent can act on.** Not "clearance violation at 121.3, 108.7" but: *C3.1 is 5.9 mm from
  U2.4, limit 3.0, reason "VDD decoupling"; in the way: R1*. As JSON and as an image of the spot.
- **One command, one verdict.** Every requirement is met, failed or not checked. An agent cannot
  mistake its own opinion for the result.
- **Loosening is visible.** Each build compares limits, fab rules and footprints with the last good
  build and lists what became weaker. A person approves that list.
- **Conflicts have names.** When requirements exclude each other, the build names them and does not
  simply return a poor board.

## What we have and what is missing

| Piece | State |
|---|---|
| Router, placer core | There: about 4,900 lines of Rust that know nothing of KiCad; they take JSON |
| Reading KiCad files | There: boards, footprints and symbols (`kicad/read.py`) |
| Intent from pin names, plane geometry, schematic drawing | There, without `pcbnew` |
| Placer front end, finishing passes, layout checks | There, but tied to `pcbnew`: `board`, `finish`, `place`, `negotiate`, `geometry`, about 4,300 lines |
| Design model, requirements | There (`design.py`, `verdict.py`) |
| From design to checked board | There (`build.py`, `place.py`, `route.py`): one command, two or more layers, planes. Without coupled pairs |
| Gerber, drill, mask, paste and silkscreen output | There (`gerber.py`, `silk.py`) |
| Parts list, placement file, assembly drawing | There (`assembly.py`), in the columns JLCPCB reads |
| Pours with thermal reliefs | There (`pour.py`), without hatched ones |
| Independent checker | There: geometry (`check.py`), requirements and nets (`verdict.py`) |
| 3D for the housing | New, later |

## What was tried

This container has no KiCad, so it was a fair test. A script of about 150 lines described a small
two-layer board as data (regulator, 20-pin microcontroller, connectors; 11 parts, 14 nets) and called
our existing placer and router. It then poured ground, checked the copper and wrote Gerbers.

- Placed, routed, checked and exported in under half a second, with no open net and no clearance
  error.
- An unrelated library (`gerbonara`) read the copper Gerbers back. They matched the checked geometry
  to within 0.03 mm.
- The four `near` requirements steered the placer, and all were met. With the same requirements kept
  from the placer, two failed: the regulator's output capacitor at 5.5 mm and the
  microcontroller's supply capacitor at 5.9 mm, limit 3 mm. **Both boards were clean by every
  ordinary rule.** That is the case for this concept in one example.
- In the first run the checker rejected the board because a connector hung over the edge: a mistake in
  the input.

It does not prove the hard parts. The board was easy, the footprints were typed in and not verified,
the pour had no thermal reliefs, and nothing was compared with KiCad's DRC.

## Step 1: the checker and the export against KiCad

The question was whether we can judge and export a board as well as KiCad 10.0.9 does. Twenty finished
boards: probe-wink and 19 of KiCad's demo boards, from 0 to 4,900 holes. Findings were matched object by
object, files by area after reading both back with `gerbonara`.

**The checker**

| Boards | KiCad's findings also found | Missed | Only ours |
|---|---|---|---|
| 18 as they are | 511 | 0 | 57 |
| the 2 largest, without their custom rules | 648 | 0 | 0 |
| 80 copies of ten boards with 30 defects put into each | 8,761 | 1 | 10 |
| 30 more copies, after the corrections made in step 2 | 3,391 | 0 | 1 |

- KiCad's findings of two kinds count as found where ours has another word: two pads on one spot are "no ring
  round the hole" there and "two holes in one place" here (2 per copy of one board).
- The one missed is a gap less than 0.001 mm short of its limit, from before a correction made in step 2:
  gaps between tracks and vias are now measured exactly, and found from 0.0006 mm on.
- 45 of the 57 lie outside the outline of an unfinished board, where KiCad does not look.
- The other 12 are a defect KiCad does not see: on the CM5 demo board the inner planes run straight
  across four unplated holes, in KiCad's own Gerbers too. The pads name only the outer layers.
- The ten: copper in a drilled hole where the hole rule is 0, connector pads over the edge, and one
  arc that KiCad does not report; worked out by hand it is 0.141 mm away, with a limit of 0.15.
- The first comparison was not this good. It showed about a dozen mistakes in the checker, now
  corrected. The last of them, a rounding of 0.0005 mm in rings, came up in 30 copies made after the rest
  was settled.

**The fab files** (18 boards). Holes, edges, mask and paste are the same, and so is all copper but
one kind: text on copper, on six boards (and text in the mask on a seventh). It is missing from ours, and
the reader says so. With the text taken out of the boards, no difference wider than 0.008 mm is left.

**What this does not show**

- Custom rules (`.kicad_dru`) are not read, only reported as unread. With them, 357 of KiCad's findings on
  one large board are missing from ours, and ours has 1,278 on the other that its rules allow.
- KiCad stops at 199 findings of a kind. 211 of ours on one board and 657 on another lie beyond that and were
  not compared.
- Unconnected nets were compared by number, not pair by pair.
- Not checked at all, and named in every report: silkscreen, bridges in the solder mask, thermal spokes,
  narrow necks. KiCad checks them.
- The broken boards were loaded and saved by KiCad once before the comparison, because its DRC first
  gives a track the net of the pad it touches. Without that, 74 findings in 30 copies did not match; each
  names an object that our checker also has a finding for.
- The Gerbers of the two largest boards were not compared as a whole, and no board has been made from our
  files. Step 2 found that rings of vias were missing there, a mistake in the reader. Corrected, all 47,448
  rings are on the layers where KiCad's files have them.

To repeat it: `scripts/against_kicad.py`, `scripts/gerbers_against_kicad.py`, `scripts/break_board.py`.

## Step 2 so far: the pours against KiCad

`leiterbahn.pour` fills the pours of a board by a method of its own. The question was whether its copper is as
good as KiCad's. So KiCad's DRC judged the same boards twice: with its own pours, and with ours in their place.

| Boards | Clearance faults at pours, KiCad's / ours | Open connections, KiCad's / ours |
|---|---|---|
| 16 boards | 0 / 0 | 148 / 148 (all on one that is not routed) |
| the 2 largest (97 and 122 pours), without their custom rules | 196 / 0 | 0 / 0 |
| 54 variants of nine boards, settings of pours and pads drawn at random | 1 / 0 | 1,244 / 1,243 |

- The 196 are not KiCad's mistake: those pours were filled under the custom rules taken out for the test.
- Left out of the first column: 38 faults beside text on copper, 8 on the 16 boards and 30 on the
  variants. We do not read such text, so the pour runs into it. The reader says so.
- Of 523 layers in the variants, 17 differ by more than 1 % in area. The ones looked into were necks of
  exactly the least width, which one of the two fills and the other does not, and copper that two overlapping
  pours of one net share out differently.
- KiCad lists more narrow necks on ours (5 on one of the largest boards, where its own pours have none, and
  1 on RoyalBlue54L). Measured with the pads and tracks of the net, no neck on RoyalBlue54L is too narrow;
  on the large board I found none in the inner layers, and two spots beside pads on the back.
- Filling takes 0.1 to 12 s on the 16 boards, and about 40 s on the two largest.

Not done: hatched pours (reported as unread), text on copper, custom rules. Our checker does not look at
spokes and necks yet, so for these KiCad's word is the only one we have.

To repeat it: `scripts/pours_against_kicad.py`.

## Step 2 so far: the footprints against KiCad

A footprint is read from KiCad's library file once, and kept in the project as JSON with the name and checksum of
its source (`kicad.read.take`). The library can change or vanish after that without changing the board.

The test: KiCad 10.0.9 put all 15,472 footprints of its library on 16 boards, each at a random place, turn and side.
We read each from its library file, wrote it as JSON, read that back and placed it the same way.

- 15,469 are the same in copper, holes, openings in mask and paste, courtyard, rule areas, and what their pads ask of
  pours. The 3 others ask for the rings of pads to be taken off inner layers where nothing joins them. We leave
  them on and say so. One of the 15,469 has a courtyard whose ends miss each other by 0.01 mm. It agrees only since a
  later change to which of the two ends counts, and that may be chance.
- The files for the fab, held against KiCad's own of these boards: all four copper layers, mask, paste and all
  128,847 holes agree, with no difference wider than 0.008 mm. For this, text on copper was moved off it.
- 67 of the library's files hold something we do not read or do, and say so: 63 are graphics with text on copper, one
  has a line on the Margin layer, and 3 are those with the rings.
- The test found mistakes of ours, now corrected. "No copper" got lost in the JSON, and openings for paste
  came back as copper. Courtyards lost steps of 0.02 mm. Two were in the reader and the export since step 1:
  corners of paste openings came out slightly too round where the margin is a ratio, and an open line of the board's edge
  was dropped in silence. It is reported now. None of the 20 boards of step 1 is affected by either.

**Against the datasheet.** `footprint.fits` lays the leads of a package, by its dimensions in the datasheet, on the
pads of their number. Ten common packages lie on their footprints from KiCad's library
(their dimensions were typed from memory, not read off datasheets). A narrow SO-8 on the
wide footprint, mirrored numbers and two swapped pins are found. It has a limit: the leads of a TSSOP-20 also lie on
the pads of the larger SSOP-20, so it finds nothing there; the 1.25 mm of copper beyond the leads that it
reports is the only sign. And the dimensions have to be typed in correctly.

Not done: silkscreen is kept but was not compared. 3D models are not read.

To repeat it: `scripts/footprints_against_kicad.py`.

## Step 2 so far: the design

```python
d = Design("sensor", size=(26, 20), clearance=0.15, track=0.2, via=(0.6, 0.3), limits=LIMITS, libraries=KICAD)
ldo = d.part("U1", "Regulator_Linear:AP2112K-3.3")
mcu = d.part("U2", "MCU_ST_STM32G0:STM32G030F6Px")
c3 = d.part("C3", "Device:C", "Capacitor_SMD:C_0402_1005Metric", "100n")
d.net("3V3", ldo["VOUT"], mcu["VDD"], c3[1], track=0.4)
d.fill("GND")
d.require(near(c3[1], mcu["VDD"], 3), why="STM32G030 datasheet, power supply scheme")
d.save("design.json")
```

`design.json` holds all of it, and an agent may write it without Python: the schema is `docs/design.schema.json`.
Symbols and footprints are copied into the project the first time they are used. A design with problems is not saved,
and all its problems are named at once: pads in two nets or in none, unknown names with the nearest known one,
widths below the manufacturer's limits, requirements without a reason.

`design.judge(model, layout)` gives one verdict on a finished board: *failed*, *open* (something was not checked)
or *passed*. It asks three things: are the requirements met, has the board the parts, nets and rules of the design,
and does it keep the ordinary rules?

**Can the model hold real boards?** The 20 boards of step 1 were taken into designs, written as JSON, read back, and put
together again from that alone.

- All 20 have the same pads on the same nets, holes, openings of parts, courtyards, rule areas, pours and edge
  again. The rules are the same on 19; the last has no project file to take them from.
- What a design does not hold is listed for each board: drawings on copper that belong to no part, text on copper or
  mask, hatched pours, custom rules. Parts without a name or with one name for several get names of their own.
- To see that the comparison notices anything: of 800 changed designs of four boards (two pads swapped, a pad
  left out, a stricter rule and so on) none agreed with its board. Of 167 changes made before the board was put
  together (a part moved by 0.01 mm, a pad 0.01 mm wider), 5 were not seen. All five moved a point of the edge by
  0.01 mm along the edge, which leaves the board as it was.

**The pins.** KiCad was given a schematic with all 22,937 symbols of its library, and its netlist says how it understands
them. 22,923 have the same pins, names and types here. The other 14 contradict themselves: two meanings for one
pin. KiCad takes one of them without a word, we refuse the symbol.

**What this does not show**

- The requirements were tested on small boards made for it, not on real ones with known faults.
- `near` measures from the middle of a pad to the middle of the other, not along the track. `length` does not
  answer where a pour joins the net. Loops, currents and which nets are quiet or noisy cannot be stated yet, except as
  `other`, which stays open until a person has looked.
- Whether two outputs drive one net is not checked, though the types of the pins are there.

To repeat it: `scripts/design_against_kicad.py`, `scripts/symbols_against_kicad.py`.

## Step 2 so far: from design to board

```
python -m leiterbahn build design.py
```

This places the parts, routes, fills the pours, judges, and writes `layout.json`, `verdict.json` and, only when
nothing is wrong, the files for the fab. The exit code is 0 for *passed*, 1 for *failed*, 2 for *open* and 3 for a
design that has problems itself. `python -m leiterbahn check` judges a `layout.json` that is there.

- **Requirements steer.** `near` pulls two pads together, and harder in the next try where that was not enough. `edge`
  keeps a part in a strip along the edge, `side` on its side. `length` lets a net go first, `width` sets the least it
  gets, and a `gap` holds for tracks, pours and the checker alike.
- **The verdict decides.** Placements are made and routed four at a time, twelve at most, until one has nothing
  wrong. If parts do not fit, that is said and nothing is routed.
- **Planes stay whole where that is enough.** Otherwise tracks may use inner layers too, except one plane for each
  net, and may be narrower where they find no way. What became narrower is listed.
- **A small change stays small.** `layout.json` is the starting point of the next build. On probe-wink, moving one part
  left 103 of 107 tracks as they were, adding a part left all of them, and either took about 3 s.

**Real boards, routed anew.** The parts of finished boards stayed where they were, all tracks and vias were thrown away,
and the build laid them again. KiCad 10.0.9 then loaded the same tracks, filled its own pours and ran its DRC.

| Boards | Parts | Nets routed | Left open | Tracks and vias, against the original | Time each |
|---|---|---|---|---|---|
| 9 with two layers | 15 to 114 | 385 | 0 | track 0.64 to 1.08 times as long | 1 s to 4 min |
| 3 with four, six and eight layers | 71 to 210 | 278 | 0 | track 0.83 to 0.92 times as long, 0.65 to 0.95 times the vias | 1.3 to 3.5 min |
| 1 more with four layers | 160 | 209 | 0 | track 0.91 times as long, 2.1 times the vias | 9 min |

- KiCad found nothing unconnected on any of the 13. Our checker found no fault of a track or via, only ones
  between the parts as the original has them. KiCad also found these:
  - tracks across text and drawings on copper or in the mask that belong to no part (28 on five boards). A design does
    not hold these, and `adopt()` lists them as left out. A design made here has none.
  - pads that hang in a pour by fewer than two spokes (13 on two boards) and one narrow neck in a pour. Our checker does not
    look at either and says so in every verdict.
  - pieces of pours that reach no pad (21 on two boards), where the original had vias to hold them. Our checker names 20.
- Track widths and via sizes were those that the original mostly uses. Limits that a file gives as 0 were set to usual ones.
- The last board showed a mistake of ours, since corrected: widths were rounded to 0.0001 mm, and 48 tracks came out that
  much below the limit. Our checker had found all of them.
- Of the other 7 boards of step 1, two have no outline, one has nothing to route, one is unfinished with parts outside its
  edge, and two were left out for their size (over 60 MB). **One, a graphics card with four layers, was stopped
  without a result** after 5 minutes. A board like it is about where the router ends today.

Two boards were also placed by the build, with only connectors, test points and the like held fast (and
the radio module that hangs over the edge of probe-wink): probe-wink (56
parts, 12 s) and a valve amplifier (15 parts, 2 s). Both passed here, and KiCad's DRC had nothing but remarks on silkscreen
and its library. A third, StickHub, cannot be placed this way: on the original 45 pairs of courtyards overlap, and the build
does not allow that.

**What this does not show**

- None of these boards has been made. That is what probe-wink is for.
- A good placement needs requirements. The probe-wink placed here passes, and its converter's input capacitor is far from
  the converter, because the board it was taken from states no requirement. Nothing guesses them yet.
- Pairs are routed as two single nets. The build says so for each.
- One via size for the whole board steers the router (the largest one asked for).

To repeat it: `scripts/build_against_kicad.py`.

## Step 2 so far: probe-wink without KiCad

[`examples/probe-wink/design.py`](../examples/probe-wink/design.py) is the board of
[probe-wink](https://github.com/dwzg/probe-wink) as a design: 56 parts, 29 nets and 45 requirements, each with its reason.
Only the radio module, the solder pads of the lead and three fiducials have coordinates. The rest was placed and routed by
`python -m leiterbahn build`, in about 40 s. The board it is held against is revision C, which was placed and routed by hand.

| | Revision C, by hand in KiCad | This one |
|---|---|---|
| Nets between the pads | 29 | the same |
| Parts list and parts to be placed by machine | 26 lines, 45 parts | the same numbers |
| 16 ways in copper with a limit (converter, module supply, EN, BOOT) | met | met, same limits |
| Tracks narrower than their net should have | none | 2 short pieces to one pull-up resistor (0.25 mm, not 0.4) |
| No other net in the converter's loop, whole ground under it | met | met |
| Places for the 7 fingers of the housing's lid | 7 | 7 |

KiCad 10.0.9 finds nothing unconnected on it and no violation but remarks on the print of its own library, which is not
the print we make. Building again gives the same files, byte for byte.

What it took:

- **Two more kinds of requirements.** With distances between pads alone (`near`) everything was met, and the converter's
  switch node went through a via and across the back. `path` limits the way in the copper itself, with the number of vias.
  `clear` keeps an area free of all but some nets. The router lays what they ask for first.
- **The placer had to know about crossings.** Two short ways that cross cannot both stay on one layer. Without this rule
  none of 8 placements passed. With it, and pads pulled closer than the limit says, 3 of 8 do, and the build tries until it has one.
- **Vias that join the ground of both sides** (`Fill.stitch`), set last and set anew in each build.
- **Print** in letters of our own, as KiCad's have a licence that does not fit here. References are printed where there is room
  and where they cannot be taken for a neighbour's; 14 of 45 are not, and the assembly drawing has them all.
- **A mistake of ours, since corrected.** Parts of one library footprint shared the identities of their pads. The router could
  take two pads for joined that were not, and the checker could have missed a short between them. It was in 0.46.0.
  KiCad had found nothing unconnected on the boards of the section above.

**What this does not show**

- That the board works. It has not been ordered.
- That nobody has to look at it. The requirements say what revision C's notes and the datasheets say, and no more.
- Whether JLCPCB takes the 12 holes of 0.2 mm under the radio module without a surcharge. They come with KiCad's footprint, and
  revision C has them too.

## Risks

1. **Our checker passes a bad board.** This is the serious one: KiCad's DRC has years of users behind
   it. So KiCad stays on as a *test oracle*. We export `.kicad_pcb`, run `kicad-cli pcb drc` in our
   own tests, and explain every difference. Users never need it.
2. **Wrong footprints.** The mistake that costs a whole order. Imported footprints keep their source,
   and generated ones are checked against the datasheet's dimensions.
3. **Scope.** This is an EDA core with one maintainer. Not planned: an editor, simulation, a parts
   shop, RF and high-speed design beyond length and gap.
4. **No more dragging parts by hand.** The KiCad export is for looking and for leaving. Changes made
   there do not come back.

## The way there

Each step ends with a test that can stop the project. The riskiest comes first.

1. **Checker and export, on boards that exist** (done). Read finished KiCad boards into the model, check
   them, write Gerbers, and compare both with KiCad.
   *Go on if* every difference on probe-wink and a set of open boards is explained.
   *Otherwise* stop, and port to KiCad's IPC API.
2. **One board without KiCad.** Model, library import, pours, the existing solvers and the files to order it (all done).
   *Go on if* probe-wink, rebuilt this way, is ordered, assembled and works.
3. **Requirements all the way through.** The rules in the skills become requirement kinds and checks.
   *Go on if* the `layout-reviewer` agent finds nothing on a board that a requirement should have
   caught.
4. **Agents.** Error format, images, the list of loosened rules. Measure the same design tasks with
   the old skill and with the new system.
   *Go on if* clearly more boards come out right, with less effort.

Until step 2 is done, `leiterbahn.kicad` stays as it is, on KiCad 10. Existing projects pin a commit
and notice nothing.

## Decided

On 2026-12-22, as recommended:

1. **KiCad stays as an optional export and as test oracle.** Without it there is nothing to test the
   checker against.
2. **Python that only declares, over an open JSON model.** No language of our own. Models know Python, and
   it needs no compiler, editor support or manual.
3. **A tool for our own boards until step 3**, not a product. For a product, tscircuit's head start weighs
   much more, and contributing the router there would be worth a thought.

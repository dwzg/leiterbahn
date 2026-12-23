# probe-wink, as a design

The board of [probe-wink](https://github.com/dwzg/probe-wink) without KiCad: `design.py` says what it has to be, and

```
python -m leiterbahn build design.py
```

places, routes and checks it. `design.json` is the same design as data, `layout.json` what the build made of it, and
`verdict.json` what the checker says. The files to order it go to `fab/`, which is not committed.
How it compares with revision C, which was laid out by hand, is in
[docs/concept.md](../../docs/concept.md#step-2-so-far-probe-wink-without-kicad).

**It has not been made yet.** The print on it says "rev D" to tell it from revision C.

## Ordering

| File in `fab/` | For |
|---|---|
| `probe-wink-gerbers.zip` | the board |
| `probe-wink-bom.csv`, `probe-wink-placement.csv` | assembly, front side only |
| `probe-wink-assembly-front.svg`, `-back.svg` | finding the parts: 14 references had no room on the board |

Look at these before paying:

- **Every part in the placement preview**, above all pin 1 of U1, Q1 to Q3 and K1. Their turns are corrected in the design by
  what revision C needed.
- **The 12 holes of 0.2 mm under U2.** They belong to the module's footprint and may cost extra. Revision C has them too.
- **Stock.** The numbers in the parts list were in stock on 2026-11-01.

The six wires of J1 are soldered by hand. J2, JP1 and the test points are bare pads.

## Licence

The circuit and the requirements come from probe-wink and are under CERN-OHL-P-2.0. The symbols and footprints in `parts/` were
converted from KiCad's libraries (CC-BY-SA 4.0 with KiCad's exception for designs), but for the pads of J2, which are
probe-wink's own.

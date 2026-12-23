#!/usr/bin/env python3
"""Do the pins we read from KiCad's symbols agree with what KiCad makes of them?

    python3 scripts/symbols_against_kicad.py make    folder library.kicad_sym ...
    (cd folder && for f in *.kicad_sch; do kicad-cli sch export netlist --format kicadsexpr -o $f.net $f; done)
    python3 scripts/symbols_against_kicad.py compare folder library.kicad_sym ...

`make` puts every symbol of a library into one schematic. KiCad's netlist of it names the pins of each: number, name
and type. `compare` holds them against kicad.read.symbol(). The largest libraries take half a minute each, so give
them to several processes.
"""
import os
import sys
import uuid

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from leiterbahn.kicad.read import symbol  # noqa: E402
from leiterbahn.kicad.schematic import SymbolLib  # noqa: E402
from leiterbahn.kicad.sexp import dump, find, find1, parse  # noqa: E402

SCHEMATIC = ('(kicad_sch (version 20250114) (generator "eeschema") (uuid "%s") (paper "A0") (lib_symbols %s) %s '
             '(sheet_instances (path "/" (page "1"))))')
PLACED = ('(symbol (lib_id "%s:%s") (at %d 0 0) (unit 1) (in_bom yes) (on_board yes) (dnp no) (uuid "%s") '
          '(property "Reference" "X%d" (at 0 0 0)) (instances (project "" (path "/%s" (reference "X%d") (unit 1)))))')


def make(folder, path):
    folder_, file = os.path.split(path)
    library, sheet = file[:-len(".kicad_sym")], uuid.uuid4()
    lib = SymbolLib(folder_)
    with open(path, encoding="utf-8") as f:
        names = [str(s[1]) for s in find(parse(f.read()), "symbol")]
    if names:
        with open(os.path.join(folder, library + ".kicad_sch"), "w", encoding="utf-8") as f:
            f.write(SCHEMATIC % (sheet, "\n".join(dump(lib.flat("%s:%s" % (library, n)), 2) for n in names),
                                 "\n".join(PLACED % (library, n, 50 * k, uuid.uuid4(), k + 1, sheet, k + 1)
                                           for k, n in enumerate(names))))


def compare(folder, path):
    """(symbols, pins, [what differs])"""
    folder_, file = os.path.split(path)
    library = file[:-len(".kicad_sym")]
    net = os.path.join(folder, library + ".kicad_sch.net")
    with open(path, encoding="utf-8") as f:
        names = {str(s[1]) for s in find(parse(f.read()), "symbol")}
    if not names:
        return 0, 0, []
    with open(net, encoding="utf-8") as f:
        root = parse(f.read())
    count, bad = 0, []
    for part in find(find1(root, "libparts") or [], "libpart"):
        name, theirs = str(find1(part, "part")[1]), {}
        names.discard(name)
        for pin in find(find1(part, "pins") or [], "pin"):
            number, called, type_ = (str((find1(pin, k) or ["", ""])[1]) if len(find1(pin, k) or []) > 1 else ""
                                     for k in ("num", "name", "type"))
            theirs.setdefault(number, set()).add((called, type_))
        try:
            ours = {n: {what} for n, what in symbol("%s:%s" % (library, name), [folder_]).pins.items()}
        except ValueError as e:
            if any(len(v) > 1 for v in theirs.values()):
                bad.append("refused, KiCad sees two pins too: %s" % e)
            else:
                bad.append("REFUSED, KiCad does not: %s" % e)
            continue
        count += len(ours)
        away = [(n, ours.get(n), theirs.get(n)) for n in sorted({*ours, *theirs}) if ours.get(n) != theirs.get(n)]
        if away:
            bad.append("DIFFERS: %s: %d pins, such as %s" % (name, len(away), away[:2]))
    return len(find(find1(root, "libparts") or [], "libpart")), count, bad + ["KICAD HAS NO %s" % n for n in names]


def main(what, folder, *paths):
    symbols = pins = 0
    for path in paths:
        if what == "make":
            make(folder, path)
        else:
            n, k, bad = compare(folder, path)
            symbols, pins = symbols + n, pins + k
            for text in bad:
                print("  %s: %s" % (os.path.basename(path), text))
    if what == "compare":
        print("%d symbols, %d pins compared" % (symbols, pins))


if __name__ == "__main__":
    main(*sys.argv[1:])

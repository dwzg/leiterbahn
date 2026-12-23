"""python -m leiterbahn build design.py: from a design to a checked board and its files for the fab."""
import argparse
import os
import runpy
import sys

STATES = {"passed": 0, "failed": 1, "open": 2}


def _load(path):
    """(model, folder of the footprints) from a design.json, or from a Python file that makes one Design."""
    from . import design
    if not path.endswith(".py"):
        return design.load(path), os.path.join(os.path.dirname(os.path.abspath(path)), "parts", "footprints")
    here = os.getcwd()
    sys.path.insert(0, os.path.dirname(os.path.abspath(path)))
    os.chdir(os.path.dirname(os.path.abspath(path)))                    # (a design names its folders from where it is)
    try:
        made = {id(v): v for v in runpy.run_path(os.path.basename(path)).values() if isinstance(v, design.Design)}
        if len(made) != 1:
            raise ValueError("%s makes %d designs, one is needed" % (path, len(made)))
        d, = made.values()
        return d.model, os.path.abspath(d.footprints)
    finally:
        os.chdir(here)
        sys.path.pop(0)


def main(args=None):
    parser = argparse.ArgumentParser(prog="leiterbahn", description=__doc__)
    sub = parser.add_subparsers(dest="what", required=True)
    b = sub.add_parser("build", help="place, route, pour, judge, write; exit code 0: passed, 1: failed, 2: something "
                       "was not checked, 3: the design itself has problems")
    b.add_argument("design", help="design.json, or a Python file that makes a Design")
    b.add_argument("--out", help="where layout.json, verdict.json and fab/ go (beside the design)")
    b.add_argument("--anew", action="store_true", help="do not begin from the layout.json that is there")
    b.add_argument("--seeds", type=int, default=4, help="placements to make (4)")
    b.add_argument("--tries", type=int, default=4, help="placements to route at most (4)")
    c = sub.add_parser("check", help="judge the layout.json that is there, and change nothing")
    c.add_argument("design")
    c.add_argument("--out", help="where layout.json is (beside the design)")
    a = parser.parse_args(args)

    from . import build, design, result
    out = a.out or os.path.dirname(os.path.abspath(a.design))
    try:
        model, folder = _load(a.design)
        wrong = design.problems(model, folder)
        if wrong:
            raise ValueError("%d problems:\n%s" % (len(wrong), "\n".join(wrong)))
        path = os.path.join(out, "layout.json")
        if a.what == "check":
            verdict = design.judge(model, result.draw(model, folder, result.load(path)))
            print(verdict)
            return STATES[verdict.state]
        before = result.load(path) if os.path.exists(path) and not a.anew else None
    except (ValueError, LookupError, OSError) as e:
        print(e, file=sys.stderr)
        return 3
    os.makedirs(out, exist_ok=True)
    design.save(model, os.path.join(out, "design.json"))
    built = build.build(model, folder, before, seeds=a.seeds, tries=a.tries, say=lambda t: print(t, file=sys.stderr))
    files = build.write(built, out)
    print(built.verdict)
    for note in built.notes:
        print("note: " + note)
    print("%d files for the fab in %s" % (len(files), os.path.join(out, "fab")) if files else
          "no files for the fab: something is wrong with the board")
    return STATES[built.verdict.state]


if __name__ == "__main__":
    sys.exit(main())

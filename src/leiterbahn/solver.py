"""The program `leiterbahn-route` (router/, Rust): found or built, and run on a problem file.

It knows nothing of KiCad nor of this library: problems and answers are JSON, described in
router/src/problem.rs and router/src/place.rs.
"""
import json
import os
import re
import subprocess
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CRATE = os.path.normpath(os.path.join(HERE, "..", "..", "router"))


def binary():
    """Path of the leiterbahn-route program; built with cargo when it is missing or older than its source."""
    exe = os.environ.get("LEITERBAHN_ROUTE") or os.path.join(CRATE, "target", "release", "leiterbahn-route")
    if os.environ.get("LEITERBAHN_ROUTE"):
        return exe
    code = os.path.join(CRATE, "src")
    src = [os.path.join(CRATE, "Cargo.toml")] + [os.path.join(code, f) for f in os.listdir(code)]
    if not os.path.exists(exe) or os.path.getmtime(exe) < max(os.path.getmtime(f) for f in src):
        done = subprocess.run(["cargo", "build", "--release"], cwd=CRATE, capture_output=True, text=True)
        if done.returncode:
            raise RuntimeError("leiterbahn-route does not build (is cargo installed?):\n" + done.stderr[-2000:])
    return exe


def place(prob, tmp_dir, name="place"):
    """Run `leiterbahn-route place` on a problem (router/src/place.rs); returns its answer."""
    os.makedirs(tmp_dir, exist_ok=True)
    src, out = (os.path.join(tmp_dir, "%s-%s.json" % (name, kind)) for kind in ("problem", "result"))
    with open(src, "w") as f:
        json.dump(prob, f)
    done = subprocess.run([binary(), "place", src, out], capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError("leiterbahn-route place failed: " + done.stderr[-2000:])
    with open(out) as f:
        return dict(json.load(f), log=done.stderr)


def solve(prob, tmp_dir, say=None, race=1):
    """Run leiterbahn-route on a problem; returns its answer (see router/src/problem.rs).

    race: that many runs side by side, each with another seed (a slightly other order of the
    nets), and the answer of the one with the fewest connections open, then the fewest rounds,
    then the lowest seed: its seed is answer["seed"]. A run that has already taken more
    rounds than a clean one that is done is stopped, so the race takes about as long as its
    winner, and the same race gives the same answer every time.
    """
    os.makedirs(tmp_dir, exist_ok=True)
    if race <= 1:
        src, out = os.path.join(tmp_dir, "route-problem.json"), os.path.join(tmp_dir, "route-result.json")
        with open(src, "w") as f:
            json.dump(prob, f)
        done = subprocess.run([binary(), src, out], capture_output=True, text=True)
        if done.returncode:
            raise RuntimeError("leiterbahn-route failed: " + done.stderr[-2000:])
        if say:
            for line in done.stderr.splitlines():
                say(line)
        with open(out) as f:
            return json.load(f)
    exe, runs = binary(), []
    for seed in range(race):
        src, out, log = (os.path.join(tmp_dir, "route-%s-%d.%s" % (kind, seed, ext))
                         for kind, ext in (("problem", "json"), ("result", "json"), ("log", "txt")))
        with open(src, "w") as f:
            json.dump(dict(prob, seed=seed), f)
        with open(log, "w") as f:
            runs.append(dict(seed=seed, out=out, log=log, proc=subprocess.Popen([exe, src, out], stderr=f,
                                                                               stdout=subprocess.DEVNULL)))

    def rounds(run):
        with open(run["log"]) as f:
            found = re.findall(r"^round (\d+):", f.read(), re.M)
        return int(found[-1]) if found else 0
    try:
        while any("key" not in run and not run.get("stopped") for run in runs):
            time.sleep(0.2)
            for run in runs:
                if "key" in run or run.get("stopped") or run["proc"].poll() is None:
                    continue
                if run["proc"].returncode:
                    with open(run["log"]) as f:
                        raise RuntimeError("leiterbahn-route failed: " + f.read()[-2000:])
                with open(run["out"]) as f:
                    run["answer"] = json.load(f)
                run["key"] = (sum(len(net["open"]) for net in run["answer"]["nets"]), run["answer"]["iterations"],
                              run["seed"])
            done = [run["key"] for run in runs if "key" in run]
            if done and min(done)[0] == 0:                 # a clean one: whoever is past its rounds has lost
                for run in runs:
                    if "key" not in run and not run.get("stopped") and rounds(run) > min(done)[1]:
                        run["proc"].kill()
                        run["stopped"] = True
    finally:
        for run in runs:
            if run["proc"].poll() is None:
                run["proc"].kill()
            run["proc"].wait()
    best = min((run for run in runs if "key" in run), key=lambda run: run["key"])
    if say:
        with open(best["log"]) as f:
            for line in f.read().splitlines():
                say(line)
        say("a race of %d: seed %d won (connections open, rounds, seed: %s)"
            % (race, best["seed"], ", ".join(str(run.get("key", "stopped")) for run in runs)))
    return dict(best["answer"], seed=best["seed"])

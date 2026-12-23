"""What the classes find without a layout: by numbers alone, and by simulation. The board as it is, then with mistakes."""
import time

from circuits import Linear
from probe_wink import system

SOURCE = "V%s %s 0 %s"
START = [SOURCE % ("bat", "VBAT_IN", "PWL(0 0 0.1m 12.6)")]
QUIET = ["Vio10 RELAY_DRV 0 0"]


def starts(s):
    """The battery is connected: does 3.3 V come up without overshoot, and hold a transmit burst of the radio?"""
    m = s.simulate([*START, *QUIET, "Iburst p3V3 0 PWL(0 0 12m 0 12.01m 0.28 14m 0.28 14.01m 0)"], 16e-3, dict(
        peak="MAX v(p3V3)", late="AVG v(p3V3) from=10m to=11.9m", dip="MIN v(p3V3) from=12m to=16m"), 5e-6)
    return m, 3.0 < m["dip"] and m["peak"] < 3.6 and abs(m["late"] - 3.29) < 0.07


def swaps(s):
    """The relay is switched on and off: do the lines cross, and does the transistor survive the coil?"""
    m = s.simulate([*START, "Vio10 RELAY_DRV 0 PWL(0 0 15m 0 15.01m 3.3 30m 3.3 30.001m 0)", "Vup HARN_UP 0 12",
                    "Vdn HARN_DOWN 0 0", "Rup RET_UP 0 300", "Rdn RET_DOWN 0 300"], 45e-3, dict(
        up_before="AVG v(RET_UP) from=12m to=14m", up_swapped="AVG v(RET_UP) from=27m to=29m",
        down_swapped="AVG v(RET_DOWN) from=27m to=29m", collector="MAX v(COIL_LO)"), 5e-6)
    return m, m["up_before"] > 11 and m["up_swapped"] < 0.1 and m["down_swapped"] > 11 and m["collector"] < 80


def senses(s):
    """The UP line goes live, and a burst of 100 V comes in on it: does the pin see it, and the gate stay below 20 V?"""
    m = s.simulate([*START, *QUIET, "Vup HARN_UP 0 PWL(0 0 100m 0 100.1m 12 300m 12 300.1m 100 340m 100 340.1m 12)",
                    "Vdn HARN_DOWN 0 0"], 0.5, dict(
        idle="AVG v(SENSE_UP) from=90m to=99m", live="AVG v(SENSE_UP) from=250m to=299m", gate="MAX v(UP_G)"), 2e-4)
    return m, m["idle"] > 3.0 and m["live"] < 0.5 and m["gate"] < 20


def show(what, s, tests=(starts, swaps, senses)):
    print("\n== %s" % what)
    claims = s.claims()
    print("   by numbers: %d met" % sum(c.state == "met" for c in claims))
    for c in claims:
        if c.state != "met":
            print("   %s: %s%s" % (c.state.upper(), c.text, " (%s)" % (c.leans_on or c.why) if c.leans_on or c.why else ""))
    for test in tests:
        t = time.time()
        m, ok = test(s)
        print("   %s: %s: %s (%.1f s)" % ("met" if ok else "FAILED", test.__name__,
                                          ", ".join("%s %.3g" % kv for kv in m.items()), time.time() - t))


if __name__ == "__main__":
    good = system()
    lines, silent = good.circuit()
    print("%d of %d parts say how they behave; silent: %s" % (len(good.parts) - len(silent), len(good.parts), silent or "none"))
    show("the board as it is", good)
    show("a linear regulator in place of the converter: one word changed", system(supply=Linear), ())
    show("5 V asked of the converter", system(vout=5.0), ())
    show("the flyback diode forgotten", system(flyback=False), (swaps,))

"""Circuits as classes. Nothing in here knows of a board; everything can be used on another."""
from blocks import Block, Load, Source, That, Wire, amps, that, volts, watts
from parts import (
    E24,
    M7,
    SMD,
    Capacitor,
    Electrolytic,
    Esp32C3,
    Inductor,
    Led,
    Lmr16006,
    Nmos,
    Npn,
    Part,
    Relay,
    Resistor,
    Schottky,
    Signal4148,
    Tvs,
    Zener12,
)

from leiterbahn.verdict import clear, near, path

TI = "TI LMR16006 datasheet (SNVSA24), 11.1 layout guidelines"
ESP = "Espressif, ESP32-C3 hardware design guidelines, PCB layout"


def way(a, b, most, why, vias=0):
    return (lambda s: path(s.pads(a), s.pads(b), most, vias)), why


def close(a, b, most, why):
    return (lambda s: near(s.pads(a), s.pads(b), most)), why


def free(pads, nets, why, **how):
    return (lambda s: clear([x for p in pads for x in s.pads(p)], [s.net(n) for n in nets], **how)), why


class Divider(Block):
    """A share of a voltage: rt from `top` to `out`, rb from there to ground."""
    rt, rb = 100e3, 100e3

    def build(self):
        self.top, self.out, self.gnd = Wire(), Wire(), Wire()
        self.high, self.low = Resistor(r=self.rt), Resistor(r=self.rb)
        self.join(self.top, self.high[1])
        self.join(self.out, self.high[2], self.low[1])
        self.join(self.gnd, self.low[2])

    @property
    def times(self):
        """What the voltage at `out` is to be multiplied by for that at `top`."""
        return self.high.ohms / self.low.ohms + 1

    @classmethod
    def giving(cls, times, rb):
        """The one from the E24 row that comes nearest."""
        rows = [m * 10 ** e for e in range(6) for m in E24]
        return cls(rt=min(rows, key=lambda r: abs(1 + r / rb - times)), rb=rb)


# ---- supplies
class Supply(Block):
    """INTERFACE: makes `out` volts from what is at vin. What stands in for another has to keep the same promises."""
    out, amps_out, sees = 3.3, 0.35, volts(8, 16)

    def build(self):
        self.vin, self.vout, self.gnd = Load(volts=volts(0, 0), amps=amps(0)), Source(volts=volts(self.out),
                                                                                    amps=amps(0)), Wire()


class Buck(Supply):
    """LMR16006X, 0.7 MHz."""

    def build(self):
        super().build()
        self.ic = Lmr16006()
        self.divider = Divider.giving(self.out / self.ic.feedback.mid, rb=100e3)
        self.sw, self.cb = Wire(), Wire()
        self.cin = Capacitor(value="100n 100V", stands=100, sees=self.sees)
        self.cin2, self.cin3 = (Capacitor(c=2.2e-6, value="2.2u 100V", footprint=SMD["1206C"], stands=100, sees=self.sees)
                                for _ in range(2))
        self.boot, self.enable = Capacitor(value="100n"), Resistor(r=100e3)
        self.diode, self.coil = Schottky(), Inductor(value="22u")
        self.cout, self.cout2 = (Capacitor(c=10e-6, value="10u 25V", stands=25, sees=volts(0, self.out)) for _ in range(2))
        ic, d = self.ic, self.divider
        self.join(self.vin, ic["VIN"], self.cin[1], self.cin2[1], self.cin3[1], self.enable[1])
        self.join(self.enable[2], ic[4])
        self.join(self.sw, ic["SW"], self.boot[2], self.diode["K"], self.coil[1])
        self.join(self.cb, ic["CB"], self.boot[1])
        self.join(self.vout, self.coil[2], self.cout[1], self.cout2[1], d.top)
        self.join(d.out, ic["FB"])
        self.join(self.gnd, ic["GND"], self.diode["A"], d.gnd, *(c[2] for c in (
            self.cin, self.cin2, self.cin3, self.cout, self.cout2)))
        # what it promises follows from its parts, tolerances and all
        self.vout.volts, self.vout.amps = ic.feedback * d.times, amps(ic.gives)
        self.vin.volts = ic.takes
        self.vin.amps = amps(self.out * self.amps_out / 0.8 / self.sees.lo)

    def needs(self):
        ic, d = self.ic, self.divider
        loop = [self.cin[1], self.cin[2], ic["VIN"], ic["SW"], self.diode["K"], self.diode["A"]]
        return [
            way(self.cin[1], ic["VIN"], 3, TI + ": Cin close to VIN"),
            way(self.cin[2], self.diode["A"], 5, TI + ": the loop of Cin, switch and diode is small"),
            way(self.diode["K"], ic["SW"], 4, TI + ": the loop of Cin, switch and diode is small"),
            way(self.coil[1], ic["SW"], 8, TI + ": short switch node"),
            way(self.boot[2], ic["SW"], 3, TI + ": boot capacitor at CB and SW"),
            way(self.boot[1], ic["CB"], 3, TI + ": boot capacitor at CB and SW"),
            way(self.cout[2], self.diode["A"], 5, TI + ": Cout at the junction of L1 and the diode"),
            way(self.cout[1], self.coil[2], 6, TI + ": Cout at the junction of L1 and the diode"),
            way(d.low[1], ic["FB"], 3, "a high-ohmic node beside a switch node: the divider at the FB pin"),
            way(d.high[2], ic["FB"], 4.5, "a high-ohmic node beside a switch node: the divider at the FB pin"),
            way(d.low[2], ic["GND"], 10, "ground between divider and IC is in the output voltage"),
            way(self.cin3[1], self.cin2[1], 5, "bulk ceramics behind the small one"),
            way(self.cin2[1], ic["VIN"], 7, "bulk ceramics behind the small one"),
            close(self.cout2[1], self.cout[1], 3, "the second output capacitor beside the first"),
            free(loop, [self.vin, self.sw, self.cb, self.gnd], TI + ": the loop that switches is no place for other nets"),
            free([self.cin[1], self.cin[2], *(ic[n] for n in range(1, 7)), self.diode["K"], self.diode["A"], self.coil[1],
                  self.coil[2]], [self.gnd], TI + ": whole ground under the converter", layers=["back"])]


class Linear(Supply):
    """A linear regulator in SOT-223 that stands 40 V: the same interface, and far fewer parts."""
    keeps, stands = 0.02, volts(4.5, 40)

    def build(self):
        super().build()
        self.ic = Part(kind="AMS", footprint="Package_TO_SOT_SMD:SOT-223-3_TabPin2", value="3.3 V, 40 V",
                       own={1: "GND", 2: "OUT", 3: "IN"})
        self.cout = Capacitor(c=10e-6, stands=25, sees=volts(0, self.out))
        self.join(self.vin, self.ic["IN"])
        self.join(self.vout, self.ic["OUT"], self.cout[1])
        self.join(self.gnd, self.ic["GND"], self.cout[2])
        self.vout.volts, self.vout.amps = volts(self.out, tol=self.keeps), amps(0.5)
        self.vin.volts, self.vin.amps = self.stands, amps(self.amps_out)

    def needs(self):
        return [that("%s turns into heat" % self.path, (self.sees - self.vout.volts) * amps(self.amps_out), watts(0, 1.2),
                     "SOT-223 on 2 cm2 of copper, 85 degrees around it")]


class CarInput(Block):
    """Reverse diode, surge stopper and bulk capacitor behind the lead."""
    battery = volts(9.0, 16.0)

    def build(self):
        self.lead, self.gnd = Wire(), Wire()
        self.reverse, self.tvs = M7(), Tvs()
        self.rail = Source(volts=self.battery - self.reverse.drop, amps=amps(1))
        self.bulk = Electrolytic(c=22e-6, value="22u 63V", stands=63, sees=self.tvs.clamps)
        self.join(self.lead, self.reverse["A"])
        self.join(self.rail, self.reverse["K"], self.tvs[1], self.bulk[1])
        self.join(self.gnd, self.tvs[2], self.bulk[2])

    def needs(self):
        return [that("%s lets pass" % self.tvs.path, self.battery, self.tvs.passes),
                way(self.reverse["K"], self.tvs[1], 12, "the surge goes through D1 to the TVS before it reaches the rest"),
                way(self.bulk[1], self.reverse["K"], 22, "the bulk capacitor on the way from the lead to the converter")]


# ---- in and out
class CoilDriver(Block):
    """An NPN that switches a relay's coil, off while nobody drives it."""
    flyback, supply = True, volts(8, 16)
    logic = volts(3.0, 3.6)

    def build(self):
        self.control, self.rail, self.gnd = Wire(), Load(volts=volts(0, 20), amps=amps(0.02)), Wire()
        self.relay, self.switch, self.base = Relay(), Npn(), Wire()
        self.series, self.hold_off = Resistor(r=2.2e3), Resistor(r=100e3)
        self.join(self.rail, self.relay["COIL+"])
        self.join(self.relay["COIL-"], self.switch["C"])
        self.join(self.control, self.series[1])
        self.join(self.base, self.series[2], self.hold_off[1], self.switch["B"])
        self.join(self.gnd, self.switch["E"], self.hold_off[2])
        if self.flyback:
            self.catch = Signal4148()
            self.join(self.rail, self.catch["K"])
            self.join(self.relay["COIL-"], self.catch["A"])

    def needs(self):
        coil = self.supply / self.relay.coil
        base = (self.logic * 0.8 - volts(0.6, 0.9)) / self.series.ohms - volts(0.6, 0.9) / self.hold_off.ohms
        asked = coil.hi / base.lo
        out = [That("%s: %.0f times the base current is asked of the transistor, allowed 50" % (self.path, asked), asked <= 50,
                    "its gain is 100 at least at 25 degrees; half of that for cold and saturation"),
               that("%s has for the coil" % self.path, self.supply - volts(0.1, 0.3), volts(self.relay.pulls_in.hi, 20),
                    leans_on="the firmware switches it on only from 10.0 to 11.9 V up, by temperature (voltage.rs)"),
            close(self.hold_off[1], self.switch["B"], 5, "holds the relay off in reset: no long base line")]
        if self.flyback:
            out += [way(self.catch[p], self.relay[c], 9, "a small loop of coil and flyback diode")
                    for p, c in (("K", "COIL+"), ("A", "COIL-"))]
        return out


class LineSense(Block):
    """Tells a 3.3 V pin whether a line of the car is live. Low: live."""
    line_volts = volts(8, 16)
    off = 1.4                                                # volts on the line that must not count as live

    def build(self):
        self.line, self.gate, self.out, self.logic, self.gnd = (Wire() for _ in range(5))
        self.divider, self.filter = Divider(rt=330e3, rb=220e3), Capacitor(value="100n")
        self.clamp, self.switch, self.pull_up = Zener12(), Nmos(), Resistor(r=330e3)
        self.join(self.line, self.divider.top)
        self.join(self.gate, self.divider.out, self.filter[1], self.clamp["K"], self.switch["G"])
        self.join(self.out, self.switch["D"], self.pull_up[2])
        self.join(self.logic, self.pull_up[1])
        self.join(self.gnd, self.divider.gnd, self.filter[2], self.clamp["A"], self.switch["S"])

    @property
    def switches(self):
        return self.switch.threshold * self.divider.times

    def needs(self):
        why = "a gate behind 330 k: all of it in one cell"
        g = self.switch["G"]
        return [that("%s switches at" % self.path, self.switches, volts(self.off, self.line_volts.lo)),
                that("%s: the gate sees at most" % self.path, self.clamp.clamps, self.switch.gate),
                *(close(x, g, 9, why) for x in (self.filter[1], self.clamp["K"], self.divider.high[2]))]


class SupplySense(Block):
    """A share of the rail for an ADC."""
    rail_volts, adc = volts(8, 16), volts(0, 2.5)

    def build(self):
        self.rail, self.out, self.gnd = Wire(), Wire(), Wire()
        self.divider, self.filter = Divider(rt=1e6, rb=68e3), Capacitor(value="100n")
        self.join(self.rail, self.divider.top)
        self.join(self.out, self.divider.out, self.filter[1])
        self.join(self.gnd, self.divider.gnd, self.filter[2])

    def needs(self):
        why = "an ADC input behind 1 M: its divider at the filter"
        return [that("%s gives" % self.path, self.rail_volts / self.divider.times, self.adc),
                close(self.divider.low[1], self.filter[1], 5, why), close(self.divider.high[2], self.filter[1], 6, why)]


class Controller(Block):
    """The radio module with what it needs to start."""

    def build(self):
        self.ic = Esp32C3()
        self.supply, self.gnd = Load(volts=self.ic.supply, amps=amps(self.ic.draws)), Wire()
        self.small, self.bulk = Capacitor(value="100n"), Capacitor(c=10e-6, value="10u 25V", stands=25)
        self.wait, self.pull_en = Capacitor(c=1e-6, value="1u 50V"), Resistor(r=10e3)
        self.strap2, self.strap8, self.strap9 = (Resistor(r=10e3) for _ in range(3))
        self.led, self.led_r = Led(), Resistor(r=1e3)
        self.en, self.boot = Wire(), Wire()
        self.join(self.supply, self.ic["3V3"], self.small[1], self.bulk[1], self.pull_en[1],
                  *(s[1] for s in (self.strap2, self.strap8, self.strap9)))
        self.join(self.en, self.ic["EN"], self.pull_en[2], self.wait[1])
        self.join(self.boot, self.ic["IO9"], self.strap9[2])
        self.join(self.ic["IO2"], self.strap2[2])
        self.join(self.ic["IO8"], self.strap8[2])
        self.join(self.ic["IO7"], self.led_r[1])
        self.join(self.led_r[2], self.led["A"])
        self.join(self.gnd, self.ic["GND"], self.led["K"], *(c[2] for c in (self.small, self.bulk, self.wait)))

    def needs(self):
        ic = self.ic
        return [way(self.small[1], ic["3V3"], 4, ESP + ": 100 nF at the supply pin"),
                way(self.bulk[1], ic["3V3"], 7, ESP + ": 10 uF at the supply pin"),
                way(self.wait[1], ic["EN"], 6, ESP + ": RC at EN, away from noise"),
                way(self.pull_en[2], ic["EN"], 10, ESP + ": RC at EN, away from noise")]


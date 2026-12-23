"""probe-wink from classes: the same board as examples/probe-wink/design.py."""
import json
import os

from blocks import Block, System, volts
from circuits import Buck, CarInput, CoilDriver, Controller, LineSense, SupplySense, close, way
from parts import Bare

from leiterbahn.verdict import gap, side, width

HERE = os.path.dirname(os.path.abspath(__file__))
TP = "TestPoint:TestPoint_Pad_D1.5mm"


class ProbeWink(Block):
    """One module of a pop-up headlamp: the relay swaps the retractor's UP and DOWN lines."""
    supply, flyback, vout = Buck, True, 3.3

    def build(self):
        self.lead = Bare(kind="Connector_Generic:Conn_01x06", value="CAR",
                         footprint="Connector_Wire:SolderWire-0.5sqmm_1x06_P4.8mm_D0.9mm_OD2.3mm",
                         more=dict(at=(3.4, 30), turn=90, by_hand=True, MPN="LiYY 6x0.5"))
        self.input = CarInput(battery=volts(9, 16))
        rail = self.input.rail.volts
        self.converter = self.supply(out=self.vout, amps_out=0.35, sees=rail)
        self.mcu = Controller()
        self.swap = CoilDriver(flyback=self.flyback, supply=rail, logic=self.converter.vout.volts)
        self.up, self.down = LineSense(line_volts=volts(9, 16)), LineSense(line_volts=volts(9, 16))
        self.level = SupplySense(rail_volts=rail, adc=self.mcu.ic.adc)
        self.is_right = Bare(kind="Jumper:SolderJumper_2_Open", value="RH", more=dict(side="back", fitted=False),
                             footprint="Jumper:SolderJumper-2_P1.3mm_Open_RoundedPad1.0x1.5mm")
        self.clip = Bare(kind="Connector_Generic:Conn_02x02_Odd_Even", value="BOOT", more=dict(side="back", fitted=False),
                         footprint="probe-wink:PogoPads_2x02_P2.54mm")
        for name, value, where in (("dm", "D-", "back"), ("dp", "D+", "back"), ("t3v3", "3V3", "front"),
                                   ("t12v", "12V", "front"), ("tgnd", "GND", "front")):
            setattr(self, name, Bare(kind="Connector:TestPoint", footprint=TP, value=value,
                                     more=dict(side=where, fitted=False)))
        lead, mcu, relay, blocks = self.lead, self.mcu, self.swap.relay, (
            self.input, self.converter, self.mcu, self.swap, self.up, self.down, self.level)
        self.join(*(b.gnd for b in blocks), lead[6], self.is_right[2], self.clip[4], self.tgnd[1])
        self.join(self.input.rail, self.converter.vin, self.swap.rail, self.level.rail, self.t12v[1])
        self.join(self.converter.vout, mcu.supply, self.up.logic, self.down.logic, self.clip[2], self.t3v3[1])
        self.join(lead[5], self.input.lead)
        self.join(lead[1], relay["NC2"], relay["NO1"], self.down.line)
        self.join(lead[3], relay["NC1"], relay["NO2"], self.up.line)
        self.join(lead[2], relay["COM1"])
        self.join(lead[4], relay["COM2"])
        for pin, node in (("IO10", self.swap.control), ("IO1", self.up.out), ("IO0", self.down.out),
                          ("IO3", self.level.out), ("IO6", self.is_right[1]), ("IO18", self.dm[1]), ("IO19", self.dp[1])):
            self.join(mcu.ic[pin], node)
        self.join(mcu.en, self.clip[1])
        self.join(mcu.boot, self.clip[3])

    def needs(self):
        i, ic, clip = self.input, self.mcu.ic, "rev C: the pads for the pogo clip right behind the pins they serve"
        harness = [self.lead[n] for n in (3, 1, 2, 4)]
        quiet = [self.mcu.en, self.mcu.boot, self.converter.divider.out, self.level.out, self.up.gate, self.down.gate] \
            if self.supply is Buck else [self.mcu.en]
        front = [self.swap.relay, self.converter.ic, i.bulk, i.reverse, i.tvs] + (
            [self.converter.coil] if self.supply is Buck else [])
        rules = [
            way(self.clip[1], ic["EN"], 15, clip, vias=1), way(self.clip[3], ic["IO9"], 15, clip, vias=1),
            way(i.reverse["A"], self.lead[5], 12, "the surge goes through D1 to the TVS before it reaches the rest"),
            way(i.tvs[2], self.lead[6], 20, "the TVS sends its surge back into the lead, not through the ground of the rest"),
            close(self.dm[1], ic["IO18"], 6, "USB without a long stub"),
            close(self.dp[1], ic["IO19"], 6, "USB without a long stub"),
            close(self.level.filter[1], ic["IO3"], 8, "an ADC input behind 1 M: its filter at the pin"),
            ((lambda s: gap([s.net(n) for n in harness], [s.net(n) for n in quiet], 0.5)), "bursts from the car's harness"),
            ((lambda s: side([s.refs[p] for p in front], "front")), "only one side is soldered by machine")]
        if self.supply is Buck:
            c = self.converter
            rules += [way(c.coil[2], ic["3V3"], 45, "350 mA in transmit bursts: no long way round", vias=2),
                      way(c.cin3[1], i.bulk[1], 25, "the converter is fed from the bulk capacitor, not by the relay", vias=1),
                      ((lambda s: width([s.net(n) for n in (i.lead, i.rail, c.sw)], 0.4)),
                       "the 1 A fuse in the lead has to blow first")]
        return rules


NAMES = json.load(open(os.path.join(HERE, "names.json"))) if os.path.exists(os.path.join(HERE, "names.json")) else None


def system(**options):
    return System(ProbeWink(**options), NAMES)


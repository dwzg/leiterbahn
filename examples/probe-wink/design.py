"""The probe-wink module as a design: what the board has to be, and why. No part has a place here but those that
something outside the board holds.

    python -m leiterbahn build design.py

One module goes to each pop-up headlamp of a Ford Probe (1989 to 1992). A relay swaps the lamp retractor's UP and DOWN
lines; with the relay off the car behaves as built. Circuit, part numbers and limits are those of rev C at
https://github.com/dwzg/probe-wink (CERN-OHL-P-2.0), whose pcb/board.py placed and routed the same board by hand in
KiCad. "rev C" below means that board and its notes.
"""
import os

from leiterbahn.design import Design
from leiterbahn.verdict import clear, gap, near, path, side, width

R0805, C0805, C1206 = ("Resistor_SMD:R_0805_2012Metric", "Capacitor_SMD:C_0805_2012Metric",
                       "Capacitor_SMD:C_1206_3216Metric")
SOT23 = "Package_TO_SOT_SMD:SOT-23"
TI = "TI LMR16006 datasheet (SNVSA24), 11.1 layout guidelines"
ESP = "Espressif, ESP32-C3 hardware design guidelines, PCB layout"

# value: (supplier's number at LCSC, manufacturer's number), in stock on 2026-11-01
PASSIVES = {
    "330k": ("C17629", "0805W8F3303T5E"), "100k": ("C149504", "0805W8F1003T5E"),
    "10k": ("C17414", "0805W8F1002T5E"), "1k": ("C17513", "0805W8F1001T5E"),
    "100n": ("C49678", "CC0805KRX7R9BB104"), "10u 25V": ("C3039694", "CL21B106KAYQNNE"),
    "1u 50V": ("C28323", "CL21B105KBFNNNE"), "2.2k": ("C17520", "0805W8F2201T5E"),
    "100n 100V": ("C28233", "CL21B104KCFNNNE"), "2.2u 100V": ("C577211", "CC1206KKX7R0BB225"),
    "1M": ("C17514", "0805W8F1004T5E"), "68k": ("C17801", "0805W8F6802T5E"), "220k": ("C17556", "0805W8F2203T5E"),
}

d = Design("probe-wink", size=(46, 40), radius=1.5, clearance=0.2, track=0.25, via=(0.6, 0.3),
           libraries=os.environ.get("KICAD_LIBRARIES", "").split(os.pathsep),
           # JLCPCB, two layers, 1 oz; a via's hole may be 0.3 mm at least. The 0.2 mm are the module's own (see U2)
           limits=dict(clearance=0.15, track=0.15, via=0.5, ring=0.13, drill=0.2, edge=0.3, hole=0.25,
                       hole_to_hole=0.5))


def part(ref, kind, footprint, value, lcsc, mpn, **more):
    return d.part(ref, kind, footprint, value, LCSC=lcsc, MPN=mpn, **more)


def r(ref, value):
    return part(ref, "Device:R", R0805, value, *PASSIVES[value], side="front")


def c(ref, value, footprint=C0805):
    return part(ref, "Device:C", footprint, value, *PASSIVES[value], side="front")


# ---- what the housing and the car hold in place
# The module's antenna hangs over the right edge, where the housing leaves 6 mm of air round it.
u2 = part("U2", "RF_Module:ESP32-C3-WROOM-02", "RF_Module:ESP32-C3-WROOM-02", "ESP32-C3-WROOM-02-N4", "C2934560",
          "ESP32-C3-WROOM-02-N4", at=(39.14, 19), turn=270)
# The 6 x 0.5 mm2 lead comes through the gland in the left wall.
j1 = d.part("J1", "Connector_Generic:Conn_01x06", "Connector_Wire:SolderWire-0.5sqmm_1x06_P4.8mm_D0.9mm_OD2.3mm",
            "CAR", at=(3.4, 30), turn=90, by_hand=True, MPN="LiYY 6x0.5")
for n, at in enumerate(((1.8, 1.8), (44.2, 38.2), (1.8, 38.2)), 1):
    d.part("FID%d" % n, "", "Fiducial:Fiducial_1mm_Mask2mm", at=at, fitted=False)

# ---- input and 3.3 V
d1 = part("D1", "Device:D", "Diode_SMD:D_SMA", "M7", "C95872", "M7", side="front")
d2 = part("D2", "Diode:SM6T24A", "Diode_SMD:D_SMC", "SMCJ30A", "C224048", "SMCJ30A (Littelfuse)", side="front")
c12 = part("C12", "Device:C_Polarized", "Capacitor_SMD:CP_Elec_6.3x5.4", "22u 63V", "C51018397", "RVT63V22M6X5",
           side="front")
c1, c11, c2, r8 = c("C1", "2.2u 100V", C1206), c("C11", "2.2u 100V", C1206), c("C2", "100n 100V"), r("R8", "100k")
u1 = part("U1", "Regulator_Switching:LMR16006YQ", "Package_TO_SOT_SMD:TSOT-23-6", "LMR16006XDDCR", "C87080",
          "LMR16006XDDCR", side="front")
c3 = c("C3", "100n")
d3 = part("D3", "Device:D_Schottky", "Diode_SMD:Nexperia_CFP3_SOD-123W", "PMEG10010ELR", "C179426", "PMEG10010ELRX",
          side="front")
l1 = part("L1", "Device:L", "Inductor_SMD:L_Sunlord_SWPA5040S", "22u", "C68434", "SWPA5040S220MT", side="front")
r9, r10, c4, c13 = r("R9", "330k"), r("R10", "100k"), c("C4", "10u 25V"), c("C13", "10u 25V")

# ---- relay (TE IM06GR; HFD4/12-SR fits the same pads) and its driver
RELAY = {1: "COIL+", 2: "NC1", 3: "COM1", 4: "NO1", 5: "NO2", 6: "COM2", 7: "NC2", 8: "COIL-"}
k1 = part("K1", "IM06GR", "Relay_SMD:Relay_2P2T_10x6mm_TE_IMxxG", "IM06GR", "C2153106", "IM06GR", side="front",
          pins={n: (name, "passive") for n, name in RELAY.items()})
q1 = part("Q1", "Transistor_BJT:MMBTA06", SOT23, "MMBTA06", "C77760", "MMBTA06LT1G", side="front")
d4 = part("D4", "Device:D", "Diode_SMD:D_SOD-123", "1N4148W", "C81598", "1N4148W", side="front")
r5, r6 = r("R5", "2.2k"), r("R6", "100k")

# ---- round the module
c5, c6, c7, r11 = c("C5", "10u 25V"), c("C6", "100n"), c("C7", "1u 50V"), r("R11", "10k")
r12, r13, r14, r7 = r("R12", "10k"), r("R13", "10k"), r("R14", "10k"), r("R7", "1k")
d5 = part("D5", "Device:LED", "LED_SMD:LED_0805_2012Metric", "red", "C84256", "NCD0805R1", side="front")
jp1 = d.part("JP1", "Jumper:SolderJumper_2_Open", "Jumper:SolderJumper-2_P1.3mm_Open_RoundedPad1.0x1.5mm", "RH",
             side="back", fitted=False)
j2 = d.part("J2", "Connector_Generic:Conn_02x02_Odd_Even", "probe-wink:PogoPads_2x02_P2.54mm", "BOOT", side="back",
            fitted=False)
TP = "TestPoint:TestPoint_Pad_D1.5mm"
tp1, tp2 = (d.part(ref, "Connector:TestPoint", TP, v, side="back", fitted=False)
            for ref, v in (("TP1", "D-"), ("TP2", "D+")))
tp3, tp4, tp5 = (d.part(ref, "Connector:TestPoint", TP, v, side="front", fitted=False)
                 for ref, v in (("TP3", "3V3"), ("TP4", "12V"), ("TP5", "GND")))

# ---- sense buffers of the two command lines, and the supply's divider
sense = {}
for line, (rt, rb, cc, dz, q, rp) in dict(UP=("R1", "R2", "C8", "D6", "Q2", "R17"),
                                          DOWN=("R3", "R4", "C9", "D7", "Q3", "R18")).items():
    sense[line] = (r(rt, "330k"), r(rb, "220k"), c(cc, "100n"),
                   part(dz, "Device:D_Zener", "Diode_SMD:D_SOD-323", "BZT52C12S", "C14643", "BZT52C12S", side="front"),
                   part(q, "Transistor_FET:2N7002", SOT23, "2N7002", "C8545", "2N7002", side="front"), r(rp, "330k"))
r15, r16, c10 = r("R15", "1M"), r("R16", "68k"), c("C10", "100n")

# ---- nets
d.net("VBAT_IN", j1[5], d1["A"], track=0.6)
d.net("+12V", d1["K"], d2[1], c12[1], c1[1], c11[1], c2[1], r8[1], u1["VIN"], k1["COIL+"], d4["K"], r15[1], tp4[1],
      track=0.4)
d.net("BUCK_EN", r8[2], u1[4])
d.net("BUCK_SW", u1["SW"], c3[2], d3["K"], l1[1], track=0.6)
d.net("BUCK_CB", u1["CB"], c3[1], track=0.4)
d.net("BUCK_FB", u1["FB"], r9[2], r10[1])
d.net("+3V3", l1[2], r9[1], c4[1], c13[1], u2["3V3"], c5[1], c6[1], *(p[1] for p in (r11, r12, r13, r14)),
      *(cell[5][1] for cell in sense.values()), j2[2], tp3[1], track=0.4)
d.net("GND", j1[6], d2[2], *(p[2] for p in (c12, c1, c11, c2, c4, c13, c5, c6, c7, c10, r10, r6, r16, jp1)), u1["GND"],
      d3["A"], q1["E"], u2["GND"], d5["K"], j2[4], tp5[1],
      track=0.5)
HARNESS = ("HARN_UP", "HARN_DOWN", "RET_UP", "RET_DOWN")
d.net("HARN_DOWN", j1[1], k1["NC2"], k1["NO1"])
d.net("RET_UP", j1[2], k1["COM1"])
d.net("HARN_UP", j1[3], k1["NC1"], k1["NO2"])
d.net("RET_DOWN", j1[4], k1["COM2"])
for n in HARNESS:                       # coupled bursts, and no TVS on these lines
    d.net(n, track=0.4, clearance=0.5)
d.net("COIL_LO", k1["COIL-"], q1["C"], d4["A"], track=0.4)
d.net("RELAY_G", q1["B"], r5[2], r6[1])
d.net("RELAY_DRV", r5[1], u2["IO10"])
d.net("EN", u2["EN"], r11[2], c7[1], j2[1])
d.net("BOOT", u2["IO9"], r14[2], j2[3])
d.net("IO8", u2["IO8"], r13[2])
d.net("IO2", u2["IO2"], r12[2])
d.net("LED", u2["IO7"], r7[1])
d.net("LED_A", r7[2], d5["A"])
d.net("SIDE", u2["IO6"], jp1[1])
d.net("USB_DN", u2["IO18"], tp1[1])
d.net("USB_DP", u2["IO19"], tp2[1])
d.net("VSENSE", u2["IO3"], r15[2], r16[1], c10[1])
for line, pin, g in (("UP", "IO1", "UP_G"), ("DOWN", "IO0", "DN_G")):
    rt, rb, cc, dz, q, rp = sense[line]
    d.net("HARN_" + line, rt[1])
    d.net(g, rt[2], rb[1], cc[1], dz["K"], q["G"])
    d.net("GND", rb[2], cc[2], dz["A"], q["S"])
    d.net("SENSE_" + line, q["D"], rp[2], u2[pin])
    d.net("+3V3", rp[1])
d.open(*(u2[n] for n in (3, 4, 11, 12)))

# ---- ground, and what stays free
d.fill("GND", stitch=3, clearance=0.2, least=0.25, gap=0.3, spoke=0.4)
d.keep_free([(32, 11), (46, 11), (46, 27), (32, 27)], bans=("track",), name="under the module: ground only")
for x0, y0, x1, y1 in ((4, 0, 9, 2), (20.5, 0, 25.5, 2), (39, 0, 44, 2), (4, 38, 9, 40), (20.5, 38, 25.5, 40),
                       (36, 38, 41, 40), (44, 31, 46, 36)):
    d.keep_free([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], bans=("pad",), layers=["front"],
                name="a finger of the housing's lid presses here")
for x0, y0, x1, y1 in ((0, 0, 46, 1.4), (0, 38.6, 46, 40), (0, 1.4, 1.4, 38.6), (44.6, 1.4, 46, 38.6)):
    d.keep_free([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], bans=("pad",), layers=["back"],
                name="the board lies on the housing's ledge")

# ---- print: what one needs to know with the board in hand
for n, text in enumerate(("DN", "rU", "UP", "rD", "12V", "GND"), 1):
    d.text(text, by=j1[n])
for tp, text in ((tp3, "3V3"), (tp5, "GND"), (tp4, "12V")):
    d.text(text, by=tp)
for tp, text in ((tp1, "D-"), (tp2, "D+"), (jp1, "RH")):
    d.text(text, by=tp, side="back")
for n, text in enumerate(("EN", "3V3", "BOOT", "GND"), 1):
    d.text(text, by=j2[n], side="back")
for y, text in enumerate(("PROBE WINK  rev D", "github.com/dwzg/probe-wink", "CERN-OHL-P-2.0", "",
                          "J1: 1 DN  2 rU  3 UP  4 rD", "5 12V (1 A fuse)  6 GND", "UP/DN: from the switch",
                          "rU/rD: to the retractor", "JP1 bridged = RH (slave)")):
    if text:
        d.text(text, at=(31, 12 + 1.7 * y), side="back", align="left")

# ---- how JLCPCB's models of three footprints lie, against ours: found in their preview for rev C
d.model.assembly.turns = {SOT23: 180, "Package_TO_SOT_SMD:TSOT-23-6": 180, "Relay_SMD:Relay_2P2T_10x6mm_TE_IMxxG": -90}

# ---- what must be true of the finished board: ways through the copper first
for a, b, most, vias, why in (
        (c2[1], u1["VIN"], 3, 0, TI + ": Cin close to VIN"),
        (c2[2], d3["A"], 5, 0, TI + ": the loop of Cin, switch and diode is small"),
        (d3["K"], u1["SW"], 4, 0, TI + ": the loop of Cin, switch and diode is small"),
        (l1[1], u1["SW"], 8, 0, TI + ": short switch node"),
        (c3[2], u1["SW"], 3, 0, TI + ": boot capacitor at CB and SW"),
        (c3[1], u1["CB"], 3, 0, TI + ": boot capacitor at CB and SW"),
        (c4[2], d3["A"], 5, 0, TI + ": Cout at the junction of L1 and the diode"),
        (c4[1], l1[2], 6, 0, TI + ": Cout at the junction of L1 and the diode"),
        (r10[1], u1["FB"], 3, 0, "a high-ohmic node beside a switch node: the divider at the FB pin"),
        (r9[2], u1["FB"], 4.5, 0, "a high-ohmic node beside a switch node: the divider at the FB pin"),
        (r10[2], u1["GND"], 10, 0, "rev B had 27 mm of ground between divider and IC: that is in the output voltage"),
        (c6[1], u2["3V3"], 4, 0, ESP + ": 100 nF at the supply pin"),
        (c5[1], u2["3V3"], 7, 0, ESP + ": 10 uF at the supply pin"),
        (l1[2], u2["3V3"], 45, 2, "350 mA in transmit bursts: no long way round"),
        (c7[1], u2["EN"], 6, 0, ESP + ": RC at EN, away from noise"),
        (r11[2], u2["EN"], 10, 0, ESP + ": RC at EN, away from noise"),
        (j2[1], u2["EN"], 15, 1, "rev C: the pads for the pogo clip right behind the pins they serve"),
        (j2[3], u2["IO9"], 15, 1, "rev C: the pads for the pogo clip right behind the pins they serve"),
        (d1["A"], j1[5], 12, 0, "the surge goes through D1 to the TVS before it reaches the rest"),
        (d2[1], d1["K"], 12, 0, "the surge goes through D1 to the TVS before it reaches the rest"),
        (d2[2], j1[6], 20, 0, "the TVS sends its surge back into the lead, not through the ground of the rest"),
        (c12[1], d1["K"], 22, 0, "the bulk capacitor on the way from the lead to the converter"),
        (c11[1], c12[1], 25, 1, "the converter is fed from the bulk capacitor and not by way of the relay"),
        (c11[1], c1[1], 5, 0, "bulk ceramics behind the small one"),
        (c1[1], u1["VIN"], 7, 0, "bulk ceramics behind the small one"),
        (d4["K"], k1["COIL+"], 9, 0, "a small loop of coil and flyback diode"),
        (d4["A"], k1["COIL-"], 9, 0, "a small loop of coil and flyback diode")):
    d.require(path(a, b, most, vias), why=why)
d.require(clear([*c2[1], *c2[2], *u1["VIN"], *u1["SW"], *d3["K"], *d3["A"]], ["+12V", "BUCK_SW", "BUCK_CB", "GND"]),
          why=TI + ": the loop that switches is no place for other nets")
d.require(clear([*c2[1], *c2[2], *(p for n in range(1, 7) for p in u1[n]), *d3["K"], *d3["A"], *l1[1], *l1[2]],
                ["GND"], layers=["back"]), why=TI + ": whole ground under the converter")

# ---- and distances, where the way itself does not matter as much
for a, b, most, why in (
        (c13[1], c4[1], 3, "the second output capacitor beside the first"),
        (tp1[1], u2["IO18"], 6, "USB without a long stub"), (tp2[1], u2["IO19"], 6, "USB without a long stub"),
        (c10[1], u2["IO3"], 8, "an ADC input behind 1 M: its filter at the pin"),
        (r16[1], c10[1], 5, "an ADC input behind 1 M: its divider at the filter"),
        (r15[2], c10[1], 6, "an ADC input behind 1 M: its divider at the filter"),
        (r6[1], q1["B"], 5, "holds the relay off in reset: no long base line"),
        *((x, sense[line][4]["G"], 9, "a gate behind 330 k: all of it in one cell")
          for line in sense for x in (sense[line][2][1], sense[line][3]["K"], sense[line][0][2]))):
    d.require(near(a, b, most), why=why)
d.require(width(["VBAT_IN", "+12V", "BUCK_SW"], 0.4), why="the 1 A fuse in the lead has to blow first")
d.require(gap(HARNESS, ["EN", "BOOT", "BUCK_FB", "VSENSE", "UP_G", "DN_G"], 0.5), why="bursts from the car's harness")
d.require(side([k1, u1, l1, c12, d1, d2], "front"), why="only one side is soldered by machine; the lid is above it")

if __name__ == "__main__":
    d.save("design.json")

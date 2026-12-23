"""Parts as classes: what they are, what they stand, how they behave."""
from blocks import Part, farads, henries, ohms, that, volts

E24 = [10, 11, 12, 13, 15, 16, 18, 20, 22, 24, 27, 30, 33, 36, 39, 43, 47, 51, 56, 62, 68, 75, 82, 91]
SMD = {"0805R": "Resistor_SMD:R_0805_2012Metric", "0805C": "Capacitor_SMD:C_0805_2012Metric",
       "1206C": "Capacitor_SMD:C_1206_3216Metric"}
SOT23 = "Package_TO_SOT_SMD:SOT-23"


def text(value):
    for by, letter in ((1e6, "M"), (1e3, "k"), (1, "")):
        if value >= by:
            return "%g%s" % (round(value / by, 3), letter)


class Resistor(Part):
    kind, footprint = "Device:R", SMD["0805R"]
    r, tol = 1e3, 0.01

    def build(self):
        self.value, self.ohms = text(self.r), ohms(self.r, tol=self.tol)

    def spice(self, n):
        return ["R@ %s %s %g" % (n(1), n(2), self.r)]


class Capacitor(Part):
    kind, footprint = "Device:C", SMD["0805C"]
    c, stands, tol = 100e-9, 50.0, 0.2
    sees = None                                             # the voltage across it, where the block that uses it knows

    def build(self):
        self.farads = farads(self.c, tol=self.tol)

    def needs(self):
        return [that("%s stands" % self.path, self.sees, volts(0, self.stands))] if self.sees else []

    def spice(self, n):
        return ["C@ %s %s %g" % (n(1), n(2), self.c)]


class Electrolytic(Capacitor):
    kind, footprint = "Device:C_Polarized", "Capacitor_SMD:CP_Elec_6.3x5.4"


class Inductor(Part):
    kind, footprint, l, ohm = "Device:L", "Inductor_SMD:L_Sunlord_SWPA5040S", 22e-6, 0.1          # noqa: E741

    def build(self):
        self.henries = henries(self.l, tol=0.2)

    def spice(self, n):
        return ["L@ %s @m %g" % (n(1), self.l), "R@ @m %s %g" % (n(2), self.ohm)]


class Diode(Part):
    """Pins K and A."""
    kind, model, drop = "Device:D", "is=1n n=1.8 rs=0.05", volts(0.6, 1.1)

    def spice(self, n):
        return ["D@ %s %s M@" % (n("A"), n("K")), ".model M@ D(%s)" % self.model]


class M7(Diode):
    footprint, value = "Diode_SMD:D_SMA", "M7"


class Signal4148(Diode):
    footprint, value = "Diode_SMD:D_SOD-123", "1N4148W"


class Schottky(Diode):
    kind, footprint, value = "Device:D_Schottky", "Diode_SMD:Nexperia_CFP3_SOD-123W", "PMEG10010ELR"
    model = "is=1u n=1.05 rs=0.08"


class Zener12(Diode):
    kind, footprint, value = "Device:D_Zener", "Diode_SMD:D_SOD-323", "BZT52C12S"
    model, clamps = "is=1n n=1.8 bv=12 ibv=5m rs=5", volts(11.4, 12.7)


class Tvs(Part):
    kind, footprint, value = "Diode:SM6T24A", "Diode_SMD:D_SMC", "SMCJ30A"
    passes, clamps = volts(0, 30), volts(33.3, 48.4)

    def spice(self, n):
        return ["D@ %s %s M@" % (n(2), n(1)), ".model M@ D(is=1n n=1.8 bv=35 ibv=1m rs=0.3)"]


class Npn(Part):
    kind, footprint, value = "Transistor_BJT:MMBTA06", SOT23, "MMBTA06"
    stands = volts(0, 80)

    def spice(self, n):
        return ["Q@ %s %s %s M@" % (n("C"), n("B"), n("E")), ".model M@ NPN(is=1e-14 bf=100 rb=10 rc=0.5)"]


class Nmos(Part):
    kind, footprint, value = "Transistor_FET:2N7002", SOT23, "2N7002"
    threshold, gate = volts(1.0, 2.5), volts(-20, 20)       # at 25 degrees

    def spice(self, n):
        return ["M@ %s %s %s %s M@" % (n("D"), n("G"), n("S"), n("S")), ".model M@ NMOS(level=1 vto=1.8 kp=0.2)"]


class Relay(Part):
    """TE IM06GR. The coil pulls in at 9 V when it is at 23 degrees and at 11.3 V when it is at 85."""
    kind, footprint, value = "IM06GR", "Relay_SMD:Relay_2P2T_10x6mm_TE_IMxxG", "IM06GR"
    own = {n: (name, "passive") for n, name in enumerate(
        ("COIL+", "NC1", "COM1", "NO1", "NO2", "COM2", "NC2", "COIL-"), 1)}
    coil, pulls_in = ohms(1029, tol=0.1), volts(9.0, 11.3)

    def spice(self, n):
        # the inductance is a guess: it is in no datasheet I have seen. 0.5 H gives about 0.5 ms
        a, b = n("COIL+"), n("COIL-")
        out = ["R@ %s @c %g" % (a, self.coil.mid), "L@ @c @i 0.5", "V@ @i %s 0" % b,
               "B@ @f 0 V = i(V@) > 0.0075 ? 1 : 0", "R@f @f @s 1k", "C@f @s 0 1u"]
        for pole in "12":
            out += ["S@a%s %s %s @s 0 ON@" % (pole, n("COM" + pole), n("NO" + pole)),
                    "S@b%s %s %s 0 @s OFF@" % (pole, n("COM" + pole), n("NC" + pole))]
        return [*out, ".model ON@ SW(vt=0.6 vh=0.05 ron=0.05 roff=1e9)", ".model OFF@ SW(vt=-0.4 vh=0.05 ron=0.05 roff=1e9)"]


class Lmr16006(Part):
    kind, footprint, value = "Regulator_Switching:LMR16006YQ", "Package_TO_SOT_SMD:TSOT-23-6", "LMR16006XDDCR"
    takes, gives, feedback = volts(4, 60), 0.6, volts(0.765, tol=0.02)

    def spice(self, n):
        """Averaged, without the switching: a current into the coil that keeps FB at 0.765 V, and the power it takes."""
        sw, fb, vin, on = n("SW"), n("FB"), n("VIN"), n(4)
        return ["B@e 0 @x I = v(%s) > 1.2 && v(%s) > 4 ? max(-1m, min(1m, 1m*(0.765-v(%s)))) : -10m*v(@x)" % (on, vin, fb),
                "C@e @x 0 20n", "D@e @x @lim DX@", "V@lim @lim 0 1.0", "D@f 0 @x DX@", ".model DX@ D(is=1n n=0.1)",
                "B@o 0 %s I = max(0, min(1.2, v(@x) + 6*(0.765-v(%s))))" % (sw, fb),
                "B@i %s 0 I = v(%s) > 4 ? max(0, min(1.2, v(@x) + 6*(0.765-v(%s))))*max(v(%s),0)/v(%s)/0.85 : 0" % (
                    vin, vin, fb, sw, vin),
                "R@ %s 0 1meg" % n("CB")]


class Esp32C3(Part):
    kind = footprint = "RF_Module:ESP32-C3-WROOM-02"
    value, more = "ESP32-C3-WROOM-02-N4", dict(at=(39.14, 19), turn=270)
    supply, draws, adc = volts(3.0, 3.6), 0.35, volts(0, 2.5)
    low, high = 0.25, 0.75                                  # of the supply: what a pin reads as low, as high

    def spice(self, n):
        return ["R@ %s 0 47" % n("3V3")]                    # 70 mA; what its pins do, a test says


class Led(Diode):
    kind, footprint, value, model = "Device:LED", "LED_SMD:LED_0805_2012Metric", "red", "is=1e-18 n=2 rs=2"


class Bare(Part):
    """Pads for a probe, a wire or a drop of solder."""

    def spice(self, n):
        return []

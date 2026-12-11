"""Held-out board: 12 V industrial I/O node around an ATmega328P.

Not developed against. What it brings that the dev boards do not: a barrel-jack input with a
series reverse-protection diode, three rails (12 V protected, 5 V, 3.3 V) from two linear
regulators, a fused 5 V *output* header, an opto-isolated field input on its own ground
(GND_FIELD), and a MOSFET coil driver whose flyback diode sits between a rail and a signal net.
"""

from __future__ import annotations

import sys
from pathlib import Path

_EX = Path(__file__).resolve().parents[2] / "examples"
if str(_EX) not in sys.path:
    sys.path.insert(0, str(_EX))

import openhac.core  # noqa: F401
from openhac.core import Board
from openhac.core.base import Module
from openhac.core.net import Net

from _offline_parts import (  # noqa: E402
    AMS1117_33,
    ATMEGA328P_DIP,
    BARREL_JACK,
    C_0603,
    C_0805,
    CP_ELEC_47U,
    D_1N4007,
    DIODE_SMA,
    HEADER_1x04,
    HEADER_1x06,
    LED_0805,
    NCP1117_50,
    OPTO_SOIC4,
    POLYFUSE_1206,
    Q_2N7002,
    R_0805,
    XTAL_16M,
    mk_component as _mk,
)


def _cap(m, name, val, a, b, small=True):
    c = m.add(_mk(name, (C_0603 if small else C_0805)(name, val)))
    c[1] += a
    c[2] += b


def _res(m, name, val, a, b):
    r = m.add(_mk(name, R_0805(name, val)))
    r[1] += a
    r[2] += b


class Input(Module):
    def __init__(self) -> None:
        super().__init__("Input")
        self.vjack, self.v12, self.v5, self.v33, self.gnd = Net("JACK_12V"), Net("V12P"), Net("V5"), Net("V3V3"), Net("GND")
        j = self.add(_mk("J_DC", BARREL_JACK))
        j["TIP"] += self.vjack
        j["SLEEVE"] += self.gnd
        j["SWITCH"] += self.gnd
        d = self.add(_mk("D_REV", D_1N4007))  # reverse-polarity protection, in series
        d["A"] += self.vjack
        d["K"] += self.v12
        bulk = self.add(_mk("C_BULK", CP_ELEC_47U("C_BULK")))
        bulk[1] += self.v12
        bulk[2] += self.gnd
        r5 = self.add(_mk("REG_5V", NCP1117_50))
        r5["VI"] += self.v12
        r5["VO"] += self.v5
        r5["GND"] += self.gnd
        _cap(self, "C_5V_IN", "10uF", self.v12, self.gnd, small=False)
        _cap(self, "C_5V_OUT", "10uF", self.v5, self.gnd, small=False)
        r3 = self.add(_mk("REG_3V3", AMS1117_33))
        r3["VIN"] += self.v5
        r3["VOUT"] += self.v33
        r3["GND"] += self.gnd
        _cap(self, "C_3V3_OUT", "10uF", self.v33, self.gnd, small=False)
        self.p5 = self.declare_interface("p5", self.v5, self.gnd)
        self.p12 = self.declare_interface("p12", self.v12, self.gnd)


class Mcu(Module):
    def __init__(self) -> None:
        super().__init__("Mcu")
        self.v5, self.gnd = Net("V5"), Net("GND")
        u = self.add(_mk("ATMEGA", ATMEGA328P_DIP))
        u["VCC"] += self.v5
        u["AVCC"] += self.v5
        u["GND_1"] += self.gnd
        u["GND_2"] += self.gnd
        aref = Net("AREF")
        u["AREF"] += aref
        _cap(self, "C_AREF", "100nF", aref, self.gnd)
        for k in range(3):
            _cap(self, f"C_VCC_{k}", "100nF", self.v5, self.gnd)
        rst = Net("RESET")
        u["RESET"] += rst
        _res(self, "R_RESET", "10k", self.v5, rst)
        x1, x2 = Net("XTAL1"), Net("XTAL2")
        y = self.add(_mk("Y_16M", XTAL_16M))
        y[1] += x1
        y[2] += x2
        u["XTAL1"] += x1
        u["XTAL2"] += x2
        _cap(self, "C_XT1", "22pF", x1, self.gnd)
        _cap(self, "C_XT2", "22pF", x2, self.gnd)
        self.din, self.coil, self.led = Net("DIN0"), Net("COIL_EN"), Net("STAT")
        u["PD2"] += self.din
        u["PD5"] += self.coil
        u["PB5"] += self.led
        u["PC0"] += Net("SENSE_12V")
        u.nc_unused_pins()
        self.pwr = self.declare_interface("p5", self.v5, self.gnd)


class FieldInput(Module):
    """Opto-isolated 24 V-tolerant digital input; the field side has its own ground."""

    def __init__(self) -> None:
        super().__init__("FieldInput")
        self.v5, self.gnd, self.gfield = Net("V5"), Net("GND"), Net("GND_FIELD")
        hdr = self.add(_mk("J_FIELD", HEADER_1x04))
        fin = Net("FIELD_IN")
        hdr[1] += fin
        hdr[2] += self.gfield
        hdr[3] += self.gfield
        hdr.nc_unused_pins()  # pin 4 spare
        a = Net("OPTO_A")
        _res(self, "R_FIELD", "2.2k", fin, a)
        o = self.add(_mk("U_OPTO", OPTO_SOIC4))
        o["A"] += a
        o["K"] += self.gfield
        din = Net("DIN0")
        o["C"] += din
        o["E"] += self.gnd
        _res(self, "R_DIN_PU", "10k", self.v5, din)
        tvs = self.add(_mk("D_FIELD", DIODE_SMA))
        tvs["K"] += fin
        tvs["A"] += self.gfield
        self.pwr = self.declare_interface("p5", self.v5, self.gnd)


class CoilDriver(Module):
    def __init__(self) -> None:
        super().__init__("CoilDriver")
        self.v12, self.gnd = Net("V12P"), Net("GND")
        en, gate, drain = Net("COIL_EN"), Net("COIL_GATE"), Net("COIL_DRAIN")
        _res(self, "R_GATE", "100", en, gate)
        _res(self, "R_GATE_PD", "100k", gate, self.gnd)
        q = self.add(_mk("Q_COIL", Q_2N7002))
        q["G"] += gate
        q["S"] += self.gnd
        q["D"] += drain
        fly = self.add(_mk("D_FLY", D_1N4007))  # flyback: between the 12 V rail and a signal net
        fly["A"] += drain
        fly["K"] += self.v12
        hdr = self.add(_mk("J_COIL", HEADER_1x04))
        hdr[1] += self.v12
        hdr[2] += drain
        hdr[3] += self.gnd
        hdr[4] += self.gnd
        self.p12 = self.declare_interface("p12", self.v12, self.gnd)


class Aux(Module):
    """Fused 5 V out to a sensor header, 12 V sense divider, status LED."""

    def __init__(self) -> None:
        super().__init__("Aux")
        self.v5, self.v12, self.v33, self.gnd = Net("V5"), Net("V12P"), Net("V3V3"), Net("GND")
        v5o = Net("V5_OUT")
        f = self.add(_mk("F_5V_OUT", POLYFUSE_1206))
        f[1] += self.v5
        f[2] += v5o
        hdr = self.add(_mk("J_SENSOR", HEADER_1x06))
        hdr[1] += v5o
        hdr[2] += self.gnd
        hdr[3] += self.v33
        hdr[4] += self.gnd
        hdr[5] += Net("SENSOR_SDA")
        hdr[6] += Net("SENSOR_SCL")
        _res(self, "R_SDA_PU", "4.7k", self.v33, Net("SENSOR_SDA"))
        _res(self, "R_SCL_PU", "4.7k", self.v33, Net("SENSOR_SCL"))
        sense = Net("SENSE_12V")
        _res(self, "R_SENSE_HI", "33k", self.v12, sense)
        _res(self, "R_SENSE_LO", "10k", sense, self.gnd)
        _cap(self, "C_SENSE", "100nF", sense, self.gnd)
        led = self.add(_mk("LED_STAT", LED_0805("LED_STAT")))
        a = Net("STAT_A")
        _res(self, "R_STAT", "470", Net("STAT"), a)
        led["A"] += a
        led["K"] += self.gnd
        self.p5 = self.declare_interface("p5", self.v5, self.gnd)


def build_board() -> Board:
    board = Board(size_mm=None, compile_goal="fabrication",
                  declared_supply_voltages_v={"JACK_12V": 12.0, "V12P": 11.3, "V5": 5.0, "V3V3": 3.3})
    inp, mcu, fld, coil, aux = Input(), Mcu(), FieldInput(), CoilDriver(), Aux()
    for m in (inp, mcu, fld, coil, aux):
        board.add_module(m)
    for iface in (mcu.pwr, fld.pwr, aux.p5):
        board.connect(inp.p5, iface)
    board.connect(inp.p12, coil.p12)
    for name, net in (("JACK_12V", inp.vjack), ("V12P", inp.v12), ("V5", inp.v5), ("V3V3", inp.v33), ("GND", inp.gnd)):
        board.declare_power_rail(name, net)
    board.declare_rail_conversion("V12P", "V5", efficiency=0.42)  # linear: 5 / 11.3
    board.declare_rail_conversion("V5", "V3V3", efficiency=0.66)
    board.set_net_current("V12P", 0.35, note="coil 200 mA + logic")
    board.set_net_current("V5", 0.12)
    board.set_net_current("V3V3", 0.03)
    board.declare_copper_pour_intent(inp.gnd, layer="B.Cu", purpose="ground")
    return board


board = build_board()

if __name__ == "__main__":
    board.compile(project_name="rugged_12v_io", generate_bom=True, export_schematic=False, auto_route=False)

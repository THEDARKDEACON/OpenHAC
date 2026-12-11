"""Held-out board: bridge-sensor acquisition: AD620 in-amp -> ADS1115 ADC, MCP4725 DAC out.

Not developed against. What it brings that the dev boards do not: an analog supply (AVDD) fed
from 3.3 V through a ferrite, a 5 V in-amp whose V- is ground, high-impedance analog nets
next to an I2C bus and an MCU, a reference divider, and analog outputs to a terminal header.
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
    AD620,
    ADS1115,
    AMS1117_33,
    C_0603,
    C_0805,
    FERRITE_0805,
    HEADER_1x04,
    HEADER_1x06,
    LMV358,
    MCP4725,
    R_0805,
    STM32F103C8,
    USB_C_HRO,
    XTAL_8MHZ,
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


class Supply(Module):
    def __init__(self) -> None:
        super().__init__("Supply")
        self.v5, self.v33, self.avdd, self.gnd = Net("5V0"), Net("3V3D"), Net("AVDD"), Net("GND")
        u = self.add(_mk("J_USB", USB_C_HRO))
        for p in ("A4", "A9", "B4", "B9"):
            u[p] += self.v5
        for p in ("A1", "A12", "B1", "B12", "SH"):
            u[p] += self.gnd
        for p, n in (("A5", "CC_A"), ("B5", "CC_B")):
            u[p] += Net(n)
            _res(self, f"R_{n}", "5.1k", Net(n), self.gnd)
        u.nc_unused_pins()
        ldo = self.add(_mk("U_LDO", AMS1117_33))
        ldo["VIN"] += self.v5
        ldo["VOUT"] += self.v33
        ldo["GND"] += self.gnd
        _cap(self, "C_5V", "10uF", self.v5, self.gnd, small=False)
        _cap(self, "C_3V3", "10uF", self.v33, self.gnd, small=False)
        fb = self.add(_mk("FB_AVDD", FERRITE_0805("FB_AVDD")))
        fb[1] += self.v33
        fb[2] += self.avdd
        _cap(self, "C_AVDD_10U", "10uF", self.avdd, self.gnd, small=False)
        _cap(self, "C_AVDD_100N", "100nF", self.avdd, self.gnd)
        self.p5 = self.declare_interface("p5", self.v5, self.gnd)
        self.p33 = self.declare_interface("p33", self.v33, self.gnd)
        self.pa = self.declare_interface("pa", self.avdd, self.gnd)


class FrontEnd(Module):
    """Bridge excitation from AVDD, AD620 gain ~100, LMV358 buffers the reference and the output."""

    def __init__(self) -> None:
        super().__init__("FrontEnd")
        self.v5, self.avdd, self.gnd = Net("5V0"), Net("AVDD"), Net("GND")
        hdr = self.add(_mk("J_BRIDGE", HEADER_1x04))
        exc, sp, sn = Net("BRIDGE_EXC"), Net("BRIDGE_P"), Net("BRIDGE_N")
        hdr[1] += exc
        hdr[2] += sp
        hdr[3] += sn
        hdr[4] += self.gnd
        _res(self, "R_EXC", "10", self.avdd, exc)
        inp, inn = Net("INA_P"), Net("INA_N")
        _res(self, "R_INP", "1k", sp, inp)
        _res(self, "R_INN", "1k", sn, inn)
        _cap(self, "C_INDIFF", "10nF", inp, inn)
        a = self.add(_mk("U_INA", AD620))
        a["INP"] += inp
        a["INN"] += inn
        rg1, rg2 = Net("RG1"), Net("RG2")
        a["RG1"] += rg1
        a["RG2"] += rg2
        _res(self, "R_GAIN", "499", rg1, rg2)
        a["VSP"] += self.v5
        a["VSM"] += self.gnd
        vref, ina_out = Net("VREF_MID"), Net("INA_OUT")
        a["REF"] += vref
        a["OUT"] += ina_out
        _cap(self, "C_INA_5V", "100nF", self.v5, self.gnd)
        div = Net("VREF_DIV")
        _res(self, "R_REF_HI", "10k", self.avdd, div)
        _res(self, "R_REF_LO", "10k", div, self.gnd)
        _cap(self, "C_REF", "1uF", div, self.gnd)
        o = self.add(_mk("U_BUF", LMV358))
        o["INA+"] += div
        o["INA-"] += vref
        o["OUTA"] += vref
        ain0 = Net("AIN0")
        _res(self, "R_AAF", "1k", ina_out, Net("AAF"))
        _cap(self, "C_AAF", "100nF", Net("AAF"), self.gnd)
        o["INB+"] += Net("AAF")
        o["INB-"] += ain0
        o["OUTB"] += ain0
        o["V+"] += self.avdd
        o["V-"] += self.gnd
        _cap(self, "C_BUF", "100nF", self.avdd, self.gnd)
        self.p5 = self.declare_interface("p5", self.v5, self.gnd)
        self.pa = self.declare_interface("pa", self.avdd, self.gnd)


class Converters(Module):
    def __init__(self) -> None:
        super().__init__("Converters")
        self.avdd, self.v33, self.gnd = Net("AVDD"), Net("3V3D"), Net("GND")
        sda, scl = Net("I2C_SDA"), Net("I2C_SCL")
        adc = self.add(_mk("U_ADC", ADS1115))
        adc["VDD"] += self.avdd
        adc["GND"] += self.gnd
        adc["AIN0"] += Net("AIN0")
        adc["AIN1"] += Net("VREF_MID")
        adc["AIN2"] += Net("BRIDGE_EXC")
        adc["AIN3"] += self.gnd
        adc["ADDR"] += self.gnd
        adc["SDA"] += sda
        adc["SCL"] += scl
        adc.nc_unused_pins()
        _cap(self, "C_ADC", "100nF", self.avdd, self.gnd)
        dac = self.add(_mk("U_DAC", MCP4725))
        dac["VDD"] += self.v33
        dac["VSS"] += self.gnd
        dac["SDA"] += sda
        dac["SCL"] += scl
        dac["A0"] += self.gnd
        aout = Net("AOUT")
        dac["VOUT"] += aout
        _cap(self, "C_DAC", "100nF", self.v33, self.gnd)
        out = self.add(_mk("J_AOUT", HEADER_1x04))
        out[1] += aout
        out[2] += self.gnd
        out[3] += Net("AIN0")
        out[4] += self.gnd
        _res(self, "R_SDA", "4.7k", self.v33, sda)
        _res(self, "R_SCL", "4.7k", self.v33, scl)
        self.p33 = self.declare_interface("p33", self.v33, self.gnd)
        self.pa = self.declare_interface("pa", self.avdd, self.gnd)


class Mcu(Module):
    def __init__(self) -> None:
        super().__init__("Mcu")
        self.v33, self.gnd = Net("3V3D"), Net("GND")
        u = self.add(_mk("U_MCU", STM32F103C8))
        for p in ("VDD_1", "VDD_2", "VDD_3", "VDDA", "VBAT"):
            u[p] += self.v33
        for p in ("VSS_1", "VSS_2", "VSS_3", "VSSA"):
            u[p] += self.gnd
        for k in range(4):
            _cap(self, f"C_MCU_{k}", "100nF", self.v33, self.gnd)
        nrst, boot0 = Net("NRST"), Net("BOOT0")
        u["NRST"] += nrst
        _res(self, "R_NRST", "10k", self.v33, nrst)
        u["BOOT0"] += boot0
        _res(self, "R_BOOT0", "10k", boot0, self.gnd)
        oi, oo = Net("OSC_IN"), Net("OSC_OUT")
        y = self.add(_mk("Y_MCU", XTAL_8MHZ))
        y[1] += oi
        y[3] += oo
        y[2] += self.gnd
        y[4] += self.gnd
        u["PD0"] += oi
        u["PD1"] += oo
        _cap(self, "C_Y1", "20pF", oi, self.gnd)
        _cap(self, "C_Y2", "20pF", oo, self.gnd)
        u["PB6"] += Net("I2C_SCL")
        u["PB7"] += Net("I2C_SDA")
        tx, rx, dio, clk = Net("UART_TX"), Net("UART_RX"), Net("SWDIO"), Net("SWCLK")
        u["PA9"] += tx
        u["PA10"] += rx
        u["PA13"] += dio
        u["PA14"] += clk
        h = self.add(_mk("J_DEBUG", HEADER_1x06))
        for k, n in enumerate((self.v33, dio, clk, tx, rx, self.gnd), start=1):
            h[k] += n
        u.nc_unused_pins()
        self.p33 = self.declare_interface("p33", self.v33, self.gnd)


def build_board() -> Board:
    board = Board(size_mm=None, compile_goal="fabrication",
                  declared_supply_voltages_v={"5V0": 5.0, "3V3D": 3.3, "AVDD": 3.3})
    sup, fe, cv, mcu = Supply(), FrontEnd(), Converters(), Mcu()
    for m in (sup, fe, cv, mcu):
        board.add_module(m)
    board.connect(sup.p5, fe.p5)
    board.connect(sup.pa, fe.pa)
    board.connect(sup.pa, cv.pa)
    board.connect(sup.p33, cv.p33)
    board.connect(sup.p33, mcu.p33)
    for name, net in (("5V0", sup.v5), ("3V3D", sup.v33), ("AVDD", sup.avdd), ("GND", sup.gnd)):
        board.declare_power_rail(name, net)
    board.declare_rail_conversion("5V0", "3V3D")
    board.set_net_current("5V0", 0.15)
    board.set_net_current("3V3D", 0.1)
    board.set_net_current("AVDD", 0.02)
    board.declare_copper_pour_intent(sup.gnd, layer="B.Cu", purpose="ground")
    return board


board = build_board()

if __name__ == "__main__":
    board.compile(project_name="analog_daq", generate_bom=True, export_schematic=False, auto_route=False)

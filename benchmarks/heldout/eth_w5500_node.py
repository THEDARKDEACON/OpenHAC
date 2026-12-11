"""Held-out board: STM32F103 + W5500 Ethernet controller + RJ45 magjack, USB-C powered.

Not developed against. What it brings that the dev boards do not: two 100-ohm differential
pairs (Ethernet TX/RX) with centre-tap terminations, a 25+ MHz SPI bus between two ICs, an
8 MHz crystal, and a connector shield.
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
    C_0603,
    C_0805,
    HEADER_1x04,
    LED_0805,
    R_0805,
    RJ45_MAGJACK,
    STM32F103C8,
    USB_C_HRO,
    W5500,
    XTAL_8MHZ,
    mk_component as _mk,
)


def _cap(m: Module, name: str, val: str, a: Net, b: Net, small: bool = True):
    c = m.add(_mk(name, (C_0603 if small else C_0805)(name, val)))
    c[1] += a
    c[2] += b
    return c


def _res(m: Module, name: str, val: str, a: Net, b: Net):
    r = m.add(_mk(name, R_0805(name, val)))
    r[1] += a
    r[2] += b
    return r


class Power(Module):
    def __init__(self) -> None:
        super().__init__("Power")
        self.vbus, self.v33, self.gnd = Net("VBUS"), Net("+3V3"), Net("GND")
        self.usb = self.add(_mk("USB_C_PWR", USB_C_HRO))
        for p in ("A4", "A9", "B4", "B9"):
            self.usb[p] += self.vbus
        for p in ("A1", "A12", "B1", "B12", "SH"):
            self.usb[p] += self.gnd
        cc1, cc2 = Net("CC1"), Net("CC2")
        self.usb["A5"] += cc1
        self.usb["B5"] += cc2
        _res(self, "R_CC1", "5.1k", cc1, self.gnd)
        _res(self, "R_CC2", "5.1k", cc2, self.gnd)
        self.usb.nc_unused_pins()
        self.ldo = self.add(_mk("LDO_3V3", AMS1117_33))
        self.ldo["VIN"] += self.vbus
        self.ldo["VOUT"] += self.v33
        self.ldo["GND"] += self.gnd
        _cap(self, "C_VIN", "10uF", self.vbus, self.gnd, small=False)
        _cap(self, "C_VOUT", "22uF", self.v33, self.gnd, small=False)
        self.out = self.declare_interface("p33", self.v33, self.gnd)


class Mcu(Module):
    def __init__(self) -> None:
        super().__init__("Mcu")
        self.v33, self.gnd = Net("+3V3"), Net("GND")
        self.sck, self.miso, self.mosi, self.cs = Net("SPI_SCK"), Net("SPI_MISO"), Net("SPI_MOSI"), Net("ETH_CS")
        self.rst, self.led = Net("ETH_RST"), Net("LINK_LED")
        u = self.mcu = self.add(_mk("STM32", STM32F103C8))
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
        osc_in, osc_out = Net("OSC_IN"), Net("OSC_OUT")
        x = self.add(_mk("Y_8M", XTAL_8MHZ))
        x[1] += osc_in
        x[3] += osc_out
        x[2] += self.gnd
        x[4] += self.gnd
        u["PD0"] += osc_in
        u["PD1"] += osc_out
        _cap(self, "C_X1", "20pF", osc_in, self.gnd)
        _cap(self, "C_X2", "20pF", osc_out, self.gnd)
        u["PA5"] += self.sck
        u["PA6"] += self.miso
        u["PA7"] += self.mosi
        u["PA4"] += self.cs
        u["PB0"] += self.rst
        u["PB1"] += self.led
        swdio, swclk = Net("SWDIO"), Net("SWCLK")
        u["PA13"] += swdio
        u["PA14"] += swclk
        swd = self.add(_mk("J_SWD", HEADER_1x04))
        swd[1] += self.v33
        swd[2] += swdio
        swd[3] += swclk
        swd[4] += self.gnd
        u.nc_unused_pins()
        self.pwr = self.declare_interface("p33", self.v33, self.gnd)


class Ethernet(Module):
    def __init__(self) -> None:
        super().__init__("Ethernet")
        self.v33, self.gnd = Net("+3V3"), Net("GND")
        self.txp, self.txn, self.rxp, self.rxn = Net("ETH_TXP"), Net("ETH_TXN"), Net("ETH_RXP"), Net("ETH_RXN")
        w = self.phy = self.add(_mk("W5500", W5500))
        w["VDD"] += self.v33
        w["VDD2"] += self.v33
        w["GND"] += self.gnd
        w["GND2"] += self.gnd
        w["SCLK"] += Net("SPI_SCK")
        w["MISO"] += Net("SPI_MISO")
        w["MOSI"] += Net("SPI_MOSI")
        w["SCS"] += Net("ETH_CS")
        rst = Net("ETH_RST")
        w["RST"] += rst
        _res(self, "R_ETH_RST", "10k", self.v33, rst)
        w["TXP"] += self.txp
        w["TXN"] += self.txn
        w["RXP"] += self.rxp
        w["RXN"] += self.rxn
        w.nc_unused_pins()
        for k in range(2):
            _cap(self, f"C_W_{k}", "100nF", self.v33, self.gnd)
        _cap(self, "C_W_BULK", "10uF", self.v33, self.gnd, small=False)
        # Centre-tapped terminations, 49.9 ohm per line.
        for tag, p, n in (("TX", self.txp, self.txn), ("RX", self.rxp, self.rxn)):
            ct = Net(f"ETH_{tag}_CT")
            _res(self, f"R_{tag}P_49", "49.9", p, ct)
            _res(self, f"R_{tag}N_49", "49.9", n, ct)
            _cap(self, f"C_{tag}_CT", "10nF", ct, self.gnd)
        j = self.jack = self.add(_mk("J_RJ45", RJ45_MAGJACK))
        j["TD_P"] += self.txp
        j["TD_N"] += self.txn
        j["RD_P"] += self.rxp
        j["RD_N"] += self.rxn
        j[9] += self.gnd
        j[10] += self.gnd
        j["VCC_LED"] += self.v33
        led_k = Net("LINK_LED")
        _res(self, "R_LINK", "330", j["LED"], led_k)
        shield = Net("ETH_SHIELD")
        j["SH"] += shield
        _cap(self, "C_SHIELD", "1nF", shield, self.gnd, small=False)
        _res(self, "R_SHIELD", "1M", shield, self.gnd)
        j.nc_unused_pins()
        self.pwr = self.declare_interface("p33", self.v33, self.gnd)


class Status(Module):
    def __init__(self) -> None:
        super().__init__("Status")
        self.v33, self.gnd = Net("+3V3"), Net("GND")
        led = self.add(_mk("LED_PWR", LED_0805("LED_PWR")))
        a = Net("LED_PWR_A")
        _res(self, "R_LED_PWR", "1k", self.v33, a)
        led["A"] += a
        led["K"] += self.gnd
        self.pwr = self.declare_interface("p33", self.v33, self.gnd)


def build_board() -> Board:
    board = Board(size_mm=None, compile_goal="fabrication", declared_supply_voltages_v={"VBUS": 5.0, "+3V3": 3.3})
    pwr, mcu, eth, st = Power(), Mcu(), Ethernet(), Status()
    for m in (pwr, mcu, eth, st):
        board.add_module(m)
    for iface in (mcu.pwr, eth.pwr, st.pwr):
        board.connect(pwr.out, iface)
    board.declare_power_rail("VBUS", pwr.vbus)
    board.declare_power_rail("+3V3", pwr.v33)
    board.declare_power_rail("GND", pwr.gnd)
    board.declare_rail_conversion("VBUS", "+3V3")
    board.set_net_current("VBUS", 0.4, note="W5500 132 mA typ + MCU")
    board.set_net_current("+3V3", 0.35)
    board.declare_diff_pair(eth.txp, eth.txn, zdiff=100.0, length_match_mm=0.5, name="ETH_TX")
    board.declare_diff_pair(eth.rxp, eth.rxn, zdiff=100.0, length_match_mm=0.5, name="ETH_RX")
    board.declare_copper_pour_intent(pwr.gnd, layer="B.Cu", purpose="ground")
    return board


board = build_board()

if __name__ == "__main__":
    board.compile(project_name="eth_w5500_node", generate_bom=True, export_schematic=False, auto_route=False)

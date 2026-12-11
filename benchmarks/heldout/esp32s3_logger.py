"""Held-out board: ESP32-S3 data logger with SPI flash, microSD, OLED and a CH340C USB-UART.

Not developed against. What it brings that the dev boards do not: a USB full-speed pair into a
USB-UART bridge (90 ohm intent), two fast SPI buses (flash up to 80 MHz, microSD 25 MHz) from
one module, an RF module with its keep-out, and auto-program transistors on EN/IO0.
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
    CH340C,
    ESP32_S3_WROOM1,
    MICROSD,
    Q_2N7002,
    R_0805,
    SSD1306_OLED,
    SW_TACT,
    USB_C_HRO,
    W25Q32JVSS,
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


class UsbUart(Module):
    def __init__(self) -> None:
        super().__init__("UsbUart")
        self.vbus, self.v33, self.gnd = Net("USB_5V"), Net("VDD33"), Net("GND")
        self.dp, self.dm = Net("USB_DP"), Net("USB_DM")
        u = self.add(_mk("J_USBC", USB_C_HRO))
        for p in ("A4", "A9", "B4", "B9"):
            u[p] += self.vbus
        for p in ("A1", "A12", "B1", "B12", "SH"):
            u[p] += self.gnd
        u["A6"] += self.dp
        u["B7"] += self.dp
        u["A7"] += self.dm
        u["B6"] += self.dm
        for p, n in (("A5", "CC1"), ("B5", "CC2")):
            u[p] += Net(n)
            _res(self, f"R_{n}", "5.1k", Net(n), self.gnd)
        u.nc_unused_pins()
        b = self.add(_mk("U_CH340", CH340C))
        b["VCC"] += self.v33
        b["V3"] += self.v33
        b["GND"] += self.gnd
        b["UD+"] += self.dp
        b["UD-"] += self.dm
        b["TXD"] += Net("U0RXD")
        b["RXD"] += Net("U0TXD")
        dtr, rts = Net("DTR"), Net("RTS")
        b["DTR"] += dtr
        b["RTS"] += rts
        b.nc_unused_pins()
        _cap(self, "C_CH340", "100nF", self.v33, self.gnd)
        # Classic auto-program: DTR/RTS cross-coupled into EN and IO0.
        en, io0 = Net("ESP_EN"), Net("ESP_IO0")
        for tag, g, d, s in (("Q_EN", Net("Q_EN_G"), en, rts), ("Q_IO0", Net("Q_IO0_G"), io0, dtr)):
            q = self.add(_mk(tag, Q_2N7002))
            q["G"] += g
            q["D"] += d
            q["S"] += s
            _res(self, f"R_{tag}_G", "10k", dtr if tag == "Q_EN" else rts, g)
        self.p5 = self.declare_interface("p5", self.vbus, self.gnd)
        self.p33 = self.declare_interface("p33", self.v33, self.gnd)


class Power(Module):
    def __init__(self) -> None:
        super().__init__("Power")
        self.vbus, self.v33, self.gnd = Net("USB_5V"), Net("VDD33"), Net("GND")
        ldo = self.add(_mk("U_LDO", AMS1117_33))
        ldo["VIN"] += self.vbus
        ldo["VOUT"] += self.v33
        ldo["GND"] += self.gnd
        _cap(self, "C_IN", "10uF", self.vbus, self.gnd, small=False)
        _cap(self, "C_OUT", "22uF", self.v33, self.gnd, small=False)
        self.p5 = self.declare_interface("p5", self.vbus, self.gnd)
        self.p33 = self.declare_interface("p33", self.v33, self.gnd)


class Module_(Module):
    def __init__(self) -> None:
        super().__init__("Esp")
        self.v33, self.gnd = Net("VDD33"), Net("GND")
        e = self.add(_mk("U_ESP", ESP32_S3_WROOM1))
        e["3V3"] += self.v33
        for p in (1, 40, 41):
            e[p] += self.gnd
        en, io0 = Net("ESP_EN"), Net("ESP_IO0")
        e["EN"] += en
        e["IO0"] += io0
        _res(self, "R_EN", "10k", self.v33, en)
        _cap(self, "C_EN", "1uF", en, self.gnd)
        _res(self, "R_IO0", "10k", self.v33, io0)
        sw = self.add(_mk("SW_BOOT", SW_TACT))
        sw[1] += io0
        sw[2] += self.gnd
        e["RXD0"] += Net("U0RXD")
        e["TXD0"] += Net("U0TXD")
        # Flash on FSPI-capable pins, SD on a second SPI.
        for pin, net in (("IO10", "FL_CS"), ("IO11", "FL_MOSI"), ("IO12", "FL_CLK"), ("IO13", "FL_MISO"),
                         ("IO35", "SD_CS"), ("IO36", "SD_CLK"), ("IO37", "SD_MOSI"), ("IO38", "SD_MISO"),
                         ("IO8", "OLED_SDA"), ("IO9", "OLED_SCL"), ("IO4", "SD_DET")):
            e[pin] += Net(net)
        e.nc_unused_pins()
        _cap(self, "C_ESP_10U", "10uF", self.v33, self.gnd, small=False)
        _cap(self, "C_ESP_100N", "100nF", self.v33, self.gnd)
        self.p33 = self.declare_interface("p33", self.v33, self.gnd)


class Storage(Module):
    def __init__(self) -> None:
        super().__init__("Storage")
        self.v33, self.gnd = Net("VDD33"), Net("GND")
        f = self.add(_mk("U_FLASH", W25Q32JVSS))
        f["VCC"] += self.v33
        f["GND"] += self.gnd
        f["CS"] += Net("FL_CS")
        f["DI"] += Net("FL_MOSI")
        f["DO"] += Net("FL_MISO")
        f["CLK"] += Net("FL_CLK")
        f["WP"] += self.v33
        f["HOLD"] += self.v33
        _res(self, "R_FL_CS", "10k", self.v33, Net("FL_CS"))
        _cap(self, "C_FLASH", "100nF", self.v33, self.gnd)
        sd = self.add(_mk("J_SD", MICROSD))
        sd["VDD"] += self.v33
        sd["VSS"] += self.gnd
        sd["DAT3_CS"] += Net("SD_CS")
        sd["CMD_DI"] += Net("SD_MOSI")
        sd["DAT0_DO"] += Net("SD_MISO")
        sd["CLK"] += Net("SD_CLK")
        sd["CD"] += Net("SD_DET")
        for n, pin in (("SD_CS", "DAT3_CS"), ("SD_MOSI", "CMD_DI"), ("SD_MISO", "DAT0_DO"), ("SD_DET", "CD")):
            _res(self, f"R_PU_{n}", "47k", self.v33, Net(n))
        sd.nc_unused_pins()
        _cap(self, "C_SD", "10uF", self.v33, self.gnd, small=False)
        oled = self.add(_mk("J_OLED", SSD1306_OLED))
        oled["VIN"] += self.v33
        oled["GND"] += self.gnd
        oled["SDA"] += Net("OLED_SDA")
        oled["SCL"] += Net("OLED_SCL")
        oled.nc_unused_pins()
        _res(self, "R_OLED_SDA", "4.7k", self.v33, Net("OLED_SDA"))
        _res(self, "R_OLED_SCL", "4.7k", self.v33, Net("OLED_SCL"))
        self.p33 = self.declare_interface("p33", self.v33, self.gnd)


def build_board() -> Board:
    board = Board(size_mm=None, compile_goal="fabrication", declared_supply_voltages_v={"USB_5V": 5.0, "VDD33": 3.3})
    uu, pw, esp, st = UsbUart(), Power(), Module_(), Storage()
    for m in (uu, pw, esp, st):
        board.add_module(m)
    board.connect(uu.p5, pw.p5)
    for iface in (uu.p33, esp.p33, st.p33):
        board.connect(pw.p33, iface)
    for name, net in (("USB_5V", pw.vbus), ("VDD33", pw.v33), ("GND", pw.gnd)):
        board.declare_power_rail(name, net)
    board.declare_rail_conversion("USB_5V", "VDD33")
    board.set_net_current("USB_5V", 0.5)
    board.set_net_current("VDD33", 0.5, note="ESP32-S3 Wi-Fi TX peaks")
    board.declare_diff_pair(uu.dp, uu.dm, zdiff=90.0, length_match_mm=1.0, name="USB")
    board.declare_copper_pour_intent(pw.gnd, layer="B.Cu", purpose="ground")
    return board


board = build_board()

if __name__ == "__main__":
    board.compile(project_name="esp32s3_logger", generate_bom=True, export_schematic=False, auto_route=False)

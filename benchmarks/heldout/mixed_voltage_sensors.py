"""Held-out board: 3.3 V MCU talking to a 1.8 V sensor domain through a level translator.

Not developed against. What it brings that the dev boards do not: a second regulator in
cascade (5 V -> 3.3 V -> 1.8 V), a translator with supply pins on both domains, an I2C mux
fanning one bus into four, an RTC with a backup-battery header, and a sensor whose VDDIO is on
the 1.8 V domain while its core runs at 3.3 V.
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
    AMS1117_18,
    AMS1117_33,
    BMP280,
    C_0603,
    C_0805,
    DS3231M,
    HEADER_1x04,
    HEADER_1x06,
    MPU6050,
    PCA9548A,
    R_0805,
    STM32F103C8,
    TXS0108E,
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


class Rails(Module):
    def __init__(self) -> None:
        super().__init__("Rails")
        self.v5, self.v33, self.v18, self.gnd = Net("VUSB"), Net("V3P3"), Net("V1P8"), Net("GND")
        u = self.add(_mk("J_PWR", USB_C_HRO))
        for p in ("A4", "A9", "B4", "B9"):
            u[p] += self.v5
        for p in ("A1", "A12", "B1", "B12", "SH"):
            u[p] += self.gnd
        for p, n in (("A5", "CC1"), ("B5", "CC2")):
            u[p] += Net(n)
            _res(self, f"R_{n}", "5.1k", Net(n), self.gnd)
        u.nc_unused_pins()
        a = self.add(_mk("U_3V3", AMS1117_33))
        a["VIN"] += self.v5
        a["VOUT"] += self.v33
        a["GND"] += self.gnd
        b = self.add(_mk("U_1V8", AMS1117_18))
        b["VIN"] += self.v33
        b["VOUT"] += self.v18
        b["GND"] += self.gnd
        for name, n in (("C_5V", self.v5), ("C_3V3", self.v33), ("C_1V8", self.v18)):
            _cap(self, name, "10uF", n, self.gnd, small=False)
        self.p33 = self.declare_interface("p33", self.v33, self.gnd)
        self.p18 = self.declare_interface("p18", self.v18, self.gnd)


class Host(Module):
    def __init__(self) -> None:
        super().__init__("Host")
        self.v33, self.gnd = Net("V3P3"), Net("GND")
        u = self.add(_mk("U_HOST", STM32F103C8))
        for p in ("VDD_1", "VDD_2", "VDD_3", "VDDA", "VBAT"):
            u[p] += self.v33
        for p in ("VSS_1", "VSS_2", "VSS_3", "VSSA"):
            u[p] += self.gnd
        for k in range(4):
            _cap(self, f"C_HOST_{k}", "100nF", self.v33, self.gnd)
        nrst, boot0 = Net("NRST"), Net("BOOT0")
        u["NRST"] += nrst
        _res(self, "R_NRST", "10k", self.v33, nrst)
        u["BOOT0"] += boot0
        _res(self, "R_BOOT0", "10k", boot0, self.gnd)
        oi, oo = Net("HSE_IN"), Net("HSE_OUT")
        y = self.add(_mk("Y_HSE", XTAL_8MHZ))
        y[1] += oi
        y[3] += oo
        y[2] += self.gnd
        y[4] += self.gnd
        u["PD0"] += oi
        u["PD1"] += oo
        _cap(self, "C_HSE1", "20pF", oi, self.gnd)
        _cap(self, "C_HSE2", "20pF", oo, self.gnd)
        u["PB6"] += Net("SCL_3V3")
        u["PB7"] += Net("SDA_3V3")
        u["PB12"] += Net("SPI18_CS_3V3")
        u["PB13"] += Net("SPI18_SCK_3V3")
        u["PB14"] += Net("SPI18_MISO_3V3")
        u["PB15"] += Net("SPI18_MOSI_3V3")
        u["PA0"] += Net("IMU_INT_3V3")
        u["PA8"] += Net("TRANS_OE")
        dio, clk = Net("SWDIO"), Net("SWCLK")
        u["PA13"] += dio
        u["PA14"] += clk
        h = self.add(_mk("J_SWD", HEADER_1x04))
        for k, n in enumerate((self.v33, dio, clk, self.gnd), start=1):
            h[k] += n
        u.nc_unused_pins()
        self.p33 = self.declare_interface("p33", self.v33, self.gnd)


class Translator(Module):
    def __init__(self) -> None:
        super().__init__("Translator")
        self.v33, self.v18, self.gnd = Net("V3P3"), Net("V1P8"), Net("GND")
        t = self.add(_mk("U_TXS", TXS0108E))
        t["VCCA"] += self.v18  # A side is the lower supply
        t["VCCB"] += self.v33
        t["GND"] += self.gnd
        oe = Net("TRANS_OE")
        t["OE"] += oe
        _res(self, "R_OE_PD", "100k", oe, self.gnd)
        pairs = (("SPI18_CS", 1), ("SPI18_SCK", 2), ("SPI18_MISO", 3), ("SPI18_MOSI", 4), ("IMU_INT", 5))
        for name, k in pairs:
            t[f"A{k}"] += Net(f"{name}_1V8")
            t[f"B{k}"] += Net(f"{name}_3V3")
        t.nc_unused_pins()
        _cap(self, "C_TXS_A", "100nF", self.v18, self.gnd)
        _cap(self, "C_TXS_B", "100nF", self.v33, self.gnd)
        self.p33 = self.declare_interface("p33", self.v33, self.gnd)
        self.p18 = self.declare_interface("p18", self.v18, self.gnd)


class Sensors(Module):
    def __init__(self) -> None:
        super().__init__("Sensors")
        self.v33, self.v18, self.gnd = Net("V3P3"), Net("V1P8"), Net("GND")
        scl, sda = Net("SCL_3V3"), Net("SDA_3V3")
        _res(self, "R_SCL", "2.2k", self.v33, scl)
        _res(self, "R_SDA", "2.2k", self.v33, sda)
        mux = self.add(_mk("U_MUX", PCA9548A))
        mux["VCC"] += self.v33
        mux["GND"] += self.gnd
        mux["SCL"] += scl
        mux["SDA"] += sda
        for a in ("A0", "A1", "A2"):
            mux[a] += self.gnd
        rst = Net("MUX_RST")
        mux["RESET"] += rst
        _res(self, "R_MUX_RST", "10k", self.v33, rst)
        _cap(self, "C_MUX", "100nF", self.v33, self.gnd)
        ch = []
        for k in range(4):
            sd, sc = Net(f"SD{k}"), Net(f"SC{k}")
            mux[f"SD{k}"] += sd
            mux[f"SC{k}"] += sc
            _res(self, f"R_SD{k}", "4.7k", self.v33, sd)
            _res(self, f"R_SC{k}", "4.7k", self.v33, sc)
            ch.append((sd, sc))
        mux.nc_unused_pins()
        imu = self.add(_mk("U_IMU", MPU6050))
        imu["VDD"] += self.v33
        imu["VDDIO"] += self.v18
        imu["GND"] += self.gnd
        imu["SDA"] += ch[0][0]
        imu["SCL"] += ch[0][1]
        imu["AD0"] += self.gnd
        imu.nc_unused_pins()
        _cap(self, "C_IMU_VDD", "100nF", self.v33, self.gnd)
        _cap(self, "C_IMU_IO", "100nF", self.v18, self.gnd)
        baro = self.add(_mk("U_BARO", BMP280))
        baro["VDD"] += self.v33
        baro["VDDIO"] += self.v33
        baro[1] += self.gnd
        baro[7] += self.gnd
        baro["SDI"] += ch[1][0]
        baro["SCK"] += ch[1][1]
        baro["CSB"] += self.v33
        baro.nc_unused_pins()
        _cap(self, "C_BARO", "100nF", self.v33, self.gnd)
        rtc = self.add(_mk("U_RTC", DS3231M))
        rtc["VCC"] += self.v33
        for p in ("GND", "GND5", "GND6", "GND7", "GND8", "GND9", "GND10", "GND11", "GND12"):
            rtc[p] += self.gnd
        vbat = Net("RTC_VBAT")
        rtc["VBAT"] += vbat
        rtc["SDA"] += ch[2][0]
        rtc["SCL"] += ch[2][1]
        rtc.nc_unused_pins()
        _cap(self, "C_RTC", "100nF", self.v33, self.gnd)
        bat = self.add(_mk("J_BAT", HEADER_1x04))
        bat[1] += vbat
        bat[2] += self.gnd
        bat[3] += ch[3][0]
        bat[4] += ch[3][1]
        spi = self.add(_mk("J_SPI18", HEADER_1x06))
        for k, n in enumerate((self.v18, Net("SPI18_CS_1V8"), Net("SPI18_SCK_1V8"), Net("SPI18_MISO_1V8"),
                               Net("SPI18_MOSI_1V8"), self.gnd), start=1):
            spi[k] += n
        _res(self, "R_IMU_INT", "10k", self.v18, Net("IMU_INT_1V8"))
        self.p33 = self.declare_interface("p33", self.v33, self.gnd)
        self.p18 = self.declare_interface("p18", self.v18, self.gnd)


def build_board() -> Board:
    board = Board(size_mm=None, compile_goal="fabrication", declared_supply_voltages_v={"VUSB": 5.0, "V3P3": 3.3,
                                                                                       "V1P8": 1.8})
    r, h, t, s = Rails(), Host(), Translator(), Sensors()
    for m in (r, h, t, s):
        board.add_module(m)
    for iface in (h.p33, t.p33, s.p33):
        board.connect(r.p33, iface)
    for iface in (t.p18, s.p18):
        board.connect(r.p18, iface)
    for name, net in (("VUSB", r.v5), ("V3P3", r.v33), ("V1P8", r.v18), ("GND", r.gnd)):
        board.declare_power_rail(name, net)
    board.declare_rail_conversion("VUSB", "V3P3")
    board.declare_rail_conversion("V3P3", "V1P8")
    board.set_net_current("VUSB", 0.2)
    board.set_net_current("V3P3", 0.12)
    board.set_net_current("V1P8", 0.02)
    board.declare_copper_pour_intent(r.gnd, layer="B.Cu", purpose="ground")
    return board


board = build_board()

if __name__ == "__main__":
    board.compile(project_name="mixed_voltage_sensors", generate_bom=True, export_schematic=False, auto_route=False)

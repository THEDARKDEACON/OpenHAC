"""
complex_rp2040_minimal.py — the Raspberry Pi "RP2040 Minimal Design", entered as code.

The circuit is the reference board from Raspberry Pi's *Hardware design with RP2040*
(chapter 2, "Minimal design example"): a real, published, manufactured board that people
copy as the starting point for RP2040 products. It is here to test the compiler on what a
real board demands rather than on a toy:

* **0.4 mm-pitch QFN-56 with an exposed pad** (RP2040), fanned out on **2 layers** —
  the reference board is a 2-layer, 1 mm-thick PCB.
* **Many supply pins on one IC**: six IOVDD, two DVDD, USB_VDD, ADC_AVDD, VREG_VIN, each with
  its own capacitor — the decoupling-placement and schematic-row stress case.
* **An on-chip regulator**: VREG_VOUT (1.1 V) is a power *output* that feeds DVDD.
* **QSPI flash** (six fast nets that must stay short), **12 MHz crystal** with load
  capacitors and a drive-limiting series resistor, **USB full-speed** D+/D- with 27 ohm
  series terminations (90 ohm differential intent).
* **Every GPIO broken out** to two 1x20 headers plus a 3-pin SWD header: ~40 signal nets to
  route from a 7 mm package to connectors at the board edge.
* **Over 25 parts**, so the schematic goes multi-sheet by default.

Values follow the reference design: NCP1117 3.3 V LDO with 10 uF in/out, 1 uF on VREG_VIN and
VREG_VOUT, 100 nF per IOVDD/DVDD/USB_VDD/ADC_AVDD pin and on the flash, 15 pF crystal load
capacitors, 1 k crystal series resistor, 27 ohm USB series resistors, BOOTSEL button through
1 k to QSPI_SS, TESTEN tied to ground. The RUN button and the header pin-out are this
example's choice (the header order loosely follows the Pico's).

Offline pinouts and stock KiCad footprints only; no network access needed.
"""

from __future__ import annotations

import sys
from pathlib import Path

_EX = Path(__file__).resolve().parent
if str(_EX) not in sys.path:
    sys.path.insert(0, str(_EX))

import openhac.core  # noqa: F401
from openhac.core import Board
from openhac.core.base import Module
from openhac.core.net import Net

from _offline_parts import (
    C_0603,
    C_0805,
    HEADER_1x03,
    HEADER_1x20,
    NCP1117_33,
    R_0805,
    RP2040,
    SW_TACT,
    USB_MICRO_B,
    W25Q128JVS,
    XTAL_12MHZ,
    mk_component as _mk,
)

QSPI = ("QSPI_SS", "QSPI_SCLK", "QSPI_SD0", "QSPI_SD1", "QSPI_SD2", "QSPI_SD3")
GPIOS = tuple(f"GPIO{i}" for i in range(30))


class UsbMicroB(Module):
    """Micro-B receptacle with the 27 ohm series terminations next to it."""

    def __init__(self) -> None:
        super().__init__("UsbMicroB")
        self.vbus, self.gnd = Net("VBUS_5V"), Net("GND")
        self.conn_dp, self.conn_dm = Net("USB_CONN_DP"), Net("USB_CONN_DM")
        self.dp, self.dm = Net("USB_DP"), Net("USB_DM")
        self.usb = self.add(_mk("USB_MICRO_B", USB_MICRO_B))
        self.usb[1] += self.vbus
        self.usb[2] += self.conn_dm
        self.usb[3] += self.conn_dp
        self.usb[5] += self.gnd
        self.usb["SH"] += self.gnd
        self.usb.nc_unused_pins()  # ID is left open on a device-only port
        self.r_dp = self.add(_mk("R_USB_DP_27R", R_0805("R_USB_DP_27R", "27")))
        self.r_dm = self.add(_mk("R_USB_DM_27R", R_0805("R_USB_DM_27R", "27")))
        self.r_dp[1] += self.conn_dp
        self.r_dp[2] += self.dp
        self.r_dm[1] += self.conn_dm
        self.r_dm[2] += self.dm
        self.pwr = self.declare_interface("pwr_5v", self.vbus, self.gnd)
        self.data = self.declare_interface("usb", self.dp, self.dm, self.gnd)


class Ldo3V3(Module):
    """NCP1117-3.3 from VBUS with 10 uF on each side."""

    def __init__(self) -> None:
        super().__init__("Ldo3V3")
        self.vin, self.v3v3, self.gnd = Net("VBUS_5V"), Net("3V3"), Net("GND")
        self.ldo = self.add(_mk("NCP1117_3V3", NCP1117_33))
        self.ldo["VI"] += self.vin
        self.ldo["VO"] += self.v3v3
        self.ldo["GND"] += self.gnd
        self.cin = self.add(_mk("C_LDO_IN_10U", C_0805("C_LDO_IN_10U", "10uF")))
        self.cout = self.add(_mk("C_LDO_OUT_10U", C_0805("C_LDO_OUT_10U", "10uF")))
        self.cin[1] += self.vin
        self.cin[2] += self.gnd
        self.cout[1] += self.v3v3
        self.cout[2] += self.gnd
        self.pwr_in = self.declare_interface("pwr_5v", self.vin, self.gnd)
        self.pwr_out = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class Rp2040Core(Module):
    """RP2040 with every supply pin decoupled, as the reference design does it."""

    def __init__(self) -> None:
        super().__init__("Rp2040Core")
        self.v3v3, self.v1v1, self.gnd = Net("3V3"), Net("VDD_1V1"), Net("GND")
        self.mcu = self.add(_mk("RP2040", RP2040))
        m = self.mcu

        # 3.3 V domain: IOVDD x6, USB_VDD, ADC_AVDD, and the internal regulator's input.
        for i in range(1, 7):
            m[f"IOVDD_{i}"] += self.v3v3
        for pin in ("USB_VDD", "ADC_AVDD", "VREG_VIN"):
            m[pin] += self.v3v3
        # 1.1 V core: the on-chip regulator output feeds both DVDD pins.
        m["VREG_VOUT"] += self.v1v1
        m["DVDD_1"] += self.v1v1
        m["DVDD_2"] += self.v1v1
        m["GND"] += self.gnd
        m["TESTEN"] += self.gnd

        def cap(name: str, value: str, rail: Net, small: bool = True):
            c = self.add(_mk(name, (C_0603 if small else C_0805)(name, value)))
            c[1] += rail
            c[2] += self.gnd
            return c

        self.c_iovdd = [cap(f"C_IOVDD{i}_100N", "100nF", self.v3v3) for i in range(1, 7)]
        self.c_dvdd = [cap(f"C_DVDD{i}_100N", "100nF", self.v1v1) for i in (1, 2)]
        self.c_usb_vdd = cap("C_USBVDD_100N", "100nF", self.v3v3)
        self.c_adc = cap("C_AVDD_100N", "100nF", self.v3v3)
        self.c_vreg_in = cap("C_VREGIN_1U", "1uF", self.v3v3)
        self.c_vreg_out = cap("C_VREGOUT_1U", "1uF", self.v1v1)

        self.xin, self.xout = Net("XIN"), Net("XOUT")
        m["XIN"] += self.xin
        m["XOUT"] += self.xout
        self.dp, self.dm = Net("USB_DP"), Net("USB_DM")
        m["USB_DP"] += self.dp
        m["USB_DM"] += self.dm
        self.qspi = {n: Net(n) for n in QSPI}
        for n, net in self.qspi.items():
            m[n] += net
        self.swclk, self.swdio, self.run = Net("SWCLK"), Net("SWDIO"), Net("RUN")
        m["SWCLK"] += self.swclk
        m["SWDIO"] += self.swdio
        m["RUN"] += self.run
        self.gpio = {g: Net(g) for g in GPIOS}
        for g, net in self.gpio.items():
            m[g] += net

        self.pwr = self.declare_interface("pwr", self.v3v3, self.gnd)
        self.usb = self.declare_interface("usb", self.dp, self.dm, self.gnd)
        self.xtal = self.declare_interface("xtal", self.xin, self.xout, self.gnd)
        self.flash = self.declare_interface("qspi", *self.qspi.values(), self.gnd)
        self.swd = self.declare_interface("swd", self.swclk, self.swdio, self.gnd)
        self.reset = self.declare_interface("reset", self.run, self.gnd)
        self.io = self.declare_interface("gpio", *self.gpio.values(), self.gnd)


class Crystal12M(Module):
    """12 MHz ABM8 crystal: 15 pF loads, 1 k series resistor on XOUT to limit drive."""

    def __init__(self) -> None:
        super().__init__("Crystal12M")
        self.gnd, self.xin, self.xout = Net("GND"), Net("XIN"), Net("XOUT")
        self.xout_r = Net("XOUT_R")
        self.y = self.add(_mk("XTAL_12MHZ", XTAL_12MHZ))
        self.r = self.add(_mk("R_XTAL_1K", R_0805("R_XTAL_1K", "1k")))
        self.c1 = self.add(_mk("C_XIN_15P", C_0603("C_XIN_15P", "15pF")))
        self.c2 = self.add(_mk("C_XOUT_15P", C_0603("C_XOUT_15P", "15pF")))
        self.y[1] += self.xin
        self.y[3] += self.xout_r
        self.y[2] += self.gnd
        self.y[4] += self.gnd
        self.r[1] += self.xout
        self.r[2] += self.xout_r
        self.c1[1] += self.xin
        self.c1[2] += self.gnd
        self.c2[1] += self.xout_r
        self.c2[2] += self.gnd
        self.xtal = self.declare_interface("xtal", self.xin, self.xout, self.gnd)


class QspiFlash(Module):
    """W25Q128JVS boot flash and the BOOTSEL button (pulls QSPI_SS low through 1 k)."""

    def __init__(self) -> None:
        super().__init__("QspiFlash")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.qspi = {n: Net(n) for n in QSPI}
        self.flash = self.add(_mk("W25Q128JVS", W25Q128JVS))
        f = self.flash
        f["CS"] += self.qspi["QSPI_SS"]
        f["CLK"] += self.qspi["QSPI_SCLK"]
        f["DI_IO0"] += self.qspi["QSPI_SD0"]
        f["DO_IO1"] += self.qspi["QSPI_SD1"]
        f["WP_IO2"] += self.qspi["QSPI_SD2"]
        f["HOLD_IO3"] += self.qspi["QSPI_SD3"]
        f["VCC"] += self.v3v3
        f["GND"] += self.gnd
        self.c = self.add(_mk("C_FLASH_100N", C_0603("C_FLASH_100N", "100nF")))
        self.c[1] += self.v3v3
        self.c[2] += self.gnd
        self.bootsel = Net("BOOTSEL")
        self.r_boot = self.add(_mk("R_BOOTSEL_1K", R_0805("R_BOOTSEL_1K", "1k")))
        self.sw_boot = self.add(_mk("SW_BOOTSEL", SW_TACT))
        self.r_boot[1] += self.qspi["QSPI_SS"]
        self.r_boot[2] += self.bootsel
        self.sw_boot[1] += self.bootsel
        self.sw_boot[2] += self.gnd
        self.pwr = self.declare_interface("pwr", self.v3v3, self.gnd)
        self.bus = self.declare_interface("qspi", *self.qspi.values(), self.gnd)


class IoHeaders(Module):
    """Two 1x20 GPIO headers, a 3-pin SWD header and the RUN (reset) button."""

    J2 = ("GPIO0", "GPIO1", "GND", "GPIO2", "GPIO3", "GPIO4", "GPIO5", "GND", "GPIO6", "GPIO7",
          "GPIO8", "GPIO9", "GND", "GPIO10", "GPIO11", "GPIO12", "GPIO13", "GND", "GPIO14", "GPIO15")
    J3 = ("GPIO16", "GPIO17", "GND", "GPIO18", "GPIO19", "GPIO20", "GPIO21", "GND", "GPIO22", "GPIO23",
          "GPIO24", "GPIO25", "GND", "GPIO26", "GPIO27", "GPIO28", "GPIO29", "GND", "3V3", "VBUS_5V")

    def __init__(self) -> None:
        super().__init__("IoHeaders")
        self.v3v3, self.vbus, self.gnd = Net("3V3"), Net("VBUS_5V"), Net("GND")
        self.gpio = {g: Net(g) for g in GPIOS}
        self.swclk, self.swdio, self.run = Net("SWCLK"), Net("SWDIO"), Net("RUN")
        self.j2 = self.add(_mk("HDR_GPIO_A", HEADER_1x20))
        self.j3 = self.add(_mk("HDR_GPIO_B", HEADER_1x20))
        for hdr, pinout in ((self.j2, self.J2), (self.j3, self.J3)):
            for i, name in enumerate(pinout, start=1):
                hdr[i] += Net(name)
        self.swd = self.add(_mk("HDR_SWD", HEADER_1x03))
        self.swd[1] += self.swclk
        self.swd[2] += self.gnd
        self.swd[3] += self.swdio
        self.sw_run = self.add(_mk("SW_RUN", SW_TACT))
        self.sw_run[1] += self.run
        self.sw_run[2] += self.gnd
        self.pwr = self.declare_interface("pwr", self.v3v3, self.gnd)
        self.pwr_5v = self.declare_interface("pwr_5v", self.vbus, self.gnd)
        self.io = self.declare_interface("gpio", *self.gpio.values(), self.gnd)
        self.swd_if = self.declare_interface("swd", self.swclk, self.swdio, self.gnd)
        self.reset = self.declare_interface("reset", self.run, self.gnd)


def build_board() -> Board:
    board = Board(
        size_mm=None,
        layers=2,  # the reference board is 2-layer, 1.0 mm
        compile_goal="handoff",
        declared_supply_voltages_v={"VBUS_5V": 5.0, "3V3": 3.3, "VDD_1V1": 1.1},
    )
    usb, ldo = UsbMicroB(), Ldo3V3()
    core, xtal, flash, io = Rp2040Core(), Crystal12M(), QspiFlash(), IoHeaders()
    for m in (usb, ldo, core, xtal, flash, io):
        board.add_module(m)

    board.connect(usb.pwr, ldo.pwr_in)
    board.connect(usb.pwr, io.pwr_5v)
    for iface in (core.pwr, flash.pwr, io.pwr):
        board.connect(ldo.pwr_out, iface)
    board.connect(usb.data, core.usb)
    board.connect(core.xtal, xtal.xtal)
    board.connect(core.flash, flash.bus)
    board.connect(core.swd, io.swd_if)
    board.connect(core.reset, io.reset)
    board.connect(core.io, io.io)

    board.declare_power_rail("VBUS_5V", usb.vbus)
    board.declare_power_rail("3V3", ldo.v3v3)
    board.declare_power_rail("VDD_1V1", core.v1v1)
    board.declare_power_rail("GND", usb.gnd)
    # VBUS also reaches a header pin (power out); power comes in at the USB connector.
    board.declare_power_entry(usb.vbus, usb.usb)
    board.declare_power_entry(usb.gnd, usb.usb)
    board.declare_rail_conversion("VBUS_5V", "3V3", efficiency=0.66)  # linear: 3.3 / 5
    board.declare_rail_conversion("3V3", "VDD_1V1", efficiency=0.33)  # on-chip linear regulator
    board.set_net_current("VBUS_5V", 0.5, note="USB 2.0 port limit")
    board.set_net_current("3V3", 0.3, note="RP2040 + flash + header loads")
    board.set_net_current("VDD_1V1", 0.1, note="RP2040 core, both cores at full speed")

    # USB full speed: 90 ohm differential, short and matched.
    board.declare_diff_pair(usb.dp, usb.dm, zdiff=90.0, length_match_mm=0.5, name="USB", standard="usb2-fs")  # RP2040: FS
    board.route_differential_pair(usb.dp, usb.dm, target_impedance_ohms=90.0)
    board.declare_length_match_intent("usb_fs_dp_dm", usb.dp, usb.dm, tolerance_mm=0.5)

    # Layout guidance from the reference design: crystal and flash right next to the RP2040,
    # USB terminations at the connector, headers on the board edges.
    xtal.cluster_with(core)
    flash.cluster_with(core)
    board.constrain_distance_max(core, xtal, 12.0)
    board.constrain_distance_max(core, flash, 15.0)
    board.constrain_distance_min(usb, core, min_distance_mm=6.0)

    board.declare_copper_pour_intent(usb.gnd, layer="F.Cu", purpose="ground")
    board.declare_copper_pour_intent(usb.gnd, layer="B.Cu", purpose="ground")
    return board


board = build_board()

if __name__ == "__main__":
    board.compile(project_name="rp2040_minimal", generate_bom=True, export_schematic=False, auto_route=False)

"""
complex_uno_r3.py — an UNO R3-class board (the Arduino UNO R3 reference design), entered as code.

The UNO R3 schematic is published open hardware and probably the most copied
microcontroller board there is. It tests different limits from the RP2040 board:

* **Two microcontrollers**: ATmega328P in a through-hole DIP-28 socket, and an ATmega16U2
  (QFN-32, 0.5 mm pitch) as the USB-to-serial bridge, linked by 1 k series resistors, with
  the 16U2's DTR pulsing the 328P's reset through 100 nF (auto-reset).
* **Analog power path**: an LMV358 comparator watches VIN/2 against 3V3 and switches a
  P-MOSFET (FDN340P) that connects USB power to the 5 V rail only when no DC jack is present;
  the LMV358's second half buffers the D13 "L" LED. A **multi-unit symbol** (A, B, power).
* **Two regulators** (NCP1117 5 V from the jack, LP2985 3.3 V from 5 V), a 500 mA polyfuse
  on USB VBUS, ESD varistors on D+/D-, a reverse-polarity diode on the jack.
* **Mixed technology**: through-hole barrel jack, USB-B, DIP-28 and 2.54 mm headers next to
  0603 parts and a 0.5 mm QFN; **resistor arrays** with unused elements.
* **Fixed mechanics**: the 68.6 x 53.3 mm outline, four mounting holes and shield headers on
  the top / bottom edges, power connectors on the left edge, as on every UNO-compatible board.

Values follow the UNO R3 reference design: 16 MHz resonator (328P) and 16 MHz crystal with
22 pF + 1 M (16U2), 22 Ω USB series resistors, 1 µF UCAP, 47 µF bulk on VIN and 5 V, 10 k
divider on VIN, 1 k LED and serial resistors. The exact header positions of a shield-
compatible board are not expressible as constraints yet (see the benchmark notes).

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
    ATMEGA16U2,
    ATMEGA328P_DIP,
    BARREL_JACK,
    C_0603,
    CP_ELEC_47U,
    DIODE_SMA,
    FDN340P,
    HEADER_2x03,
    LED_0805,
    LMV358,
    LP2985_33,
    NCP1117_50,
    POLYFUSE_1206,
    R_0805,
    R_PACK4,
    RESONATOR_16M,
    SW_TACT,
    USB_B_THT,
    VARISTOR_0603,
    XTAL_16M,
    mk_component as _mk,
    socket_1xn,
)

DIGITAL = tuple(f"D{i}" for i in range(14))
ANALOG = tuple(f"A{i}" for i in range(6))


def _cap(mod: Module, name: str, value: str, a: Net, b: Net, *, bulk: bool = False):
    c = mod.add(_mk(name, (CP_ELEC_47U(name) if bulk else C_0603(name, value))))
    c[1] += a
    c[2] += b
    return c


class DcInput(Module):
    """Barrel jack with reverse-polarity diode and 47 µF bulk on VIN."""

    def __init__(self) -> None:
        super().__init__("DcInput")
        self.vin, self.gnd, self.jack = Net("VIN"), Net("GND"), Net("JACK_TIP")
        self.x1 = self.add(_mk("DC_JACK", BARREL_JACK))
        self.x1["TIP"] += self.jack
        self.x1["SLEEVE"] += self.gnd
        self.x1["SWITCH"] += self.gnd
        self.d1 = self.add(_mk("D_REVERSE_M7", DIODE_SMA))
        self.d1["A"] += self.jack
        self.d1["K"] += self.vin
        _cap(self, "C_VIN_47U", "47uF", self.vin, self.gnd, bulk=True)
        self.pwr = self.declare_interface("vin", self.vin, self.gnd)


class Reg5V(Module):
    """NCP1117-5.0 from VIN, 47 µF + 100 nF out."""

    def __init__(self) -> None:
        super().__init__("Reg5V")
        self.vin, self.v5, self.gnd = Net("VIN"), Net("5V"), Net("GND")
        self.u1 = self.add(_mk("NCP1117_5V0", NCP1117_50))
        self.u1["VI"] += self.vin
        self.u1["VO"] += self.v5
        self.u1["GND"] += self.gnd
        _cap(self, "C_5V_47U", "47uF", self.v5, self.gnd, bulk=True)
        _cap(self, "C_5V_100N", "100nF", self.v5, self.gnd)
        self.pwr_in = self.declare_interface("vin", self.vin, self.gnd)
        self.pwr_out = self.declare_interface("5v", self.v5, self.gnd)


class Reg3V3(Module):
    """LP2985-3.3 from 5 V, enable tied high, 10 nF bypass, 1 µF in / out."""

    def __init__(self) -> None:
        super().__init__("Reg3V3")
        self.v5, self.v3, self.gnd = Net("5V"), Net("3V3"), Net("GND")
        self.u2 = self.add(_mk("LP2985_3V3", LP2985_33))
        self.u2["VIN"] += self.v5
        self.u2["EN"] += self.v5
        self.u2["GND"] += self.gnd
        self.u2["VOUT"] += self.v3
        self.bp = Net("LP2985_BP")
        self.u2["BP"] += self.bp
        _cap(self, "C_3V3_IN_1U", "1uF", self.v5, self.gnd)
        _cap(self, "C_3V3_OUT_1U", "1uF", self.v3, self.gnd)
        _cap(self, "C_3V3_BP_10N", "10nF", self.bp, self.gnd)
        self.pwr_in = self.declare_interface("5v", self.v5, self.gnd)
        self.pwr_out = self.declare_interface("3v3", self.v3, self.gnd)


class PowerSelect(Module):
    """USB vs. DC jack: comparator on VIN/2 drives a P-MOSFET; second op-amp buffers the L LED."""

    def __init__(self) -> None:
        super().__init__("PowerSelect")
        self.vin, self.v5, self.v3, self.gnd = Net("VIN"), Net("5V"), Net("3V3"), Net("GND")
        self.usbvcc, self.cmp, self.div = Net("USBVCC"), Net("CMP"), Net("VIN_HALF")
        self.sck, self.led_drive = Net("D13"), Net("L_LED_DRIVE")
        self.rn1 = self.add(_mk("RN_DIV_10K", R_PACK4("RN_DIV_10K", "10k")))
        # Elements 1 and 2: VIN -> VIN/2 -> GND. Elements 3 and 4 are the two MCU reset pull-ups.
        self.rn1[1] += self.vin
        self.rn1[8] += self.div
        self.rn1[2] += self.div
        self.rn1[7] += self.gnd
        self.rn1[3] += self.v5
        self.rn1[6] += Net("RESET")
        self.rn1[4] += self.v5
        self.rn1[5] += Net("RESET_16U2")
        self.u5 = self.add(_mk("LMV358", LMV358))
        self.u5["INA+"] += self.div
        self.u5["INA-"] += self.v3
        self.u5["OUTA"] += self.cmp
        self.u5["INB+"] += self.sck
        self.u5["INB-"] += self.led_drive
        self.u5["OUTB"] += self.led_drive
        self.u5["V+"] += self.v5
        self.u5["V-"] += self.gnd
        _cap(self, "C_OPAMP_100N", "100nF", self.v5, self.gnd)
        self.t1 = self.add(_mk("FDN340P", FDN340P))
        self.t1["G"] += self.cmp
        self.t1["D"] += self.usbvcc
        self.t1["S"] += self.v5
        self.pwr = self.declare_interface("pwr", self.v5, self.gnd)


class UsbPort(Module):
    """USB-B with polyfuse on VBUS, ESD varistors and 22 Ω series terminations."""

    def __init__(self) -> None:
        super().__init__("UsbPort")
        self.gnd, self.usbvcc, self.vbus = Net("GND"), Net("USBVCC"), Net("USB_VBUS")
        self.cdp, self.cdm, self.dp, self.dm = Net("USB_CONN_DP"), Net("USB_CONN_DM"), Net("USB_DP"), Net("USB_DM")
        self.x2 = self.add(_mk("USB_B", USB_B_THT))
        self.x2["VBUS"] += self.vbus
        self.x2["D+"] += self.cdp
        self.x2["D-"] += self.cdm
        self.x2["GND"] += self.gnd
        self.x2["SH"] += self.gnd
        self.f1 = self.add(_mk("POLYFUSE_500MA", POLYFUSE_1206))
        self.f1[1] += self.vbus
        self.f1[2] += self.usbvcc
        for name, net in (("Z_DP_ESD", self.cdp), ("Z_DM_ESD", self.cdm)):
            z = self.add(_mk(name, VARISTOR_0603))
            z[1] += net
            z[2] += self.gnd
        for name, a, b in (("R_USB_DP_22R", self.cdp, self.dp), ("R_USB_DM_22R", self.cdm, self.dm)):
            r = self.add(_mk(name, R_0805(name, "22")))
            r[1] += a
            r[2] += b
        self.usb = self.declare_interface("usb", self.dp, self.dm, self.gnd)


class UsbBridge(Module):
    """ATmega16U2: USB device, serial to the 328P, DTR auto-reset, TX/RX LEDs, own ICSP."""

    def __init__(self) -> None:
        super().__init__("UsbBridge")
        self.v5, self.gnd = Net("5V"), Net("GND")
        self.dp, self.dm = Net("USB_DP"), Net("USB_DM")
        self.u3 = self.add(_mk("ATMEGA16U2", ATMEGA16U2))
        u = self.u3
        for pin in ("VCC", "AVCC", "UVCC"):
            u[pin] += self.v5
        for pin in ("GND_1", "UGND", "GND_EP"):
            u[pin] += self.gnd
        u["DP"] += self.dp
        u["DM"] += self.dm
        self.ucap = Net("UCAP")
        u["UCAP"] += self.ucap
        _cap(self, "C_UCAP_1U", "1uF", self.ucap, self.gnd)
        _cap(self, "C_16U2_100N", "100nF", self.v5, self.gnd)
        self.x1, self.x2 = Net("XT1_16U2"), Net("XT2_16U2")
        u["XTAL1"] += self.x1
        u["XTAL2"] += self.x2
        self.y1 = self.add(_mk("XTAL_16MHZ", XTAL_16M))
        self.y1[1] += self.x1
        self.y1[2] += self.x2
        _cap(self, "C_XT1_22P", "22pF", self.x1, self.gnd)
        _cap(self, "C_XT2_22P", "22pF", self.x2, self.gnd)
        r = self.add(_mk("R_XTAL_1M", R_0805("R_XTAL_1M", "1M")))
        r[1] += self.x1
        r[2] += self.x2
        self.rst = Net("RESET_16U2")
        u["RESET"] += self.rst
        self.txd, self.rxd = Net("M8RXD"), Net("M8TXD")  # names as seen from the 328P
        u["PD3"] += self.txd  # 16U2 TXD1 -> 328P RXD
        u["PD2"] += self.rxd  # 16U2 RXD1 <- 328P TXD
        self.dtr = Net("DTR")
        u["PD7"] += self.dtr
        self.tx_led, self.rx_led = Net("TX_LED_K"), Net("RX_LED_K")
        u["PD5"] += self.tx_led
        u["PD4"] += self.rx_led
        self.miso, self.sck, self.mosi = Net("MISO2"), Net("SCK2"), Net("MOSI2")
        u["PB3"] += self.miso
        u["PB1"] += self.sck
        u["PB2"] += self.mosi
        u.nc_unused_pins()
        icsp = self.add(_mk("ICSP_16U2", HEADER_2x03))
        for pin, net in ((1, self.miso), (2, self.v5), (3, self.sck), (4, self.mosi), (5, self.rst), (6, self.gnd)):
            icsp[pin] += net
        self.serial = self.declare_interface("serial", self.txd, self.rxd, self.dtr, self.gnd)
        self.usb = self.declare_interface("usb", self.dp, self.dm, self.gnd)


class McuCore(Module):
    """ATmega328P: resonator, decoupling, AREF cap, reset button + clamp diode, ICSP."""

    def __init__(self) -> None:
        super().__init__("McuCore")
        self.v5, self.gnd = Net("5V"), Net("GND")
        self.u4 = self.add(_mk("ATMEGA328P", ATMEGA328P_DIP))
        u = self.u4
        u["VCC"] += self.v5
        u["AVCC"] += self.v5
        u["GND_1"] += self.gnd
        u["GND_2"] += self.gnd
        _cap(self, "C_VCC_100N", "100nF", self.v5, self.gnd)
        _cap(self, "C_AVCC_100N", "100nF", self.v5, self.gnd)
        self.aref = Net("AREF")
        u["AREF"] += self.aref
        _cap(self, "C_AREF_100N", "100nF", self.aref, self.gnd)
        self.x1, self.x2 = Net("XT1_328P"), Net("XT2_328P")
        u["XTAL1"] += self.x1
        u["XTAL2"] += self.x2
        y2 = self.add(_mk("RESONATOR_16MHZ", RESONATOR_16M))
        y2[1] += self.x1
        y2["GND"] += self.gnd
        y2[3] += self.x2
        r = self.add(_mk("R_RES_1M", R_0805("R_RES_1M", "1M")))
        r[1] += self.x1
        r[2] += self.x2
        self.rst = Net("RESET")
        u["RESET"] += self.rst
        sw = self.add(_mk("SW_RESET", SW_TACT))
        sw[1] += self.rst
        sw[2] += self.gnd
        d2 = self.add(_mk("D_RESET_CLAMP", DIODE_SMA))
        d2["A"] += self.rst
        d2["K"] += self.v5
        self.dtr = Net("DTR")
        c_dtr = self.add(_mk("C_DTR_100N", C_0603("C_DTR_100N", "100nF")))
        c_dtr[1] += self.dtr
        c_dtr[2] += self.rst
        self.d = {n: Net(n) for n in DIGITAL}
        self.a = {n: Net(n) for n in ANALOG}
        for i in range(8):
            u[f"PD{i}"] += self.d[f"D{i}"]
        for i in range(6):
            u[f"PB{i}"] += self.d[f"D{8 + i}"]
            u[f"PC{i}"] += self.a[f"A{i}"]
        icsp = self.add(_mk("ICSP_328P", HEADER_2x03))
        for pin, net in ((1, self.d["D12"]), (2, self.v5), (3, self.d["D13"]), (4, self.d["D11"]),
                         (5, self.rst), (6, self.gnd)):
            icsp[pin] += net
        self.io = self.declare_interface("io", *self.d.values(), *self.a.values(), self.aref, self.rst, self.gnd)


class SerialLink(Module):
    """1 k series resistors between the two MCUs' UARTs (a 4-element array, two used)."""

    def __init__(self) -> None:
        super().__init__("SerialLink")
        rn = self.add(_mk("RN_SERIAL_1K", R_PACK4("RN_SERIAL_1K", "1k")))
        rn[1] += Net("M8RXD")
        rn[8] += Net("D0")
        rn[2] += Net("M8TXD")
        rn[7] += Net("D1")
        rn.nc_unused_pins()


class Indicators(Module):
    """ON, TX, RX and L LEDs with a 1 k array (TX/RX are pulled low by the 16U2)."""

    def __init__(self) -> None:
        super().__init__("Indicators")
        v5, gnd = Net("5V"), Net("GND")
        rn = self.add(_mk("RN_LED_1K", R_PACK4("RN_LED_1K", "1k")))
        leds = (("LED_ON", "ON_A", v5, gnd), ("LED_TX", "TX_A", v5, Net("TX_LED_K")),
                ("LED_RX", "RX_A", v5, Net("RX_LED_K")), ("LED_L", "L_A", Net("L_LED_DRIVE"), gnd))
        for i, (name, anode, source, cathode) in enumerate(leds, start=1):
            a = Net(anode)
            rn[i] += source
            rn[9 - i] += a
            led = self.add(_mk(name, LED_0805(name)))
            led["A"] += a
            led["K"] += cathode


class ShieldDigital(Module):
    """D0-D7 and D8-D13 / GND / AREF / SDA / SCL headers (top edge)."""

    def __init__(self) -> None:
        super().__init__("ShieldDigital")
        lo = self.hdr_lo = self.add(_mk("HDR_DIGITAL_LO", socket_1xn(8)))
        for i in range(8):
            lo[i + 1] += Net(f"D{i}")
        hi = self.hdr_hi = self.add(_mk("HDR_DIGITAL_HI", socket_1xn(10)))
        for i, name in enumerate(("D8", "D9", "D10", "D11", "D12", "D13", "GND", "AREF", "A4", "A5"), start=1):
            hi[i] += Net(name)  # SDA / SCL are A4 / A5 on the 328P


class ShieldPowerAnalog(Module):
    """IOREF / RESET / 3V3 / 5V / GND / GND / VIN and A0-A5 headers (bottom edge)."""

    def __init__(self) -> None:
        super().__init__("ShieldPowerAnalog")
        pw = self.hdr_power = self.add(_mk("HDR_POWER", socket_1xn(8)))
        for i, name in enumerate(("NC", "5V", "RESET", "3V3", "5V", "GND", "GND", "VIN"), start=1):
            if name != "NC":
                pw[i] += Net(name)  # pin 2 is IOREF = 5 V on a 5 V board
        pw.nc_unused_pins()
        an = self.hdr_analog = self.add(_mk("HDR_ANALOG", socket_1xn(6)))
        for i in range(6):
            an[i + 1] += Net(f"A{i}")


# UNO mounting holes, mm from the top-left corner of the 68.58 x 53.34 mm outline.
UNO_HOLES = ((13.97, 50.80), (15.24, 2.54), (66.04, 45.72), (66.04, 17.78))

# Shield header pin 1 positions, mm from the top-left corner, with the row direction as a
# KiCad orientation (90: pins run right, 270: pins run left). From the UNO layout in mils
# from the lower-left corner: top row at y = 2000, bottom row at y = 100; D0 at x = 2600,
# D8 at 1740 (the 160 mil gap to D7 at 1900), the power header's first (NC) pin at 900 and
# A0 at 1800. A shield only fits if these are exact, so they are not left to placement.
UNO_HEADERS = {
    "hdr_lo": (66.04, 2.54, 270.0),      # D0 .. D7, right to left
    "hdr_hi": (44.196, 2.54, 270.0),     # D8 .. D13, GND, AREF, SDA, SCL, right to left
    "hdr_power": (22.86, 50.80, 90.0),   # NC, IOREF, RESET, 3V3, 5V, GND, GND, VIN
    "hdr_analog": (45.72, 50.80, 90.0),  # A0 .. A5
}


def build_board() -> Board:
    board = Board(
        size_mm=(68.58, 53.34),
        layers=2,
        compile_goal="handoff",
        declared_supply_voltages_v={"VIN": 12.0, "5V": 5.0, "3V3": 3.3, "USBVCC": 5.0, "USB_VBUS": 5.0, "VIN_HALF": 6.0},
    )
    dc, r5, r3, sel = DcInput(), Reg5V(), Reg3V3(), PowerSelect()
    usb, bridge, mcu = UsbPort(), UsbBridge(), McuCore()
    link, leds, digital, power_analog = SerialLink(), Indicators(), ShieldDigital(), ShieldPowerAnalog()
    for m in (dc, r5, r3, sel, usb, bridge, mcu, link, leds, digital, power_analog):
        board.add_module(m)

    board.connect(dc.pwr, r5.pwr_in)
    board.connect(r5.pwr_out, r3.pwr_in)
    board.connect(usb.usb, bridge.usb)

    board.declare_power_rail("VIN", dc.vin)
    board.declare_power_rail("5V", r5.v5)
    board.declare_power_rail("3V3", r3.v3)
    board.declare_power_rail("USBVCC", usb.usbvcc)
    board.declare_power_rail("GND", dc.gnd)
    board.declare_rail_conversion("VIN", "5V", efficiency=0.42)  # linear: 5 / 12
    board.declare_rail_conversion("5V", "3V3", efficiency=0.66)
    board.set_net_current("VIN", 0.8, note="DC jack, board plus shield")
    board.set_net_current("5V", 0.8, note="both MCUs, LEDs, shield 5 V pin")
    board.set_net_current("USBVCC", 0.5, note="USB 2.0 limit, polyfuse 500 mA hold")
    board.set_net_current("3V3", 0.15, note="LP2985 limit")
    board.set_net_current("USB_VBUS", 0.5, note="USB 2.0 limit, ahead of the polyfuse")
    board.set_net_current("VIN_HALF", 0.001, note="10k/10k divider into the comparator")

    # ATmega16U2: USB 2.0 full speed.
    board.declare_diff_pair(usb.dp, usb.dm, zdiff=90.0, length_match_mm=1.0, name="USB", standard="usb2-fs")
    # Power comes in at the DC jack (the shield's VIN pin can also be fed, but that is not this design's input).
    board.declare_power_entry(dc.jack, dc.x1)

    # UNO mechanics: power connectors on the left edge, shield headers on the top / bottom.
    board.constrain_edge(usb, "LEFT")
    board.constrain_edge(dc, "LEFT")
    board.constrain_edge(digital, "TOP")
    board.constrain_edge(power_analog, "BOTTOM")
    for x, y in UNO_HOLES:
        board.declare_mounting_hole(x, y, 3.2, note="UNO shield mounting hole")
    for name, (x, y, rot) in UNO_HEADERS.items():
        module = digital if name.startswith("hdr_lo") or name.startswith("hdr_hi") else power_analog
        board.place_at(getattr(module, name), x, y, rot)
    board.declare_copper_pour_intent(dc.gnd, layer="B.Cu", purpose="ground")
    return board


board = build_board()

if __name__ == "__main__":
    board.compile(project_name="uno_r3", generate_bom=True, export_schematic=False, auto_route=False)

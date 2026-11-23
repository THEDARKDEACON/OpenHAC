"""
comms.py — Communication and interface controller wrappers.

USB-serial bridges, SPI Ethernet controllers and CAN transceivers. The design names the
part (no default part numbers); pins are wired by function from the part's pinout.
"""
from openhac.core.base import Component, Module
from openhac.core.net import Net
from openhac.core.pin_roles import connect_role


class USBSerialBridge(Module):
    """USB-to-UART bridge (e.g. CH340C, CP2102N, FT232R)."""

    def __init__(self, part: str, *, pin_map=None):
        super().__init__(f"USB_UART_{part}")
        self.ic = self.add(Component(part))
        self.vcc = Net.fresh(f"{self.name}_VCC")
        self.gnd = Net("GND")
        self.tx = Net.fresh(f"{self.name}_TX")
        self.rx = Net.fresh(f"{self.name}_RX")
        self.dp = Net.fresh(f"{self.name}_USB_DP")
        self.dn = Net.fresh(f"{self.name}_USB_DN")
        for role, net in (("VCC", self.vcc), ("GND", self.gnd), ("TXD", self.tx), ("RXD", self.rx),
                          ("USB_DP", self.dp), ("USB_DN", self.dn)):
            connect_role(self.ic, role, net, pin_map=pin_map)
        self.power = self.declare_interface("power", self.vcc, self.gnd)
        self.uart = self.declare_interface("uart", tx=self.tx, rx=self.rx)
        self.usb = self.declare_interface("usb", dp=self.dp, dn=self.dn)


class EthernetController(Module):
    """SPI Ethernet controller (e.g. W5500, ENC28J60)."""

    def __init__(self, part: str, *, pin_map=None):
        super().__init__(f"ETH_{part}")
        self.ic = self.add(Component(part))
        self.vcc = Net.fresh(f"{self.name}_VCC")
        self.gnd = Net("GND")
        connect_role(self.ic, "VCC", self.vcc, pin_map=pin_map)
        connect_role(self.ic, "GND", self.gnd, pin_map=pin_map)
        spi = {}
        for role in ("MOSI", "MISO", "SCLK", "CS"):
            spi[role.lower()] = Net.fresh(f"{self.name}_{role}")
            connect_role(self.ic, role, spi[role.lower()], pin_map=pin_map)
        self.power = self.declare_interface("power", self.vcc, self.gnd)
        self.spi = self.declare_interface("spi", **spi)


class CANTransceiver(Module):
    """CAN transceiver (e.g. TJA1051T, SN65HVD230, MCP2562)."""

    def __init__(self, part: str, *, pin_map=None):
        super().__init__(f"CAN_{part}")
        self.ic = self.add(Component(part))
        self.vcc = Net.fresh(f"{self.name}_VCC")
        self.gnd = Net("GND")
        self.txd = Net.fresh(f"{self.name}_TXD")
        self.rxd = Net.fresh(f"{self.name}_RXD")
        self.canh = Net.fresh(f"{self.name}_CANH")
        self.canl = Net.fresh(f"{self.name}_CANL")
        for role, net in (("VCC", self.vcc), ("GND", self.gnd), ("TXD", self.txd), ("RXD", self.rxd),
                          ("CANH", self.canh), ("CANL", self.canl)):
            connect_role(self.ic, role, net, pin_map=pin_map)
        self.power = self.declare_interface("power", self.vcc, self.gnd)
        self.mcu_side = self.declare_interface("mcu", tx=self.txd, rx=self.rxd)
        self.bus_side = self.declare_interface("bus", high=self.canh, low=self.canl)

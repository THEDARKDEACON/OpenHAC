"""
Parametric connector subsystem classes.

Complex connectors like USB-C and SD slots that require supporting components.
"""

from openhac.core.base import Component, Module
from openhac.stdlib.passives import _ParametricMixin, Resistor, Capacitor
from openhac.core.net import Net
from openhac.core.pin_roles import connect_role, connect_two_terminal


class USB_C_Connector(Module, _ParametricMixin):
    """Parametric USB-C Receptacle with CC pull-down resistors for 5V sinking.

    Args:
        type: "sink" (device) or "source" (host). Default "sink".
        data: "2.0" or "3.0" (USB 2.0 or 3.0/3.1).
        package: Package code (e.g. "HRO_TYPE-C-31-M-12").
    """

    def __init__(self, type: str = "sink", data: str = "2.0",
                 package: str = None, *, rd_value: str = "5.1k", rd_package: str | None = None, **kwargs):
        super().__init__(f"USB_C_{type.upper()}")

        db = Component.db

        desc = f"USB_C_Connector(type={type}, data={data})"

        comp_data, was_fallback = db.parametric_search(
            "connectors",
            connector_type="USB_C",
            package=package
        )

        if comp_data is None:
            self._raise_not_found(desc)

        if was_fallback:
            self._warn_soft_fallback(desc, comp_data)

        pin_map = kwargs.pop("pin_map", None)
        self.conn = self.add(Component(comp_data["generic_name"], comp_data=comp_data, **kwargs))

        # Explicitly set library to fix symbol resolution issues
        self.conn.lib = "Connector_USB"

        self.gnd = Net("GND")
        self.vbus = Net.fresh(f"{self.name}_VBUS")
        self.dm = Net.fresh(f"{self.name}_D-")
        self.dp = Net.fresh(f"{self.name}_D+")
        self.cc1 = Net.fresh(f"{self.name}_CC1")
        self.cc2 = Net.fresh(f"{self.name}_CC2")
        for role, net in (("GND", self.gnd), ("VBUS", self.vbus), ("USB_DN", self.dm),
                          ("USB_DP", self.dp), ("CC1", self.cc1), ("CC2", self.cc2)):
            connect_role(self.conn, role, net, pin_map=pin_map)

        # Sink: Rd = 5.1 kΩ from each CC to GND (USB Type-C spec) requests default power.
        # (The previous code used Resistor.p1/.p2, which do not exist, so the module crashed.)
        if type == "sink":
            for cc in (self.cc1, self.cc2):
                rd = self.add(Resistor(value=rd_value, package=rd_package) if rd_package
                              else Resistor(value=rd_value))
                connect_two_terminal(rd._comp, cc, self.gnd)

        self.power = self.declare_interface("power", self.vbus, self.gnd)
        self.usb2 = self.declare_interface("usb2", self.dp, self.dm)


class SD_Slot(Module, _ParametricMixin):
    """Parametric microSD card slot.

    Args:
        type: "micro" or "standard".
        package: Package code.
    """

    def __init__(self, type: str = "micro", package: str = None, *, bypass: str = "10uF", **kwargs):
        super().__init__(f"SD_{type.upper()}")

        db = Component.db

        desc = f"SD_Slot(type={type})"

        comp_data, was_fallback = db.parametric_search(
            "connectors",
            connector_type=f"{type}_SD",
            package=package
        )

        if comp_data is None:
            self._raise_not_found(desc)

        if was_fallback:
            self._warn_soft_fallback(desc, comp_data)

        self.conn = self.add(Component(comp_data["generic_name"], comp_data=comp_data, **kwargs))
        self.conn.lib = "Connector"

        self.vcc = Net.fresh(f"{self.name}_VCC")
        self.gnd = Net("GND")
        connect_role(self.conn, "VCC", self.vcc)
        connect_role(self.conn, "GND", self.gnd)
        # Card supply bypass capacitor (value is a design choice; default per SD spec guidance).
        self.c_bypass = self.add(Capacitor(value=bypass, package=None))
        connect_two_terminal(self.c_bypass._comp, self.vcc, self.gnd)
        # Signal pins (CMD/CLK/DAT0-3/CD) stay on self.conn for the design to connect;
        # the previous interface referenced attributes that were never defined.
        self.power = self.declare_interface("power", self.vcc, self.gnd)


class DSub_Connector(Module, _ParametricMixin):
    """Parametric D-Sub Connector (DB9, DB15, etc.).

    Args:
        pins: Number of pins (9, 15, 25, etc.).
        type: "male" or "female".
    """

    def __init__(self, pins: int = 9, type: str = "female", **kwargs):
        super().__init__(f"DB{pins}_{type.upper()[0]}")

        db = Component.db

        desc = f"DSub(pins={pins}, type={type})"

        comp_data, was_fallback = db.parametric_search(
            "connectors_dsub",
            pins=pins,
            gender=type
        )

        if comp_data is None:
            # Common part: generic DB9
            generic_name = f"DB{pins}"
            comp_data = db.get_component(generic_name)
            if comp_data is None:
                comp_data = Component._live_lookup(generic_name)
            if comp_data is None:
                self._raise_not_found(desc)
            was_fallback = True

        if was_fallback:
            self._warn_soft_fallback(desc, comp_data)

        self.ic = self.add(Component(comp_data["generic_name"], comp_data=comp_data, **kwargs))
        self.ic.lib = "Connector"


class TerminalBlock(Module, _ParametricMixin):
    """Parametric Screw or Push-in Terminal Block.

    Args:
        pins: Number of poles.
        pitch: Pin spacing in mm (e.g., 5.08, 3.5).
    """

    def __init__(self, pins: int = 2, pitch: float = 5.08, **kwargs):
        super().__init__(f"TERM_{pins}P_{pitch}mm")

        db = Component.db

        desc = f"TerminalBlock(pins={pins}, pitch={pitch}mm)"

        comp_data, was_fallback = db.parametric_search(
            "connectors_termblock",
            pins=pins,
            pitch=pitch
        )

        if comp_data is None:
            # No vendor-specific substitute on a catalog miss (this used to fall back to a
            # hard-coded part); add a matching row to the catalog or pass the part explicitly.
            self._raise_not_found(desc)

        if was_fallback:
            self._warn_soft_fallback(desc, comp_data)

        self.ic = self.add(Component(comp_data["generic_name"], comp_data=comp_data, **kwargs))
        self.ic.lib = "Connector"


class Mezzanine_Connector(Module, _ParametricMixin):
    """Parametric High-Density Board-to-Board Connector.

    Args:
        pins: Total pin count.
        pitch: Pin spacing (e.g., 0.5, 0.8).
        stack_height: Height of the mated boards (mm).
    """

    def __init__(self, pins: int = 60, pitch: float = 0.5,
                 stack_height: float = 5.0, **kwargs):
        super().__init__(f"MEZZ_{pins}P_{stack_height}mm")

        db = Component.db

        desc = f"Mezzanine(pins={pins}, pitch={pitch}mm, height={stack_height}mm)"

        comp_data, was_fallback = db.parametric_search(
            "connectors_mezzanine",
            pins=pins,
            pitch=pitch,
            height=stack_height
        )

        if comp_data is None:
            # Common part: Hirose DF40 or similar
            generic_name = "DF40"
            comp_data = db.get_component(generic_name)
            if comp_data is None:
                comp_data = Component._live_lookup(generic_name)
            if comp_data is None:
                self._raise_not_found(desc)
            was_fallback = True

        if was_fallback:
            self._warn_soft_fallback(desc, comp_data)

        self.ic = self.add(Component(comp_data["generic_name"], comp_data=comp_data, **kwargs))
        self.ic.lib = "Connector"

        self.spi = self.declare_interface("spi", self.conn["MOSI"], self.conn["MISO"], self.conn["SCK"], self.conn["CS"])

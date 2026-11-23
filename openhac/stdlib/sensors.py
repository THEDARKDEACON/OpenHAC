"""
Parametric sensor modules.

IMU and other sensor classes that resolve to real components
from the database using parametric search.
"""

from openhac.core.base import Component, Module
from openhac.stdlib.passives import _ParametricMixin
from openhac.core.net import Net
from openhac.core.pin_roles import connect_role, role_pins


def _wire_supply_and_bus(module, interface: str, pin_map) -> None:
    """Supply/ground plus the digital bus, all by pin function (was: bare ``except: pass``)."""
    module.vcc = Net.fresh(f"{module.name}_VCC")
    module.gnd = Net("GND")
    connect_role(module.ic, "VCC", module.vcc, pin_map=pin_map)
    connect_role(module.ic, "GND", module.gnd, pin_map=pin_map)
    iface = str(interface or "").upper()
    if iface == "I2C":
        nets = {r.lower(): Net.fresh(f"{module.name}_{r}") for r in ("SCL", "SDA")}
        for role, net in nets.items():
            connect_role(module.ic, role.upper(), net, pin_map=pin_map)
        module.i2c = module.declare_interface("i2c", **nets)
    elif iface == "SPI":
        nets = {r.lower(): Net.fresh(f"{module.name}_{r}") for r in ("MOSI", "MISO", "SCLK", "CS")}
        for role, net in nets.items():
            connect_role(module.ic, role.upper(), net, pin_map=pin_map)
        module.spi = module.declare_interface("spi", **nets)
    elif iface == "UART":
        module.tx = Net.fresh(f"{module.name}_TX")
        module.rx = Net.fresh(f"{module.name}_RX")
        connect_role(module.ic, "TXD", module.tx, pin_map=pin_map)
        connect_role(module.ic, "RXD", module.rx, pin_map=pin_map)
        module.uart = module.declare_interface("uart", tx=module.tx, rx=module.rx)
    else:
        raise ValueError(f"{module.name}: unsupported interface {interface!r} (I2C, SPI, UART)")
    module.power = module.declare_interface("power", module.vcc, module.gnd)


class IMU(Module, _ParametricMixin):
    """Parametric Inertial Measurement Unit.

    Args:
        mpn: Exact manufacturer part number (e.g. "ICM-42688-P").
        axes: Number of axes (e.g. 6 for 6-DOF).
        package: Package code (optional).
    """

    def __init__(self, mpn: str = None, axes: int = None,
                 package: str = None, **kwargs):
        name = f"IMU_{mpn or 'Generic'}"
        super().__init__(name)

        db = Component.db

        desc = "IMU(" + \
               (f"mpn={mpn}" if mpn else "") + \
               (f", axes={axes}" if axes else "") + \
               (f", package={package}" if package else "") + ")"

        comp_data = None
        was_fallback = False

        # Try direct MPN lookup first
        if mpn:
            comp_data, was_fallback = db.parametric_search(
                "accelerometers",
                mpn=mpn,
                package=package,
            )

        if comp_data is None:
            # Try by axes count
            comp_data, was_fallback = db.parametric_search(
                "accelerometers",
                package=package,
            )

        if comp_data is None:
            # Live lookup fallback
            lookup_term = mpn or "IMU_6DOF"
            comp_data = Component._live_lookup(lookup_term)
            if comp_data:
                was_fallback = True

        if comp_data is None:
            self._raise_not_found(desc)

        if was_fallback:
            self._warn_soft_fallback(desc, comp_data)

        self._comp = self.add(Component(comp_data["generic_name"], **kwargs))

        # Standard IMU interface nets
        self.vdd = Net.fresh(f"{name}_VDD")
        self.gnd = Net.fresh(f"{name}_GND")

        self._comp["VDD"] += self.vdd
        self._comp["GND"] += self.gnd

        self.max_current_draw_ma = 10.0

        self.max_current_draw_ma = 10.0

        self.power = self.declare_interface("power", self.vdd, self.gnd)


class TempSensor(Module, _ParametricMixin):
    """Parametric Temperature Sensor.

    Args:
        interface: "I2C", "SPI", or "Analog".
        accuracy: Required accuracy in Celsius (e.g. 0.5).
        package: Package code.
    """

    def __init__(self, interface: str = "I2C", accuracy: float = 1.0,
                 package: str = None, **kwargs):
        super().__init__(f"TEMP_{interface}")

        db = Component.db

        desc = f"TempSensor(interface={interface}, accuracy={accuracy}C)"

        comp_data, was_fallback = db.parametric_search(
            "temperature_sensors",
            interface=interface,
            accuracy=accuracy,
            package=package
        )

        if comp_data is None:
            # No vendor-specific substitute on a catalog miss (this used to fall back to a
            # hard-coded part); add a matching row to the catalog or pass the part explicitly.
            self._raise_not_found(desc)

        if was_fallback:
            self._warn_soft_fallback(desc, comp_data)

        self.ic = self.add(Component(comp_data["generic_name"], comp_data=comp_data, **kwargs))
        self.ic.lib = "Sensor_Temperature"

        self.vcc = Net.fresh(f"{self.name}_VCC")
        self.gnd = Net("GND")
        self.ic["VCC"] += self.vcc
        self.ic["GND"] += self.gnd

        self.power = self.declare_interface("power", self.vcc, self.gnd)
        if interface == "I2C":
            self.i2c = self.declare_interface("i2c", self.ic["SCL"], self.ic["SDA"])


class PressureSensor(Module, _ParametricMixin):
    """Barometric pressure sensor chosen by the design (e.g. BMP280, LPS22HB, MS5611)."""

    def __init__(self, part: str, interface: str = "I2C", *, pin_map=None, **kwargs):
        super().__init__("PRESSURE")
        self.ic = self.add(Component(part, **kwargs))
        self.ic.lib = "Sensor_Pressure"
        _wire_supply_and_bus(self, interface, pin_map)






class GPS_Module(Module):
    """GNSS receiver module chosen by the design (e.g. NEO-6M, NEO-M8N, L76)."""

    def __init__(self, part: str, *, pin_map=None):
        super().__init__(f"GPS_{part}")
        self.gps = self.add(Component(part))
        self.ic = self.gps
        _wire_supply_and_bus(self, "UART", pin_map)




class HumiditySensor(Module, _ParametricMixin):
    """Humidity / temperature sensor chosen by the design (e.g. SHT30, HDC1080)."""

    def __init__(self, part: str, interface: str = "I2C", *, pin_map=None, **kwargs):
        super().__init__("HUMIDITY")
        self.ic = self.add(Component(part, **kwargs))
        self.ic.lib = "Sensor_Humidity"
        _wire_supply_and_bus(self, interface, pin_map)




class HallEffectSensor(Module, _ParametricMixin):
    """Parametric Hall Effect Sensor (Magnetic)."""

    def __init__(self, type: str = "switch", **kwargs):
        raise NotImplementedError(
            "HallEffectSensor has no implementation yet (it used to return an empty module). Select a part "
            "with Component(\"<part>\") and wire it with openhac.core.pin_roles.connect_role."
        )
        # Logic to search sensors_magnetic


class CurrentSensor(Module, _ParametricMixin):
    """Parametric Current Sensor.

    Supports both Hall-effect (isolated) and Shunt-based (non-isolated) sensors.

    Args:
        type: "hall" or "shunt".
        range_a: Maximum current range (A).
        interface: "Analog", "I2C", or "SPI".
    """

    def __init__(self, type: str = "hall", range_a: float = 50.0,
                 interface: str = "Analog", **kwargs):
        super().__init__(f"CURR_{type.upper()}_{range_a}A")

        db = Component.db

        desc = f"CurrentSensor(type={type}, range={range_a}A, interface={interface})"

        comp_data, was_fallback = db.parametric_search(
            "sensors_current",
            sensor_type=type,
            current_range=range_a,
            interface=interface
        )

        if comp_data is None:
            # No vendor-specific substitute on a catalog miss (this used to fall back to a
            # hard-coded part); add a matching row to the catalog or pass the part explicitly.
            self._raise_not_found(desc)

        if was_fallback:
            self._warn_soft_fallback(desc, comp_data)

        pin_map = kwargs.pop("pin_map", None)
        self.ic = self.add(Component(comp_data["generic_name"], comp_data=comp_data, **kwargs))
        self.ic.lib = "Sensor_Current"

        # Common interfaces
        self.vcc = Net.fresh(f"{self.name}_VCC")
        self.gnd = Net("GND")
        
        # By pin function from the part's pinout (was: numbers keyed on "ACS758" in the name,
        # and a silent ``except KeyError: pass`` for every other part).
        connect_role(self.ic, "VCC", self.vcc, pin_map=pin_map)
        connect_role(self.ic, "GND", self.gnd, pin_map=pin_map)
        if role_pins(self.ic, "IP_POS", pin_map=pin_map, required=False):
            self.ip_pos = Net.fresh(f"{self.name}_IP_POS")
            self.ip_neg = Net.fresh(f"{self.name}_IP_NEG")
            connect_role(self.ic, "IP_POS", self.ip_pos, pin_map=pin_map)
            connect_role(self.ic, "IP_NEG", self.ip_neg, pin_map=pin_map)
        if interface == "Analog":
            self.out = Net.fresh(f"{self.name}_VOUT")
            connect_role(self.ic, "OUT", self.out, pin_map=pin_map)

        self.power = self.declare_interface("power", vcc=self.vcc, gnd=self.gnd)
        if interface == "Analog":
            self.v_out = self.declare_interface("v_out", vout=self.out)
        elif interface == "I2C":
            self.i2c = self.declare_interface("i2c", scl=self.ic["SCL"], sda=self.ic["SDA"])


class GasSensor(Module, _ParametricMixin):
    """Parametric Gas/VOC Sensor."""

    def __init__(self, gas_type: str = "CO2", **kwargs):
        raise NotImplementedError(
            "GasSensor has no implementation yet (it used to return an empty module). Select a part "
            "with Component(\"<part>\") and wire it with openhac.core.pin_roles.connect_role."
        )


class LightSensor(Module, _ParametricMixin):
    """Parametric Ambient Light Sensor."""

    def __init__(self, **kwargs):
        raise NotImplementedError(
            "LightSensor has no implementation yet (it used to return an empty module). Select a part "
            "with Component(\"<part>\") and wire it with openhac.core.pin_roles.connect_role."
        )


class ProximitySensor(Module, _ParametricMixin):
    """Parametric Proximity/Distance Sensor."""

    def __init__(self, technology: str = "IR", **kwargs):
        raise NotImplementedError(
            "ProximitySensor has no implementation yet (it used to return an empty module). Select a part "
            "with Component(\"<part>\") and wire it with openhac.core.pin_roles.connect_role."
        )

"""
Parametric UI component classes.

LEDs (with auto-resistor calculation) and Buttons.
"""

from openhac.core.base import Component, Module
from openhac.stdlib.passives import _ParametricMixin, Resistor
from openhac.core.net import Net
from openhac.core.pin_roles import connect_role, connect_two_terminal


class IndicatorLED(Module, _ParametricMixin):
    """Parametric LED with integrated current-limiting resistor.

    Args:
        color: LED color, e.g. "red", "green", "blue", "white".
        current_ma: Desired forward current in milliamps.
        v_supply: Voltage of the driving rail (V) for resistor calculation.
        package: LED SMD package (e.g. "0603", "0805").
    """

    def __init__(self, color: str = "green", current_ma: float = 10.0, *,
                 v_supply: float, package: str = "0603", v_f: float | None = None,
                 resistor_package: str | None = None, pin_map=None, **kwargs):
        super().__init__(f"LED_{color.upper()}")

        db = Component.db

        desc = f"IndicatorLED(color={color}, current={current_ma}mA, v_supply={v_supply}V)"

        comp_data, was_fallback = db.parametric_search(
            "leds",
            color=color,
            package=package
        )

        if comp_data is None:
            generic_name = f"LED_{color.upper()}_{package}"
            comp_data = db.get_component(generic_name)
            if comp_data is None:
                comp_data = Component._live_lookup(generic_name)
            if comp_data is None:
                self._raise_not_found(desc)
            was_fallback = True

        if was_fallback:
            self._warn_soft_fallback(desc, comp_data)

        self.led = self.add(Component(comp_data["generic_name"], comp_data=comp_data, **kwargs))

        # Series resistor from the LED's forward voltage (catalog or v_f=); no assumed Vf.
        if v_f is None:
            raw = comp_data.get("v_f") or comp_data.get("forward_voltage")
            v_f = float(str(raw).rstrip("Vv")) if raw not in (None, "") else None
        if v_f is None:
            raise ValueError(f"{desc}: catalog row has no forward voltage; pass v_f=.")
        if v_supply <= v_f:
            raise ValueError(f"{desc}: supply {v_supply} V does not exceed forward voltage {v_f} V.")
        from openhac.compiler.parametric_solvers import format_resistance, get_e_series

        r_ideal = (v_supply - v_f) / (current_ma / 1000.0)
        # Next E24 value at or above the ideal keeps the current at or below current_ma.
        r_val = min(v for v in get_e_series(series="E24", min_val=1.0, max_val=1e7) if v >= r_ideal)
        rkw = {"package": resistor_package} if resistor_package else {}
        self.res = self.add(Resistor(value=format_resistance(r_val), **rkw))

        # Internal wiring: [Supply] -> [Resistor] -> [LED Anode] | [LED Cathode] -> [GND]
        self.vin = Net.fresh(f"{self.name}_VIN")
        self.gnd = Net("GND")
        self._inter = Net.fresh(f"{self.name}_LED_ANODE")

        connect_two_terminal(self.res._comp, self.vin, self._inter)
        # KiCad LED pin 1 is the cathode; by role, not number (1=anode reversed the LED).
        connect_role(self.led, "ANODE", self._inter, pin_map=pin_map)
        connect_role(self.led, "CATHODE", self.gnd, pin_map=pin_map)

        self.power = self.declare_interface("power", self.vin, self.gnd)


class Button(Module, _ParametricMixin):
    """Parametric tactile switch.

    Args:
        type: "tactile", "pushbutton".
        package: Package code (e.g. "SMD_3x6mm").
    """

    def __init__(self, type: str = "tactile", package: str = None, **kwargs):
        super().__init__(f"BTN_{type.upper()}")

        db = Component.db

        desc = f"Button(type={type})"

        comp_data, was_fallback = db.parametric_search(
            "switches",
            switch_type=type,
            package=package
        )

        if comp_data is None:
            generic_name = f"SW_{type.upper()}"
            comp_data = db.get_component(generic_name)
            if comp_data is None:
                comp_data = Component._live_lookup(generic_name)
            if comp_data is None:
                self._raise_not_found(desc)
            was_fallback = True

        if was_fallback:
            self._warn_soft_fallback(desc, comp_data)

        self._comp = self.add(Component(comp_data["generic_name"], comp_data=comp_data, **kwargs))

        # Standard 2-pin switch
        self.p1 = Net.fresh(f"{self.name}_P1")
        self.p2 = Net.fresh(f"{self.name}_P2")
        self._comp["1"] += self.p1
        self._comp["2"] += self.p2

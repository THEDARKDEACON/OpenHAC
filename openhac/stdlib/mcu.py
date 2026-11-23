"""
Parametric MCU module.

Supports family-based lookup (e.g. MCU(family="STM32F407")) and
direct MPN lookup (e.g. MCU(mpn="ESP32-WROOM-32E")).
"""

from openhac.core.base import Component, Module
from openhac.stdlib.passives import _ParametricMixin
from openhac.core.net import Net
from openhac.core.pin_roles import connect_role


class MCU(Module, _ParametricMixin):
    """Parametric microcontroller module.

    Args:
        family: MCU family for fuzzy match, e.g. "STM32F407", "ESP32".
        mpn: Exact manufacturer part number (or catalog generic name / LCSC id).
        package: Package code (optional).
        current_ma: Supply current for the power budget (no assumed default).
        pin_map: Explicit role -> pin numbers when the pinout lacks names.

    All other pins stay on ``self._comp`` for the design to connect.
    """

    def __init__(self, family: str = None, mpn: str = None,
                 package: str = None, *, current_ma: float | None = None, pin_map=None, **kwargs):
        name = f"MCU_{mpn or family or 'Generic'}"
        super().__init__(name)

        db = Component.db

        desc = "MCU(" + \
               (f"family={family}" if family else "") + \
               (f", mpn={mpn}" if mpn else "") + \
               (f", package={package}" if package else "") + ")"

        comp_data, was_fallback = db.parametric_search(
            "microcontrollers",
            family=family,
            mpn=mpn,
            package=package,
        )

        if comp_data is None:
            # Try direct generic_name lookup
            if mpn:
                comp_data = db.get_component(mpn)
            if comp_data is None and family:
                # Search for family in generic names
                results = db.search_components(query=family, category="microcontrollers")
                if results:
                    comp_data = results[0]
                    was_fallback = True
            if comp_data is None:
                lookup_term = mpn or family or "Generic_MCU"
                comp_data = Component._live_lookup(lookup_term)
                if comp_data:
                    was_fallback = True

        if comp_data is None:
            self._raise_not_found(desc)

        if was_fallback:
            self._warn_soft_fallback(desc, comp_data)

        self._comp = self.add(Component(comp_data["generic_name"], comp_data=comp_data, **kwargs))

        # Every supply / ground pin by function (was: first match of VDD/VCC/3V3, then pin
        # "1" as supply and "2" as ground, leaving the other VDD pins floating).
        self.vcc = Net.fresh(f"{name}_VCC")
        self.gnd = Net("GND")
        connect_role(self._comp, "VCC", self.vcc, pin_map=pin_map)
        connect_role(self._comp, "GND", self.gnd, pin_map=pin_map)
        if current_ma is not None:
            self.max_current_draw_ma = float(current_ma)

        self.power = self.declare_interface("power", self.vcc, self.gnd)


# The part-specific wrappers ESP32_WROOM, ESP32S3_WROOM and Teensy41 were removed: they
# hard-coded one part each and invented VCC/EN pins those parts do not have. Use
# ``MCU(mpn="ESP32-WROOM-32E")`` (or any part) and connect its pins by name.

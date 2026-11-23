"""PRO-040: USB-C CC 5.1k sink straps recipe."""

from __future__ import annotations

from openhac.core.base import Component, Module
from openhac.core.net import Net


class UsbCcStrapsRecipe(Module):
    """Dual 5.1k CC pull-downs for a USB-C sink (no receptacle — wire to connector)."""

    RECIPE_ID = "usb_cc_straps"
    RECIPE_VERSION = "1.0.0"

    def __init__(
        self,
        *,
        name: str = "UsbCcStraps",
        r_comp_data: dict,
        cc1_net: Net | None = None,
        cc2_net: Net | None = None,
        gnd_net: Net | None = None,
        **kwargs,
    ):
        super().__init__(name, **kwargs)
        self.cc1 = cc1_net or Net.fresh(f"{self.name}_CC1")
        self.cc2 = cc2_net or Net.fresh(f"{self.name}_CC2")
        self.gnd = gnd_net or Net("GND")

        self.r_cc1 = self.add(Component(str(r_comp_data["generic_name"]), comp_data=r_comp_data))
        self.r_cc2 = self.add(Component(str(r_comp_data["generic_name"]), comp_data=dict(r_comp_data)))

        self.r_cc1["1"] += self.cc1
        self.r_cc1["2"] += self.gnd
        self.r_cc2["1"] += self.cc2
        self.r_cc2["2"] += self.gnd

        self.declare_interface("cc", self.cc1, self.cc2, self.gnd)

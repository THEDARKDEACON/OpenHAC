"""PRO-040: RS-485 PHY + local bypass recipe."""

from __future__ import annotations

from openhac.core.base import Component, Module
from openhac.core.net import Net


class Rs485PhyRecipe(Module):
    """RS-485 transceiver with local VCC bypass (caller supplies catalog rows)."""

    RECIPE_ID = "rs485_phy"
    RECIPE_VERSION = "1.0.0"

    def __init__(
        self,
        *,
        name: str = "Rs485Phy",
        phy_comp_data: dict,
        bypass_comp_data: dict,
        vcc_net: Net | None = None,
        gnd_net: Net | None = None,
        **kwargs,
    ):
        super().__init__(name, **kwargs)
        self.vcc = vcc_net or Net.fresh(f"{self.name}_VCC")
        self.gnd = gnd_net or Net("GND")
        self.a = Net.fresh(f"{self.name}_A")
        self.b = Net.fresh(f"{self.name}_B")
        self.di = Net.fresh(f"{self.name}_DI")
        self.ro = Net.fresh(f"{self.name}_RO")

        self.ic = self.add(Component(str(phy_comp_data["generic_name"]), comp_data=phy_comp_data))
        self.c_bypass = self.add(
            Component(str(bypass_comp_data["generic_name"]), comp_data=bypass_comp_data)
        )

        self.ic["VCC"] += self.vcc
        self.ic["GND"] += self.gnd
        self.ic["A"] += self.a
        self.ic["B"] += self.b
        self.ic["DI"] += self.di
        self.ic["RO"] += self.ro

        self.c_bypass["1"] += self.vcc
        self.c_bypass["2"] += self.gnd

        self.declare_interface("power", self.vcc, self.gnd)
        self.declare_interface("bus", self.a, self.b)
        self.declare_interface("uart", self.di, self.ro)

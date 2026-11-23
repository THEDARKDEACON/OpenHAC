"""PRO-040: LDO + bulk + local decoupling recipe."""

from __future__ import annotations

from openhac.core.base import Component, Module
from openhac.core.net import Net


class LdoRailRecipe(Module):
    """LDO with bulk output and local decoupling (assistive pack — not a fab claim).

    Pass ``ldo_comp_data`` / capacitor rows from the catalog or a test fixture.
    """

    RECIPE_ID = "ldo_rail"
    RECIPE_VERSION = "1.0.0"

    def __init__(
        self,
        *,
        name: str = "LdoRail",
        ldo_comp_data: dict | None = None,
        bulk_comp_data: dict | None = None,
        decouple_comp_data: dict | None = None,
        v_out: float | None = None,
        vin_net: Net | None = None,
        vout_net: Net | None = None,
        gnd_net: Net | None = None,
        **kwargs,
    ):
        super().__init__(name, **kwargs)
        self.vin = vin_net or Net.fresh(f"{self.name}_VIN")
        self.vout = vout_net or Net.fresh(f"{self.name}_VOUT")
        self.gnd = gnd_net or Net("GND")

        # CTX-004: when catalog rows are omitted, search by rail context.
        if ldo_comp_data is None and v_out is not None:
            from openhac.core.base import Component as _C

            ldo_comp_data, _ = _C.db.parametric_search("voltage_regulators", v_out=v_out) or (None, False)
        if bulk_comp_data is None and v_out is not None:
            from openhac.core.base import Component as _C

            rail = float(v_out)
            want_v = max(6.3, 2.0 * rail)
            bulk_comp_data, _ = _C.db.parametric_search(
                "capacitors", value="10u", package="0805"
            ) or (None, False)
            if bulk_comp_data is not None:
                bulk_comp_data = dict(bulk_comp_data)
                bulk_comp_data.setdefault("voltage_rating", want_v)
        if decouple_comp_data is None:
            from openhac.core.base import Component as _C

            decouple_comp_data, _ = _C.db.parametric_search(
                "capacitors", value="100n", package="0402"
            ) or (None, False)

        if not ldo_comp_data or not bulk_comp_data or not decouple_comp_data:
            raise ValueError(
                "LdoRailRecipe requires ldo/bulk/decouple catalog rows "
                "(or v_out for CTX-004 parametric search)."
            )

        self.ldo = self.add(
            Component(str(ldo_comp_data["generic_name"]), comp_data=ldo_comp_data)
        )
        self.c_bulk = self.add(
            Component(str(bulk_comp_data["generic_name"]), comp_data=bulk_comp_data)
        )
        self.c_dec = self.add(
            Component(str(decouple_comp_data["generic_name"]), comp_data=decouple_comp_data)
        )

        # Common 3-pin LDO mapping: IN / OUT / GND (by pin name when present).
        self.ldo["IN"] += self.vin
        self.ldo["OUT"] += self.vout
        self.ldo["GND"] += self.gnd
        self.c_bulk["1"] += self.vout
        self.c_bulk["2"] += self.gnd
        self.c_dec["1"] += self.vout
        self.c_dec["2"] += self.gnd

        self.declare_interface("power_in", self.vin, self.gnd)
        self.declare_interface("power_out", self.vout, self.gnd)

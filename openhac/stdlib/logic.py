"""
Parametric logic component classes.

Level shifters, gates, and buffers.
"""

from openhac.core.base import Component, Module
from openhac.stdlib.passives import _ParametricMixin, Capacitor
from openhac.core.net import Net


class LevelShifter(Module, _ParametricMixin):
    """Parametric voltage level translator.

    Args:
        v_a: Voltage of domain A (V).
        v_b: Voltage of domain B (V).
        channels: Number of signal channels.
        bidirectional: If True, supports auto-direction sensing (e.g. TXB/TXS).
    """

    def __init__(self, v_a: float = 3.3, v_b: float = 5.0,
                 channels: int = 4, bidirectional: bool = True, **kwargs):
        super().__init__(f"LevelShifter_{channels}CH")

        db = Component.db

        desc = f"LevelShifter(v_a={v_a}V, v_b={v_b}V, channels={channels})"

        comp_data, was_fallback = db.parametric_search(
            "logic_level_shifters",
            v_a=v_a,
            v_b=v_b,
            channels=channels,
            bidirectional=bidirectional
        )

        if comp_data is None:
            # No vendor-specific substitute on a catalog miss (this used to fall back to a
            # hard-coded part); add a matching row to the catalog or pass the part explicitly.
            self._raise_not_found(desc)

        if was_fallback:
            self._warn_soft_fallback(desc, comp_data)

        self.ic = self.add(Component(comp_data["generic_name"], comp_data=comp_data, **kwargs))
        
        # Two bypass caps for the two voltage domains
        self.c_a = self.add(Capacitor(value="100nF", package="0402"))
        self.c_b = self.add(Capacitor(value="100nF", package="0402"))

        self.va = Net.fresh(f"{self.name}_VA")
        self.vb = Net.fresh(f"{self.name}_VB")
        self.gnd = Net("GND")

        self.ic["VCCA"] += self.va, self.c_a.p1
        self.ic["VCCB"] += self.vb, self.c_b.p1
        self.ic["GND"] += self.gnd, self.c_a.p2, self.c_b.p2

        # Interfaces
        self.side_a = self.declare_interface("side_a", self.va, self.gnd)
        self.side_b = self.declare_interface("side_b", self.vb, self.gnd)

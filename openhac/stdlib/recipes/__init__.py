"""Versioned stdlib recipe packs (PRO-040).

Thin, reusable Module patterns. Callers supply catalog rows via ``comp_data``
(or a seeded offline DB) — recipes do not hardcode demo MPNs into core.
"""

from __future__ import annotations

RECIPE_PACK_VERSION = "1.0.0"

from openhac.stdlib.recipes.ldo_rail import LdoRailRecipe
from openhac.stdlib.recipes.rs485_phy import Rs485PhyRecipe
from openhac.stdlib.recipes.usb_cc_straps import UsbCcStrapsRecipe

__all__ = [
    "RECIPE_PACK_VERSION",
    "LdoRailRecipe",
    "UsbCcStrapsRecipe",
    "Rs485PhyRecipe",
]

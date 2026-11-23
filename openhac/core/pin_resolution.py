"""Pin resolution pipeline: explicit → DB pinout → package template → fallback.

Extracted from ``Component`` methods in ``base.py`` so the logic can be tested
and reused without instantiating a full component.
"""

from __future__ import annotations

import json
import logging
import os
import re
import warnings
from typing import TYPE_CHECKING

from openhac.core.exceptions import OpenHaCError
from openhac.core.part import Pin

if TYPE_CHECKING:
    from openhac.database.db_manager import DatabaseManager

logger = logging.getLogger("openhac.core")


def _fabrication_mode() -> bool:
    """True when fabrication fail-closed policy applies (FAB-001)."""
    from openhac.core.policy import is_fabrication_mode

    return is_fabrication_mode()


def _strict_pinout() -> bool:
    """Refuse invented Pin_N even in handoff when OPENHAC_STRICT_PINOUT is set."""
    return (os.environ.get("OPENHAC_STRICT_PINOUT") or "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


# ---------------------------------------------------------------------------
# Public helpers
# ---------------------------------------------------------------------------

def pins_from_explicit(pins: dict) -> list[Pin]:
    """Convert explicit pin definitions to :class:`Pin` objects.

    Args:
        pins: ``{pin_number: ("pin_name", "pin_type"), ...}`` or
              ``{pin_number: "pin_name", ...}`` (defaults to ``"bidirectional"``).
    """
    result: list[Pin] = []
    for num, info in pins.items():
        if isinstance(info, (tuple, list)):
            if len(info) >= 2:
                name, pin_type = info[0], info[1]
            elif len(info) == 1:
                name, pin_type = info[0], "bidirectional"
            else:
                name, pin_type = str(num), "bidirectional"
            result.append(Pin(str(num), name, pin_type))
        else:
            result.append(Pin(str(num), str(info), "bidirectional"))
    return result


def get_pins_from_data(
    comp_data: dict,
    *,
    explicit_pins: dict | None = None,
    refuse_invented: bool | None = None,
) -> list[Pin]:
    """Resolve pinout for a component using a priority waterfall.

    Priority:
        1. *explicit_pins* provided by the caller / constructor
        2. ``pinout_json`` in *comp_data*
        3. Package template (via :func:`get_package_template_pins`)
        4. Generic numbered pins (last resort; refused in fabrication — FAB-001)

    When *refuse_invented* is True (default under fabrication), corrupt or missing
    pinout does not fall through to invented ``Pin_N`` pins.
    """
    if refuse_invented is None:
        refuse_invented = _fabrication_mode()
    gn = str(comp_data.get("generic_name") or "?")

    # Priority 1
    if explicit_pins:
        return pins_from_explicit(explicit_pins)

    # Priority 2
    pinout_json = comp_data.get("pinout_json")
    if pinout_json:
        try:
            pinout = json.loads(pinout_json)
            if not isinstance(pinout, list) or not pinout:
                raise KeyError("empty pinout")
            out = []
            for p in pinout:
                try:
                    unit = max(1, int(p.get("unit") or 1))
                except (TypeError, ValueError):
                    unit = 1
                out.append(
                    Pin(p["num"], p["name"], p.get("type", "bidirectional"), unit=unit)
                )
            return out
        except (json.JSONDecodeError, KeyError, TypeError) as e:
            if refuse_invented:
                raise OpenHaCError(
                    f"FAB-001: invalid pinout_json for {gn!r}; refusing invented pins in fabrication mode."
                ) from e
            logger.warning("Invalid pinout_json for %r (%s); falling back.", gn, e)

    # Priority 2.5: Replicate authentic manufacturer pinout from KiCad or vendor symbol
    ks = str(comp_data.get("kicad_symbol") or "").strip()
    sku = str(comp_data.get("supplier_sku") or "").strip()
    if not ks and sku.upper().startswith("C") and sku[1:].isdigit():
        ks = f"jlc2kicad_generated:{sku}"

    if ks:
        try:
            from openhac.compiler.kicad_sym_pinpos import pinout_from_kicad_symbol_id
            po = pinout_from_kicad_symbol_id(ks)
            if not po and sku.upper().startswith("C") and sku[1:].isdigit():
                from openhac.database.enrich import network_allowed

                if network_allowed():
                    try:
                        from openhac.database.jlc2kicad_integration import generate_symbol_from_lcsc
                        res = generate_symbol_from_lcsc(sku)
                        sym_id = res[0] if isinstance(res, tuple) else res
                        if sym_id:
                            po = pinout_from_kicad_symbol_id(sym_id) or pinout_from_kicad_symbol_id(ks)
                    except Exception as e:
                        logger.debug("JIT pinout fetch failed for %s: %s", sku, e)
            if po:
                out = []
                for p in po:
                    try:
                        unit = max(1, int(p.get("unit") or 1))
                    except (TypeError, ValueError):
                        unit = 1
                    out.append(
                        Pin(str(p["num"]), str(p.get("name") or p["num"]), str(p.get("type") or "bidirectional"), unit=unit)
                    )
                if out:
                    try:
                        comp_data["pinout_json"] = json.dumps(po)
                        from openhac.core.base import Component
                        if hasattr(Component, "db") and Component.db:
                            Component.db.update_component_fields(gn, {"pinout_json": json.dumps(po)})
                    except Exception:
                        pass
                    return out
        except Exception as e:
            logger.debug("Could not resolve manufacturer pinout from symbol %r: %s", ks, e)

    # Priority 3
    package = comp_data.get("package", "")
    category = comp_data.get("category", "")
    if package:
        template_pins = get_package_template_pins(package, category)
        if template_pins:
            return template_pins

    # Priority 4 — invent pins (handoff only; loud; optional strict refuse)
    pins = generate_generic_pins(comp_data)
    invented = any(str(getattr(p, "name", "")).startswith("Pin_") for p in pins)
    if invented:
        msg = (
            f"FAB-001: invented Pin_N pins for {gn!r} "
            f"(package={comp_data.get('package')!r}). "
            "Enrich pinout_json or provide explicit pins. "
            "Set OPENHAC_STRICT_PINOUT=1 to refuse outside fabrication."
        )
        if refuse_invented:
            raise OpenHaCError(
                f"FAB-001: no explicit pinout for {gn!r}; refusing invented Pin_N pins in fabrication mode. "
                "Enrich pinout_json or provide explicit pins."
            )
        if _strict_pinout():
            raise OpenHaCError(f"FAB-001 (OPENHAC_STRICT_PINOUT): {msg}")
        logger.warning("%s", msg)
        warnings.warn(msg, UserWarning, stacklevel=2)
        try:
            from openhac.core import base as core_base

            core_base._IMPLICIT_PIN_EVENTS.append(
                {
                    "generic_name": gn,
                    "refdes": "",
                    "pin_name": "Pin_N",
                    "invented": True,
                }
            )
        except Exception:
            pass
    return pins


def get_package_template_pins(package: str, category: str) -> list[Pin] | None:
    """Get pins from package templates for standard packages."""
    from openhac.templates.packages import get_package_template
    return get_package_template(package, category)


def generate_generic_pins(comp_data: dict) -> list[Pin]:
    """Generate generic numbered pins as fallback."""
    generic = str(comp_data.get("generic_name") or "").strip().upper()
    sym = str(comp_data.get("kicad_symbol") or "").strip().upper()
    if generic == "PWR_FLAG" or sym.endswith(":PWR_FLAG") or sym == "PWR_FLAG":
        return [Pin("1", "pwr", "power_out")]
    package = comp_data.get("package", "")
    pin_count = estimate_pin_count(package)
    if not pin_count:
        raise OpenHaCError(
            f"No pinout for {comp_data.get('generic_name')!r} and its package {package!r} does not "
            "state a pin count. Add the part's pinout (catalog overlay / seed) or pass pins=."
        )
    return [Pin(str(i), f"Pin_{i}", "bidirectional") for i in range(1, pin_count + 1)]


# Chip EIA / metric sizes are two-terminal, not pin counts. PERF-001 stores
# ``package`` from names like ``INDUCTOR_2R2_2520`` / ``C_10UF_0805``.
_TWO_PIN_CHIP_PACKAGES = frozenset(
    {
        "0201",
        "0402",
        "0603",
        "0805",
        "1206",
        "1210",
        "2010",
        "2512",
        "2520",
        "01005",
        "1608",
        "2012",
        "3216",
        "3225",
        "4532",
        "6332",
    }
)


def estimate_pin_count(package: str) -> int | None:
    """Pad count stated by a package name (``SOIC-8`` → 8, ``0603`` → 2), else None.

    Only counts that the package name states are returned. There is no default: the old
    fallbacks (8 pins for anything unknown, and the companion helpers that guessed a
    package and a KiCad footprint from a pin count) produced plausible but wrong parts.
    """
    if not package:
        return None
    pkg = str(package).strip()
    compact = re.sub(r"[^0-9A-Za-z]", "", pkg).upper()
    if compact in _TWO_PIN_CHIP_PACKAGES or re.fullmatch(r"\d{4}", pkg):
        return 2
    pkg_u = pkg.upper().replace("-", "")
    if pkg_u in ("SOT23", "SOT23F"):
        return 3
    prefixed = re.search(r"[A-Za-z].*?(\d+)\s*$", pkg)
    if prefixed:
        n = int(prefixed.group(1))
        return n if 1 <= n <= 2048 else None
    return None


def create_comp_data_from_explicit_pins(
    generic_name: str,
    pins: dict,
    db: "DatabaseManager | None" = None,  # noqa: ARG001 — kept for API compatibility
) -> dict:
    """Component record for a part defined only by ``pins=`` in the design.

    Contains exactly what the design stated: the pinout. Package, footprint and MPN are
    left empty (pass ``footprint=`` on the Component); they used to be guessed from the
    pin count (8 pins → SOIC-8) and the guess was cached into the catalog as if verified.
    """
    pinout = [
        {
            "num": str(k),
            "name": (v[0] if isinstance(v, (tuple, list)) and v else v) if not isinstance(v, dict) else v.get("name", k),
            "type": (v[1] if isinstance(v, (tuple, list)) and len(v) > 1 else "bidirectional"),
        }
        for k, v in pins.items()
    ]
    return {
        "generic_name": generic_name,
        "mpn": "",
        "manufacturer": "",
        "description": f"Design-defined component with {len(pins)} pins",
        "category": "",
        "package": "",
        "kicad_symbol": "",
        "kicad_footprint": "",
        "pinout_json": json.dumps(pinout),
    }



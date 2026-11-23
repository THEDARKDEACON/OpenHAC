"""Reference designator prefix logic and MCU pin-name alias helpers.

Extracted from ``base.py`` so ``Component`` and tests can import without
pulling the entire module tree.
"""

from __future__ import annotations

import re


def component_pin_access_aliases(key: object) -> list[str]:
    """MCU pin-name shorthands (e.g. ``PA12_USB_DP`` → ``PA12``).

    Board code should use the same pin names as the KiCad symbol where possible;
    this helper only covers stable, non-ambiguous suffix stripping for STM32-style
    labels.
    """
    ks = str(key).strip()
    if not ks:
        return []
    alts: list[str] = []
    for rx in (
        r"^(P[A-Z]\d+)_[A-Z0-9][A-Z0-9_]*$",  # PA12_USB_DP, PB6_I2C1_SCL
        r"^(PH\d+)_[A-Z0-9][A-Z0-9_]*$",  # PH0_OSC_IN
        r"^(PC\d+)_[A-Z0-9][A-Z0-9_]*$",  # PC14_OSC32_IN
    ):
        m = re.match(rx, ks)
        if m:
            alts.append(m.group(1))
            break
    seen: set[str] = {ks}
    out: list[str] = []
    for a in alts:
        if a not in seen:
            seen.add(a)
            out.append(a)
    return out


# Legacy alias — base.py and external code may reference the underscore-prefixed name.
_component_pin_access_aliases = component_pin_access_aliases


#: Map from component category substrings to IEC 60617 reference designator prefixes.
CATEGORY_REFDES_MAP: dict[str, str] = {
    "resistor": "R",
    "capacitor": "C",
    "inductor": "L",
    "led": "D",
    "diode": "D",
    "transistor": "Q",
    "mosfet": "Q",
    "ic": "U",
    "mcu": "U",
    "microcontroller": "U",
    "connector": "J",
    "header": "J",
    "crystal": "Y",  # KiCad Device:Crystal reference prefix
    "switch": "S",
    "button": "S",
    "relay": "K",
    "fuse": "F",
    "transformer": "T",
}

#: Generic-name prefixes that map to a known refdes letter.
_GENERIC_NAME_PREFIXES: tuple[tuple[str, str], ...] = (
    ("MCU_", "U"),
    ("IMU_", "U"),
    ("BARO_", "U"),
    ("MAG_", "U"),
    ("FLASH_", "U"),
    ("LDO_", "U"),
    ("BUCK_", "U"),
    ("ESD_", "U"),
    ("CONN_", "J"),
    ("USB_", "J"),
)


def get_refdes_prefix(
    category: str | None,
    *,
    generic_name: str | None = None,
    mpn: str | None = None,
) -> str:
    """Get reference designator prefix based on component category."""
    gn_u = str(generic_name or "").strip().upper()
    if gn_u.startswith("XTAL_"):
        return "Y"  # IEEE 315 / KiCad convention for crystals (matches the category map)
    for prefix, rfx in _GENERIC_NAME_PREFIXES:
        if gn_u.startswith(prefix):
            return rfx
    if gn_u.startswith("LED_"):
        return "D"
    if gn_u.startswith("SW_"):
        return "S"

    if not category:
        return "U"  # Default to IC prefix
    cat_lower = category.lower()
    # JLC / catalog motion-sensor categories (substring-safe before generic map).
    if any(
        m in cat_lower
        for m in ("accelerometer", "gyroscope", "barometer", "magnetometer")
    ):
        return "U"
    for key, prefix in CATEGORY_REFDES_MAP.items():
        if key in cat_lower:
            return prefix
    return "U"  # Default to IC prefix


#: Schematic-only symbols: they anchor ERC (PWR_FLAG) but are not physical parts, so they
#: must not reach the netlist, BOM or PCB.
_VIRTUAL_PART_NAMES = frozenset({"PWR_FLAG"})


def is_virtual_part(part: object) -> bool:
    """True for schematic-only parts (``PWR_FLAG`` / ``power:*`` symbols)."""
    if part is None:
        return False
    for attr in ("name", "value"):
        if str(getattr(part, attr, "") or "").strip().upper() in _VIRTUAL_PART_NAMES:
            return True
    fields = getattr(part, "fields", None)
    if isinstance(fields, dict):
        sym = str(fields.get("kicad_symbol") or "").strip()
        if sym.lower().startswith("power:"):
            return True
    return False


def find_duplicate_refdes(refs) -> dict[str, int]:
    """Return ``{refdes: count}`` for every designator used more than once."""
    counts: dict[str, int] = {}
    for r in refs:
        key = str(r or "").strip()
        if key:
            counts[key] = counts.get(key, 0) + 1
    return {r: n for r, n in counts.items() if n > 1}

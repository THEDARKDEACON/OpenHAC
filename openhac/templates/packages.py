"""Package templates for standard component packages.

Provides pinout definitions for common SMD packages.
This is used when explicit pin definitions are not provided by the user.
"""

from openhac.core.part import Pin


def _clone_pins(pins: list[Pin] | None) -> list[Pin] | None:
    """Return new Pin instances so callers never share template objects.

    Package templates are module-level lists. Returning them by identity made
    every 0805 (and SOT-23, SOIC-8, …) part share the same Pin objects, so
    wiring the second resistor mutated the first (PERF-001 auto-fills
    ``package`` from names like ``R_10k_0805``, which hits this path).
    """
    if pins is None:
        return None
    return [
        Pin(
            p.number,
            p.name,
            p.pin_type,
            logic_level=getattr(p, "logic_level", None),
            voltage_rating=getattr(p, "voltage_rating", None),
            current_limit=getattr(p, "current_limit", None),
            unit=getattr(p, "unit", 1),
        )
        for p in pins
    ]


# Two-pad chip packages. Pad numbering (1, 2) is defined by the package; pin *function*
# is not, so templates are chosen by category below. Multi-pin templates that assigned
# functions by package alone (every SOT-23 as G/S/D, every SOT-23-5 as an LDO, every
# SOT-223 as IN/GND/OUT) were removed: a part's pin functions come from its own data.
_CHIP_PACKAGES = frozenset(
    {"01005", "0201", "0402", "0603", "0805", "1206", "1210", "1812", "2010", "2512", "2520"}
)

# KiCad footprint conventions: diode / LED pad 1 = cathode; polarized capacitor pad 1 = +.
_NONPOLAR = (Pin("1", "1", "passive"), Pin("2", "2", "passive"))
_DIODE = (Pin("1", "K", "passive"), Pin("2", "A", "passive"))
_POLAR_CAP = (Pin("1", "+", "passive"), Pin("2", "-", "passive"))

_POLAR_CAP_WORDS = ("tantalum", "electrolytic", "polar", "polymer")
_DIODE_WORDS = ("led", "diode", "zener", "tvs", "schottky", "rectifier")
_NONPOLAR_WORDS = ("resistor", "capacitor", "inductor", "ferrite", "bead", "fuse", "thermistor", "varistor")

# Runtime-registered templates (register_custom_template); empty by default.
PACKAGE_TEMPLATES: dict[str, list[Pin]] = {}


def _chip_template(category: str) -> tuple[Pin, ...] | None:
    cat = (category or "").lower()
    if any(w in cat for w in _POLAR_CAP_WORDS):
        return _POLAR_CAP
    if any(w in cat for w in _DIODE_WORDS):
        return _DIODE
    if any(w in cat for w in _NONPOLAR_WORDS):
        return _NONPOLAR
    return None  # unknown category: polarity unknown, so no template


def get_package_template(package: str, category: str = "") -> list[Pin] | None:
    """Pins for *package* when they follow from the package and the part's category.

    Only two-pad chip packages qualify, and only for categories whose polarity is known;
    anything else returns None so the caller must use the part's own pinout data.
    """
    if package in PACKAGE_TEMPLATES:
        return _clone_pins(PACKAGE_TEMPLATES[package])
    normalized = str(package or "").upper().replace("-", "").replace("_", "")
    for chip in _CHIP_PACKAGES:
        if normalized == chip or normalized.endswith(chip) and len(normalized) - len(chip) <= 4:
            tpl = _chip_template(category)
            return _clone_pins(list(tpl)) if tpl else None
    return None


def register_custom_template(package: str, pins: list[Pin]) -> None:
    """Register a custom package template at runtime.
    
    Useful for adding support for non-standard packages.
    
    Args:
        package: Package identifier
        pins: List of Pin objects defining the package pinout
    """
    PACKAGE_TEMPLATES[package] = pins

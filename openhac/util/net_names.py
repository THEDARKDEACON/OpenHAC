"""Recognising supply rails by name."""

from __future__ import annotations

import re

_RAIL_WORDS = ("VCC", "VDD", "VIN", "VBUS", "VBAT", "VSYS", "VOUT", "PWR", "BAT", "VBATT", "VMOT", "VLED")


def is_rail_name(name_upper: str) -> bool:
    """A supply rail by name: every word is a rail word or a voltage (``3V3``, ``VBUS_5V``,
    ``USBVCC``, ``VDD_1V1``). A substring test typed ``VIN_HALF`` (a divider node) and
    ``VDD_SENSE`` as rails, which gave signal nets power symbols and PWR_FLAGs; such nets
    are typed by their pins instead.
    """
    words = [w for w in re.split(r"[^A-Z0-9]+", name_upper.lstrip("+")) if w]
    if not words:
        return False

    def railish(w: str) -> bool:
        return (w in _RAIL_WORDS or w.endswith(("VCC", "VDD")) or w.startswith(("VCC", "VDD", "VBAT"))
                or re.fullmatch(r"\d+V\d*", w) is not None or re.fullmatch(r"V\d+V?\d*", w) is not None)

    qualifiers = {"IO", "CORE", "ANA", "DIG", "USB", "MCU", "AUX", "RF", "SYS", "ISO", "MAIN", "LOGIC", "A", "D"}
    return any(railish(w) for w in words) and all(railish(w) or w in qualifiers for w in words)

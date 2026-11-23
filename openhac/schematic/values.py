"""What an engineer expects in a schematic's Value field.

OpenHaC stamps a part's generic name into ``Value`` (``C_MCU_100N_A``, ``R_SCL_4K7``,
``NCP1117_3V3``). A schematic reader expects the value: ``100nF``, ``4.7kΩ``, the part number
``NCP1117LPST33T3G``, a crystal's ``12MHz``. This picks the most useful text from the data the
part already carries, in order of authority (explicit value, catalog attributes, description,
then the tokens of the generic name), and leaves the name alone when nothing better is known.
"""

from __future__ import annotations

import re
from typing import Any

from openhac.schematic.util import part_fields, part_kicad_symbol, part_value

_SI = (("G", 1e9), ("M", 1e6), ("k", 1e3), ("", 1.0), ("m", 1e-3), ("µ", 1e-6), ("n", 1e-9), ("p", 1e-12))


def format_eng(value: float, unit: str) -> str:
    """100e-9, "F" -> "100nF"; 4700, "Ω" -> "4.7kΩ"; 0.5, "Ω" -> "500mΩ"."""
    if value == 0:
        return f"0{unit}"
    for prefix, mult in _SI:
        if abs(value) >= mult * 0.9999:
            n = value / mult
            text = f"{n:.3g}"
            if "e" in text:
                text = f"{n:.0f}"
            return f"{text}{prefix}{unit}"
    return f"{value:.3g}{unit}"


_MULT = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "m": 1e-3, "k": 1e3, "r": 1.0, "M": 1e6, "g": 1e9}


def _parse_token(tok: str, kind: str) -> float | None:
    """Value in a name/description token: ``100N``, ``4K7``, ``27R``, ``10uF``, ``120`` (ohms)."""
    t = tok.strip().replace("Ω", "").replace("ohm", "").replace("Ohm", "")
    unit = {"R": "", "C": "F", "L": "H"}[kind]
    if unit:
        t = re.sub(rf"(?i){unit}$", "", t)
    m = re.fullmatch(r"(\d+)([pPnNuUµmMkKrR])(\d+)", t)  # 4K7, 0R1, 4u7
    if m:
        whole, p, frac = m.groups()
        mult = 1e6 if p == "M" else _MULT[p.lower()]
        val = float(f"{whole}.{frac}") * mult
    else:
        m = re.fullmatch(r"(\d+(?:\.\d+)?)([pPnNuUµmMkKrR]?)", t)
        if not m:
            return None
        num, p = m.groups()
        if not p:
            if kind != "R":  # a bare number is ohms; for C and L it says nothing
                return None
            mult = 1.0
        elif p == "M":
            mult = 1e6 if kind == "R" else 1e-3  # "M" in a capacitor name is milli
        else:
            mult = _MULT[p.lower()]
        val = float(num) * mult
    if kind == "C" and not (1e-13 <= val <= 1.0):
        return None
    if kind == "L" and not (1e-10 <= val <= 10.0):
        return None
    if kind == "R" and not (0.0 <= val <= 1e9):
        return None
    return val


def _tokens(text: str) -> list[str]:
    return [t for t in re.split(r"[\s_,;/()]+", str(text or "")) if t]


def _passive_value(part: Any, kind: str) -> float | None:
    comp = dict(getattr(part, "_comp_data", None) or {})
    fields = part_fields(part)
    explicit = fields.get("value") or comp.get("value")
    sources = [str(explicit)] if explicit else []
    try:
        from openhac.database.electrical_params import params_from_row

        key = {"R": "resistance", "C": "capacitance", "L": "inductance"}[kind]
        p = params_from_row(comp).get(key) if comp else None
        if p is not None and isinstance(p.value, (int, float)):
            return float(p.value)
    except Exception:  # noqa: BLE001 - catalog data is optional here
        pass
    sources += [str(comp.get("description") or ""), str(comp.get("value_norm") or ""), part_value(part),
                str(comp.get("generic_name") or "")]
    for src in sources:
        # Last matching token: names put the value near the end (C_MCU_100N_A, R_SCL_4K7).
        hits = [v for v in (_parse_token(t, kind) for t in _tokens(src)) if v is not None]
        if hits:
            return hits[-1]
    return None


_FREQ = re.compile(r"(\d+(?:\.\d+)?)\s*([kKmM])(?:HZ|Hz|hz)?$")


def _crystal_value(part: Any) -> str | None:
    comp = dict(getattr(part, "_comp_data", None) or {})
    for src in (comp.get("description"), part_value(part), comp.get("generic_name")):
        for tok in _tokens(str(src or "")):
            m = _FREQ.fullmatch(tok)
            if m and (tok.lower().endswith("hz") or "xtal" in str(src).lower() or "crystal" in str(src).lower()):
                num, p = m.groups()
                return f"{num}{'k' if p.lower() == 'k' else 'M'}Hz"
    return None


def _mpn(part: Any) -> str:
    comp = dict(getattr(part, "_comp_data", None) or {})
    fields = part_fields(part)
    mpn = str(fields.get("MPN") or comp.get("mpn") or "").strip()
    generic = str(comp.get("generic_name") or part_value(part) or "")
    if not mpn or mpn == generic or mpn.upper().startswith(("OPENHAC", "GENERIC")):
        return ""
    return mpn


def display_value(part: Any) -> str:
    """The Value text for the schematic (falls back to the part's own value)."""
    from openhac.database.electrical_params import canonical_family

    raw = part_value(part)
    comp = dict(getattr(part, "_comp_data", None) or {})
    fam = canonical_family(comp.get("category") or part_fields(part).get("category"), part_kicad_symbol(part))
    kind = {"resistor": "R", "capacitor": "C", "inductor": "L", "ferrite": "L"}.get(fam)
    if kind:
        v = _passive_value(part, kind)
        if v is not None:
            return format_eng(v, {"R": "Ω", "C": "F", "L": "H"}[kind])
        return raw
    if fam in ("crystal", "oscillator"):
        f = _crystal_value(part)
        return f or _mpn(part) or raw
    if fam in ("connector", "switch"):
        sym = part_kicad_symbol(part)
        name = sym.split(":", 1)[1] if ":" in sym else ""
        return name or raw
    return _mpn(part) or raw

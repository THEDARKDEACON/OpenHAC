"""Engineering-notation values (``4k7``, ``4.7k``, ``4700``, ``100nF``, ``0R1``, ``2M2``)."""

from __future__ import annotations

import math
import re

_MULT = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9, "R": 1.0, "r": 1.0}
_INFIX = re.compile(r"(\d+)([pnumkKMGRr])(\d+)")
_PLAIN = re.compile(r"(\d*\.?\d+(?:[eE][-+]?\d+)?)([pnumkKMGRr]?)")


def parse_eng_value(text: object) -> float | None:
    """Numeric value of an engineering string, or None if it is not one.

    ``m`` is milli and ``M`` is mega (case matters); ``R`` marks ohms or the decimal point
    (``0R1`` = 0.1). Trailing units (F, H, Ω, ohm, V, A, W, Hz) are ignored.
    """
    if isinstance(text, (int, float)):
        return float(text)
    s = str(text or "").strip().replace("µ", "u").replace("μ", "u").replace("Ω", "").replace(" ", "")
    s = re.sub(r"(?i)(ohms?|hz|[fhvaw])$", "", s)
    if not s:
        return None
    m = _INFIX.fullmatch(s)
    if m:
        whole, mult, frac = m.groups()
        return float(f"{whole}.{frac}") * _MULT[mult]
    m = _PLAIN.fullmatch(s)
    if m:
        num, mult = m.groups()
        return float(num) * (_MULT[mult] if mult else 1.0)
    return None


def same_value(a: float | None, b: float | None, rel: float = 1e-3) -> bool:
    return a is not None and b is not None and math.isclose(a, b, rel_tol=rel, abs_tol=1e-18)

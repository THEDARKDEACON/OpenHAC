"""Single-source PCB conductor physics (IPC-2221)."""

from __future__ import annotations

import math

OZ_TO_MIL = 1.378  # 1 oz copper ≈ 1.378 mil

# IPC-2221 conductor constants
_B = 0.44
_C = 0.725
_K_EXTERNAL = 0.048
_K_INTERNAL = 0.024


def ipc2221_width_mm(
    current_a: float,
    temp_rise_c: float = 10.0,
    thickness_oz: float = 1.0,
    *,
    layer: str = "external",
    min_width_mm: float = 0.25,
) -> float:
    """Minimum trace width (mm) per IPC-2221 for *current_a* Amperes.

    Uses ``I = k * ΔT^b * A^c`` with ``k=0.048`` (external) or ``k=0.024``
    (internal), ``b=0.44``, ``c=0.725``. Area is mil²; thickness uses
    :data:`OZ_TO_MIL`.
    """
    if current_a <= 0:
        return float(min_width_mm)
    if temp_rise_c <= 0:
        raise ValueError(f"temp_rise_c must be positive, got {temp_rise_c}")

    layer_l = str(layer or "external").strip().lower()
    k = _K_INTERNAL if layer_l in ("internal", "inner", "int") else _K_EXTERNAL

    area_mils2 = (float(current_a) / (k * (float(temp_rise_c) ** _B))) ** (1.0 / _C)
    thickness_mils = float(thickness_oz) * OZ_TO_MIL
    if thickness_mils <= 0:
        raise ValueError(f"thickness_oz must be positive, got {thickness_oz}")
    width_mils = area_mils2 / thickness_mils
    width_mm = width_mils * 0.0254
    return float(max(width_mm, min_width_mm))


def whole_um_up(width_mm: float) -> float:
    """*width_mm* rounded up to a whole micrometre.

    Net classes, DRC rules and the router's DSN each wrote a class width with their own
    rounding: DRC then asked for 0.5255 mm of a track FreeRouting had been told to draw
    0.525 mm wide. Rounding up keeps the width at or above what the current needs.
    """
    return math.ceil(float(width_mm) * 1000.0 - 1e-6) / 1000.0


# Deprecated alias — prefer :func:`ipc2221_width_mm`.
calculate_trace_width_ipc2152 = ipc2221_width_mm


def via_current_capacity_a(
    drill_mm: float,
    plating_um: float = 25.0,
    temp_rise_c: float = 10.0,
) -> float:
    """Approximate via barrel current capacity (A) using IPC-2221 internal constants.

    Barrel cross-section is modeled as ``A = π * drill_mils * plating_mils``
    (cylindrical shell unrolled to a rectangle), then
    ``I = k * ΔT^b * A^c`` with ``k=0.024``.
    """
    if drill_mm <= 0 or plating_um <= 0:
        return 0.0
    if temp_rise_c <= 0:
        raise ValueError(f"temp_rise_c must be positive, got {temp_rise_c}")

    drill_mils = float(drill_mm) / 0.0254
    plating_mils = float(plating_um) / 25.4
    area_mils2 = math.pi * drill_mils * plating_mils
    if area_mils2 <= 0:
        return 0.0
    return float(_K_INTERNAL * (float(temp_rise_c) ** _B) * (area_mils2 ** _C))


def vias_required(
    current_a: float,
    drill_mm: float = 0.3,
    plating_um: float = 25.0,
    temp_rise_c: float = 10.0,
) -> int:
    """Minimum number of vias needed to carry *current_a* at the given geometry."""
    if current_a <= 0:
        return 0
    cap = via_current_capacity_a(drill_mm, plating_um=plating_um, temp_rise_c=temp_rise_c)
    if cap <= 0:
        return 1
    return max(1, int(math.ceil(float(current_a) / cap)))

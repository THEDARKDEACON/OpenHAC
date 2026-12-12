"""HV-001 — IPC-2221B clearance and IEC 60664-1 creepage lookup tables.

These are engineering approximations for OpenHaC fabrication gates, not a
substitute for formal safety certification.
"""

from __future__ import annotations

from collections.abc import Sequence

from typing import Literal

# IPC-2221B Table 6-1 (selected B2 internal / B4 external uncoated) — volts peak → mm.
# Interpolated linearly between breakpoints.
_IPC2221_B2_INTERNAL = [
    (15, 0.05),
    (30, 0.05),
    (50, 0.1),
    (100, 0.1),
    (150, 0.2),
    (300, 0.4),
    (500, 0.8),
    (1000, 1.6),
]

_IPC2221_B4_EXTERNAL = [
    (15, 0.1),
    (30, 0.15),
    (50, 0.3),
    (100, 0.5),
    (150, 0.8),
    (300, 1.5),
    (500, 2.5),
    (1000, 5.0),
]

# IEC 60664-1 creepage (mm) for pollution degree 2, material group IIIa, basic insulation.
# Working voltage RMS → mm.
_IEC_CREEPAGE_PD2_IIIA_BASIC = [
    (50, 0.6),
    (100, 1.0),
    (150, 1.5),
    (300, 3.0),
    (600, 6.0),
    (1000, 10.0),
]

_IEC_CREEPAGE_PD2_IIIA_REINFORCED = [
    (50, 1.2),
    (100, 2.0),
    (150, 3.0),
    (300, 6.0),
    (600, 12.0),
    (1000, 20.0),
]


def _interp(table: Sequence[tuple[float, float]], voltage: float) -> float:
    v = max(0.0, float(voltage))
    if v <= table[0][0]:
        return float(table[0][1])
    for i in range(1, len(table)):
        v0, d0 = table[i - 1]
        v1, d1 = table[i]
        if v <= v1:
            t = (v - v0) / (v1 - v0) if v1 > v0 else 1.0
            return float(d0 + t * (d1 - d0))
    # Extrapolate past last breakpoint proportionally.
    v0, d0 = table[-2]
    v1, d1 = table[-1]
    slope = (d1 - d0) / (v1 - v0) if v1 > v0 else 0.0
    return float(d1 + slope * (v - v1))


def clearance_mm_ipc2221(
    voltage_v: float,
    *,
    location: Literal["internal", "external"] = "external",
) -> float:
    """Minimum electrical clearance (mm) from IPC-2221B Table 6-1 (approx)."""
    table = _IPC2221_B2_INTERNAL if location == "internal" else _IPC2221_B4_EXTERNAL
    return _interp(table, voltage_v)


def creepage_mm_iec60664(
    voltage_v: float,
    *,
    pollution_degree: int = 2,
    material_group: str = "IIIa",
    insulation: Literal["basic", "reinforced"] = "basic",
) -> float:
    """Creepage distance (mm) from IEC 60664-1 style tables (approx).

    Currently tabulated for pollution degree 2 / material group IIIa.
    Other combinations scale PD2 IIIa by published rough factors.
    """
    base = (
        _IEC_CREEPAGE_PD2_IIIA_REINFORCED
        if insulation == "reinforced"
        else _IEC_CREEPAGE_PD2_IIIA_BASIC
    )
    d = _interp(base, voltage_v)
    # Pollution degree scaling (rough).
    pd_scale = {1: 0.7, 2: 1.0, 3: 1.4}.get(int(pollution_degree), 1.0)
    # Material group: I better than IIIb.
    mg = str(material_group or "IIIa").upper().replace(" ", "")
    mg_scale = {"I": 0.8, "II": 0.9, "IIIA": 1.0, "IIIB": 1.15}.get(mg, 1.0)
    return float(d * pd_scale * mg_scale)


# Above this a net needs creepage distance as well as clearance (the HV-003 DC limit).
HAZARDOUS_V = 60.0


def spacing_mm_for_voltage(voltage_v: float) -> float:
    """Copper spacing (mm) a net at *voltage_v* needs from other nets, 0 for an unknown voltage.

    Spacing follows voltage, never current: a 12 V / 10 A rail needs a wide track and
    ordinary clearance. From :data:`HAZARDOUS_V` up it includes reinforced creepage, as
    HV-002 does, because the neighbour may be something a person can touch.
    """
    v = abs(float(voltage_v))
    if v <= 0.0:
        return 0.0
    need = clearance_mm_ipc2221(v)
    if v >= HAZARDOUS_V:
        need = max(need, creepage_mm_iec60664(v, insulation="reinforced"))
    return round(need, 3)


def emit_hv_clearance_rules(
    domain_pairs: list[tuple[str, str, float]],
    *,
    location: Literal["internal", "external"] = "external",
    insulation: Literal["basic", "reinforced"] = "basic",
) -> str:
    """Emit KiCad `.kicad_dru` clearance rules for voltage domain pairs.

    ``domain_pairs`` entries are ``(net_a, net_b, working_voltage_v)``.
    """
    lines = ["(version 1)", "; OpenHaC HV-002 clearance / creepage rules"]
    for a, b, volts in domain_pairs:
        clear = clearance_mm_ipc2221(volts, location=location)
        creep = creepage_mm_iec60664(volts, insulation=insulation)
        need = max(clear, creep)
        safe_a = str(a).replace('"', "")
        safe_b = str(b).replace('"', "")
        lines.append(
            f'(rule "HV_{safe_a}_{safe_b}"\n'
            f'  (condition "A.netName == \'{safe_a}\' && B.netName == \'{safe_b}\'")\n'
            f"  (constraint clearance (min {need:.3f}mm)))"
        )
    return "\n".join(lines) + "\n"

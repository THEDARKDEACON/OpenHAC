"""HV-001 — IPC-2221B clearance (Table 6-1) and IEC 60664-1 creepage (Table F.4) tables.

These are engineering approximations for OpenHaC fabrication gates, not a
substitute for formal safety certification.
"""

from __future__ import annotations

from collections.abc import Sequence

from typing import Literal

# IPC-2221B Table 6-1 "Electrical Conductor Spacing", minimum spacing (mm) for the DC or AC peak
# voltage between conductors. The table is a step function: a row applies to every voltage up to
# its upper bound (15 V row: 0-15 V, 30 V row: 16-30 V, ...). Columns: B1 internal conductors,
# B2 external uncoated (sea level to 3050 m), B4 external with a permanent polymer coating.
# Above 500 V each column adds a fixed amount per volt over 500 V.
# These replaced interpolated tables whose "external" column was neither B2 nor B4 and asked for
# half the B2 spacing between 31 and 50 V (0.225 mm at 40 V where the standard asks 0.6 mm).
_IPC2221B_ROWS: tuple[tuple[float, float, float, float], ...] = (
    # upper V, B1,   B2,   B4
    (15, 0.05, 0.1, 0.05),
    (30, 0.05, 0.1, 0.05),
    (50, 0.1, 0.6, 0.13),
    (100, 0.1, 0.6, 0.13),
    (150, 0.2, 0.6, 0.4),
    (170, 0.2, 1.25, 0.4),
    (250, 0.2, 1.25, 0.4),
    (300, 0.2, 1.25, 0.4),
    (500, 0.25, 2.5, 0.8),
)
_IPC2221B_PER_V_ABOVE_500 = {"B1": 0.0025, "B2": 0.005, "B4": 0.00305}
_IPC2221B_COLUMN = {"internal": "B1", "external": "B2", "coated": "B4"}

# IEC 60664-1 Table F.4 creepage distances (mm), pollution degree 2, by rms working voltage, for
# basic insulation; linear interpolation between rows is allowed by the standard. Material groups
# I, II and III (IIIa and IIIb share the pollution-degree-2 column; ordinary FR4 is IIIa/IIIb).
# NOT checked against a copy of the standard (no copy was available when these were written):
# HV_TABLE_WARNING says so on every board above 60 V. The IPC-2221B rows above were checked
# against a published transcription of Table 6-1.
_IEC_CREEPAGE_PD2: dict[str, tuple[tuple[float, float], ...]] = {
    "I": ((50, 0.6), (63, 0.63), (80, 0.67), (100, 0.71), (125, 0.75), (160, 0.8), (200, 1.0), (250, 1.25),
          (320, 1.6), (400, 2.0), (500, 2.5), (630, 3.2), (800, 4.0), (1000, 5.0)),
    "II": ((50, 0.85), (63, 0.9), (80, 0.95), (100, 1.0), (125, 1.05), (160, 1.1), (200, 1.4), (250, 1.8),
           (320, 2.2), (400, 2.8), (500, 3.6), (630, 4.5), (800, 5.6), (1000, 7.1)),
    "III": ((50, 1.2), (63, 1.25), (80, 1.3), (100, 1.4), (125, 1.5), (160, 1.6), (200, 2.0), (250, 2.5),
            (320, 3.2), (400, 4.0), (500, 5.0), (630, 6.3), (800, 8.0), (1000, 10.0)),
}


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
    location: Literal["internal", "external", "coated"] = "external",
) -> float:
    """Minimum conductor spacing (mm) from IPC-2221B Table 6-1: ``external`` is column B2
    (uncoated, up to 3050 m), ``internal`` B1, ``coated`` B4 (permanent polymer coating)."""
    col = _IPC2221B_COLUMN[location]
    i = {"B1": 1, "B2": 2, "B4": 3}[col]
    v = abs(float(voltage_v))
    for row in _IPC2221B_ROWS:
        if v <= row[0]:
            return float(row[i])
    last = _IPC2221B_ROWS[-1]
    return float(last[i] + (v - last[0]) * _IPC2221B_PER_V_ABOVE_500[col])


def creepage_mm_iec60664(
    voltage_v: float,
    *,
    pollution_degree: int = 2,
    material_group: str = "IIIa",
    insulation: Literal["basic", "reinforced"] = "basic",
) -> float:
    """Creepage distance (mm) after IEC 60664-1 Table F.4 (rms working voltage).

    Tabulated for pollution degree 2 by material group (I, II, III; IIIa and IIIb use III).
    Reinforced insulation is twice basic. Pollution degree 1 and 3 scale the degree-2 value
    (0.7 and 1.6, the latter the group-III ratio at 250 V, rounded up): rough, and stated.
    """
    mg = str(material_group or "IIIa").upper().replace(" ", "")
    group = "I" if mg == "I" else "II" if mg == "II" else "III"
    d = _interp(_IEC_CREEPAGE_PD2[group], voltage_v)
    pd_scale = {1: 0.7, 2: 1.0, 3: 1.6}.get(int(pollution_degree), 1.0)
    return float(d * pd_scale * (2.0 if insulation == "reinforced" else 1.0))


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

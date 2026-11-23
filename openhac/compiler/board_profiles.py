from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BoardProfile:
    name: str
    notes: str
    default_quality_gates: dict


PROFILES: dict[str, BoardProfile] = {
    "generic": BoardProfile(
        name="generic",
        notes="Default profile with minimal assumptions.",
        default_quality_gates={},
    ),
    "digital_2layer": BoardProfile(
        name="digital_2layer",
        notes="2-layer digital MCU boards (moderate speed).",
        default_quality_gates={"min_track_count": 1},
    ),
    "power_motor": BoardProfile(
        name="power_motor",
        notes="Higher current, thermal-sensitive, clearance-aware power/motor control boards.",
        default_quality_gates={"min_track_count": 5},
    ),
    "highspeed": BoardProfile(
        name="highspeed",
        notes="High-speed digital (diff pairs, length matching). ABC-036…040: requires stackup + Z0; HS nets excluded from FreeRouting unless allow_hs_autoroute.",
        default_quality_gates={
            "min_track_count": 5,
            "require_stackup_ref": True,
            "require_diff_pair_z0": True,
        },
    ),
    "rf": BoardProfile(
        name="rf",
        notes="RF boards (keepouts, controlled impedance handoff). ABC-046…050: RF_Module needs keepout + ground pour; no EMC performance claim.",
        default_quality_gates={
            "min_track_count": 3,
            "require_rf_keepout": True,
            "require_ground_pour": True,
        },
    ),
    "dense_bga": BoardProfile(
        name="dense_bga",
        notes="ABC-030: dense / BGA packages — fabrication requires allow_manual_bga_fanout + declare_fanout_intent (no automated escape).",
        default_quality_gates={"min_track_count": 1},
    ),
    "mixedsignal": BoardProfile(
        name="mixedsignal",
        notes="Mixed-signal (analog + digital partitioning).",
        default_quality_gates={"min_track_count": 3},
    ),
    "safety_power": BoardProfile(
        name="safety_power",
        notes="Safety/isolation-aware power boards (HV-001/002 creepage/clearance gates enforced).",
        default_quality_gates={
            "min_track_count": 5,
            "require_hv_declarations": True,
            "require_power_net_currents": True,
        },
    ),
    "industrial": BoardProfile(
        name="industrial",
        notes="Industrial ambient (Ta=85°C) with thermal derating defaults.",
        default_quality_gates={
            "min_track_count": 3,
            "ambient_c": 85.0,
            "require_cap_voltage_derating": True,
        },
    ),
}


def resolve_board_profile(name: str | None) -> BoardProfile:
    key = str(name or "generic").strip() or "generic"
    return PROFILES.get(key, PROFILES["generic"])


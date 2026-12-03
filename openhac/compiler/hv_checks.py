"""HV-003/004 — high-voltage declaration and clearance verification."""

from __future__ import annotations

import logging

from openhac.core.base import OpenHaCError
from openhac.core.safety_tables import (
    clearance_mm_ipc2221,
    creepage_mm_iec60664,
    emit_hv_clearance_rules,
)

logger = logging.getLogger("openhac.hv")

HV_DC_THRESHOLD = 60.0
HV_RMS_THRESHOLD = 30.0


def _declared_voltages(board) -> dict[str, float]:
    out: dict[str, float] = {}
    for name, v in (getattr(board, "declared_supply_voltages_v", None) or {}).items():
        try:
            out[str(name)] = float(v)
        except (TypeError, ValueError):
            pass
    try:
        from openhac.circuit import get_default_circuit

        for net in getattr(get_default_circuit(), "nets", []) or []:
            name = str(getattr(net, "name", "") or "")
            vv = getattr(net, "voltage_v", None)
            if name and vv is not None:
                try:
                    out[name] = max(out.get(name, 0.0), float(vv))
                except (TypeError, ValueError):
                    pass
    except Exception:
        pass
    return out


HV_TABLE_WARNING = (
    "L4-STD-002: creepage / clearance spacing comes from approximate tables that have not been "
    "rebuilt from IEC 60664-1 / IPC-2221B and may be too small; have the spacing checked by a "
    "qualified engineer before building anything above 60 Vdc / 30 Vrms"
)


def check_hv_declarations(board, *, fabrication: bool = False) -> list[str]:
    """HV-003: boards above 60 Vdc / 30 Vrms need domain voltage declarations."""
    qg = getattr(board, "quality_gates", None) or {}
    require = bool(qg.get("require_hv_declarations")) or fabrication
    volts = _declared_voltages(board)
    max_v = max(volts.values()) if volts else 0.0
    # Also scan raw declared list-style supplies
    if max_v < HV_DC_THRESHOLD and not volts:
        # No HV → nothing to do
        if not require:
            return []
        # safety_power profile without any voltage still OK if no HV parts
        return []

    messages: list[str] = []
    if max_v >= HV_DC_THRESHOLD or max_v >= HV_RMS_THRESHOLD:
        # L4-STD-002: the creepage / clearance tables are approximations not yet rebuilt from
        # IEC 60664-1 and IPC-2221B (column labels and interpolation are unverified). Never let
        # a high-voltage board pass without saying so.
        board._hv_table_warning = HV_TABLE_WARNING  # type: ignore[attr-defined]
        logger.warning("%s (board up to %g V)", HV_TABLE_WARNING, max_v)
        if len(volts) < 2 and require:
            msg = (
                f"HV-003: supply {max_v:g} V exceeds {HV_DC_THRESHOLD:g} Vdc / "
                f"{HV_RMS_THRESHOLD:g} Vrms but fewer than two voltage domains are declared "
                "(use Net.set_voltage / declared_supply_voltages_v)."
            )
            if hasattr(board, "has_waiver") and board.has_waiver("HV-003"):
                logger.warning("Waived %s", msg)
            else:
                messages.append(msg)
                if fabrication or require:
                    raise OpenHaCError(msg)

        # Emit DRU rules between highest and lowest domains.
        names = sorted(volts.items(), key=lambda kv: -kv[1])
        if len(names) >= 2:
            hi, lo = names[0], names[-1]
            working = abs(hi[1] - lo[1]) or hi[1]
            pairs = [(hi[0], lo[0], working)]
            dru = emit_hv_clearance_rules(pairs, insulation="reinforced" if working >= 60 else "basic")
            board._hv_dru = dru  # type: ignore[attr-defined]
            board._hv_domain_pairs = pairs  # type: ignore[attr-defined]
    return messages


def verify_domain_clearances(pcb, board) -> list[str]:
    """HV-004: best-effort pad-to-pad clearance between voltage domains."""
    pairs = list(getattr(board, "_hv_domain_pairs", None) or [])
    if not pairs or pcb is None:
        return []
    warnings: list[str] = []
    try:
        nets_by_name = pcb.GetNetsByName()
    except Exception as e:
        return [f"HV-004: cannot read nets from PCB ({e})"]

    for a, b, volts in pairs:
        need = max(
            clearance_mm_ipc2221(volts, location="external"),
            creepage_mm_iec60664(volts, insulation="basic"),
        )
        try:
            na = nets_by_name.get(a) or nets_by_name.get(str(a))
            nb = nets_by_name.get(b) or nets_by_name.get(str(b))
            if na is None or nb is None:
                warnings.append(f"HV-004: domain nets {a!r}/{b!r} missing on PCB.")
                continue
            # Sample pad positions — O(n²) but fine for small boards.
            pads_a, pads_b = [], []
            for fp in pcb.GetFootprints():
                for pad in fp.Pads():
                    code = int(pad.GetNetCode())
                    if code == int(na.GetNetCode()):
                        pads_a.append(pad.GetPosition())
                    elif code == int(nb.GetNetCode()):
                        pads_b.append(pad.GetPosition())
            if not pads_a or not pads_b:
                continue
            import math

            min_d = None
            for pa in pads_a:
                for pb in pads_b:
                    # KiCad IU → mm via pcbnew if available; assume nm scale fallback.
                    dx = (pa.x - pb.x) * 1e-6
                    dy = (pa.y - pb.y) * 1e-6
                    d = math.hypot(dx, dy)
                    if min_d is None or d < min_d:
                        min_d = d
            if min_d is not None and min_d < need:
                warnings.append(
                    f"HV-004: copper distance {min_d:.3f} mm between {a} and {b} "
                    f"< required {need:.3f} mm at {volts:g} V."
                )
        except Exception as e:
            warnings.append(f"HV-004: verification error for {a}/{b}: {e}")
    return warnings

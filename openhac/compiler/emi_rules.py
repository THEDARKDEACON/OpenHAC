"""SIG-012..016 — EMI / SI advisory and fabrication rules."""

from __future__ import annotations

import logging
import math

logger = logging.getLogger("openhac.emi")


def check_decoupling_distance(
    board,
    *,
    max_mm: float = 3.0,
    fabrication: bool = False,
) -> list[str]:
    """SIG-012: nearest same-net cap must be within max_mm of each IC power pin.

    Uses part placement fields OpenHaC_Pos_X/Y when present; otherwise advisory skip.
    """
    violations: list[str] = []
    placements: dict[str, tuple[float, float]] = {}
    parts = []
    try:
        mods = board._get_all_modules()
    except Exception:
        mods = getattr(board, "modules", []) or []
    for mod in mods:
        for comp in getattr(mod, "components", []) or []:
            p = getattr(comp, "part", None) or comp
            parts.append(p)
            fields = getattr(p, "fields", None) or {}
            if "OpenHaC_Pos_X" in fields and "OpenHaC_Pos_Y" in fields:
                try:
                    ref = str(getattr(p, "refdes", None) or getattr(p, "ref", ""))
                    placements[ref] = (float(fields["OpenHaC_Pos_X"]), float(fields["OpenHaC_Pos_Y"]))
                except (TypeError, ValueError):
                    pass
    if not placements:
        return violations

    caps = []
    ics = []
    for p in parts:
        ref = str(getattr(p, "refdes", None) or getattr(p, "ref", ""))
        if not ref or ref not in placements:
            continue
        if ref.upper().startswith("C"):
            caps.append(p)
        elif ref.upper().startswith(("U", "IC", "Q")):
            ics.append(p)

    for ic in ics:
        iref = str(getattr(ic, "refdes", None) or getattr(ic, "ref", ""))
        ix, iy = placements[iref]
        for pin in getattr(ic, "get_pins", lambda: [])() or getattr(ic, "pins", []) or []:
            ptype = str(getattr(pin, "type", "") or getattr(pin, "func", "") or "").lower()
            pname = str(getattr(pin, "name", "") or "").upper()
            if "power" not in ptype and not any(t in pname for t in ("VDD", "VCC", "VIN", "3V3", "5V")):
                continue
            net = getattr(pin, "net", None)
            nname = str(getattr(net, "name", "") or "")
            if not nname:
                continue
            best = None
            for c in caps:
                # same net?
                c_nets = set()
                for cp in getattr(c, "get_pins", lambda: [])() or getattr(c, "pins", []) or []:
                    cn = getattr(cp, "net", None)
                    if cn is not None:
                        c_nets.add(str(getattr(cn, "name", "") or ""))
                if nname not in c_nets:
                    continue
                cref = str(getattr(c, "refdes", None) or getattr(c, "ref", ""))
                cx, cy = placements[cref]
                d = math.hypot(cx - ix, cy - iy)
                if best is None or d < best[0]:
                    best = (d, cref)
            if best is None or best[0] > max_mm:
                msg = (
                    f"SIG-012: {iref} power pin on {nname} has no cap within {max_mm} mm"
                    + (f" (nearest {best[1]} at {best[0]:.2f} mm)" if best else " (none)")
                )
                violations.append(msg)
    return violations


def check_return_path_splits(board) -> list[str]:
    """SIG-013: warn when HS nets exist without continuous pour / stackup intent."""
    hs = list(getattr(board, "_high_speed_nets", None) or [])
    pours = list(getattr(board, "_copper_pour_intents", None) or getattr(board, "_pour_intents", None) or [])
    if hs and not pours and not getattr(board, "stackup", None):
        return [
            "SIG-013: high-speed nets declared but no copper-pour/stackup return-path intent recorded."
        ]
    return []


def check_switch_node_loop(board) -> list[str]:
    """SIG-014: parts tagged OpenHaC_SwitchNode should declare hot-loop keepout."""
    out = []
    try:
        mods = board._get_all_modules()
    except Exception:
        mods = getattr(board, "modules", []) or []
    for mod in mods:
        for comp in getattr(mod, "components", []) or []:
            p = getattr(comp, "part", None) or comp
            fields = getattr(p, "fields", None) or {}
            if fields.get("OpenHaC_SwitchNode"):
                ref = str(getattr(p, "refdes", None) or getattr(p, "ref", "?"))
                if not fields.get("OpenHaC_HotLoop_mm"):
                    out.append(
                        f"SIG-014: {ref} is a switch node without OpenHaC_HotLoop_mm keepout intent."
                    )
    return out


def check_edge_clearance_hs(board, *, margin_mm: float = 2.0) -> list[str]:
    """SIG-015: high-speed nets should stay margin_mm from board edge (intent check)."""
    hs = list(getattr(board, "_high_speed_nets", None) or [])
    if not hs:
        return []
    edge = getattr(board, "_hs_edge_clearance_mm", None)
    if edge is None:
        return [
            f"SIG-015: high-speed nets {hs} lack Board HS edge clearance intent "
            f"(recommend ≥ {margin_mm} mm / 20H)."
        ]
    if float(edge) < margin_mm:
        return [f"SIG-015: HS edge clearance {edge} mm < required {margin_mm} mm."]
    return []


def check_agnd_dgnd_tie(board, *, fabrication: bool = False) -> list[str]:
    """SIG-016: require a single declared AGND↔DGND tie when both exist."""
    # Prefer role-based merge check from rule_check (SIG-006 text); escalate id.
    try:
        from openhac.compiler.rule_check import _mixed_signal_ground_merge_issue

        issue = _mixed_signal_ground_merge_issue(board)
        if issue:
            if hasattr(board, "has_waiver") and board.has_waiver("SIG-016"):
                return []
            return [issue.replace("SIG-006", "SIG-016", 1)]
    except Exception:
        pass
    names = set()
    try:
        from openhac.circuit import get_default_circuit

        for n in getattr(get_default_circuit(), "nets", []) or []:
            names.add(str(getattr(n, "name", "") or "").upper())
    except Exception:
        pass
    has_a = any(x.startswith("AGND") or x == "AGND" for x in names)
    has_d = any(x.startswith("DGND") or x == "DGND" for x in names)
    if not (has_a and has_d):
        return []
    if getattr(board, "_agnd_dgnd_tie", None) or (
        hasattr(board, "has_waiver") and board.has_waiver("SIG-016")
    ):
        return []
    if getattr(board, "_net_merge_hints", None):
        return []
    return [
        "SIG-016: AGND and DGND both present; declare a single tie point "
        "(Board.declare_net_merge_hint / _agnd_dgnd_tie) or waive SIG-016."
    ]


def run_emi_checks(board, *, fabrication: bool = False) -> list[str]:
    """Aggregate EMI/SI checks."""
    v: list[str] = []
    qg = getattr(board, "quality_gates", None) or {}
    max_mm = float(qg.get("decoupling_max_mm") or 3.0)
    if qg.get("require_decoupling_distance") or fabrication:
        v.extend(check_decoupling_distance(board, max_mm=max_mm, fabrication=fabrication))
    v.extend(check_return_path_splits(board))
    v.extend(check_switch_node_loop(board))
    v.extend(check_edge_clearance_hs(board))
    v.extend(check_agnd_dgnd_tie(board, fabrication=fabrication))
    return v

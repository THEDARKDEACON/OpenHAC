"""Per-compile electrical / thermal context (CTX-001)."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Literal

logger = logging.getLogger("openhac.electrical_context")

CurrentProvenance = Literal["declared", "budget", "spice", "heuristic"]


@dataclass
class ElectricalContext:
    """Aggregated electrical state for one compile pass."""

    ambient_c: float = 25.0
    net_currents: dict[str, float] = field(default_factory=dict)
    #: Provenance for each entry in :attr:`net_currents`.
    net_current_provenance: dict[str, CurrentProvenance] = field(default_factory=dict)
    net_voltages: dict[str, float] = field(default_factory=dict)
    #: Rail budgets from the board power tree / intents (name → record).
    rails: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: Board stackup handoff / descriptor when present.
    stackup: Any = None

    def catalog_thermal_lookup(self, mpn_or_name: str) -> dict[str, Any] | None:
        """Return parsed ``thermal_json`` from the parts catalog for *mpn_or_name*."""
        key = str(mpn_or_name or "").strip()
        if not key:
            return None
        import sqlite3

        from openhac.database.db_manager import DatabaseManager

        # Previously imported a non-existent ``ComponentDB``; the broad except below turned
        # that ImportError into "no thermal data" for every part.
        try:
            db = DatabaseManager()
            row = db.get_component(key) or db.get_component_by_supplier_sku(key)
            if not row:
                hits = db.search_components(query=key, limit=5) or []
                for h in hits:
                    if str(h.get("mpn") or "").strip().lower() == key.lower():
                        row = h
                        break
                    if str(h.get("generic_name") or "").strip().lower() == key.lower():
                        row = h
                        break
            if not row:
                return None
            raw = row.get("thermal_json")
            if not raw:
                return None
            if isinstance(raw, dict):
                return dict(raw)
            data = json.loads(str(raw))
            return data if isinstance(data, dict) else None
        except (sqlite3.Error, ValueError) as e:
            logger.warning("catalog_thermal_lookup(%r) failed: %s", key, e)
            return None


def _set_current(
    ctx: ElectricalContext,
    name: str,
    amps: float,
    provenance: CurrentProvenance,
    *,
    override: bool = False,
) -> None:
    nm = str(name or "").strip()
    if not nm or amps <= 0:
        return
    prev_p = ctx.net_current_provenance.get(nm)
    if prev_p == "declared" and provenance != "declared" and not override:
        # Never let spice/heuristic/budget override an explicit declaration.
        ctx.net_currents[nm] = max(ctx.net_currents.get(nm, 0.0), float(amps))
        return
    if nm in ctx.net_currents and not override:
        if float(amps) > float(ctx.net_currents[nm]):
            ctx.net_currents[nm] = float(amps)
            ctx.net_current_provenance[nm] = provenance
        return
    ctx.net_currents[nm] = float(amps)
    ctx.net_current_provenance[nm] = provenance


def build_electrical_context(board, *, spice_audit: dict | None = None) -> ElectricalContext:
    """Collect currents, voltages, rails, and stackup for *board*."""
    ambient = 25.0
    try:
        if getattr(board, "ambient_c", None) is not None:
            ambient = float(board.ambient_c)
        elif getattr(board, "ambient_operating_temp_c", None) is not None:
            ambient = float(board.ambient_operating_temp_c)
    except (TypeError, ValueError):
        ambient = 25.0

    ctx = ElectricalContext(ambient_c=ambient)

    # Declared currents from Board.set_net_current / _high_current_nets
    for net_name, info in (getattr(board, "_high_current_nets", None) or {}).items():
        if isinstance(info, dict):
            amps = float(info.get("current_a", 0.0) or 0.0)
        else:
            amps = float(info or 0.0)
        _set_current(ctx, str(net_name), amps, "declared", override=True)

    # Live Net.current_a (declared)
    try:
        from openhac.circuit import get_default_circuit

        circuit = get_default_circuit()
        for net in getattr(circuit, "nets", []) or []:
            name = str(getattr(net, "name", None) or "").strip()
            amps = float(getattr(net, "current_a", 0.0) or 0.0)
            if name and amps > 0:
                _set_current(ctx, name, amps, "declared")
            vv = getattr(net, "voltage_v", None)
            if name and vv is not None:
                try:
                    v = float(vv)
                    if v != 0.0:
                        ctx.net_voltages[name] = v
                except (TypeError, ValueError):
                    pass
    except Exception:
        pass

    try:
        mods = board._get_all_modules()
    except Exception:
        mods = getattr(board, "modules", []) or []
    for mod in mods:
        for comp in getattr(mod, "components", []) or []:
            for pin in getattr(getattr(comp, "part", None), "get_pins", lambda: [])():
                net = getattr(pin, "net", None)
                if net is None:
                    continue
                name = str(getattr(net, "name", None) or "").strip()
                amps = float(getattr(net, "current_a", 0.0) or 0.0)
                if name and amps > 0:
                    _set_current(ctx, name, amps, "declared")
                vv = getattr(net, "voltage_v", None)
                if name and vv is not None:
                    try:
                        v = float(vv)
                        if v != 0.0:
                            ctx.net_voltages.setdefault(name, v)
                    except (TypeError, ValueError):
                        pass

    # Budget currents from power-tree rail max_amp
    tree = getattr(board, "_power_tree", None)
    if tree is not None:
        for rname, rail in (getattr(tree, "rails", None) or {}).items():
            rec: dict[str, Any] = {
                "name": str(rname),
                "voltage_v": float(getattr(rail, "voltage_v", 0.0) or 0.0),
            }
            max_a = getattr(rail, "max_amp", None)
            if max_a is not None:
                rec["max_amp"] = float(max_a)
                _set_current(ctx, str(rname), float(max_a), "budget")
            ctx.rails[str(rname)] = rec

    for intent in getattr(board, "_power_rail_intents", None) or []:
        if not isinstance(intent, dict):
            continue
        rn = str(intent.get("rail_name") or intent.get("net") or "").strip()
        if rn and rn not in ctx.rails:
            ctx.rails[rn] = dict(intent)

    # Declared supply voltages
    dsv = getattr(board, "declared_supply_voltages_v", None) or {}
    if isinstance(dsv, dict):
        for n, v in dsv.items():
            try:
                ctx.net_voltages.setdefault(str(n), float(v))
            except (TypeError, ValueError):
                continue

    # SPICE audit currents (do not override declared)
    audit = spice_audit
    if audit is None:
        audit = getattr(board, "_spice_signoff_audit", None)
    if isinstance(audit, dict):
        op = audit.get("op_currents_a") or audit.get("net_currents_a") or {}
        if isinstance(op, dict):
            for n, a in op.items():
                try:
                    _set_current(ctx, str(n), float(a), "spice")
                except (TypeError, ValueError):
                    continue

    # Stackup
    stack = getattr(board, "stackup", None)
    if stack is None:
        refs = getattr(board, "_stackup_references", None)
        if refs:
            stack = list(refs)
    ctx.stackup = stack

    return ctx

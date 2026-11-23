"""CTX-002..005 — context-aware generation helpers (decoupling, pull-ups)."""

from __future__ import annotations

import logging
import math
from typing import Any

logger = logging.getLogger("openhac.context_gen")


def i2c_pullup_ohms(
    *,
    mode: str = "fast",
    bus_capacitance_pf: float = 100.0,
    vdd: float = 3.3,
    vol_max: float = 0.4,
    iol_min: float = 0.003,
) -> dict[str, float]:
    """CTX-003: I2C Rp min/max from rise-time and VOL/IOL constraints.

    Returns ``{rp_min, rp_max, recommended}`` in ohms.
    """
    # Rise-time budgets (s) approx from I2C spec.
    tr = {"standard": 1000e-9, "fast": 300e-9, "fast_plus": 120e-9}.get(
        str(mode).lower(), 300e-9
    )
    c = max(1e-12, float(bus_capacitance_pf) * 1e-12)
    # Rp_max ≈ tr / (0.8473 * C)
    rp_max = tr / (0.8473 * c)
    # Rp_min ≈ (Vdd - VOL) / IOL
    rp_min = (float(vdd) - float(vol_max)) / max(1e-6, float(iol_min))
    if rp_min > rp_max:
        # Capacitance too high for mode — still return numbers for diagnostics.
        recommended = (rp_min + rp_max) / 2.0
    else:
        recommended = math.sqrt(max(rp_min, 1.0) * rp_max)
    return {
        "rp_min": float(rp_min),
        "rp_max": float(rp_max),
        "recommended": float(recommended),
        "mode": str(mode),
        "bus_capacitance_pf": float(bus_capacitance_pf),
    }


def validate_i2c_pullup_value(ohms: float, limits: dict[str, float]) -> bool:
    return float(limits["rp_min"]) <= float(ohms) <= float(limits["rp_max"])


def recommended_decoupling_uf(rail_v: float, pin_current_ma: float = 10.0) -> list[dict[str, Any]]:
    """CTX-002: simple per-pin decoupling recipe (bulk + HF)."""
    hf = {"value": "100n", "voltage_v": max(6.3, 2.0 * float(rail_v)), "role": "hf"}
    bulk_u = 1.0 if pin_current_ma < 50 else 10.0
    bulk = {
        "value": f"{bulk_u:g}u",
        "voltage_v": max(6.3, 2.0 * float(rail_v)),
        "role": "bulk",
    }
    return [hf, bulk]


def auto_decoupling_intents(board, *, opt_out_field: str = "OpenHaC_NoAutoDecap") -> list[dict]:
    """Collect decoupling placement intents for IC power pins (does not instantiate parts)."""
    intents: list[dict] = []
    try:
        mods = board._get_all_modules()
    except Exception:
        mods = getattr(board, "modules", []) or []
    for mod in mods:
        for comp in getattr(mod, "components", []) or []:
            part = getattr(comp, "part", None) or comp
            fields = getattr(part, "fields", None) or {}
            if fields.get(opt_out_field):
                continue
            ref = str(getattr(part, "refdes", None) or getattr(part, "ref", "") or "")
            if not ref.upper().startswith(("U", "IC")):
                continue
            for pin in getattr(part, "get_pins", lambda: [])() or getattr(part, "pins", []) or []:
                ptype = str(getattr(pin, "type", "") or "").lower()
                pname = str(getattr(pin, "name", "") or "").upper()
                if "power" not in ptype and not any(t in pname for t in ("VDD", "VCC", "VIN")):
                    continue
                net = getattr(pin, "net", None)
                rail = float(getattr(net, "voltage_v", 0) or 0) or 3.3
                for cap in recommended_decoupling_uf(rail):
                    intents.append(
                        {
                            "ic_ref": ref,
                            "pin": str(getattr(pin, "num", "") or pname),
                            "net": str(getattr(net, "name", "") or ""),
                            **cap,
                        }
                    )
    board._auto_decoupling_intents = intents  # type: ignore[attr-defined]
    return intents


def ratings_filter(
    candidates: list[dict],
    *,
    min_voltage_v: float | None = None,
    min_power_w: float | None = None,
    derating: float = 0.5,
) -> list[dict]:
    """CTX-005: filter catalog rows by voltage/power with derating margin."""
    out = []
    for row in candidates:
        ok = True
        if min_voltage_v is not None:
            vr = float(row.get("voltage_rating") or row.get("voltage_v") or 0)
            if vr < float(min_voltage_v) / max(0.05, derating):
                ok = False
        if min_power_w is not None:
            pr = float(row.get("power_rating") or row.get("power_w") or 0)
            if pr < float(min_power_w) / max(0.05, derating):
                ok = False
        if ok:
            out.append(row)
    return out

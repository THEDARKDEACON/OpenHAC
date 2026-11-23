"""THM-001..006 — junction temperature and thermal via intent."""

from __future__ import annotations

import logging
import math
from typing import Any

from openhac.core.base import OpenHaCError

logger = logging.getLogger("openhac.thermal")

DEFAULT_MARGIN_C = 10.0
DEFAULT_POWER_THRESHOLD_W = 0.25


def estimate_tj(ambient_c: float, power_w: float, theta_ja: float) -> float:
    """Tj = Ta + P · θJA."""
    return float(ambient_c) + float(power_w) * float(theta_ja)


def theta_ja_eff(
    theta_ja: float,
    *,
    copper_cm2: float = 0.0,
    thermal_via_count: int = 0,
) -> tuple[float, str]:
    """THM-003: simple JEDEC-51-7-inspired copper/via correction (estimate).

    Each cm² of copper and each thermal via reduce effective θJA; floor at 50% of
    datasheet θJA so the model cannot invent unrealistic cooling.
    """
    base = float(theta_ja)
    if base <= 0:
        return base, "invalid"
    reduction = 0.02 * max(0.0, float(copper_cm2)) + 0.015 * max(0, int(thermal_via_count))
    eff = base * max(0.5, 1.0 - reduction)
    return float(eff), "estimate_jedec51_7_scaled"


def _part_power_w(part) -> float:
    fields = getattr(part, "fields", None) or {}
    for key in ("OpenHaC_Power_W", "P_diss", "power_w", "pdiss_w"):
        raw = fields.get(key)
        if raw is not None:
            try:
                return float(raw)
            except (TypeError, ValueError):
                pass
    return 0.0


def _part_theta_ja(part, ctx=None) -> float | None:
    fields = getattr(part, "fields", None) or {}
    for key in ("OpenHaC_ThetaJA", "r_theta_ja", "theta_ja"):
        raw = fields.get(key)
        if raw is not None:
            try:
                return float(raw)
            except (TypeError, ValueError):
                pass
    thermal = fields.get("thermal_json") or fields.get("thermal_data")
    if isinstance(thermal, dict):
        for key in ("r_theta_ja", "theta_ja"):
            if thermal.get(key) is not None:
                try:
                    return float(thermal[key])
                except (TypeError, ValueError):
                    pass
    if ctx is not None and hasattr(ctx, "catalog_thermal_lookup"):
        for key in (
            str(fields.get("MPN") or fields.get("mpn") or ""),
            str(fields.get("generic_name") or getattr(part, "name", "") or ""),
        ):
            if not key:
                continue
            row = ctx.catalog_thermal_lookup(key) or {}
            if row.get("r_theta_ja") is not None:
                try:
                    return float(row["r_theta_ja"])
                except (TypeError, ValueError):
                    pass
    return None


def _part_max_tj(part, ctx=None) -> float | None:
    fields = getattr(part, "fields", None) or {}
    for key in ("OpenHaC_MaxTj", "max_tj", "max_junction_temp"):
        raw = fields.get(key)
        if raw is not None:
            try:
                return float(raw)
            except (TypeError, ValueError):
                pass
    if ctx is not None and hasattr(ctx, "catalog_thermal_lookup"):
        for key in (
            str(fields.get("MPN") or fields.get("mpn") or ""),
            str(fields.get("generic_name") or getattr(part, "name", "") or ""),
        ):
            if not key:
                continue
            row = ctx.catalog_thermal_lookup(key) or {}
            if row.get("max_tj") is not None:
                try:
                    return float(row["max_tj"])
                except (TypeError, ValueError):
                    pass
    return None


def check_thermal(
    board,
    ctx=None,
    *,
    fabrication: bool = False,
    margin_c: float = DEFAULT_MARGIN_C,
    power_threshold_w: float = DEFAULT_POWER_THRESHOLD_W,
) -> list[dict[str, Any]]:
    """THM-001/002: evaluate Tj for powered parts. Raises under fabrication on failures."""
    ambient = float(getattr(board, "ambient_c", 25.0) or 25.0)
    if ctx is not None and getattr(ctx, "ambient_c", None) is not None:
        ambient = float(ctx.ambient_c)

    results: list[dict[str, Any]] = []
    errors: list[str] = []

    try:
        mods = board._get_all_modules()
    except Exception:
        mods = getattr(board, "modules", []) or []

    parts = []
    for mod in mods:
        for comp in getattr(mod, "components", []) or []:
            p = getattr(comp, "part", None) or comp
            parts.append(p)
    # Also scan the live circuit graph (golden / script boards without modules).
    try:
        from openhac.circuit import get_default_circuit

        for p in getattr(get_default_circuit(), "parts", []) or []:
            if p not in parts:
                parts.append(p)
    except Exception:
        pass

    spice_power = {}
    if ctx is not None:
        spice_power = dict(getattr(ctx, "device_power_w", None) or {})

    intents = list(getattr(board, "_thermal_via_intents", None) or [])

    for part in parts:
        ref = str(getattr(part, "refdes", None) or getattr(part, "ref", "") or "?")
        power = _part_power_w(part)
        if power <= 0 and ref in spice_power:
            power = float(spice_power[ref])
        if power <= 0:
            continue

        theta = _part_theta_ja(part, ctx)
        max_tj = _part_max_tj(part, ctx) or 125.0
        copper = float((getattr(part, "fields", None) or {}).get("OpenHaC_Copper_cm2") or 0.0)
        via_n = int((getattr(part, "fields", None) or {}).get("OpenHaC_ThermalVias") or 0)

        if theta is None:
            msg = (
                f"THM-002: {ref} dissipates {power:.3f} W but has no θJA "
                f"(set OpenHaC_ThetaJA or catalog thermal_json)."
            )
            row = {
                "ref": ref,
                "power_w": power,
                "status": "missing_theta_ja",
                "message": msg,
            }
            results.append(row)
            if fabrication and power >= power_threshold_w:
                if not (hasattr(board, "has_waiver") and board.has_waiver("THM-002")):
                    errors.append(msg)
            continue

        eff, model = theta_ja_eff(theta, copper_cm2=copper, thermal_via_count=via_n)
        tj = estimate_tj(ambient, power, eff)
        limit = float(max_tj) - float(margin_c)
        ok = tj <= limit
        row = {
            "ref": ref,
            "power_w": power,
            "ambient_c": ambient,
            "theta_ja": theta,
            "theta_ja_eff": eff,
            "theta_model": model,
            "tj_c": tj,
            "max_tj_c": max_tj,
            "margin_c": margin_c,
            "passed": ok,
        }
        results.append(row)

        # THM-004: thermal via intent for hot exposed-pad-ish parts
        if power >= power_threshold_w:
            intent = {
                "ref": ref,
                "power_w": power,
                "drill_mm": 0.3,
                "count": max(4, int(math.ceil(power / 0.25) * 4)),
                "pitch_mm": 1.0,
            }
            intents.append(intent)

        if not ok:
            msg = (
                f"THM-001: {ref} Tj={tj:.1f}°C exceeds limit {limit:.1f}°C "
                f"(max_tj={max_tj}, margin={margin_c}, P={power:.3f}W, θJA_eff={eff:.1f})."
            )
            row["message"] = msg
            if fabrication:
                if not (hasattr(board, "has_waiver") and board.has_waiver("THM-001")):
                    errors.append(msg)
            else:
                logger.warning("%s", msg)

    board._thermal_via_intents = intents  # type: ignore[attr-defined]
    board._thermal_results = results  # type: ignore[attr-defined]

    if errors:
        raise OpenHaCError("; ".join(errors))
    return results


def thermal_keepaway_mm(power_w: float) -> float:
    """THM-005: soft keep-away distance (mm) ≈ 3 + 8·√P."""
    if power_w <= 0:
        return 0.0
    return 3.0 + 8.0 * math.sqrt(float(power_w))

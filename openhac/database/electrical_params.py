"""Electrical parameters of a part, in SI units, with the test conditions they were measured at.

Catalog rows carry two kinds of parametric data:

* the supplier's raw strings (``attributes_json["attributes"]``), e.g.
  ``"Drain Source On Resistance (RDS(on)@Vgs,Id)": "8.5mΩ@4.5V,20A"`` — complete, with units
  and conditions;
* typed fields derived from them at import time (``gate_threshold_voltage: 1.2``), which
  drop the conditions and are not reliably SI (``power_watts: 100`` for "100mW",
  ``reverse_leakage_current: 5`` for "5uA@1kV").

This module reads the raw strings first and falls back only to typed fields known to be SI.
It also maps the catalog's free-form category names onto part families, picks the most
complete row when a part number appears more than once, and looks a part up by MPN so a
design whose parts were declared offline still gets the catalog's numbers.

Every value records where it came from, so simulation results can state what they rest on.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any


# ---------------------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Param:
    value: float | str  # SI number, or text for qualitative parameters (channel, dielectric)
    unit: str = ""
    conditions: tuple[tuple[float, str], ...] = ()  # e.g. ((4.5, "V"), (20.0, "A"))
    vmin: float | None = None
    vmax: float | None = None
    source: str = ""  # "raw:<key>" | "typed:<key>"

    def condition(self, unit: str) -> float | None:
        return next((v for v, u in self.conditions if u == unit), None)


_UNIT_ALIASES = {
    "Ω": "ohm", "ohm": "ohm", "ohms": "ohm", "r": "ohm",
    "v": "V", "a": "A", "w": "W", "f": "F", "h": "H", "hz": "Hz", "c": "C", "s": "s",
    "db": "dB", "%": "%", "℃": "degC", "°c": "degC", "b": "B", "byte": "B", "bytes": "B",
}
# A quantity: number, optional SI prefix, unit. Prefix and unit are matched separately so
# "mΩ" is milli-ohm and "MHz" is mega-hertz.
_QTY = re.compile(
    r"([-+]?\d+(?:\.\d+)?)\s*([pnuµμmkKMG]?)\s*(Ω|ohms?|dB|Hz|℃|°C|bytes?|[VAWFHCsBb%])?",
    re.IGNORECASE,
)
_PREFIX = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9}


def _qty(text: str) -> tuple[float, str] | None:
    m = _QTY.search(text)
    if not m:
        return None
    num, prefix, unit = m.groups()
    unit_n = _UNIT_ALIASES.get(unit or "", _UNIT_ALIASES.get((unit or "").lower(), unit or ""))
    if unit_n == "B" and prefix.upper() in ("K", "M", "G"):
        mult = {"K": 1024.0, "M": 1024.0**2, "G": 1024.0**3}[prefix.upper()]
    elif prefix == "M" and unit_n in ("ohm", "Hz", "B"):
        mult = 1e6
    elif prefix == "m":
        mult = 1e-3
    elif prefix == "M":
        # "M" before a unit with no mega use (V, A, F, W) is a miscased milli in supplier data.
        mult = 1e-3 if unit_n in ("V", "A", "F", "W") else 1e6
    else:
        mult = _PREFIX.get(prefix, _PREFIX.get(prefix.lower(), 1.0)) if prefix not in ("K",) else 1e3
    return float(num) * mult, unit_n


def parse_spec(text: Any) -> tuple[float, str, tuple[tuple[float, str], ...], float | None, float | None] | None:
    """Parse ``"8.5mΩ@4.5V,20A"`` / ``"1.6V~2.6V"`` / ``"70dB@(120Hz)"`` / ``"±1%"``.

    Returns (value, unit, conditions, min, max). For a range the value is the midpoint.
    """
    s = str(text or "").strip().replace("（", "(").replace("）", ")")
    if not s or s in ("-", "--", "N/A"):
        return None
    main, _, cond = s.partition("@")
    lo_hi = re.split(r"\s*~\s*|\s+to\s+", main, maxsplit=1)
    q0 = _qty(lo_hi[0])
    if q0 is None:
        return None
    vmin = vmax = None
    value, unit = q0
    if len(lo_hi) == 2:
        q1 = _qty(lo_hi[1])
        if q1 is not None:
            unit = unit or q1[1]
            vmin, vmax = min(q0[0], q1[0]), max(q0[0], q1[0])
            value = (vmin + vmax) / 2.0
    if main.strip().startswith("±"):
        value = abs(value)
    conds = []
    for chunk in re.split(r"[,;]", cond.strip("() ")):
        q = _qty(chunk)
        if q is not None and q[1]:
            conds.append(q)
    return value, unit, tuple(conds), vmin, vmax


# ---------------------------------------------------------------------------------------
# Families
# ---------------------------------------------------------------------------------------

FAMILIES = (
    "resistor", "capacitor", "inductor", "ferrite", "diode", "led", "mosfet", "bjt",
    "regulator_linear", "regulator_switching", "opamp", "mcu", "memory", "interface",
    "sensor", "rf_module", "crystal", "oscillator", "connector", "switch", "fuse", "tvs", "other",
)

_FAMILY_RULES: tuple[tuple[str, str], ...] = (
    (r"ferrite", "ferrite"),
    (r"\bled|light emitting|optoelectronics", "led"),
    (r"tvs|esd|surge|varistor", "tvs"),
    (r"diode", "diode"),
    (r"mosfet", "mosfet"),
    (r"bjt|bipolar|transistor", "bjt"),
    (r"switching voltage|dc/dc|buck|boost|pmic", "regulator_switching"),
    (r"regulator|ldo|power management", "regulator_linear"),
    (r"amplifier|op.?amp|comparator", "opamp"),
    (r"microcontroller|mcu", "mcu"),
    (r"memory|flash|eeprom|sram", "memory"),
    (r"interface|uart|transceiver|translator|level shift|telecom|isolator|logic|latch", "interface"),
    (r"sensor|accelerometer|microphone|magnetic", "sensor"),
    (r"wifi|rf module|sub-ghz|gnss|bluetooth|lora", "rf_module"),
    (r"crystal", "crystal"),
    (r"oscillator|clock", "oscillator"),
    (r"connector|header|usb|cable|wire housing", "connector"),
    (r"switch|encoder|relay", "switch"),
    (r"fuse", "fuse"),
    (r"inductor", "inductor"),
    (r"capacitor|mlcc", "capacitor"),
    (r"resistor", "resistor"),
)
_SYMBOL_FAMILY = (
    (r"^Device:(Crystal|Resonator)", "crystal"),
    (r"^Device:R(_|$)", "resistor"), (r"^Device:C(_|P|$)", "capacitor"), (r"^Device:L(_|$)", "inductor"),
    (r"^Device:LED", "led"), (r"^Device:D", "diode"), (r"^Device:Q_.*MOS|^Transistor_FET", "mosfet"),
    (r"^Device:Q_|^Transistor_BJT", "bjt"),
    (r"^Regulator_Linear", "regulator_linear"), (r"^Regulator_Switching", "regulator_switching"),
    (r"^Amplifier_Operational|^Comparator", "opamp"), (r"^MCU_", "mcu"), (r"^Memory_", "memory"),
    (r"^Interface", "interface"), (r"^Sensor", "sensor"), (r"^Connector", "connector"),
    (r"^Switch:", "switch"), (r"^Device:Fuse|^Device:Polyfuse", "fuse"),
)


def canonical_family(category: str | None, kicad_symbol: str | None = "") -> str:
    """One family for the catalog's many spellings ("Chip Resistor - Surface Mount", "resistors")."""
    sym = str(kicad_symbol or "")
    for pat, fam in _SYMBOL_FAMILY:
        if re.search(pat, sym):
            return fam
    cat = str(category or "").lower()
    for pat, fam in _FAMILY_RULES:
        if re.search(pat, cat):
            return fam
    return "other"


# ---------------------------------------------------------------------------------------
# Raw supplier keys -> canonical parameters
# ---------------------------------------------------------------------------------------

# (canonical name, regex on the raw key). First match per canonical name wins.
_RAW_KEYS: tuple[tuple[str, str], ...] = (
    ("resistance", r"^resistance\b"),
    ("power", r"^power\s*\(watts\)|^power dissipation\b|^power dissipation \(pd\)"),
    ("tolerance", r"^tolerance"),
    ("capacitance", r"^capacitance"),
    ("v_rating", r"^voltage rated|^rated voltage|^voltage rating \(dc\)|^voltage rating$"),
    ("esr", r"equivalent series resistance|\besr\b"),
    ("dielectric", r"^temperature coefficient"),
    ("inductance", r"^inductance"),
    ("dcr", r"dc resistance|\bdcr\b"),
    ("isat", r"saturation current"),
    ("vf", r"^forward voltage"),
    ("if_max", r"^rectified current|^forward current|^average rectified"),
    ("vr", r"^reverse voltage|^reverse stand-?off|^zener voltage"),
    ("ir", r"^reverse leakage"),
    ("trr", r"reverse recovery"),
    ("channel", r"^type$"),
    ("vds", r"^drain source voltage"),
    ("id", r"^continuous drain current"),
    ("vth", r"gate threshold voltage"),
    ("rds_on", r"on resistance|rds\(on\)"),
    ("ciss", r"input capacitance"),
    ("crss", r"reverse transfer capacitance"),
    ("qg", r"gate charge"),
    ("vout", r"^output voltage"),
    ("iout_max", r"^(max )?output current"),
    ("vin_max", r"^maximum input voltage|^input voltage \(max"),
    ("dropout", r"^dropout voltage"),
    ("iq", r"quiescent current|^standby current|^supply current|^operating current"),
    ("psrr", r"psrr|supply rejection"),
    ("noise", r"^noise"),
    ("vdd", r"^operating voltage|^voltage - supply|^supply voltage"),
    ("flash", r"^program storage size"),
    ("frequency", r"^frequency$|^nominal frequency"),
    ("load_cap", r"load capacitance"),
    ("current_rating", r"^current rating|^contact current"),
    ("t_op", r"^operating temperature"),
)

# Typed fields that are reliably SI in the catalog (others, e.g. power_watts, are not).
_TYPED_SI: dict[str, tuple[str, str]] = {
    "resistance": ("resistance", "ohm"),
    "tolerance_fraction": ("tolerance", "%"),
    "capacitance_farads": ("capacitance", "F"),
    "capacitance": ("capacitance", "F"),
    "voltage_rating": ("v_rating", "V"),
    "esr_ohms": ("esr", "ohm"),
    "forward_voltage": ("vf", "V"),
    "forward_current": ("if_max", "A"),
    "reverse_voltage": ("vr", "V"),
    "drain_source_voltage": ("vds", "V"),
    "continuous_drain_current": ("id", "A"),
    "gate_threshold_voltage": ("vth", "V"),
    "output_current_max": ("iout_max", "A"),
    "input_voltage_max": ("vin_max", "V"),
    "dropout_voltage": ("dropout", "V"),
    "power_supply_rejection_db": ("psrr", "dB"),
}
_TEXT_PARAMS = {"channel", "dielectric"}


def _attrs(row: dict) -> tuple[dict, dict]:
    raw = row.get("attributes_json")
    if isinstance(raw, dict):
        a = raw
    else:
        try:
            a = json.loads(raw or "{}")
        except (TypeError, ValueError):
            a = {}
    a = a if isinstance(a, dict) else {}
    nested = a.get("attributes")
    if isinstance(nested, str):
        try:
            nested = json.loads(nested)
        except ValueError:
            nested = {}
    return a, nested if isinstance(nested, dict) else {}


def params_from_row(row: dict) -> dict[str, Param]:
    """Canonical parameters of one catalog row (or any comp_data dict with the same shape)."""
    typed, raw = _attrs(row)
    out: dict[str, Param] = {}
    for key, text in raw.items():
        k = str(key).strip().lower()
        for name, pat in _RAW_KEYS:
            if name in out or not re.search(pat, k):
                continue
            if name in _TEXT_PARAMS:
                t = str(text).strip()
                if t and t != "-":
                    if name == "channel":
                        t = "P" if re.search(r"p-?ch", t, re.I) else "N" if re.search(r"n-?ch", t, re.I) else t
                    out[name] = Param(t, source=f"raw:{key}")
                break
            parsed = parse_spec(text)
            if parsed is None:
                break
            value, unit, conds, vmin, vmax = parsed
            if name == "tolerance" and unit == "%":
                value, unit = value / 100.0, ""
            if name == "t_op":
                out["t_min"] = Param(vmin if vmin is not None else value, "degC", source=f"raw:{key}")
                out["t_max"] = Param(vmax if vmax is not None else value, "degC", source=f"raw:{key}")
                break
            out[name] = Param(value, unit, conds, vmin, vmax, source=f"raw:{key}")
            break
    for key, (name, unit) in _TYPED_SI.items():
        v = typed.get(key)
        if name in out or v in (None, "", "-") or isinstance(v, bool):
            continue
        if isinstance(v, str):  # "100nF", "50V": parse, and keep only values in the expected unit
            parsed = parse_spec(v)
            if parsed is None or (parsed[1] and parsed[1] != unit):
                continue
            fv = parsed[0]
        else:
            try:
                fv = float(v)
            except (TypeError, ValueError):
                continue
        out[name] = Param(fv, "" if unit == "%" else unit, source=f"typed:{key}")
    # Supply range from typed min/max when no raw string gave it.
    if "vdd" not in out:
        lo, hi = typed.get("supply_voltage_min"), typed.get("supply_voltage_max")
        if isinstance(lo, (int, float)) and isinstance(hi, (int, float)):
            out["vdd"] = Param((lo + hi) / 2.0, "V", vmin=float(lo), vmax=float(hi), source="typed:supply_voltage_min/max")
    if "vout" in out and out["vout"].vmin is not None:
        out["adjustable"] = Param("yes", source=out["vout"].source)
    return out


# ---------------------------------------------------------------------------------------
# Catalog lookup
# ---------------------------------------------------------------------------------------


def _norm_mpn(mpn: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(mpn or "").upper())


def best_row(rows: list[dict]) -> dict | None:
    """The most complete of several rows for one part (the catalog has empty duplicates)."""
    if not rows:
        return None
    return max(rows, key=lambda r: (len(params_from_row(r)), len(str(r.get("pinout_json") or "")),
                                    bool(r.get("datasheet_url"))))


@lru_cache(maxsize=4)
def _catalog_index(db_path: str) -> dict[str, list[dict]]:
    idx: dict[str, list[dict]] = {}
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        for r in con.execute(
            "select generic_name, mpn, category, kicad_symbol, attributes_json, pinout_json, datasheet_url from components"
        ):
            row = dict(r)
            for key in {_norm_mpn(row.get("mpn") or ""), _norm_mpn(row.get("generic_name") or "")} - {""}:
                idx.setdefault(key, []).append(row)
        con.close()
    except sqlite3.Error:
        return {}
    return idx


def catalog_row_for_mpn(mpn: str, db_path: str | None = None) -> dict | None:
    """Best catalog row whose MPN matches *mpn* (ignoring punctuation and case), read-only."""
    key = _norm_mpn(mpn)
    if not key:
        return None
    if db_path is None:
        from openhac.database.db_manager import resolve_db_path

        db_path = resolve_db_path()
    idx = _catalog_index(str(db_path))
    rows = idx.get(key)
    if not rows and len(key) >= 6:
        # Ordering-code suffixes only ("TJA1051T" vs catalog "TJA1051T3", "W25Q128JVS" vs
        # "W25Q128JVSIQ"): one name must extend the other by at most 4 characters.
        cands = [k for k in idx if len(k) >= 6 and (key.startswith(k) or k.startswith(key))
                 and abs(len(k) - len(key)) <= 4]
        if cands:
            rows = idx[min(cands, key=lambda k: (abs(len(k) - len(key)), k))]
    return best_row(rows or [])


@dataclass
class PartParams:
    family: str
    params: dict[str, Param] = field(default_factory=dict)
    catalog_mpn: str = ""  # catalog row the numbers came from, when not the part's own data

    def get(self, name: str) -> Param | None:
        return self.params.get(name)


def part_params(part: Any, *, use_catalog: bool = True, db_path: str | None = None) -> PartParams:
    """Electrical parameters for a design part: its own data first, then the catalog by MPN."""
    comp = dict(getattr(part, "_comp_data", None) or getattr(part, "comp_data", None) or {})
    fields = dict(getattr(part, "fields", None) or {})
    symbol = str(comp.get("kicad_symbol") or fields.get("kicad_symbol") or "")
    category = str(comp.get("category") or fields.get("category") or "")
    own = params_from_row(comp) if comp else {}
    result = PartParams(canonical_family(category, symbol), dict(own))
    if not use_catalog:
        return result
    mpn = str(comp.get("mpn") or fields.get("MPN") or fields.get("mpn") or getattr(part, "mpn", "") or "")
    row = catalog_row_for_mpn(mpn, db_path) if mpn else None
    if row is not None:
        extra = params_from_row(row)
        for k, v in extra.items():
            result.params.setdefault(k, v)
        if extra:
            result.catalog_mpn = str(row.get("mpn") or "")
        if result.family == "other":
            result.family = canonical_family(row.get("category"), row.get("kicad_symbol"))
    return result

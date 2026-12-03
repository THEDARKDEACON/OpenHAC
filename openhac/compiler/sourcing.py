"""Assembler part numbers (LCSC codes for JLCPCB) for every fitted part, from evidence only.

A turnkey assembler needs its own stock code on every BOM line. Designs rarely carry them,
so this fills the ones that are missing, in order of strength of evidence, and never invents
one:

1. **Already on the part** (``Supplier_SKU`` / ``LCSC`` field, catalog row): kept.
2. **Catalog, same MPN**: a catalog row with exactly this MPN and an LCSC code.
3. **Catalog, same value** (passives without a real MPN only, e.g. ``C_DEC_100N``): a catalog
   row of the same kind, value and package; JLC *Basic* parts first. The BOM then names that
   part's MPN, so other assemblers can buy it too.
4. **JLC parts search** (network allowed): rows whose MPN is *exactly* this MPN, in stock,
   most stock first. A keyword search returns look-alikes from other makers; accepting
   them would silently swap the part.

A match from 2 or 4 is refused when its package disagrees with the footprint (an MPN for a
VSSOP part on a SOIC footprint is a design error the BOM must not paper over). Every decision
lands in ``<project>.openhac-sourcing.json``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger("openhac.sourcing")

_LCSC = re.compile(r"^C\d{3,}$")
_SIZE = re.compile(r"(?:^|[_:-])(0201|0402|0603|0805|1206|1210|2010|2512)(?:[_-]|$)")


@dataclass
class Sourced:
    ref: str
    code: str = ""
    how: str = ""  # kept | catalog-mpn | catalog-value | jlc-search | none
    mpn: str = ""
    query_mpn: str = ""  # the MPN the part asked for (refresh_supplier_snapshot reads it)
    query_value: str = ""  # "C:1e-06:0603" for a generic passive (refresh_supplier_snapshot reads it)
    manufacturer: str = ""
    note: str = ""
    candidates: list[str] = field(default_factory=list)


# -- packages ---------------------------------------------------------------------------

_FAMILY = (
    (r"P?DIP|DIL", "DIP"),
    (r"SOIC|SOP|SO(?=-?\d)", "SOIC"),
    (r"V?SSOP|MSOP|TSSOP", "SSOP"),
    (r"[VWU]?QFN|DFN|QFN", "QFN"),
    (r"[LT]?QFP", "QFP"),
    (r"SOT-?223", "SOT223"),
    (r"SOT-?23|SOT-?25|SC-?74A|SOT-?753", "SOT23"),
    (r"SMA|DO-?214AC", "SMA"),
    (r"SMB|DO-?214AA", "SMB"),
)


def package_key(text: str) -> tuple[str, int | None] | None:
    """``(family, pin count)`` from a package or footprint name: ``SOIC-8_3.9x4.9mm`` and
    ``SOP-8`` are both ``("SOIC", 8)``; ``DIP-28-300mil`` is ``("DIP", 28)``."""
    s = str(text or "").upper().split(":")[-1]
    for pat, fam in _FAMILY:
        m = re.search(rf"(?<![A-Z])(?:{pat})[-_ ]?(\d+)?", s)
        if m:
            pins = int(m.group(1)) if m.group(1) else None
            if fam == "SOT23" and pins is None:
                pins = 3
            if fam == "SOT23" and re.search(r"SOT-?25|SC-?74A|SOT-?753", s):
                pins = 5
            if fam == "SOT223" and pins is None:
                pins = 4
            return fam, pins
    m = _SIZE.search(s)
    if m:
        return m.group(1), 2
    return None


def packages_agree(package: str, footprint: str) -> bool | None:
    """True / False when both are recognised, None when either is not (not compared)."""
    a, b = package_key(package), package_key(footprint)
    if a is None or b is None:
        return None
    if a[0] != b[0]:
        return False
    if a[0] == "SOT223":  # 3 leads + tab: footprints say 3, catalogs say 3 or 4
        return True
    return a[1] is None or b[1] is None or a[1] == b[1]


# -- catalog ----------------------------------------------------------------------------


def _catalog(*, include_quarantined: bool = False) -> list[dict]:
    from openhac.database.db_manager import resolve_db_path

    try:
        con = sqlite3.connect(f"file:{resolve_db_path()}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        rows = [dict(r) for r in con.execute(
            "select generic_name, mpn, manufacturer, supplier_sku, jlc_class, package, category, "
            "value_norm, voltage_rating, kicad_footprint, stock from components"
        )]
        con.close()
    except Exception as e:  # noqa: BLE001 - no catalog: nothing to match against
        logger.debug("sourcing: catalog unavailable: %s", e)
        return []
    bad = {} if include_quarantined else _quarantine()
    return [r for r in rows if _LCSC.match(str(r.get("supplier_sku") or "").strip())
            and _norm_mpn(r.get("mpn")) not in bad.get(str(r.get("supplier_sku") or "").strip(), set())]


def _quarantine() -> dict[str, set[str]]:
    """(code -> catalog MPNs) JLC contradicts (``scripts/audit_catalog_codes.py``): never used."""
    from pathlib import Path as _P

    p = _P(__file__).resolve().parents[1] / "database" / "catalog_quarantine.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {code: {_norm_mpn(m) for m in v.get("catalog_mpns") or []}
            for code, v in (data.get("quarantined") or {}).items()}


def _norm_mpn(m: str) -> str:
    return re.sub(r"\s+", "", str(m or "")).upper()


def _kind(ref: str, footprint: str) -> str | None:
    fp = footprint.split(":")[-1].upper()
    if "ARRAY" in fp or "PACK" in fp:
        return None  # arrays: a single value match would not say which array
    if ref.upper().startswith("R") and fp.startswith("R_"):
        return "R"
    if ref.upper().startswith("C") and fp.startswith("C_"):
        return "C"
    return None


def _row_kind(row: dict) -> str | None:
    cat = str(row.get("category") or "").lower()
    if "resist" in cat:
        return "R"
    if "capac" in cat and "tantal" not in cat and "electrol" not in cat:
        return "C"
    return None


def _row_value(row: dict, kind: str) -> float | None:
    from openhac.schematic.values import _parse_token

    v = str(row.get("value_norm") or "").strip()
    return _parse_token(v, kind) if v else None


def _same(a: float, b: float) -> bool:
    return abs(a - b) <= 1e-6 * max(abs(a), abs(b), 1e-15)


# -- network ----------------------------------------------------------------------------


_VARIANT_SUFFIXES = ("T", "TR", "R")


def is_ordering_variant(candidate: str, base: str) -> bool:
    """``24LC256-I/SN`` for ``24LC256``, ``MAX3485ESA+T`` for ``MAX3485ESA+``: the base part
    number followed by a separator or a tape-and-reel suffix. Not a different part that only
    shares a prefix (``LM358`` is not a variant of ``LM35``)."""
    c, b = _norm_mpn(candidate), _norm_mpn(base)
    if not b or not c.startswith(b) or c == b:
        return False
    rest = c[len(b):]
    return rest[0] in "-/#_.," or rest in _VARIANT_SUFFIXES


def _snapshot() -> dict[str, list[dict]]:
    """Supplier rows recorded online (``scripts/refresh_supplier_snapshot.py``), used offline."""
    from pathlib import Path as _P

    p = _P(__file__).resolve().parents[1] / "database" / "supplier_snapshot.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: list(v.get("rows") or []) for k, v in (data.get("entries") or {}).items()}


def _jlc_by_mpn(mpn: str) -> list[dict]:
    """JLC PCBA parts search rows whose MPN is *mpn* or an ordering variant of it (cached)."""
    import urllib.request

    from openhac.database.vendor_apis import JLCPCBAPI, get_api_cache
    from openhac.version_info import user_agent

    cache = get_api_cache()
    hit = cache.get("jlcpcb_mpn2", mpn)
    if hit is not None:
        return list(hit.get("rows") or [])
    body = json.dumps({"currentPage": 1, "pageSize": 25, "keyword": mpn, "searchType": 2}).encode()
    req = urllib.request.Request(
        JLCPCBAPI.DEFAULT_SMT_SEARCH_URL, data=body, method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": user_agent()},
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        data = json.loads(resp.read().decode())
    rows = []
    for r in ((data.get("data") or {}).get("componentPageInfo") or {}).get("list") or []:
        model = str(r.get("componentModelEn") or "")
        if _norm_mpn(model) == _norm_mpn(mpn) or is_ordering_variant(model, mpn):
            rows.append({
                "code": str(r.get("componentCode") or ""),
                "mpn": str(r.get("componentModelEn") or ""),
                "manufacturer": str(r.get("componentBrandEn") or ""),
                "package": str(r.get("componentSpecificationEn") or ""),
                "stock": int(r.get("stockCount") or 0),
                "basic": str(r.get("componentLibraryType") or "").lower() == "base",
            })
    cache.set("jlcpcb_mpn2", mpn, {"rows": rows})
    return rows


_PASSIVE_VALUE = {
    "C": re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*([pnuµm]?)F(?![\w])"),
    "R": re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*([mkKM]?)(?:Ω|ohm)", re.IGNORECASE),
}
_SCALE = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "m": 1e-3, "": 1.0, "k": 1e3, "K": 1e3, "M": 1e6}
_DIELECTRIC = re.compile(r"\b(C0G|NP0|X5R|X7R|X6S|X7S|X8R|Y5V|Z5U)\b", re.IGNORECASE)


def passive_key(kind: str, value: float, size: str) -> str:
    return f"{kind}:{value:.6g}:{size}"


def _keyword(kind: str, value: float, size: str) -> str:
    from openhac.schematic.values import format_eng

    return f"{format_eng(value, 'F' if kind == 'C' else 'Ω').replace('µ', 'u')} {size}"


def _jlc_passives(kind: str, value: float, size: str) -> list[dict]:
    """JLC rows of this kind, exact value and package (cached): value, voltage, dielectric
    parsed from JLC's own description."""
    import urllib.request

    from openhac.database.vendor_apis import JLCPCBAPI, get_api_cache
    from openhac.version_info import user_agent

    key = passive_key(kind, value, size)
    cache = get_api_cache()
    hit = cache.get("jlcpcb_passive", key)
    if hit is not None:
        return list(hit.get("rows") or [])
    body = json.dumps({"currentPage": 1, "pageSize": 40, "keyword": _keyword(kind, value, size),
                       "searchType": 2}).encode()
    req = urllib.request.Request(
        JLCPCBAPI.DEFAULT_SMT_SEARCH_URL, data=body, method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": user_agent()},
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        data = json.loads(resp.read().decode())
    rows = []
    for r in ((data.get("data") or {}).get("componentPageInfo") or {}).get("list") or []:
        desc = str(r.get("describe") or "")
        if str(r.get("componentSpecificationEn") or "") != size:
            continue
        if ("Capacitor" if kind == "C" else "Resistor") not in str(r.get("componentTypeEn") or ""):
            continue
        m = _PASSIVE_VALUE[kind].search(desc)
        if not m or not _same(float(m.group(1)) * _SCALE[m.group(2)], value):
            continue
        volts = _VOLTS.search(desc)
        diel = _DIELECTRIC.search(desc)
        rows.append({
            "code": str(r.get("componentCode") or ""), "mpn": str(r.get("componentModelEn") or ""),
            "manufacturer": str(r.get("componentBrandEn") or ""), "package": size,
            "stock": int(r.get("stockCount") or 0),
            "basic": str(r.get("componentLibraryType") or "").lower() == "base",
            "voltage": float(volts.group(1)) if volts else None,
            "dielectric": diel.group(1).upper() if diel else "", "describe": desc,
        })
    cache.set("jlcpcb_passive", key, {"rows": rows})
    return rows


def pick_passive(rows: list[dict], kind: str, value: float, need_v: float | None) -> dict | None:
    """Best in-stock row: rated for the rail, a stable dielectric (C0G/NP0 below 1 nF, never
    Y5V/Z5U), JLC Basic first, then most stock."""
    ok = []
    for r in rows:
        if int(r.get("stock") or 0) <= 0:
            continue
        if kind == "C":
            if need_v is not None and (r.get("voltage") is None or float(r["voltage"]) < need_v):
                continue
            d = str(r.get("dielectric") or "").upper().replace("NP0", "C0G")
            if value < 1e-9 and d != "C0G":
                continue
            if d in ("Y5V", "Z5U") or (value >= 1e-9 and d not in ("C0G", "X5R", "X7R", "X6S", "X7S", "X8R")):
                continue
        ok.append(r)
    ok.sort(key=lambda r: (not r.get("basic"), -int(r.get("stock") or 0), r["code"]))
    return ok[0] if ok else None


# -- resolution -------------------------------------------------------------------------


def _jlc_info(code: str) -> Any:
    from openhac.database.vendor_apis import JLCPCBAPI

    try:
        return JLCPCBAPI().search_by_sku(code)
    except Exception:  # noqa: BLE001
        return None


def _jlc_code_mpn(code: str) -> str | None:
    """The MPN JLC lists under *code* (None when it cannot be checked)."""
    info = _jlc_info(code)
    return str(info.mpn) if info is not None and info.mpn else None


_VOLTS = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*V(?![A-Za-z])")


def _rating_v(row: dict, network: bool) -> float | None:
    """The row's voltage rating, or (network) the one in JLC's description of its code."""
    if row.get("voltage_rating"):
        return float(row["voltage_rating"])
    if not network:
        return None
    info = _jlc_info(str(row.get("supplier_sku") or ""))
    m = _VOLTS.search(str(getattr(info, "description", "") or "")) if info is not None else None
    return float(m.group(1)) if m else None


def _max_net_voltage(part: Any, rails: dict[str, float]) -> float | None:
    """Highest declared supply voltage on any of the part's nets (None: none declared)."""
    from openhac.schematic.util import iter_pins, net_name

    vs = [rails[n] for p in iter_pins(part) if getattr(p, "net", None) is not None
          and (n := net_name(p.net)) in rails]
    return max(vs) if vs else None


def _fields(part: Any) -> dict:
    f = getattr(part, "fields", None)
    return f if isinstance(f, dict) else {}


def _existing_code(part: Any) -> str:
    comp = dict(getattr(part, "_comp_data", None) or {})
    for v in (*(_fields(part).get(k) for k in ("LCSC", "LCSC Part #", "Supplier_SKU")), comp.get("supplier_sku")):
        s = str(v or "").strip()
        if _LCSC.match(s):
            return s
    return ""


def source_part(part: Any, catalog: list[dict], *, network: bool,
                rails: dict[str, float] | None = None) -> Sourced:
    from openhac.schematic.values import _passive_value

    ref = str(getattr(part, "ref", "") or getattr(part, "refdes", "") or "")
    res = Sourced(ref)
    code = _existing_code(part)
    if code:
        res.code, res.how = code, "kept"
        return res
    footprint = str(_fields(part).get("Footprint") or getattr(part, "footprint", "") or "")
    comp = dict(getattr(part, "_comp_data", None) or {})
    mpn = str(_fields(part).get("MPN") or comp.get("mpn") or "").strip()
    kind = _kind(ref, footprint)
    generic = str(comp.get("generic_name") or getattr(part, "value", "") or "")
    if kind and mpn == generic:
        mpn = ""  # a generic chip passive (C_DEC_100N): matched by value below
    res.query_mpn = mpn

    def accept(row_code: str, row_mpn: str, package: str, how: str, mfr: str = "") -> bool:
        agree = packages_agree(package, footprint)
        if agree is False:
            res.note = (f"{row_mpn} ({row_code}) is a {package} part but the footprint is "
                        f"{footprint.split(':')[-1]}: MPN and footprint disagree")
            return False
        if network and how.startswith("catalog"):
            listed = _jlc_code_mpn(row_code)
            if listed is not None and _norm_mpn(listed) != _norm_mpn(row_mpn):
                res.note = f"catalog says {row_code} is {row_mpn}, JLC lists {listed}: catalog row skipped"
                return False
        res.code, res.how, res.mpn, res.manufacturer = row_code, how, row_mpn, mfr
        res.note = "package not compared" if agree is None else ""
        return True

    if mpn:
        rows = [r for r in catalog if _norm_mpn(r.get("mpn")) == _norm_mpn(mpn)]
        for r in sorted(rows, key=lambda r: (str(r.get("jlc_class")) != "Basic", -(r.get("stock") or 0))):
            if accept(r["supplier_sku"], r["mpn"], str(r.get("package") or r.get("kicad_footprint") or ""),
                      "catalog-mpn", str(r.get("manufacturer") or "")):
                return res
        if res.note:
            res.how = "none"
            return res
        source, rows2 = "snapshot", _snapshot().get(_norm_mpn(mpn))
        if rows2 is None and network:
            source = "jlc-search"
            try:
                rows2 = _jlc_by_mpn(mpn)
            except Exception as e:  # noqa: BLE001 - offline / rate-limited: report, do not guess
                res.note = f"JLC search failed: {e}"
        if rows2 is None:
            res.note = res.note or f"MPN {mpn} not in the catalog or the supplier snapshot; JLC search needs network"
            res.how = "none"
            return res
        stocked = [r for r in rows2 if int(r.get("stock") or 0) > 0]
        exact = [r for r in stocked if _norm_mpn(r["mpn"]) == _norm_mpn(mpn)]
        variants = [r for r in stocked if is_ordering_variant(r["mpn"], mpn)]
        res.candidates = [f"{r['code']} {r['mpn']} {r['package']} stock {r['stock']}" for r in (exact + variants)[:6]]
        for r in sorted(exact, key=lambda r: (not r.get("basic"), -int(r.get("stock") or 0), r["code"])):
            if accept(r["code"], r["mpn"], r["package"], source, r.get("manufacturer", "")):
                return res
        # Never pick an ordering variant: suffixes are vendor-specific and can change the part
        # (TJA1051T/3 adds a VIO pin; "-MS", "(UMW)" are other makers' clones). List the ones in
        # the footprint's package so the design can name the full ordering MPN.
        fits = [r for r in variants if packages_agree(r["package"], footprint) is not False]
        if not res.note:
            res.note = f"no in-stock part with exactly MPN {mpn}"
            if fits:
                res.note += ("; ordering variants in stock (name the full MPN in the design): "
                             + ", ".join(f"{r['mpn']} ({r['code']}, {r['manufacturer']})" for r in fits[:4]))
        res.how = "none"
        return res

    kind = _kind(ref, footprint)
    size = _SIZE.search(footprint.split(":")[-1])
    value = _passive_value(part, kind) if kind else None
    if kind and size and value:
        rows = [r for r in catalog if _row_kind(r) == kind and str(r.get("package") or "") == size.group(1)
                and (v := _row_value(r, kind)) is not None and _same(v, value)]
        need = _max_net_voltage(part, rails or {}) if kind == "C" else None
        if need is not None:
            # A rated part must be rated for its rail; an unrated row cannot prove it.
            rows = [r for r in rows if (v := _rating_v(r, network)) is not None and v >= need]
        rows.sort(key=lambda r: (str(r.get("jlc_class")) != "Basic", -(r.get("stock") or 0), str(r["supplier_sku"])))
        res.candidates = [f"{r['supplier_sku']} {r['mpn']}" for r in rows[:5]]
        for r in rows:
            if accept(r["supplier_sku"], r["mpn"], size.group(1), "catalog-value", str(r.get("manufacturer") or "")):
                return res
        # Not in the catalog: the supplier's own parts, parametrically (L4-PRT-003).
        res.query_value = passive_key(kind, value, size.group(1))
        source, prow = "snapshot-value", _snapshot().get(res.query_value)
        if prow is None and network:
            source = "jlc-value"
            try:
                prow = _jlc_passives(kind, value, size.group(1))
            except Exception as e:  # noqa: BLE001
                res.note = f"JLC search failed: {e}"
        best = pick_passive(prow or [], kind, value, need) if prow is not None else None
        if best is not None and accept(best["code"], best["mpn"], size.group(1), source, best.get("manufacturer", "")):
            res.note = str(best.get("describe") or "")[:120]
            return res
        rating = f" rated >= {need:g} V" if need is not None else ""
        res.note = res.note or (f"no {kind} {value:g}{rating} in {size.group(1)} in the catalog"
                                + (" or the supplier" if prow is not None else "; supplier search needs network"))
    else:
        res.note = "no MPN and not a single-value chip passive"
    res.how = "none"
    return res


def source_board(board: Any, out_dir: "str | os.PathLike[str] | None" = None, project: str = "board") -> list[Sourced]:
    """Fill missing LCSC codes on *board*'s parts (``Supplier_SKU``, and ``MPN`` for a
    value-matched generic passive) and write the sourcing report."""
    from openhac.compiler.pcb_placement import circuit_parts_from_board
    from openhac.database.enrich import network_allowed

    network = network_allowed()
    catalog = _catalog()
    rails = {str(k): float(v) for k, v in (getattr(board, "declared_supply_voltages_v", None) or {}).items()}
    results: list[Sourced] = []
    for part in sorted(circuit_parts_from_board(board), key=lambda p: str(getattr(p, "ref", ""))):
        if str(_fields(part).get("DNP") or "").lower() in ("yes", "true", "1"):
            continue
        sym = str(_fields(part).get("kicad_symbol") or getattr(part, "lib_id", "") or getattr(part, "name", ""))
        if "PWR_FLAG" in sym.upper() or str(getattr(part, "ref", "")).startswith("#"):
            continue  # schematic-only: never bought or placed
        res = source_part(part, catalog, network=network, rails=rails)
        results.append(res)
        if res.code and res.how != "kept":
            f = _fields(part)
            f["Supplier_SKU"] = res.code
            f["OpenHaC_Sourcing"] = f"{res.how}: {res.mpn}"
            if res.how in ("catalog-value", "jlc-value", "snapshot-value"):
                f["MPN"] = res.mpn
                if res.manufacturer:
                    f["Manufacturer"] = res.manufacturer
    found = sum(1 for r in results if r.code)
    logger.info("Sourcing: %d/%d parts have an LCSC code (%s)", found, len(results),
                ", ".join(f"{k} {sum(1 for r in results if r.how == k)}"
                          for k in ("kept", "catalog-mpn", "catalog-value", "snapshot", "snapshot-value",
                                    "jlc-search", "jlc-value")))
    for r in results:
        if not r.code and "disagree" in r.note:
            logger.warning("Sourcing %s: %s", r.ref, r.note)
    if out_dir is not None:
        p = Path(out_dir) / f"{project}.openhac-sourcing.json"
        p.write_text(json.dumps({"network": network, "parts": [asdict(r) for r in results]}, indent=2) + "\n")
    return results


__all__ = ["Sourced", "package_key", "packages_agree", "source_board", "source_part"]

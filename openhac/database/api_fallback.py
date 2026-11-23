"""
JIT (Just-In-Time) API Fallback Engine.

When a parametric search misses locally, this module queries the live
jlcsearch API, maps the raw response to KiCad-compatible footprints
and symbols, and caches the result in the SQLite database so subsequent
lookups are instant.
"""

import json
import logging
import re
import urllib.parse
import urllib.request

from openhac.version_info import user_agent
from openhac.database.lookup_meta import (
    CONFIDENCE_HIGH,
    CONFIDENCE_LOW,
    CONFIDENCE_MEDIUM,
    LOOKUP_CONFIDENCE_KEY,
)

logger = logging.getLogger("openhac.jit")

API_BASE = "https://jlcsearch.tscircuit.com"
HEADERS = {"User-Agent": user_agent(), "Accept": "application/json"}
TIMEOUT_SECONDS = 5


class OfflineCompilationError(EnvironmentError):
    """Raised when the network is unavailable and local fallback is exhausted."""


# -----------------------------------------------------------------------
# Footprints and symbols for live (JIT) parts.
# -----------------------------------------------------------------------
# Footprints come from the shared, data-driven resolver (footprint_map.json + KiCad library
# introspection; nothing is returned unless the footprint exists in the installed library).
# Symbols: only the generic two-terminal Device symbols are correct by definition. The old
# table gave every regulator the AMS1117-3.3 symbol, every MCU the STM32F407VETx symbol and
# every accelerometer the BMI160 symbol, and pinouts were then read from those symbols.

_GENERIC_SYMBOLS = {
    "resistors": "Device:R",
    "capacitors": "Device:C",
    "inductors": "Device:L",
    "leds": "Device:LED",
    "diodes": "Device:D",
}


def _resolve_footprint(category: str, package: str, generic_name: str = "") -> str:  # noqa: ARG001
    """Verified KiCad footprint for *package* in *category*, or ``""`` when unknown."""
    if not package:
        return ""
    from openhac.database.sync_jlc import _package_to_footprint

    try:
        return _package_to_footprint(category.lower(), package, allow_easyeda=False) or ""
    except (OSError, ValueError) as e:
        logger.warning("Footprint resolution failed for %s/%s: %s", category, package, e)
        return ""


def _resolve_symbol(category: str, description: str = "") -> str:  # noqa: ARG001
    """Generic Device symbol for two-terminal categories, else ``""`` (needs part CAD)."""
    return _GENERIC_SYMBOLS.get(str(category or "").lower(), "")


def _infer_category(query_params: dict) -> str:
    """Infer the JLCPCB category slug from query params."""
    cat = query_params.get("category", "")
    if cat:
        return cat
    # Heuristics from param names
    if "value" in query_params:
        val = query_params["value"].lower()
        if any(u in val for u in ("k", "r", "ohm", "ω")):
            return "resistors"
        if any(u in val for u in ("f", "pf", "nf", "uf", "µf")):
            return "capacitors"
    if "v_out" in query_params:
        return "voltage_regulators"
    if "connector_type" in query_params:
        return "connectors"
    return "components"


def _item_category_blob(item: dict) -> str:
    """Concatenate API category fields for functional matching (LIB-003)."""
    chunks: list[str] = []
    for key in ("second_level_category", "first_level_category", "category", "categories"):
        v = item.get(key)
        if isinstance(v, str) and v.strip():
            chunks.append(v.lower())
        elif isinstance(v, list):
            chunks.extend(str(x).lower() for x in v if str(x).strip())
    return " ".join(chunks)


def _query_matches_item(
    search_query: str,
    item: dict,
    *,
    expected_category_slug: str | None = None,
) -> bool:
    """True if the API item plausibly matches the search (manufacturer, bounded description tokens).

    When *expected_category_slug* is set (non-generic), require it to appear in item category metadata
    unless the manufacturer string already contains the full query (strong MPN hit).
    """
    q = search_query.lower().strip()
    mfr = (item.get("mfr") or "").lower()
    desc = (item.get("description") or "").lower()
    cat_blob = _item_category_blob(item)

    if (
        expected_category_slug
        and expected_category_slug.strip().lower() not in ("", "components")
        and cat_blob.strip()
    ):
        slug = expected_category_slug.strip().lower().replace("_", " ")
        slug_us = slug.replace(" ", "_")
        cat_ok = slug in cat_blob or slug_us in cat_blob.replace(" ", "_")
        if not cat_ok and q not in mfr:
            return False

    if q in mfr:
        return True
    if len(q) >= 4 and q in desc:
        return True
    for tok in q.split():
        if len(tok) < 3:
            continue
        if tok in mfr:
            return True
        try:
            if re.search(rf"(?<![a-z0-9]){re.escape(tok)}(?![a-z0-9])", desc):
                return True
        except re.error:
            continue
    return False


def _jit_lookup_confidence(category: str, package: str, matched_item: bool,  # noqa: ARG001
                           *, footprint: str = "", symbol: str = "") -> str:
    """LIB-003 confidence: high only for a matched part with a verified footprint and symbol."""
    if not matched_item or not footprint:
        return CONFIDENCE_LOW
    return CONFIDENCE_HIGH if symbol else CONFIDENCE_MEDIUM


def _build_search_query(query_params: dict) -> str:
    """Build a search string from parametric params."""
    parts = []
    for key in ("value", "mpn", "family", "connector_type", "v_out"):
        val = query_params.get(key)
        if val is not None:
            parts.append(str(val))
    pkg = query_params.get("package")
    if pkg:
        parts.append(pkg)
    return " ".join(parts) if parts else ""


def fetch_and_map_part(query_params: dict) -> dict | None:
    """Query the live jlcsearch API and return a mapped component dict.

    Args:
        query_params: dict with keys like value, package, category, mpn, etc.

    Returns:
        A component dict ready for insert_component(), or None if not found.

    Raises:
        OfflineCompilationError: If the network is unreachable.
    """
    try:
        from openhac.database.enrich import network_allowed

        if not network_allowed():
            return None
    except Exception:
        return None

    search_query = _build_search_query(query_params)
    if not search_query:
        return None

    category = _infer_category(query_params)

    url = f"{API_BASE}/components/list.json?search={urllib.parse.quote(search_query)}&limit=5&full=true"

    try:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            data = json.loads(resp.read().decode())
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise OfflineCompilationError(
            f"Cannot reach supply chain API ({API_BASE}). "
            f"Compile offline by pre-populating the DB with sync_catalog(). "
            f"Error: {exc}"
        ) from exc
    except Exception:
        return None

    items = data.get("components", [])
    if not items:
        return None

    # Pick best match; require token/substring overlap for confidence scoring
    best = None
    matched_item = False
    for item in items:
        if _query_matches_item(search_query, item, expected_category_slug=category):
            best = item
            matched_item = True
            break
    if best is None:
        best = items[0]

    # Extract fields
    lcsc = best.get("lcsc", "")
    mpn = best.get("mfr") or str(lcsc)
    package = best.get("package") or ""
    description = best.get("description") or ""

    footprint = _resolve_footprint(category, package, generic_name=search_query)
    symbol = _resolve_symbol(category, description)

    # Build generic_name from query
    generic_name = search_query.replace(" ", "_").replace(".", "p")

    # Extract parametric values from API response
    extra = best.get("extra", {})
    if isinstance(extra, str):
        try:
            extra = json.loads(extra)
        except (json.JSONDecodeError, TypeError):
            extra = {}

    manufacturer = best.get("manufacturer") or best.get("mfr") or ""
    comp_data = {
        "generic_name": generic_name,
        "kicad_symbol": symbol,
        "kicad_footprint": footprint,
        "manufacturer": manufacturer,
        "mpn": mpn,
        "supplier_sku": (f"C{lcsc}" if lcsc else ""),
        "description": description,
        "category": category,
        "attributes_json": json.dumps({
            k: v for k, v in best.items()
            if k not in ("lcsc", "mfr", "description", "package", "manufacturer")
        }),
        # JLC's own Basic/Extended flag; it has nothing to do with stock level.
        "jlc_class": ("Basic" if best.get("is_basic") else "Extended") if "is_basic" in best else "",
        "mouser_sku": "",
        "digikey_sku": "",
        "spice_include": "",
        LOOKUP_CONFIDENCE_KEY: _jit_lookup_confidence(
            category, package, matched_item, footprint=footprint, symbol=symbol
        ),
    }
    try:
        from openhac.database.passive_ratings import enrich_comp_data_from_jlc_item

        enrich_comp_data_from_jlc_item(comp_data, best)
    except Exception:
        pass

    # Emit visible terminal notice
    # Normalize supplier_sku to C12345 form.
    if comp_data.get("supplier_sku"):
        raw = str(comp_data["supplier_sku"]).strip()
        up = raw.upper()
        if up.isdigit():
            comp_data["supplier_sku"] = f"C{up}"
        elif up.startswith("C") and up[1:].isdigit():
            comp_data["supplier_sku"] = f"C{up[1:]}"

    sku = comp_data["supplier_sku"]
    logger.info(
        "JIT: query=%r category=%s selected_mpn=%s selected_sku=%s confidence=%s footprint=%s",
        search_query,
        category,
        mpn,
        sku,
        comp_data.get(LOOKUP_CONFIDENCE_KEY, ""),
        footprint,
    )

    return comp_data

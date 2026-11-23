import csv
import logging

import openhac.core.circuit
from openhac.util.sort_keys import natural_key

def get_default_circuit():
    return openhac.core.circuit.default_circuit

logger = logging.getLogger("openhac.netlist")

# Full BOM column set (dev / default).
_BOM_ALL_FIELDNAMES: tuple[str, ...] = (
    "Reference",
    "Value",
    "Manufacturer",
    "MPN",
    "Supplier_SKU",
    "Alternate_SKUs",
    "Alternate_Notes",
    "Alternate_Group_ID",
    "Alternate_Count",
    "Ranked_Offers",
    "Primary_Offer",
    "Secondary_Offer",
    "Offer_Count",
    "OpenHaC_JIT_Confidence",
    "OpenHaC_JIT_Score",
    "Mouser_SKU",
    "DigiKey_SKU",
    "JLC_Class",
    "OpenHaC_Watermark",
    "Footprint",
    "Placement_Notes",
    "Assembly_Orientation",
    "DNP",
    "Component_Type",
    "Voltage_Rating",
    "Tolerance",
    "Lifecycle",
    "RoHS",
)

# LIB-004: production-style BOM omits internal / alternate-expansion columns for CM handoff.
BOM_PROFILE_PROD_OMITTED_COLUMNS: frozenset[str] = frozenset(
    {
        "Alternate_SKUs",
        "Alternate_Notes",
        "Alternate_Group_ID",
        "Alternate_Count",
        "Ranked_Offers",
        "Primary_Offer",
        "Secondary_Offer",
        "Offer_Count",
        "OpenHaC_JIT_Confidence",
        "OpenHaC_JIT_Score",
        "OpenHaC_Watermark",
    }
)


def bom_fieldnames_for_profile(bom_profile: str | None) -> list[str]:
    """Return CSV columns for *bom_profile* (``prod`` / ``production`` / ``cm`` strips dev columns)."""
    if not bom_profile:
        return list(_BOM_ALL_FIELDNAMES)
    p = str(bom_profile).strip().lower()
    if p in ("prod", "production", "cm"):
        return [c for c in _BOM_ALL_FIELDNAMES if c not in BOM_PROFILE_PROD_OMITTED_COLUMNS]
    return list(_BOM_ALL_FIELDNAMES)


def generate_netlist(netlist_path: str, cir=None) -> None:
    """Write the KiCad netlist from *cir* (elaborating the active circuit when omitted).

    Module-level wrapper so tests can monkeypatch ``netlist_gen.generate_netlist``.
    """
    from openhac.circuit import _legacy_skidl_enabled
    from openhac.compiler.netlist_xml import generate_netlist as _write

    if cir is None and _legacy_skidl_enabled():
        get_default_circuit().generate_netlist(netlist_path)  # SKiDL's own netlister
        return
    _write(cir if cir is not None else _elaborate_default(), netlist_path)


def _accepts_cir(fn) -> bool:
    """Monkeypatched stand-ins may take only the path."""
    import inspect

    try:
        return len(inspect.signature(fn).parameters) >= 2
    except (TypeError, ValueError):
        return True


def _elaborate_default():
    from openhac.compiler.elaborator import elaborate

    return elaborate(get_default_circuit())


def generate_logic_and_bom(
    netlist_path: str,
    *,
    bom_path: str | None = None,
    bom_profile: str | None = None,
    cir=None,
):
    """Write the netlist and optional BOM CSV, both from one elaborated :class:`CircuitIR`.

    Pass the pipeline's *cir* so ERC, netlist, BOM and the PCB parity gate all read the
    same frozen graph; when omitted the active circuit is elaborated here.
    """
    if cir is None:
        cir = _elaborate_default()
    logger.info("Compiling Netlist → %s", netlist_path)
    if _accepts_cir(generate_netlist):
        generate_netlist(netlist_path, cir)
    else:
        generate_netlist(netlist_path)
    logger.info("Generated %s", netlist_path)

    if bom_path is None:
        return

    fieldnames = bom_fieldnames_for_profile(bom_profile)
    if bom_profile and str(bom_profile).strip().lower() in ("prod", "production", "cm"):
        logger.info(
            "LIB-004: BOM profile %r → omitting columns %s",
            bom_profile,
            sorted(BOM_PROFILE_PROD_OMITTED_COLUMNS),
        )
    logger.info("Exporting BOM to %s...", bom_path)
    with open(bom_path, "w", newline="", encoding="utf-8") as csvfile:
        writer = csv.DictWriter(csvfile, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        # physical_components() drops schematic-only symbols (PWR_FLAG): nothing to buy or place.
        nodes = sorted(cir.physical_components().values(), key=lambda c: natural_key(c.refdes))
        for node in nodes:
            ref = node.refdes
            fp = node.footprint
            val = node.value
            fields = dict(node.attributes or {})
            
            # Component type detection
            comp_type = "Unknown"
            if ref.startswith('R'):
                comp_type = "Resistor"
            elif ref.startswith('C'):
                comp_type = "Capacitor"
            elif ref.startswith('L'):
                comp_type = "Inductor"
            elif ref.startswith('D'):
                comp_type = "Diode"
            elif ref.startswith('Q'):
                comp_type = "Transistor"
            elif ref.startswith('U'):
                comp_type = "IC"
            elif ref.startswith('Y'):
                comp_type = "Crystal"
            elif ref.startswith('J') or ref.startswith('P'):
                comp_type = "Connector"
            elif ref.startswith('LED'):
                comp_type = "LED"
            elif ref.startswith('F'):
                comp_type = "Fuse"
            elif ref.startswith('SW'):
                comp_type = "Switch"
            elif ref.startswith('TP'):
                comp_type = "TestPoint"
            
            # DNP: explicit field wins (VAR-001); test points / value substring remain.
            dnp = "No"
            if node.dnp:  # explicit DNP field or mark_part_dnp (VAR-001)
                dnp = "Yes"
            elif comp_type in ("TestPoint",) or "DNP" in str(val).upper():
                dnp = "Yes"
            
            # Placement notes based on component type
            placement_notes = ""
            if comp_type == "IC":
                placement_notes = "Pin 1 marking required"
            elif comp_type == "Polarized Capacitor" or "electrolytic" in fp.lower():
                placement_notes = "Polarity marking required"
            elif comp_type == "LED":
                placement_notes = "Cathode marking required"
            elif comp_type == "Diode":
                placement_notes = "Cathode band marking required"
            
            # Assembly orientation
            orientation = "0°"  # Default, would be overridden by placement data
            if fields.get("OpenHaC_Rotation_Deg"):
                orientation = f"{fields.get('OpenHaC_Rotation_Deg')}°"

            # FAB-066: Lifecycle / RoHS when present on part fields (catalog or stamped).
            lifecycle = str(
                fields.get("Lifecycle")
                or fields.get("lifecycle_status")
                or fields.get("Lifecycle_Status")
                or ""
            ).strip()
            rohs = str(fields.get("RoHS") or fields.get("rohs") or "").strip()
            if not rohs:
                compliance = str(
                    fields.get("compliance_flags") or fields.get("Compliance_Flags") or ""
                ).strip()
                if compliance:
                    # Prefer an explicit RoHS token from comma-separated compliance flags.
                    tokens = [t.strip() for t in compliance.replace(";", ",").split(",") if t.strip()]
                    for t in tokens:
                        if t.lower() == "rohs" or t.lower().startswith("rohs"):
                            rohs = t
                            break

            full = {
                "Reference": ref,
                "Value": val,
                "Manufacturer": fields.get("Manufacturer", ""),
                "MPN": fields.get("MPN", ""),
                "Supplier_SKU": fields.get("Supplier_SKU", ""),
                "Alternate_SKUs": fields.get("Alternate_SKUs", ""),
                "Alternate_Notes": fields.get("Alternate_Notes", ""),
                "Alternate_Group_ID": fields.get("Alternate_Group_ID", ""),
                "Alternate_Count": fields.get("Alternate_Count", ""),
                "Ranked_Offers": fields.get("Ranked_Offers", ""),
                "Primary_Offer": fields.get("Primary_Offer", ""),
                "Secondary_Offer": fields.get("Secondary_Offer", ""),
                "Offer_Count": fields.get("Offer_Count", ""),
                "OpenHaC_JIT_Confidence": fields.get("OpenHaC_JIT_Confidence", ""),
                "OpenHaC_JIT_Score": fields.get("OpenHaC_JIT_Score", ""),
                "Mouser_SKU": fields.get("Mouser_SKU", ""),
                "DigiKey_SKU": fields.get("DigiKey_SKU", ""),
                "JLC_Class": fields.get("JLC_Class", ""),
                "OpenHaC_Watermark": fields.get("OpenHaC_WATERMARK", ""),
                "Footprint": fp,
                "Placement_Notes": placement_notes,
                "Assembly_Orientation": orientation,
                "DNP": dnp,
                "Component_Type": comp_type,
                "Voltage_Rating": fields.get("Voltage_Rating", ""),
                "Tolerance": fields.get("Tolerance", ""),
                "Lifecycle": lifecycle,
                "RoHS": rohs,
            }
            writer.writerow({k: full[k] for k in fieldnames})

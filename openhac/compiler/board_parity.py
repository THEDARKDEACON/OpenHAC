"""Netlist -> PCB completeness check.

The compile used to report success whenever the pipeline finished, even when the
``.kicad_pcb`` held a fraction of the parts in the netlist (footprints that did not
resolve were skipped in handoff mode). KiCad's own DRC cannot catch that: a part that
is absent from the board has no unconnected pads to report.

This module compares the physical parts of the elaborated :class:`CircuitIR` with the
footprints actually present in the written ``.kicad_pcb``.
"""

from __future__ import annotations

import re
from pathlib import Path

from openhac.ir.circuit_ir import CircuitIR
from openhac.util.sort_keys import natural_key

# KiCad 6+: (footprint "Lib:Name" ... (property "Reference" "R1" ...)
_PROPERTY_REF_RE = re.compile(r'\(property\s+"Reference"\s+"([^"]+)"')
# KiCad 5 legacy: (fp_text reference R1 ...)
_FP_TEXT_REF_RE = re.compile(r'\(fp_text\s+reference\s+"?([^"\s)]+)"?')


def pcb_footprint_refs(pcb_path: str | Path) -> set[str]:
    """Reference designators of every footprint in a ``.kicad_pcb`` file."""
    text = Path(pcb_path).read_text(encoding="utf-8", errors="replace")
    return set(_PROPERTY_REF_RE.findall(text)) | set(_FP_TEXT_REF_RE.findall(text))


def expected_pcb_refs(cir: CircuitIR) -> set[str]:
    """Parts that must appear on the PCB: physical (not virtual) and not DNP.

    DNP parts are excluded because placement deliberately leaves them off the board.
    """
    return {ref for ref, comp in cir.physical_components().items() if not comp.dnp}


def pcb_parity(cir: CircuitIR, pcb_path: str | Path) -> dict:
    """Return ``{"expected", "placed", "missing"}`` for *pcb_path* against *cir*."""
    expected = expected_pcb_refs(cir)
    present = pcb_footprint_refs(pcb_path)
    missing = sorted(expected - present, key=natural_key)
    return {
        "expected": len(expected),
        "placed": len(expected & present),
        "missing": missing,
        "missing_detail": {
            ref: f"{cir.components[ref].value}  footprint={cir.components[ref].footprint or '(none)'}"
            for ref in missing
        },
    }


def describe_missing(parity: dict) -> str:
    """Human-readable summary of the parts missing from the PCB."""
    missing = list(parity.get("missing") or [])
    detail = dict(parity.get("missing_detail") or {})
    lines = [f"PCB is missing {len(missing)} of {parity.get('expected', '?')} netlist parts:"]
    for ref in missing:
        lines.append(f"  - {ref}  {detail[ref]}" if ref in detail else f"  - {ref}")
    return "\n".join(lines)

"""Footprint size from the KiCad library file itself (no pcbnew needed).

Placement used to estimate a module's area from substrings of footprint names ("0402" →
4 mm², "QFN" → 100 mm², "CONN" → 150 mm²). The courtyard (``F.CrtYd`` / ``B.CrtYd``) in
the ``.kicad_mod`` file is the authoritative keep-out outline; when a footprint has no
courtyard, the pad extents are used.
"""

from __future__ import annotations

import logging
import re
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger("openhac.footprint_geometry")

_XY = re.compile(r"\((?:xy|start|end|center|mid)\s+(-?[\d.]+)\s+(-?[\d.]+)\)")
_PAD = re.compile(r"\(pad\s+\S+\s+\S+\s+\S+\s+\(at\s+(-?[\d.]+)\s+(-?[\d.]+)(?:\s+-?[\d.]+)?\)\s+\(size\s+([\d.]+)\s+([\d.]+)\)")


def _blocks_on_layer(text: str, layer_pattern: str) -> list[str]:
    """Top-level ``(fp_* ...)`` graphic blocks on a layer (balanced-paren scan)."""
    out = []
    for m in re.finditer(r"\((fp_line|fp_rect|fp_poly|fp_circle|fp_arc)\b", text):
        depth, i = 0, m.start()
        while i < len(text):
            if text[i] == "(":
                depth += 1
            elif text[i] == ")":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        block = text[m.start(): i + 1]
        if re.search(rf'\(layer\s+"?{layer_pattern}"?\)', block):
            out.append(block)
    return out


def size_from_kicad_mod_text(text: str) -> tuple[float, float] | None:
    """(width, height) in mm from courtyard graphics, else from pad extents."""
    pts: list[tuple[float, float]] = []
    for block in _blocks_on_layer(text, r"[FB]\.CrtYd"):
        pts.extend((float(x), float(y)) for x, y in _XY.findall(block))
    if not pts:
        for x, y, w, h in _PAD.findall(text):
            cx, cy, hw, hh = float(x), float(y), float(w) / 2, float(h) / 2
            pts.extend([(cx - hw, cy - hh), (cx + hw, cy + hh)])
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return (max(xs) - min(xs), max(ys) - min(ys))


@lru_cache(maxsize=4096)
def footprint_size_mm(footprint_id: str) -> tuple[float, float] | None:
    """Size of ``Library:Name`` from the installed KiCad library, or None if not found."""
    if not footprint_id or ":" not in footprint_id:
        return None
    lib, name = footprint_id.split(":", 1)
    from openhac.compiler.pcb_placement import resolve_pretty_directory

    pretty = resolve_pretty_directory(lib)
    if not pretty:
        return None
    path = Path(pretty) / f"{name}.kicad_mod"
    if not path.is_file():
        return None
    try:
        return size_from_kicad_mod_text(path.read_text(encoding="utf-8", errors="replace"))
    except OSError as e:
        logger.warning("Could not read %s: %s", path, e)
        return None

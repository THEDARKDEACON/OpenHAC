"""Track width and clearance that can actually reach fine-pitch pads.

A net class sized for ordinary parts (0.25 mm track, 0.2 mm clearance, plus the router's
clearance margin) cannot connect to a 0.4 mm-pitch QFN: the pads are ~0.2 mm wide with a
0.2 mm gap, so a 0.25 mm track entering one pad comes 0.175 mm from its neighbour, inside the
clearance. FreeRouting then leaves most of the chip unrouted (the RP2040 board: ~60 nets).

This module reads the pad geometry of every footprint in the design, finds those whose pad
spacing the default rules cannot escape, and returns the widest track and largest clearance
that can, never below the target fab's minimums (or the strictest bundled fab's when no
``fab_profile`` is set). Nets touching those footprints get that class.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from openhac.util.sexpr import child, children, parse, xy

logger = logging.getLogger("openhac.fine_pitch")

_ROUTER_MARGIN_MM = 0.01  # autoroute_cli adds this to every DSN clearance


@dataclass
class FinePitchRules:
    track_mm: float
    clearance_mm: float
    footprints: dict[str, float] = field(default_factory=dict)  # footprint -> min pad gap
    nets: set[str] = field(default_factory=set)


def _pads(mod_path: Path) -> list[tuple[float, float, float, float]]:
    """(x, y, w, h) of copper pads in a .kicad_mod, sizes swapped for 90/270 pad rotation."""
    root = parse(mod_path.read_text(encoding="utf-8", errors="replace"))
    out = []
    for pad in children(root, "pad"):
        kind = str(pad[2]) if len(pad) > 2 else ""
        if kind not in ("smd", "thru_hole"):
            continue
        at, size = child(pad, "at"), child(pad, "size")
        if at is None or size is None:
            continue
        x, y = xy(at)[:2]
        rot = float(at[3]) if len(at) > 3 else 0.0
        w, h = float(size[1]), float(size[2]) if len(size) > 2 else float(size[1])
        if int(round(rot)) % 180 == 90:
            w, h = h, w
        out.append((x, y, w, h))
    return out


def pad_spacing(mod_path: Path) -> tuple[float, float] | None:
    """(smallest gap between neighbouring pads, smallest distance from a pad centre to its
    neighbour's edge) along pad rows and columns, or None for fewer than two pads."""
    pads = _pads(mod_path)
    gap = reach = math.inf
    for i, (xi, yi, wi, hi) in enumerate(pads):
        for xj, yj, wj, hj in pads[i + 1:]:
            if abs(yi - yj) < 0.01 and abs(xi - xj) > 0.01:  # same row
                d, g = abs(xi - xj), abs(xi - xj) - (wi + wj) / 2
                ext = (d - wj / 2, d - wi / 2)
            elif abs(xi - xj) < 0.01 and abs(yi - yj) > 0.01:  # same column
                d, g = abs(yi - yj), abs(yi - yj) - (hi + hj) / 2
                ext = (d - hj / 2, d - hi / 2)
            else:
                continue
            if g <= 0.01:  # overlapping / stacked pads (shield tabs) are one pad
                continue
            gap = min(gap, g)
            reach = min(reach, *ext)
    if math.isinf(gap):
        return None
    return gap, reach


def fab_minimums(board: Any) -> tuple[float, float]:
    """(min track, min clearance) of the target fab, or the strictest bundled fab."""
    from openhac.compiler.rule_check import _load_fab_profile_data

    def mins(d: dict) -> tuple[float, float]:
        return float(d.get("min_trace_width_mm") or 0.15), float(d.get("min_trace_clearance_mm") or 0.15)

    prof = getattr(board, "fab_profile", None) if board is not None else None
    if prof:
        return mins(_load_fab_profile_data(str(prof)))
    from importlib.resources import files

    vals = [mins(_load_fab_profile_data(p.name[:-5]))
            for p in files("openhac.fab_profiles").iterdir() if p.name.endswith(".json")]
    return (max(v[0] for v in vals), max(v[1] for v in vals)) if vals else (0.15, 0.15)


def _round_down(v: float, step: float = 0.005) -> float:
    return math.floor(v / step + 1e-9) * step


def fine_pitch_rules(board: Any, *, default_track: float, default_clearance: float) -> FinePitchRules | None:
    """Rules for nets on footprints the defaults cannot escape, or None when all can."""
    from openhac.compiler.pcb_placement import circuit_parts_from_board, parse_footprint_id, resolve_pretty_directory
    from openhac.schematic.util import is_nc_net, iter_pins, net_name

    min_track, min_clear = fab_minimums(board)
    min_track, min_clear = math.ceil(min_track / 0.005 - 1e-9) * 0.005, math.ceil(min_clear / 0.005 - 1e-9) * 0.005
    spacing: dict[str, tuple[float, float] | None] = {}
    fine_parts: list[Any] = []
    gap_min = reach_min = math.inf
    for part in circuit_parts_from_board(board):
        fpid = parse_footprint_id(getattr(part, "footprint", None))
        if fpid is None:
            continue
        key = f"{fpid[0]}:{fpid[1]}"
        if key not in spacing:
            pretty = resolve_pretty_directory(fpid[0])
            path = Path(pretty) / f"{fpid[1]}.kicad_mod" if pretty else None
            spacing[key] = pad_spacing(path) if path is not None and path.is_file() else None
        sp = spacing[key]
        if sp is None:
            continue
        gap, reach = sp
        # A track leaving a pad must clear the neighbouring pad (FreeRouting tolerates the
        # pads' own spacing; it is the escape that fails).
        if reach < default_track / 2 + default_clearance + _ROUTER_MARGIN_MM:
            fine_parts.append(part)
            gap_min, reach_min = min(gap_min, gap), min(reach_min, reach)
    if not fine_parts:
        return None
    # Keep the default clearance and narrow the track; give up clearance only when even a
    # fab-minimum track cannot escape.
    clearance = default_clearance
    if reach_min - min_track / 2 - _ROUTER_MARGIN_MM < default_clearance:
        clearance = max(min_clear, _round_down(reach_min - min_track / 2 - _ROUTER_MARGIN_MM - 0.005))
    track = _round_down(min(default_track, 2 * (reach_min - clearance - _ROUTER_MARGIN_MM) - 0.005))
    if track < min_track:
        logger.warning(
            "Fine pitch: pads %.3f mm apart cannot be escaped at the fab minimum track %.3f mm / "
            "clearance %.3f mm; using the minimums (expect unrouted pins or a finer fab).",
            gap_min, min_track, min_clear,
        )
        track = min_track
    rules = FinePitchRules(round(track, 3), round(clearance, 3),
                           {k: round(v[0], 3) for k, v in spacing.items() if v and v[0] == v[0]})
    fine_keys = set()
    for part in fine_parts:
        fpid = parse_footprint_id(getattr(part, "footprint", None))
        if fpid:
            fine_keys.add(f"{fpid[0]}:{fpid[1]}")
        for pin in iter_pins(part):
            n = getattr(pin, "net", None)
            if n is not None and not is_nc_net(n) and net_name(n):
                rules.nets.add(net_name(n))
    rules.footprints = {k: v for k, v in rules.footprints.items() if k in fine_keys}
    logger.info("Fine pitch (%s): %d nets get track %.3f mm / clearance %.3f mm",
                ", ".join(sorted(fine_keys)), len(rules.nets), rules.track_mm, rules.clearance_mm)
    return rules

"""Footprint holes below the fab's minimum: enlarge them where that is safe, report the rest.

Library footprints can carry plated holes a board house cannot drill. KiCad's
ESP32-C3-WROOM-02 has nine 0.2 mm thermal vias in its exposed GND pad, below every bundled fab
profile (0.30-0.35 mm), so every board using the module failed all fab checks while routing
cleanly. A designer fixes the footprint: the vias get the fab's drill and a ring around it.

For each plated hole smaller than the fab floor (:func:`openhac.compiler.pcb_physics.fab_via_floor`):

* the new drill is the floor drill and the copper grows to drill + 2 x ring when smaller;
* the change is made only if the enlarged copper stays inside a same-numbered SMD pad of the same
  footprint (a thermal via in its exposed pad) or keeps the clearance to every pad of another
  number in that footprint;
* anything else is left as it is and reported, so the fab check still fails with the reason.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger("openhac.fab_holes")

Rect = tuple[float, float, float, float]


@dataclass(frozen=True)
class Hole:
    ref: str
    num: str
    x: float
    y: float
    drill: float
    size: float  # copper diameter (round pads) or smaller side


@dataclass(frozen=True)
class PadArea:
    ref: str
    num: str
    smd: bool
    rect: Rect


@dataclass(frozen=True)
class HoleFix:
    hole: Hole
    drill: float
    size: float
    ok: bool
    reason: str = ""


def _inside(x: float, y: float, r: float, rect: Rect) -> bool:
    return rect[0] <= x - r and x + r <= rect[2] and rect[1] <= y - r and y + r <= rect[3]


def _dist(x: float, y: float, rect: Rect) -> float:
    dx = max(rect[0] - x, 0.0, x - rect[2])
    dy = max(rect[1] - y, 0.0, y - rect[3])
    return math.hypot(dx, dy)


def plan_hole_fixes(holes: list[Hole], pads: list[PadArea], *, min_drill: float, ring: float,
                    clearance: float = 0.2) -> list[HoleFix]:
    out: list[HoleFix] = []
    for h in holes:
        if h.drill >= min_drill - 1e-6:
            continue
        size = round(max(h.size, min_drill + 2 * ring), 4)
        r = size / 2
        own = [p for p in pads if p.ref == h.ref and p.num == h.num and p.smd]
        others = [p for p in pads if p.ref == h.ref and p.num != h.num]
        if any(_inside(h.x, h.y, r, p.rect) for p in own):
            out.append(HoleFix(h, min_drill, size, True, "inside its own exposed pad"))
        elif all(_dist(h.x, h.y, p.rect) >= r + clearance for p in others):
            out.append(HoleFix(h, min_drill, size, True, "clear of other pads"))
        else:
            out.append(HoleFix(h, h.drill, h.size, False,
                               f"enlarging to {min_drill:g} mm would crowd another pad"))
    return out


def fit_footprint_holes(pcb: Any, pcbnew: Any, board: Any) -> list[HoleFix]:
    """Apply :func:`plan_hole_fixes` to *pcb* with the board's fab floor."""
    from openhac.compiler.pcb_physics import fab_via_floor

    min_drill, ring = fab_via_floor(board)
    mm = pcbnew.ToMM
    holes: list[Hole] = []
    pads: list[PadArea] = []
    objs: dict[tuple[str, str, float, float], Any] = {}
    pth = int(getattr(pcbnew, "PAD_ATTRIB_PTH", 0))
    smd_attr = int(getattr(pcbnew, "PAD_ATTRIB_SMD", 1))
    for fp in pcb.GetFootprints():
        ref = str(fp.GetReference())
        for pad in fp.Pads():
            num = str(pad.GetNumber())
            bb = pad.GetBoundingBox()
            pads.append(PadArea(ref, num, int(pad.GetAttribute()) == smd_attr,
                                (mm(bb.GetLeft()), mm(bb.GetTop()), mm(bb.GetRight()), mm(bb.GetBottom()))))
            if int(pad.GetAttribute()) != pth:
                continue
            d = pad.GetDrillSize()
            drill = mm(min(d.x, d.y))
            if drill <= 0:
                continue
            s = pad.GetSize()
            pos = pad.GetPosition()
            h = Hole(ref, num, mm(pos.x), mm(pos.y), drill, mm(min(s.x, s.y)))
            holes.append(h)
            objs[(ref, num, h.x, h.y)] = pad
    fixes = plan_hole_fixes(holes, pads, min_drill=min_drill, ring=ring)
    for f in fixes:
        if not f.ok:
            continue
        pad = objs[(f.hole.ref, f.hole.num, f.hole.x, f.hole.y)]
        d = int(pcbnew.FromMM(f.drill))
        s = int(pcbnew.FromMM(f.size))
        pad.SetDrillSize(pcbnew.VECTOR2I(d, d))
        pad.SetSize(pcbnew.VECTOR2I(s, s))
    done = [f for f in fixes if f.ok]
    left = [f for f in fixes if not f.ok]
    if done:
        refs = sorted({f.hole.ref for f in done})
        logger.info("Fab holes: %d plated hole(s) below %.2f mm enlarged in %s (%s)", len(done), min_drill,
                    ", ".join(refs), done[0].reason)
    for f in left:
        logger.warning("Fab holes: %s pad %s keeps a %.2f mm hole: %s", f.hole.ref, f.hole.num, f.hole.drill, f.reason)
    return fixes


__all__ = ["Hole", "HoleFix", "PadArea", "fit_footprint_holes", "plan_hole_fixes"]

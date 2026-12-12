"""Plane fanout: a via from every surface-mount pad of a plane net down to its plane.

On a board with inner GND / supply planes, those nets are connected by the planes, but only
once each surface-mount pad has a via down to them. FreeRouting 2.2 has no fanout pass, so it
either routed the whole net as traces (planes deferred) or left the pads unconnected (planes
present): on the 4-layer RP2040 trial 52 of 63 unconnected items were GND / 3V3 pads
(ADR 0001). This pass places those vias deterministically before routing (L4-RTE-003 /
L4-RTE-011), the first step of the hybrid flow: locked copper first, FreeRouting for the rest.

For each SMD pad on a plane net, in reference / pad order:

* a centred pad (QFN / DFN exposed pad) gets its via in the pad;
* any other pad gets a via outward from its part along the pin's axis, as close as the
  clearances allow, then small sideways offsets, then the other directions;
* a candidate must clear every other-net pad and every earlier via by the clearance, the
  stub from the pad must clear other-net pads, and the via must lie inside the outline.

A pad with no legal spot is left to the router and counted. Placed vias and stubs are locked.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from openhac.compiler.length_tune import _pt_seg, _seg_seg

logger = logging.getLogger("openhac.plane_fanout")

Rect = tuple[float, float, float, float]


@dataclass(frozen=True)
class PadGeo:
    ref: str
    num: str
    net: str
    x: float
    y: float
    rect: Rect  # copper bounding box, board mm
    smd: bool
    fp_x: float
    fp_y: float


@dataclass(frozen=True)
class Fanout:
    pad: PadGeo
    via: tuple[float, float]


def _rect_dist(px: float, py: float, r: Rect) -> float:
    dx = max(r[0] - px, 0.0, px - r[2])
    dy = max(r[1] - py, 0.0, py - r[3])
    return math.hypot(dx, dy)


def _grow(r: Rect, by: float) -> Rect:
    return (r[0] - by, r[1] - by, r[2] + by, r[3] + by)


def _is_center_pad(p: PadGeo) -> bool:
    w, h = p.rect[2] - p.rect[0], p.rect[3] - p.rect[1]
    return math.hypot(p.x - p.fp_x, p.y - p.fp_y) < 0.5 and min(w, h) >= 1.5


def _directions(p: PadGeo) -> list[tuple[float, float]]:
    """Outward along the pin's axis first, then the other three axis directions."""
    vx, vy = p.x - p.fp_x, p.y - p.fp_y
    if abs(vx) >= abs(vy):
        first = (1.0 if vx >= 0 else -1.0, 0.0)
    else:
        first = (0.0, 1.0 if vy >= 0 else -1.0)
    rest = [d for d in ((1.0, 0.0), (-1.0, 0.0), (0.0, 1.0), (0.0, -1.0)) if d != first]
    # Prefer the two perpendicular directions over going back under the part.
    rest.sort(key=lambda d: d == (-first[0], -first[1]))
    return [first, *rest]


def plan_fanout(
    pads: list[PadGeo],
    plane_nets: set[str],
    *,
    via_d: float,
    clearance: float,
    track_w: float,
    outline: Rect | None = None,
    step: float = 0.25,
    reach: float = 2.0,
    kept_out: Callable[[PadGeo, tuple[float, float]], bool] | None = None,
) -> tuple[list[Fanout], list[PadGeo]]:
    """Via spots for the SMD pads of *plane_nets*. Returns ``(placed, left_to_router)``.

    *kept_out* says whether a pad's via at a spot, or the stub to it, enters a keep-out area."""
    r = via_d / 2
    vias: list[tuple[float, float]] = []
    placed: list[Fanout] = []
    left: list[PadGeo] = []

    def legal(p: PadGeo, vx: float, vy: float, *, in_pad: bool) -> bool:
        if outline is not None and not (outline[0] + r <= vx <= outline[2] - r and outline[1] + r <= vy <= outline[3] - r):
            return False
        for q in pads:
            if q.net == p.net:
                continue
            if _rect_dist(vx, vy, q.rect) < r + clearance:
                return False
        if any(math.hypot(vx - ax, vy - ay) < via_d + clearance for ax, ay in vias):
            return False
        # And every other net's earlier via and stub (a GND stub once passed a 3V3 fan-out via
        # at 0.025 mm: only vias were compared with vias).
        me, at = (p.x, p.y), (vx, vy)
        for f in placed:
            if f.pad.net == p.net:
                continue
            a = (f.pad.x, f.pad.y)
            if _pt_seg(at, a, f.via) < r + track_w / 2 + clearance or (not in_pad and (
                    _pt_seg(f.via, me, at) < r + track_w / 2 + clearance
                    or _seg_seg(me, at, a, f.via) < track_w + clearance)):
                return False
        if kept_out is not None and kept_out(p, at):
            return False
        if in_pad:
            return True
        # Stub from the pad centre to the via: sample it against other-net copper.
        n = max(2, int(math.hypot(vx - p.x, vy - p.y) / 0.1))
        for i in range(n + 1):
            sx, sy = p.x + (vx - p.x) * i / n, p.y + (vy - p.y) * i / n
            for q in pads:
                if q.net != p.net and _rect_dist(sx, sy, q.rect) < track_w / 2 + clearance:
                    return False
        return True

    for p in sorted((q for q in pads if q.smd and q.net in plane_nets), key=lambda q: (q.ref, q.num)):
        spot = None
        if _is_center_pad(p) and legal(p, p.x, p.y, in_pad=True):
            spot = (p.x, p.y)
        else:
            for dx, dy in _directions(p):
                half = (p.rect[2] - p.rect[0]) / 2 if dx else (p.rect[3] - p.rect[1]) / 2
                base = half + r + clearance
                k = 0
                while spot is None and base + k * step <= half + reach:
                    d = base + k * step
                    for lat in (0.0, 0.5, -0.5, 1.0, -1.0):
                        vx = p.x + dx * d + (-dy) * lat
                        vy = p.y + dy * d + dx * lat
                        if legal(p, vx, vy, in_pad=False):
                            spot = (vx, vy)
                            break
                    k += 1
                if spot is not None:
                    break
        if spot is None:
            left.append(p)
        else:
            vias.append(spot)
            placed.append(Fanout(p, spot))
    return placed, left


# -- pcbnew -------------------------------------------------------------------------------


def plane_nets_of(board: Any) -> set[str]:
    """Nets with a copper pour declared on an inner layer."""
    from openhac.compiler.pcb_postprocess import is_inner_copper

    return {
        str(rec.get("net") or "")
        for rec in list(getattr(board, "_copper_pour_intents", None) or [])
        if rec.get("net") and is_inner_copper(str(rec.get("layer") or "F.Cu"))
    }


def _keep_out_test(pcb: Any, pcbnew: Any, *, via_d: float, track_w: float,
                   pad_layer: Callable[[PadGeo], int]) -> Callable[[PadGeo, tuple[float, float]], bool]:
    """``kept_out`` for :func:`plan_fanout` from the keep-outs of the board and its footprints
    (a radio module's antenna area), tested with KiCad's own geometry."""
    zones = [z for z in pcb.Zones() if z.GetIsRuleArea()]
    zones += [z for fp in pcb.GetFootprints() for z in fp.Zones() if z.GetIsRuleArea()]
    no_vias = [z for z in zones if z.GetDoNotAllowVias()]  # a through via meets every layer
    no_tracks = [z for z in zones if z.GetDoNotAllowTracks()]
    via_r, half = int(pcbnew.FromMM(via_d / 2)), int(pcbnew.FromMM(track_w / 2))

    def vec(x: float, y: float) -> Any:
        return pcbnew.VECTOR2I(int(pcbnew.FromMM(x)), int(pcbnew.FromMM(y)))

    def kept_out(p: PadGeo, at: tuple[float, float]) -> bool:
        if any(z.Outline().Collide(vec(*at), via_r) for z in no_vias):
            return True
        stub = pcbnew.SEG(vec(p.x, p.y), vec(*at))
        return any(z.IsOnLayer(pad_layer(p)) and z.Outline().Collide(stub, half) for z in no_tracks)

    return kept_out


def apply_plane_fanout(pcb: Any, pcbnew: Any, board: Any, *, clearance: float = 0.2) -> tuple[int, int]:
    """Place and lock fanout vias on *pcb*. Returns ``(placed, left_to_router)``."""
    nets = plane_nets_of(board)
    if not nets:
        return 0, 0
    mm = pcbnew.ToMM
    pads: list[PadGeo] = []
    pad_objs: dict[tuple[str, str], Any] = {}
    for fp in pcb.GetFootprints():
        fpos = fp.GetPosition()
        ref = str(fp.GetReference())
        for pad in fp.Pads():
            bb = pad.GetBoundingBox()
            smd = int(pad.GetAttribute()) == int(getattr(pcbnew, "PAD_ATTRIB_SMD", 1))
            g = PadGeo(ref, str(pad.GetNumber()), str(pad.GetNetname()), mm(pad.GetPosition().x),
                       mm(pad.GetPosition().y), (mm(bb.GetLeft()), mm(bb.GetTop()), mm(bb.GetRight()), mm(bb.GetBottom())),
                       smd, mm(fpos.x), mm(fpos.y))
            pads.append(g)
            pad_objs[(g.ref, g.num)] = pad
    from openhac.compiler.graphic_copper import graphic_rects

    # Net-tie bars and other copper graphics: obstacles to every net, never fanned out.
    pads += [PadGeo(ref, "", "", (r[0] + r[2]) / 2, (r[1] + r[3]) / 2, r, False, 0.0, 0.0)
             for ref, _lay, r in graphic_rects(pcb, clearance_mm=clearance)]
    # High-voltage pads take up the room their voltage needs, for every other net.
    from openhac.compiler.hv_checks import extra_spacing_mm

    hv = extra_spacing_mm(board, base=clearance)
    pads += [replace(g, rect=_grow(g.rect, hv[g.net]), smd=False) for g in list(pads) if g.net in hv]
    ns = pcb.GetDesignSettings().m_NetSettings
    dflt = ns.GetDefaultNetclass()
    via_d, drill = mm(dflt.GetViaDiameter()), mm(dflt.GetViaDrill())
    track_w = 0.25
    try:
        eb = pcb.GetBoardEdgesBoundingBox()
        outline: Rect | None = (mm(eb.GetLeft()) + 0.5, mm(eb.GetTop()) + 0.5, mm(eb.GetRight()) - 0.5, mm(eb.GetBottom()) - 0.5)
    except Exception:  # noqa: BLE001
        outline = None

    def pad_layer(p: PadGeo) -> int:
        return int(pcbnew.F_Cu if pad_objs[(p.ref, p.num)].IsOnLayer(pcbnew.F_Cu) else pcbnew.B_Cu)

    placed, left = plan_fanout(
        pads, nets, via_d=via_d, clearance=clearance, track_w=track_w, outline=outline,
        kept_out=_keep_out_test(pcb, pcbnew, via_d=via_d, track_w=track_w, pad_layer=pad_layer))

    def vec(x: float, y: float) -> Any:
        return pcbnew.VECTOR2I(int(pcbnew.FromMM(x)), int(pcbnew.FromMM(y)))

    for f in placed:
        pad = pad_objs[(f.pad.ref, f.pad.num)]
        code = pad.GetNetCode()
        via = pcbnew.PCB_VIA(pcb)
        via.SetNetCode(code)
        via.SetPosition(vec(*f.via))
        via.SetWidth(int(pcbnew.FromMM(via_d)))
        via.SetDrill(int(pcbnew.FromMM(drill)))
        via.SetLocked(True)
        pcb.Add(via)
        if math.hypot(f.via[0] - f.pad.x, f.via[1] - f.pad.y) > 1e-6:
            layer = pcbnew.F_Cu if pad.IsOnLayer(pcbnew.F_Cu) else pcbnew.B_Cu
            w = min(track_w, f.pad.rect[2] - f.pad.rect[0], f.pad.rect[3] - f.pad.rect[1])
            tr = pcbnew.PCB_TRACK(pcb)
            tr.SetNetCode(code)
            tr.SetLayer(layer)
            tr.SetWidth(int(pcbnew.FromMM(max(0.15, w))))
            tr.SetStart(vec(f.pad.x, f.pad.y))
            tr.SetEnd(vec(*f.via))
            tr.SetLocked(True)
            pcb.Add(tr)
    logger.info("Plane fanout: %d of %d plane-net SMD pad(s) have a via to their plane; %d left to the router%s",
                len(placed), len(placed) + len(left), len(left),
                f" ({', '.join(f'{p.ref}.{p.num}' for p in left[:8])})" if left else "")
    return len(placed), len(left)


__all__ = ["Fanout", "PadGeo", "apply_plane_fanout", "plan_fanout", "plane_nets_of"]

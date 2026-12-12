"""Copper drawn as graphics, so that no router runs tracks through it.

A footprint can carry copper that is not a pad: the bar of a net tie, a printed antenna, a
copper logo; a board can carry copper text or shapes. KiCad's Specctra export leaves all of it
out of the DSN, and OpenHaC's own passes (pair pre-router, via fanout, meander tuner) listed
pads, tracks and vias only. On the microgrid controller FreeRouting took a field input straight
across an AGND-GND net tie, tying all three nets together (ADR 0001).

``graphic_copper`` returns that copper with room made at the pads it touches. The shapes are
net-blind and a net tie's bar covers half of each of its pads, so the pads' own nets could not
reach them otherwise. Only copper within the clearance of a pad is ever cut away: other nets
are kept that far from the pad, so nothing left out can be touched.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger("openhac.graphic_copper")

Pt = tuple[float, float]
Rect = tuple[float, float, float, float]

MAX_ERROR_MM = 0.005
SLACK_MM = 0.04


@dataclass(frozen=True)
class CopperGraphic:
    ref: str  # the footprint it belongs to ("" for copper drawn on the board itself)
    layer: str
    outline: tuple[Pt, ...]  # mm, board coordinates
    holes: tuple[tuple[Pt, ...], ...] = ()


def cut_mm(pad_half_mm: float, track_mm: float, clearance_mm: float) -> float:
    """How far from a pad's centre copper must stay for a track of the pad's net to end there.

    Half the track (no wider than the pad) plus the clearance, plus slack: FreeRouting 2.1 and
    2.2 could not reach a rotated net tie's pads with 0.01 mm of slack and could with 0.04.
    Never past the pad's edge plus the clearance.
    """
    return min(min(track_mm / 2, pad_half_mm) + clearance_mm + SLACK_MM, pad_half_mm + clearance_mm)


def _copper_items(pcb: Any) -> Iterator[tuple[str, Any]]:
    for fp in pcb.GetFootprints():
        ref = str(fp.GetReference())
        for item in [*fp.GraphicalItems(), *fp.GetFields()]:
            yield ref, item
    for item in pcb.GetDrawings():
        yield "", item


def _add_shape(poly: Any, item: Any, layer: int, pcbnew: Any) -> None:
    err = int(pcbnew.FromMM(MAX_ERROR_MM))
    if hasattr(item, "TransformTextToPolySet"):
        if not hasattr(item, "IsVisible") or item.IsVisible():
            item.TransformTextToPolySet(poly, 0, err, pcbnew.ERROR_OUTSIDE)
    else:
        item.TransformShapeToPolygon(poly, layer, 0, err, pcbnew.ERROR_OUTSIDE)


def _long_axis(poly: Any) -> tuple[float, float]:
    """Unit vector along the polygon's longest edge."""
    best, axis = 0.0, (1.0, 0.0)
    for i in range(poly.OutlineCount()):
        line = poly.Outline(i)
        n = line.PointCount()
        for k in range(n):
            a, b = line.CPoint(k), line.CPoint((k + 1) % n)
            d = math.hypot(b.x - a.x, b.y - a.y)
            if d > best:
                best, axis = d, ((b.x - a.x) / d, (b.y - a.y) / d)
    return axis


def _cut_pad(poly: Any, pad: Any, layer: int, clearance_mm: float, pcbnew: Any) -> None:
    """Make room in *poly* for the pad's own tracks.

    A straight cut across the shape where the pad covers everything it removes (a net tie's
    bar), else the pad's outline grown by the clearance. Both routes leave other nets no way to
    the copper cut out. The straight cut matters: it leaves a convex piece, and FreeRouting
    failed to connect nets near the horned outline the second cut leaves round a pad.
    """
    iu, err = pcbnew.FromMM, int(pcbnew.FromMM(MAX_ERROR_MM))
    bb, net = pad.GetBoundingBox(), pad.GetNet()
    half = pcbnew.ToMM(min(bb.GetWidth(), bb.GetHeight())) / 2
    track = pcbnew.ToMM(net.GetNetClassSlow().GetTrackWidth()) if net and pad.GetNetCode() > 0 else 0.0
    grown = pcbnew.SHAPE_POLY_SET()
    pad.TransformShapeToPolygon(grown, layer, int(iu(clearance_mm)), err, pcbnew.ERROR_INSIDE)

    ux, uy = _long_axis(poly)
    c, t = pad.GetPosition(), iu(cut_mm(half, track, clearance_mm))
    box = poly.BBox()
    far = box.GetWidth() + box.GetHeight() + bb.GetWidth() + bb.GetHeight()
    band = pcbnew.SHAPE_POLY_SET()
    band.NewOutline()
    for a, h in ((-t, -far), (t, -far), (t, far), (-t, far)):
        band.Append(int(c.x + ux * a - uy * h), int(c.y + uy * a + ux * h))
    bare = pcbnew.SHAPE_POLY_SET(band)
    bare.BooleanIntersection(poly)
    bare.BooleanSubtract(grown)
    poly.BooleanSubtract(band if bare.Area() < iu(MAX_ERROR_MM) ** 2 else grown)


def _polysets(pcb: Any, clearance_mm: float) -> Iterator[tuple[str, int, Any]]:
    """(footprint ref, layer id, SHAPE_POLY_SET) of every copper graphic, cut back at the pads."""
    import pcbnew

    pads = None
    for ref, item in _copper_items(pcb):
        for layer in item.GetLayerSet().CuStack():
            poly = pcbnew.SHAPE_POLY_SET()
            _add_shape(poly, item, layer, pcbnew)
            poly.Simplify()
            if not poly.OutlineCount():
                continue
            if pads is None:
                pads = [p for fp in pcb.GetFootprints() for p in fp.Pads()]
            box = poly.BBox()
            for pad in pads:
                if pad.IsOnLayer(layer) and pad.GetBoundingBox().Intersects(box) and poly.OutlineCount():
                    touch = pcbnew.SHAPE_POLY_SET()
                    pad.TransformShapeToPolygon(touch, layer, 0, int(pcbnew.FromMM(MAX_ERROR_MM)),
                                                pcbnew.ERROR_INSIDE)
                    touch.BooleanIntersection(poly)
                    if touch.OutlineCount():
                        _cut_pad(poly, pad, layer, clearance_mm, pcbnew)
            if poly.OutlineCount():
                yield ref, int(layer), poly


def _chain(line: Any, pcbnew: Any) -> tuple[Pt, ...]:
    pts = (line.CPoint(i) for i in range(line.PointCount()))
    return tuple((pcbnew.ToMM(p.x), pcbnew.ToMM(p.y)) for p in pts)


def graphic_copper(pcb: Any, *, clearance_mm: float = 0.2) -> list[CopperGraphic]:
    """Every copper graphic on *pcb* (a pcbnew board), with room made at the pads it touches."""
    import pcbnew

    out = []
    for ref, layer, poly in _polysets(pcb, clearance_mm):
        for i in range(poly.OutlineCount()):
            holes = tuple(_chain(poly.Hole(i, h), pcbnew) for h in range(poly.HoleCount(i)))
            out.append(CopperGraphic(ref, str(pcb.GetLayerName(layer)), _chain(poly.Outline(i), pcbnew), holes))
    return out


def graphic_rects(pcb: Any, *, clearance_mm: float = 0.2, step_mm: float = 0.25) -> list[tuple[str, str, Rect]]:
    """The same copper as (ref, layer name, rectangle), for routers that know rectangles only.

    Each shape is cut into strips *step_mm* wide and every piece is boxed, so a ring or a bar
    with its pads cut out does not turn into one box over the pads."""
    import pcbnew

    mm, iu = pcbnew.ToMM, pcbnew.FromMM
    out = []
    for ref, layer, poly in _polysets(pcb, clearance_mm):
        box = poly.BBox()
        x, step = box.GetLeft(), int(iu(step_mm))
        while x < box.GetRight():
            strip = pcbnew.SHAPE_POLY_SET()
            strip.NewOutline()
            for px, py in ((x, box.GetTop() - 1), (x + step, box.GetTop() - 1),
                           (x + step, box.GetBottom() + 1), (x, box.GetBottom() + 1)):
                strip.Append(int(px), int(py))
            strip.BooleanIntersection(poly)
            for i in range(strip.OutlineCount()):
                b = strip.Outline(i).BBox()
                out.append((ref, str(pcb.GetLayerName(layer)),
                            (mm(b.GetLeft()), mm(b.GetTop()), mm(b.GetRight()), mm(b.GetBottom()))))
            x += step
    return out


__all__ = ["CopperGraphic", "cut_mm", "graphic_copper", "graphic_rects"]

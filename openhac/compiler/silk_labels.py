"""Put each reference designator where it can be read (L4-PLA-007).

The library puts ``R6`` a fixed distance from its own part, so on a dense board it lands on a
neighbour's pads (the fab clips it) or outline. KiCad reports both as warnings, and a fabrication
compile fails on them. Each label is moved to the nearest free spot beside its own part: clear of
pads, silkscreen, other labels and the board edge, and not closer to another part than to its own.
A label with no free spot moves to the fabrication layer, so it stays in the assembly drawing
without being printed over something else.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger("openhac.silk_labels")

#: Gap kept between a label and anything printed, exposed or cut (mm).
CLEARANCE_MM = 0.15
EDGE_CLEARANCE_MM = 0.3
#: Text heights tried, largest first; 0.8 mm with a 0.12 mm line is the smallest fabs print legibly.
TEXT_HEIGHTS_MM = (1.0, 0.8)
#: Label distance from the part's outline (mm), nearest first.
_OFFSETS_MM = (0.2, 0.5, 0.9, 1.4, 2.0)

Box = tuple[float, float, float, float]  # left, top, right, bottom in mm


@dataclass
class LabelResult:
    placed: int = 0
    to_fab_layer: list[str] = field(default_factory=list)
    lines_trimmed: int = 0


def _box(bb: Any, grow: float = 0.0) -> Box:
    return (bb.GetLeft() / 1e6 - grow, bb.GetTop() / 1e6 - grow, bb.GetRight() / 1e6 + grow, bb.GetBottom() / 1e6 + grow)


def boxes_overlap(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def box_gap(a: Box, b: Box) -> float:
    dx = max(a[0] - b[2], b[0] - a[2], 0.0)
    dy = max(a[1] - b[3], b[1] - a[3], 0.0)
    return float((dx * dx + dy * dy) ** 0.5)


def candidate_centres(part: Box, w: float, h: float) -> list[tuple[float, float]]:
    """Centres for a *w* x *h* label around *part*, nearest ring first: above, below, the sides,
    each slid along the edge, then the corners."""
    left, top, right, bottom = part
    cx, cy = (left + right) / 2, (top + bottom) / 2
    out: list[tuple[float, float]] = []
    for gap in _OFFSETS_MM:
        ys, xs = (top - gap - h / 2, bottom + gap + h / 2), (left - gap - w / 2, right + gap + w / 2)
        slide_x = [0.0] + [s * f * (right - left) / 2 for f in (0.5, 1.0) for s in (-1, 1)]
        slide_y = [0.0] + [s * f * (bottom - top) / 2 for f in (0.5, 1.0) for s in (-1, 1)]
        out += [(cx + dx, y) for dx in slide_x for y in ys]
        out += [(x, cy + dy) for dy in slide_y for x in xs]
        out += [(x, y) for x in xs for y in ys]
    return out


class _Obstacles:
    """Shapes a label must keep clear of on one side of the board: exact outlines, boxes first."""

    def __init__(self, pcbnew: Any):
        self.pn = pcbnew
        self.items: list[tuple[Box, Any]] = []

    def add_shape(self, item: Any, layer: int) -> None:
        poly = self.pn.SHAPE_POLY_SET()
        try:
            item.TransformShapeToPolygon(poly, layer, 0, 5000, self.pn.ERROR_OUTSIDE)
        except Exception:
            return
        if poly.OutlineCount():
            self.items.append((_box(poly.BBox()), poly))

    def hit(self, box: Box, clearance: float) -> bool:
        grown = (box[0] - clearance, box[1] - clearance, box[2] + clearance, box[3] + clearance)
        rect = None
        for b, poly in self.items:
            if not boxes_overlap(grown, b):
                continue
            if rect is None:
                rect = self._rect(grown)
            both = self.pn.SHAPE_POLY_SET(poly)
            both.BooleanIntersection(rect)
            if both.OutlineCount():
                return True
        return False

    def _rect(self, b: Box) -> Any:
        poly = self.pn.SHAPE_POLY_SET()
        poly.NewOutline()
        for x, y in ((b[0], b[1]), (b[2], b[1]), (b[2], b[3]), (b[0], b[3])):
            poly.Append(int(x * 1e6), int(y * 1e6))
        return poly


def _obstacles(pcb: Any, pcbnew: Any, *, back: bool) -> _Obstacles:
    silk = pcbnew.B_SilkS if back else pcbnew.F_SilkS
    mask = pcbnew.B_Mask if back else pcbnew.F_Mask
    copper = pcbnew.B_Cu if back else pcbnew.F_Cu
    obs = _Obstacles(pcbnew)
    for fp in pcb.GetFootprints():
        for pad in fp.Pads():
            if pad.IsOnLayer(mask) or pad.GetDrillSizeX():
                obs.add_shape(pad, copper)
                if not pad.IsOnLayer(copper):  # NPTH or aperture pad: no copper, its box still counts
                    bb = _box(pad.GetBoundingBox())
                    obs.items.append((bb, obs._rect(bb)))
        for g in fp.GraphicalItems():
            if g.GetLayer() in (silk, mask):
                obs.add_shape(g, g.GetLayer())
        for text in fp.GetFields():
            if text.GetLayer() == silk and text.IsVisible() and text.GetName() != "Reference":
                obs.add_shape(text, silk)
    for g in pcb.GetDrawings():
        if g.GetLayer() in (silk, mask):
            obs.add_shape(g, g.GetLayer())
    return obs


def _body_box(fp: Any) -> Box:
    return _box(fp.GetBoundingBox(False))


def _set(text: Any, pcbnew: Any, centre: tuple[float, float], height: float, vertical: bool) -> None:
    size = pcbnew.FromMM(height)
    text.SetTextSize(pcbnew.VECTOR2I(size, size))
    text.SetTextThickness(pcbnew.FromMM(round(height * 0.15, 3)))
    text.SetTextAngle(pcbnew.EDA_ANGLE(90.0 if vertical else 0.0, pcbnew.DEGREES_T))
    text.SetHorizJustify(pcbnew.GR_TEXT_H_ALIGN_CENTER)
    text.SetVertJustify(pcbnew.GR_TEXT_V_ALIGN_CENTER)
    text.SetPosition(pcbnew.VECTOR2I(int(centre[0] * 1e6), int(centre[1] * 1e6)))


def _text_box(text: Any, pcbnew: Any, layer: int) -> Box:
    """The printed strokes' extent: GetBoundingBox() adds line spacing above and below."""
    poly = pcbnew.SHAPE_POLY_SET()
    text.TransformShapeToPolygon(poly, layer, 0, 5000, pcbnew.ERROR_OUTSIDE)
    return _box(poly.BBox()) if poly.OutlineCount() else _box(text.GetBoundingBox())


def free_spans(length: float, blocked: Any, *, step: float = 0.05, shortest: float = 0.2) -> list[tuple[float, float]]:
    """Parts of a line from 0 to *length* where ``blocked(position)`` is false, dropping stubs."""
    n = max(1, int(round(length / step)))
    spans: list[tuple[float, float]] = []
    start: float | None = None
    for i in range(n + 1):
        at = length * i / n
        if blocked(at):
            if start is not None:
                spans.append((start, length * (i - 1) / n))
            start = None
        elif start is None:
            start = at
    if start is not None:
        spans.append((start, length))
    return [s for s in spans if s[1] - s[0] >= shortest]


def trim_outline_lines(pcb: Any, pcbnew: Any) -> int:
    """Cut a footprint's straight outline lines back from its own exposed pads.

    Some library footprints (KiCad's Bosch LGA-8) draw the body outline across a pad. A fab clips
    it there anyway; KiCad reports it, and a fabrication compile fails on the report."""
    changed = 0
    for fp in pcb.GetFootprints():
        back = fp.IsFlipped()
        silk, mask = (pcbnew.B_SilkS, pcbnew.B_Mask) if back else (pcbnew.F_SilkS, pcbnew.F_Mask)
        copper = pcbnew.B_Cu if back else pcbnew.F_Cu
        pads = _Obstacles(pcbnew)
        for pad in fp.Pads():
            if pad.IsOnLayer(mask) and pad.IsOnLayer(copper):
                pads.add_shape(pad, copper)
        for g in list(fp.GraphicalItems()):
            if g.GetLayer() != silk or not hasattr(g, "GetShape") or g.GetShape() != pcbnew.SHAPE_T_SEGMENT:
                continue
            a, b = g.GetStart(), g.GetEnd()
            ax, ay, bx, by = a.x / 1e6, a.y / 1e6, b.x / 1e6, b.y / 1e6
            length = ((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5
            half = g.GetWidth() / 2e6
            if length <= 0 or not pads.hit((min(ax, bx) - half, min(ay, by) - half, max(ax, bx) + half, max(ay, by) + half), 0.0):
                continue

            def at(t: float) -> tuple[float, float]:
                return ax + (bx - ax) * t / length, ay + (by - ay) * t / length  # noqa: B023

            def blocked(t: float) -> bool:
                x, y = at(t)  # noqa: B023
                return pads.hit((x - half, y - half, x + half, y + half), 0.1)  # noqa: B023

            spans = free_spans(length, blocked)
            if spans == [(0.0, length)]:
                continue
            changed += 1
            if not spans:
                g.SetLayer(pcbnew.B_Fab if back else pcbnew.F_Fab)
            for k, (s0, s1) in enumerate(spans):
                part = g
                if k:
                    part = pcbnew.PCB_SHAPE(fp, pcbnew.SHAPE_T_SEGMENT)
                    part.SetLayer(silk)
                    part.SetWidth(g.GetWidth())
                    fp.Add(part)
                part.SetStart(pcbnew.VECTOR2I(int(at(s0)[0] * 1e6), int(at(s0)[1] * 1e6)))
                part.SetEnd(pcbnew.VECTOR2I(int(at(s1)[0] * 1e6), int(at(s1)[1] * 1e6)))
    return changed


def place_reference_labels(pcb: Any, pcbnew: Any) -> LabelResult:
    """Move every printed reference designator to a readable, unobstructed spot."""
    res = LabelResult(lines_trimmed=trim_outline_lines(pcb, pcbnew))
    edge = _box(pcb.GetBoardEdgesBoundingBox(), -EDGE_CLEARANCE_MM)
    for back in (False, True):
        silk = pcbnew.B_SilkS if back else pcbnew.F_SilkS
        fps = [fp for fp in pcb.GetFootprints() if fp.Reference().GetLayer() == silk and fp.Reference().IsVisible()]
        if not fps:
            continue
        obs = _obstacles(pcb, pcbnew, back=back)
        bodies = {fp.GetReference(): _body_box(fp) for fp in pcb.GetFootprints() if fp.IsFlipped() == back}
        done: list[Box] = []

        def ok(box: Box, ref: str) -> bool:
            if not (box[0] >= edge[0] and box[1] >= edge[1] and box[2] <= edge[2] and box[3] <= edge[3]):
                return False
            c = CLEARANCE_MM
            if any(box_gap(box, d) < c for d in done) or obs.hit(box, c):  # noqa: B023
                return False
            own = box_gap(box, bodies[ref]) if ref in bodies else 0.0  # noqa: B023
            return all(box_gap(box, b) > own for r, b in bodies.items() if r != ref and b != bodies.get(ref))  # noqa: B023

        # Parts with the fewest free spots choose first; ties by reference, so runs repeat.
        work = []
        for fp in sorted(fps, key=lambda f: f.GetReference()):
            ref, text = fp.GetReference(), fp.Reference()
            spots = []
            for height in TEXT_HEIGHTS_MM:
                for vertical in (False, True):
                    _set(text, pcbnew, (0.0, 0.0), height, vertical)
                    b0 = _text_box(text, pcbnew, silk)
                    w, h = b0[2] - b0[0], b0[3] - b0[1]
                    ox, oy = (b0[0] + b0[2]) / 2, (b0[1] + b0[3]) / 2  # strokes are not centred on the anchor
                    for rank, (cx, cy) in enumerate(candidate_centres(_body_box(fp), w, h)):
                        box = (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)
                        if ok(box, ref):
                            spots.append((TEXT_HEIGHTS_MM.index(height), rank + (4 if vertical else 0),
                                          box, (cx - ox, cy - oy), height, vertical))
            spots.sort(key=lambda s: s[:2])
            work.append((len(spots), ref, text, spots))
        work.sort(key=lambda t: (t[0], t[1]))
        for _n, ref, text, spots in work:
            for _hi, _rank, box, anchor, height, vertical in spots:
                if any(box_gap(box, d) < CLEARANCE_MM for d in done):
                    continue
                _set(text, pcbnew, anchor, height, vertical)
                done.append(box)
                res.placed += 1
                break
            else:
                fp_box = bodies.get(ref)
                _set(text, pcbnew, ((fp_box[0] + fp_box[2]) / 2, (fp_box[1] + fp_box[3]) / 2) if fp_box else (0.0, 0.0),
                     TEXT_HEIGHTS_MM[-1], False)
                text.SetLayer(pcbnew.B_Fab if back else pcbnew.F_Fab)
                res.to_fab_layer.append(ref)
    if res.placed or res.to_fab_layer:
        logger.info("Reference labels: %d placed clear of pads and outlines%s", res.placed,
                    f"; no room for {', '.join(res.to_fab_layer)} (moved to the fabrication layer)"
                    if res.to_fab_layer else "")
    return res


__all__ = ["LabelResult", "box_gap", "boxes_overlap", "candidate_centres", "place_reference_labels"]

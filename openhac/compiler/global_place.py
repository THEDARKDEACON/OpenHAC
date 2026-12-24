"""Part-level global placement: connectivity-driven positions and rotations for every footprint.

The module floorplan places one rectangle per module and shelf-packs parts inside it. On a
real board that spreads the design out: on the RP2040 reference board the two 50 mm GPIO
headers ended up in a corner 50 mm from the MCU they connect to, on a 100 x 105 mm board
that was mostly empty copper. This pass places parts directly:

1. **Main parts**, most connected first. Each takes the position and rotation (0/90/180/270)
   that minimises the weighted half-perimeter length of its nets to parts already placed,
   plus a penalty for growing the board. Candidates slide along every side of the parts it
   connects to. Signal nets weigh 1, power rails 0.25, ground 0 (it is a plane), and very
   large nets are scaled down so one rail cannot dominate.
2. **Connectors** go on the board perimeter: long axis along the edge, pads facing inward
   (a USB mouth faces out), on the side nearest what they connect to. A module's
   ``constrain_edge`` wins over the heuristic.
3. ``constrain_distance_min`` between modules is enforced edge to edge.

**Fixed outline.** When the design declares ``Board(size_mm=...)`` the placer works in board
coordinates inside that outline: every part stays within it, mounting holes (and keepouts
that forbid footprints) are obstacles, edge-constrained connectors go flush on the real board
edges first, and the first main part takes the best free spot on a grid over the board
rather than the origin. A part that fits nowhere is set beside the board and reported; the
legalizer then grows the outline with a warning.

Small passives are placed here too (so every part has a sensible spot); the pin-affinity pass
then puts decoupling capacitors, crystals and series parts on the exact pins they serve.
Deterministic: every ordering is by refdes. Geometry goes through the same adapter as
:mod:`openhac.compiler.pin_affinity`, so it is testable without KiCad.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field
from typing import Any

from openhac.compiler.pin_affinity import BoardAdapter, Rect, _natural, _overlap

logger = logging.getLogger("openhac.global_place")

ROTATIONS = (0.0, 90.0, 180.0, 270.0)
EDGES = ("TOP", "BOTTOM", "LEFT", "RIGHT")


@dataclass
class PlacePlan:
    connectors: set[str] = field(default_factory=set)
    edge_of: dict[str, str] = field(default_factory=dict)  # ref -> forced edge
    power_nets: set[str] = field(default_factory=set)
    ground_nets: set[str] = field(default_factory=set)
    min_dist: list[tuple[set[str], set[str], float]] = field(default_factory=list)
    # Centre-to-centre limits between groups (constrain_distance_max), as the verifier measures.
    max_dist: list[tuple[set[str], set[str], float]] = field(default_factory=list)
    frozen: set[str] = field(default_factory=set)
    # Small parts the pin-affinity pass will put on their IC's pins, and which IC each serves.
    satellite_of: dict[str, str] = field(default_factory=dict)


@dataclass
class _Shape:
    rect: Rect  # relative to the footprint origin
    pads: list[tuple[str, float, float]]  # net, dx, dy
    body: Rect | None = None  # the part itself, where *rect* also holds room for its helpers


def _grow_pad_side(shape: _Shape, area: float) -> Rect:
    """Room for a connector's helper parts on the side its pads are. The open side must stay free
    to reach the board edge, and one with evenly spread pads may lie along any edge."""
    x0, y0, x1, y1 = shape.rect
    w, h = x1 - x0, y1 - y0
    if not shape.pads or w <= 0 or h <= 0:
        return shape.rect
    fx = (sum(p[1] for p in shape.pads) / len(shape.pads) - (x0 + x1) / 2) / w
    fy = (sum(p[2] for p in shape.pads) / len(shape.pads) - (y0 + y1) / 2) / h
    if max(abs(fx), abs(fy)) <= 0.15:
        return shape.rect
    if abs(fx) > abs(fy):
        return (x0, y0, x1 + area / h, y1) if fx > 0 else (x0 - area / h, y0, x1, y1)
    return (x0, y0, x1, y1 + area / w) if fy > 0 else (x0, y0 - area / w, x1, y1)


class GlobalPlacer:
    def __init__(self, board: BoardAdapter, plan: PlacePlan, *, gap: float = 1.0, area_weight: float = 0.6,
                 rotate: bool = True, aspect: float = 1.0, aspect_weight: float = 0.3,
                 connector_edges: tuple[str, ...] = EDGES, outline: Rect | None = None,
                 obstacles: list[Rect] | tuple[Rect, ...] = (), inset: float = 0.0, halo: float = 2.0):
        self.b, self.plan, self.gap, self.area_weight = board, plan, gap, area_weight
        # Fixed outline (board coordinates) and what may not be covered inside it.
        self.outline = outline
        self.obstacles = list(obstacles)
        self.inset = inset  # clearance from the outline for everything but edge connectors
        self.overflow: list[str] = []  # parts that fit nowhere inside the outline
        self.halo = halo  # room reserved around an IC for its satellites, x their own area
        self.enforce_max = True  # relaxed only for a part no in-limit spot exists for
        self.aspect = aspect  # target width / height of the whole placement (1 = square)
        self.aspect_weight = aspect_weight
        self.connector_edges = connector_edges
        self.rotations = ROTATIONS if rotate else (0.0,)
        self.refs = sorted(board.refs(), key=_natural)
        self.shapes: dict[str, dict[float, _Shape]] = {r: self._shapes(r) for r in self.refs}
        nets: dict[str, list[str]] = {}
        for r in self.refs:
            for net, _dx, _dy in self.shapes[r][0.0].pads:
                if net and r not in nets.setdefault(net, []):
                    nets[net].append(r)
        self.net_parts = nets
        self.weight = {n: self._net_weight(n, len(ps)) for n, ps in nets.items()}
        self.placed: dict[str, tuple[float, float, float]] = {}  # ref -> x, y, rot
        self.rects: dict[str, Rect] = {}
        self._reserve_halos()

    def _reserve_halos(self) -> None:
        """Grow each IC's footprint (for this pass only) by room for the parts that will
        attach to its pins, so a tight placement still leaves space beside the pins."""
        area: dict[str, float] = {}
        for sat, ic in self.plan.satellite_of.items():
            if sat in self.shapes and ic in self.shapes:
                r = self.shapes[sat][0.0].rect
                area[ic] = area.get(ic, 0.0) + (r[2] - r[0] + self.gap) * (r[3] - r[1] + self.gap)
        for ic, a in area.items():
            for rot, shape in self.shapes[ic].items():
                x0, y0, x1, y1 = shape.rect
                w, h = x1 - x0, y1 - y0
                k = self.halo  # packing slack: satellites do not tile perfectly around the pins
                if k <= 0:
                    continue
                if ic in self.plan.connectors:
                    self.shapes[ic][rot] = _Shape(_grow_pad_side(shape, k * a), shape.pads, shape.rect)
                    continue
                m = (-(w + h) + math.sqrt((w + h) ** 2 + 4 * k * a)) / 4
                self.shapes[ic][rot] = _Shape((x0 - m, y0 - m, x1 + m, y1 + m), shape.pads)

    # -- geometry ---------------------------------------------------------------------

    def _shapes(self, ref: str) -> dict[float, _Shape]:
        x, y, r0 = self.b.pose(ref)
        out = {}
        for rot in self.rotations:
            self.b.set_pose(ref, x, y, rot)
            rx0, ry0, rx1, ry1 = self.b.rect(ref)
            pads = [(net, px - x, py - y) for _num, net, px, py in self.b.pads(ref)]
            out[rot] = _Shape((rx0 - x, ry0 - y, rx1 - x, ry1 - y), pads)
        self.b.set_pose(ref, x, y, r0)
        return out

    def _net_weight(self, net: str, n: int) -> float:
        if n < 2 or net in self.plan.ground_nets:
            return 0.0
        base = 0.25 if net in self.plan.power_nets else 1.0
        return base * (min(1.0, 6.0 / n) if n > 6 else 1.0)

    def _bbox(self) -> Rect | None:
        if not self.rects:
            return None
        rs = list(self.rects.values())
        return (min(r[0] for r in rs), min(r[1] for r in rs), max(r[2] for r in rs), max(r[3] for r in rs))

    def _inside(self, rect: Rect, inset: float) -> bool:
        o = self.outline
        if o is None:
            return True
        e = 1e-6
        return (rect[0] >= o[0] + inset - e and rect[1] >= o[1] + inset - e
                and rect[2] <= o[2] - inset + e and rect[3] <= o[3] - inset + e)

    def _free(self, ref: str, rect: Rect, inset: float | None = None) -> bool:
        if not self._inside(rect, self.inset if inset is None else inset):
            return False
        if any(_overlap(rect, o, self.gap) for o in self.obstacles):
            return False
        if any(_overlap(rect, o, self.gap) for o in self.rects.values()):
            return False
        for mine, other, dist in self.plan.min_dist:
            if ref in mine:
                if any(_overlap(rect, self.rects[o], dist) for o in other if o in self.rects):
                    return False
            if ref in other:
                if any(_overlap(rect, self.rects[o], dist) for o in mine if o in self.rects):
                    return False
        if self.enforce_max and not self._within_max(ref, rect):
            return False
        return True

    MAX_DIST_SLACK = 0.9  # leave room for the pin-affinity pass moving a group's small parts

    def _within_max(self, ref: str, rect: Rect) -> bool:
        """The part's centre lies within the limit of the other group's placed centre."""
        cx, cy = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2
        for a, b, dist in self.plan.max_dist:
            for mine, other in ((a, b), (b, a)):
                if ref not in mine:
                    continue
                placed = [self.rects[o] for o in other if o in self.rects and o != ref]
                if not placed:
                    continue
                ox = (min(r[0] for r in placed) + max(r[2] for r in placed)) / 2
                oy = (min(r[1] for r in placed) + max(r[3] for r in placed)) / 2
                if math.hypot(cx - ox, cy - oy) > dist * self.MAX_DIST_SLACK:
                    return False
        return True

    # -- cost -------------------------------------------------------------------------

    def _net_boxes(self, exclude: str) -> dict[str, tuple[float, float, float, float]]:
        boxes: dict[str, tuple[float, float, float, float]] = {}
        for r, (x, y, rot) in self.placed.items():
            if r == exclude:
                continue
            for net, dx, dy in self.shapes[r][rot].pads:
                if not self.weight.get(net):
                    continue
                px, py = x + dx, y + dy
                b = boxes.get(net)
                boxes[net] = (px, py, px, py) if b is None else (min(b[0], px), min(b[1], py), max(b[2], px), max(b[3], py))
        return boxes

    def _cost(self, ref: str, x: float, y: float, rot: float, boxes, bbox: Rect | None) -> float:
        shape = self.shapes[ref][rot]
        cost = 0.0
        own: dict[str, tuple[float, float, float, float]] = {}
        for net, dx, dy in shape.pads:
            w = self.weight.get(net)
            if not w:
                continue
            px, py = x + dx, y + dy
            b = own.get(net)
            own[net] = (px, py, px, py) if b is None else (min(b[0], px), min(b[1], py), max(b[2], px), max(b[3], py))
        for net, (ax0, ay0, ax1, ay1) in own.items():
            b = boxes.get(net)
            if b is None:
                continue  # nothing placed on this net yet
            before = (b[2] - b[0]) + (b[3] - b[1])
            after = (max(b[2], ax1) - min(b[0], ax0)) + (max(b[3], ay1) - min(b[1], ay0))
            cost += self.weight[net] * (after - before)
        if bbox is not None:
            r = shape.rect
            nx0, ny0 = min(bbox[0], x + r[0]), min(bbox[1], y + r[1])
            nx1, ny1 = max(bbox[2], x + r[2]), max(bbox[3], y + r[3])
            grow = ((nx1 - nx0) + (ny1 - ny0)) - ((bbox[2] - bbox[0]) + (bbox[3] - bbox[1]))
            # Keep the target shape (square for a board, landscape for a drawing sheet):
            # penalise the longer side, height scaled by the target aspect, growing.
            a = self.aspect
            aspect = max(nx1 - nx0, (ny1 - ny0) * a) - max(bbox[2] - bbox[0], (bbox[3] - bbox[1]) * a)
            cost += self.area_weight * grow + self.aspect_weight * max(0.0, aspect)
        return cost

    def _commit(self, ref: str, x: float, y: float, rot: float) -> None:
        r = self.shapes[ref][rot].rect
        self.placed[ref] = (x, y, rot)
        self.rects[ref] = (x + r[0], y + r[1], x + r[2], y + r[3])

    # -- candidates -------------------------------------------------------------------

    def _neighbours(self, ref: str) -> list[str]:
        score: dict[str, float] = {}
        for net, _dx, _dy in self.shapes[ref][0.0].pads:
            w = self.weight.get(net, 0.0)
            for other in self.net_parts.get(net, []):
                if other != ref and other in self.placed:
                    score[other] = score.get(other, 0.0) + w
        return sorted(score, key=lambda r: (-score[r], _natural(r)))

    def _beside(self, ref: str, rot: float, anchor: str, steps: int = 6, extra: float = 0.0) -> list[tuple[float, float]]:
        """Origins that put *ref* against each side of *anchor* (*extra* mm beyond flush),
        sliding along it."""
        r = self.shapes[ref][rot].rect
        a = self.rects[anchor]
        g = self.gap + extra
        w, h = r[2] - r[0], r[3] - r[1]
        out = []
        span_x = [a[0] + (a[2] - a[0] - w) * k / steps for k in range(steps + 1)] + [a[0] - w / 2, a[2] - w / 2]
        span_y = [a[1] + (a[3] - a[1] - h) * k / steps for k in range(steps + 1)] + [a[1] - h / 2, a[3] - h / 2]
        for left in span_x:
            out.append((left - r[0], a[1] - g - h - r[1]))  # above
            out.append((left - r[0], a[3] + g - r[1]))  # below
        for top in span_y:
            out.append((a[0] - g - w - r[0], top - r[1]))  # left
            out.append((a[2] + g - r[0], top - r[1]))  # right
        return out

    def _grid(self, ref: str, rot: float, step: float = 1.27) -> list[tuple[float, float]]:
        """Origins on a grid over the whole outline (fixed-outline mode only)."""
        o = self.outline
        if o is None:
            return []
        r = self.shapes[ref][rot].rect
        x0, y0 = o[0] + self.inset - r[0], o[1] + self.inset - r[1]
        x1, y1 = o[2] - self.inset - r[2], o[3] - self.inset - r[3]
        if x1 < x0 or y1 < y0:
            return []
        nx, ny = int((x1 - x0) / step), int((y1 - y0) / step)
        xs = [x0 + i * step for i in range(nx + 1)] + [x1]
        ys = [y0 + j * step for j in range(ny + 1)] + [y1]
        return [(x, y) for y in ys for x in xs]

    def _centre_bias(self, ref: str, x: float, y: float, rot: float) -> float:
        """A small pull toward the middle of the outline: breaks ties on an empty board."""
        o = self.outline
        if o is None:
            return 0.0
        r = self.shapes[ref][rot].rect
        cx, cy = x + (r[0] + r[2]) / 2, y + (r[1] + r[3]) / 2
        return 0.01 * (abs(cx - (o[0] + o[2]) / 2) + abs(cy - (o[1] + o[3]) / 2))

    def _overflow_pose(self, ref: str) -> tuple[float, float, float]:
        """Beside everything (and the outline): the legalizer grows the board to take it."""
        bb = self._bbox() or (0.0, 0.0, 0.0, 0.0)
        if self.outline is not None:
            o = self.outline
            bb = (min(bb[0], o[0]), min(bb[1], o[1]), max(bb[2], o[2]), max(bb[3], o[3]))
            self.overflow.append(ref)
        rr = self.shapes[ref][0.0].rect
        x = bb[2] + self.gap - rr[0]
        saved, self.outline = self.outline, None
        try:
            while not self._free(ref, (x + rr[0], bb[1], x + rr[2], bb[1] + rr[3] - rr[1])):
                x += 2.5
        finally:
            self.outline = saved
        return (x, bb[1] - rr[1], 0.0)

    def _best(self, ref: str, rotations, candidates_for) -> tuple[float, float, float] | None:
        boxes = self._net_boxes(ref)
        bbox = self._bbox()
        best = None
        for rot in rotations:
            for x, y in candidates_for(rot):
                r = self.shapes[ref][rot].rect
                rect = (x + r[0], y + r[1], x + r[2], y + r[3])
                if not self._free(ref, rect):
                    continue
                c = self._cost(ref, x, y, rot, boxes, bbox) + self._centre_bias(ref, x, y, rot)
                key = (round(c, 6), rot, round(y, 4), round(x, 4))
                if best is None or key < best[0]:
                    best = (key, (x, y, rot))
        return best[1] if best else None

    # -- passes -----------------------------------------------------------------------

    def _connection(self, ref: str) -> float:
        return sum(self.weight.get(n, 0.0) * (len(self.net_parts.get(n, [])) - 1)
                   for n, _dx, _dy in self.shapes[ref][0.0].pads)

    def place_main(self, refs: list[str]) -> None:
        pending = [r for r in refs if r not in self.plan.frozen]
        for r in refs:
            if r in self.plan.frozen:
                x, y, rot = self.b.pose(r)
                self._commit(r, x, y, rot)
        if not self.placed and pending and self.outline is None:
            hub = min(pending, key=lambda r: (-self._connection(r), _natural(r)))
            self._commit(hub, 0.0, 0.0, self.b.pose(hub)[2])
            pending.remove(hub)
        while pending:
            def attach(r: str) -> tuple[float, float]:
                to_placed = sum(self.weight.get(n, 0.0)
                                for n, _dx, _dy in self.shapes[r][0.0].pads
                                for o in self.net_parts.get(n, []) if o != r and o in self.placed)
                rr = self.shapes[r][0.0].rect
                return (to_placed, (rr[2] - rr[0]) * (rr[3] - rr[1]))

            ref = min(pending, key=lambda r: (-attach(r)[0], -attach(r)[1], _natural(r)))
            pending.remove(ref)
            anchors = self._neighbours(ref)[:6] or sorted(self.rects, key=_natural)[:6]

            pose = None
            if self.outline is not None and not self._neighbours(ref):
                # Nothing it connects to is down yet (the first part, or an island): the
                # best spot anywhere on the board, toward the middle.
                pose = self._best(ref, self.rotations, lambda rot, ref=ref: self._grid(ref, rot))
                if pose is not None:
                    self._commit(ref, *pose)
                    continue
            # Flush against its neighbours first; further out only when that is blocked
            # (crowding, or a distance_min rule).
            for extra in (0.0, 2.5, 5.0, 10.0, 20.0, 40.0, 80.0):
                def cands(rot: float, anchors=anchors, ref=ref, extra=extra) -> list[tuple[float, float]]:
                    out = []
                    for a in anchors:
                        out += self._beside(ref, rot, a, extra=extra)
                    return out

                pose = self._best(ref, self.rotations, cands)
                if pose is not None:
                    break
            if pose is None and self.outline is not None:  # anywhere left on the board
                pose = self._best(ref, self.rotations, lambda rot, ref=ref: self._grid(ref, rot))
            if pose is None and self.plan.max_dist:
                # No spot within a distance_max limit: place it anyway; the verifier reports it.
                self.enforce_max = False
                try:
                    for extra in (0.0, 2.5, 5.0, 10.0, 20.0, 40.0, 80.0):
                        pose = self._best(ref, self.rotations, lambda rot, ref=ref, extra=extra, anchors=anchors: [
                            p for a in anchors for p in self._beside(ref, rot, a, extra=extra)])
                        if pose is not None:
                            break
                finally:
                    self.enforce_max = True
            if pose is None:  # still nothing: step right of the whole cluster until legal
                pose = self._overflow_pose(ref)
            self._commit(ref, *pose)

    def _edge_candidates(self, ref: str, rot: float, edge: str, bb: Rect, extra: float = 0.0) -> list[tuple[float, float]]:
        r = self.shapes[ref][rot].rect
        w, h = r[2] - r[0], r[3] - r[1]
        g = self.gap + extra
        out = []
        if self.outline is not None:
            # On the board edge itself (pads inward), *extra* mm in from it when blocked.
            o, step = self.outline, 1.27
            blockers = list(self.rects.values()) + self.obstacles
            if edge in ("TOP", "BOTTOM"):
                y = o[1] + extra if edge == "TOP" else o[3] - extra - h
                lo, hi = o[0], o[2] - w
                pts = [lo + i * step for i in range(int(max(0.0, hi - lo) / step) + 1)] + [hi]
                # Flush against whatever is already on the edge: packs connectors tight.
                pts += [b[2] + self.gap for b in blockers] + [b[0] - self.gap - w for b in blockers]
                return [(left - r[0], y - r[1]) for left in pts if lo - 1e-6 <= left <= hi + 1e-6]
            x = o[0] + extra if edge == "LEFT" else o[2] - extra - w
            lo, hi = o[1], o[3] - h
            pts = [lo + i * step for i in range(int(max(0.0, hi - lo) / step) + 1)] + [hi]
            pts += [b[3] + self.gap for b in blockers] + [b[1] - self.gap - h for b in blockers]
            return [(x - r[0], top - r[1]) for top in pts if lo - 1e-6 <= top <= hi + 1e-6]
        n = 12
        if edge in ("TOP", "BOTTOM"):
            y_top = bb[1] - g - h if edge == "TOP" else bb[3] + g
            for k in range(n + 1):
                left = bb[0] + (bb[2] - bb[0] - w) * k / n
                out.append((left - r[0], y_top - r[1]))
        else:
            x_left = bb[0] - g - w if edge == "LEFT" else bb[2] + g
            for k in range(n + 1):
                top = bb[1] + (bb[3] - bb[1] - h) * k / n
                out.append((x_left - r[0], top - r[1]))
        return out

    def _edge_rotations(self, ref: str, edge: str) -> list[float]:
        """Pads (the mating side's opposite) facing inward, long axis along the edge.

        A part whose pads sit at one end (a barrel jack, USB-B, a side-entry plug) is
        oriented by that alone: it is plugged in along its long axis, so the long axis
        runs *into* the board. A part with pads spread evenly (pin headers, terminal
        blocks) lies along the edge."""
        horizontal = edge in ("TOP", "BOTTOM")
        inward = {"TOP": (0, 1), "BOTTOM": (0, -1), "LEFT": (1, 0), "RIGHT": (-1, 0)}[edge]
        scored = []
        for rot in self.rotations:
            s = self.shapes[ref][rot]
            body = s.body or s.rect
            w, h = body[2] - body[0], body[3] - body[1]
            along = (w >= h) if horizontal else (h >= w)
            mx, my = (body[0] + body[2]) / 2, (body[1] + body[3]) / 2
            if s.pads:
                cx = sum(p[1] for p in s.pads) / len(s.pads) - mx
                cy = sum(p[2] for p in s.pads) / len(s.pads) - my
            else:
                cx = cy = 0.0
            depth = (h if horizontal else w) or 1.0
            facing = (cx * inward[0] + cy * inward[1]) / depth  # -0.5 .. 0.5 of the depth
            scored.append((round(facing, 3), not along, rot))
        lopsided = max(abs(f) for f, _a, _r in scored) > 0.15
        keyed = sorted(((-f, a, r) if lopsided else (a, -f, r)) for f, a, r in scored)
        best = keyed[0]
        return [k[2] for k in keyed if k[:2] == best[:2]]

    def _shadow(self, rect: Rect, edge: str, placed_conns: list[str]) -> float:
        """Length of *rect* hidden behind a connector already on that edge (it would sit
        outside it, so its pins have to route around the other connector)."""
        hidden = 0.0
        for c in placed_conns:
            o = self.rects[c]
            if edge in ("TOP", "BOTTOM"):
                lap = min(rect[2], o[2]) - max(rect[0], o[0])
                beyond = rect[3] <= o[1] + 1e-6 if edge == "TOP" else rect[1] >= o[3] - 1e-6
            else:
                lap = min(rect[3], o[3]) - max(rect[1], o[1])
                beyond = rect[2] <= o[0] + 1e-6 if edge == "LEFT" else rect[0] >= o[2] - 1e-6
            if beyond and lap > 0:
                hidden += lap
        return hidden

    def place_connectors(self, refs: list[str]) -> None:
        placed_conns: list[str] = []
        for ref in sorted(refs, key=lambda r: (-self._connection(r), _natural(r))):
            if ref in self.plan.frozen:
                x, y, rot = self.b.pose(ref)
                self._commit(ref, x, y, rot)
                continue
            bb = self._bbox() or (0.0, 0.0, 0.0, 0.0)
            edges = [self.plan.edge_of[ref]] if ref in self.plan.edge_of else list(self.connector_edges)
            boxes = self._net_boxes(ref)
            best = None
            for extra in (0.0, 2.5, 5.0, 10.0, 20.0, 40.0):
                if best is not None:
                    break
                best = self._best_on_edges(ref, edges, bb, boxes, placed_conns, extra)
            if best is None and self.outline is not None:
                best = self._best_on_edges(ref, list(EDGES), bb, boxes, placed_conns, 0.0)
            if best is None and self.outline is not None:
                found = self._best(ref, self.rotations, lambda rot, ref=ref: self._grid(ref, rot))
                best = (None, found) if found is not None else None
            if best is None:
                pose = self._overflow_pose(ref)
            else:
                pose = best[1]
            self._commit(ref, *pose)
            placed_conns.append(ref)

    def _best_on_edges(self, ref: str, edges: list[str], bb: Rect, boxes, placed_conns: list[str], extra: float):
        best = None
        for edge in edges:
            for rot in self._edge_rotations(ref, edge):
                for x, y in self._edge_candidates(ref, rot, edge, bb, extra):
                    r = self.shapes[ref][rot].rect
                    rect = (x + r[0], y + r[1], x + r[2], y + r[3])
                    if not self._free(ref, rect, inset=0.0):
                        continue
                    c = self._cost(ref, x, y, rot, boxes, bb) + 10.0 * self._shadow(rect, edge, placed_conns)
                    key = (round(c, 6), EDGES.index(edge), rot, round(x, 4), round(y, 4))
                    if best is None or key < best[0]:
                        best = (key, (x, y, rot))
        return best

    def run(self) -> dict[str, tuple[float, float, float]]:
        sats = set(self.plan.satellite_of)
        main = [r for r in self.refs if r not in self.plan.connectors and r not in sats]
        conns = [r for r in self.refs if r in self.plan.connectors]
        if self.outline is not None:
            # The mechanics come first on a fixed board: connectors with a declared edge.
            fixed_edge = [r for r in conns if r in self.plan.edge_of]
            self.place_connectors(fixed_edge)
            conns = [r for r in conns if r not in self.plan.edge_of]
        self.place_main(main)
        self.place_connectors(conns)
        # Satellites last, near what they connect to (pin-affinity then puts them on the pins).
        self.place_main([r for r in self.refs if r in sats])
        for ref, (x, y, rot) in self.placed.items():
            if ref not in self.plan.frozen:
                self.b.set_pose(ref, x, y, rot)
        return dict(self.placed)


# ---------------------------------------------------------------------------------------
# Design -> plan, and the pcbnew entry point
# ---------------------------------------------------------------------------------------

_CONNECTOR_REF = re.compile(r"^(J|P|CN|USB|X)\d", re.IGNORECASE)


def _module_refs(mod: Any) -> set[str]:
    from openhac.core.module import Module

    out: set[str] = set()
    stack = [mod]
    while stack:
        m = stack.pop()
        for c in getattr(m, "components", []) or []:
            if isinstance(c, Module):
                stack.append(c)
                continue
            part = getattr(c, "part", None)
            ref = str(getattr(part, "ref", "") or getattr(part, "refdes", "") or "")
            if ref:
                out.add(ref)
    return out


def fixed_outline_mm(board: Any) -> tuple[float, float] | None:
    """The outline to place inside: the one the design declared (``Board(size_mm=...)``), else the
    one :func:`place_to_fit` is trying. ``OPENHAC_PCB_FIXED_OUTLINE=0`` disables both. ``None``
    means the parts are packed first and the board is drawn around them."""
    import os

    if (os.environ.get("OPENHAC_PCB_FIXED_OUTLINE") or "1").strip().lower() in ("0", "false", "no", "off"):
        return None
    size = getattr(board, "_declared_size_mm", None) or getattr(board, "_trial_outline_mm", None)
    try:
        w, h = float(size[0]), float(size[1])  # type: ignore[index]
    except (TypeError, ValueError, IndexError):
        return None
    return (w, h) if w > 1.0 and h > 1.0 else None


_BLOCKING_KEEPOUT = re.compile(r"footprint|component|part|mechanical|placement", re.IGNORECASE)


def placement_obstacles(board: Any) -> list[Rect]:
    """Board-coordinate areas no footprint may cover: mounting holes (with their pad ring)
    and keepouts declared against footprints. Track/via and RF keepouts do not block parts
    (an RF module is placed *over* its antenna keepout)."""
    out: list[Rect] = []
    for rec in list(getattr(board, "_mounting_hole_intents", None) or []):
        try:
            x, y, d = float(rec["x_mm"]), float(rec["y_mm"]), float(rec["diameter_mm"])
        except (KeyError, TypeError, ValueError):
            continue
        r = max(d, d / 2 + 1.0)  # plated ring of a pad-style hole is about twice the drill
        out.append((x - r, y - r, x + r, y + r))
    for rec in list(getattr(board, "_keepout_rect_intents", None) or []):
        if not _BLOCKING_KEEPOUT.search(str(rec.get("purpose") or "")):
            continue
        try:
            x, y, w, h = (float(rec[k]) for k in ("x_mm", "y_mm", "w_mm", "h_mm"))
        except (KeyError, TypeError, ValueError):
            continue
        out.append((x, y, x + w, y + h))
    return out


def global_place_supported(board: Any, overlay: Any = None) -> tuple[bool, str]:
    """The pass places in its own coordinates unless the outline is fixed; then it works
    in board coordinates and absolute-coordinate intents (holes, keepouts) are obstacles."""
    if overlay is not None and (getattr(overlay, "footprints", None) or {}):
        return False, "artwork overlay pins footprints"
    if fixed_outline_mm(board) is not None:
        return True, ""
    if list(getattr(board, "_keepout_rect_intents", None) or []):
        return False, "keepout rectangles use absolute coordinates"
    if list(getattr(board, "_mounting_hole_intents", None) or []):
        return False, "mounting holes use absolute coordinates"
    return True, ""


def plan_from_board(board: Any) -> PlacePlan:
    from openhac.compiler.pcb_placement import circuit_parts_from_board
    from openhac.database.electrical_params import canonical_family
    from openhac.schematic.util import is_gnd_net_name, iter_pins, net_name, net_openhac_type, part_kicad_symbol

    plan = PlacePlan()
    for part in circuit_parts_from_board(board):
        ref = str(getattr(part, "ref", "") or "")
        if not ref:
            continue
        comp = dict(getattr(part, "_comp_data", None) or {})
        fam = canonical_family(comp.get("category") or (getattr(part, "fields", {}) or {}).get("category"),
                               part_kicad_symbol(part))
        if fam == "connector" or (fam == "other" and _CONNECTOR_REF.match(ref)):
            plan.connectors.add(ref)
        for pin in iter_pins(part):
            net = getattr(pin, "net", None)
            if net is None:
                continue
            nn = net_name(net)
            if net_openhac_type(net) == "gnd" or is_gnd_net_name(nn):
                plan.ground_nets.add(nn)
            elif net_openhac_type(net) == "power":
                plan.power_nets.add(nn)
    for c in list(getattr(board, "constraints", None) or []):
        if not isinstance(c, dict):
            continue
        args: tuple = tuple(c.get("args") or ())
        if c.get("type") == "edge" and len(args) >= 2 and str(args[1]).upper() in EDGES:
            for ref in _module_refs(args[0]) & plan.connectors:
                plan.edge_of[ref] = str(args[1]).upper()
        elif c.get("type") == "distance_min" and len(args) >= 3:
            a, b = _module_refs(args[0]), _module_refs(args[1])
            try:
                d = float(args[2])
            except (TypeError, ValueError):
                continue
            if a and b:
                plan.min_dist.append((a, b, d))
        elif c.get("type") == "distance_max" and len(args) >= 3:
            a, b = _module_refs(args[0]), _module_refs(args[1])
            try:
                d = float(args[2])
            except (TypeError, ValueError):
                continue
            if a and b:
                plan.max_dist.append((a, b, d))
    return plan


def _satellites(adapter: BoardAdapter, board: Any) -> dict[str, str]:
    """Which IC each pin-affinity mover will attach to (the same rules that pass uses)."""
    from openhac.compiler.pin_affinity import plan_from_board as pa_plan

    pa = pa_plan(board)
    refs = adapter.refs()
    pads = {r: adapter.pads(r) for r in refs}
    npads = {r: len({p[0] for p in pads[r] if p[0]}) for r in refs}
    out: dict[str, str] = {cap: ic for cap, (ic, _rail, _f) in pa.decaps.items() if cap in pads and ic in pads}
    for xt in sorted(pa.crystals & set(refs), key=_natural):
        nets = {p[1] for p in pads[xt] if p[1] and p[1] not in pa.power_nets}
        best = max((r for r in refs if r != xt and npads[r] >= 5),
                   key=lambda r: (sum(1 for p in pads[r] if p[1] in nets), -_natural(r)[1]), default=None)
        if best is not None and any(p[1] in nets for p in pads[best]):
            out[xt] = best
    for ref in sorted(pa.movable & set(refs), key=_natural):
        if ref in out or npads[ref] != 2:
            continue
        nets = {p[1] for p in pads[ref] if p[1] and p[1] not in pa.power_nets}
        cands = [r for r in refs if r != ref and npads[r] >= 3 and any(p[1] in nets for p in pads[r])]
        if cands:
            out[ref] = min(cands, key=lambda r: (npads[r], _natural(r)))
    # A crystal's own satellites (load caps) count toward the IC it sits beside.
    return {s: out.get(ic, ic) if out.get(ic) and ic in pa.crystals else ic for s, ic in out.items()}


def apply_fixed_parts(pcb: Any, pcbnew: Any, board: Any) -> set[str]:
    """Put footprints pinned with ``Board.place_at`` at their coordinates, locked.
    Returns their references (frozen for every later placement pass)."""
    fixed: set[str] = set()
    by_ref = {str(fp.GetReference()): fp for fp in pcb.GetFootprints()}
    for rec in list(getattr(board, "_fixed_part_intents", None) or []):
        part = rec.get("part")
        ref = str(getattr(part, "ref", "") or getattr(part, "refdes", "") or "")
        fp = by_ref.get(ref)
        if fp is None:
            logger.warning("place_at: no footprint for %s on the board; ignored.", ref or part)
            continue
        fp.SetOrientationDegrees(float(rec["rotation_deg"]))
        fp.SetPosition(pcbnew.VECTOR2I(int(pcbnew.FromMM(rec["x_mm"])), int(pcbnew.FromMM(rec["y_mm"]))))
        try:
            fp.SetLocked(True)
        except Exception:  # noqa: BLE001
            pass
        fixed.add(ref)
    if fixed:
        logger.info("Pinned %d footprint(s) at declared coordinates: %s", len(fixed), ", ".join(sorted(fixed, key=_natural)))
    return fixed


def global_place_pcb(pcb: Any, pcbnew: Any, board: Any, *, gap: float = 1.0, inset: float = 1.0,
                     frozen: set[str] | None = None) -> int:
    from openhac.compiler.pin_affinity import PcbnewAdapter

    adapter = PcbnewAdapter(pcb, pcbnew)
    plan = plan_from_board(board)
    plan.frozen |= set(frozen or ())
    plan.satellite_of = _satellites(adapter, board)
    size = fixed_outline_mm(board)
    # On a fixed outline, give up the room reserved around ICs before giving up the outline.
    for halo in ((2.0, 1.0, 0.0) if size else (2.0,)):
        placer = GlobalPlacer(
            adapter, plan, gap=gap,
            # Every part keeps *inset* from the edge, connectors too (the fit gate's margin).
            outline=(inset, inset, size[0] - inset, size[1] - inset) if size else None,
            obstacles=placement_obstacles(board) if size else (),
            halo=halo,
        )
        placed = placer.run()
        if not placer.overflow:
            break
        logger.info("Global placement: %d part(s) do not fit with IC halo %.1f; retrying tighter.",
                    len(placer.overflow), halo)
    bb = None
    if placed:
        rects = [adapter.rect(r) for r in placed]
        bb = (min(r[0] for r in rects), min(r[1] for r in rects), max(r[2] for r in rects), max(r[3] for r in rects))
    logger.info(
        "Global placement: %d parts (%d connectors on the edge), extent %s%s",
        len(placed), len(plan.connectors & set(placed)),
        f"{bb[2] - bb[0]:.1f} x {bb[3] - bb[1]:.1f} mm" if bb else "-",
        f", inside the declared {size[0]:g} x {size[1]:g} mm outline" if size else "",
    )
    if placer.overflow:
        logger.warning(
            "Outline %g x %g mm is too small: %d part(s) do not fit (%s); the board will grow.",
            size[0] if size else 0, size[1] if size else 0, len(placer.overflow), ", ".join(placer.overflow[:8]),
        )
    return len(placed)


PLUG_REACH_MM = 1.5  # a side-entry connector further in than this cannot take its plug
OUTLINE_GROWTH = (1.0, 1.06, 1.12, 1.2, 1.3)


def recessed_connectors(adapter: BoardAdapter, refs: set[str], size: tuple[float, float]) -> list[str]:
    """Side-entry connectors whose open side is not at the board edge it faces.

    A connector is side-entry when its pads sit towards one end (USB, barrel jack, right-angle
    header); the plug comes in from the other. Evenly spread pads take the plug from above."""
    bad = []
    for ref in sorted(refs & set(adapter.refs()), key=_natural):
        x0, y0, x1, y1 = adapter.rect(ref)
        pads = adapter.pads(ref)
        if not pads:
            continue
        fx = (sum(p[2] for p in pads) / len(pads) - (x0 + x1) / 2) / ((x1 - x0) or 1.0)
        fy = (sum(p[3] for p in pads) / len(pads) - (y0 + y1) / 2) / ((y1 - y0) or 1.0)
        if max(abs(fx), abs(fy)) <= 0.15:
            continue
        if abs(fx) > abs(fy):
            reach = x0 if fx > 0 else size[0] - x1
        else:
            reach = y0 if fy > 0 else size[1] - y1
        if reach > PLUG_REACH_MM:
            bad.append(ref)
    return bad


TRIM_MARGIN_MM = 4.0  # room for tracks to pass outside the parts
ROUTABLE_PADS_PER_CM2 = 3.5  # boards up to this density route; leave at least that much area


def trim_outline(adapter: BoardAdapter, connectors: set[str], size: tuple[float, float], *, room: float = 1.0,
                 may_shift: bool = True) -> tuple[float, float]:
    """Cut empty board off the sides no connector sits on, and return the new size.

    Stops at *TRIM_MARGIN_MM* from the parts and at the area the pads need to route (*room* scales
    it up after a failed try). Cutting the left or top moves every part, so not when *may_shift* is
    off (some are pinned to coordinates)."""
    refs = adapter.refs()
    rects = {r: adapter.rect(r) for r in refs}
    if not rects:
        return size
    w, h = size
    gaps = [min(r[0] for r in rects.values()), min(r[1] for r in rects.values()),
            w - max(r[2] for r in rects.values()), h - max(r[3] for r in rects.values())]
    cut = []
    for side, gap in enumerate(gaps):
        used = any((r[0], r[1], w - r[2], h - r[3])[side] <= PLUG_REACH_MM for c, r in rects.items() if c in connectors)
        movable = side >= 2 or may_shift
        cut.append(max(0.0, gap - TRIM_MARGIN_MM) if movable and not used else 0.0)
    left, top, right, bottom = cut
    pads = sum(1 for r in refs for p in adapter.pads(r) if p[1])
    need = pads / ROUTABLE_PADS_PER_CM2 * 100.0 * room * room
    share = next((k / 20 for k in range(20, 0, -1)
                  if (w - k / 20 * (left + right)) * (h - k / 20 * (top + bottom)) >= need), 0.0)
    if share * max(cut) < 0.5:
        return size
    dx, dy = round(share * left, 2), round(share * top, 2)
    if dx or dy:
        for r in refs:
            x, y, rot = adapter.pose(r)
            adapter.set_pose(r, x - dx, y - dy, rot)
    return (round(w - dx - share * right, 2), round(h - dy - share * bottom, 2))


def place_to_fit(pcb: Any, pcbnew: Any, board: Any, place: Any) -> None:
    """Lay out a board whose size is the compiler's to choose.

    ``place()`` runs the placement passes and returns the legaliser's result. Packing the parts and
    drawing the board around them leaves a margin outside the connectors too, so no plug reaches
    them. The packed size is therefore only the first outline to try: the parts are placed again
    *inside* it, connectors on its edge, and it grows until they fit."""
    from openhac.compiler.pin_affinity import PcbnewAdapter

    def adapter_for() -> BoardAdapter:
        return PcbnewAdapter(pcb, pcbnew)

    board._trial_outline_mm = None
    packed = place()
    connectors = plan_from_board(board).connectors
    if fixed_outline_mm(board) is not None or not connectors or packed.get("width_mm", 0.0) <= 1.0:
        return
    room = float(getattr(board, "_outline_headroom", 1.0) or 1.0)  # raised after a routing failure
    w, h = float(packed["width_mm"]) * room, float(packed["height_mm"]) * room
    why = ""
    for k in OUTLINE_GROWTH:
        size = (round(w * k, 2), round(h * k, 2))
        board._trial_outline_mm = size
        if fixed_outline_mm(board) is None:
            return
        if not place().get("within"):
            why = "parts do not fit"
            continue
        off = recessed_connectors(adapter_for(), connectors, size)
        if not off:
            frozen = {str(getattr(r.get("part"), "ref", "")) for r in getattr(board, "_fixed_part_intents", None) or []}
            final = trim_outline(adapter_for(), connectors, size, room=room, may_shift=not frozen)
            if final != size:
                from openhac.compiler.pcb_postprocess import replace_rectangular_edge_cuts

                board._trial_outline_mm = board.size_mm = final
                replace_rectangular_edge_cuts(pcb, pcbnew, *final)
            logger.info("Board outline %g x %g mm: connectors on its edge", *final)
            return
        why = f"{', '.join(off)} not at the edge"
    logger.warning("No outline up to %g x %g mm puts every connector at its edge (%s)", *size, why)


def global_place_enabled() -> bool:
    import os

    return (os.environ.get("OPENHAC_PCB_GLOBAL_PLACE") or "1").strip().lower() not in ("0", "false", "no", "off")


__all__ = [
    "GlobalPlacer", "PlacePlan", "apply_fixed_parts", "fixed_outline_mm", "place_to_fit", "recessed_connectors", "trim_outline", "global_place_enabled", "global_place_pcb",
    "global_place_supported", "placement_obstacles", "plan_from_board",
]

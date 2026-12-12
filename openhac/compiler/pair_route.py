"""Coupled routing of declared differential pairs before FreeRouting (ADR 0001: structured
nets first, locked, FreeRouting for the rest).

FreeRouting routes the two legs of a pair as unrelated nets, so they wander apart (the UNO USB
pair was coupled over 2 % of its length). Here a pair is planned as one object: its centre line
is found with A* on a grid where every obstacle is grown by half the pair's width plus the
clearance, so the whole pair fits wherever the centre line goes; the two legs are the centre
line offset by +-(gap + width) / 2 with mitred corners, joined to their pads by short stubs.
Each pair stays on one layer between the two places where its legs' pads sit side by side
(an IC's pins, a connector, a pair of series resistors). Anything that does not fit, or whose
legs would have to cross, is left to FreeRouting and reported.

The geometry here is pure Python (testable without KiCad); ``preroute_pairs`` reads and writes
the board through pcbnew and locks the new copper (exported to FreeRouting as fixed wiring).
"""

from __future__ import annotations

import heapq
import json
import logging
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger("openhac.pair_route")

Pt = tuple[float, float]
Rect = tuple[float, float, float, float]

DIRS = [(1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1)]  # 45 degree steps
TURN_COST = {0: 0.0, 1: 1.0, 2: 4.0}  # per 45 / 90 degree turn, in cells
EDGE_CLEARANCE_MM = 0.5
PAIR_END_MM = 3.0  # a pair's two end pads must be this close (or 6 pitches) to start as a pair
MAX_ESCAPE_MM = 6.0


@dataclass(frozen=True)
class Obstacle:
    layer: str
    rect: Rect
    net: str
    ref: str = ""  # the footprint a pad belongs to ("" for tracks and vias)


@dataclass(frozen=True)
class PadRef:
    ref: str
    num: str
    net: str
    centre: Pt
    rect: Rect
    part_centre: Pt


@dataclass
class PairPlan:
    layer: str
    p: list[Pt]  # P leg, pad to pad
    n: list[Pt]
    width: float
    gap: float
    stub_width: float = 0.0  # first and last segment of each leg (necked down to the pad)
    notes: list[str] = field(default_factory=list)

    def widths(self, pts: list[Pt]) -> list[float]:
        """Stub width for the two segments at each pad (straight out, then the jog to the leg)."""
        n = len(pts) - 1
        return [self.stub_width if k in (0, 1, n - 2, n - 1) else self.width for k in range(n)]

    @staticmethod
    def _len(pts: list[Pt]) -> float:
        return sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))

    @property
    def length_p(self) -> float:
        return self._len(self.p)

    @property
    def length_n(self) -> float:
        return self._len(self.n)


# --- geometry -----------------------------------------------------------------------------


def seg_rect_distance(a: Pt, b: Pt, r: Rect) -> float:
    """Distance from segment ab to an axis-aligned rectangle (0 when they touch)."""
    x0, y0, x1, y1 = r
    if _seg_hits_rect(a, b, r):
        return 0.0
    corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    d = min(_pt_seg(c, a, b) for c in corners)
    for p in (a, b):
        dx = max(x0 - p[0], 0.0, p[0] - x1)
        dy = max(y0 - p[1], 0.0, p[1] - y1)
        d = min(d, math.hypot(dx, dy))
    return d


def _pt_seg(p: Pt, a: Pt, b: Pt) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    L2 = dx * dx + dy * dy
    if L2 <= 1e-18:
        return math.dist(p, a)
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2))
    return math.dist(p, (a[0] + t * dx, a[1] + t * dy))


def _seg_seg(a: Pt, b: Pt, c: Pt, d: Pt) -> float:
    if _segs_cross(a, b, c, d):
        return 0.0
    return min(_pt_seg(a, c, d), _pt_seg(b, c, d), _pt_seg(c, a, b), _pt_seg(d, a, b))


def _segs_cross(a: Pt, b: Pt, c: Pt, d: Pt) -> bool:
    def orient(p: Pt, q: Pt, r: Pt) -> float:
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    o1, o2, o3, o4 = orient(a, b, c), orient(a, b, d), orient(c, d, a), orient(c, d, b)
    return (o1 * o2 < 0) and (o3 * o4 < 0)


def _seg_hits_rect(a: Pt, b: Pt, r: Rect) -> bool:
    x0, y0, x1, y1 = r
    if x0 <= a[0] <= x1 and y0 <= a[1] <= y1 or x0 <= b[0] <= x1 and y0 <= b[1] <= y1:
        return True
    edges = [((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)), ((x1, y1), (x0, y1)), ((x0, y1), (x0, y0))]
    return bool(any(_segs_cross(a, b, c, d) for c, d in edges))


def offset_polyline(pts: list[Pt], s: float) -> list[Pt]:
    """Offset to the left by *s* (negative: right), mitred at every vertex."""
    out: list[Pt] = []
    n = len(pts)
    for i, v in enumerate(pts):
        normals = []
        if i > 0:
            normals.append(_left(pts[i - 1], v))
        if i < n - 1:
            normals.append(_left(v, pts[i + 1]))
        if len(normals) == 1:
            nx, ny = normals[0]
            out.append((v[0] + s * nx, v[1] + s * ny))
        else:
            (ax, ay), (bx, by) = normals
            k = 1.0 + ax * bx + ay * by
            out.append((v[0] + s * (ax + bx) / k, v[1] + s * (ay + by) / k))
    return out


def _left(a: Pt, b: Pt) -> Pt:
    L = math.dist(a, b) or 1e-12
    return (-(b[1] - a[1]) / L, (b[0] - a[0]) / L)


def simplify(pts: list[Pt]) -> list[Pt]:
    out = [pts[0]]
    for i in range(1, len(pts) - 1):
        a, b, c = out[-1], pts[i], pts[i + 1]
        if abs((b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])) > 1e-9:
            out.append(b)
    out.append(pts[-1])
    return out


def collapse_short(pts: list[Pt], min_len: float) -> list[Pt]:
    """Fold interior segments shorter than *min_len* into one corner where their neighbours meet.

    Offsetting a polyline by s pulls the inner leg back by up to s at each end of a segment (90
    degree turns); a chamfer shorter than that turns inside out on the inner leg. The first and
    last segments (the straight runs at the pads) are kept.
    """
    pts = list(pts)
    changed = True
    while changed and len(pts) >= 4:
        changed = False
        for i in range(1, len(pts) - 2):
            a, b = pts[i], pts[i + 1]
            if math.dist(a, b) >= min_len:
                continue
            p0, p3 = pts[i - 1], pts[i + 2]
            d1 = (a[0] - p0[0], a[1] - p0[1])
            d2 = (p3[0] - b[0], p3[1] - b[1])
            den = d1[0] * d2[1] - d1[1] * d2[0]
            if abs(den) < 1e-12:  # neighbours parallel: a small jog; meet half way
                x = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            else:
                t = ((b[0] - p0[0]) * d2[1] - (b[1] - p0[1]) * d2[0]) / den
                x = (p0[0] + d1[0] * t, p0[1] + d1[1] * t)
            pts[i:i + 2] = [x]
            changed = True
            break
    return simplify(pts)


# --- planning -----------------------------------------------------------------------------


class _Grid:
    def __init__(self, bounds: Rect, pitch: float):
        self.x0, self.y0, x1, y1 = bounds
        self.pitch = pitch
        self.nx = max(1, int((x1 - self.x0) / pitch))
        self.ny = max(1, int((y1 - self.y0) / pitch))
        self.blocked = bytearray(self.nx * self.ny)

    def cell(self, p: Pt) -> tuple[int, int]:
        return int((p[0] - self.x0) / self.pitch), int((p[1] - self.y0) / self.pitch)

    def centre(self, c: tuple[int, int]) -> Pt:
        return (self.x0 + (c[0] + 0.5) * self.pitch, self.y0 + (c[1] + 0.5) * self.pitch)

    def inside(self, c: tuple[int, int]) -> bool:
        return 0 <= c[0] < self.nx and 0 <= c[1] < self.ny

    def free(self, c: tuple[int, int]) -> bool:
        return self.inside(c) and not self.blocked[c[1] * self.nx + c[0]]

    def block_rect(self, r: Rect, grow: float) -> None:
        x0, y0 = self.cell((r[0] - grow, r[1] - grow))
        x1, y1 = self.cell((r[2] + grow, r[3] + grow))
        for y in range(max(0, y0), min(self.ny - 1, y1) + 1):
            row = y * self.nx
            for x in range(max(0, x0), min(self.nx - 1, x1) + 1):
                self.blocked[row + x] = 1


def _snap_dir(v: Pt) -> int:
    ang = math.atan2(v[1], v[0])
    return int(round(ang / (math.pi / 4))) % 8


def _cost_to(grid: _Grid, goal: tuple[int, int]) -> dict[tuple[int, int], float]:
    """Cheapest 8-connected path length (in cells, no turn cost) from every free cell to *goal*."""
    dist = {goal: 0.0}
    heap = [(0.0, goal[0], goal[1])]
    while heap:
        g, x, y = heapq.heappop(heap)
        if g > dist.get((x, y), math.inf) + 1e-9:
            continue
        for dx, dy in DIRS:
            c = (x + dx, y + dy)
            if not grid.free(c):
                continue
            if dx and dy and not (grid.free((x + dx, y)) and grid.free((x, y + dy))):
                continue  # same corner rule as the search (symmetric, so valid in reverse)
            ng = g + (math.sqrt(2) if dx and dy else 1.0)
            if ng < dist.get(c, math.inf) - 1e-9:
                dist[c] = ng
                heapq.heappush(heap, (ng, c[0], c[1]))
    return dist


def _astar(grid: _Grid, start: tuple[int, int], d0: int, goal: tuple[int, int], dgoal: int,
           max_exp: int = 600_000) -> list[tuple[int, int]] | None:
    """8-connected A* with a turn cost; leaves *start* heading d0, reaches *goal* heading dgoal.

    The heuristic is the exact cost to the goal without turns (one Dijkstra from the goal over
    the free cells): a lower bound, so the path is still optimal, and the search follows the
    real way round obstacles instead of flooding the board (an octile estimate ran out of
    expansions on a detour across a 70 x 50 mm board).
    """
    dist = _cost_to(grid, goal)
    if start not in dist:
        return None

    def h(c: tuple[int, int]) -> float:
        return dist.get(c, math.inf)

    best: dict[tuple[int, int, int], float] = {(start[0], start[1], d0): 0.0}
    prev: dict[tuple[int, int, int], tuple[int, int, int]] = {}
    heap = [(h(start), 0.0, start[0], start[1], d0)]
    exp = 0
    while heap:
        _f, g, x, y, d = heapq.heappop(heap)
        if g > best.get((x, y, d), math.inf) + 1e-9:
            continue
        if (x, y) == goal and d == dgoal:
            path = [(x, y)]
            k = (x, y, d)
            while k in prev:
                k = prev[k]
                path.append((k[0], k[1]))
            return list(reversed(path))
        exp += 1
        if exp > max_exp:
            return None
        for turn in (0, -1, 1, -2, 2):
            nd = (d + turn) % 8
            dx, dy = DIRS[nd]
            c = (x + dx, y + dy)
            if not grid.free(c):
                continue
            if dx and dy and not (grid.free((x + dx, y)) and grid.free((x, y + dy))):
                continue  # no corner cutting
            ng = g + (math.sqrt(2) if dx and dy else 1.0) + TURN_COST[abs(turn)]
            key = (c[0], c[1], nd)
            if ng < best.get(key, math.inf) - 1e-9:
                best[key] = ng
                prev[key] = (x, y, d)
                heapq.heappush(heap, (ng + h(c), ng, c[0], c[1], nd))
    return None


def _outward(p: PadRef, n: PadRef) -> Pt:
    """Normal to the P-N line pointing away from the part."""
    m = ((p.centre[0] + n.centre[0]) / 2, (p.centre[1] + n.centre[1]) / 2)
    nrm = (-(n.centre[1] - p.centre[1]), n.centre[0] - p.centre[0])
    pc = ((p.part_centre[0] + n.part_centre[0]) / 2, (p.part_centre[1] + n.part_centre[1]) / 2)
    if nrm[0] * (m[0] - pc[0]) + nrm[1] * (m[1] - pc[1]) < 0:
        nrm = (-nrm[0], -nrm[1])
    return nrm


def _escape(grid: _Grid, p: PadRef, n: PadRef, stub_out: float, jog: float,
            others: list[Rect], keep: float) -> tuple[tuple[int, int], int, Pt] | None:
    """Where the pair's centre line starts at one end, and its heading.

    The stubs leave the pads straight out (*stub_out*, past the part's other pins). From there
    the centre line heads straight on, or 45 or 90 degrees to either side when something is in
    the way, to the first free grid cell at least *jog* further (room to jog to the pair spacing).
    The way there may cross the cells round the part's own pins, never within *keep* of
    anything in *others* (other parts' pads, tracks, vias).
    """
    m = ((p.centre[0] + n.centre[0]) / 2, (p.centre[1] + n.centre[1]) / 2)
    dn = _snap_dir(_outward(p, n))

    def ray_clear(a: Pt, d: int, length: float) -> bool:
        ux, uy = DIRS[d]
        L = math.hypot(ux, uy)
        b = (a[0] + ux / L * length, a[1] + uy / L * length)
        return all(seg_rect_distance(a, b, r) >= keep - 1e-6 for r in others)

    # Straight out: the stubs, then a short coupled run (the knee) before any turn, so the
    # legs reach their spacing before they bend.
    if not ray_clear(m, dn, stub_out + jog):
        return None
    ux, uy = DIRS[dn]
    L = math.hypot(ux, uy)
    knee = (m[0] + ux / L * (stub_out + jog), m[1] + uy / L * (stub_out + jog))
    for d in (dn, (dn + 1) % 8, (dn - 1) % 8, (dn + 2) % 8, (dn - 2) % 8):
        vx, vy = DIRS[d]
        V = math.hypot(vx, vy)
        k = 1
        while k * grid.pitch <= MAX_ESCAPE_MM:
            q = (knee[0] + vx / V * k * grid.pitch, knee[1] + vy / V * k * grid.pitch)
            if not ray_clear(knee, d, k * grid.pitch):
                break  # something else in the way: try the next heading
            c = grid.cell(q)
            if grid.free(c):
                return c, d, knee
            k += 1
    return None


def plan_pair(obstacles: list[Obstacle], bounds: Rect, layer: str, ends: tuple[tuple[PadRef, PadRef],
              tuple[PadRef, PadRef]], *, width: float, gap: float, clearance: float,
              pitch: float = 0.1) -> PairPlan | str:
    """Plan one pair on *layer* between two (P pad, N pad) ends. Returns the plan or why not."""
    (p0, n0), (p1, n1) = ends
    pnets = {p0.net, n0.net}
    s = (gap + width) / 2
    grow = gap / 2 + width + clearance
    grid = _Grid((bounds[0] + EDGE_CLEARANCE_MM, bounds[1] + EDGE_CLEARANCE_MM,
                  bounds[2] - EDGE_CLEARANCE_MM, bounds[3] - EDGE_CLEARANCE_MM), pitch)
    # The centre line keeps grow (+ half a cell) from everything except the escape corridors.
    for o in obstacles:
        if o.layer == layer:
            grid.block_rect(o.rect, grow + pitch / 2)
    stub_w = min(width, *(min(q.rect[2] - q.rect[0], q.rect[3] - q.rect[1]) for q in (p0, n0, p1, n1)))

    def out_len(a: PadRef, b: PadRef) -> float:
        """How far a stub runs straight out before it may jog: past the pads, plus clearance."""
        return max(max(q.rect[2] - q.rect[0], q.rect[3] - q.rect[1]) for q in (a, b)) / 2 + clearance + stub_w / 2

    o0, o1 = out_len(p0, n0), out_len(p1, n1)

    def others(a: PadRef) -> list[Rect]:
        return [o.rect for o in obstacles if o.layer == layer and not (o.ref and o.ref == a.ref)]

    keep = s + width / 2 + clearance  # the two legs, either side of the centre line
    e0 = _escape(grid, p0, n0, o0, s + pitch, others(p0), keep)
    e1 = _escape(grid, p1, n1, o1, s + pitch, others(p1), keep)
    if e0 is None or e1 is None:
        return "no room to leave the pads as a pair"
    c0, d0, knee0 = e0
    c1, d1, knee1 = e1
    dn0, dn1 = _snap_dir(_outward(p0, n0)), _snap_dir(_outward(p1, n1))
    path = _astar(grid, c0, d0, c1, (d1 + 4) % 8)
    if path is None:
        return "no coupled path between the two ends"
    def ahead(a: PadRef, b: PadRef, dist: float) -> Pt:
        u = DIRS[_snap_dir(_outward(a, b))]
        L = math.hypot(*u)
        m = ((a.centre[0] + b.centre[0]) / 2, (a.centre[1] + b.centre[1]) / 2)
        return (m[0] + u[0] / L * dist, m[1] + u[1] / L * dist)

    # Coupled from the stub ends: straight to the knee, then the routed path.
    centre = collapse_short(simplify([ahead(p0, n0, o0), knee0, *(grid.centre(c) for c in path[1:-1]), knee1,
                                      ahead(p1, n1, o1)]), 2 * s + pitch)
    left, right = offset_polyline(centre, s), offset_polyline(centre, -s)

    def side(pad: PadRef, v: Pt, a: Pt, b: Pt) -> float:
        nl = _left(a, b)
        return (pad.centre[0] - v[0]) * nl[0] + (pad.centre[1] - v[1]) * nl[1]

    # Judged along the straight runs at the pads (before any turn): pads' midpoint to the knee.
    m0 = ((p0.centre[0] + n0.centre[0]) / 2, (p0.centre[1] + n0.centre[1]) / 2)
    m1 = ((p1.centre[0] + n1.centre[0]) / 2, (p1.centre[1] + n1.centre[1]) / 2)
    p_left = side(p0, m0, m0, knee0) > 0
    p_left_end = side(p1, m1, knee1, m1) > 0
    if p_left != p_left_end:
        return "the legs swap sides between the two ends (needs a crossing)"
    p_leg, n_leg = (left, right) if p_left else (right, left)
    def out(q: PadRef, d: int, dist: float) -> Pt:
        ux, uy = DIRS[d]
        L = math.hypot(ux, uy)
        return (q.centre[0] + ux / L * dist, q.centre[1] + uy / L * dist)

    p_pts = [p0.centre, out(p0, dn0, o0), *p_leg, out(p1, dn1, o1), p1.centre]
    n_pts = [n0.centre, out(n0, dn0, o0), *n_leg, out(n1, dn1, o1), n1.centre]
    plan = PairPlan(layer, p_pts, n_pts, width, gap, stub_width=stub_w)
    # Verify: every segment clear of other nets; legs at least the gap apart.
    for pts, net in ((p_pts, p0.net), (n_pts, n0.net)):
        for (a, b), w in zip(zip(pts, pts[1:]), plan.widths(pts)):
            for o in obstacles:
                if o.layer != layer or o.net == net:
                    continue
                need = (gap if o.net in pnets else clearance) + w / 2
                if seg_rect_distance(a, b, o.rect) < need - 1e-3:
                    return (f"{net} would pass {o.net} closer than {'the gap' if o.net in pnets else 'the clearance'}"
                            f" near ({(a[0] + b[0]) / 2:.2f}, {(a[1] + b[1]) / 2:.2f}) mm")
    for (a, b), wa in zip(zip(p_pts, p_pts[1:]), plan.widths(p_pts)):
        for (c, d), wb in zip(zip(n_pts, n_pts[1:]), plan.widths(n_pts)):
            if _seg_seg(a, b, c, d) < gap + (wa + wb) / 2 - 1e-3:
                return f"the legs come closer than the gap near ({(a[0] + b[0]) / 2:.2f}, {(a[1] + b[1]) / 2:.2f}) mm"
    skew = abs(plan.length_p - plan.length_n)
    plan.notes.append(f"{len(centre) - 2} bend(s); skew {skew:.2f} mm from bends and stubs")
    return plan


def pick_ends(p_pads: list[PadRef], n_pads: list[PadRef], *, width: float, gap: float):
    """The two places the legs' pads sit side by side, farthest apart; None if fewer than two."""
    near = max(PAIR_END_MM, 6 * (width + gap))
    cands = []
    for p in p_pads:
        best = min(n_pads, key=lambda q: math.dist(p.centre, q.centre), default=None)
        if best is not None and math.dist(p.centre, best.centre) <= near:
            cands.append((p, best))
    if len(cands) < 2:
        return None
    best_pair, best_d = None, -1.0
    for i, a in enumerate(cands):
        for b in cands[i + 1:]:
            ma = ((a[0].centre[0] + a[1].centre[0]) / 2, (a[0].centre[1] + a[1].centre[1]) / 2)
            mb = ((b[0].centre[0] + b[1].centre[0]) / 2, (b[0].centre[1] + b[1].centre[1]) / 2)
            dd = math.dist(ma, mb)
            if dd > best_d:
                best_pair, best_d = (a, b), dd
    return best_pair


# --- board adapter (pcbnew) -------------------------------------------------------------------


def skip_reason(rule: dict[str, Any]) -> str | None:
    """Why a pair is left to FreeRouting without trying, or None to pre-route it.

    A pair that is electrically short for its edge gains nothing from coupling, and locked copper
    is a wall FreeRouting cannot move: on two boards, pre-routing short USB full-speed pairs left
    5 and 14 more nets unrouted than letting FreeRouting route them from the same placement.
    """
    if rule.get("critical") is False:
        return "electrically short for its edge: coupling not needed, routed with the other nets"
    return None


def plan_verdict(plan: PairPlan, rule: dict[str, Any]) -> str | None:
    """Why a plan may not be locked in, or None. The bends of a coupled route make the outer
    leg longer; a skew over the pair's declared length match would lock in a violation."""
    tol = rule.get("length_match_mm")
    skew = abs(plan.length_p - plan.length_n)
    if tol is not None and skew > float(tol) + 1e-9:
        return f"the coupled route would leave {skew:.2f} mm skew (> {float(tol):g} mm declared)"
    return None


def preroute_pairs(pcb_path: str | Path, board, *, pitch: float = 0.1) -> list[dict[str, Any]]:
    """Route every declared pair that needs it coupled, lock it, save; one record per pair."""
    from openhac.compiler.impedance import diff_pair_rules

    rules = [r for r in diff_pair_rules(board) if r.get("width_mm") and r.get("gap_mm") and len(r["nets"]) == 2]
    if not rules:
        return []
    report = Path(pcb_path).with_suffix("").with_name(Path(pcb_path).stem + ".openhac-pair-routes.json")
    out: list[dict[str, Any]] = []
    todo = []
    for rule in rules:
        why = skip_reason(rule)
        if why:
            out.append({"pair": rule.get("name"), "nets": list(rule["nets"]), "state": "left to FreeRouting",
                        "why": why})
            logger.info("Pair %s: %s.", rule.get("name"), why)
        else:
            todo.append(rule)
    if not todo:
        report.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
        return out
    rules = todo
    import pcbnew

    pcb = pcbnew.LoadBoard(str(pcb_path))
    mm = pcbnew.ToMM
    bb = pcb.GetBoardEdgesBoundingBox()
    bounds = (mm(bb.GetX()), mm(bb.GetY()), mm(bb.GetX() + bb.GetWidth()), mm(bb.GetY() + bb.GetHeight()))
    layers = [pcb.GetLayerName(lay) for lay in pcb.GetEnabledLayers().CuStack()]
    obstacles: list[Obstacle] = []
    pads_by_net: dict[str, list[tuple[PadRef, tuple[str, ...]]]] = {}
    for fp in pcb.GetFootprints():
        fpos = fp.GetPosition()
        pc = (mm(fpos.x), mm(fpos.y))
        for pad in fp.Pads():
            b = pad.GetBoundingBox()
            r = (mm(b.GetX()), mm(b.GetY()), mm(b.GetX() + b.GetWidth()), mm(b.GetY() + b.GetHeight()))
            lays = tuple(pcb.GetLayerName(lay) for lay in pad.GetLayerSet().CuStack())
            net = pad.GetNetname()
            for lay in lays:
                obstacles.append(Obstacle(lay, r, net, str(fp.GetReference())))
            pos = pad.GetPosition()
            pads_by_net.setdefault(net, []).append(
                (PadRef(fp.GetReference(), str(pad.GetNumber()), net, (mm(pos.x), mm(pos.y)), r, pc), lays))
    from openhac.compiler.graphic_copper import graphic_rects

    obstacles += [Obstacle(lay, r, "", ref) for ref, lay, r in graphic_rects(pcb)]
    for t in pcb.GetTracks():
        w = mm(t.GetWidth()) / 2
        if t.GetClass() == "PCB_VIA":
            p = t.GetPosition()
            r = (mm(p.x) - w, mm(p.y) - w, mm(p.x) + w, mm(p.y) + w)
            for lay in layers:
                obstacles.append(Obstacle(lay, r, t.GetNetname()))
        elif t.GetClass() == "PCB_TRACK":
            a, e = t.GetStart(), t.GetEnd()
            r = (min(mm(a.x), mm(e.x)) - w, min(mm(a.y), mm(e.y)) - w, max(mm(a.x), mm(e.x)) + w,
                 max(mm(a.y), mm(e.y)) + w)
            obstacles.append(Obstacle(pcb.GetLayerName(t.GetLayer()), r, t.GetNetname()))
    try:
        from openhac.compiler.fab_design_settings import resolve_fab_geometry_mm

        clearance = max(0.2, float(resolve_fab_geometry_mm(board).get("min_trace_clearance_mm") or 0.2))
    except Exception:
        clearance = 0.2
    from openhac.compiler.hv_checks import extra_spacing_mm

    hv = extra_spacing_mm(board, base=clearance)
    for o in [o for o in obstacles if o.net in hv]:
        e = hv[o.net]
        obstacles.append(Obstacle(o.layer, (o.rect[0] - e, o.rect[1] - e, o.rect[2] + e, o.rect[3] + e), o.net, o.ref))
    nets = {n.GetNetname(): n for n in pcb.GetNetsByName().values()} if hasattr(pcb, "GetNetsByName") else {}
    for rule in rules:
        pn, nn = rule["nets"]
        w, g = float(rule["width_mm"]), float(rule["gap_mm"])
        rec: dict[str, Any] = {"pair": rule.get("name"), "nets": [pn, nn], "width_mm": w, "gap_mm": g,
                               "state": "left to FreeRouting"}
        plan: PairPlan | str = "no layer where both ends have pads"
        for lay in layers:
            pp = [p for p, ls in pads_by_net.get(pn, []) if lay in ls]
            np_ = [p for p, ls in pads_by_net.get(nn, []) if lay in ls]
            ends = pick_ends(pp, np_, width=w, gap=g)
            if ends is None:
                continue
            plan = plan_pair(obstacles, bounds, lay, ends, width=w, gap=g, clearance=clearance, pitch=pitch)
            if isinstance(plan, PairPlan):
                plan = plan_verdict(plan, rule) or plan
            if isinstance(plan, PairPlan):
                break
        if isinstance(plan, str):
            rec["why"] = plan
            out.append(rec)
            logger.info("Pair %s: %s; left to FreeRouting.", rule.get("name"), plan)
            continue
        layer_id = pcb.GetLayerID(plan.layer)
        for net_name, pts in ((pn, plan.p), (nn, plan.n)):
            net = nets.get(net_name) or pcb.FindNet(net_name)
            for (a, b), sw in zip(zip(pts, pts[1:]), plan.widths(pts)):
                t = pcbnew.PCB_TRACK(pcb)
                t.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(a[0]), pcbnew.FromMM(a[1])))
                t.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(b[0]), pcbnew.FromMM(b[1])))
                t.SetWidth(pcbnew.FromMM(sw))
                t.SetLayer(layer_id)
                if net is not None:
                    t.SetNet(net)
                t.SetLocked(True)
                pcb.Add(t)
                obstacles.append(Obstacle(plan.layer, (min(a[0], b[0]) - w / 2, min(a[1], b[1]) - w / 2,
                                                       max(a[0], b[0]) + w / 2, max(a[1], b[1]) + w / 2), net_name))
        rec.update(state="routed coupled", layer=plan.layer, length_mm=[round(plan.length_p, 2),
                   round(plan.length_n, 2)], skew_mm=round(abs(plan.length_p - plan.length_n), 2), notes=plan.notes)
        logger.info("Pair %s routed coupled on %s: %.1f / %.1f mm.", rule.get("name"), plan.layer, plan.length_p,
                    plan.length_n)
        out.append(rec)
    if any(r.get("state") == "routed coupled" for r in out):
        # pcbnew's save rewrites the project file from the board it loaded, which drops the
        # compile's net-class assignments (QFN fan-out nets fell back to the default width and
        # FreeRouting could not leave the pins). The project and DRC files stay exactly as they were.
        keep = {f: f.read_bytes() for f in (Path(pcb_path).with_suffix(".kicad_pro"),
                                             Path(pcb_path).with_suffix(".kicad_dru")) if f.is_file()}
        try:
            pcbnew.SaveBoard(str(pcb_path), pcb)
        finally:
            for f, data in keep.items():
                f.write_bytes(data)
    report.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    return out

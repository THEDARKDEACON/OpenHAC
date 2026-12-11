"""Pin-aware refinement of PCB placement: put small parts beside the pad they serve.

Module rooms are floorplanned first and parts inside a room are shelf-packed by size, which
knows nothing about pins. On a real board that leaves decoupling capacitors 25 mm from the
supply pins they decouple, the crystal far from XIN/XOUT, and the two USB series resistors
on opposite sides of the board. This pass runs after footprints exist (before overlap
legalisation) and moves:

1. **decoupling capacitors** next to the IC supply pad they decouple, one supply pad each
   (the IC is chosen by :func:`openhac.schematic.decoupling.assign_decoupling`, the same
   choice the schematic uses), turned so the rail pad faces the IC;
2. **crystals / oscillators** next to the IC pads they drive;
3. **other two-pad passives** (resistors, capacitors, inductors, ferrites, diodes) next to the
   pad of the most specific part they share a signal net with — the part with the fewest
   pads, so a crystal's load capacitor goes to the crystal, a USB series resistor to the
   connector, a pull-up to its IC.

Each part takes the first position, closest to its target, that clears every other
footprint by the legaliser's gap, so legalisation has little left to do. Everything is
deterministic (ordered by refdes). Board geometry goes through a small adapter so the
algorithm is testable without KiCad.
"""

from __future__ import annotations

import logging
import math
import os
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

logger = logging.getLogger("openhac.pin_affinity")

Rect = tuple[float, float, float, float]
Pad = tuple[str, str, float, float]  # number, net, x, y (board mm)

MOVABLE_FAMILIES = frozenset({"resistor", "capacitor", "inductor", "ferrite", "diode", "tvs"})


class BoardAdapter(Protocol):
    def refs(self) -> list[str]: ...
    def pads(self, ref: str) -> list[Pad]: ...
    def rect(self, ref: str) -> Rect: ...
    def pose(self, ref: str) -> tuple[float, float, float]: ...
    def set_pose(self, ref: str, x: float, y: float, rot: float) -> None: ...


@dataclass
class Plan:
    decaps: dict[str, tuple[str, str, float]] = field(default_factory=dict)  # cap -> (ic, rail net, farads)
    crystals: set[str] = field(default_factory=set)
    movable: set[str] = field(default_factory=set)  # two-pad parts allowed to move (by family)
    power_nets: set[str] = field(default_factory=set)
    frozen: set[str] = field(default_factory=set)
    pairs: list[tuple[str, str]] = field(default_factory=list)  # declared differential pairs (P net, N net)
    pair_halfwidth: float = 0.3  # centre line to a leg's outer edge: gap / 2 + width (0.2 / 0.2 mm)


PAIR_CORRIDOR_MM = 3.0  # how far out from a pair's IC pins other parts are kept away


def _natural(ref: str) -> tuple:
    m = re.match(r"([^\d]*)(\d+)(.*)", ref)
    return (m.group(1), int(m.group(2)), m.group(3)) if m else (ref, 0, "")


def _overlap(a: Rect, b: Rect, gap: float) -> bool:
    return a[0] < b[2] + gap and b[0] < a[2] + gap and a[1] < b[3] + gap and b[1] < a[3] + gap


def _side_normal(rect: Rect, x: float, y: float) -> tuple[int, int]:
    """Which edge of *rect* the point (a pad) is on: outward unit normal."""
    cx, cy = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2
    hw, hh = max((rect[2] - rect[0]) / 2, 1e-6), max((rect[3] - rect[1]) / 2, 1e-6)
    dx, dy = (x - cx) / hw, (y - cy) / hh
    if abs(dx) >= abs(dy):
        return (1 if dx >= 0 else -1, 0)
    return (0, 1 if dy >= 0 else -1)


def _is_center_pad(rect: Rect, x: float, y: float) -> bool:
    """Exposed / thermal pad in the middle of a package: not an edge pin."""
    cx, cy = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2
    hw, hh = (rect[2] - rect[0]) / 2, (rect[3] - rect[1]) / 2
    return abs(x - cx) < 0.35 * hw and abs(y - cy) < 0.35 * hh


class _Placer:
    def __init__(self, board: BoardAdapter, plan: Plan, gap: float):
        self.b, self.plan, self.gap = board, plan, gap
        self.refs = sorted(board.refs(), key=_natural)
        self.pads = {r: board.pads(r) for r in self.refs}
        self.npads = {r: len({p[0] for p in self.pads[r] if p[0]}) for r in self.refs}
        self.occupied = {r: board.rect(r) for r in self.refs}
        self.moved: dict[str, tuple[float, float, float]] = {}
        self.reserved: dict[str, set[str]] = {}  # occupied key -> parts that may use that space
        # Moves stay inside the area the parts already cover: refinement must not grow the board.
        rects = list(self.occupied.values())
        self.extent: Rect | None = (
            (min(r[0] for r in rects), min(r[1] for r in rects), max(r[2] for r in rects), max(r[3] for r in rects))
            if rects else None
        )

    # -- geometry ---------------------------------------------------------------------

    def _pose_for(self, ref: str, rot: float) -> tuple[Rect, dict[str, tuple[float, float]], tuple[float, float]]:
        """Rect and pad offsets (relative to the origin) of *ref* at rotation *rot*."""
        x, y, r0 = self.b.pose(ref)
        if rot != r0:
            self.b.set_pose(ref, x, y, rot)
        rect = self.b.rect(ref)
        pads: dict[str, tuple[float, float]] = {}
        for num, net, px, py in self.b.pads(ref):
            pads.setdefault(net or num, (px - x, py - y))
        if rot != r0:
            self.b.set_pose(ref, x, y, r0)
        return (rect[0] - x, rect[1] - y, rect[2] - x, rect[3] - y), pads, (x, y)

    def _free(self, ref: str, rect: Rect) -> bool:
        e = self.extent
        if e is not None and (rect[0] < e[0] - 1e-6 or rect[1] < e[1] - 1e-6 or rect[2] > e[2] + 1e-6 or rect[3] > e[3] + 1e-6):
            return False
        return not any(_overlap(rect, o, self.gap) for r, o in self.occupied.items()
                       if r != ref and ref not in self.reserved.get(r, ()))

    def place_beside(self, ref: str, anchor: str, pad_xy: tuple[float, float], connect_net: str | None,
                     *, rotate: bool = True) -> bool:
        """Put *ref* just outside *anchor*'s edge at *pad_xy*, its *connect_net* pad facing it.

        The pin's own side is tried first; if it has no free spot inside the board (an IC on
        the board edge), the neighbouring sides and then the opposite side are tried.
        """
        if ref in self.plan.frozen or anchor not in self.occupied:
            return False
        arect = self.occupied[anchor]
        n0 = _side_normal(arect, *pad_xy)
        sides = [n0, (n0[1], n0[0]), (-n0[1], -n0[0]), (-n0[0], -n0[1])]
        _x, _y, r0 = self.b.pose(ref)
        poses = {rot: self._pose_for(ref, rot) for rot in ((0.0, 90.0, 180.0, 270.0) if rotate else (r0,))}
        for nx, ny in sides:
            best = None
            for rot, (lrect, lpads, _origin) in poses.items():
                off = lpads.get(connect_net) if connect_net else None
                # Connecting pad toward the anchor: smallest projection on the outward normal.
                score = (off[0] * nx + off[1] * ny) if off else 0.0
                if best is None or score < best[0] - 1e-6:
                    best = (score, rot, lrect, off)
            _score, rot, lrect, off = best  # type: ignore[misc]
            ox, oy = off if off else (0.0, 0.0)
            # Pin position projected onto this side's span.
            px = min(max(pad_xy[0], arect[0]), arect[2])
            py = min(max(pad_xy[1], arect[1]), arect[3])
            if nx:
                edge = arect[2] if nx > 0 else arect[0]
                base_x = edge + self.gap - lrect[0] if nx > 0 else edge - self.gap - lrect[2]
                base_y = py - oy
            else:
                edge = arect[3] if ny > 0 else arect[1]
                base_y = edge + self.gap - lrect[1] if ny > 0 else edge - self.gap - lrect[3]
                base_x = px - ox
            step = 0.25
            for ring in range(0, 41):
                for k in range(0, 41):
                    lat = (k + 1) // 2 * step * (1 if k % 2 else -1)
                    x = base_x + nx * ring * step + (0 if nx else lat)
                    y = base_y + ny * ring * step + (lat if nx else 0)
                    cand = (lrect[0] + x, lrect[1] + y, lrect[2] + x, lrect[3] + y)
                    if self._free(ref, cand):
                        self.b.set_pose(ref, x, y, rot)
                        self.pads[ref] = self.b.pads(ref)  # later parts anchor on where it is now
                        self.occupied[ref] = cand
                        self.moved[ref] = (x, y, rot)
                        return True
        return False

    # -- passes -----------------------------------------------------------------------

    def decaps(self) -> int:
        by_ic: dict[str, list[tuple[str, str, float]]] = {}
        for cap, (ic, rail, farads) in self.plan.decaps.items():
            if cap in self.pads and ic in self.occupied:
                by_ic.setdefault(ic, []).append((cap, rail, farads))
        n = 0
        for ic in sorted(by_ic, key=_natural):
            irect = self.occupied[ic]
            for rail in sorted({c[1] for c in by_ic[ic]}):
                # Full key: two pads can share a number (a regulator's pin and its tab); ordering
                # them by number alone left the tie to set order, i.e. to the hash seed, and the
                # capacitor went to either pad on different compiles.
                pads = sorted({(p[0], p[2], p[3]) for p in self.pads[ic] if p[1] == rail and not _is_center_pad(irect, p[2], p[3])},
                              key=lambda t: (_natural(t[0]), t[1], t[2]))
                caps = sorted((c for c in by_ic[ic] if c[1] == rail), key=lambda c: (c[2], _natural(c[0])))
                if not pads:
                    continue
                for i, (cap, _rail, _f) in enumerate(caps):  # smallest value on the first pins
                    _num, px, py = pads[i % len(pads)]
                    n += self.place_beside(cap, ic, (px, py), rail)
        return n

    def crystals(self) -> int:
        n = 0
        for xt in sorted(self.plan.crystals & set(self.pads), key=_natural):
            nets = {p[1] for p in self.pads[xt] if p[1] and p[1] not in self.plan.power_nets}
            # Nets one series part away count too (XOUT -> 1 k -> crystal).
            for r in self.refs:
                if self.npads[r] == 2 and nets & {p[1] for p in self.pads[r]}:
                    nets |= {p[1] for p in self.pads[r] if p[1] and p[1] not in self.plan.power_nets}
            best = None
            for r in self.refs:
                if r == xt or self.npads[r] < 5:
                    continue
                hits = [(p[2], p[3]) for p in self.pads[r] if p[1] in nets]
                if hits and (best is None or len(hits) > len(best[1])):
                    best = (r, hits)
            if best is None:
                continue
            ic, hits = best
            cx = sum(h[0] for h in hits) / len(hits)
            cy = sum(h[1] for h in hits) / len(hits)
            n += self.place_beside(xt, ic, (cx, cy), None, rotate=False)
        return n

    def _chained_to_fixed_part(self, ref: str, signal: list[str]) -> bool:
        """A series element whose net leads to a small part that stays put (an LED, a
        button): moving it to an IC pin would leave that part behind on a long trace."""
        moving = set(self.plan.decaps) | self.plan.crystals | self.plan.movable
        for net in signal:
            for r in self.refs:
                if r == ref or r in moving or self.npads[r] >= 3:
                    continue
                if any(p[1] == net for p in self.pads[r]):
                    return True
        return False

    def passives(self) -> int:
        n = 0
        skip = set(self.plan.decaps) | self.plan.crystals
        for ref in self.refs:
            if ref in skip or ref not in self.plan.movable or self.npads.get(ref) != 2:
                continue
            signal = [(p[1]) for p in self.pads[ref] if p[1] and p[1] not in self.plan.power_nets]
            if self._chained_to_fixed_part(ref, signal):
                continue
            best = None
            for net in signal:
                for r in self.refs:
                    if r == ref or self.npads[r] < 3 or r not in self.occupied:
                        continue
                    for num, pnet, px, py in self.pads[r]:
                        if pnet == net:
                            key = (self.npads[r], _natural(r), _natural(num))
                            if best is None or key < best[0]:
                                best = (key, r, (px, py), net)
            if best is not None:
                n += self.place_beside(ref, best[1], best[2], best[3])
        return n


    # -- differential pairs ------------------------------------------------------------

    def _centre(self, ref: str) -> tuple[float, float]:
        r = self.occupied[ref]
        return ((r[0] + r[2]) / 2, (r[1] + r[3]) / 2)

    def _pad_on(self, ref: str, net: str) -> tuple[float, float] | None:
        return next(((x, y) for _n, pn, x, y in self.pads[ref] if pn == net), None)

    @staticmethod
    def _hand(p: tuple[float, float], n: tuple[float, float], body: tuple[float, float], inward: bool) -> float:
        """Which side P is on, looking along the pair's direction of travel at an end: the
        travel direction leaves the body (or, *inward*, arrives at it) across the P-N line."""
        vx, vy = n[0] - p[0], n[1] - p[1]
        m = ((p[0] + n[0]) / 2, (p[1] + n[1]) / 2)
        nx, ny = -vy, vx
        if nx * (m[0] - body[0]) + ny * (m[1] - body[1]) < 0:
            nx, ny = -nx, -ny
        if inward:
            nx, ny = -nx, -ny
        return nx * vy - ny * vx  # cross(travel, P->N)

    def _beside_in_order(self, mover: str, anchor: str, sp: str, sn: str, pnet: str, nnet: str, want: float) -> bool:
        """Put *mover* alongside *anchor* (same rotation, across its long axis), on a free spot
        where the pair keeps the order *want*. Restores *mover* and returns False if none."""
        ra = self.occupied[anchor]
        xa, ya, rot = self.b.pose(anchor)
        wide = (ra[2] - ra[0]) >= (ra[3] - ra[1])
        step = (ra[3] - ra[1] if wide else ra[2] - ra[0]) + self.gap
        old_pose, old_rect = self.b.pose(mover), self.occupied[mover]
        for k in range(1, 9):
            for sgn in (1, -1):
                dx, dy = (0.0, sgn * step * k) if wide else (sgn * step * k, 0.0)
                cand = (ra[0] + dx, ra[1] + dy, ra[2] + dx, ra[3] + dy)
                if not self._free(mover, cand):
                    continue
                self.b.set_pose(mover, xa + dx, ya + dy, rot)
                self.pads[mover] = self.b.pads(mover)
                self.occupied[mover] = cand
                pa, pb = self._pad_on(sp, pnet), self._pad_on(sn, nnet)
                body = ((self._centre(sp)[0] + self._centre(sn)[0]) / 2, (self._centre(sp)[1] + self._centre(sn)[1]) / 2)
                if pa and pb and want * self._hand(pa, pb, body, inward=True) > 0:
                    self.moved[mover] = (xa + dx, ya + dy, rot)
                    return True
        self.b.set_pose(mover, *old_pose)
        self.pads[mover] = self.b.pads(mover)
        self.occupied[mover] = old_rect
        return False

    def reserve_pair_corridors(self, length: float = PAIR_CORRIDOR_MM) -> int:
        """Keep the space straight out from a declared pair's IC pins free of other parts.

        A pair has to leave its pins together, at its own spacing; a decoupling capacitor put in
        front of the next pin closes that exit. Only parts on the pair's own nets (its series
        resistors, ESD parts) may be placed there.
        """
        n = 0
        for pnet, nnet in self.plan.pairs:
            hubs = [r for r in self.refs if self.npads[r] >= 3 and r in self.occupied and self._pad_on(r, pnet)
                    and self._pad_on(r, nnet)]
            if not hubs:
                continue
            hub = max(hubs, key=lambda r: (self.npads[r], _natural(r)))
            pp, pn = self._pad_on(hub, pnet), self._pad_on(hub, nnet)
            arect = self.occupied[hub]
            nrm = _side_normal(arect, *pp)  # type: ignore[misc]
            if nrm != _side_normal(arect, *pn):  # type: ignore[misc]
                continue  # pins on different edges: no single exit to keep
            mx, my = (pp[0] + pn[0]) / 2, (pp[1] + pn[1]) / 2  # type: ignore[index]
            half = max(abs(pp[0] - pn[0]), abs(pp[1] - pn[1])) / 2 + self.plan.pair_halfwidth  # type: ignore[index]
            if nrm[0]:
                x0 = arect[2] if nrm[0] > 0 else arect[0] - length
                rect = (x0, my - half, x0 + length, my + half)
            else:
                y0 = arect[3] if nrm[1] > 0 else arect[1] - length
                rect = (mx - half, y0, mx + half, y0 + length)
            key = f"\x00pair:{pnet}/{nnet}"
            self.occupied[key] = rect
            self.reserved[key] = {r for r in self.refs if self._pad_on(r, pnet) or self._pad_on(r, nnet)}
            n += 1
        return n

    def pairs(self) -> int:
        """A pair whose legs each pass through one two-pad series part: keep the two parts side
        by side, in the order the pair arrives in, so the legs can run together without crossing
        (the pair pre-router refuses a pair whose ends are apart or swapped)."""
        n = 0
        for pnet, nnet in self.plan.pairs:
            sp = [r for r in self.refs if self.npads.get(r) == 2 and r in self.plan.movable and r not in self.plan.frozen
                  and r in self.occupied and self._pad_on(r, pnet)]
            sn = [r for r in self.refs if self.npads.get(r) == 2 and r in self.plan.movable and r not in self.plan.frozen
                  and r in self.occupied and self._pad_on(r, nnet)]
            ic = [r for r in self.refs if self.npads[r] >= 3 and r in self.occupied and self._pad_on(r, pnet)
                  and self._pad_on(r, nnet)]
            if len(sp) != 1 or len(sn) != 1 or not ic or sp[0] == sn[0]:
                logger.info("Pair %s/%s: series parts %s / %s, %d part(s) on both legs: not placed as a pair.",
                            pnet, nnet, sp, sn, len(ic))
                continue
            a, b = sp[0], sn[0]
            ra, rb = self.occupied[a], self.occupied[b]
            if abs((ra[2] - ra[0]) - (rb[2] - rb[0])) > 0.05 or abs((ra[3] - ra[1]) - (rb[3] - rb[1])) > 0.05:
                continue  # different footprints: cannot stand in for each other
            hub = max(ic, key=lambda r: (self.npads[r], _natural(r)))
            ip, in_ = self._pad_on(hub, pnet), self._pad_on(hub, nnet)
            want = self._hand(ip, in_, self._centre(hub), inward=False)  # type: ignore[arg-type]
            # 1. Side by side: B beside A, across A's long axis, on the side that keeps the order.
            from openhac.compiler.pair_route import PAIR_END_MM

            pa0, pb0 = self._pad_on(a, pnet), self._pad_on(b, nnet)
            if pa0 and pb0 and math.dist(pa0, pb0) > PAIR_END_MM:  # too far apart to start as a pair
                moved = None
                for mover, anchor in ((b, a), (a, b)):  # whichever has room beside it
                    if self._beside_in_order(mover, anchor, a, b, pnet, nnet, want):
                        moved = (mover, anchor)
                        break
                if moved:
                    n += 1
                    logger.info("Pair %s/%s: %s placed beside %s.", pnet, nnet, *moved)
                    continue
                logger.info("Pair %s/%s: no free spot to put %s and %s side by side.", pnet, nnet, a, b)
            # 2. Order: swap the two (same footprint) when the legs would have to cross.
            pa, pb = self._pad_on(a, pnet), self._pad_on(b, nnet)
            if not pa or not pb:
                continue
            body = ((self._centre(a)[0] + self._centre(b)[0]) / 2, (self._centre(a)[1] + self._centre(b)[1]) / 2)
            if want * self._hand(pa, pb, body, inward=True) < 0:
                # Whole poses: the footprints are the same, so each lands exactly in the other's
                # place (same rectangle, pads facing the same way).
                (xa, ya, rota), (xb, yb, rotb) = self.b.pose(a), self.b.pose(b)
                self.b.set_pose(a, xb, yb, rotb)
                self.b.set_pose(b, xa, ya, rota)
                self.occupied[a], self.occupied[b] = self.b.rect(a), self.b.rect(b)
                self.pads[a], self.pads[b] = self.b.pads(a), self.b.pads(b)
                self.moved[a], self.moved[b] = (xb, yb, rotb), (xa, ya, rota)
                n += 1
                logger.info("Pair %s/%s: swapped %s and %s so the legs do not cross.", pnet, nnet, a, b)
        return n


def refine_pin_affinity(board: BoardAdapter, plan: Plan, *, gap: float = 0.5,
                        obstacles: list[Rect] | tuple[Rect, ...] = ()) -> dict[str, int]:
    p = _Placer(board, plan, gap)
    for i, ob in enumerate(obstacles):  # mounting holes etc.: never a free spot
        p.occupied[f"\x00obstacle{i}"] = ob
    # Parts about to move must not block each other at their old shelf-packed spots (which
    # crowd the IC). Lift them; anything that finds no new spot gets its old one back.
    movers = (set(plan.decaps) | plan.crystals | plan.movable) - plan.frozen
    lifted = {r: p.occupied.pop(r) for r in sorted(movers, key=_natural) if r in p.occupied}
    pair_placement = (os.environ.get("OPENHAC_PAIR_PLACEMENT") or "1").strip().lower() not in ("0", "false", "no", "off")
    if pair_placement:
        p.reserve_pair_corridors()
    stats = {"decaps": p.decaps(), "crystals": p.crystals(), "passives": p.passives()}
    for r, rect in lifted.items():
        if r not in p.occupied:
            p.occupied[r] = rect
            if any(k.startswith("\x00pair:") and r not in p.reserved[k] and _overlap(rect, p.occupied[k], 0.0)
                   for k in p.reserved):
                logger.info("%s found no spot and stays in front of a differential pair's pins.", r)
    stats["pairs"] = p.pairs() if pair_placement else 0  # after every part is back: nothing to land on
    logger.info("Pin-affinity placement: %s", stats)
    return stats


# ---------------------------------------------------------------------------------------
# KiCad adapter and plan from the design
# ---------------------------------------------------------------------------------------


class PcbnewAdapter:
    def __init__(self, pcb: Any, pcbnew: Any):
        from openhac.compiler.pcb_placement import _footprint_pack_bbox

        self.pcbnew, self._bbox = pcbnew, _footprint_pack_bbox
        self.fps: dict[str, Any] = {}
        for fp in pcb.GetFootprints():
            ref = str(fp.GetReference())
            if ref and ref not in self.fps:
                self.fps[ref] = fp

    def refs(self) -> list[str]:
        return list(self.fps)

    def _mm(self, v: int) -> float:
        return float(self.pcbnew.ToMM(int(v)))

    def pads(self, ref: str) -> list[Pad]:
        out = []
        for pad in self.fps[ref].Pads():
            pos = pad.GetPosition()
            out.append((str(pad.GetNumber()), str(pad.GetNetname()), self._mm(pos.x), self._mm(pos.y)))
        return out

    def rect(self, ref: str) -> Rect:
        bb = self._bbox(self.fps[ref])
        return (self._mm(bb.GetLeft()), self._mm(bb.GetTop()), self._mm(bb.GetRight()), self._mm(bb.GetBottom()))

    def pose(self, ref: str) -> tuple[float, float, float]:
        fp = self.fps[ref]
        p = fp.GetPosition()
        return self._mm(p.x), self._mm(p.y), float(fp.GetOrientationDegrees()) % 360.0

    def set_pose(self, ref: str, x: float, y: float, rot: float) -> None:
        fp = self.fps[ref]
        fp.SetOrientationDegrees(float(rot))
        fp.SetPosition(self.pcbnew.VECTOR2I(int(self.pcbnew.FromMM(x)), int(self.pcbnew.FromMM(y))))


def plan_from_board(board: Any, frozen: set[str] | None = None) -> Plan:
    """Decide what may move and where to, from the design graph (not from the PCB)."""
    from openhac.compiler.pcb_placement import circuit_parts_from_board
    from openhac.database.electrical_params import canonical_family
    from openhac.schematic.decoupling import assign_decoupling, capacitance
    from openhac.schematic.util import is_gnd_net_name, iter_pins, net_name, net_openhac_type, part_kicad_symbol

    parts = [p for p in circuit_parts_from_board(board) if getattr(p, "ref", None)]
    plan = Plan(frozen=set(frozen or ()))
    for part in parts:
        comp = dict(getattr(part, "_comp_data", None) or {})
        fam = canonical_family(comp.get("category") or (getattr(part, "fields", {}) or {}).get("category"),
                               part_kicad_symbol(part))
        ref = str(part.ref)
        if fam in ("crystal", "oscillator"):
            plan.crystals.add(ref)
        elif fam in MOVABLE_FAMILIES:
            plan.movable.add(ref)
        for pin in iter_pins(part):
            net = getattr(pin, "net", None)
            if net is not None and (net_openhac_type(net) in ("power", "gnd") or is_gnd_net_name(net_name(net))):
                plan.power_nets.add(net_name(net))
    for d in assign_decoupling(parts, board):
        plan.decaps[str(d.cap.ref)] = (str(d.ic.ref), d.rail, capacitance(d.cap) or math.inf)
    for d in getattr(board, "_diff_pairs", None) or []:
        if isinstance(d, dict) and (d.get("pos") or d.get("a")) and (d.get("neg") or d.get("b")):
            plan.pairs.append((str(d.get("pos") or d.get("a")), str(d.get("neg") or d.get("b"))))
    if plan.pairs:
        try:
            from openhac.compiler.impedance import diff_pair_rules

            plan.pair_halfwidth = max([plan.pair_halfwidth] + [float(r["gap_mm"]) / 2 + float(r["width_mm"])
                                                               for r in diff_pair_rules(board)])
        except Exception:  # noqa: BLE001 - the default suits the default class
            pass
    return plan


def refine_pcb_pin_affinity(pcb: Any, pcbnew: Any, board: Any, *, gap: float = 0.5,
                            frozen: set[str] | None = None) -> dict[str, int]:
    from openhac.compiler.global_place import fixed_outline_mm, placement_obstacles

    obstacles = placement_obstacles(board) if fixed_outline_mm(board) is not None else []
    stats = refine_pin_affinity(PcbnewAdapter(pcb, pcbnew), plan_from_board(board, frozen), gap=gap,
                                obstacles=obstacles)
    return stats

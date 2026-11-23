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
        return not any(_overlap(rect, o, self.gap) for r, o in self.occupied.items() if r != ref)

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
                pads = sorted({(p[0], p[2], p[3]) for p in self.pads[ic] if p[1] == rail and not _is_center_pad(irect, p[2], p[3])},
                              key=lambda t: _natural(t[0]))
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


def refine_pin_affinity(board: BoardAdapter, plan: Plan, *, gap: float = 0.5,
                        obstacles: list[Rect] | tuple[Rect, ...] = ()) -> dict[str, int]:
    p = _Placer(board, plan, gap)
    for i, ob in enumerate(obstacles):  # mounting holes etc.: never a free spot
        p.occupied[f"\x00obstacle{i}"] = ob
    # Parts about to move must not block each other at their old shelf-packed spots (which
    # crowd the IC). Lift them; anything that finds no new spot gets its old one back.
    movers = (set(plan.decaps) | plan.crystals | plan.movable) - plan.frozen
    lifted = {r: p.occupied.pop(r) for r in sorted(movers, key=_natural) if r in p.occupied}
    stats = {"decaps": p.decaps(), "crystals": p.crystals(), "passives": p.passives()}
    for r, rect in lifted.items():
        if r not in p.occupied:
            p.occupied[r] = rect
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
    return plan


def refine_pcb_pin_affinity(pcb: Any, pcbnew: Any, board: Any, *, gap: float = 0.5,
                            frozen: set[str] | None = None) -> dict[str, int]:
    from openhac.compiler.global_place import fixed_outline_mm, placement_obstacles

    obstacles = placement_obstacles(board) if fixed_outline_mm(board) is not None else []
    stats = refine_pin_affinity(PcbnewAdapter(pcb, pcbnew), plan_from_board(board, frozen), gap=gap,
                                obstacles=obstacles)
    return stats

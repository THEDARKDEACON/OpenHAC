"""A net's routed length, measured the way KiCad's DRC measures it for skew and length rules.

Summing track segments is not what KiCad checks, and the difference is not small: on the UNO
the length tuner matched the USB pair's track sums exactly while DRC reported 3.14 mm of skew,
because one leg had four vias and the other two. KiCad 10's length calculation (measured on
synthetic boards against ``kicad-cli pcb drc``) is:

1. every track segment's length;
2. plus, for every via, the stackup distance between the outermost copper layers that the
   net's tracks or pads actually reach at that via (``stackup.copper_heights``), not the drilled
   span: a through via joining F.Cu and In1.Cu counts F.Cu-In1.Cu, and a via whose tracks are
   all on one layer counts nothing;
3. minus, inside a pad or a via, the routed path from a track's free end to where it leaves the
   copper, replaced by the straight line between those two points (a 0.6 mm dogleg inside a
   2 mm pad counts 1.166 mm, not 1.6 mm; a straight track counts unchanged).

Pads are taken as their bounding boxes (exact for rectangular pads, a little large for round
ones); the length tuner checks its result against KiCad's DRC, which has the last word.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Callable

from openhac.compiler.power_mesh import Copper, Track

Pt = tuple[float, float]
_KEY = 1e-4  # mm: endpoints closer than this are one node


@dataclass
class NetLength:
    net: str
    tracks_mm: float = 0.0
    vias_mm: float = 0.0
    in_pad_mm: float = 0.0  # removed by the straight-line rule inside pads and vias (>= 0)
    vias: int = 0
    notes: list[str] = field(default_factory=list)

    @property
    def total_mm(self) -> float:
        return self.tracks_mm + self.vias_mm - self.in_pad_mm


def _key(p: Pt) -> tuple[int, int]:
    return (round(p[0] / _KEY), round(p[1] / _KEY))


def _exit(a: Pt, b: Pt, inside: Callable[[Pt], bool]) -> Pt:
    """The point where segment a->b leaves a convex shape (a inside, b outside)."""
    lo, hi = 0.0, 1.0
    for _ in range(40):
        mid = (lo + hi) / 2
        if inside((a[0] + (b[0] - a[0]) * mid, a[1] + (b[1] - a[1]) * mid)):
            lo = mid
        else:
            hi = mid
    return (a[0] + (b[0] - a[0]) * lo, a[1] + (b[1] - a[1]) * lo)


def in_shape_excess(tracks: list[Track], inside: Callable[[Pt], bool]) -> float:
    """Routed length inside one pad or via (on one layer) beyond the straight line KiCad counts.

    From every free end (a node with one segment) inside the shape, the path is followed through
    plain joints (two segments) until it leaves; a branch or a path that never leaves is left as
    routed."""
    ends: dict[tuple[int, int], list[tuple[Track, Pt, Pt]]] = defaultdict(list)
    for t in tracks:
        if math.dist(t.a, t.b) > 0:
            ends[_key(t.a)].append((t, t.a, t.b))
            ends[_key(t.b)].append((t, t.b, t.a))
    excess = 0.0
    for node, segs in ends.items():
        if len(segs) != 1:
            continue
        t, start, nxt = segs[0]
        if not inside(start):
            continue
        cur, walked, used = start, 0.0, {id(t)}
        while True:
            if not inside(nxt):
                x = _exit(cur, nxt, inside)
                excess += walked + math.dist(cur, x) - math.dist(start, x)
                break
            walked += math.dist(cur, nxt)
            onward = [s for s in ends[_key(nxt)] if id(s[0]) not in used]
            if len(ends[_key(nxt)]) != 2 or len(onward) != 1:
                break  # a branch or a dead end inside the copper: counted as routed
            t, cur, nxt = onward[0][0], onward[0][1], onward[0][2]
            used.add(id(t))
    return max(excess, 0.0)


def _circle(c: Pt, r: float) -> Callable[[Pt], bool]:
    return lambda p: math.dist(p, c) < r


def _rect(r: tuple[float, float, float, float]) -> Callable[[Pt], bool]:
    return lambda p: r[0] < p[0] < r[2] and r[1] < p[1] < r[3]


def net_length(cu: Copper, net: str, z_mm: dict[str, float] | None = None) -> NetLength:
    """Length of *net* in *cu* as KiCad's DRC measures it. *z_mm* defaults to ``cu.z_mm``."""
    z = z_mm if z_mm is not None else cu.z_mm
    out = NetLength(net)
    tracks = [t for t in cu.tracks if t.net == net]
    out.tracks_mm = sum(math.dist(t.a, t.b) for t in tracks)
    by_layer: dict[str, list[Track]] = defaultdict(list)
    for t in tracks:
        by_layer[t.layer].append(t)
    pads = [p for p in cu.pads if p.net == net]
    for v in (v for v in cu.vias if v.net == net):
        out.vias += 1
        r = v.diameter / 2
        reached = {t.layer for t in tracks if t.layer in v.layers
                   and min(math.dist(t.a, v.pos), math.dist(t.b, v.pos)) < r + 1e-6}
        reached |= {lay for p in pads if _rect(p.bbox)(v.pos) for lay in p.layers if lay in v.layers}
        zs = [z[lay] for lay in reached if lay in z]
        if len(zs) >= 2:
            out.vias_mm += max(zs) - min(zs)
        elif len(reached) >= 2:
            out.notes.append(f"via at ({v.pos[0]:.2f}, {v.pos[1]:.2f}): no stackup depth for {sorted(reached)}")
        for lay in v.layers:
            out.in_pad_mm += in_shape_excess(by_layer.get(lay, []), _circle(v.pos, r))
    for p in pads:
        for lay in p.layers:
            out.in_pad_mm += in_shape_excess(by_layer.get(lay, []), _rect(p.bbox))
    if not z and out.vias:
        out.notes.append("no stackup depths: vias counted as 0 mm")
    return out


__all__ = ["NetLength", "in_shape_excess", "net_length"]
